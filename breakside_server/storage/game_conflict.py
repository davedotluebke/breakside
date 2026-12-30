"""
Diverged copies of one game: which to keep, and whether anything was lost.

A game is synced as a whole document, so two devices that each recorded
into the same game without seeing the other's work (a phone offline in the
stands, a second phone or a laptop online) send two different histories.
Until 2026-12 the server kept whichever arrived last. Now:

- A client says which server state its copy grew from: the *play token*
  (``play_token``, a hash of the points) it last received, sent as the
  ``X-Base-Play`` header on sync. When that is the server's current token,
  the copy is a straight continuation (recording, an undo, an edit in Review)
  and is stored as before. No header, as from a client older than this
  module, keeps the old last-write-wins behaviour.
- When the base is not the server's current token and the two copies'
  points differ, the copies have **diverged**. The one whose most recent
  recorded play is newer is kept (``newest_recorded_ms``: the latest event
  stamp, point start or point end), the incoming copy on a tie.
- If the losing copy holds play the kept one does not (``unique_play``), it
  is a **conflict**: the loser is written to the game's ``conflicts/`` folder,
  which version pruning leaves alone (it keeps the newest
  MAX_CONFLICT_BACKUPS per game, far more than real play produces, so a
  coach account crafting divergent syncs cannot grow it without bound), and
  the sync response reports it so the coach is told. A loser with nothing of its own (a stale copy resynced, a copy that
  only caught up) is dropped silently: nothing was lost.

Pure: no I/O. storage/game_storage.py decides inside its save lock; tests in
test_game_conflict.py.
"""
import hashlib
import json
import math
import time
from collections import Counter
from datetime import datetime
from typing import Any, Dict, Optional

# A recorded-play stamp is believed only inside this window: from before the
# app existed to a day past the server's clock. Outside it (a phone whose clock
# is badly wrong, a crafted body) the stamp is ignored, as if absent, so it can
# neither win every later divergence nor reach a date conversion that
# overflows. A day of slack covers any honest clock drift.
_EARLIEST_MS = 1_420_070_400_000          # 2015-01-01T00:00:00Z
_FUTURE_SLACK_MS = 24 * 60 * 60 * 1000


def play_token(game: Optional[dict]) -> str:
    """A short hash of the game's points: equal exactly when the play is.

    Computed over the stored JSON, so a token the server hands out on sync
    or GET matches what it computes from current.json later. Scores, lines,
    squads and the end stamp are left out on purpose: they move without
    anyone recording play (a Line Coach's lines, a squad PATCH, End
    Scrimmage), and a token that moved with them would call every such
    write a divergence.

    Points stored before text was mended on the way in (document_checks.py)
    can hold half of a character pair, which has no UTF-8 form of its own;
    ``surrogatepass`` gives it one. Whole text hashes as it always did.
    """
    points = (game or {}).get("points") or []
    blob = json.dumps(points, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8", "surrogatepass")).hexdigest()[:16]


def _list(value: Any) -> list:
    """``value`` if it is a list, else empty: a sync body is client JSON, and
    nothing in it may be trusted to have the shape the app writes."""
    return value if isinstance(value, list) else []


def _key(value: Any) -> str:
    """A hashable, order-stable form of any JSON value, for the play multiset."""
    return json.dumps(value, sort_keys=True)


def _ms(value: Any, now_ms: float) -> float:
    """Epoch ms from an event's ``at`` (a number) or a point's ISO stamp;
    0 for anything missing, malformed, non-finite or outside the window."""
    ms = 0.0
    if value is None or isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        ms = float(value)
    elif isinstance(value, str) and value:
        try:
            ms = datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() * 1000.0
        except (ValueError, OverflowError, OSError):
            return 0.0
    if not math.isfinite(ms) or ms < _EARLIEST_MS or ms > now_ms + _FUTURE_SLACK_MS:
        return 0.0
    return ms


def newest_recorded_ms(game: Optional[dict], now_ms: Optional[float] = None) -> float:
    """When the most recent play in this copy was recorded, epoch ms (0: none).

    Events carry ``at`` from 2026-09 on; the point stamps cover older games
    and Simple mode, where a point is recorded with no events at all. Stamps
    outside the believable window are ignored (see _EARLIEST_MS).
    """
    now_ms = time.time() * 1000.0 if now_ms is None else now_ms
    newest = 0.0
    for point in _list((game or {}).get("points")):
        if not isinstance(point, dict):
            continue
        newest = max(newest, _ms(point.get("startTimestamp"), now_ms),
                     _ms(point.get("endTimestamp"), now_ms))
        for possession in _list(point.get("possessions")):
            if not isinstance(possession, dict):
                continue
            for event in _list(possession.get("events")):
                if isinstance(event, dict):
                    newest = max(newest, _ms(event.get("at"), now_ms))
    return newest


def _play_items(game: Optional[dict]) -> Counter:
    """The copy's recorded play as a multiset: each point's start, each
    event, each point's result. Counted, not ordered, so an event recorded
    on one side only shows up whatever surrounds it; fields that tick on
    their own (the point clock, the line on a point being corrected) are
    left out, so a clock running on one phone is not "play".
    """
    items: Counter = Counter()
    for i, point in enumerate(_list((game or {}).get("points"))):
        if not isinstance(point, dict):
            continue
        items[("start", i, _key(point.get("startTimestamp")))] += 1
        for possession in _list(point.get("possessions")):
            if not isinstance(possession, dict):
                continue
            for event in _list(possession.get("events")):
                items[("event", i, _key(event))] += 1
        if point.get("winner"):
            items[("result", i, _key(point.get("winner")), _key(point.get("endTimestamp")))] += 1
    return items


def unique_play(game: Optional[dict], other: Optional[dict]) -> int:
    """How many play items ``game`` holds that ``other`` lacks."""
    return sum((_play_items(game) - _play_items(other)).values())


def resolve_divergence(existing: dict, incoming: dict,
                       base_play: Optional[str]) -> Optional[Dict[str, Any]]:
    """Decide a sync whose copy may have grown from an older server state.

    Returns None when there is nothing to decide: no base given (an old
    client), the base is the server's current play (a straight
    continuation), or the play is identical anyway. Otherwise a decision:

        kept           'incoming' | 'server'
        conflict       True when the losing copy held play of its own
        lostItems      how many play items only the loser had
        keptNewestMs, otherNewestMs   the two recency readings compared
    """
    if not base_play:
        return None
    server_play = play_token(existing)
    if base_play == server_play or play_token(incoming) == server_play:
        return None

    incoming_ms = newest_recorded_ms(incoming)
    server_ms = newest_recorded_ms(existing)
    keep_incoming = incoming_ms >= server_ms
    kept, other = (incoming, existing) if keep_incoming else (existing, incoming)
    lost = unique_play(other, kept)
    return {
        "kept": "incoming" if keep_incoming else "server",
        "conflict": lost > 0,
        "lostItems": lost,
        "keptNewestMs": incoming_ms if keep_incoming else server_ms,
        "otherNewestMs": server_ms if keep_incoming else incoming_ms,
    }
