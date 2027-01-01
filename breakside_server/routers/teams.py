"""
Team endpoints: CRUD, members, roster, games, and active-game lookup.
"""
import logging
from datetime import datetime
from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool

from ._shared import (
    admit_roster_entries,
    assert_memberships_readable,
    assert_team_edit_access,
    delete_team_if_empty,
    erase_scope,
    erase_team,
    create_membership,
    former_player_ids,
    get_current_user,
    game_exists,
    get_optional_user,
    get_team,
    get_team_coaches,
    get_team_games,
    get_team_memberships,
    get_team_players,
    get_user,
    get_user_memberships,
    get_user_team_role,
    get_user_teams,
    import_server_module,
    is_admin,
    is_team_erased,
    is_valid_id,
    list_all_games,
    list_teams,
    may_claim_team_id,
    player_exists,
    refuse_if_closed,
    remove_member,
    roster_ids,
    strip_erased_from_team,
    require_team_access,
    require_team_coach,
    require_team_erase_access,
    save_team,
    set_former_player_ids,
    stored_memberships_of,
    team_closed_error,
    team_dependants,
    team_exists,
    TeamClosed,
    update_team,
    validate_id,
    write_gate,
)
from .games import _enrich_game_with_activity

# The shape of a team document (document_checks.py).
document_checks = import_server_module("document_checks")

# How much an account or a team may make or use (quotas.py).
quotas = import_server_module("quotas")

logger = logging.getLogger(__name__)

router = APIRouter()

# The longest roster a team write may carry. Several times the largest team
# anyone coaches; it is here so that one request cannot ask about tens of
# thousands of player IDs.
MAX_ROSTER_ENTRIES = 500


# =============================================================================
# Team member endpoints
# =============================================================================

@router.get("/api/teams/{team_id}/members")
async def list_team_members(
    team_id: str,
    user: dict = Depends(require_team_access("team_id"))
):
    """
    List all members of a team with their roles.

    Requires: Coach or Viewer access to the team.

    Email addresses are only included for callers who are a coach of this team
    (or an admin), plus the caller's own row. Viewers on a youth team are the
    players and their parents; the coaches never agreed to publish their
    address to the whole roster, and a viewer has no need for anyone else's.
    """
    if not team_exists(team_id):
        raise HTTPException(status_code=404, detail=f"Team {team_id} not found")

    memberships = get_team_memberships(team_id)

    # Coaches administer the roster (they invite and remove people), so they
    # see addresses. Everyone always sees their own.
    may_see_all_emails = (
        is_admin(user["id"])
        or get_user_team_role(user["id"], team_id) == "coach"
    )

    # Enrich with user info
    members = []
    for membership in memberships:
        user_info = get_user(membership["userId"])
        member = {
            "userId": membership["userId"],
            "membershipId": membership["id"],
            "role": membership["role"],
            "joinedAt": membership.get("joinedAt"),
            "displayName": user_info.get("displayName") if user_info else None,
        }
        if may_see_all_emails or membership["userId"] == user["id"]:
            member["email"] = user_info.get("email") if user_info else None
        members.append(member)

    return {"members": members, "count": len(members)}


@router.delete("/api/teams/{team_id}/members/{target_user_id}")
async def remove_team_member(
    team_id: str,
    target_user_id: str,
    user: dict = Depends(require_team_coach("team_id"))
):
    """
    Remove a member from the team.

    Rules:
    - Any coach can remove any member
    - Coaches can remove themselves (unless they're the last coach)

    Requires: Coach access to the team.
    """
    if not team_exists(team_id):
        raise HTTPException(status_code=404, detail=f"Team {team_id} not found")

    # Check if target is a member. Somebody whose membership is damaged is on
    # no list, and is taken off all the same: it could be put right one day.
    held = stored_memberships_of(target_user_id, team_id)
    if not held:
        assert_memberships_readable(target_user_id, [team_id])
        raise HTTPException(status_code=404, detail="User is not a member of this team")

    # Last coach protection. A damaged membership (no role) may be a coach's.
    if any(membership.role in ("coach", None) for membership in held):
        if set(get_team_coaches(team_id)) <= {target_user_id}:
            raise HTTPException(
                status_code=400,
                detail="Cannot remove the last coach. Add another coach first, or delete the team."
            )

    remove_member(target_user_id, team_id)

    return {
        "status": "removed",
        "userId": target_user_id,
        "teamId": team_id
    }


# =============================================================================
# Team endpoints
# =============================================================================

def _name_order(record: Dict[str, Any]) -> str:
    """Sort key: a record's name in lower case, empty when it has none."""
    name = record.get("name")
    return name.lower() if isinstance(name, str) else ""


def _checked_team(team_data: Dict[str, Any], team_id: Any) -> list:
    """Settle the shape of an inbound team document, in place, or refuse the
    request (``document_checks.check_team``). ``team_id`` is the team it is
    written to, if there is one already. Returns the notes of what was cut
    or left out, for ``_log_repairs`` once the team is written."""
    stored = None
    if isinstance(team_id, str) and team_id and team_exists(team_id):
        try:
            stored = get_team(team_id)
        except (OSError, ValueError):
            stored = None
    try:
        return document_checks.check_team(team_data, stored=stored)
    except document_checks.Refused as refused:
        raise HTTPException(status_code=400, detail=refused.detail)


def _log_repairs(team_id: str, repairs: list) -> None:
    if repairs:
        logger.warning("Team %s was stored with repairs: %s", team_id, "; ".join(repairs))


def _checked_roster(team_data: Dict[str, Any]) -> None:
    """Make the roster of an inbound team document a list of player IDs, in
    place, or refuse the request.

    Everything that follows reads ``playerIds`` entry by entry: who may add a
    player, which entries an erasure has retired, what the index records. So
    its shape is settled first, and for everyone, administrators included.
    A roster that is not a list is a 400. An entry that is not a player ID
    (not a string, or with a character no ID has) is left out, and so is the
    second mention of one that is listed twice. No roster, or ``null``, is an
    empty one, as it always was.
    """
    roster = team_data.get("playerIds")
    if roster is None:
        team_data["playerIds"] = []
        return
    if not isinstance(roster, list):
        raise HTTPException(status_code=400, detail="playerIds must be a list of player IDs")
    if len(roster) > MAX_ROSTER_ENTRIES * 4:
        # Far beyond the limit: not worth walking through.
        raise HTTPException(
            status_code=400,
            detail=f"A roster holds at most {MAX_ROSTER_ENTRIES} players",
        )
    kept = list(dict.fromkeys(entry for entry in roster if is_valid_id(entry)))
    if len(kept) > MAX_ROSTER_ENTRIES:
        raise HTTPException(
            status_code=400,
            detail=f"A roster holds at most {MAX_ROSTER_ENTRIES} players",
        )
    team_data["playerIds"] = kept


def _admit_roster(user: dict, team_id: Optional[str], team_data: Dict[str, Any]) -> Dict[str, Any]:
    """Apply the roster rule to an inbound team document, in place.

    ``team_id`` is the stored team being overwritten, or None for a new team.
    See ``admit_roster_entries``: a roster entry lets the team's members read
    the player, so the caller may add only players they could already edit,
    ones the team's roster has or had, or ones that have no record yet.

    Returns what the caller passes on to ``_roster_written`` once the team is
    stored: the entries that were left off, and the roster as it was.
    """
    stored = roster_ids(get_team(team_id)) if team_id else []
    former = former_player_ids(team_id) if team_id else []
    dropped = admit_roster_entries(user, team_data, stored, former)
    if dropped:
        logger.warning(
            "ROSTER: a write to team %s listed %d player(s) the caller may "
            "not add; they were left off and the rest was stored.",
            team_id or "(new)", len(dropped),
        )
    return {"dropped": dropped, "stored": stored, "former": former}


def _roster_written(team_id: str, team_data: Dict[str, Any], admitted: Dict[str, Any]) -> None:
    """After a team write: note which players it took off the roster.

    Those are the ones any coach of the team may put back
    (``admit_roster_entries``). Only a player who has a record is noted: an
    entry made before its record existed was never a say over anybody, and
    must not become one when the record is created later by someone else.
    """
    now = set(roster_ids(team_data))
    taken_off = [entry for entry in admitted["stored"]
                 if entry not in now and player_exists(entry)]
    remembered = [entry for entry in admitted["former"] + taken_off if entry not in now]
    if remembered != admitted["former"]:
        set_former_player_ids(team_id, remembered)


def _team_answer(status: str, team_id: str, admitted: Dict[str, Any]) -> Dict[str, Any]:
    answer = {"status": status, "team_id": team_id, "team": get_team(team_id)}
    if admitted["dropped"]:
        # A write that left players off still answers 200, so it says which.
        answer["droppedPlayerIds"] = admitted["dropped"]
    return answer


@router.post("/api/teams")
async def create_team(
    team_data: Dict[str, Any] = Body(...),
    user: dict = Depends(get_current_user)
):
    """
    Create a new team, or overwrite an existing one the caller coaches.

    If 'id' is provided in the body, it will be used (for offline-created teams).
    Otherwise, an ID will be generated from the name.

    The creator automatically becomes a Coach for the team.

    Requires authentication. This endpoint doubles as the offline-sync upsert,
    so a body ``id`` naming an EXISTING team REPLACES that team's document
    (``update_team`` is a full-document write, not a merge) — that branch
    therefore also requires Coach access to the team being overwritten, the
    same shape as ``POST /api/players``.

    A body ``id`` that names NO team is normally free. It is not when data
    is still stored under it (a team deleted by an older version of the app
    left its games, memberships, invites, events, share links and email lists
    behind, all keyed to the ID): whoever holds the ID holds all of that, so
    creating the team is then for a Coach in the memberships that are still
    there, or an administrator. Anyone else gets 409 and picks another ID.

    ``provided_id`` is validated before it reaches storage because it becomes
    a filesystem path. Unlike a path parameter — which Starlette matches as a
    single segment and uvicorn percent-decodes before routing — a body field
    passes through unnormalized, so ``../`` in it would otherwise escape
    TEAMS_DIR and write anywhere under the data dir.
    """
    if "name" not in team_data:
        raise HTTPException(status_code=400, detail="Team name is required")

    # Check if client provided an ID (offline creation)
    provided_id = team_data.get('id')
    if provided_id:
        validate_id(provided_id, "team id")

    repairs = _checked_team(team_data, provided_id)
    _checked_roster(team_data)

    # Erasure guards, both for the same reason: the offline sync queue re-POSTs
    # whole entities, so a stale device would otherwise undo an erasure here.
    #
    # An erased TEAM is refused outright (410 Gone) — there is nothing left of
    # it to update. Erased PLAYERS are only stripped from the incoming roster,
    # not rejected: a coach editing the roster on a stale device is doing
    # legitimate work, and failing the whole write would lose it.
    if provided_id and is_team_erased(provided_id):
        raise HTTPException(
            status_code=410,
            detail="This team was permanently erased and cannot be recreated."
        )
    strip_erased_from_team(team_data, provided_id)

    # An ID with no record but with data still under it. Asked before the
    # exists-check below, not after it: this is the one await in the handler,
    # and from that check to the write nothing may run in between.
    if provided_id and not team_exists(provided_id):
        left = await run_in_threadpool(team_dependants, provided_id)
        if any(left.values()) and not may_claim_team_id(user, provided_id):
            logger.warning(
                "TEAM: creating a team under an ID that still has data was "
                "refused (%s)",
                ", ".join(f"{kind} {count}" for kind, count in left.items() if count),
            )
            raise HTTPException(
                status_code=409,
                detail=(
                    "This team ID is not available. Create the team again "
                    "so that it gets a new one."
                ),
            )

    # The ID was looked at above, before the await. An erase of what was left
    # under it can have run to its end since, so it is asked again, with the
    # lock held that an ID is closed under: the answer then holds until the
    # record and the creator's membership are both written.
    try:
        with write_gate():
            refuse_if_closed(provided_id)

            # If ID was provided and already exists, this is an update/sync
            if provided_id and team_exists(provided_id):
                assert_team_edit_access(user, provided_id)
                admitted = _admit_roster(user, provided_id, team_data)
                update_team(provided_id, team_data)
                _roster_written(provided_id, team_data, admitted)
                _log_repairs(provided_id, repairs)
                return _team_answer("updated", provided_id, admitted)

            # Create new team: one more for this account to coach. Not before
            # the server can tell that they can be made its coach: a team
            # written without one would be nobody's.
            assert_memberships_readable(
                user["id"], [provided_id] if provided_id else [])
            quotas.may_create_team(user["id"], lambda: sum(
                1 for membership in get_user_memberships(user["id"])
                if membership.get("role") == "coach"))
            admitted = _admit_roster(user, None, team_data)
            team_id = save_team(team_data, provided_id)
            _log_repairs(team_id, repairs)

            # Make the creator a Coach
            try:
                create_membership(
                    team_id=team_id,
                    user_id=user["id"],
                    role="coach",
                    invited_by=None  # Creator, not invited
                )
            except ValueError:
                pass  # Membership already exists (shouldn't happen for new teams)

            return _team_answer("created", team_id, admitted)
    except TeamClosed as closed:
        raise team_closed_error(closed)


@router.get("/api/teams")
async def list_teams_endpoint(user: Optional[dict] = Depends(get_optional_user)):
    """
    List all teams.

    Returns only teams the user has access to.
    Anonymous users get an empty list.
    """
    if not user:
        return {"teams": [], "count": 0}

    # Admin sees all
    if is_admin(user["id"]):
        all_teams = list_teams()
        return {"teams": all_teams, "count": len(all_teams)}

    # Everyone else: the teams they belong to, and only those files are
    # opened (none at all for someone who is on no team).
    teams = []
    for team_id in dict.fromkeys(get_user_teams(user["id"])):
        try:
            team = get_team(team_id)
        except (OSError, ValueError):
            continue  # a membership of a team that is gone, or a file that does not read
        if isinstance(team, dict):
            teams.append(team)
    teams.sort(key=_name_order)

    return {"teams": teams, "count": len(teams)}


@router.get("/api/teams/{team_id}")
async def get_team_endpoint(team_id: str, user: dict = Depends(require_team_access("team_id"))):
    """
    Get a team by ID.

    Requires: Coach or Viewer access to the team.
    """
    if not team_exists(team_id):
        raise HTTPException(status_code=404, detail=f"Team {team_id} not found")

    return get_team(team_id)


@router.put("/api/teams/{team_id}")
async def update_team_endpoint(
    team_id: str,
    team_data: Dict[str, Any] = Body(...),
    user: dict = Depends(require_team_coach("team_id"))
):
    """
    Update a team.

    Requires: Coach access to the team.
    """
    if not team_exists(team_id):
        raise HTTPException(status_code=404, detail=f"Team {team_id} not found")

    repairs = _checked_team(team_data, team_id)
    _checked_roster(team_data)
    strip_erased_from_team(team_data, team_id)
    try:
        # As for a create: the write happens only if the ID still takes
        # writes at that moment, and the record is still there.
        with write_gate():
            refuse_if_closed(team_id)
            admitted = _admit_roster(user, team_id, team_data)
            update_team(team_id, team_data)
            _roster_written(team_id, team_data, admitted)
            _log_repairs(team_id, repairs)
            return _team_answer("updated", team_id, admitted)
    except TeamClosed as closed:
        raise team_closed_error(closed)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"Team {team_id} not found")


@router.delete("/api/teams/{team_id}")
async def delete_team_endpoint(team_id: str, user: dict = Depends(require_team_coach("team_id"))):
    """
    Delete a team that has nothing stored under it but its members.

    Removes the team record together with its memberships and invites, so
    that nothing is left keyed to the ID. The players keep their records and
    the ID can be used again.

    A team that has games, tournament events, share links or email lists is
    not deleted (409): the record is what says whose they are. Erase the
    team instead (``POST .../erase``, below), which removes them with it.

    Requires: Coach access to the team.
    """
    if not team_exists(team_id):
        raise HTTPException(status_code=404, detail=f"Team {team_id} not found")

    # One step: the team takes no writes from the look at what it has until
    # it is gone, so a game that syncs in between is not left with no team.
    left = await run_in_threadpool(delete_team_if_empty, team_id)
    if left is not None:
        raise HTTPException(
            status_code=409,
            detail=(
                "This team still has games, tournament events, share links or "
                "email lists. Deleting it would leave them on the server with "
                "no team. Erase the team instead, which removes them with it."
            ),
        )

    return {"status": "deleted", "team_id": team_id}


@router.get("/api/teams/{team_id}/players")
async def get_team_players_endpoint(team_id: str, user: dict = Depends(require_team_access("team_id"))):
    """
    Get all players for a team (resolved from playerIds).

    Requires: Coach or Viewer access to the team.
    """
    if not team_exists(team_id):
        raise HTTPException(status_code=404, detail=f"Team {team_id} not found")

    players = get_team_players(team_id)
    return {"team_id": team_id, "players": players, "count": len(players)}


@router.get("/api/teams/{team_id}/games")
async def get_team_games_endpoint(team_id: str, user: dict = Depends(require_team_access("team_id"))):
    """
    Get all games for a team.

    Only games that are stored: the list comes from the index, which is a
    cache, and a row for a game that is gone is not passed on (a game's ID
    is made of its date and the two teams' names).

    Requires: Coach or Viewer access to the team.
    """
    if not team_exists(team_id):
        raise HTTPException(status_code=404, detail=f"Team {team_id} not found")

    game_ids = [game_id for game_id in get_team_games(team_id)
                if isinstance(game_id, str) and game_exists(game_id)]
    return {"team_id": team_id, "game_ids": game_ids, "count": len(game_ids)}


@router.get("/api/teams/{team_id}/active-game")
async def get_team_active_game(team_id: str, user: dict = Depends(require_team_access("team_id"))):
    """
    Get the currently active game for a team.

    A game is considered active if it:
    - Has at least one point
    - Has no gameEndTimestamp
    - Was started within the last 6 hours

    Returns the most recently started active game, or 404 if none.
    Requires: Coach or Viewer access to the team.
    """
    if not team_exists(team_id):
        raise HTTPException(status_code=404, detail=f"Team {team_id} not found")

    six_hours_ago = datetime.now().timestamp() - (6 * 60 * 60)

    # From the same lines the list of games is made of: each field is in the
    # form the list has for it whatever the stored game looks like, and a
    # game is read again only after it changed.
    active_games = []
    for line in await run_in_threadpool(list_all_games, [team_id]):
        # Must have at least one point
        if line["points_count"] == 0:
            continue

        # Must not have ended
        if line["game_end_timestamp"]:
            continue

        # Must have started within 6 hours
        start_ts = line["game_start_timestamp"]
        if not isinstance(start_ts, str) or not start_ts:
            continue
        try:
            start_epoch = datetime.fromisoformat(start_ts).timestamp()
            if start_epoch < six_hours_ago:
                continue
        except (ValueError, TypeError):
            continue

        summary = {
            "game_id": line["game_id"],
            "team": line["team"],
            "teamId": line["teamId"],
            "opponent": line["opponent"],
            "game_start_timestamp": start_ts,
            "scores": line["scores"],
            "points_count": line["points_count"],
        }
        _enrich_game_with_activity(summary)
        active_games.append(summary)

    if not active_games:
        raise HTTPException(status_code=404, detail=f"No active game found for team {team_id}")

    # Return the most recently started game
    active_games.sort(key=lambda g: g["game_start_timestamp"], reverse=True)
    return active_games[0]


# =============================================================================
# Erasure — true deletion, as opposed to DELETE above
# =============================================================================
#
# DELETE /api/teams/{id} is for a team with nothing but members, and refuses
# one that has more. These two endpoints erase a team and everything that
# only existed because of it: its games with their backups, shares, invites,
# memberships, tournament events and email lists. They also work on an ID
# whose team record is already gone, for the coaches whose memberships of it
# are still there: that is how what an older delete left behind is removed.
# See storage/erasure.py.


def _team_erasure_response(result: dict, key: str) -> dict:
    return {
        key: result["counts"],
        "warnings": result["warnings"],
        "teamId": result["teamId"],
        "orphanedPlayerIds": result["orphanedPlayerIds"],
    }


@router.get("/api/teams/{team_id}/erase-preview")
async def preview_erase_team(
    team_id: str,
    erase_orphaned_players: bool = False,
    user: dict = Depends(require_team_erase_access)
):
    """
    Report exactly what erasing this team would destroy. Mutates nothing.

    ``orphanedPlayerIds`` are players who are on no other team. They are NOT
    erased by default — a person is not a side effect of deleting a team — so
    the caller has to opt in explicitly. Pass the same
    ``erase_orphaned_players`` value the erase call will use, so the preview
    counts what is actually about to happen.

    Requires: Coach access to the team.
    """
    result = await run_in_threadpool(
        erase_team, team_id, dry_run=True,
        erase_orphaned_players=erase_orphaned_players,
        allowed_teams=erase_scope(user), requested_by=user["id"],
    )
    return _team_erasure_response(result, "willErase")


@router.post("/api/teams/{team_id}/erase")
async def erase_team_endpoint(
    team_id: str,
    erase_orphaned_players: bool = False,
    user: dict = Depends(require_team_erase_access)
):
    """
    Permanently erase a team and its cascade. **Irreversible — there is no undo.**

    Deletes every game whose teamId is this team (directory and all version
    backups), the team's share links, its invites and tournament events, its
    memberships, and the team record itself.

    Players survive by default. Pass ``erase_orphaned_players=true`` to also
    erase those left on no other team — the count is in the preview so that
    choice can be made with the number in view. A player on no other roster
    who is still in another team's games, events or email lists is erased
    with this team all the same. That team's documents are rewritten only if
    the caller coaches it too; otherwise they are left as they are, and a
    warning says for how many players. ``orphanedPlayerIds`` lists the
    players who were not erased with the team: all of those on no other
    roster without the option, and with it only one that another team put on
    its roster in the meantime.

    Idempotent for whoever did it: re-running returns zero counts rather
    than an error.

    Requires: Coach access to the team (for a team whose record is already
    gone, a Coach membership of it that is still stored), or to be the one
    who erased it.
    """
    result = await run_in_threadpool(
        erase_team, team_id, erase_orphaned_players=erase_orphaned_players,
        allowed_teams=erase_scope(user), requested_by=user["id"],
    )
    # Counts only: a team's ID is made from its name.
    logger.info("ERASED a team: %s", result["counts"])
    return _team_erasure_response(result, "erased")
