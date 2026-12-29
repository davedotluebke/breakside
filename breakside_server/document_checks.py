"""
What the server takes in the documents a client sends.

A game, a team, a player or an event arrives as one whole JSON document and
is stored much as sent, so its shape is settled here, once, before anything
is written. Two rules run through all of it.

**A wrong type where the server reads is refused.** ``points`` that is not a
list, a name that is an object: nothing can be made of these, and code
further on (listing games, building the index, a public share page) would
fail on them later, for other people too. ``Refused`` carries the reason and
a route answers it with 400.

**Length is never a reason to refuse, and neither is a field the server can
do without.** The app's offline queue re-sends whole documents, tries a few
times and then sets the change aside, so refusing a game over one long name
would lose the game. A value over its limit is cut to it; an optional field
in a form that cannot be used is left out. Each such repair is reported as a
note for the log, naming the field and the lengths and never the value.

The limits are settings (``config.MAX_...``). Nothing in this module touches
storage or the web framework, so the same code can be run over documents
that are already stored to see what it would make of them.
"""
import re
import unicodedata
from typing import Any, List, Optional

try:
    import config
    from validation import INHERITED_NAMES, is_valid_id
except ImportError:  # imported as breakside_server.document_checks
    from breakside_server import config
    from breakside_server.validation import INHERITED_NAMES, is_valid_id


class Refused(ValueError):
    """A document the server will not take. ``detail`` names the field and
    the rule, not the value, and is safe to send back to the client."""

    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


# The values the app writes for a player's gender (store/models.js).
PLAYER_GENDERS = ("MMP", "FMP", "Unknown")

# Where a game's event names a player: by display name in older games, by ID
# since, and often both.
EVENT_PLAYER_FIELDS = (
    "thrower", "receiver", "defender", "puller",
    "throwerId", "receiverId", "defenderId", "pullerId",
)

# A team's icon as the app stores it: an image inlined in the document.
_INLINE_IMAGE_RE = re.compile(
    r"data:image/(?:png|jpeg|gif|webp);base64,[A-Za-z0-9+/]+={0,2}"
)


# =============================================================================
# Whole documents: nesting, and keys no document needs
# =============================================================================

def depth_of(value: Any, stop_after: Optional[int] = None) -> int:
    """How deeply ``value`` is nested: 0 for a number or a string, 1 for
    ``{"a": 1}`` or ``[1]``, 2 for ``{"a": [1]}``.

    Walks with a list of its own instead of calling itself, so a document
    nested a thousand deep is measured, not crashed on. With ``stop_after``
    it returns as soon as that depth is passed.
    """
    deepest = 0
    pending = [(value, 0)]
    while pending:
        item, level = pending.pop()
        if isinstance(item, dict):
            children = item.values()
        elif isinstance(item, list):
            children = item
        else:
            continue
        level += 1
        if level > deepest:
            deepest = level
            if stop_after is not None and deepest > stop_after:
                return deepest
        for child in children:
            if isinstance(child, (dict, list)):
                pending.append((child, level))
    return deepest


def check_depth(value: Any, what: str = "The request body") -> None:
    """Refuse a document nested more deeply than ``config.MAX_JSON_DEPTH``."""
    limit = config.MAX_JSON_DEPTH
    if depth_of(value, stop_after=limit) > limit:
        raise Refused(f"{what} is nested too deeply (at most {limit} levels)")


def drop_inherited_keys(value: Any) -> int:
    """Remove, anywhere inside ``value``, every object key that is one of
    ``INHERITED_NAMES``. In place; returns how many were removed.

    No document the app writes has such a key. One that did would, once it
    reached another device, be read there as part of the object's own
    machinery instead of as data.
    """
    removed = 0
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            for key in [k for k in item if k in INHERITED_NAMES]:
                del item[key]
                removed += 1
            children = item.values()
        elif isinstance(item, list):
            children = item
        else:
            continue
        for child in children:
            if isinstance(child, (dict, list)):
                pending.append(child)
    return removed


# =============================================================================
# Text
# =============================================================================

def clean_line(value: str) -> str:
    """One line of text for display: control characters (line breaks and
    tabs among them) taken out, then the white space at both ends."""
    if not value.isprintable():
        value = "".join(ch for ch in value if unicodedata.category(ch) != "Cc")
    return value.strip()


def _cut(value: str, limit: int, field: str, notes: List[str]) -> str:
    if len(value) <= limit:
        return value
    notes.append(f"{field} cut from {len(value)} to {limit} characters")
    return value[:limit]


def clean_display_name(value: Any) -> Optional[str]:
    """A signed-in user's display name as it may be stored and shown, or
    None when ``value`` has no name in it (not text, or nothing left)."""
    if not isinstance(value, str):
        return None
    cleaned = clean_line(value)[:config.MAX_NAME_CHARS].rstrip()
    return cleaned or None


def _name_field(document: dict, field: str, what: str, notes: List[str],
                stored: Optional[dict]) -> None:
    """Settle ``document[field]``, the name of a team, player or event.

    Text is required: anything else is refused. It is cleaned and cut to the
    limit. A name that is missing or comes out empty is refused for a new
    record (``stored`` is None) and, for an existing one, replaced by the
    name it already has, so that the rest of the edit is kept.
    """
    value = document.get(field)
    if value is not None and not isinstance(value, str):
        raise Refused(f"{what} {field} must be text")
    cleaned = _cut(clean_line(value or ""), config.MAX_NAME_CHARS, field, notes).rstrip()
    if not cleaned:
        kept = stored.get(field) if isinstance(stored, dict) else None
        if not isinstance(kept, str) or not kept.strip():
            raise Refused(f"{what} {field} is required")
        notes.append(f"{field} was empty; the stored one is kept")
        cleaned = kept
    document[field] = cleaned


def _optional_text(document: dict, field: str, what: str, limit: int,
                   notes: List[str]) -> None:
    """Settle an optional line of text: absent or null stays as it is, text
    is cleaned and cut, anything else is refused."""
    value = document.get(field)
    if value is None:
        return
    if not isinstance(value, str):
        raise Refused(f"{what} {field} must be text or null")
    document[field] = _cut(clean_line(value), limit, field, notes)


# =============================================================================
# Games
# =============================================================================

def _is_list_of(value: Any, kind: type) -> bool:
    return isinstance(value, list) and all(isinstance(entry, kind) for entry in value)


def _check_point(point: Any) -> None:
    if not isinstance(point, dict):
        raise Refused("Each point must be an object")
    players = point.get("players")
    if players is not None and not _is_list_of(players, str):
        raise Refused("A point's players must be a list of names or IDs")
    possessions = point.get("possessions")
    if possessions is None:
        return
    if not _is_list_of(possessions, dict):
        raise Refused("A point's possessions must be a list of objects")
    for possession in possessions:
        events = possession.get("events")
        if events is None:
            continue
        if not _is_list_of(events, dict):
            raise Refused("A possession's events must be a list of objects")
        for event in events:
            for field in EVENT_PLAYER_FIELDS:
                value = event.get(field)
                if value is not None and not isinstance(value, str):
                    raise Refused(f"An event's {field} must be text or null")


def _check_roster_snapshot(snapshot: Any) -> None:
    if snapshot is None:
        return
    if not isinstance(snapshot, dict):
        raise Refused("rosterSnapshot must be an object or null")
    players = snapshot.get("players")
    if players is None:
        return
    if not _is_list_of(players, dict):
        raise Refused("rosterSnapshot.players must be a list of objects")
    for player in players:
        for field in ("id", "name", "nickname"):
            value = player.get(field)
            if value is not None and not isinstance(value, str):
                raise Refused(f"A rosterSnapshot player's {field} must be text or null")


def check_game(game: Any) -> List[str]:
    """Settle the shape of a whole game document, in place, before it is
    stored. Returns the notes of what was cut or left out.

    Refused: a document that is not an object or is nested too deeply; a
    ``team`` or ``opponent`` that is present and not text; a ``teamId`` that
    is not an ID; ``points`` that is not a list of objects, or a point whose
    players, possessions or events are not the lists they should be;
    a ``rosterSnapshot``, ``scores`` or ``pendingNextLine`` that is neither
    an object nor null; a player named in an event or in the snapshot by
    anything but text.

    Repaired: ``team`` and ``opponent`` are cut to the limit; an ``eventId``
    that is not an ID and a ``phase`` that is not text are left out; keys
    that are inherited names are removed wherever they are.

    Whether the game's ``eventId`` names an event of its own team is asked by
    the caller, which can look the event up.
    """
    if not isinstance(game, dict):
        raise Refused("A game must be an object")
    check_depth(game, "The game")
    notes: List[str] = []

    removed = drop_inherited_keys(game)
    if removed:
        notes.append(f"{removed} key(s) with an inherited name removed")

    for field in ("team", "opponent"):
        if field not in game:
            continue
        value = game[field]
        if not isinstance(value, str):
            raise Refused(f"A game's {field} must be text")
        game[field] = _cut(value, config.MAX_NAME_CHARS, field, notes)

    # No team, null and "" all mean "the team this game already has" (the
    # caller keeps the stored one). Anything else has to be an ID.
    team_id = game.get("teamId")
    if team_id is not None and team_id != "" and not is_valid_id(team_id):
        raise Refused("Invalid teamId")

    if "points" in game:
        points = game["points"]
        if not isinstance(points, list):
            raise Refused("A game's points must be a list")
        for point in points:
            _check_point(point)

    _check_roster_snapshot(game.get("rosterSnapshot"))

    for field in ("scores", "pendingNextLine"):
        value = game.get(field)
        if value is not None and not isinstance(value, dict):
            raise Refused(f"A game's {field} must be an object or null")

    event_id = game.get("eventId")
    if event_id is not None and event_id != "" and not is_valid_id(event_id):
        game.pop("eventId", None)
        notes.append("eventId was not an ID and was left out")

    phase = game.get("phase")
    if phase is not None:
        if isinstance(phase, str):
            game["phase"] = _cut(phase, config.MAX_PHASE_CHARS, "phase", notes)
        else:
            game.pop("phase", None)
            notes.append("phase was not text and was left out")

    return notes


# =============================================================================
# Teams, players, events
# =============================================================================

def clean_icon(value: Any, notes: List[str]) -> Optional[str]:
    """A team's icon as it may be stored: an inlined PNG, JPEG, GIF or WebP
    within the size limit, or None. Anything else becomes None and a note;
    the team is saved without its icon instead of not being saved."""
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        notes.append("iconUrl was not text and was left out")
        return None
    if len(value) > config.MAX_ICON_CHARS:
        notes.append(f"iconUrl of {len(value)} characters is over the limit and was left out")
        return None
    if _INLINE_IMAGE_RE.fullmatch(value) is None:
        notes.append("iconUrl was not an inline image and was left out")
        return None
    return value


def check_team(team: Any, stored: Optional[dict] = None) -> List[str]:
    """Settle an inbound team document, in place. ``stored`` is the team it
    replaces, or None for a new one. Returns the notes.

    The name follows ``_name_field``. ``teamSymbol`` is text or null, cut to
    the limit. ``iconUrl`` follows ``clean_icon``. The roster has its own
    check (routers/teams.py).
    """
    if not isinstance(team, dict):
        raise Refused("A team must be an object")
    check_depth(team, "The team")
    notes: List[str] = []
    removed = drop_inherited_keys(team)
    if removed:
        notes.append(f"{removed} key(s) with an inherited name removed")
    _name_field(team, "name", "Team", notes, stored)
    _optional_text(team, "teamSymbol", "Team", config.MAX_SYMBOL_CHARS, notes)
    if "iconUrl" in team:
        team["iconUrl"] = clean_icon(team["iconUrl"], notes)
    return notes


def check_player(player: Any, stored: Optional[dict] = None) -> List[str]:
    """Settle an inbound player document, in place. ``stored`` is the player
    it replaces, or None for a new one. Returns the notes.

    The name follows ``_name_field``. ``nickname`` is text or null. ``number``
    is null, a number, or text cut to the limit. A ``gender`` that is not one
    of the values the app writes is left out.
    """
    if not isinstance(player, dict):
        raise Refused("A player must be an object")
    check_depth(player, "The player")
    notes: List[str] = []
    removed = drop_inherited_keys(player)
    if removed:
        notes.append(f"{removed} key(s) with an inherited name removed")
    _name_field(player, "name", "Player", notes, stored)
    _optional_text(player, "nickname", "Player", config.MAX_NAME_CHARS, notes)

    number = player.get("number")
    if isinstance(number, str):
        player["number"] = _cut(clean_line(number), config.MAX_JERSEY_CHARS, "number", notes)
    elif number is not None and (isinstance(number, bool) or not isinstance(number, (int, float))):
        raise Refused("Player number must be a number, text or null")

    if "gender" in player and player["gender"] not in PLAYER_GENDERS:
        del player["gender"]
        notes.append("gender was not a known value and was left out")
    return notes


def check_event(event: Any, stored: Optional[dict] = None) -> List[str]:
    """Settle an inbound event document, in place. ``stored`` is the event it
    replaces, or None for a new one. Returns the notes.

    The name follows ``_name_field``. ``phases`` is a list of text or null:
    each phase is cleaned and cut, empty ones are left out, and a list over
    the limit keeps its first entries.
    """
    if not isinstance(event, dict):
        raise Refused("An event must be an object")
    check_depth(event, "The event")
    notes: List[str] = []
    removed = drop_inherited_keys(event)
    if removed:
        notes.append(f"{removed} key(s) with an inherited name removed")
    _name_field(event, "name", "Event", notes, stored)

    phases = event.get("phases")
    if phases is not None:
        if not _is_list_of(phases, str):
            raise Refused("Event phases must be a list of text")
        if len(phases) > config.MAX_EVENT_PHASES:
            notes.append(f"phases cut from {len(phases)} to {config.MAX_EVENT_PHASES} entries")
            phases = phases[:config.MAX_EVENT_PHASES]
        cleaned = [_cut(clean_line(p), config.MAX_PHASE_CHARS, "a phase", notes) for p in phases]
        event["phases"] = [p for p in cleaned if p]
    return notes
