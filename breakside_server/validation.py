"""
Input validation helpers for path safety.

User-supplied identifiers (game/team/player/event IDs, version timestamps,
share hashes, invite codes) and filenames flow into ``Path(...)`` joins for
file-based storage. Without validation, a value like ``../../etc/passwd`` (or
URL-encoded equivalents) escapes the intended directory. These helpers reject
such values at the API boundary.
"""
import re

from fastapi import HTTPException, status

try:
    import config
except ImportError:  # imported as breakside_server.validation
    from breakside_server import config

# A safe identifier is a non-empty run of letters, digits, underscore and
# hyphen. This covers every ID format the app generates:
#   - players/teams: ``Name-7f3a``
#   - games: ``2025-11-15_Team-D_vs_Team-F_1763235977720``
#   - version timestamps: ``2025-11-15T10-23-45`` (and counter suffixes)
#   - invite codes / share hashes: alphanumeric tokens
# Crucially it contains no ``.`` and no ``/``, so ``..`` and absolute/relative
# path escapes are rejected. Matched with ``fullmatch``: ``$`` would also
# accept a value that ends in a line break.
_ID_RE = re.compile(r"[A-Za-z0-9_-]+")

# Names every JavaScript object already has. An ID is used as a key in the
# app's lookup tables, where one of these would be found on an empty table
# and mistaken for an entry, so none of them may be an ID. Nothing the app
# generates is one: its IDs end in a hyphen and a suffix, or start with a date.
INHERITED_NAMES = frozenset((
    "__proto__", "constructor", "prototype",
    "toString", "toLocaleString", "valueOf",
    "hasOwnProperty", "isPrototypeOf", "propertyIsEnumerable",
    "__defineGetter__", "__defineSetter__",
    "__lookupGetter__", "__lookupSetter__",
))


def is_valid_id(value: str) -> bool:
    """Return True if ``value`` can be an ID: ``[A-Za-z0-9_-]+``, no longer
    than ``config.MAX_ID_CHARS``, not starting with an underscore and not one
    of ``INHERITED_NAMES``.

    The length is bounded because an ID becomes a file or directory name. A
    leading underscore is kept for the server's own files in the directories
    that hold one file per ID (``_index.json`` and the like); the stores
    refuse such an ID themselves, so it is turned away here first, as a 400.

    Non-string input is invalid rather than an error: IDs pulled from a JSON
    request body can be any JSON type, and ``{"id": 123}`` should read as a
    clean 400 from ``validate_id``, not a TypeError inside ``re.match``.
    """
    return (
        isinstance(value, str)
        and 0 < len(value) <= config.MAX_ID_CHARS
        and _ID_RE.fullmatch(value) is not None
        and not value.startswith("_")
        and value not in INHERITED_NAMES
    )


def validate_id(value: str, name: str = "id") -> str:
    """Validate a path-parameter identifier, or raise HTTP 400.

    Use this on every user-supplied value that is subsequently joined into a
    filesystem path (game_id, timestamp, player_id, team_id, event_id, share
    hash, invite code).
    """
    if not is_valid_id(value):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid {name}",
        )
    return value
