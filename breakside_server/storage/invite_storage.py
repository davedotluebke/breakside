"""
Team invite storage module.

Manages invite codes that allow users to join teams as coaches, stat keepers
or viewers (the roles are described in membership_storage).

Invite data structure:
{
    "id": "inv_abc123def456",
    "code": "X7K2MP4R",               # 8-char human-friendly code
    "teamId": "Sample-Team-b2c4",
    "role": "coach",                   # "coach" | "statkeeper" | "viewer"
    "createdBy": "user-uuid",
    "createdAt": "2025-01-15T10:00:00Z",
    "expiresAt": "2025-01-22T10:00:00Z",
    "maxUses": 1,                      # null = unlimited
    "uses": 0,
    "usedBy": [                        # Audit trail
        {"userId": "user-xyz", "usedAt": "2025-01-16T14:30:00Z"}
    ],
    "revokedAt": null,
    "revokedBy": null
}

Storage: One JSON file per invite, stored as {invite_id}.json
Also maintain an index file for fast lookups by code and team.

What counts is the invite's own file: the index only says where to look. A
file that is damaged lets nobody in (what that means, and what becomes of a
damaged index: json_index). The log names an invite by its ID and never by
its code, which is all that anybody needs to join the team.
"""

import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, Any, FrozenSet, Iterable, List, NamedTuple, Optional, Literal

from . import tombstones
from ._config import config
from .file_utils import atomic_write_json
from .json_index import JsonIndex, add_to_bucket, made_at, record_ids
from .membership_storage import (
    GAME_RECORDER_ROLES, ROLES, Role, create_membership, get_user_team_membership,
)

INVITES_DIR = config.INVITES_DIR


# Human-friendly alphabet (no 0/O/1/I/L)
INVITE_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"

# 8 characters over a 32-symbol alphabet = 40 bits (~1.1e12 codes). The
# previous length of 5 was only 32^5 = 33.5 million, and GET /api/invites/
# {code}/info is an unauthenticated, unthrottled oracle that answers whether a
# code is real — so the whole keyspace was walkable, and a hit joins the
# attacker to somebody's team. Lengthening the code is what makes the search
# infeasible; it does not depend on rate limiting arriving later.
#
# This is generation-only. Lookup is a dict hit on the byCode index and never
# checks length, so the 5-character codes already in circulation keep working
# until they expire.
INVITE_CODE_LENGTH = 8

# Index file for fast lookups
INDEX_FILE = INVITES_DIR / "_index.json"

# What an invite's file has to hold, besides a role. Also the end and the
# limit it says it does not have: a file that lacks them says nothing about
# either, and an invite with none is good for ever and for everybody.
_KINDS = {
    "code": str, "teamId": str,
    "expiresAt": (str, type(None)), "maxUses": (int, type(None)),
    "uses": int, "usedBy": list,
}


def _invite_file(invite_id: str) -> Path:
    """Get the path to an invite JSON file."""
    return INVITES_DIR / f"{invite_id}.json"


def _generate_invite_id() -> str:
    """Generate a unique invite ID."""
    return f"inv_{secrets.token_hex(6)}"


def generate_invite_code() -> str:
    """
    Generate an 8-character human-friendly invite code.

    Uses a 32-character alphabet, giving 32^8 ≈ 1.1 trillion possible codes.
    Codes are case-insensitive but generated uppercase.
    """
    return ''.join(secrets.choice(INVITE_ALPHABET) for _ in range(INVITE_CODE_LENGTH))


def _is_invite(invite_id: str, record: Dict[str, Any]) -> bool:
    """Whether what a file holds is an invite, and this one: the copy of
    another invite's file is not a second invite."""
    return (
        record.get("id") == invite_id
        and record.get("role") in ROLES
        and all(field in record and isinstance(record[field], kind)
                for field, kind in _KINDS.items())
    )


def _index_entry_add(index: Dict[str, Any], invite: Dict[str, Any]) -> None:
    """Record one invite in the index (byCode, uppercase, + byTeam)."""
    index["byCode"][invite["code"].upper()] = invite["id"]
    add_to_bucket(index, "byTeam", invite["teamId"], invite["id"])


# The index, and with it the lock that serializes every change to an invite
# or to the index. Paths are looked up on each use, so tests can patch them.
_index = JsonIndex(
    what="invite",
    path_getter=lambda: INDEX_FILE,
    maps={"byCode": str, "byTeam": list},
    stored_ids=lambda: record_ids(INVITES_DIR),
    file_of=_invite_file,
    is_record=_is_invite,
    add_entry=_index_entry_add,
    id_prefix="inv_",
)


def records_lock():
    """The lock that whatever makes, changes or deletes a stored invite holds,
    from reading it to writing it: one that is written back after another
    request deleted it could be used again. Taken after
    ``tombstones.write_gate()`` and before the memberships' ``records_lock``."""
    return _index.lock()


def invite_exists(invite_id: str) -> bool:
    """Check if an invite exists."""
    return _invite_file(invite_id).exists()


def get_invite(invite_id: str) -> Optional[Dict[str, Any]]:
    """Get an invite by ID, or None if there is none. Raises
    RecordsUnreadable if its file could not be read."""
    return _index.get(invite_id)


def get_invite_by_code(code: str) -> Optional[Dict[str, Any]]:
    """
    Look up an invite by its shareable code (case-insensitive).

    Args:
        code: The invite code (8 characters; 5 for codes minted before
            2026-08, which still resolve)

    Returns:
        Invite dict or None if not found

    Raises:
        RecordsUnreadable: There is one, and its file could not be read. Or
            most invites could not, and nothing says what their codes are
    """
    code = code.upper()
    index = _index.load()
    invite_id = index["byCode"].get(code)
    if not invite_id:
        _index.assert_may_say_none(index)
        return None
    invite = get_invite(invite_id)
    # The code is what lets somebody in, so it has to be this invite's own.
    return invite if invite and invite["code"].upper() == code else None


def is_invite_valid(invite: Dict[str, Any]) -> bool:
    """
    Check if an invite is currently valid (not expired, not revoked, not at max uses).

    Args:
        invite: The invite dict

    Returns:
        True if the invite is valid for use
    """
    return get_invite_validity_reason(invite) is None


def get_invite_validity_reason(invite: Dict[str, Any]) -> Optional[str]:
    """
    Get the reason an invite is invalid.

    Args:
        invite: The invite dict

    Returns:
        Reason string if invalid, None if valid
    """
    if invite.get("revokedAt"):
        return "revoked"

    expires_at = invite.get("expiresAt")
    if expires_at:
        try:
            expiry = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
            if datetime.now(timezone.utc) > expiry:
                return "expired"
        except (ValueError, TypeError):
            # If we can't parse the date, treat as expired for safety
            return "expired"

    max_uses = invite.get("maxUses")
    if max_uses is not None:
        if invite.get("uses", 0) >= max_uses:
            return "max_uses"

    return None


def create_invite(
    team_id: str,
    role: Role,
    created_by: str,
    expires_days: Optional[int] = None,
    max_uses: Optional[int] = None
) -> Dict[str, Any]:
    """
    Create a new invite for a team.

    Args:
        team_id: The team ID
        role: "coach", "statkeeper" or "viewer"
        created_by: User ID of who created the invite
        expires_days: Days until expiration (None uses defaults: 7 for a
            role that can write games, 30 for viewer)
        max_uses: Max number of times the invite can be used (None = unlimited
            for viewer; 1 for a role that can write games)

    Returns:
        The created invite
    """
    now = datetime.now(timezone.utc)

    # Defaults follow what the role can do, not its name: an invite that
    # hands out write access to games is single-use and short-lived, whether
    # it makes a coach or a stat keeper.
    grants_write = role in GAME_RECORDER_ROLES
    if expires_days is None:
        expires_days = 7 if grants_write else 30

    if max_uses is None and grants_write:
        max_uses = 1

    # Calculate expiry
    expires_at = None
    if expires_days > 0:
        expires_at = (now + timedelta(days=expires_days)).isoformat().replace("+00:00", "Z")

    with records_lock():
        # Generate unique code (retry if collision). One that is filed is
        # taken, also if the invite it leads to is damaged.
        taken = _index.load()["byCode"]
        code = generate_invite_code()
        while code in taken:
            code = generate_invite_code()

        invite = {
            "id": _generate_invite_id(),
            "code": code,
            "teamId": team_id,
            "role": role,
            "createdBy": created_by,
            "createdAt": now.isoformat().replace("+00:00", "Z"),
            "expiresAt": expires_at,
            "maxUses": max_uses,
            "uses": 0,
            "usedBy": [],
            "revokedAt": None,
            "revokedBy": None,
        }
        _index.add(invite)

    return invite


def list_all_invites() -> List[Dict[str, Any]]:
    """Every invite of every team (including expired/revoked), in no
    particular order, by the invites' own files. A damaged one is left out.
    One file read per invite."""
    return _index.records()


def list_team_invites(team_id: str) -> List[Dict[str, Any]]:
    """
    List all invites for a team (including expired/revoked). A damaged one is
    left out.

    Args:
        team_id: The team ID

    Returns:
        List of invite dicts, sorted by creation date (newest first)
    """
    filed = _index.load()["byTeam"].get(team_id, [])
    invites = [i for i in _index.records(filed) if i["teamId"] == team_id]

    # Sort by creation date, newest first
    invites.sort(key=made_at, reverse=True)

    return invites


class StoredInvite(NamedTuple):
    """An invite that is stored, whatever has become of its file."""
    id: str
    damaged: bool
    teams: FrozenSet[str]       # The team it says it is for, and if it is
                                # damaged, also what the index has it under
    made_by: Optional[str]      # The account that made it, if it says


def stored_invites() -> List[StoredInvite]:
    """
    Every invite that is stored, also a damaged one, which no list has. For
    whoever has to find all of a team's or an account's (``erasure``,
    ``account_deletion``). Reads every invite.
    """
    return [StoredInvite(stored.id, not stored.whole,
                         frozenset(stored.about("teamId", "byTeam")),
                         stored.record.get("createdBy"))
            for stored in _index.stored()]


def redeem_invite(code: str, user_id: str) -> Dict[str, Any]:
    """
    Redeem an invite code.

    Creates a team membership for the user if the invite is valid.

    Args:
        code: The invite code (case-insensitive)
        user_id: The user ID redeeming the invite

    Returns:
        {"success": True, "membership": {...}} on success
        {"success": False, "error": "...", "reason": "..."} on failure

    Raises:
        RecordsUnreadable: The invite, or a membership that the user may have
            of its team, is there and could not be read
    """
    not_found = {"success": False, "error": "Invite not found", "reason": "not_found"}
    if not get_invite_by_code(code):
        return not_found

    # Serialize the validity-check + use-increment so two simultaneous redeems
    # of the same code can't both pass a maxUses check and double-count. The
    # write gate comes first, as it must: a team that is being erased or
    # deleted takes no new member, and whoever closes a team holds the gate
    # while closing it, so the answer below holds until the membership is
    # written.
    with tombstones.write_gate(), records_lock():
        # Read under the lock: another redeem may just have used it up, or
        # somebody have deleted it.
        invite = get_invite_by_code(code)
        if not invite:
            return not_found

        # Check validity
        reason = get_invite_validity_reason(invite)
        if reason:
            error_messages = {
                "revoked": "This invite has been revoked",
                "expired": "This invite has expired",
                "max_uses": "This invite has already been used",
            }
            return {
                "success": False,
                "error": error_messages.get(reason, "Invite is no longer valid"),
                "reason": reason
            }

        # Check if user is already a member
        existing = get_user_team_membership(user_id, invite["teamId"])
        if existing:
            return {
                "success": False,
                "error": "You're already a member of this team",
                "reason": "already_member"
            }

        if tombstones.is_team_closed(invite["teamId"]):
            return {
                "success": False,
                "error": "This team is being deleted",
                "reason": "team_closed"
            }

        # Create membership
        try:
            membership = create_membership(
                team_id=invite["teamId"],
                user_id=user_id,
                role=invite["role"],
                invited_by=invite.get("createdBy")
            )
        except ValueError as e:
            return {"success": False, "error": str(e), "reason": "membership_error"}

        # Update invite usage
        invite["uses"] += 1
        invite["usedBy"].append({
            "userId": user_id,
            "usedAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        })

        # Save updated invite atomically
        atomic_write_json(_invite_file(invite["id"]), invite)

    return {"success": True, "membership": membership}


def revoke_invite(invite_id: str, revoked_by: str) -> bool:
    """
    Revoke an invite.

    Args:
        invite_id: The invite ID
        revoked_by: User ID of who revoked it

    Returns:
        True if invite was found and revoked, False if not found
    """
    with records_lock():
        invite = get_invite(invite_id)
        if not invite:
            return False

        # Already revoked?
        if invite.get("revokedAt"):
            return True  # Idempotent

        # Mark as revoked
        invite["revokedAt"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        invite["revokedBy"] = revoked_by

        # Save updated invite atomically
        atomic_write_json(_invite_file(invite_id), invite)

    return True


def delete_invite(invite_id: str) -> bool:
    """
    Permanently delete an invite.

    Note: Prefer revoke_invite() to maintain audit trail.

    Args:
        invite_id: The invite ID

    Returns:
        True if deleted, False if not found
    """
    return delete_invites([invite_id]) == 1


def delete_invites(invite_ids: Iterable[str]) -> int:
    """
    Permanently delete invites, whatever is in their files: the files, and
    then their entries in the index, in one step.

    Returns:
        How many invites were deleted
    """
    return _index.delete(invite_ids)


def drop_entries_without_record() -> None:
    """Take the entries that lead to no invite out of the index. Called at the
    end when a team is erased or deleted: an earlier delete that stopped in
    between can have left some, and they name the team."""
    _index.drop_entries_without_record()


def rebuild_invite_index() -> Dict[str, Any]:
    """
    Rebuild the invite index from all invite files.

    Useful if the index gets out of sync. (One that is damaged is made anew
    by whoever comes across it.)

    Returns:
        The rebuilt index
    """
    return _index.rebuild()
