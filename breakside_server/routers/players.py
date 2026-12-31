"""
Player endpoints.

Player records are private: reads require membership of a team the player is
on; writes require coach access (see auth.dependencies).
"""
import logging
import os
from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool

from ._shared import (
    ErasureBlocked,
    ErasureNotPermitted,
    assert_player_edit_access,
    assert_team_edit_access,
    auth_required,
    erase_player,
    erase_scope,
    game_exists,
    get_teams_listing_player,
    get_current_user,
    get_optional_user,
    get_player,
    get_player_games,
    get_player_teams,
    get_team,
    get_team_players,
    get_user_teams,
    import_server_module,
    is_admin,
    is_player_erased,
    link_player_to_team,
    list_players,
    player_exists,
    release_roster_entries,
    require_player_edit_access,
    require_player_erase_access,
    require_player_read_access,
    save_player,
    update_player,
    validate_id,
)
from ._shared import delete_player as delete_player_storage

logger = logging.getLogger(__name__)

# The shape of a player document (document_checks.py).
document_checks = import_server_module("document_checks")

# How much an account or a team may make or use (quotas.py).
quotas = import_server_module("quotas")

router = APIRouter()


def _checked_player(player_data: Dict[str, Any], stored: Optional[dict] = None) -> list:
    """Settle the shape of an inbound player, in place, or refuse the request
    (``document_checks.check_player``). Returns the notes of what was cut or
    left out."""
    try:
        return document_checks.check_player(player_data, stored=stored)
    except document_checks.Refused as refused:
        raise HTTPException(status_code=400, detail=refused.detail)


def _log_repairs(player_id: str, repairs: list) -> None:
    if repairs:
        logger.warning("Player %s was stored with repairs: %s", player_id, "; ".join(repairs))


def _name_order(record: Dict[str, Any]) -> str:
    """Sort key: a record's name in lower case, empty when it has none."""
    name = record.get("name")
    return name.lower() if isinstance(name, str) else ""


@router.post("/api/players")
async def create_player(
    player_data: Dict[str, Any] = Body(...),
    user: dict = Depends(get_current_user)
):
    """
    Create a new player.

    If 'id' is provided in the body, it will be used (for offline-created players).
    Otherwise, an ID will be generated from the name.

    Requires: Coach access. Supplying an existing player's `id` overwrites
    that player, so the caller must be a Coach of a team that player is on
    (closing the hole where any authed user could overwrite any player).

    An optional `teamId` names the team the player is being added to. When
    present the caller must Coach it, and the player is linked to it
    immediately — otherwise the record sits with no team until the separate
    team sync lands, and anything teamless reads as an orphan to the
    authorization layer. Older clients omit it and still work; they fall back
    to `createdBy` scoping. The same holds when the `id` already exists: the
    link is made only to a team the caller coaches.

    Creating a record ends any roster entry for its `id` on a team the creator
    does not coach (see `release_roster_entries`): a roster may list a player
    before the record exists, and that must not turn into access to a record
    someone else then creates.
    """
    if "name" not in player_data:
        raise HTTPException(status_code=400, detail="Player name is required")

    # Check if client provided an ID (offline creation)
    provided_id = player_data.get('id')
    if provided_id:
        validate_id(provided_id, "player id")

    # Erasure guard. store/sync.js re-POSTs whole entities from its offline
    # queue ("POST handles both create and update via ID"), so a device that
    # has not synced since an erasure would recreate the record here — ID,
    # name and all — and nothing would report it. 410 Gone rather than 403:
    # the resource is deliberately and permanently absent, and the client's
    # queue retries a few times and then dead-letters the item (see
    # store/sync.js quarantineSyncItem), which is the behavior we want.
    if provided_id and is_player_erased(provided_id):
        raise HTTPException(
            status_code=410,
            detail="This player was permanently erased and cannot be recreated."
        )

    claimed_team_id = player_data.get('teamId')
    if claimed_team_id:
        validate_id(claimed_team_id, "team id")

    is_update = bool(provided_id and player_exists(provided_id))
    existing = get_player(provided_id) if is_update else None
    repairs = _checked_player(player_data, stored=existing)

    # Authorize: overwriting an existing player requires edit access to it;
    # creating a brand-new player requires being a coach of the claimed team
    # (or, with no teamId, of some team).
    assert_player_edit_access(
        user,
        provided_id if is_update else None,
        claimed_team_id=claimed_team_id if not is_update else None,
        created_by=(existing or {}).get("createdBy"),
    )

    if is_update:
        # Being allowed to edit the player says nothing about the team named
        # in the body: the link below is what lets that team's members read
        # the record, so the caller has to coach it.
        if claimed_team_id:
            assert_team_edit_access(user, claimed_team_id)
        # createdBy is server-owned (player_storage keeps the stored value on
        # every update): it is what grants access to a teamless record.
        update_player(provided_id, player_data)
        _log_repairs(provided_id, repairs)
        if claimed_team_id:
            link_player_to_team(provided_id, claimed_team_id)
        return {"status": "updated", "player_id": provided_id, "player": get_player(provided_id)}

    quotas.may_add_player(user["id"])
    player_data["createdBy"] = user["id"]
    # The team the record is created for keeps its entry whoever creates it
    # (the check above let only its coach, or an administrator, name it).
    for_team = [claimed_team_id] if claimed_team_id else []
    if provided_id:
        # Before the record exists, so there is no moment at which it can be
        # read through a roster entry its creator never agreed to.
        release_roster_entries(user, provided_id, for_team)
    player_id = save_player(player_data, provided_id)
    _log_repairs(player_id, repairs)
    if not provided_id:
        release_roster_entries(user, player_id, for_team)
    if claimed_team_id:
        link_player_to_team(player_id, claimed_team_id)
    return {"status": "created", "player_id": player_id, "player": get_player(player_id)}


@router.get("/api/players")
async def list_players_endpoint(user: Optional[dict] = Depends(get_optional_user)):
    """
    List players visible to the caller.

    Player records are private: returns only players on teams the user has
    access to. Admins see all; anonymous callers get an empty list.
    """
    if not user:
        return {"players": [], "count": 0}

    if is_admin(user["id"]):
        players = list_players()
        return {"players": players, "count": len(players)}

    # Union of rosters across teams the user is a member of (coach or viewer).
    seen: Dict[str, dict] = {}
    for team_id in get_user_teams(user["id"]):
        try:
            for player in get_team_players(team_id):
                pid = player.get("id") if isinstance(player, dict) else None
                if isinstance(pid, str) and pid:
                    seen[pid] = player
        except FileNotFoundError:
            continue

    players = sorted(seen.values(), key=_name_order)
    return {"players": players, "count": len(players)}


@router.get("/api/players/{player_id}")
async def get_player_endpoint(player_id: str, user: dict = Depends(require_player_read_access)):
    """
    Get a player by ID.

    Requires: membership (coach or viewer) of a team the player is on.
    """
    if not player_exists(player_id):
        raise HTTPException(status_code=404, detail=f"Player {player_id} not found")

    return get_player(player_id)


@router.put("/api/players/{player_id}")
async def update_player_endpoint(
    player_id: str,
    player_data: Dict[str, Any] = Body(...),
    user: dict = Depends(require_player_edit_access)
):
    """
    Update a player.

    Requires: Coach access to a team that has this player on the roster.
    """
    if not player_exists(player_id):
        raise HTTPException(status_code=404, detail=f"Player {player_id} not found")

    repairs = _checked_player(player_data, stored=get_player(player_id))
    update_player(player_id, player_data)
    _log_repairs(player_id, repairs)
    return {"status": "updated", "player_id": player_id, "player": get_player(player_id)}


@router.delete("/api/players/{player_id}")
async def delete_player_endpoint(player_id: str, user: dict = Depends(require_player_edit_access)):
    """
    Delete a player's record and nothing else (the app does not call this;
    to remove a person, erase them: below).

    Requires: Coach access to **every** team whose roster lists the player,
    as erasing does. The record is one file shared by those teams, so a coach
    of one of them does not delete it for the others (409).
    """
    if not player_exists(player_id):
        raise HTTPException(status_code=404, detail=f"Player {player_id} not found")

    mine = erase_scope(user)
    if mine is not None:
        others = [team for team in get_teams_listing_player(player_id) if team not in mine]
        if others:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"This player is also on the roster of {len(others)} other team"
                    f"{'' if len(others) == 1 else 's'}. Remove the player from "
                    f"your own roster instead."
                ),
            )

    delete_player_storage(player_id)
    return {"status": "deleted", "player_id": player_id}


@router.get("/api/players/{player_id}/games")
async def get_player_games_endpoint(player_id: str, user: dict = Depends(require_player_read_access)):
    """
    Get all games a player has participated in.

    Only games that are stored, as for a team's list of games
    (``GET /api/teams/{team_id}/games``).

    Requires: membership (coach or viewer) of a team the player is on.
    """
    if not player_exists(player_id):
        raise HTTPException(status_code=404, detail=f"Player {player_id} not found")

    game_ids = [game_id for game_id in get_player_games(player_id)
                if isinstance(game_id, str) and game_exists(game_id)]
    return {"player_id": player_id, "game_ids": game_ids, "count": len(game_ids)}


@router.get("/api/players/{player_id}/teams")
async def get_player_teams_endpoint(player_id: str, user: dict = Depends(require_player_read_access)):
    """
    Get the teams a player belongs to, as far as the caller may see them.

    Requires: membership (coach or viewer) of a team the player is on. A
    player can be on several teams and the caller need only belong to one, so
    the answer is limited to the caller's own teams: the others' documents
    (their rosters, lines and settings) are not the caller's to read. Admins
    see every team.
    """
    if not player_exists(player_id):
        raise HTTPException(status_code=404, detail=f"Player {player_id} not found")

    team_ids = get_player_teams(player_id)
    if auth_required() and not is_admin(user["id"]):
        visible = set(get_user_teams(user["id"]))
        team_ids = [team_id for team_id in team_ids if team_id in visible]

    # Resolve team IDs to team data
    teams_data = []
    for team_id in team_ids:
        try:
            team = get_team(team_id)
            teams_data.append(team)
        except FileNotFoundError:
            continue

    return {"player_id": player_id, "teams": teams_data, "count": len(teams_data)}


# =============================================================================
# Erasure — true deletion, as opposed to DELETE above
# =============================================================================
#
# DELETE /api/players/{id} removes the player's own record and nothing else:
# their name stays in every game that referenced them, and because entity IDs
# embed the name (``Alice-7f3a``), so does their identity. These two endpoints
# are the ones that actually erase a person. See storage/erasure.py.


def _erasure_response(result: dict, key: str) -> dict:
    """Shape a storage-layer erasure result for the API.

    ``key`` is "willErase" for a preview and "erased" for the real thing —
    identical contents, so the confirm dialog and the receipt can be rendered
    by the same code, and a user can see that what they were promised is what
    happened.
    """
    return {
        key: result["counts"],
        "warnings": result["warnings"],
        "playerId": result["playerId"],
        "tombstoneId": result["tombstoneId"],
    }


def _run_player_erasure(player_id: str, user: dict, *, dry_run: bool) -> dict:
    """Erase ``player_id`` (or count what that would touch) as ``user``, and
    turn "not allowed" and "nothing there" into the HTTP answers.

    Called in the thread pool: finding out which teams hold a player means
    reading the stored games, which is also why the decision is made here and
    not in a dependency.
    """
    scope = erase_scope(user)
    try:
        result = erase_player(
            player_id, dry_run=dry_run,
            allowed_teams=scope, requested_by=user["id"],
        )
    except ErasureNotPermitted as exc:
        others = exc.other_teams
        raise HTTPException(
            status_code=409,
            detail=(
                f"This player is also on the roster of {others} other team"
                f"{'' if others == 1 else 's'}. Erasing a player takes a coach "
                f"of every team that lists them, or an administrator. You can "
                f"still remove the player from your own roster."
            ),
        )

    if not result["found"] and not result["alreadyErased"]:
        # No record, nothing in the caller's teams, and not an erasure the
        # caller knows of. Someone who coaches nothing gets the answer they
        # always got; a coach learns only that there is nothing of theirs
        # under this ID.
        if scope is not None and not scope:
            raise HTTPException(
                status_code=403,
                detail="Coach access required to erase players",
            )
        raise HTTPException(status_code=404, detail="Player not found")
    return result


@router.get("/api/players/{player_id}/erase-preview")
async def preview_erase_player(
    player_id: str,
    user: dict = Depends(require_player_erase_access)
):
    """
    Report exactly what erasing this player would destroy. Mutates nothing.

    Runs the identical traversal the erasure runs, with writes disabled, so the
    counts cannot disagree with what follows. Reading every version backup is
    the only way to count them honestly, so this is not a cheap call — measured
    at ~4s against a production-sized corpus (6,800 version files, 370MB), which
    is why it runs off the event loop. The server is single-worker by
    construction (see main.py), so a synchronous call here would stall every
    other request for the duration.

    Requires, and answers, exactly as the erasure itself does (below).
    """
    result = await run_in_threadpool(_run_player_erasure, player_id, user, dry_run=True)
    return _erasure_response(result, "willErase")


@router.post("/api/players/{player_id}/erase")
async def erase_player_endpoint(
    player_id: str,
    user: dict = Depends(require_player_erase_access)
):
    """
    Permanently erase a player. **Irreversible — there is no undo.**

    Deletes the player record and rewrites every reference to them — team
    rosters and lines, tournament-event rosters, email lists, each game's
    current state and every one of its version backups — to an opaque
    tombstone. The person is also added to the erasure deny-list so a client
    that has not synced since cannot push them back.

    Requires: Coach access to **every** team whose roster lists the player.
    A coach of only some of them gets 409 and nothing is changed; an
    administrator may always. Only the caller's own teams' documents are
    rewritten. What another team's games, events or email lists say about the
    player stays as it is, and the answer says how much that is; a coach of
    that team erases the player there with this same route (the app has no
    button for it: it offers Erase for a player on a roster only).

    A player with no record of their own (a pickup player, or one whose
    record was deleted) is erased from the caller's own teams' documents and
    no one else's; 404 when those hold nothing under this ID.

    Idempotent for whoever did it and for the coaches of the teams it was
    done for: asking again returns zero counts rather than an error. To
    anyone else an erased ID is simply not found.

    Runs off the event loop: rewriting a player out of a production-sized
    corpus was measured at ~14s (6,800 version files, worst case where the
    player appears in every one), and the server is single-worker.
    """
    try:
        result = await run_in_threadpool(_run_player_erasure, player_id, user, dry_run=False)
    except ErasureBlocked as exc:
        # Refused before touching anything, so nothing is half-erased. 409:
        # the request is valid, the server's state (file ownership) is not.
        # The log names the directories, which is what an operator fixes, and
        # not the files: a player's own file is named after the player.
        directories = sorted({os.path.dirname(path) for path in exc.paths})
        logger.error(
            "Player erasure refused: %d file(s) in unwritable directories (%s%s)",
            len(exc.paths), ", ".join(directories[:5]),
            " ..." if len(directories) > 5 else "",
        )
        raise HTTPException(
            status_code=409,
            detail=(
                "Erasure refused: some stored files are in unwritable "
                "directories, so the player could not be erased everywhere. "
                "Nothing was changed. Fix the directory ownership and retry."
            ),
        )
    # The stand-in and the counts, not the ID: the ID is made from the name,
    # and the log outlives the erasure.
    logger.info("ERASED a player, now %s: %s", result["tombstoneId"], result["counts"])
    return _erasure_response(result, "erased")
