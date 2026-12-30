"""
Deny-list of erased entity IDs — the thing that makes erasure *durable*.

WHY THIS EXISTS
---------------
Breakside is offline-first and its sync queue re-POSTs whole entities:
``store/sync.js`` sends ``POST /api/players`` for both create and update
("POST handles both create and update via ID"), ``POST /api/teams`` for a whole
team document, and ``POST /api/games/{id}/sync`` for a whole game.

So a second coach whose phone has not synced since an erasure will, on its next
connection, cheerfully re-create the erased player record with its original ID
and name, put that ID back on the team roster, and push a cached game whose
event log still names them. Nothing would report it. Without a server-side
guard, erasure is not a state — it is a race against every device holding a
cached copy, and on a sideline with two coaches that race is normal operation.

This module is the server's memory of what has been erased, so those writes can
be refused (players), stripped (teams), or scrubbed (game syncs).

WHAT AN ENTRY REACHES
---------------------
An erasure belongs to the teams whose documents held the player, and so does
what is remembered about it:

- The **ID** can never be given to a new player record, by anyone. In a game or
  a team document it is recognised only when that document belongs to one of
  the teams the erasure reached (``teams`` on the entry, as digests). Another
  team that sends the same ID gets its document stored as sent: the list does
  not tell a stranger who was erased elsewhere.
- A **display name** is remembered per team (``teamNames``, a digest of the
  team and the name together) and recognised only in that team's documents.
  A name is a far weaker identifier than an ID — two teams each have a "Sam" —
  so it never reaches further than the team it was erased from, and it is
  never compared with a value that sits where an ID belongs (see
  ``storage/erasure.py``). A name that is itself shaped like an ID is not
  remembered at all (``recordable_name``).

Entries written before this scoping existed have no ``teams``: their IDs are
still recognised everywhere, and their names (``playerNames``, a digest of the
bare name) only in a document that also carries the erased ID itself.

Each entry also records who asked for the erasure and when, never whom it was
about. An administrator can take an entry off the list again (``clear_player``,
``clear_team``): the list is otherwise permanent, and an entry made by mistake
would refuse that ID for good.

WHY THE IDS ARE HASHED, AND WHAT THAT DOES AND DOESN'T BUY
----------------------------------------------------------
Entity IDs embed the person's name (``Alice-7f3a``). A plaintext deny-list
would therefore be a tidy list of exactly the names just erased — recreating in
a new file the very problem the erasure solved, and one that would follow the
data into every backup. So IDs are stored as a salted SHA-256 digest and never
in the clear.

Be precise about what that is worth. This is a **verifier, not a secret store.**
The server has to answer "is this incoming ID erased?", and any function that
answers that can be run backwards by anyone holding both this file and a
candidate name — entity IDs have far too little entropy (a name plus four
characters) for a fast hash to resist a guess. What hashing buys is real but
bounded: the file is not *readable* as a list of people, a casual look at the
data directory or a leaked backup discloses nothing, and the per-installation
salt keeps digests from being comparable across installations or against a
precomputed table.

The alternative — no deny-list — means any stale device silently undoes an
erasure. That is strictly worse, so the trade is taken deliberately. If it ever
needs to be stronger, key the HMAC from an environment secret held outside the
data directory (``SUPABASE_JWT_SECRET`` is already loaded that way), which
makes filesystem access alone insufficient.

Display names — the name AND the nickname, since the app renders ``nickname ||
name`` — are hashed alongside IDs, and only when they were known at erasure
time. That is what lets a name-only reference — a line entry, an old event
with no ``*Id`` field — be recognized in an incoming write.
"""
import copy
import hashlib
import importlib
import json
import logging
import os
import re
import secrets
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Tuple

from ._config import config
from .file_utils import atomic_write_json, entity_lock

try:  # Both import modes, as for config (see _config.py).
    whole_text = importlib.import_module("document_checks").whole_text
except ImportError:
    whole_text = importlib.import_module("breakside_server.document_checks").whole_text

logger = logging.getLogger(__name__)

# Module-level so tests can patch it, matching every other storage module.
ERASED_FILE = config.DATA_DIR / "erased.json"

_LOCK_KEY = "erased-denylist"

# 2: entries carry the teams they reach and who asked; names are kept per team.
# Entries are read by their own shape, not by this number, so a file can hold
# both kinds (and a file written by an older server is still understood).
_SCHEMA_VERSION = 2

_MAPS = ("players", "playerNames", "teamNames", "teams")

# An entity ID is ``{name}-{four or more of a-z0-9}`` with no spaces in it. A
# display name of that shape could be another player's ID, and lineups in
# older game data hold IDs where newer ones hold names, so such a name is
# never remembered: it is removed when the player is erased and that is all.
_ID_SHAPED = re.compile(r"^[A-Za-z0-9_-]*-[a-z0-9]{4,}$")

# What a reader gets when there is no list. Never written and never changed.
_NO_LIST: Dict[str, Any] = {
    "version": _SCHEMA_VERSION, "salt": "",
    "players": {}, "playerNames": {}, "teamNames": {}, "teams": {},
}

# The parsed list, kept until the file changes: every game sync, team write
# and player create consults it, and parsing it each time grows with the list.
# ``(key, data)`` where key is the file's path, mtime, size and inode.
_cache: Optional[Tuple[tuple, Dict[str, Any]]] = None


def _empty() -> dict:
    return {
        "version": _SCHEMA_VERSION,
        # Per-installation, generated on first write. Not a secret (it lives
        # in this file); it stops digests being comparable across
        # installations or against a precomputed table.
        "salt": secrets.token_hex(16),
        "players": {},      # sha256(id) -> {tombstoneId, erasedAt, requestedBy, teams}
        "playerNames": {},  # sha256(name) -> tombstoneId  (entries from before names were per team)
        "teamNames": {},    # sha256(team + name) -> tombstoneId
        "teams": {},        # sha256(id) -> {erasedAt, requestedBy}
    }


def _stat_key(path: Path) -> Optional[tuple]:
    try:
        stat = path.stat()
    except OSError:
        return None
    return (str(path), stat.st_mtime_ns, stat.st_size, stat.st_ino)


def _parse(path: Path) -> Optional[dict]:
    """The list as stored, or None when the file is there but cannot be read."""
    try:
        with open(path, "r") as handle:
            data = json.load(handle)
    except (json.JSONDecodeError, OSError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    for key in _MAPS:
        if not isinstance(data.get(key), dict):
            data[key] = {}
    if not isinstance(data.get("salt"), str):
        data["salt"] = secrets.token_hex(16)
    return data


def _load() -> dict:
    """The current list, for reading. Shared between callers: never change it.

    A list that cannot be read is treated as empty, and says so in the log
    once per state of the file rather than once per request. That is the
    wrong answer for the people on it — their IDs can be re-created until it
    is repaired — but refusing every sync, team write and player create
    because one file is damaged would be a worse one.
    """
    global _cache
    path = Path(ERASED_FILE)
    key = _stat_key(path)
    if key is None:
        return _NO_LIST
    cached = _cache
    if cached is not None and cached[0] == key:
        return cached[1]

    data = _parse(path)
    if data is None:
        logger.error(
            "ERASURE DENY-LIST UNREADABLE at %s. Erased entities can be "
            "recreated by a stale client until this is fixed.", path,
        )
        data = _NO_LIST
    _cache = (key, data)
    return data


def _load_for_update() -> dict:
    """The list as it is on disk, as a private copy to change and write back.

    Call with the lock held. A file that cannot be read is moved aside under
    a name that says so before a new list is started: writing over it would
    destroy every entry it held, and with them any chance of repairing it.
    """
    path = Path(ERASED_FILE)
    if not path.exists():
        return _empty()
    data = _parse(path)
    if data is None:
        stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
        aside = path.with_name(f"{path.name}.unreadable-{stamp}")
        suffix = 0
        while aside.exists():
            suffix += 1
            aside = path.with_name(f"{path.name}.unreadable-{stamp}-{suffix}")
        os.replace(path, aside)
        logger.error(
            "ERASURE DENY-LIST UNREADABLE: kept as %s and a new list started. "
            "The entries in the old file are no longer applied; repair it and "
            "merge it back.", aside,
        )
        return _empty()
    return copy.deepcopy(data)


def _write(data: dict) -> None:
    global _cache
    data["version"] = _SCHEMA_VERSION
    atomic_write_json(Path(ERASED_FILE), data)
    _cache = None


def _digest(data: dict, domain: str, value: str) -> str:
    """``whole_text`` because that is how a document is stored: a name that
    was stored with half of a character pair in it, and the same name as a
    later write brings it, are one name."""
    salt = data.get("salt", "")
    return hashlib.sha256(
        f"{salt}:{domain}:{whole_text(value)}".encode("utf-8")
    ).hexdigest()


def _team_name_digest(data: dict, team_id: str, name: str) -> str:
    # Team IDs cannot contain a line break, so the pair is unambiguous.
    return _digest(data, "team-name", f"{team_id}\n{name}")


def _scope_digest(data: dict, team_id: str) -> str:
    return _digest(data, "scope", team_id)


def recordable_name(name: Any) -> bool:
    """Whether a display name may be remembered for later writes."""
    return isinstance(name, str) and bool(name) and not _ID_SHAPED.match(name)


def record_player_erasure(player_id: str, tombstone_id: str,
                          player_name: Optional[str] = None,
                          player_nickname: Optional[str] = None,
                          *, names: Iterable[str] = (),
                          team_ids: Iterable[str] = (),
                          requested_by: Optional[str] = None) -> None:
    """Remember that ``player_id`` was erased, so it can never be recreated.

    ``team_ids`` are the teams whose documents held the player: the ID and
    the display names (``player_name``, ``player_nickname`` and ``names``)
    are recognised in those teams' later writes and nowhere else. The
    nickname matters as much as the name: the app renders ``nickname ||
    name``, so a stale client's cached document is *more* likely to carry the
    nickname in a display field.

    Idempotent, and a repeat only ever adds: the first tombstone's date and
    requester are kept and the teams are merged, so finishing an interrupted
    erasure cannot narrow what the first attempt recorded.

    Taken under ``write_gate()``, which a game save holds from reading the
    stored game to writing the new one. So every save is wholly before this
    (and what it wrote is on disk for the erasure to find) or wholly after
    it (and is cleaned as it is stored).
    """
    teams = sorted({t for t in team_ids if isinstance(t, str) and t})
    display_names = {n for n in (player_name, player_nickname, *names)
                     if recordable_name(n)}
    with _GATE, entity_lock(_LOCK_KEY):
        data = _load_for_update()
        key = _digest(data, "player", player_id)
        previous = data["players"].get(key)
        previous = previous if isinstance(previous, dict) else {}

        entry = {
            "tombstoneId": tombstone_id,
            "erasedAt": previous.get("erasedAt") or datetime.now().isoformat(),
            "requestedBy": previous.get("requestedBy") or requested_by,
        }
        if previous and "teams" not in previous:
            # An entry from before entries had teams is recognised everywhere.
            # Giving it a list now would shrink that to the teams found today.
            pass
        else:
            scope = set(previous.get("teams") or [])
            scope.update(_scope_digest(data, team) for team in teams)
            entry["teams"] = sorted(scope)
        data["players"][key] = entry

        for team in teams:
            for display_name in display_names:
                data["teamNames"][_team_name_digest(data, team, display_name)] = tombstone_id
        _write(data)


def record_team_erasure(team_id: str, requested_by: Optional[str] = None) -> None:
    """Remember that ``team_id`` was erased. Idempotent.

    Taken under ``write_gate()``: from the moment this returns nothing more
    is stored under the ID (see "A team ID that takes no writes", below).
    """
    with _GATE, entity_lock(_LOCK_KEY):
        data = _load_for_update()
        key = _digest(data, "team", team_id)
        previous = data["teams"].get(key)
        previous = previous if isinstance(previous, dict) else {}
        data["teams"][key] = {
            "erasedAt": previous.get("erasedAt") or datetime.now().isoformat(),
            "requestedBy": previous.get("requestedBy") or requested_by,
        }
        _write(data)


def player_entry(player_id: str) -> Optional[dict]:
    """A copy of the entry for an erased player, or None."""
    data = _load()
    entry = data["players"].get(_digest(data, "player", player_id))
    return dict(entry) if isinstance(entry, dict) else None


def player_tombstone(player_id: str) -> Optional[str]:
    """The tombstone ID an erased player was replaced by, or None."""
    entry = player_entry(player_id)
    return entry.get("tombstoneId") if entry else None


def is_player_erased(player_id: str) -> bool:
    return player_entry(player_id) is not None


def is_team_erased(team_id: str) -> bool:
    data = _load()
    return _digest(data, "team", team_id) in data["teams"]


# ==========================================================================
# A team ID that takes no writes
# ==========================================================================
#
# An erase or a delete of a team does not have the server to itself: a game
# syncs, a coach saves the roster. Whatever is stored under the ID after the
# erase has looked would be left there with no team. So the ID is closed
# first, and what stores under a team ID asks at the moment it writes:
#
# - erased: on the list above, for good. ``erase_team`` puts it there before
#   it deletes anything.
# - being deleted: only for as long as ``delete_team_if_empty`` is at work,
#   and only in this process (there is one). A delete that finds the team has
#   content after all opens it again.
#
# Closing and the writes that ask are serialised by ``write_gate()``. A
# writer holds it from the question to the end of its write, and whoever
# closes an ID holds it while closing. So a write either finished before the
# ID was closed, and whoever closed it then finds what was written, or it
# starts afterwards and is refused. Nothing is held for long: the erase and
# the delete do their own work outside it.

_GATE = threading.RLock()
# Team ID -> how many deletes of it are at work.
_being_deleted: Dict[str, int] = {}


class TeamClosed(Exception):
    """A write under a team ID that takes none: erased, or being deleted."""

    def __init__(self, team_id: str, erased: bool):
        self.team_id = team_id
        self.erased = erased
        super().__init__(
            f"team {team_id!r} " + ("was erased" if erased else "is being deleted"))


def write_gate() -> "threading.RLock":
    """The lock described above. Re-entrant; take it before any other."""
    return _GATE


def is_team_closed(team_id: Any) -> bool:
    if not isinstance(team_id, str) or not team_id:
        return False
    return team_id in _being_deleted or is_team_erased(team_id)


def refuse_if_closed(team_id: Any) -> None:
    """Raise ``TeamClosed`` if nothing may be stored under ``team_id`` now.
    For the answer to hold until the write is done, call it with
    ``write_gate()`` held."""
    if not isinstance(team_id, str) or not team_id:
        return
    if team_id in _being_deleted:
        raise TeamClosed(team_id, erased=False)
    if is_team_erased(team_id):
        raise TeamClosed(team_id, erased=True)


def close_team_for_delete(team_id: str) -> None:
    with _GATE:
        _being_deleted[team_id] = _being_deleted.get(team_id, 0) + 1


def reopen_team(team_id: str) -> None:
    with _GATE:
        left = _being_deleted.get(team_id, 0) - 1
        if left > 0:
            _being_deleted[team_id] = left
        else:
            _being_deleted.pop(team_id, None)


def team_erasure_requested_by(team_id: str, user_id: Optional[str]) -> bool:
    """Whether ``user_id`` is the one who had ``team_id`` erased.

    Erasing a team deletes its memberships, the caller's own included, so
    afterwards this is all that ties the caller to it: enough to be answered
    when they ask again, which a retry does.
    """
    if not user_id:
        return False
    data = _load()
    entry = data["teams"].get(_digest(data, "team", team_id))
    return isinstance(entry, dict) and entry.get("requestedBy") == user_id


def erasure_known_to(player_id: str, *, team_ids: Iterable[str] = (),
                     user_id: Optional[str] = None) -> bool:
    """Whether ``user_id`` asked for this player's erasure, or it reached one
    of ``team_ids``.

    That is who may be told that an ID was erased and what replaced it: the
    person who did it (so that asking twice is answered the same way twice)
    and the coaches of the teams it was done for.
    """
    data = _load()
    entry = data["players"].get(_digest(data, "player", player_id))
    if not isinstance(entry, dict):
        return False
    if user_id and entry.get("requestedBy") == user_id:
        return True
    scope = entry.get("teams")
    if not scope:
        return False
    return any(_scope_digest(data, team) in scope
               for team in team_ids if isinstance(team, str) and team)


def team_in_erasure(player_id: str, team_id: Any) -> bool:
    """Whether the erasure of ``player_id`` reached ``team_id``."""
    if not isinstance(team_id, str) or not team_id:
        return False
    data = _load()
    entry = data["players"].get(_digest(data, "player", player_id))
    if not isinstance(entry, dict):
        return False
    return _scope_digest(data, team_id) in (entry.get("teams") or [])


def any_erased_players() -> bool:
    """Cheap gate so the guards on every write cost nothing in the normal case."""
    data = _load()
    return bool(data["players"] or data["playerNames"] or data["teamNames"])


def lookup_for_team(team_id: Any, player_ids: Iterable[Any] = (),
                    names: Iterable[Any] = ()) -> Tuple[Dict[str, str], Dict[str, str]]:
    """Which of these IDs and display names are erased, as far as a document
    of ``team_id`` is concerned: ``({id: tombstoneId}, {name: tombstoneId})``.

    One read for a whole document's worth of candidates, so the write guards
    do not consult the list once per reference.

    An ID counts when its erasure reached this team, or when its entry is
    from before entries had teams. A name counts when it was erased from this
    team; a name from before names were per team counts only if the erased ID
    it belonged to is among ``player_ids`` too, since a bare name on its own
    says nothing about whose it is. IDs and names are kept apart on purpose:
    a caller must never treat a name hit as an ID.
    """
    data = _load()
    id_hits: Dict[str, str] = {}
    name_hits: Dict[str, str] = {}
    if not (data["players"] or data["playerNames"] or data["teamNames"]):
        return id_hits, name_hits

    team = team_id if isinstance(team_id, str) and team_id else None
    scope_key = _scope_digest(data, team) if team else None

    for player_id in player_ids:
        if not isinstance(player_id, str) or not player_id:
            continue
        entry = data["players"].get(_digest(data, "player", player_id))
        if not isinstance(entry, dict) or not entry.get("tombstoneId"):
            continue
        scope = entry.get("teams")
        if scope is None or (scope_key is not None and scope_key in scope):
            id_hits[player_id] = entry["tombstoneId"]

    present = set(id_hits.values())
    for name in names:
        if not isinstance(name, str) or not name:
            continue
        tombstone = None
        if team and data["teamNames"]:
            tombstone = data["teamNames"].get(_team_name_digest(data, team, name))
        if not tombstone and data["playerNames"]:
            earlier = data["playerNames"].get(_digest(data, "name", name))
            if earlier and earlier in present:
                tombstone = earlier
        if tombstone:
            name_hits[name] = tombstone
    return id_hits, name_hits


def clear_player(player_id: str) -> bool:
    """Take an erased player's ID, and the names remembered with it, off the
    list. Returns whether there was an entry.

    The documents the erasure rewrote stay rewritten; this only lets the ID be
    used again and stops later writes being scrubbed on its account.
    """
    with entity_lock(_LOCK_KEY):
        data = _load_for_update()
        entry = data["players"].pop(_digest(data, "player", player_id), None)
        if entry is None:
            return False
        tombstone = entry.get("tombstoneId") if isinstance(entry, dict) else None
        if tombstone:
            for bucket in ("playerNames", "teamNames"):
                data[bucket] = {k: v for k, v in data[bucket].items() if v != tombstone}
        _write(data)
        return True


def clear_team(team_id: str) -> bool:
    """Take an erased team's ID off the list. Returns whether it was on it."""
    with entity_lock(_LOCK_KEY):
        data = _load_for_update()
        if data["teams"].pop(_digest(data, "team", team_id), None) is None:
            return False
        _write(data)
        return True


def forget_requester(user_id: str) -> int:
    """Drop ``user_id`` from every entry that names it as the requester.

    For an account that is itself being deleted: the entries stay, without
    the pointer to the person. Returns how many entries changed.
    """
    if not user_id:
        return 0
    with entity_lock(_LOCK_KEY):
        if not Path(ERASED_FILE).exists():
            return 0
        data = _load_for_update()
        changed = 0
        for bucket in ("players", "teams"):
            for entry in data[bucket].values():
                if isinstance(entry, dict) and entry.get("requestedBy") == user_id:
                    entry["requestedBy"] = None
                    changed += 1
        if changed:
            _write(data)
        return changed
