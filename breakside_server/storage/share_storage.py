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

A game share lasts no longer than its game: deleting the game deletes its
shares (``delete_game_shares``, called by ``game_storage.delete_game``). An
event share is the event's, and stays when one of the event's games goes.

"listed" is deliberately separate from the link itself existing: a coach
sharing a URL with parents is NOT publishing the game. Only listed=true
shares appear in the public games endpoint. Shares created before the flag
existed lack the key — treated as unlisted.

Storage: One JSON file per share, stored as {share_id}.json
Also maintain an index file for fast lookups by hash, game and event.
"""

import json
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, Any, List, Optional

from ._config import config
from .file_utils import atomic_write_json
from .json_index import JsonIndex, add_to_bucket, remove_from_bucket

SHARES_DIR = config.SHARES_DIR

# Index file for fast lookups
INDEX_FILE = SHARES_DIR / "_index.json"

# Serialized (locked) read-modify-write of the share index.
_index = JsonIndex(
    path_getter=lambda: INDEX_FILE,
    lock_key="share-index",
    empty=lambda: {"byHash": {}, "byGame": {}, "byEvent": {}},
)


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


def _update_index_add(share: Dict[str, Any]) -> None:
    """Add a share to the index (serialized read-modify-write)."""
    with _index.update() as index:
        _index_entry_add(index, share)


def _update_index_remove(share: Dict[str, Any]) -> None:
    """Remove a share from the index (serialized read-modify-write)."""
    with _index.update() as index:
        index["byHash"].pop(share["hash"], None)
        index.setdefault("byEvent", {})
        if share_kind(share) == "event":
            remove_from_bucket(index, "byEvent", share["eventId"], share["id"])
        else:
            remove_from_bucket(index, "byGame", share["gameId"], share["id"])


def share_exists(share_id: str) -> bool:
    """Check if a share exists."""
    return _share_file(share_id).exists()


def get_share(share_id: str) -> Optional[Dict[str, Any]]:
    """Get a share by ID."""
    share_file = _share_file(share_id)
    if not share_file.exists():
        return None

    with open(share_file, "r") as f:
        return json.load(f)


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
        except (ValueError, TypeError):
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

    # Save share file
    atomic_write_json(_share_file(share["id"]), share)

    # Update index
    _update_index_add(share)

    return share


def list_all_shares() -> List[Dict[str, Any]]:
    """
    List every share link, newest first.

    Walks the index's byHash map (one file read per share). Share volume is
    tiny — a handful per shared game — so this stays cheap; if that ever
    changes, add a listed-only index bucket.
    """
    index = _index.load()
    shares = []
    for share_id in index.get("byHash", {}).values():
        share = get_share(share_id)
        if share:
            shares.append(share)

    shares.sort(key=lambda s: s.get("createdAt", ""), reverse=True)
    return shares


def list_game_shares(game_id: str) -> List[Dict[str, Any]]:
    """
    List all share links for a game.

    Args:
        game_id: The game ID

    Returns:
        List of share dicts (including revoked ones)
    """
    index = _index.load()
    share_ids = index.get("byGame", {}).get(game_id, [])

    shares = []
    for share_id in share_ids:
        share = get_share(share_id)
        if share:
            shares.append(share)

    # Sort by creation date, newest first
    shares.sort(key=lambda s: s.get("createdAt", ""), reverse=True)

    return shares


def list_event_shares(event_id: str) -> List[Dict[str, Any]]:
    """All share links for an event (including revoked ones), newest first."""
    index = _index.load()
    share_ids = index.get("byEvent", {}).get(event_id, [])

    shares = [s for s in (get_share(sid) for sid in share_ids) if s]
    shares.sort(key=lambda s: s.get("createdAt", ""), reverse=True)
    return shares


def revoke_share(share_id: str, revoked_by: str) -> bool:
    """
    Revoke a share link.

    Args:
        share_id: The share ID
        revoked_by: User ID of who revoked it

    Returns:
        True if share was found and revoked, False if not found
    """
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
    share = get_share(share_id)
    if not share:
        return False

    # Remove from index
    _update_index_remove(share)

    # Delete file
    _share_file(share_id).unlink()

    return True


def _records_of_game(game_id: str) -> List[Path]:
    """The files of the share records that open ``game_id`` by their own
    word. Read from the folder and not through the index, which is worked out
    from the records and can lack one. An event share opens an event, and a
    file that does not read as a share record opens nothing."""
    records: List[Path] = []
    if not SHARES_DIR.exists():
        return records
    for share_file in SHARES_DIR.glob("*.json"):
        if share_file.name.startswith("_"):
            continue  # The index
        try:
            with open(share_file, "r") as f:
                share = json.load(f)
        except (OSError, ValueError):
            continue
        if (isinstance(share, dict) and share_kind(share) == "game"
                and share.get("gameId") == game_id):
            records.append(share_file)
    return records


def delete_game_shares(game_id: str) -> int:
    """
    Delete every share link to a game: the records, and what the index files
    under the game. Called by ``game_storage.delete_game``.

    The records are deleted and not marked revoked. What a revoked link's
    record is kept for is the list of the game's links
    (``GET /api/games/{id}/shares``), and that list goes with the game; the
    record names the game, by an ID made of its date and the two teams'
    names; and a game stored later under the same ID is a new game, which has
    no link until a coach makes one.

    Links to the game's event are left. Such a link opens the event, and
    shows the event's games that are stored.

    The records go first, since it is a record that opens something: stopped
    in between, this leaves entries of the index that lead nowhere. Under the
    lock every writer of the index holds. Writes nothing when there is
    nothing to take.

    Args:
        game_id: The game ID

    Returns:
        How many share records were deleted
    """
    with _index.lock():
        records = _records_of_game(game_id)
        for share_file in records:
            share_file.unlink(missing_ok=True)

        index = _index.load()
        filed = index.get("byGame", {}).pop(game_id, None)
        # Entries that lead to no record: those of the records deleted here,
        # and those the index filed under the game with none behind them.
        gone = {share_file.stem for share_file in records}
        gone.update(share_id for share_id in filed or [] if not share_exists(share_id))
        by_hash = index.get("byHash", {})
        kept = {hash_: share_id for hash_, share_id in by_hash.items() if share_id not in gone}
        if filed is not None or len(kept) != len(by_hash):
            index["byHash"] = kept
            _index.save(index)
    return len(records)


def rebuild_share_index() -> Dict[str, Any]:
    """
    Rebuild the share index from all share files.

    Useful if the index gets corrupted or out of sync.

    Returns:
        The rebuilt index
    """
    return _index.rebuild(SHARES_DIR, _index_entry_add)
