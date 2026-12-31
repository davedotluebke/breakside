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

Who may see a team is decided here, so what counts is the membership's own
file: the index only says where to look. A file that is damaged gives nobody
anything (what that means, and what becomes of a damaged index: json_index).
"""

import logging
import secrets
from datetime import datetime
from pathlib import Path
from typing import Dict, Any, FrozenSet, Iterable, List, NamedTuple, Optional, Literal

from ._config import config
from .file_utils import atomic_write_json
from .json_index import (
    DAMAGED, JsonIndex, RecordsUnreadable, Stored, add_to_bucket, made_at, read_record,
    record_ids,
)

logger = logging.getLogger(__name__)

MEMBERSHIPS_DIR = config.MEMBERSHIPS_DIR

Role = Literal["coach", "statkeeper", "viewer"]

# Every role a membership (or an invite) may carry, most powerful first. Of
# two memberships of one team the first role counts (``_filed_under``).
ROLES = ("coach", "statkeeper", "viewer")

# Roles that may write a game: sync it, hold the Active/Line Coach controller
# roles, end it from inside. Team administration stays with ``coach`` alone.
GAME_RECORDER_ROLES = frozenset({"coach", "statkeeper"})

# Index file for fast lookups
INDEX_FILE = MEMBERSHIPS_DIR / "_index.json"


def _membership_file(membership_id: str) -> Path:
    """Get the path to a membership JSON file."""
    return MEMBERSHIPS_DIR / f"{membership_id}.json"


def _generate_membership_id() -> str:
    """Generate a unique membership ID."""
    return f"mem_{secrets.token_hex(6)}"


def _is_membership(membership_id: str, record: Dict[str, Any]) -> bool:
    """Whether what a file holds is a membership: it says whose, of which team
    and as what, and it is this one. (The copy of another membership's file is
    not a second membership.)"""
    return (
        record.get("id") == membership_id
        and all(isinstance(record.get(field), str) and record[field]
                for field in ("teamId", "userId"))
        and record.get("role") in ROLES
    )


# The index files every membership twice. For each of the two maps, the field
# of a membership that is its key there.
_FILED_BY = {"byTeam": "teamId", "byUser": "userId"}


def _index_entry_add(index: Dict[str, Any], membership: Dict[str, Any]) -> None:
    """Record one membership in the index (byUser + byTeam)."""
    for bucket, field in _FILED_BY.items():
        add_to_bucket(index, bucket, membership[field], membership["id"])


# The index, and with it the lock that serializes every change to a membership
# or to the index. Paths are looked up on each use, so tests can patch them.
_index = JsonIndex(
    what="membership",
    path_getter=lambda: INDEX_FILE,
    maps={"byUser": list, "byTeam": list},
    stored_ids=lambda: record_ids(MEMBERSHIPS_DIR),
    file_of=_membership_file,
    is_record=_is_membership,
    add_entry=_index_entry_add,
    id_prefix="mem_",
)


def records_lock():
    """The lock that whatever makes, changes or deletes a stored membership
    holds, from reading it to writing it: one that is written back after
    another request deleted it would let its user in again. Taken after
    ``tombstones.write_gate()`` and after the invites' ``records_lock``."""
    return _index.lock()


def membership_exists(membership_id: str) -> bool:
    """Check if a membership exists."""
    return _membership_file(membership_id).exists()


def get_membership(membership_id: str) -> Optional[Dict[str, Any]]:
    """Get a membership by ID, or None if there is none. Raises
    RecordsUnreadable if its file could not be read."""
    return _index.get(membership_id)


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
        RecordsUnreadable: If they may have one (get_user_team_membership)
    """
    with records_lock():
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
        _index.add(membership)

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
    with records_lock():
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
    return delete_memberships([membership_id]) == 1


def delete_memberships(membership_ids: Iterable[str]) -> int:
    """
    Delete memberships, whatever is in their files: the files, and then their
    entries in the index, in one step.

    Returns:
        How many memberships were deleted
    """
    return _index.delete(membership_ids)


def remove_member(user_id: str, team_id: str) -> int:
    """
    Take an account off a team: delete every membership it has of the team.

    There can be more than the one that the team's list shows. Somebody whose
    membership the index lacks, or whose file is broken, is on no list and can
    join again. If the first one were then left, it would let them in again
    once the index is made anew or the file is put right. One of which nobody
    can tell whose it is has to be left. The log names it, for whoever puts it
    right.

    Returns:
        How many memberships were deleted
    """
    with records_lock():
        found = _stored_perhaps_of(user_id, team_id)
        theirs = {membership.id for membership in found
                  if membership.users and membership.teams}
        left = {membership.id for membership in found} - theirs
        deleted = delete_memberships(theirs)
    if left:
        logger.warning(
            "Membership record(s) that cannot be matched, left when somebody "
            "was taken off a team: %s. If one is the same person's, it lets "
            "them in again once it is put right.", ", ".join(sorted(left)))
    return deleted


def _filed_under(bucket: str, key: str) -> List[Dict[str, Any]]:
    """
    The memberships of a team (``byTeam``) or of a user (``byUser``), going by
    the index and by what each of them says itself. A damaged one is left out.

    Nobody is on a team twice. There can be two memberships: whoever lost
    theirs to a broken file could join again, and then somebody put the file
    right. Both were given to them, and nobody has taken either away since, so
    it is the stronger role that counts.
    """
    [other] = set(_FILED_BY.values()) - {_FILED_BY[bucket]}
    counts: Dict[str, Dict[str, Any]] = {}
    for membership in _index.records(_index.load()[bucket].get(key, [])):
        if membership[_FILED_BY[bucket]] != key:
            continue
        first = counts.setdefault(membership[other], membership)
        if ROLES.index(membership["role"]) < ROLES.index(first["role"]):
            counts[membership[other]] = membership
    return list(counts.values())


def get_user_memberships(user_id: str) -> List[Dict[str, Any]]:
    """
    Get all team memberships for a user, one for each team. A damaged one is
    left out.

    Raises:
        RecordsUnreadable: That leaves none, and the user may have one
            (``assert_memberships_readable``)
    """
    for _ in range(2):
        memberships = _filed_under("byUser", user_id)
        if memberships:
            return memberships
        assert_memberships_readable(user_id)
        # A file that was put right just now is found by the second look.
    return []


def get_team_memberships(team_id: str) -> List[Dict[str, Any]]:
    """Get all memberships for a team, one for each user. A damaged one is
    left out."""
    return _filed_under("byTeam", team_id)


def get_user_team_membership(user_id: str, team_id: str) -> Optional[Dict[str, Any]]:
    """
    Get a user's membership for a specific team.

    Returns:
        Membership dict or None if no membership exists

    Raises:
        RecordsUnreadable: There may be one that the server cannot read
            (``assert_memberships_readable``)
    """
    for _ in range(2):
        for membership in _filed_under("byUser", user_id):
            if membership["teamId"] == team_id:
                return membership
        assert_memberships_readable(user_id, [team_id])
        # A file that was put right just now is found by the second look.
    return None


def assert_memberships_readable(user_id: str, teams: Optional[Iterable[str]] = None) -> None:
    """
    For whoever goes by a user's memberships, found none of these ``teams``
    (or none at all) and is about to say so, to refuse something, or to take
    something away, on the strength of that. The lists only leave out what
    cannot be read, and "no" would be a guess: the app never sends a change
    again that was refused, and keeps one that has to wait.

    Raises:
        RecordsUnreadable: The user has a membership (of one of the teams)
            whose file is unreadable, going by what it is filed under. Or most
            memberships are, and nothing says whose they are
    """
    index = _index.load()
    filed = set(index["byUser"].get(user_id, []))
    if teams is not None:
        filed &= {membership_id for team_id in teams
                  for membership_id in index["byTeam"].get(team_id, [])}
    if any(_index.is_unreadable(membership_id) for membership_id in filed):
        raise RecordsUnreadable()
    _index.assert_may_say_none(index)


def assert_memberships_known() -> None:
    """For whoever goes by all the memberships there are. Raises
    RecordsUnreadable if most of them are unreadable and nothing says whose
    they are."""
    _index.assert_may_say_none(_index.load())


def assert_coaches_known(team_id: str) -> None:
    """
    For whoever is about to do something once and for all of a team's coaches,
    such as passing on a message to them. The list of them leaves out one
    whose membership is damaged.

    Raises:
        RecordsUnreadable: A membership of the team is unreadable, and may be
            one more coach's. Or one is broken and the team has no other
            coach. Or most memberships are unreadable, and nothing says whose
            they are
    """
    index = _index.load()
    damaged = [stored for stored in _index.stored(index["byTeam"].get(team_id, []))
               if not stored.whole]
    if any(stored.unreadable for stored in damaged) or (
            damaged and not get_team_coaches(team_id)):
        raise RecordsUnreadable()
    _index.assert_may_say_none(index)


class StoredMembership(NamedTuple):
    """A membership that is stored, whatever has become of its file. Whose it
    is, and of which team, is what the file says. If that is damaged, it is
    also what the index has it under, and there can be none or two of each."""
    id: str
    role: Optional[str]     # None if it is damaged
    unreadable: bool        # Damaged so that it can come back as it was
    users: FrozenSet[str]
    teams: FrozenSet[str]


def _whose(records: Iterable[Stored]) -> List[StoredMembership]:
    """...in the order they were made."""
    return [StoredMembership(stored.id,
                             stored.record["role"] if stored.whole else None,
                             stored.unreadable,
                             frozenset(stored.about("userId", "byUser")),
                             frozenset(stored.about("teamId", "byTeam")))
            for stored in sorted(records, key=lambda s: made_at(s.record))]


def stored_memberships() -> List[StoredMembership]:
    """
    Every membership that is stored, also a damaged one, which no list has.
    For whoever has to find all of a team's or an account's (``erasure``,
    ``account_deletion``), and not for deciding what somebody may do. Reads
    every membership; the files are small.
    """
    return _whose(_index.stored())


def _stored_perhaps_of(user_id: str, team_id: str) -> List[StoredMembership]:
    """Every membership that is stored of this user and this team, also a
    damaged one, or one that the index lacks. And every damaged one that could
    be: nothing says whose it is, or of which team. Reads the user's, those
    that are filed nowhere, and those that are damaged."""
    index = _index.load()
    ids = dict.fromkeys([*index["byUser"].get(user_id, []),
                         *_index.filed_nowhere(index), *index.get(DAMAGED, [])])
    # A file that has become a copy of another's says nothing of this one.
    stored = (s if s.record.get("id", s.id) == s.id else s._replace(record={})
              for s in _index.stored(ids))
    return [membership for membership in _whose(stored)
            if user_id in (membership.users or {user_id})
            and team_id in (membership.teams or {team_id})]


def stored_memberships_of(user_id: str, team_id: str) -> List[StoredMembership]:
    """Every membership that is stored of this user and this team, also a
    damaged one, or one that the index lacks."""
    return [membership for membership in _stored_perhaps_of(user_id, team_id)
            if membership.users and membership.teams]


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


_NO_FILE = object()


def _key_in_file(membership_id: str, field: str) -> Any:
    """What the membership's file gives for ``field``: ``_NO_FILE`` if there
    is no file, and None if it is damaged (so that nothing is concluded from
    it)."""
    try:
        membership = read_record(_membership_file(membership_id)) or {}
    except FileNotFoundError:
        return _NO_FILE
    return membership[field] if _is_membership(membership_id, membership) else None


def _remove_key_from_index(bucket: str, key: str) -> int:
    """Take out of the index what it still files under ``key`` once the
    memberships there have been deleted. See the two functions below."""
    field = _FILED_BY[bucket]
    with _index.update() as index:
        rows = index[bucket]
        listed = rows.get(key, [])
        kept: List[str] = []
        not_stored: List[str] = []
        for membership_id in listed:
            filed_under = _key_in_file(membership_id, field)
            if filed_under is _NO_FILE:
                not_stored.append(membership_id)
            elif filed_under is None or filed_under == key:
                kept.append(membership_id)
            # else: a stored membership of another team (or user), which
            # stays where it belongs and only leaves this list.

        if kept:
            rows[key] = kept
        else:
            # Nothing is filed here any more: no key.
            rows.pop(key, None)

        # An entry with no membership behind it is in the other map as well,
        # where nothing would find it either.
        _index.drop(index, not_stored)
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

    Useful if the index gets out of sync. (One that is damaged is made anew
    by whoever comes across it.)

    Returns:
        The rebuilt index
    """
    return _index.rebuild()
