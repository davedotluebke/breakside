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
"""

import json
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, Any, List, Optional, Literal

from . import tombstones
from ._config import config
from .file_utils import atomic_write_json, entity_lock
from .json_index import JsonIndex, add_to_bucket, remove_from_bucket
from .membership_storage import (
    GAME_RECORDER_ROLES, Role, create_membership, get_user_team_membership,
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

# Serialized (locked) read-modify-write of the invite index.
_index = JsonIndex(
    path_getter=lambda: INDEX_FILE,
    lock_key="invite-index",
    empty=lambda: {"byCode": {}, "byTeam": {}},
)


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


def _index_entry_add(index: Dict[str, Any], invite: Dict[str, Any]) -> None:
    """Record one invite in the index (byCode, uppercase, + byTeam)."""
    index["byCode"][invite["code"].upper()] = invite["id"]
    add_to_bucket(index, "byTeam", invite["teamId"], invite["id"])


def _update_index_add(invite: Dict[str, Any]) -> None:
    """Add an invite to the index (serialized read-modify-write)."""
    with _index.update() as index:
        _index_entry_add(index, invite)


def _update_index_remove(invite: Dict[str, Any]) -> None:
    """Remove an invite from the index (serialized read-modify-write)."""
    with _index.update() as index:
        index["byCode"].pop(invite["code"].upper(), None)
        remove_from_bucket(index, "byTeam", invite["teamId"], invite["id"])


def invite_exists(invite_id: str) -> bool:
    """Check if an invite exists."""
    return _invite_file(invite_id).exists()


def get_invite(invite_id: str) -> Optional[Dict[str, Any]]:
    """Get an invite by ID."""
    invite_file = _invite_file(invite_id)
    if not invite_file.exists():
        return None

    with open(invite_file, "r") as f:
        return json.load(f)


def get_invite_by_code(code: str) -> Optional[Dict[str, Any]]:
    """
    Look up an invite by its shareable code (case-insensitive).

    Args:
        code: The invite code (8 characters; 5 for codes minted before
            2026-08, which still resolve)

    Returns:
        Invite dict or None if not found
    """
    index = _index.load()
    invite_id = index.get("byCode", {}).get(code.upper())

    if not invite_id:
        return None

    return get_invite(invite_id)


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

    # Generate unique code (retry if collision)
    code = generate_invite_code()
    while get_invite_by_code(code) is not None:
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

    # Ensure directory exists
    INVITES_DIR.mkdir(parents=True, exist_ok=True)

    # Save invite file
    atomic_write_json(_invite_file(invite["id"]), invite)

    # Update index
    _update_index_add(invite)

    return invite


def list_all_invites() -> List[Dict[str, Any]]:
    """Every invite of every team (including expired/revoked), in no
    particular order. One file read per invite."""
    index = _index.load()
    invites = []
    for invite_id in index.get("byCode", {}).values():
        invite = get_invite(invite_id)
        if invite:
            invites.append(invite)
    return invites


def list_team_invites(team_id: str) -> List[Dict[str, Any]]:
    """
    List all invites for a team (including expired/revoked).

    Args:
        team_id: The team ID

    Returns:
        List of invite dicts, sorted by creation date (newest first)
    """
    index = _index.load()
    invite_ids = index.get("byTeam", {}).get(team_id, [])

    invites = []
    for invite_id in invite_ids:
        invite = get_invite(invite_id)
        if invite:
            invites.append(invite)

    # Sort by creation date, newest first
    invites.sort(key=lambda i: i.get("createdAt", ""), reverse=True)

    return invites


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
    """
    invite = get_invite_by_code(code)

    if not invite:
        return {"success": False, "error": "Invite not found", "reason": "not_found"}

    # Serialize the validity-check + use-increment so two simultaneous redeems
    # of the same code can't both pass a maxUses check and double-count. The
    # write gate comes first, as it must: a team that is being erased or
    # deleted takes no new member, and whoever closes a team holds the gate
    # while closing it, so the answer below holds until the membership is
    # written.
    with tombstones.write_gate(), entity_lock(f"invite:{invite['id']}"):
        # Re-read fresh under the lock in case another redeem just updated it.
        invite = get_invite(invite["id"]) or invite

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
                invited_by=invite["createdBy"]
            )
        except ValueError as e:
            return {"success": False, "error": str(e), "reason": "membership_error"}

        # Update invite usage
        invite["uses"] = invite.get("uses", 0) + 1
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
    invite = get_invite(invite_id)
    if not invite:
        return False

    # Remove from index
    _update_index_remove(invite)

    # Delete file
    _invite_file(invite_id).unlink()

    return True


def rebuild_invite_index() -> Dict[str, Any]:
    """
    Rebuild the invite index from all invite files.

    Useful if the index gets corrupted or out of sync.

    Returns:
        The rebuilt index
    """
    return _index.rebuild(INVITES_DIR, _index_entry_add)
