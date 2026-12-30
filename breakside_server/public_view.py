"""
What someone holding a share link may see of a stored game or event.

The share endpoints take no sign-in: anyone holding a forwarded link gets
these payloads. They used to return the stored game document verbatim, which
published a great deal more than the viewer renders: per-player gender
markers (``rosterSnapshot[].gender``, and ``pullerGender`` on every pull
event), jersey numbers, the free-text event ``description`` that the app
auto-fills as "Sub: <names> in for <names>", ``calledByName``, the whole
roster including players who never took the field, and ``pendingNextLine``
(the line a coach has queued but not yet called, plus their display name).
Ultimate rosters routinely include minors, so this is personal data about
identifiable people who are not users of the app and never agreed to it.

Two rules follow, and both are allowlists on purpose.

**Which fields.** ``pendingNextLine`` became public simply by being added to
the game model later; nobody decided to publish it. A field that is not
named below cannot leak no matter what gets added upstream, and
``test_shares.py`` pins the exact key set so a future addition fails a test
instead of quietly shipping.

**Which form.** A stored game is whatever a client sent. A page that shows
it to the public must not pass on a value in a form nobody meant: a score is
a whole number, a name is a line of text of limited length, a time is a
number or a short text, a position is a pair of numbers. A value in any
other form is published as nothing (``null``, or 0 for a score), and a
point, possession, play or roster entry that is not an object is left out.
A game in a form nobody foresaw therefore gives a page with holes in it, not
an error and not somebody's markup.

This module is pure: no storage, no web framework. That keeps the rules
testable on their own and lets the same code be run over stored documents
to see what it would change before a new version of it ships.
"""
import math
from typing import Any, Dict, List, Optional

try:  # Both import modes: `uvicorn main:app` from this directory, and the package.
    import config
except ImportError:  # pragma: no cover - which branch runs depends on how the app is started
    from breakside_server import config


# -----------------------------------------------------------------------------
# Which fields
# -----------------------------------------------------------------------------

PUBLIC_GAME_FIELDS = (
    "team", "opponent", "scores", "gameStartTimestamp", "gameEndTimestamp",
)
# Game info (store/gameInfo.js): game-to score, caps, scheduled start, field.
# A coach fills these in *for* spectators, and none names a person. Each is
# published only when set and of the expected type, so a blank one is absent
# and a malformed one cannot carry anything else out.
PUBLIC_GAME_INFO_INT_FIELDS = ("gameTo", "softCapMinutes", "hardCapMinutes")
PUBLIC_GAME_INFO_STR_FIELDS = {"scheduledStart": 40, "fieldName": 40}
# The point clock's stop reason ("timeout" / "injury" / "manual", else null):
# what lets the viewer's badge say Timeout or Injury and clear it when play
# restarts. Always emitted, null included, so the viewer can tell "running"
# from "this backend does not publish it".
PUBLIC_CLOCK_STOP_REASONS = ("timeout", "injury", "manual")
# startingPosition / the timestamps / startedAt feed the viewer's replay
# (docs/replay-viewer-plan.md): who pulled, when each play happened, how
# long a point took. None of it names a person.
PUBLIC_POINT_FIELDS = (
    "players", "winner", "totalPointTime", "startingPosition",
    "startTimestamp", "endTimestamp",
)
PUBLIC_POSSESSION_FIELDS = ("offensive", "set", "startedAt")
PUBLIC_ROSTER_FIELDS = ("id", "name", "nickname")

# Named event fields. The *Id variants stay because the viewer falls back to
# them when the display name is absent, and they cost nothing in privacy
# terms: an id is ``{sanitized-name}-{hash}``, so it carries the same name the
# adjacent ``thrower``/``receiver``/``defender``/``puller`` field already does.
# Boolean ``*_flag`` keys are carried through separately (see below): they are
# what the play-by-play is made of. ``from``/``to`` (field positions),
# ``at`` (epoch ms) and ``hang`` (pull hang time) are what the viewer's
# replay animates: a spot on the pitch and a clock, not personal data.
# Everything else is dropped, which is what removes ``description``,
# ``calledBy``/``calledByName`` and ``pullerGender``.
PUBLIC_EVENT_FIELDS = (
    "type", "quality",
    "thrower", "receiver", "defender", "puller",
    "throwerId", "receiverId", "defenderId", "pullerId",
    "from", "to", "at", "hang",
)
EVENT_NAME_FIELDS = ("thrower", "receiver", "defender", "puller")
EVENT_ID_FIELDS = ("throwerId", "receiverId", "defenderId", "pullerId")

# "Tournament" to keep clear of PUBLIC_EVENT_FIELDS above, which is the
# allowlist for play-by-play events.
PUBLIC_TOURNAMENT_FIELDS = ("name", "phases", "status")

# A spot on the field: two numbers. The app writes ``x`` and ``y`` (how far
# along and across the field, as fractions); ``l`` and ``w`` are the same
# spot in yards, which older games hold.
POSITION_KEYS = ("l", "w", "x", "y")

# The length of a word the app picks from a fixed list (a play's type, who
# won a point, an event's status), and of a time written as text.
WORD_CHARS = 40
TIME_CHARS = 40


# -----------------------------------------------------------------------------
# Which form
# -----------------------------------------------------------------------------

def text(value: Any, limit: int, otherwise: Optional[str] = None) -> Optional[str]:
    """``value`` if it is text, cut to ``limit`` characters; else ``otherwise``."""
    return value[:limit] if isinstance(value, str) else otherwise


def number(value: Any) -> Optional[float]:
    """``value`` if it is a number a clock or a field could hold; else None.
    ``True`` is not a number, and neither is anything that is not finite or
    is too large to be a time in milliseconds."""
    if type(value) is int:
        return value if abs(value) < 10 ** 15 else None
    if type(value) is float:
        return value if math.isfinite(value) and abs(value) < 1e15 else None
    return None


def count(value: Any) -> int:
    """A score as stored, if it is a whole number (and not ``True``); else 0."""
    return value if type(value) is int and 0 <= value < 10 ** 6 else 0


def moment(value: Any) -> Any:
    """A time as stored: text (an ISO date and time) or a number (epoch
    milliseconds). Anything else is no time."""
    if isinstance(value, str):
        return value[:TIME_CHARS]
    return number(value)


def position(value: Any) -> Optional[Dict[str, float]]:
    """A spot on the field as stored: its numbers and nothing else."""
    if not isinstance(value, dict):
        return None
    return {key: value[key] for key in POSITION_KEYS
            if key in value and number(value[key]) is not None}


def _objects(value: Any) -> List[dict]:
    """The objects in a stored list. Whatever else is in it, or a value that
    is not a list at all, has nothing to show."""
    return [entry for entry in value if isinstance(entry, dict)] if isinstance(value, list) else []


def public_scores(value: Any) -> Dict[str, int]:
    scores = value if isinstance(value, dict) else {}
    return {"team": count(scores.get("team")), "opponent": count(scores.get("opponent"))}


def public_event(event: dict) -> dict:
    out: Dict[str, Any] = {}
    for key in PUBLIC_EVENT_FIELDS:
        if key not in event:
            continue
        value = event[key]
        if key in EVENT_NAME_FIELDS:
            out[key] = text(value, config.MAX_NAME_CHARS)
        elif key in EVENT_ID_FIELDS:
            out[key] = text(value, config.MAX_ID_CHARS)
        elif key in ("from", "to"):
            out[key] = position(value)
        elif key in ("at", "hang"):
            out[key] = number(value)
        else:  # type, quality
            out[key] = text(value, WORD_CHARS)
    # Every play-by-play qualifier is a boolean flag; requiring the bool type
    # keeps this from becoming a hole if a future "<something>_flag" arrives
    # holding a string or an object.
    out.update({
        k: v for k, v in event.items()
        if isinstance(k, str) and k.endswith("_flag") and isinstance(v, bool)
    })
    return out


def public_possession(possession: dict) -> dict:
    out: Dict[str, Any] = {}
    if "offensive" in possession:
        value = possession["offensive"]
        out["offensive"] = value if isinstance(value, bool) else None
    if "set" in possession:
        out["set"] = text(possession["set"], config.MAX_NAME_CHARS)
    if "startedAt" in possession:
        out["startedAt"] = moment(possession["startedAt"])
    out["events"] = [public_event(e) for e in _objects(possession.get("events"))]
    return out


def public_point(point: dict) -> dict:
    out: Dict[str, Any] = {}
    if "players" in point:
        players = point["players"]
        # A player on the line is named by ID in current games and by name
        # in older ones: text either way.
        out["players"] = (
            [p[:config.MAX_ID_CHARS] for p in players if isinstance(p, str)]
            if isinstance(players, list) else None
        )
    for key in ("winner", "startingPosition"):
        if key in point:
            out[key] = text(point[key], WORD_CHARS)
    if "totalPointTime" in point:
        out["totalPointTime"] = number(point["totalPointTime"])
    for key in ("startTimestamp", "endTimestamp"):
        if key in point:
            out[key] = moment(point[key])
    out = {key: out[key] for key in PUBLIC_POINT_FIELDS if key in out}  # the order it always had
    reason = point.get("clockStopped")
    out["clockStopped"] = reason if isinstance(reason, str) and reason in PUBLIC_CLOCK_STOP_REASONS else None
    out["possessions"] = [public_possession(p) for p in _objects(point.get("possessions"))]
    return out


def referenced_player_keys(points: Any) -> set:
    """Every player id or name the play-by-play actually mentions.

    Used to keep bench players who never appeared in this game out of a public
    payload entirely. Points reference players by id in current games and by
    name in older ones, so both spellings are collected. Only text counts: a
    value of another form names nobody.
    """
    seen = set()
    for point in _objects(points):
        players = point.get("players")
        for p in players if isinstance(players, list) else []:
            if isinstance(p, str) and p:
                seen.add(p)
        for possession in _objects(point.get("possessions")):
            for event in _objects(possession.get("events")):
                for field in EVENT_NAME_FIELDS + EVENT_ID_FIELDS:
                    value = event.get(field)
                    if isinstance(value, str) and value:
                        seen.add(value)
    return seen


def public_roster_entry(player: dict) -> dict:
    out = {}
    for key in PUBLIC_ROSTER_FIELDS:
        if key in player:
            limit = config.MAX_ID_CHARS if key == "id" else config.MAX_NAME_CHARS
            out[key] = text(player[key], limit)
    return out


def public_game_view(game: Any) -> dict:
    """Project a stored game down to what an anonymous share visitor may see."""
    if not isinstance(game, dict):
        game = {}
    points = _objects(game.get("points"))

    view: Dict[str, Any] = {}
    for key in ("team", "opponent"):
        if key in game:
            view[key] = text(game[key], config.MAX_NAME_CHARS, "Unknown")
    if "scores" in game:
        view["scores"] = public_scores(game["scores"])
    for key in ("gameStartTimestamp", "gameEndTimestamp"):
        if key in game:
            view[key] = moment(game[key])
    for key in PUBLIC_GAME_INFO_INT_FIELDS:
        value = game.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and 0 < value < 1000:
            view[key] = value
    for key, max_len in PUBLIC_GAME_INFO_STR_FIELDS.items():
        value = game.get(key)
        if isinstance(value, str) and value.strip():
            view[key] = value.strip()[:max_len]
    view["points"] = [public_point(p) for p in points]

    # Only emit rosterSnapshot when the stored game has one, so a legacy game
    # without it still reads as legacy to the viewer.
    snapshot = game.get("rosterSnapshot")
    if isinstance(snapshot, dict):
        referenced = referenced_player_keys(points)
        view["rosterSnapshot"] = {
            "players": [
                public_roster_entry(p)
                for p in _objects(snapshot.get("players"))
                if referenced & {v for v in (p.get("id"), p.get("name"), p.get("nickname"))
                                 if isinstance(v, str)}
            ]
        }

    return view


def public_tournament_view(event: Any) -> dict:
    """What a link to an event shows of the event itself: its name, its
    phases and whether it is open."""
    if not isinstance(event, dict):
        event = {}
    view: Dict[str, Any] = {}
    if "name" in event:
        view["name"] = text(event["name"], config.MAX_NAME_CHARS, "Unknown")
    phases = event.get("phases")
    view["phases"] = [
        phase[:config.MAX_PHASE_CHARS] for phase in phases if isinstance(phase, str)
    ][:config.MAX_EVENT_PHASES] if isinstance(phases, list) else []
    if "status" in event:
        view["status"] = text(event["status"], WORD_CHARS)
    return view
