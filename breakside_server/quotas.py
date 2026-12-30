"""
How much one account or one team may make or use.

There are two kinds of limit, and they are answered differently on purpose
(ARCHITECTURE.md § How much an account or a team may make or use):

- A **count**: how many of something may exist at once (teams one account
  coaches, events of a team, live share links of a game). Waiting does not
  help, so the answer is 403 with a sentence that names the limit.
- An **allowance**: how much one account may do in a day or a minute (games
  it starts, game data it adds, pictures it has fetched). Waiting does help,
  so the answer is 429 with ``Retry-After`` in whole seconds, the time until
  the window ends. Each account has its own, so that nobody can use up what
  the others on their team need.

Every number is one setting in config.py, far above what the app does in
ordinary use, and has to stay there. The app's offline queue sets a change
aside for good when a count keeps refusing it, and after a 429 it waits, with
everything behind that change, until the window is over. (Copies of the app
from before 2.34.2 give up on that change as well.) So no limit may be one a
coach can meet by coaching.

Allowances are counted in memory. There is one server process, and a
restart starts every count again; the limits are a brake on runaway use, not
a ledger.

Nothing is counted on a server that runs with authentication off (a
development or test server): every request there comes from the same
stand-in user, so a count per account would be a count of everybody.
"""
import threading
import time
from typing import Callable, Dict, Hashable, Optional, Tuple

from fastapi import HTTPException

try:  # Both import modes: `uvicorn main:app` from this directory, and the package.
    import config
except ImportError:  # pragma: no cover - which branch runs depends on how the app is started
    from breakside_server import config

DAY = 86400
MINUTE = 60

_lock = threading.Lock()


def check_count(current: int, limit: int, sentence: str) -> None:
    """Refuse (403) when ``current`` of something already exist and the
    limit is ``limit``. ``sentence`` tells the user which limit it is; the
    number is added to it. A limit of 0 means no limit."""
    if limit > 0 and current >= limit:
        raise HTTPException(status_code=403, detail=f"{sentence} (the limit is {limit})")


class Allowance:
    """So much per window of the clock, for each key.

    Windows are fixed: a day is a UTC day, a minute a minute of the clock.
    So twice the limit can pass in a short time, half of it on each side of
    a window's end. Only the current window is kept, so what is held is one
    number per key that was used in it.
    """

    def __init__(self, seconds: int, sentence: str):
        self.seconds = seconds
        self.sentence = sentence
        self._window: Optional[int] = None
        self._used: Dict[Hashable, int] = {}

    def _now(self) -> Tuple[int, int]:
        """The current window's number, and the seconds until it ends."""
        now = time.time()
        window = int(now // self.seconds)
        left = int((window + 1) * self.seconds - now) + 1
        return window, max(1, min(left, self.seconds))

    def _roll(self, window: int) -> None:
        if window != self._window:
            self._window = window
            self._used = {}

    def used(self, key: Hashable) -> int:
        with _lock:
            window, _left = self._now()
            self._roll(window)
            return self._used.get(key, 0)

    def _refuse(self, left: int):
        raise HTTPException(
            status_code=429,
            detail=self.sentence,
            headers={"Retry-After": str(left)},
        )

    def take(self, key: Hashable, limit: int, amount: int = 1) -> None:
        """Count ``amount`` against ``key``, or refuse (429) and count
        nothing when that would pass ``limit``. A limit of 0 means no limit,
        and nothing is counted."""
        if limit <= 0:
            return
        with _lock:
            window, left = self._now()
            self._roll(window)
            used = self._used.get(key, 0)
            if used + amount > limit:
                self._refuse(left)
            self._used[key] = used + amount

    def check(self, key: Hashable, limit: int) -> None:
        """Refuse (429) when ``key`` has already used ``limit`` or more, and
        count nothing. For what is counted only after the work is done
        (``add``): the last piece of work, or several that run at the same
        time, may go past the limit, and the next one is refused."""
        if limit <= 0:
            return
        with _lock:
            window, left = self._now()
            self._roll(window)
            if self._used.get(key, 0) >= limit:
                self._refuse(left)

    def add(self, key: Hashable, amount: int) -> None:
        """Count ``amount`` against ``key`` without refusing."""
        if amount <= 0:
            return
        with _lock:
            window, _left = self._now()
            self._roll(window)
            self._used[key] = self._used.get(key, 0) + amount

    def clear(self) -> None:
        with _lock:
            self._window = None
            self._used = {}


# The allowances the server keeps. The limits themselves are read from
# config at the time of each call, so a test (or an operator's environment)
# can set them without touching this module.

_DAY_ENDS = "The count starts again at midnight UTC."

GAME_BYTES = Allowance(
    DAY, "This account has stored as much game data as one account may in a day. " + _DAY_ENDS)
NEW_GAMES = Allowance(
    DAY, "This account has started as many games as one account may in a day. " + _DAY_ENDS)
NEW_EVENTS = Allowance(
    DAY, "This account has created as many events as one account may in a day. " + _DAY_ENDS)
NEW_TEAMS = Allowance(
    DAY, "This account has created as many teams as one account may in a day. " + _DAY_ENDS)
NEW_PLAYERS = Allowance(
    DAY, "This account has added as many players as one account may in a day. " + _DAY_ENDS)
NEW_SHARE_LINKS = Allowance(
    DAY, "This account has created as many share links as one account may in a day. " + _DAY_ENDS)
NEW_INVITES = Allowance(
    DAY, "This account has created as many invites as one account may in a day. " + _DAY_ENDS)
IMAGE_FETCHES_A_MINUTE = Allowance(
    MINUTE, "Too many pictures were fetched in a short time. Try again in a minute.")
IMAGE_FETCHES_A_DAY = Allowance(
    DAY, "This account has fetched as many pictures as one account may in a day. " + _DAY_ENDS)

_ALL = (GAME_BYTES, NEW_GAMES, NEW_EVENTS, NEW_TEAMS, NEW_PLAYERS, NEW_SHARE_LINKS,
        NEW_INVITES, IMAGE_FETCHES_A_MINUTE, IMAGE_FETCHES_A_DAY)


def clear_all() -> None:
    """Start every count again (tests)."""
    for allowance in _ALL:
        allowance.clear()


# -- The rules, one function each, so that a route says what it asks -------
#
# A rule that is a count takes the count as a function: it is made only when
# the rule applies, since counting can mean reading files. Where a rule has
# both, the count is asked first, so that a request it refuses uses up
# nothing of the day's allowance.

def counting() -> bool:
    """Whether anything is counted here: only where the server knows who is
    asking."""
    return config.auth_required()


def _count(current: Callable[[], int], limit: int, sentence: str) -> None:
    if limit > 0:
        check_count(current(), limit, sentence)


def may_fetch_picture(user_id: Optional[str]) -> None:
    """Before a picture is fetched for a team icon. The day is asked first
    and counted last: a request it refuses uses none of the minute, and one
    that the minute refuses none of the day."""
    if not counting() or not user_id:
        return
    IMAGE_FETCHES_A_DAY.check(user_id, config.IMAGE_FETCHES_PER_USER_PER_DAY)
    IMAGE_FETCHES_A_MINUTE.take(user_id, config.IMAGE_FETCHES_PER_USER_PER_MINUTE)
    IMAGE_FETCHES_A_DAY.take(user_id, config.IMAGE_FETCHES_PER_USER_PER_DAY)


def may_write_game(user_id: Optional[str]) -> None:
    """Before a version of a game is stored: has this account added its
    day's worth? What a save added is counted afterwards (``wrote_game``), so
    the one that passes the limit is still stored and the next is refused."""
    if not counting() or not user_id:
        return
    GAME_BYTES.check(user_id, config.GAME_BYTES_PER_USER_PER_DAY)


def wrote_game(user_id: Optional[str], grew: int) -> None:
    """After a version of a game was stored: the bytes by which the game's
    folder grew. A game keeps its newest versions and thins out the older
    ones, so in a long game a save adds little more than it removes; what
    counts is what stays on the disk, not what was sent."""
    if not counting() or not user_id:
        return
    if config.GAME_BYTES_PER_USER_PER_DAY > 0:
        GAME_BYTES.add(user_id, grew)


def may_start_game(user_id: Optional[str], games_of_team: Callable[[], int]) -> None:
    """Before a game that is not stored yet is stored for a team."""
    if not counting():
        return
    _count(games_of_team, config.MAX_GAMES_PER_TEAM,
           "This team has as many games as a team can have; delete one it no longer needs")
    if user_id:
        NEW_GAMES.take(user_id, config.NEW_GAMES_PER_USER_PER_DAY)


def may_add_player(user_id: Optional[str]) -> None:
    """Before a player record that does not exist yet is created."""
    if not counting() or not user_id:
        return
    NEW_PLAYERS.take(user_id, config.NEW_PLAYERS_PER_USER_PER_DAY)


def may_create_team(user_id: Optional[str], teams_coached: Callable[[], int]) -> None:
    """Before a team that does not exist yet is created."""
    if not counting() or not user_id:
        return
    _count(teams_coached, config.MAX_TEAMS_PER_USER,
           "This account coaches as many teams as one account can")
    NEW_TEAMS.take(user_id, config.NEW_TEAMS_PER_USER_PER_DAY)


def may_create_event(user_id: Optional[str], events_of_team: Callable[[], int]) -> None:
    """Before an event is created for a team."""
    if not counting():
        return
    _count(events_of_team, config.MAX_EVENTS_PER_TEAM,
           "This team has as many events as a team can have; delete one it no longer needs")
    if user_id:
        NEW_EVENTS.take(user_id, config.NEW_EVENTS_PER_USER_PER_DAY)


def may_create_share_link(user_id: Optional[str], live_links: Callable[[], int]) -> None:
    """Before a share link is created for a game or an event."""
    if not counting():
        return
    _count(live_links, config.MAX_SHARE_LINKS_PER_TARGET,
           "There are as many working share links here as there can be; revoke one first")
    if user_id:
        NEW_SHARE_LINKS.take(user_id, config.NEW_SHARE_LINKS_PER_USER_PER_DAY)


def may_create_invite(user_id: Optional[str], open_invites: Callable[[], int]) -> None:
    """Before an invite is created for a team."""
    if not counting():
        return
    _count(open_invites, config.MAX_OPEN_INVITES_PER_TEAM,
           "This team has as many open invites as a team can have; revoke one first")
    if user_id:
        NEW_INVITES.take(user_id, config.NEW_INVITES_PER_USER_PER_DAY)
