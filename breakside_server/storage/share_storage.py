"""
Share link storage module.

Manages share links that allow public (no-auth) access to a specific game or
to a whole event (every game in it, plus the event's stats). Share links can
have optional expiration dates and can be revoked.

Share link structure:
{
    "id": "share_abc123def456",
    "kind": "game",               # "game" | "event" (absent on pre-2026-10 links = game)
    "gameId": "2025-12-07_Sample-Team_vs_Bad-Guys_...",   # game shares
    "eventId": "Fall-Classic-7y0n",                       # event shares
    "hash": "a8f3e2b1c9d4",      # 12-char random hex for URL
    "teamId": "Sample-Team-7y0n", # Denormalized for permission checks
    "createdBy": "user-uuid",
    "createdAt": "2025-01-15T10:00:00Z",
    "expiresAt": "2025-01-22T10:00:00Z",  # null = no expiry
    "revokedAt": null,
    "revokedBy": null,
    "listed": false               # opt-in to the public landing-page list
}

An event share covers whichever games the event lists at the time of each
request, so a game added to the event after the link was made is reachable
through it, and a game removed from the event is not.

A share lasts no longer than what it opens. Deleting a game deletes its
shares (``delete_game_shares``, called by ``game_storage.delete_game``), and
a game that is new to the server starts with none. Deleting an event deletes
the event's (``delete_event_shares``, called by
``event_storage.delete_event``). Neither touches the other's: an event share
stays when one of the event's games goes, and a game share when its event does.

"listed" is deliberately separate from the link itself existing: a coach
sharing a URL with parents is NOT publishing the game. Only listed=true
shares appear in the public games endpoint. Shares created before the flag
existed lack the key — treated as unlisted.

Storage: One JSON file per share, stored as {share_id}.json
Also maintain an index file for fast lookups by hash, game and event.
"""

import json
import logging
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import (
    Any, Callable, Dict, FrozenSet, Iterable, Iterator, List, NamedTuple,
    Optional, Tuple,
)

from ._config import config
from .file_utils import atomic_write_json
from .json_index import JsonIndex, add_to_bucket

logger = logging.getLogger(__name__)

SHARES_DIR = config.SHARES_DIR

# Index file for fast lookups
INDEX_FILE = SHARES_DIR / "_index.json"

# Serialized (locked) read-modify-write of the share index.
_index = JsonIndex(
    path_getter=lambda: INDEX_FILE,
    lock_key="share-index",
    empty=lambda: {"byHash": {}, "byGame": {}, "byEvent": {}},
)


def records_lock():
    """The lock that whatever changes or deletes a stored share record holds,
    from reading the record to writing it: a record that is written back
    after another request deleted it would be a link again. Whatever makes
    one holds it as well, from the record to its entries in the index. It is
    the lock of the index, which is not re-entrant, so a function here that
    takes it is not to be called under it."""
    return _index.lock()


def _share_file(share_id: str) -> Path:
    """Get the path to a share JSON file."""
    return SHARES_DIR / f"{share_id}.json"


def _generate_share_id() -> str:
    """Generate a unique share ID."""
    return f"share_{secrets.token_hex(6)}"


def _generate_share_hash() -> str:
    """Generate a 12-character hex hash for the share URL."""
    return secrets.token_hex(6)


def share_kind(share: Dict[str, Any]) -> str:
    """'event' for an event share, else 'game' (links made before the field existed)."""
    if share.get("kind") == "event" or (share.get("eventId") and not share.get("gameId")):
        return "event"
    return "game"


def _index_entry_add(index: Dict[str, Any], share: Dict[str, Any]) -> None:
    """Record one share in the index (byHash + byGame / byEvent)."""
    index["byHash"][share["hash"]] = share["id"]
    # An index written before event shares existed has no byEvent bucket.
    index.setdefault("byEvent", {})
    if share_kind(share) == "event":
        add_to_bucket(index, "byEvent", share["eventId"], share["id"])
    else:
        add_to_bucket(index, "byGame", share["gameId"], share["id"])


def share_exists(share_id: str) -> bool:
    """Check if a share exists."""
    return _share_file(share_id).exists()


def get_share(share_id: str) -> Optional[Dict[str, Any]]:
    """Get a share by ID. Raises if its file does not read: for the one link
    that was asked for, that is not the same as there being none."""
    share_file = _share_file(share_id)
    if not share_file.exists():
        return None

    try:
        with open(share_file, "r") as f:
            return json.load(f)
    except FileNotFoundError:
        return None  # Deleted since the line above asked.


def get_share_by_hash(hash: str) -> Optional[Dict[str, Any]]:
    """
    Look up a share by its URL hash.

    Args:
        hash: The 12-character hash from the share URL

    Returns:
        Share dict or None if not found
    """
    index = _index.load()
    share_id = index.get("byHash", {}).get(hash)

    if not share_id:
        return None

    return get_share(share_id)


def is_share_valid(share: Dict[str, Any]) -> bool:
    """
    Check if a share is currently valid (not expired, not revoked).

    Args:
        share: The share dict

    Returns:
        True if the share is valid for use
    """
    # Check if revoked
    if share.get("revokedAt"):
        return False

    # Check if expired
    expires_at = share.get("expiresAt")
    if expires_at:
        try:
            expiry = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
            # Normalize naive timestamps to UTC so the comparison is always
            # tz-aware (matches invite_storage); avoids a naive-vs-aware error.
            if expiry.tzinfo is None:
                expiry = expiry.replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) > expiry:
                return False
        except (AttributeError, ValueError, TypeError):
            # If we can't parse the date, treat as expired for safety
            return False

    return True


def create_share_link(
    game_id: str,
    team_id: str,
    created_by: str,
    expires_days: int = 7,
    listed: bool = False
) -> Dict[str, Any]:
    """
    Create a new share link for a game.

    Args:
        game_id: The game ID
        team_id: The team ID (denormalized for permission checks)
        created_by: User ID of who created the share
        expires_days: Days until expiration (1-365), or 0 for no expiry
        listed: Opt the game into the public landing-page list

    Returns:
        The created share link dict
    """
    return _write_new_share(
        {"kind": "game", "gameId": game_id, "listed": bool(listed)},
        team_id=team_id, created_by=created_by, expires_days=expires_days,
    )


def create_event_share_link(
    event_id: str,
    team_id: str,
    created_by: str,
    expires_days: int = 31,
) -> Dict[str, Any]:
    """
    Create a new share link for an event: every game the event lists, and
    the event's stats. Never listed publicly (the listing is a per-game
    opt-in, and disabled anyway — see routers/shares.py).

    Args:
        event_id: The event ID
        team_id: The team ID (denormalized for permission checks)
        created_by: User ID of who created the share
        expires_days: Days until expiration (1-365), or 0 for no expiry

    Returns:
        The created share link dict
    """
    return _write_new_share(
        {"kind": "event", "eventId": event_id, "listed": False},
        team_id=team_id, created_by=created_by, expires_days=expires_days,
    )


def _write_new_share(subject: Dict[str, Any], *, team_id: str, created_by: str,
                     expires_days: int) -> Dict[str, Any]:
    """Mint, store and index a share; ``subject`` names what it opens."""
    now = datetime.now(timezone.utc)

    # Calculate expiry
    expires_at = None
    if expires_days > 0:
        expires_at = (now + timedelta(days=expires_days)).isoformat().replace("+00:00", "Z")

    share = {
        "id": _generate_share_id(),
        **subject,
        "hash": _generate_share_hash(),
        "teamId": team_id,
        "createdBy": created_by,
        "createdAt": now.isoformat().replace("+00:00", "Z"),
        "expiresAt": expires_at,
        "revokedAt": None,
        "revokedBy": None,
    }

    # Ensure directory exists
    SHARES_DIR.mkdir(parents=True, exist_ok=True)

    # The record and its entries in one step, under ``records_lock``: whoever
    # deletes the links of a game, an event or a team finds both or neither.
    # The record is on disk before the index is.
    with _index.update() as index:
        _index_entry_add(index, share)
        atomic_write_json(_share_file(share["id"]), share)

    return share


def _read_record(share_file: Path) -> Dict[str, Any]:
    """The share record in a file, or an empty one if the file does not read
    as a record: it may not be opened, is torn, is not text, or is JSON of
    another kind. Raises ``FileNotFoundError`` if there is no such file."""
    try:
        with open(share_file, "r") as f:
            share = json.load(f)
    except FileNotFoundError:
        raise
    except (OSError, ValueError, RecursionError):
        return {}
    return share if isinstance(share, dict) else {}


def _records_of(share_ids: Iterable[Any]) -> List[Dict[str, Any]]:
    """The records of the shares the index names, newest first. One that does
    not read, or lacks the hash its link is made of, is left out, and the log
    names it by its ID, which is random: one such file must not take the whole
    list down (``JsonEntityStore.list``)."""
    shares = []
    for share_id in share_ids:
        try:
            share = _read_record(_share_file(share_id))
        except FileNotFoundError:
            continue  # An entry of the index with no record behind it
        if share.get("hash"):
            shares.append(share)
        else:
            logger.warning("Share record %s is damaged: left out of a list", share_id)

    def made(share: Dict[str, Any]) -> str:
        created_at = share.get("createdAt")
        return created_at if isinstance(created_at, str) else ""
    return sorted(shares, key=made, reverse=True)


def list_all_shares() -> List[Dict[str, Any]]:
    """
    List every share link, newest first.

    Walks the index's byHash map (one file read per share). Share volume is
    tiny — a handful per shared game — so this stays cheap; if that ever
    changes, add a listed-only index bucket.
    """
    return _records_of(_index.load().get("byHash", {}).values())


def list_game_shares(game_id: str) -> List[Dict[str, Any]]:
    """
    List all share links for a game.

    Args:
        game_id: The game ID

    Returns:
        List of share dicts (including revoked ones)
    """
    return _records_of(_index.load().get("byGame", {}).get(game_id, []))


def list_event_shares(event_id: str) -> List[Dict[str, Any]]:
    """All share links for an event (including revoked ones), newest first."""
    return _records_of(_index.load().get("byEvent", {}).get(event_id, []))


def revoke_share(share_id: str, revoked_by: str) -> bool:
    """
    Revoke a share link.

    Args:
        share_id: The share ID
        revoked_by: User ID of who revoked it

    Returns:
        True if share was found and revoked, False if not found
    """
    with records_lock():
        share = get_share(share_id)
        if not share:
            return False

        # Already revoked?
        if share.get("revokedAt"):
            return True  # Idempotent

        # Mark as revoked
        share["revokedAt"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        share["revokedBy"] = revoked_by

        # Save updated share atomically
        atomic_write_json(_share_file(share_id), share)

    return True


def delete_share(share_id: str) -> bool:
    """
    Permanently delete a share link.

    Note: Prefer revoke_share() to maintain audit trail.

    Args:
        share_id: The share ID

    Returns:
        True if deleted, False if not found
    """
    return delete_shares([share_id]) == 1


def delete_shares(share_ids: Iterable[str]) -> int:
    """
    Permanently delete share links: the records, whatever is in them, and
    then their entries in the index.

    In one step, however many there are. The index is written to disk once,
    and whoever makes a link or turns one off meanwhile waits for that long,
    with every other request behind them. Link by link, they could wait until
    the last one is gone: whoever lets go of the lock and asks for it again
    mostly gets it before those who wait.

    Args:
        share_ids: The share IDs; one that no record has is passed over

    Returns:
        How many share records were deleted
    """
    gone = set(share_ids)
    deleted = 0
    with records_lock():
        for share_id in sorted(gone):
            try:
                _share_file(share_id).unlink()
            except FileNotFoundError:
                continue
            deleted += 1
        _keep_entries(lambda entry: not isinstance(entry, str) or entry not in gone)
    return deleted


def _load_index() -> Any:
    """What the index file holds, for ``_filed`` to read. That can be anything
    if the file was damaged, and is None if it is not even text."""
    try:
        return _index.load()
    except ValueError:
        return None


def _filed(index: Any, bucket: str) -> Dict[str, Any]:
    """One map of the index, or an empty one if the file does not hold it."""
    found = index.get(bucket) if isinstance(index, dict) else None
    return found if isinstance(found, dict) else {}


def _keep_entries(keep: Callable[[Any], bool]) -> None:
    """Take every share for which ``keep`` says no out of the index, and with
    it a game or an event that has none left. Called under ``records_lock``.
    Writes nothing when there is nothing to take out."""
    index, changed = _load_index(), False
    for bucket in ("byHash", "byGame", "byEvent"):
        entries = _filed(index, bucket)
        if bucket == "byHash":
            kept = {hash_: share_id for hash_, share_id in entries.items() if keep(share_id)}
        else:
            lists = {subject_id: [share_id for share_id in filed if keep(share_id)]
                     for subject_id, filed in entries.items() if isinstance(filed, list)}
            kept = {subject_id: filed for subject_id, filed in lists.items() if filed}
        if kept != entries:
            index[bucket] = kept
            changed = True
    if changed:
        _index.save(index)


# For each kind of share (``share_kind``): the field of its record that names
# what it opens, and the map of the index that has it under that name.
_OPENS = {"game": ("gameId", "byGame"), "event": ("eventId", "byEvent")}


class StoredShare(NamedTuple):
    """A share record that is stored, whatever has become of its file."""
    id: str
    record: Dict[str, Any]              # Empty if the file does not read
    opens: FrozenSet[Tuple[str, str]]   # ("game" or "event", its ID)


def _record_files() -> List[Path]:
    """The files of the share records. A folder that cannot be listed raises:
    it is not one without links."""
    try:
        files = sorted(SHARES_DIR.iterdir())
    except FileNotFoundError:
        return []  # No link was ever made
    return [f for f in files if f.suffix == ".json" and not f.name.startswith("_")]


def _stored(index: Any) -> Iterator[StoredShare]:
    """Every share record that is stored, with what it opens. The record is
    asked, and not the index, which is worked out from the records and can
    lack one. A record that cannot say (its file does not read, or does not
    name it) goes by the index: it opens what it is filed under there, and
    nothing if it is filed nowhere."""
    for share_file in _record_files():
        try:
            record = _read_record(share_file)
        except FileNotFoundError:
            continue  # Deleted since the folder was listed
        share_id, kind = share_file.stem, share_kind(record)
        named = record.get(_OPENS[kind][0])
        if isinstance(named, str):
            opens = {(kind, named)}
        else:
            opens = {(kind, subject_id)
                     for kind, (_, bucket) in _OPENS.items()
                     for subject_id, filed in _filed(index, bucket).items()
                     if isinstance(filed, list) and share_id in filed}
        yield StoredShare(share_id, record, frozenset(opens))


def stored_shares() -> List[StoredShare]:
    """
    Every share record that is stored, also one that no list has: a record
    the index lacks, or one that does not read. For whoever has to find all
    the links of something (``erasure``). Reads every record; there are few
    (see ``list_all_shares``).
    """
    return list(_stored(_load_index()))


def _delete_shares_opening(kind: str, subject_id: str) -> int:
    """Delete every share link to a game, or to an event: the records, and
    what the index has under its ID. Returns how many records were deleted.

    The records go first, since it is a record that opens something: stopped
    in between, this leaves entries of the index that lead nowhere. Writes
    nothing when there is nothing to take, and does not touch an index file
    that does not hold an index.
    """
    _, bucket = _OPENS[kind]
    with records_lock():
        index = _load_index()
        by_hash, by_subject = _filed(index, "byHash"), _filed(index, bucket)
        filed = by_subject.get(subject_id)
        filed = filed if isinstance(filed, list) else []

        records = [share.id for share in _stored(index) if (kind, subject_id) in share.opens]
        for share_id in records:
            _share_file(share_id).unlink(missing_ok=True)

        # Entries that lead to no record: those of the records deleted here,
        # and those the index had under the ID with none behind them.
        gone = records + [share_id for share_id in filed if not share_exists(share_id)]
        kept = {hash_: share_id for hash_, share_id in by_hash.items() if share_id not in gone}
        if subject_id in by_subject or len(kept) != len(by_hash):
            by_subject.pop(subject_id, None)
            index["byHash"] = kept
            _index.save(index)
    return len(records)


def delete_game_shares(game_id: str) -> int:
    """
    Delete every share link to a game: the records, and what the index files
    under the game. Called by ``game_storage.delete_game``.

    The records are deleted and not marked revoked. The record names the
    game, by an ID made of its date and the two teams' names, and a game
    stored later under the same ID is a new game, which has no link until a
    coach makes one. What the record of a revoked link is kept for ends with
    the game: the list of the game's links (``GET /api/games/{id}/shares``),
    and telling a guest that the link was good once (410 and not 404).

    Links to the game's event are left. Such a link opens the event, and
    shows the event's games that are stored.

    Args:
        game_id: The game ID

    Returns:
        How many share records were deleted
    """
    return _delete_shares_opening("game", game_id)


def delete_event_shares(event_id: str) -> int:
    """
    Delete every share link to an event: the records, and what the index
    files under the event. Called by ``event_storage.delete_event``.

    The records are deleted and not marked revoked, as a game's are. The
    record names the event, by an ID made of its name, and what the record of
    a revoked link is kept for ends with the event: the list of the event's
    links (``GET /api/events/{id}/shares``), and the 410.

    Links to the event's games are left. Each opens its game, which stays
    when its event goes.

    Args:
        event_id: The event ID

    Returns:
        How many share records were deleted
    """
    return _delete_shares_opening("event", event_id)


def delete_leftover_shares(game_id: str) -> int:
    """
    Delete the share links that are filed under the ID of a game about to be
    stored for the first time. Called by ``game_storage.save_game_version``.

    A link is made for a stored game only. So whatever is filed under an ID
    that no stored game has is left of an earlier game, one whose delete did
    not get as far as its links (a server stopped in the middle). Asks the
    index, which is one small file: most new games have nothing there.

    Returns:
        How many share records were deleted
    """
    if game_id not in _filed(_index.load(), "byGame"):
        return 0
    return delete_game_shares(game_id)


def drop_entries_without_record() -> None:
    """
    Take the entries that lead to no record out of the index. Called at the
    end of an erase of a team (``erasure.erase_team``).

    A delete that stopped after the records and before the index leaves such
    entries, and they can name a game or an event that nothing else names any
    more. Nothing says whose they were, so all of them go. What has a record
    behind it stays, also if the record does not read: the index is then all
    that says what it opens.

    An index file that does not hold an index is left for whoever runs the
    server, and the log says so.
    """
    with records_lock():
        stored = {share_file.stem for share_file in _record_files()}
        _keep_entries(lambda entry: isinstance(entry, str) and entry in stored)
        try:
            damaged = not _read_record(INDEX_FILE)
        except FileNotFoundError:
            damaged = False  # There is none: no link was made yet
    if damaged:
        logger.warning("The index file of the share links does not hold an index. "
                       "It is left as it was, and can still name what was erased.")


def rebuild_share_index() -> Dict[str, Any]:
    """
    Rebuild the share index from all share files.

    Useful if the index gets corrupted or out of sync.

    Returns:
        The rebuilt index
    """
    return _index.rebuild(SHARES_DIR, _index_entry_add)
