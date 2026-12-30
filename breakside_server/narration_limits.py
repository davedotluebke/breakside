"""
Limits on what narration may ask of a provider.

Every narration route spends the operator's money at a third party: the
three model routes (POST /api/narration/finalize, /lineup and /squads) send
a prompt to a metered model, and POST /api/narration/token mints a
credential for a metered speech service. What bounds that spending is here,
in one place, and each number in it is a setting in config.py with an
environment override:

  - the SIZE of one request: a type for every field a request model pastes
    into a prompt (a name, a jersey number, a squad name, the transcript, a
    count), each with its own bound, and ``check_prompt`` for the prompt
    they add up to;
  - the WORK one reply of the model can cause: the search for the roster
    player a misheard name most likely is has two bounds per request, one on
    what is compared and one on the time it takes (``within_name_search``),
    and only a few replies are worked out at once (``work_out``);
  - the NUMBER of requests that reach a provider: a ``Budget`` counts them
    per user and minute, per user and day, and for all users together per
    day, and a route asks it (``spend``) before it sends anything;
  - the LIFETIME of a minted speech token (``speech_token_lifetime``).

A request over a bound is refused, never cut to fit: a client that overruns
one has a bug worth seeing, and a shortened roster or transcript would be
answered as if it were the whole one. A request past a budget is refused
with a fixed sentence and a Retry-After, and nothing is sent. A budget with
a limit of 0 refuses every request, with a sentence that promises no hour.

This module is narration's own. It shares no state and no code with any
other rate limit of the API.
"""
from __future__ import annotations

import asyncio
import functools
import logging
import math
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Annotated, Dict, List, Literal, NamedTuple, Optional, Set
from weakref import WeakKeyDictionary

from fastapi import HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import Field, StringConstraints

logger = logging.getLogger(__name__)

# Dual-import pattern, mirroring the rest of the backend. One module object
# either way: the tests patch settings on it.
try:
    import config  # type: ignore
except ImportError:
    from breakside_server import config  # type: ignore


# =============================================================================
# The size of one request
# =============================================================================
#
# The request models (narration.py, narration_common.py, narration_lineup.py,
# narration_squads.py) are built from these types, so a field cannot be added
# to a prompt without choosing a bound for it: test_narration_bounds.py walks
# the models and fails on a string, a list or a number that has none.

def _text(max_chars: int):
    return Annotated[str, StringConstraints(max_length=max_chars)]


# What the coach said.
Transcript = _text(config.NARRATION_MAX_TRANSCRIPT_CHARS)
# A player's name or nickname, wherever a request names a player.
PlayerName = _text(config.NARRATION_MAX_NAME_CHARS)
# A jersey number, as text ("7", "00").
JerseyNumber = _text(config.NARRATION_MAX_NUMBER_CHARS)
# What the coach calls a squad.
SquadName = _text(config.NARRATION_MAX_SQUAD_NAME_CHARS)
# The id and the type of an event the live pass recorded, and its summary.
EventRef = _text(config.NARRATION_MAX_EVENT_REF_CHARS)
EventSummary = _text(config.NARRATION_MAX_EVENT_SUMMARY_CHARS)
# A gender group ("FMP", "MMP", "Unknown"). Only the two group words ever
# reach a prompt; the bound keeps the field from carrying anything else.
GenderGroup = _text(16)
# A score, a point number, a line size: small and never negative. A bound on
# a number is a bound on its digits in the prompt.
Count = Annotated[int, Field(ge=0, le=999)]

# The two squads of a scrimmage. A request names no other.
SquadKey = Literal["X", "Y"]

# How many players a request may list: the line or the active roster, and
# everyone the squad picker shows. A list of names drawn from a roster (the
# previous lineup, the current selection, a squad) can be no longer than it.
MAX_NAME_CHARS = config.NARRATION_MAX_NAME_CHARS
MAX_ROSTER_PLAYERS = config.NARRATION_MAX_ROSTER_PLAYERS
MAX_SQUAD_ROSTER_PLAYERS = config.NARRATION_MAX_SQUAD_ROSTER_PLAYERS
MAX_PROVISIONAL_EVENTS = config.NARRATION_MAX_PROVISIONAL_EVENTS

LineupNames = Annotated[List[PlayerName], Field(max_length=MAX_ROSTER_PLAYERS)]
SquadNames = Annotated[List[PlayerName], Field(max_length=MAX_SQUAD_ROSTER_PLAYERS)]

# Fixed text for a refusal: the caller is told what happened in the server's
# own words, the same words every time.
PROMPT_TOO_LARGE = "This narration request is too large."


def check_prompt(prompt: str) -> None:
    """Refuse a prompt that is larger than one request may send.

    Counted in bytes of UTF-8, after the prompt is built: whatever a request
    carried, and however a field was spelled into the prompt, this is what
    would go to the model. Read from config at call time, like the budgets.

    Raises:
        HTTPException 413: the prompt is over NARRATION_MAX_PROMPT_BYTES
    """
    if len(prompt.encode("utf-8")) > config.NARRATION_MAX_PROMPT_BYTES:
        raise HTTPException(status_code=413, detail=PROMPT_TOO_LARGE)


# =============================================================================
# How much work one reply of the model can cause
# =============================================================================
#
# The request is bounded field by field, but what the server does next is
# driven by the model's reply: every name in it that is not on the roster as
# written is compared with every name on the roster, to find the one player
# it most likely is (narration_common._closest_roster_name). A reply can
# hold far more names than a coach says in one breath, and longer ones. So
# the comparing has two bounds per request, and a reply that asks for more
# than either is not worked out: the route answers as it does for a failed
# model call.
#
#   NARRATION_MAX_NAME_SEARCH_WORK bounds what is compared, and is looked at
#   before it is: a comparison counts as its two lengths multiplied, each
#   taken as eight at least. The same reply is stopped at the same place
#   every time, on any machine.
#
#   NARRATION_MAX_NAME_SEARCH_MS bounds the time. The count above does not:
#   what difflib takes for a pair follows the product of the lengths only
#   when the letters vary. For names that repeat a letter or two it grows
#   faster than that, and a unit costs about ten times what it does for
#   ordinary names (measured on a laptop: 0.4 to 0.5 microseconds against
#   0.05). What is measured is the processor time of the thread the reply is
#   worked out in, so a request is not charged for what other requests do.

class NameSearchTooLarge(RuntimeError):
    """A reply asked for more closest-name searching than one request may do."""


def _thread_ms() -> float:
    """Processor time this thread has used, in milliseconds. Its own name so
    a test can set the time."""
    return time.thread_time() * 1000


class NameSearch:
    """The closest-name searching done so far for one request, in the units
    described above, and when it began. The time is the thread's own, so a
    search is measured in the thread that does it."""

    def __init__(self):
        self.work = 0
        self.started_ms = _thread_ms()


_name_search: ContextVar[Optional[NameSearch]] = ContextVar("narration_name_search", default=None)


@contextmanager
def name_search():
    """Measure the closest-name searching done inside this block together,
    from nothing, and stop it at either bound."""
    search = NameSearch()
    token = _name_search.set(search)
    try:
        yield search
    finally:
        _name_search.reset(token)


def within_name_search(derive):
    """Decorator for a route's derivation (the function that turns a reply
    of the model into the answer): everything it looks up is one request's
    worth, measured together."""
    @functools.wraps(derive)
    def bounded(*args, **kwargs):
        with name_search():
            return derive(*args, **kwargs)
    return bounded


def count_name_search(heard_forms, candidates) -> None:
    """Count, before it is done, the comparing of the forms of one heard
    name with the names of one player. Outside a ``name_search`` block (a
    test of one helper) nothing is counted.

    Every form is compared with every candidate, so the sum over the pairs
    is the product of the two sums. The 64 stands for getting the player's
    names ready, which costs about one short comparison whatever they are.

    Raises:
        NameSearchTooLarge: the request is past NARRATION_MAX_NAME_SEARCH_WORK,
            or past NARRATION_MAX_NAME_SEARCH_MS already
    """
    search = _name_search.get()
    if search is None:
        return
    search.work += 64 + (sum(max(len(form), 8) for form in heard_forms)
                         * sum(max(len(name), 8) for name in candidates))
    if search.work > config.NARRATION_MAX_NAME_SEARCH_WORK:
        raise NameSearchTooLarge(
            f"NARRATION_MAX_NAME_SEARCH_WORK, {config.NARRATION_MAX_NAME_SEARCH_WORK} units")
    check_name_search_time()


def check_name_search_time() -> None:
    """Stop the search when it has used up its time. ``count_name_search``
    looks once for each player, and the search again before each form of the
    heard name: one entry of a reply can be many long words, and all of them
    against one player can take longer than the whole allowance.

    Raises:
        NameSearchTooLarge: the request is past NARRATION_MAX_NAME_SEARCH_MS
    """
    search = _name_search.get()
    if search is None:
        return
    if _thread_ms() - search.started_ms > config.NARRATION_MAX_NAME_SEARCH_MS:
        raise NameSearchTooLarge(
            f"NARRATION_MAX_NAME_SEARCH_MS, {config.NARRATION_MAX_NAME_SEARCH_MS} ms")


# The derivations under way, for each event loop (the server has one; the
# test suite starts many, and a semaphore belongs to the loop it first waits
# in).
_derivations: "WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]" = WeakKeyDictionary()


async def work_out(derive, *args):
    """Run a route's derivation in a worker thread, at most
    NARRATION_DERIVATIONS_AT_ONCE of them at a time.

    In a thread, because how long it takes follows the model's reply, and the
    event loop serves every other request meanwhile. A few at a time, because
    the pool those threads come from is the one the rest of the API saves its
    files in. The wait is on the event loop and holds no thread; a derivation
    is over soon (the bounds above), so whoever waits is served, in the order
    they came, and is not refused.
    """
    loop = asyncio.get_running_loop()
    turns = _derivations.get(loop)
    if turns is None:
        turns = _derivations[loop] = asyncio.Semaphore(config.NARRATION_DERIVATIONS_AT_ONCE)
    async with turns:
        return await run_in_threadpool(derive, *args)


# =============================================================================
# How many requests reach a provider
# =============================================================================
#
# A Budget counts what a route is about to send to its provider, three ways:
# per user and minute, per user and day, and for all users together per day.
# The last is the ceiling, and it fails closed: once it is reached the route
# answers with a refusal and sends nothing, whoever asks.
#
# The counts are kept in memory and nowhere else, so they are the counts of
# one process. The API runs with one worker by default, and then they are the
# whole truth; started with more, each worker keeps its own and every limit
# is multiplied by their number. A restart forgets them, which can only make
# the server more generous, and only for the minute and the day in progress.
#
# Windows are cut from the clock: a minute is a clock minute and a day is a
# UTC day, and a new one starts from nothing. That keeps one number per user
# counted in the window in progress and nothing older, and it makes "when
# does it work again" a plain answer (the Retry-After header). It also means
# that the end of one window and the start of the next are counted apart: a
# stretch that straddles the boundary can hold up to twice a limit.
#
# What is counted is a request about to be sent, whatever the provider then
# answers: a call that fails at the provider is not given back. A request
# that is refused is not counted.

MINUTE = 60
DAY = 24 * 60 * 60

# Fixed text for the refusals. The app shows the sentence to the coach, so
# these are sentences a coach can act on, and inside what the app takes for a
# sentence: 300 characters at most, no brackets of JSON or markup. The day that
# is counted is a UTC day, which ends in the afternoon or the evening for a
# coach in the Americas: the two daily sentences say when, and do not say
# "today".
TOO_FAST = "Too many narrations in a short time. Wait a minute and try again."
DAY_REACHED = (
    "This account has reached its narration limit for the day. Narration is back at 00:00 UTC."
)
CLOSED_FOR_THE_DAY = (
    "Narration has reached its limit for the day for all users. It is back at 00:00 UTC."
)
# A limit of 0 is no limit that was reached, and no hour ends it.
TURNED_OFF = "Narration is turned off on the server."


def _now() -> float:
    """The clock the windows are cut from. Its own name so a test can set
    the time."""
    return time.time()


class Refusal(NamedTuple):
    limit: str                  # "off" | "all-day" | "user-day" | "user-minute"
    detail: str                 # the fixed sentence for the caller
    retry_after: Optional[int]  # seconds until that count starts again; None when none will


class _Window:
    """Counts per key within the window of ``seconds`` that the clock is in.
    A new window starts from nothing."""

    def __init__(self, seconds: int):
        self.seconds = seconds
        self._index: Optional[int] = None
        self._counts: Dict[str, int] = {}
        self._noted: Set[str] = set()

    def _roll(self, now: float) -> None:
        index = int(now // self.seconds)
        if index != self._index:
            self._index = index
            self._counts = {}
            self._noted = set()

    def count(self, key: str, now: float) -> int:
        self._roll(now)
        return self._counts.get(key, 0)

    def add(self, key: str, now: float) -> int:
        self._roll(now)
        self._counts[key] = self._counts.get(key, 0) + 1
        return self._counts[key]

    def seconds_left(self, now: float) -> int:
        return max(1, math.ceil(self.seconds - now % self.seconds))

    def first_time(self, key: str, now: float) -> bool:
        """True once per key and window: for saying a thing in the log once
        and not on every refused request."""
        self._roll(now)
        if key in self._noted:
            return False
        self._noted.add(key)
        return True


class Budget:
    """Requests of one kind, counted on their way to a provider.

    The three limits are named, not given: each is the name of a setting in
    config.py, read on every request, so a test (or a future reload) changes
    a limit by changing the setting.
    """

    # The one key the ceiling is counted under.
    _ALL = "all users"

    def __init__(self, what: str, per_user_per_minute: str, per_user_per_day: str, per_day: str):
        self.what = what
        self._settings = (per_user_per_minute, per_user_per_day, per_day)
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        """Forget every count, as a restart does."""
        with self._lock:
            self._user_minute = _Window(MINUTE)
            self._user_day = _Window(DAY)
            self._all_day = _Window(DAY)

    def _refusal(self, user_id: str, now: float) -> Optional[Refusal]:
        """Why a request by this user is refused right now, or None. The most
        lasting reason is the one given: turned off, closed for everyone,
        then this account's day, then its minute."""
        limits = [getattr(config, name) for name in self._settings]
        if 0 in limits:
            if self._all_day.first_time("off", now):
                logger.warning("narration: %s are turned off: %s is 0",
                               self.what, self._settings[limits.index(0)])
            return Refusal("off", TURNED_OFF, None)
        per_minute, per_user_day, per_day = limits
        if self._all_day.count(self._ALL, now) >= per_day:
            if self._all_day.first_time("closed", now):
                logger.warning(
                    "narration: %s reached the daily limit for all users (%d); "
                    "refusing until the next UTC day", self.what, per_day)
            return Refusal("all-day", CLOSED_FOR_THE_DAY, self._all_day.seconds_left(now))
        if self._user_day.count(user_id, now) >= per_user_day:
            if self._user_day.first_time(user_id, now):
                logger.warning("narration: %s refused for user %s: daily limit (%d) reached",
                               self.what, user_id, per_user_day)
            return Refusal("user-day", DAY_REACHED, self._user_day.seconds_left(now))
        if self._user_minute.count(user_id, now) >= per_minute:
            if self._user_minute.first_time(user_id, now):
                logger.info("narration: %s refused for user %s: per-minute limit (%d) reached",
                            self.what, user_id, per_minute)
            return Refusal("user-minute", TOO_FAST, self._user_minute.seconds_left(now))
        return None

    def refusal(self, user_id: str) -> Optional[Refusal]:
        """Whether a request by this user would be refused right now. Counts
        nothing."""
        now = _now()
        with self._lock:
            return self._refusal(user_id, now)

    def take(self, user_id: str) -> Optional[Refusal]:
        """Count one request by this user, on all three counts, or count
        nothing and say why it is refused."""
        now = _now()
        with self._lock:
            refusal = self._refusal(user_id, now)
            if refusal is not None:
                return refusal
            self._user_minute.add(user_id, now)
            self._user_day.add(user_id, now)
            total = self._all_day.add(self._ALL, now)
        per_day = getattr(config, self._settings[2])
        if total == (per_day * 4) // 5:
            # Once a day at most, and before anybody is refused: the figure
            # to look at when deciding whether the limit still fits real use.
            logger.warning("narration: %s today: %d of the %d allowed for all users",
                           self.what, total, per_day)
        return None


def _user_id(user: Optional[dict]) -> str:
    return str((user or {}).get("id") or "")


def _too_many(refusal: Refusal) -> HTTPException:
    headers = None if refusal.retry_after is None else {"Retry-After": str(refusal.retry_after)}
    return HTTPException(status_code=429, detail=refusal.detail, headers=headers)


def spend(budget: Budget, user: Optional[dict]) -> None:
    """Count one request that ``user`` is about to send to a provider, or
    refuse it. Call it last, when nothing else can stop the request.

    Raises:
        HTTPException 429: a limit of ``budget`` is reached, or is 0; nothing
            was counted
    """
    refusal = budget.take(_user_id(user))
    if refusal is not None:
        raise _too_many(refusal)


def require_room(budget: Budget, user: Optional[dict]) -> None:
    """Refuse when a request of this kind by ``user`` would be refused right
    now, without counting one.

    Raises:
        HTTPException 429: a limit of ``budget`` is reached, or is 0
    """
    refusal = budget.refusal(_user_id(user))
    if refusal is not None:
        raise _too_many(refusal)


# Model calls: POST /api/narration/finalize, /lineup and /squads share it.
model_calls = Budget(
    "model calls",
    "NARRATION_MODEL_CALLS_PER_USER_PER_MINUTE",
    "NARRATION_MODEL_CALLS_PER_USER_PER_DAY",
    "NARRATION_MODEL_CALLS_PER_DAY",
)


# Speech tokens: POST /api/narration/token.
speech_tokens = Budget(
    "speech tokens",
    "NARRATION_SPEECH_TOKENS_PER_USER_PER_MINUTE",
    "NARRATION_SPEECH_TOKENS_PER_USER_PER_DAY",
    "NARRATION_SPEECH_TOKENS_PER_DAY",
)


def reset() -> None:
    """Forget everything a restart forgets: every count of every budget, and
    that the provider refused a lifetime (the test suite, between tests)."""
    global _lifetime_refused
    model_calls.reset()
    speech_tokens.reset()
    _lifetime_refused = False


# =============================================================================
# How long a speech token lasts
# =============================================================================

# Whether the provider has refused a mint that named a lifetime and taken the
# same one without it. Kept for the life of the process.
_lifetime_refused = False


def speech_token_lifetime() -> Optional[Dict[str, object]]:
    """The ``expires_after`` of a minted speech token: the time, counted
    from its creation, in which it can open a session at the provider. None
    is to send none, and the provider's own default then holds: the setting
    is 0, or the provider has refused one (``lifetime_was_refused``).

    The token is handed to a browser, so it is good for as long as the app
    needs to open its one session and no longer. A session that has started
    is not ended by its token running out.
    """
    if _lifetime_refused or not config.NARRATION_SPEECH_TOKEN_SECONDS:
        return None
    return {"anchor": "created_at", "seconds": config.NARRATION_SPEECH_TOKEN_SECONDS}


def lifetime_was_refused() -> bool:
    """Send no lifetime from here on. True the first time it is said, so
    that the caller logs it once."""
    global _lifetime_refused
    first, _lifetime_refused = not _lifetime_refused, True
    return first
