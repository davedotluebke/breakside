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
    they add up to.

A request over a bound is refused, never cut to fit: a client that overruns
one has a bug worth seeing, and a shortened roster or transcript would be
answered as if it were the whole one.
"""
from __future__ import annotations

from typing import Annotated, List, Literal

from fastapi import HTTPException
from pydantic import Field, StringConstraints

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
