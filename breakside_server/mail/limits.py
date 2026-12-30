"""
How much mail a team's lists may send, and how often.

Three counts, each against a setting in config.py (0 turns one off):

- addresses a team's lists have sent to in the last hour and the last day,
  and all teams together in the last day (with a share of the day that is
  each team's own, whatever the others have sent);
- messages one sender has had relayed to one team's lists in the last hour;
- test messages a coach has asked for in the last hour, and all coaches.

A message that would pass a sending limit is not lost: relay.py holds it for
the coaches with the limit as the reason, and it can be delivered from the
app once there is room again.

The counts are kept in memory, in rolling windows. The address counts are
filled once, when first asked, from the delivery records on disk
(storage/mail_storage.py § Delivery tracking), so a restart does not hand
every team a fresh day. The per-sender and test-message counts start empty
after a restart: they span an hour, and a restart can at most double what
that hour allows.
"""
import logging
import math
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from typing import Deque, Dict, Optional, Tuple

from ._shared import config, storage
from .addresses import normalize_email

logger = logging.getLogger(__name__)

HOUR = 3600
DAY = 86400

# What relay.py holds a message for, and what a coach is told.
TEAM_HOURLY = "team-hourly-limit"
TEAM_DAILY = "team-daily-limit"
SERVER_DAILY = "server-daily-limit"
SENDER_HOURLY = "sender-hourly-limit"

_lock = threading.Lock()
_sent: Dict[str, Deque[Tuple[float, int]]] = defaultdict(deque)             # team → (when, addresses)
_posted: Dict[Tuple[str, str], Deque[Tuple[float, str]]] = defaultdict(deque)  # (team, sender) → (when, message)
_tests: Dict[str, Deque[float]] = defaultdict(deque)                        # user id; "" is everyone
_filled = False
# Senders whose counts are kept before the ones with nothing in the last
# hour are cleared out (a list that anyone may post to has many senders).
POSTED_SENDERS = 5000


def reset() -> None:
    """Forget every count (tests; a count is otherwise never reset)."""
    global _filled
    with _lock:
        _sent.clear()
        _posted.clear()
        _tests.clear()
        _filled = False


def _fill(now: float) -> None:
    """Start the address counts from the sends on record for the last day.
    Called with the lock held, once."""
    global _filled
    if _filled:
        return
    _filled = True
    try:
        cutoff = datetime.now(timezone.utc) - timedelta(seconds=DAY)
        for team_id, when, count in storage.mail_storage.mail_sends_since(cutoff):
            if count:
                _sent[team_id].append((when.timestamp(), count))
        for window in _sent.values():
            ordered = sorted(window)
            window.clear()
            window.extend(ordered)
    except Exception:  # noqa: BLE001 — a count that starts at zero is better than no mail
        logger.exception("mail: could not read the sends on record; the sending limits start from zero")


def _total(window: Deque[Tuple[float, int]], since: float) -> int:
    return sum(count for when, count in window if when > since)


def over(team_id: str, sender: Optional[str], message: str, recipients: int, *,
         reserved: int = 0) -> Optional[str]:
    """Why a relay of ``recipients`` addresses for ``team_id`` must wait, or
    None when there is room.

    ``message`` is the relay's key for the stored message: a message that
    goes to several of the team's lists counts once against its sender, and
    a second attempt at a message already counted is not counted again.
    ``reserved`` is how many addresses this team may send to in a day
    whatever all teams together have sent (relay.py says for which teams).
    Nothing is recorded here; ``note`` does that once the mail has gone.
    """
    now = time.time()
    sender = normalize_email(sender or "")
    with _lock:
        _fill(now)
        for window in _sent.values():
            while window and window[0][0] <= now - DAY:
                window.popleft()
        mine = _sent.get(team_id) or ()
        hourly, daily = config.MAIL_TEAM_HOURLY_RECIPIENTS, config.MAIL_TEAM_DAILY_RECIPIENTS
        today = _total(mine, now - DAY) + recipients
        if hourly and _total(mine, now - HOUR) + recipients > hourly:
            return TEAM_HOURLY
        if daily and today > daily:
            return TEAM_DAILY
        everyone = config.MAIL_SERVER_DAILY_RECIPIENTS
        if (everyone and today > reserved
                and sum(_total(w, now - DAY) for w in _sent.values()) + recipients > everyone):
            return SERVER_DAILY
        per_sender = config.MAIL_SENDER_HOURLY_MESSAGES
        if per_sender and sender:
            posted = _posted.get((team_id, sender)) or ()
            others = {key for when, key in posted if when > now - HOUR and key != message}
            if len(others) >= per_sender:
                return SENDER_HOURLY
    return None


def note(team_id: str, sender: Optional[str], message: str, recipients: int) -> None:
    """Count mail that has gone: ``recipients`` addresses for the team, and
    one message for its sender (once per message, however many lists). A
    test message has no sender and counts for the team alone."""
    now = time.time()
    sender = normalize_email(sender or "")
    with _lock:
        _fill(now)
        if recipients > 0:
            _sent[team_id].append((now, recipients))
        if sender:
            if len(_posted) > POSTED_SENDERS:
                for key in [k for k, window in _posted.items() if not window or window[-1][0] <= now - HOUR]:
                    del _posted[key]
            posted = _posted[(team_id, sender)]
            while posted and posted[0][0] <= now - HOUR:
                posted.popleft()
            if all(key != message for _when, key in posted):
                posted.append((now, message))


def test_message_refusal(user_id: str) -> Optional[Tuple[str, int]]:
    """Count one test message for ``user_id`` and answer None, or, when the
    coach or the server has had its share for the hour, the sentence to tell
    the coach and the seconds until there is room, with nothing counted."""
    now = time.time()
    with _lock:
        mine, everyone = _tests[user_id or "?"], _tests[""]
        for window in (mine, everyone):
            while window and window[0] <= now - HOUR:
                window.popleft()
        for window, most, sentence in (
                (mine, config.MAIL_TEST_PER_USER_HOURLY,
                 "You have sent as many test messages as one coach may in an hour. Try again later."),
                (everyone, config.MAIL_TEST_SERVER_HOURLY,
                 "Too many test messages are being sent just now. Try again later.")):
            if most and len(window) >= most:
                return sentence, max(1, math.ceil(window[len(window) - most] + HOUR - now))
        mine.append(now)
        everyone.append(now)
    return None


def test_message_not_sent(user_id: str) -> None:
    """Take back the count of a test message that did not go out after all
    (the provider refused it): what is limited is mail sent, and whoever is
    setting a deployment's mail up needs the button most while it fails."""
    with _lock:
        for window in (_tests[user_id or "?"], _tests[""]):
            if window:
                window.pop()


# pytest would collect anything named test_*; these are not tests.
test_message_refusal.__test__ = False
test_message_not_sent.__test__ = False
