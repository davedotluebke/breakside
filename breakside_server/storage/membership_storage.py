"""
Team membership storage module.

Tracks which users have access to which teams and their role.

Roles, from most to least power:

- ``coach``: administers the team. Roster and settings, invites, members
  (with their email addresses), mailing lists, share links, game deletion,
  and everything a stat keeper can do.
- ``statkeeper``: records games. Starts, tracks and ends games for the team
  (the game sync and the Active/Line Coach controller roles), and reads what
  a viewer reads. Nothing administrative, and no email addresses: the role
  exists so a sidelined player or a parent can keep stats without being
  handed the coaches' contact lists.
- ``viewer``: read-only. Watches games live, reads statistics.

``GAME_RECORDER_ROLES`` is the set of roles that may write game state; the
auth dependencies derive their checks from it rather than naming roles.

Membership data structure:
{
    "id": "mem_abc123",
    "teamId": "Sample-Team-b2c4",
    "userId": "uuid-from-supabase",
    "role": "coach",                    # "coach" | "statkeeper" | "viewer"
    "invitedBy": "uuid-of-inviter",     # null if created team
    "joinedAt": "2024-01-15T10:00:00Z"
}

Storage: One JSON file per membership, stored as {membership_id}.json
Also maintain an index file for fast lookups by user or team.
"""

import json
import secrets
from datetime import datetime
from pathlib import Path
from typing import Dict, Any, List, Optional, Literal

from ._config import config
from .file_utils import atomic_write_json
from .json_index import JsonIndex, add_to_bucket, remove_from_bucket

MEMBERSHIPS_DIR = config.MEMBERSHIPS_DIR

Role = Literal["coach", "statkeeper", "viewer"]

# Every role a membership (or an invite) may carry, most powerful first.
ROLES = ("coach", "statkeeper", "viewer")

# Roles that may write a game: sync it, hold the Active/Line Coach controller
# roles, end it from inside. Team administration stays with ``coach`` alone.
GAME_RECORDER_ROLES = frozenset({"coach", "statkeeper"})

# Index file for fast lookups
INDEX_FILE = MEMBERSHIPS_DIR / "_index.json"

# The JsonIndex serializes read-modify-write of the membership index so two
# concurrent membership changes can't each overwrite the other (dropping a
# membership). Path is a getter so tests can patch INDEX_FILE.
_index = JsonIndex(
    path_getter=lambda: INDEX_FILE,
    lock_key="membership-index",
    empty=lambda: {"byUser": {}, "byTeam": {}},
)


def _membership_file(membership_id: str) -> Path:
    """Get the path to a membership JSON file."""
    return MEMBERSHIPS_DIR / f"{membership_id}.json"


def _generate_membership_id() -> str:
    """Generate a unique membership ID."""
    return f"mem_{secrets.token_hex(6)}"


def _index_entry_add(index: Dict[str, Any], membership: Dict[str, Any]) -> None:
    """Record one membership in the index (byUser + byTeam)."""
    add_to_bucket(index, "byUser", membership["userId"], membership["id"])
    add_to_bucket(index, "byTeam", membership["teamId"], membership["id"])


def _update_index_add(membership: Dict[str, Any]) -> None:
    """Add a membership to the index (serialized read-modify-write)."""
    with _index.update() as index:
        _index_entry_add(index, membership)


def _update_index_remove(membership: Dict[str, Any]) -> None:
    """Remove a membership from the index (serialized read-modify-write)."""
    with _index.update() as index:
        remove_from_bucket(index, "byUser", membership["userId"], membership["id"])
        remove_from_bucket(index, "byTeam", membership["teamId"], membership["id"])


def membership_exists(membership_id: str) -> bool:
    """Check if a membership exists."""
    return _membership_file(membership_id).exists()


def get_membership(membership_id: str) -> Optional[Dict[str, Any]]:
    """Get a membership by ID."""
    mem_file = _membership_file(membership_id)
    if not mem_file.exists():
        return None

    with open(mem_file, "r") as f:
        return json.load(f)


def create_membership(
    team_id: str,
    user_id: str,
    role: Role,
    invited_by: Optional[str] = None
) -> Dict[str, Any]:
    """
    Create a new team membership.

    Args:
        team_id: The team ID
        user_id: The user ID
        role: One of ROLES ("coach", "statkeeper", "viewer")
        invited_by: User ID of who sent the invite (null if creator)

    Returns:
        The created membership

    Raises:
        ValueError: If user already has a membership for this team
    """
    # Check if membership already exists
    existing = get_user_team_membership(user_id, team_id)
    if existing:
        raise ValueError(f"User {user_id} already has membership for team {team_id}")

    membership = {
        "id": _generate_membership_id(),
        "teamId": team_id,
        "userId": user_id,
        "role": role,
        "invitedBy": invited_by,
        "joinedAt": datetime.now().isoformat(),
    }

    # Ensure directory exists
    MEMBERSHIPS_DIR.mkdir(parents=True, exist_ok=True)

    atomic_write_json(_membership_file(membership["id"]), membership)

    _update_index_add(membership)

    return membership


def update_membership_role(
    membership_id: str,
    new_role: Role
) -> Optional[Dict[str, Any]]:
    """
    Update a membership's role.

    Returns:
        Updated membership, or None if not found
    """
    membership = get_membership(membership_id)
    if not membership:
        return None

    membership["role"] = new_role

    atomic_write_json(_membership_file(membership_id), membership)

    return membership


def delete_membership(membership_id: str) -> bool:
    """
    Delete a membership.

    Returns:
        True if deleted, False if not found
    """
    membership = get_membership(membership_id)
    if not membership:
        return False

    _update_index_remove(membership)
    _membership_file(membership_id).unlink()

    return True


def get_user_memberships(user_id: str) -> List[Dict[str, Any]]:
    """Get all team memberships for a user."""
    index = _index.load()
    membership_ids = index.get("byUser", {}).get(user_id, [])

    memberships = []
    for mem_id in membership_ids:
        membership = get_membership(mem_id)
        if membership:
            memberships.append(membership)

    return memberships


def get_team_memberships(team_id: str) -> List[Dict[str, Any]]:
    """Get all memberships for a team."""
    index = _index.load()
    membership_ids = index.get("byTeam", {}).get(team_id, [])

    memberships = []
    for mem_id in membership_ids:
        membership = get_membership(mem_id)
        if membership:
            memberships.append(membership)

    return memberships


def get_user_team_membership(user_id: str, team_id: str) -> Optional[Dict[str, Any]]:
    """
    Get a user's membership for a specific team.

    Returns:
        Membership dict or None if no membership exists
    """
    user_memberships = get_user_memberships(user_id)
    for membership in user_memberships:
        if membership["teamId"] == team_id:
            return membership
    return None


def get_user_team_role(user_id: str, team_id: str) -> Optional[str]:
    """
    Get a user's role for a specific team.

    Returns:
        "coach", "statkeeper", "viewer", or None if no membership
    """
    membership = get_user_team_membership(user_id, team_id)
    return membership["role"] if membership else None


def get_user_teams(user_id: str) -> List[str]:
    """Get all team IDs a user has access to."""
    memberships = get_user_memberships(user_id)
    return [m["teamId"] for m in memberships]


def get_team_coaches(team_id: str) -> List[str]:
    """Get all user IDs who are coaches for a team."""
    memberships = get_team_memberships(team_id)
    return [m["userId"] for m in memberships if m["role"] == "coach"]


def get_team_stat_keepers(team_id: str) -> List[str]:
    """Get all user IDs who are stat keepers for a team."""
    memberships = get_team_memberships(team_id)
    return [m["userId"] for m in memberships if m["role"] == "statkeeper"]


def get_team_viewers(team_id: str) -> List[str]:
    """Get all user IDs who are viewers for a team."""
    memberships = get_team_memberships(team_id)
    return [m["userId"] for m in memberships if m["role"] == "viewer"]


# The index files every membership twice: under its team by ``teamId`` and
# under its user by ``userId``. For each of the two maps, the field of a
# membership that is its key there, and the other map.
_FILED_BY = {"byTeam": ("teamId", "byUser"), "byUser": ("userId", "byTeam")}

_NO_FILE = object()


def _key_in_file(membership_id: Any, field: str) -> Any:
    """What the membership's file gives for ``field``: ``_NO_FILE`` if there
    is no file, and None if there is one that cannot be read as a membership
    (so that nothing is concluded from it)."""
    mem_file = _membership_file(membership_id)
    if not mem_file.exists():
        return _NO_FILE
    try:
        with open(mem_file, "r") as f:
            membership = json.load(f)
    except (ValueError, OSError):
        return None
    value = membership.get(field) if isinstance(membership, dict) else None
    return value if isinstance(value, str) else None


def _remove_key_from_index(bucket: str, key: str) -> int:
    """Take out of the index what it still files under ``key`` once the
    memberships there have been deleted. See the two functions below."""
    field, other = _FILED_BY[bucket]
    with _index.lock():
        index = _index.load()
        rows = index.get(bucket)
        if not isinstance(rows, dict) or key not in rows:
            return 0

        listed = rows[key] if isinstance(rows[key], list) else []
        kept: List[Any] = []
        not_stored: List[Any] = []
        for membership_id in listed:
            filed_under = _key_in_file(membership_id, field)
            if filed_under is _NO_FILE:
                not_stored.append(membership_id)
            elif filed_under is None or filed_under == key:
                kept.append(membership_id)
            # else: a stored membership of another team (or user), which
            # stays where it belongs and only leaves this list.

        if kept and len(kept) == len(listed):
            return 0

        if kept:
            rows[key] = kept
        else:
            # Nothing is filed here any more (or nothing was): no key.
            del rows[key]

        # An entry with no membership behind it is in the other map as well,
        # where nothing would find it either.
        others = index.get(other)
        if not_stored and isinstance(others, dict):
            for other_key, entries in list(others.items()):
                if not isinstance(entries, list):
                    continue
                remaining = [e for e in entries if e not in not_stored]
                if len(remaining) == len(entries):
                    continue
                if remaining:
                    others[other_key] = remaining
                else:
                    del others[other_key]

        _index.save(index)
        return len(listed) - len(kept)


def remove_team_from_membership_index(team_id: str) -> int:
    """Take out of the index what it still files under ``team_id``, once the
    team's memberships have been deleted.

    ``delete_membership`` takes a membership's own entry out, and has to find
    the membership first. An entry with no membership behind it (its file is
    gone) is found by nothing: every look-up goes from the entry to the file
    and passes over an entry without one. So it gives nobody anything, and it
    stays, and with it the team's ID as a key of the index. Here such an
    entry leaves the team's list and its user's, and a team with nothing left
    filed under it has no key: the index stops naming the team.

    An entry whose membership is stored and is this team's stays. Deleting a
    membership is the caller's business, and its entry dropped alone would
    hide a membership that exists. One whose membership is stored and names
    another team leaves this team's list only.

    Called when a team is erased and when one is deleted. Writes nothing when
    there is nothing to take. Returns how many entries left the team's list.
    """
    return _remove_key_from_index("byTeam", team_id)


def remove_user_from_membership_index(user_id: str) -> int:
    """Take out of the index what it still files under ``user_id``, once the
    account's memberships have been deleted: the same as
    ``remove_team_from_membership_index``, from the other side. An account
    with nothing left filed under it has no key, so the index stops naming
    the account.

    Called when an account is deleted. Returns how many entries left the
    account's list.
    """
    return _remove_key_from_index("byUser", user_id)


def rebuild_membership_index() -> Dict[str, Any]:
    """
    Rebuild the membership index from all membership files.

    Useful if the index gets corrupted or out of sync.

    Returns:
        The rebuilt index
    """
    return _index.rebuild(MEMBERSHIPS_DIR, _index_entry_add)
