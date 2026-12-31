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
Also maintain an index file for fast lookups by hash, game and event. What
becomes of either when it is damaged: json_index.
"""

import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, FrozenSet, Iterable, List, NamedTuple, Optional, Tuple

from ._config import config
from .file_utils import atomic_write_json
from .json_index import JsonIndex, add_to_bucket, made_at, record_ids

SHARES_DIR = config.SHARES_DIR

# Index file for fast lookups
INDEX_FILE = SHARES_DIR / "_index.json"

# For each kind of share (``share_kind``): the field of its record that names
# what it opens, and the map of the index that has it under that name.
_OPENS = {"game": ("gameId", "byGame"), "event": ("eventId", "byEvent")}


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


def _is_share(share_id: str, record: Dict[str, Any]) -> bool:
    """Whether what a file holds is a share: it says what its link opens and
    has the hash that the link is made of, and it is this one."""
    field, _ = _OPENS[share_kind(record)]
    return (record.get("id") == share_id
            and isinstance(record.get("hash"), str)
            and isinstance(record.get(field), str))


def _index_entry_add(index: Dict[str, Any], share: Dict[str, Any]) -> None:
    """Record one share in the index (byHash + byGame / byEvent)."""
    index["byHash"][share["hash"]] = share["id"]
    field, bucket = _OPENS[share_kind(share)]
    add_to_bucket(index, bucket, share[field], share["id"])


# The index, and with it the lock that serializes every change to a share or
# to the index. Paths are looked up on each use, so tests can patch them.
_index = JsonIndex(
    what="share",
    path_getter=lambda: INDEX_FILE,
    maps={"byHash": str, "byGame": list, "byEvent": list},
    stored_ids=lambda: record_ids(SHARES_DIR),
    file_of=_share_file,
    is_record=_is_share,
    add_entry=_index_entry_add,
    id_prefix="share_",
)


def records_lock():
    """The lock that whatever changes or deletes a stored share record holds,
    from reading the record to writing it: a record that is written back
    after another request deleted it would be a link again. Whatever makes
    one holds it as well, from the record to its entries in the index."""
    return _index.lock()


def share_exists(share_id: str) -> bool:
    """Check if a share exists."""
    return _share_file(share_id).exists()


def get_share(share_id: str) -> Optional[Dict[str, Any]]:
    """Get a share by ID, or None if there is none. Raises RecordsUnreadable
    if its file could not be read."""
    return _index.get(share_id)


def get_share_by_hash(hash: str) -> Optional[Dict[str, Any]]:
    """
    Look up a share by its URL hash.

    Args:
        hash: The 12-character hash from the share URL

    Returns:
        Share dict or None if not found

    Raises:
        RecordsUnreadable: There is one, and its file could not be read. Or
            most shares could not, and nothing says what their hashes are
    """
    index = _index.load()
    share_id = index["byHash"].get(hash)
    if not share_id:
        _index.assert_may_say_none(index)
        return None

    share = get_share(share_id)
    # The hash is what opens the link, so it has to be this share's own.
    return share if share and share["hash"] == hash else None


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


def _newest_first(shares: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return sorted(shares, key=made_at, reverse=True)


def _shares_opening(kind: str, subject_id: str) -> List[Dict[str, Any]]:
    """The share links to a game, or to an event, newest first. A damaged one
    is left out, and the log names it. So is one that says it opens something
    else, whatever the index has it under: who sees a link can open it."""
    field, bucket = _OPENS[kind]
    return _newest_first(
        share for share in _index.records(_index.load()[bucket].get(subject_id, []))
        if share_kind(share) == kind and share[field] == subject_id)


def list_all_shares() -> List[Dict[str, Any]]:
    """
    List every share link, newest first.

    Walks the index's byHash map (one file read per share). Share volume is
    tiny — a handful per shared game — so this stays cheap; if that ever
    changes, add a listed-only index bucket.
    """
    return _newest_first(_index.records(_index.load()["byHash"].values()))


def list_game_shares(game_id: str) -> List[Dict[str, Any]]:
    """
    List all share links for a game.

    Args:
        game_id: The game ID

    Returns:
        List of share dicts (including revoked ones)
    """
    return _shares_opening("game", game_id)


def list_event_shares(event_id: str) -> List[Dict[str, Any]]:
    """All share links for an event (including revoked ones), newest first."""
    return _shares_opening("event", event_id)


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
    then their entries in the index, in one step.

    Args:
        share_ids: The share IDs; one that no record has is passed over

    Returns:
        How many share records were deleted
    """
    return _index.delete(share_ids)


class StoredShare(NamedTuple):
    """A share record that is stored, whatever has become of its file."""
    id: str
    record: Dict[str, Any]              # Empty if the file does not read
    opens: FrozenSet[Tuple[str, str]]   # ("game" or "event", its ID)


def stored_shares() -> List[StoredShare]:
    """
    Every share record that is stored, with what it opens, also one that no
    list has: a record the index lacks, or one that does not read. For whoever
    has to find all the links of something (``erasure``). Reads every record;
    there are few (see ``list_all_shares``).

    The record is asked, and not the index, which is worked out from the
    records and can lack one. A record that cannot say (its file does not
    read, or does not name it) goes by the index: it opens what it is filed
    under there, and nothing if it is filed nowhere.
    """
    shares = []
    for stored in _index.stored():
        kind = share_kind(stored.record)
        named = stored.record.get(_OPENS[kind][0])
        if isinstance(named, str):
            opens = {(kind, named)}
        else:
            opens = {(kind, subject_id) for kind, (_, bucket) in _OPENS.items()
                     for subject_id in stored.filed.get(bucket, ())}
        shares.append(StoredShare(stored.id, stored.record, frozenset(opens)))
    return shares


def _delete_shares_opening(kind: str, subject_id: str) -> int:
    """Delete every share link to a game, or to an event: the records, and
    what the index has under its ID. Returns how many records were deleted.
    Writes nothing when there is nothing to take."""
    _, bucket = _OPENS[kind]
    with records_lock():
        deleted = delete_shares(
            share.id for share in stored_shares() if (kind, subject_id) in share.opens)
        # What is left under the ID are entries that lead to no record, and
        # those of a link that says it opens something else. That one stays.
        with _index.update() as index:
            left = index[bucket].pop(subject_id, [])
            _index.drop(index, [share_id for share_id in left if not share_exists(share_id)])
    return deleted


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
    if game_id not in _index.load()["byGame"]:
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
    """
    _index.drop_entries_without_record()


def rebuild_share_index() -> Dict[str, Any]:
    """
    Rebuild the share index from all share files.

    Useful if the index gets out of sync. (One that is damaged is made anew
    by whoever comes across it.)

    Returns:
        The rebuilt index
    """
    return _index.rebuild()
