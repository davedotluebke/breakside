"""
Self-service account deletion (erasure spec § C).

Owns the *policy* for ``DELETE /api/auth/me``: what an account deletion is
allowed to destroy, what it must refuse, and in what order the destruction
happens. ``routers/auth_api.py`` is a thin HTTP wrapper over
``plan_account_deletion()`` / ``execute_account_deletion()``.

Three rules shape everything here:

1. **Self only.** Nothing in this module takes a target user id from a
   request. The router passes the id off the validated JWT and nothing else.

2. **The Supabase auth identity dies first.** If the admin API call fails —
   no admin key configured, network error, non-2xx — the whole operation
   fails and *nothing local is touched*. The alternative failure mode
   (local data gone, auth identity alive) leaves someone who can still sign
   in to an account whose server-side record has vanished; every subsequent
   ``GET /api/auth/me`` would silently re-create it. Half-deleting in the
   other direction (identity gone, some local rows left) is recoverable by an
   operator and unreachable by any user, so that is the direction we fail in.

3. **A team is not one person's to destroy.** See ``plan_account_deletion``.
   A team that was this account's alone goes with it, the way an erased team
   goes (``storage/erasure.py``). A team that carries on is changed in one
   way only: the account's ID is taken out of its records. Its games, its
   roster and its email lists are not this account's to rewrite.

What the server does after the identity is gone is ``delete_local_data``. If
it fails part-way the person may not be able to sign in again to retry, so
the failure is logged for an operator under ``INCOMPLETE_MARKER``, and the
function can be run again on its own to finish.

A deletion does not have the server to itself. While one runs
(``execute_account_deletion``): no other account deletion runs beside it, the
account's own token is refused, and the teams that go with the account take
no writes and no new member. An account whose deletion began stays written
down until it has finished (``storage/deleted_accounts.py``).
"""

import asyncio
import json
import logging
import secrets
import threading
from typing import Any, Dict, List, Optional

from starlette.concurrency import run_in_threadpool

try:  # Both import modes — see routers/_shared.py.
    import config
    from storage import (
        deleted_accounts, erasure, invite_storage, mail_storage,
        membership_storage, player_storage, share_storage, tombstones,
    )
    from storage.file_utils import atomic_write_json
    from storage.game_storage import list_all_games
    from storage.index_storage import get_team_games, rebuild_index, roster_ids
    from storage.invite_storage import StoredInvite, delete_invites, stored_invites
    from storage.json_index import RecordsUnreadable
    from storage.membership_storage import (
        StoredMembership,
        assert_memberships_known,
        delete_memberships,
        remove_user_from_membership_index,
        stored_memberships,
    )
    from storage.share_storage import is_share_valid, list_all_shares
    from storage.team_storage import get_team, list_teams, team_exists
    from storage.user_storage import delete_user, get_user
except ImportError:  # pragma: no cover - exercised by the package import mode
    from breakside_server import config
    from breakside_server.storage import (
        deleted_accounts, erasure, invite_storage, mail_storage,
        membership_storage, player_storage, share_storage, tombstones,
    )
    from breakside_server.storage.file_utils import atomic_write_json
    from breakside_server.storage.game_storage import list_all_games
    from breakside_server.storage.index_storage import (
        get_team_games, rebuild_index, roster_ids,
    )
    from breakside_server.storage.invite_storage import (
        StoredInvite, delete_invites, stored_invites,
    )
    from breakside_server.storage.json_index import RecordsUnreadable
    from breakside_server.storage.membership_storage import (
        StoredMembership,
        assert_memberships_known,
        delete_memberships,
        remove_user_from_membership_index,
        stored_memberships,
    )
    from breakside_server.storage.share_storage import is_share_valid, list_all_shares
    from breakside_server.storage.team_storage import get_team, list_teams, team_exists
    from breakside_server.storage.user_storage import delete_user, get_user

logger = logging.getLogger(__name__)


# The counter keys of the shared preview shape (erasure spec § "Endpoint
# contract"). "players" counts the player records that go with the account:
# those left on no team by the teams it takes with it, and those it created
# that are on no team at all.
COUNT_KEYS = (
    "players", "teams", "games", "versions",
    "events", "memberships", "shares", "invites",
)

# What the log says when the sign-in identity is gone and the rest could not
# be finished. Whoever runs the server looks for this.
INCOMPLETE_MARKER = "ACCOUNT DELETION INCOMPLETE"


class AccountDeletionError(Exception):
    """Base for the refusals this module can raise."""


class TeamHandoverRequired(AccountDeletionError):
    """The user is the last coach of a team other people are still using.

    Carries the offending teams so the caller can name them.
    """

    def __init__(self, teams: List[Dict[str, Any]]):
        self.teams = teams
        names = ", ".join(t.get("name") or t["teamId"] for t in teams)
        super().__init__(
            "You are the only coach of a team that other people are still "
            f"members of ({names}). Promote another coach, or remove the other "
            "members, before deleting your account."
        )


class TeamCascadeNotConfirmed(AccountDeletionError):
    """Deleting would destroy teams; the caller has not said yes to that."""

    def __init__(self, teams: List[Dict[str, Any]]):
        self.teams = teams
        super().__init__(
            "Deleting your account will permanently erase teams where you are "
            "the only member. Re-send with confirm_erase_teams=true once the "
            "user has seen the preview."
        )


class TeamsChanged(AccountDeletionError):
    """Somebody joined a team that was to go with the account, between the
    look at the teams and the hold on them. Nothing was deleted; what the
    deletion would do now is a different thing from what was confirmed."""

    def __init__(self, teams: List[Dict[str, Any]]):
        self.teams = teams
        super().__init__(
            "Somebody joined one of your teams while this was being checked. "
            "Nothing was deleted. Look at what would be deleted now, and "
            "confirm again."
        )


class AnotherDeletionRunning(AccountDeletionError):
    """Another account's deletion did not finish in the time this one was
    prepared to wait for it. Nothing was deleted."""

    def __init__(self):
        super().__init__(
            "Another account is being deleted on this server right now. "
            "Nothing was deleted. Try again in a minute."
        )


class AuthIdentityDeletionFailed(AccountDeletionError):
    """The Supabase auth user could not be deleted, so nothing else was.

    ``configured`` distinguishes "the server cannot do this at all" (no
    service key — an operator problem, 503) from "the call was made and
    failed" (502).

    ``outcome_known`` is False when the call was sent and nothing came back
    that settles it: the identity may be gone all the same. Nothing on this
    server was deleted either way.
    """

    def __init__(self, reason: str, configured: bool = True,
                 outcome_known: bool = True):
        self.reason = reason
        self.configured = configured
        self.outcome_known = outcome_known
        super().__init__(reason)


# What the person is told when the call was sent and its result is not known.
# A second try settles it: an identity that is gone answers "not found", which
# counts as done.
_SIGN_IN_UNSETTLED = (
    "Your sign-in may or may not have been deleted; nothing stored on this "
    "server was. Try again to finish deleting your account."
)


def _empty_counts() -> Dict[str, int]:
    return {key: 0 for key in COUNT_KEYS}


# =============================================================================
# Supabase admin identity deletion
# =============================================================================

def _admin_headers(admin_key: str) -> Dict[str, str]:
    """Request headers that carry a Supabase admin key.

    The legacy ``service_role`` key is a JWT and goes on both headers, as it
    always has. A secret API key (``sb_secret_...``) is not a JWT, and
    Supabase's documentation says to send it on ``apikey``, not as a bearer
    token.
    """
    headers = {"apikey": admin_key}
    if admin_key.startswith("eyJ") and admin_key.count(".") == 2:
        headers["Authorization"] = f"Bearer {admin_key}"
    return headers


async def delete_supabase_auth_user(user_id: str) -> None:
    """Delete the Supabase ``auth.users`` row for ``user_id``.

    Requires an admin key, which is why this is the *first* destructive
    step: a deployment without one must not be able to strip a user's data and
    leave them able to sign back in. ``SUPABASE_SECRET_KEY`` (a secret API
    key, ``sb_secret_...``) is used when set, else ``SUPABASE_SERVICE_KEY``
    (the legacy ``service_role`` JWT).

    A 404 counts as success — the identity is gone, which is all this step is
    asked to guarantee, and it makes a retry after a partial failure work.

    Raises:
        AuthIdentityDeletionFailed: on missing config, transport error, or a
            non-2xx/404 response. The caller must abort without touching disk.
            Its ``outcome_known`` says whether the identity is certainly
            still there: yes if the call never connected or was refused, no
            if it was sent and not answered, or answered with a server error.
    """
    # Read through the module so a test (or a runtime env change) can patch it.
    # Each value is trimmed on its own: a blank SUPABASE_SECRET_KEY must not
    # hide a legacy key that is set, and a stray space must not end up in the
    # address (a 404 from a wrong address would read as "already gone").
    base_url = (getattr(config, "SUPABASE_URL", "") or "").strip().rstrip("/")
    admin_key = (
        (getattr(config, "SUPABASE_SECRET_KEY", "") or "").strip()
        or (getattr(config, "SUPABASE_SERVICE_KEY", "") or "").strip()
    )

    if not base_url or not admin_key:
        raise AuthIdentityDeletionFailed(
            "This server is not configured to delete Supabase accounts "
            "(neither SUPABASE_SECRET_KEY nor SUPABASE_SERVICE_KEY is set). "
            "Nothing was deleted.",
            configured=False,
        )

    import httpx

    url = f"{base_url}/auth/v1/admin/users/{user_id}"
    headers = _admin_headers(admin_key)

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.delete(url, headers=headers)
    except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
        raise AuthIdentityDeletionFailed(
            f"Could not reach the authentication service ({exc}). "
            "Nothing was deleted."
        ) from exc
    except httpx.HTTPError as exc:
        raise AuthIdentityDeletionFailed(
            f"The authentication service did not answer ({exc}). "
            + _SIGN_IN_UNSETTLED, outcome_known=False,
        ) from exc

    if response.status_code == 404:
        logger.info("The sign-in identity of an account being deleted was already gone")
        return
    if response.status_code >= 500:
        raise AuthIdentityDeletionFailed(
            "The authentication service failed while deleting this account "
            f"(HTTP {response.status_code}). " + _SIGN_IN_UNSETTLED,
            outcome_known=False,
        )
    if response.status_code >= 400:
        raise AuthIdentityDeletionFailed(
            "The authentication service refused to delete this account "
            f"(HTTP {response.status_code}). Nothing was deleted."
        )


# =============================================================================
# The teams that go with the account
# =============================================================================
#
# A team whose only member is the departing account is erased exactly as a
# coach erases a team from its settings (storage/erasure.py), with the option
# to erase the players it leaves on no team switched on: its games and their
# backups, share links, invites, tournament events and email lists go, the ID
# is retired so that a device still holding the team cannot send it back, and
# the players who were on no other team are erased too. Nobody would be left
# who could open, edit or erase those players' records afterwards.
#
# One thing is narrower than when a coach does it by hand. There, a player on
# no other roster who is still in the games of another team the coach also
# coaches is erased from those games as well. Here the player's record is
# erased all the same, and that other team's documents are left as they are:
# the team carries on, and its history is not rewritten because one of its
# coaches closed their account. Only the teams that go with the account are
# rewritten (``allowed_teams`` below).

def _erase_team_for_account(team_id: str, going: List[str], gone: List[str], *,
                            dry_run: bool):
    """Erase one team that was this account's alone, or with ``dry_run`` say
    what that would erase:
    ``(counts, players_kept, links_left, named_elsewhere)``.

    ``going`` are all the teams that go with the account and ``gone`` the
    ones already dealt with. ``players_kept`` are the players this leaves on
    no roster and does not erase; there are none unless another team put one
    on its roster while this was running. ``links_left`` is how many damaged
    share links stay because they could be any team's: the same ones,
    whichever team is asked about. ``named_elsewhere`` is how many of the
    players erased with the team are still in the games, events or email
    lists of a team that carries on; those documents stay as they are.
    """
    result = erasure.erase_team(
        team_id,
        dry_run=dry_run,
        erase_orphaned_players=True,
        allowed_teams=going,
        # Not recorded: the account asking is the one being deleted.
        requested_by=None,
        already_gone=gone,
    )
    counts = {key: int(result["counts"].get(key) or 0) for key in COUNT_KEYS}
    left = len(result["orphanedPlayerIds"])
    kept = left - counts["players"] if dry_run else left
    return (counts, max(kept, 0), result["unmatchedShares"],
            result["playersNamedElsewhere"])


def _games_by_team() -> Dict[str, List[str]]:
    """One pass over every stored game, grouped by ``teamId``.

    Callers that ask about several teams must build this once and pass it in;
    a scan per team is a full re-read of every game document on the server.
    """
    grouped: Dict[str, List[str]] = {}
    for meta in list_all_games():
        team_id = meta.get("teamId")
        if team_id:
            grouped.setdefault(team_id, []).append(meta["game_id"])
    return grouped


def _team_game_ids(team_id: str, grouped: Optional[Dict[str, List[str]]] = None) -> List[str]:
    """Every game belonging to ``team_id``.

    Union of the index bucket and a scan of stored games: the index is a cache
    and a stale entry here means a game survives an "erasure", which is exactly
    the failure this feature exists to prevent.
    """
    if grouped is None:
        grouped = _games_by_team()
    ids = set(get_team_games(team_id) or [])
    ids.update(grouped.get(team_id, []))
    return sorted(ids)


def _has_content_left(team_id: str) -> bool:
    """Whether an ID with no team record still has a team's content stored
    under it: games, tournament events, share links or email lists."""
    left = erasure.team_dependants(team_id)
    return any(left[kind] for kind in ("games", "events", "shares", "mail"))


# =============================================================================
# Player records only this account could reach
# =============================================================================
#
# A player record on no team's roster can be opened by whoever created it and
# by nobody else. When that account goes, so does the last way in. Such a
# record is erased with the account, whether or not a team still has the
# player in a game, an event or an email list. Those documents are that
# team's: they stay as they are, and the preview says how many of the players
# that goes for.

def _loose_player_ids(user_id: str) -> List[str]:
    """The player records this account created that are on no roster."""
    rostered = set()
    for team in list_teams():
        rostered.update(roster_ids(team))
    return sorted(
        player["id"] for player in player_storage.list_players()
        if player.get("createdBy") == user_id
        and isinstance(player.get("id"), str)
        and player["id"] not in rostered
    )


# =============================================================================
# Scrubbing the user id out of records that survive
# =============================================================================
#
# Deleting the user's own files is not enough. A user id is written into other
# people's records as an audit field — who created this share, who invited this
# member, who redeemed this invite — and every one of those is a live reference
# to an account that is supposed to be gone. Erasing the referring record
# instead would destroy somebody else's data (a share the team's parents are
# still watching, a membership that is not ours to revoke), so the reference is
# replaced with an opaque per-erasure tombstone and the record itself is left
# alone. Same reasoning as the player tombstones in spec § A.
#
# Every persisted field that holds a user id (grep for the names below):
#     players/*.json       createdBy
#     shares/*.json        createdBy, revokedBy
#     invites/*.json       createdBy, revokedBy, usedBy[].userId
#     memberships/*.json   userId, invitedBy   <- userId records are deleted
#                                                 outright; invitedBy is scrubbed
#     memberships/_index.json   a key of byUser   <- goes once the memberships
#                                                 have (the one index file
#                                                 that is keyed by user)
# Controller state (roles, coach pings) is in-memory only and dies with the
# process, so there is nothing to scrub there.

def _mint_user_tombstone() -> str:
    """Per-erasure opaque stand-in, e.g. ``deleted-user-9f2c41d7``.

    Per-erasure rather than one global sentinel for the same reason § A mints
    one per player: two different deleted accounts must not collapse into a
    single apparent actor in an audit trail. Eight hex digits, as for a
    player, so that two of them do not come out the same by chance.
    """
    return f"deleted-user-{secrets.token_hex(4)}"


def _scrub_json_file(path, user_id: str, tombstone: str, dry_run: bool) -> int:
    """Replace ``user_id`` with ``tombstone`` in one entity file.

    Returns the number of fields that changed (0 if the file did not mention
    the user). Raw read/modify/write rather than the storage modules' save()
    helpers deliberately: this must not bump ``updatedAt``, re-run defaults, or
    re-index somebody else's record just to redact one audit field.
    Called under the lock that a delete of the record holds: a file deleted
    between the read and the write would be there again.
    """
    try:
        with open(path, "r") as handle:
            data = json.load(handle)
    except (OSError, ValueError, RecursionError):
        return 0
    if not isinstance(data, dict):
        return 0

    changed = 0
    for field in ("createdBy", "revokedBy", "invitedBy"):
        if data.get(field) == user_id:
            data[field] = tombstone
            changed += 1
    used_by = data.get("usedBy")
    for entry in used_by if isinstance(used_by, list) else ():
        if isinstance(entry, dict) and entry.get("userId") == user_id:
            entry["userId"] = tombstone
            changed += 1

    if changed and not dry_run:
        atomic_write_json(path, data)
    return changed


def _scrub_user_references(
    user_id: str,
    tombstone: str,
    dry_run: bool,
    skip_team_ids=(),
) -> int:
    """Redact ``user_id`` from every surviving record that names them.

    ``skip_team_ids`` exists for the dry run only: at preview time the records
    belonging to a team the cascade is about to erase are still on disk, and
    counting them would warn the user that references "on teams that continue
    without you" will be redacted when in fact nothing is going to survive.

    Directories are read off the storage modules at call time (not captured at
    import) so a patched test data dir is honoured.
    """
    doomed = set(skip_team_ids)
    changed = 0
    # Each with the lock that a delete of one of its records holds.
    dirs = [
        (player_storage.PLAYERS_DIR, player_storage.player_lock),
        (share_storage.SHARES_DIR, lambda _: share_storage.records_lock()),
        (invite_storage.INVITES_DIR, lambda _: invite_storage.records_lock()),
        (membership_storage.MEMBERSHIPS_DIR, lambda _: membership_storage.records_lock()),
    ]
    for directory, lock_of in dirs:
        if not directory.exists():
            continue
        for path in directory.glob("*.json"):
            if path.name.startswith("_"):  # index files, not entities
                continue
            if doomed and _entity_team_id(path) in doomed:
                continue
            with lock_of(path.stem):
                changed += _scrub_json_file(path, user_id, tombstone, dry_run)
    return changed


def _entity_team_id(path) -> Optional[str]:
    """The ``teamId`` of a share/invite/membership file, or None."""
    try:
        with open(path, "r") as handle:
            data = json.load(handle)
    except (OSError, ValueError, RecursionError):
        return None
    team_id = data.get("teamId") if isinstance(data, dict) else None
    return team_id if isinstance(team_id, str) else None


# =============================================================================
# Planning (drives both the preview and the guard rails on the real delete)
# =============================================================================

def _team_name(team_id: str) -> str:
    try:
        return get_team(team_id).get("name") or team_id
    except (FileNotFoundError, KeyError):
        return team_id


def _plural(count: int, one: str, many: Optional[str] = None) -> str:
    return f"{count} {one if count == 1 else (many or one + 's')}"


def _email_list_traces(user_id: str, going: List[str]) -> Dict[str, int]:
    """Where this account's address stays in the email lists of teams that
    carry on: ``{"lists": teams whose lists it is on, "log": teams whose
    email log has mail from it}``.

    An address on a list was put there by that team's coach (a parent, a
    manager), and the log is the team's record of what was sent to it. Both
    belong to the team, so they are reported and left.
    """
    email = ((get_user(user_id) or {}).get("email") or "").strip().lower()
    traces = {"lists": 0, "log": 0}
    if not email:
        return traces
    doomed = set(going)
    for directory in mail_storage.list_mail_directories():
        team_id = directory.get("teamId")
        if not team_id or team_id in doomed:
            continue
        contacts = list(directory.get("contacts") or [])
        for event in directory.get("events") or []:
            contacts.extend(event.get("contacts") or [])
        if any(email in [str(a).lower() for a in contact.get("emails") or []]
               for contact in contacts):
            traces["lists"] += 1
        if any(str(entry.get("from") or "").lower() == email
               for entry in mail_storage.read_mail_log(team_id, limit=1_000_000)):
            traces["log"] += 1
    return traces


def plan_account_deletion(user_id: str) -> Dict[str, Any]:
    """Work out exactly what deleting ``user_id`` would destroy. Read-only.

    The same traversal backs ``GET /api/auth/me/delete-preview`` and the guard
    rails inside ``execute_account_deletion``, so the confirm dialog cannot
    describe one outcome while the delete performs another.

    The sole-coach question splits three ways, and the split is the whole
    design decision:

    * **Sole coach, other members present** → *blocked*. Cascading would
      destroy a team other people are actively using, and skipping the team
      would leave it with no one able to administer it, invite anyone, or
      delete it. Neither is this user's call to make unilaterally, so the
      account deletion refuses and names the teams. The remedy is in the app
      already: promote another coach, or remove the other members.
    * **Sole coach and sole member** → *cascade, on explicit confirmation*.
      The account is the team's entire population; leaving it behind creates
      an unreachable orphan whose contents are the departing user's own
      roster and games. Erasing it is the privacy-correct outcome, but it is
      never a side effect: the caller has to pass ``confirm_erase_teams``
      after the user has seen these counts.
    * **Not the sole coach (or only a viewer)** → nothing special. The
      membership goes, the team carries on.

    A membership whose file is damaged (``storage/json_index.py``) does not
    say as what, and perhaps not of which team, and an erase cannot be taken
    back. So nobody is told that a team is theirs alone while such a file may
    say otherwise. Somebody else's makes them a member like any other, but no
    coach. If it is the account's own and there is no other coach, or if a
    team is to go with the account and one that cannot be opened could be of
    any team, the server cannot tell, and nothing is deleted until the file
    has been put right. (One that is torn, and that nothing places, will never
    say more than it does now. It keeps nobody.)

    Returns a superset of the spec's preview shape: ``willErase`` + ``warnings``
    plus the structured fields the confirm dialog needs.

    Reads every game's current file, so call it off the event loop.

    Raises:
        RecordsUnreadable: The server cannot tell, as above, or because most
            memberships cannot be opened.
    """
    assert_memberships_known()
    stored = stored_memberships()
    mine = [m for m in stored if user_id in m.users]
    of_any_team = [m for m in stored if m.unreadable and not m.teams]
    # What the account is on each of its teams: more than one thing if it
    # joined again because its membership was damaged (that one has no role).
    roles: Dict[str, set] = {}
    for membership in mine:
        for team_id in sorted(membership.teams):
            roles.setdefault(team_id, set()).add(membership.role)

    blocking_teams: List[Dict[str, Any]] = []
    cascade_team_ids: List[str] = []
    unclear = [m for m in mine if not m.teams]

    for team_id, held in roles.items():
        others = _other_members(team_id, user_id, stored)
        if any(m.role == "coach" for m in others):
            continue
        if held.isdisjoint({"coach", None}):
            continue
        if not others and not team_exists(team_id) and not _has_content_left(team_id):
            # The membership points at nothing: it is deleted with the rest,
            # and there is no team to erase.
            continue
        if "coach" not in held:
            unclear.extend(m for m in mine if team_id in m.teams)
        elif others:
            blocking_teams.append({
                "teamId": team_id,
                "name": _team_name(team_id),
                "otherMemberCount": len({m.users or m.id for m in others}),
                "damagedMembershipCount": sum(1 for m in others if m.role is None),
            })
        else:
            # Also a team whose record was deleted while its games or lists
            # stayed behind. This account is the only one that can still
            # reach them, so they go with it like a team would.
            cascade_team_ids.append(team_id)
            unclear.extend(of_any_team)

    if unclear:
        logger.warning(
            "Account deletion: stopped, and nothing was deleted. It might "
            "leave a team without a coach, or take one that others are still "
            "on, and what would say so is damaged. Memberships to put right: %s",
            ", ".join(sorted({m.id for m in unclear})))
        raise RecordsUnreadable()

    counts = _empty_counts()
    teams_to_erase: List[Dict[str, Any]] = []
    players_kept = links_left = named_elsewhere = 0
    for position, team_id in enumerate(cascade_team_ids):
        team_counts, kept, links_left, elsewhere = _erase_team_for_account(
            team_id, cascade_team_ids, cascade_team_ids[:position], dry_run=True)
        for key, value in team_counts.items():
            counts[key] += value
        players_kept += kept
        # A player is counted with one team only (``already_gone``), so the
        # teams' numbers add up.
        named_elsewhere += elsewhere
        teams_to_erase.append({
            "teamId": team_id,
            "name": _team_name(team_id),
            "games": team_counts["games"],
        })

    # Records this account created that are on no roster. They go with it,
    # whether or not another team's documents mention the player. No roster
    # lists one of them, so none was counted with a team above.
    loose = _loose_player_ids(user_id)
    counts["players"] += len(loose)
    named_elsewhere += len(erasure.players_named_elsewhere(
        loose, ignoring_teams=cascade_team_ids))

    # Memberships on surviving teams, plus the invites this user minted there.
    # The cascade already counted the memberships and invites of the teams it
    # erases, so only the remainder is added here.
    counts["memberships"] += sum(1 for m in mine if m.teams.isdisjoint(cascade_team_ids))
    counts["invites"] += len(_invites_made_by(user_id, going=cascade_team_ids))

    warnings: List[str] = []
    if counts["players"]:
        warnings.append(
            f"{_plural(counts['players'], 'player')} on no other team will be "
            "permanently erased."
        )
    if players_kept:
        warnings.append(
            f"{_plural(players_kept, 'player record')} will be kept, because "
            "another team's roster lists "
            f"{'that player' if players_kept == 1 else 'those players'}."
        )
    if named_elsewhere:
        warnings.append(
            f"{named_elsewhere} of those players "
            f"{'is' if named_elsewhere == 1 else 'are'} also in another team's "
            "games, events or email lists. The record is erased; what "
            "another team has written down is that team's and stays as it is. "
            f"To have a name taken out there, {erasure.WRITE_TO_US}."
        )
    lists_going = sum(1 for team_id in cascade_team_ids
                      if mail_storage.team_has_mail(team_id))
    if lists_going:
        warnings.append(
            f"The email lists of {_plural(lists_going, 'team')} will be deleted "
            "with " + ("it" if lists_going == 1 else "them") + ", and their "
            "addresses stop working."
        )
    traces = _email_list_traces(user_id, cascade_team_ids)
    if traces["lists"]:
        warnings.append(
            f"Your email address is on the email lists of "
            f"{_plural(traces['lists'], 'team')} that will continue. Deleting "
            "your account does not take it off; ask a coach of that team."
        )
    if traces["log"]:
        warnings.append(
            f"The email log of {_plural(traces['log'], 'team')} that will "
            "continue keeps the messages you sent to its lists, with your "
            "address."
        )
    surviving_shares = _live_shares_made_by(user_id, going=cascade_team_ids)
    if surviving_shares:
        warnings.append(
            f"{surviving_shares} public share link{'s' if surviving_shares != 1 else ''} "
            "you created stay live on teams that continue without you. Their "
            "coaches can revoke them."
        )
    if links_left:
        warnings.append(
            f"{_plural(links_left, 'damaged share link')} cannot be matched to "
            "a team and will remain. Such a link opens nothing, but it may "
            "have belonged to a team that is erased with your account."
        )
    records_left = len(_damaged_access_records(going=cascade_team_ids))
    if records_left:
        warnings.append(
            f"{_plural(records_left, 'damaged invite or membership', 'damaged invites or memberships')} "
            "cannot be matched to an account and will remain. "
            f"{'It lets' if records_left == 1 else 'They let'} nobody in, but "
            "may have to do with yours."
        )
    if counts["games"]:
        warnings.append(
            f"{counts['games']} game{'s' if counts['games'] != 1 else ''} and "
            f"{counts['versions']} stored version{'s' if counts['versions'] != 1 else ''} "
            "will be permanently deleted."
        )
    # Deliberately unnumbered — the exact figure is only knowable after the
    # cascade has run, and it comes back on the delete. Records on doomed
    # teams are excluded so this does not promise a redaction on data that is
    # about to be deleted outright.
    if _scrub_user_references(
        user_id, "", dry_run=True, skip_team_ids=cascade_team_ids
    ):
        warnings.append(
            "Records on teams that continue without you (share and invite "
            "history) will have your account ID replaced with an anonymous "
            "placeholder."
        )

    return {
        "willErase": counts,
        "warnings": warnings,
        "blockers": [_blocker(team) for team in blocking_teams],
        "blockingTeams": blocking_teams,
        "teamsToErase": teams_to_erase,
        "canDelete": not blocking_teams,
        "requiresTeamCascadeConfirmation": bool(teams_to_erase),
        "user": _public_user(user_id),
    }


def _blocker(team: Dict[str, Any]) -> str:
    """Why the account cannot be deleted yet, for one team, as the user reads it."""
    said = (f"You are the only coach of \"{team['name']}\", which has "
            f"{_plural(team['otherMemberCount'], 'other member')}.")
    damaged = team["damagedMembershipCount"]
    if damaged:
        said += (f" {_plural(damaged, 'membership')} of this team cannot be read, "
                 "so the app does not show it. Whoever runs the server has to put "
                 "that right.")
    return said


def _public_user(user_id: str) -> Optional[Dict[str, Any]]:
    user = get_user(user_id)
    if not user:
        return None
    return {
        "id": user.get("id"),
        "email": user.get("email"),
        "displayName": user.get("displayName"),
    }


def _invites_made_by(user_id: str, going=()) -> List[StoredInvite]:
    """Every invite this account made, on whatever team, but for the teams
    in ``going``, whose invites go with them.

    They are deleted along with the account: an invite is a live credential
    granting membership on the authority of a coach who no longer exists. The
    remaining coaches can issue a new one in two taps. That holds as much for
    a team the account has left since as for one it is still on.
    """
    return [invite for invite in stored_invites()
            if invite.made_by == user_id and invite.teams.isdisjoint(going)]


def _damaged_access_records(going=()) -> List[str]:
    """The damaged invites and memberships that nothing matches to an account,
    but for those of the teams in ``going``, by their IDs, which are random.
    They stay: one that this account made, or that was its own, cannot be told
    from anybody else's."""
    return [invite.id for invite in stored_invites()
            if invite.damaged and not invite.made_by and invite.teams.isdisjoint(going)
            ] + [membership.id for membership in stored_memberships()
                 if not membership.users and membership.teams.isdisjoint(going)]


def _live_shares_made_by(user_id: str, going=()) -> int:
    """Public share links this account made, to a game or to an event, that
    still work and whose team carries on.

    Counted for the warning only. Revoking them would break live viewing for
    parents and players of a team that is carrying on without this user, and
    the share exposes the *team's* game rather than this user's identity.
    """
    going = set(going)
    grouped = _games_by_team()   # one scan for all of the teams, not one each
    going_games = {game_id for team_id in going
                   for game_id in _team_game_ids(team_id, grouped)}
    return sum(
        1 for share in list_all_shares()
        if share.get("createdBy") == user_id
        and is_share_valid(share)
        and share.get("teamId") not in going
        and share.get("gameId") not in going_games
    )


# =============================================================================
# Execution
# =============================================================================

# One account deletion at a time, from its look at the teams to the end of
# what it deletes. Two coaches of one team who delete their accounts in the
# same moment would otherwise each be told that the other is still there, and
# the team would be left with no coach. The second waits, and is then looked
# at as things are once the first is gone.
#
# A plain lock that is asked for again and again, not an asyncio one: the
# wait must not block the event loop, and an asyncio lock belongs to the loop
# that first waited on it.
_TURN = threading.Lock()
_TURN_POLL_SECONDS = 0.05
# A deletion is one call to the sign-in service, which gives up after fifteen
# seconds, and some seconds of work here. Whoever waits longer than this is
# told to try again instead of being kept waiting.
_TURN_WAIT_SECONDS = 60.0


async def _wait_for_turn() -> None:
    waited = 0.0
    while not _TURN.acquire(blocking=False):
        if waited >= _TURN_WAIT_SECONDS:
            raise AnotherDeletionRunning()
        await asyncio.sleep(_TURN_POLL_SECONDS)
        waited += _TURN_POLL_SECONDS


async def execute_account_deletion(
    user_id: str,
    confirm_erase_teams: bool = False,
) -> Dict[str, Any]:
    """Irreversibly delete ``user_id``. See the module docstring for ordering.

    Raises:
        TeamHandoverRequired: sole coach of a team others still use.
        TeamCascadeNotConfirmed: teams would be erased and the caller has not
            confirmed that.
        TeamsChanged: somebody joined one of those teams in the meantime.
        AnotherDeletionRunning: another account's deletion is taking too long.
        AuthIdentityDeletionFailed: the Supabase identity was not deleted, or
            may not have been; nothing local was touched.
    """
    await _wait_for_turn()
    try:
        return await _delete_account(user_id, confirm_erase_teams)
    finally:
        _TURN.release()


async def _delete_account(user_id: str, confirm_erase_teams: bool) -> Dict[str, Any]:
    held_teams: List[str] = []
    # How far it got, for what is said if it stops: "looking" has changed
    # nothing, "sign-in" has sent the one call that cannot be taken back, and
    # "deleting" is the work on this server once that call has succeeded.
    stage = "looking"
    # From here on the account's own token is refused. Whatever else it sends
    # (another device, a sync still queued) is answered as if it were gone
    # already, so it can write nothing new behind this.
    deleted_accounts.hold(user_id)
    try:
        # Everything but the one network call runs in a worker thread. It
        # reads every game at least once, and the event loop is the only one
        # there is.
        plan = await run_in_threadpool(
            _plan_and_hold, user_id, confirm_erase_teams, held_teams)

        # Step 1 — the auth identity. Anything raised here leaves disk
        # untouched, but for the note that a deletion began.
        deleted_accounts.note_started(user_id)
        stage = "sign-in"
        await delete_supabase_auth_user(user_id)

        stage = "deleting"
        return await run_in_threadpool(_delete_local_data, user_id, plan)
    except BaseException as exc:
        # BaseException: a cancelled request and a process told to stop end
        # the work as surely as an error does.
        if stage == "looking" or (
                stage == "sign-in" and getattr(exc, "outcome_known", False)):
            # Nothing was deleted, here or at the sign-in service.
            deleted_accounts.note_finished(user_id)
        elif stage == "sign-in":
            # Only somebody who can look at the sign-in service can tell.
            # The account ID is in this line on purpose, as in the next.
            logger.error(
                "%s for account %s: the call that deletes the sign-in "
                "identity was sent and its result is not known (%s: %s). "
                "Nothing on this server was deleted. If the identity is "
                "gone, finish with account_deletion.delete_local_data.",
                INCOMPLETE_MARKER, user_id, type(exc).__name__, exc,
            )
        else:
            # From here on the person may be unable to sign in and try again,
            # so somebody else has to hear about it. The account ID is what
            # an operator needs to finish the job.
            logger.error(
                "%s for account %s: the sign-in identity is deleted and the data "
                "on this server is not all gone (%s: %s). Finish it with "
                "account_deletion.delete_local_data.",
                INCOMPLETE_MARKER, user_id, type(exc).__name__, exc,
            )
        raise
    finally:
        for team_id in held_teams:
            tombstones.reopen_team(team_id)
        # After a deletion that finished, the account is on the list of
        # deleted accounts by now and stays refused. After one that did not,
        # the person can send the request again.
        deleted_accounts.release(user_id)


def _plan_and_hold(user_id: str, confirm_erase_teams: bool,
                   held_teams: List[str]) -> Dict[str, Any]:
    """The plan, with the teams it erases closed to writes and to new
    members. Appends each team it closes to ``held_teams``, for the caller to
    open again whatever happens.

    The call to the sign-in service comes next and takes a moment. A team
    that is to go with the account must still be the account's alone when
    that call returns, because by then nothing can be refused any more.
    """
    plan = plan_account_deletion(user_id)
    _refuse_unless_ready(plan, confirm_erase_teams)
    for team in plan["teamsToErase"]:
        tombstones.close_team_for_delete(team["teamId"])
        held_teams.append(team["teamId"])
    # Closed now. Whoever joined between the look above and here is a member.
    stored = stored_memberships()
    joined = [team for team in plan["teamsToErase"]
              if _other_members(team["teamId"], user_id, stored)]
    if joined:
        raise TeamsChanged(joined)
    return plan


def _other_members(team_id: str, user_id: str,
                   stored: List[StoredMembership]) -> List[StoredMembership]:
    """The memberships of a team that are not this account's, as far as anybody
    can tell: a damaged one is somebody else's unless the look-up file has it
    under the account."""
    return [m for m in stored if team_id in m.teams and m.users != {user_id}]


def report_unfinished() -> int:
    """Log, for an operator, each deletion that began and is not recorded as
    finished; returns how many. For when the server starts: one that failed
    was logged when it did, one whose process was killed was not."""
    started = deleted_accounts.unfinished()
    for account, since in started.items():
        logger.error(
            "%s for account %s: its deletion began at %s and is not recorded "
            "as finished. The sign-in identity may be gone. If it is, finish "
            "with account_deletion.delete_local_data.",
            INCOMPLETE_MARKER, account, since,
        )
    return len(started)


def _refuse_unless_ready(plan: Dict[str, Any], confirm_erase_teams: bool) -> None:
    if plan["blockingTeams"]:
        raise TeamHandoverRequired(plan["blockingTeams"])
    if plan["teamsToErase"] and not confirm_erase_teams:
        raise TeamCascadeNotConfirmed(plan["teamsToErase"])


def delete_local_data(user_id: str, confirm_erase_teams: bool = False) -> Dict[str, Any]:
    """Everything an account deletion does on this server, and nothing at the
    sign-in service. Blocking; safe to run again.

    For finishing a deletion that stopped part-way (see ``INCOMPLETE_MARKER``):
    the identity is already gone then, and what is left is whatever the first
    run did not reach. Refuses exactly as a deletion does.

    Run by hand it has no hold on anything a running server does meanwhile.
    A team that has gained a member by the time it is reached is kept, and
    named in ``teamsKept``.
    """
    plan = plan_account_deletion(user_id)
    _refuse_unless_ready(plan, confirm_erase_teams)
    return _delete_local_data(user_id, plan)


def _delete_local_data(user_id: str, plan: Dict[str, Any]) -> Dict[str, Any]:
    erased = _empty_counts()

    # Step 2 — teams whose only member was this account. A deletion made
    # through the API has held them closed since it looked, so nobody else is
    # on one of them. One run by hand looks again: a team somebody has joined
    # since is theirs as well now, and nothing can be refused any more.
    planned = [t["teamId"] for t in plan["teamsToErase"]]
    stored = stored_memberships()
    teams_kept = [team_id for team_id in planned
                  if _other_members(team_id, user_id, stored)]
    if teams_kept:
        logger.warning(
            "Account deletion: %d team(s) that were to go with the account "
            "have another member by now and are kept", len(teams_kept))
    cascaded_team_ids = [team_id for team_id in planned if team_id not in teams_kept]
    for position, team_id in enumerate(cascaded_team_ids):
        team_counts, _, _, _ = _erase_team_for_account(
            team_id, cascaded_team_ids, cascaded_team_ids[:position], dry_run=False)
        for key, value in team_counts.items():
            erased[key] += value

    # Step 3 — the invites this account made on teams that carry on. Those
    # of the teams erased above went with them.
    erased["invites"] += delete_invites(
        invite.id for invite in _invites_made_by(user_id))

    # Step 4 — remaining memberships. Re-read rather than reusing the plan's
    # list: the cascade above already removed its own.
    erased["memberships"] += delete_memberships(
        membership.id for membership in stored_memberships()
        if user_id in membership.users)
    # ...and what the index of memberships still files under the account
    # with no membership behind it. Nothing above comes across such an entry,
    # and the account's ID is its key there.
    remove_user_from_membership_index(user_id)
    left = _damaged_access_records()
    if left:
        logger.warning("Account deletion: damaged invites and memberships that could not "
                       "be matched to an account are left: %s", ", ".join(left))

    # Step 5 — player records only this account could reach. Each is erased
    # unless a roster lists the player by now; what another team's documents
    # say about one of them is left as it is.
    loose_erased, _ = erasure.erase_players(
        _loose_player_ids(user_id), allowed_teams=cascaded_team_ids, requested_by=None)
    erased["players"] += len(loose_erased)

    # Step 6 — redact the user id from records that legitimately survive.
    # After the deletions above, so nothing is rewritten on its way to the bin.
    references_scrubbed = _scrub_user_references(
        user_id, _mint_user_tombstone(), dry_run=False
    )
    # ...and from the record of erasures this account asked for. Those stay
    # on record; who asked does not.
    tombstones.forget_requester(user_id)

    if cascaded_team_ids:
        # Cheap enough for a once-per-account operation, and it cannot leave a
        # stale bucket pointing at an erased team the way targeted edits can.
        rebuild_index()

    # Step 7 — the user record itself. Last, so a crash before here leaves a
    # user whose memberships are gone rather than memberships pointing at a
    # user who isn't there. Reported outside ``erased``, which keeps exactly
    # the spec's counter keys.
    user_record_deleted = delete_user(user_id)

    # Step 8 — from now on a token of this account is refused, however long
    # it still has to run. Straight after the record goes, with nothing in
    # between: a request made with the token would write the record afresh.
    # And only once everything above is done: until then the person can send
    # the request again and have it finish.
    deleted_accounts.remember(user_id)
    deleted_accounts.note_finished(user_id)

    # Counts only. The log outlives the account, and a team's ID is its name.
    logger.info(
        "Account deleted: %s (teams erased with it: %d)",
        erased, len(cascaded_team_ids),
    )

    return {
        "erased": erased,
        "warnings": plan["warnings"],
        "userRecordDeleted": user_record_deleted,
        "referencesScrubbed": references_scrubbed,
        "teamsKept": teams_kept,
    }
