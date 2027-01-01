"""
Game endpoints: sync, retrieval, listing, metadata, deletion, and versions.

Note: All API routes use /api/ prefix to avoid conflicts with PWA static file
serving.
"""
import copy
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.encoders import jsonable_encoder

from ._shared import (
    add_game_to_event,
    checked_game,
    config,
    delete_game,
    end_game,
    event_exists,
    get_event,
    game_exists,
    get_controller_state,
    get_game_current,
    get_game_current_mtime_ns,
    get_game_version,
    get_json_body,
    get_optional_user,
    get_recent_activity,
    get_team_games,
    get_team_mtime_ns,
    get_user_teams,
    import_server_module,
    is_admin,
    list_all_games,
    list_game_versions,
    NoVersionKept,
    play_token,
    recheck_game_recorder,
    remove_game_from_event,
    require_game_sync_recorder,
    require_game_team_access,
    require_game_team_coach,
    save_game_version,
    scrub_erased_from_game,
    team_closed_error,
    TeamClosed,
    update_game_metadata,
    update_squad_definition,
    validate_id,
)

logger = logging.getLogger(__name__)

# The shape of a game document (document_checks.py): what is refused, and
# what is cut or left out so that the rest of a sync is kept.
document_checks = import_server_module("document_checks")
# The answer that carries a stored game: written even if the game holds a
# value JSON cannot carry (json_response.py).
SafeJSONResponse = import_server_module("json_response").SafeJSONResponse

# How much an account or a team may make or use (quotas.py).
quotas = import_server_module("quotas")

router = APIRouter()


@router.post("/api/games/{game_id}/sync")
async def sync_game(
    game_id: str,
    game_data: Dict[str, Any] = Depends(get_json_body),
    user: dict = Depends(require_game_sync_recorder),
    x_base_play: Optional[str] = Header(default=None),
):
    """
    Full game sync - replaces entire game state.
    Idempotent: can be called multiple times safely.

    Creates a new version on each sync.

    Diverged copies (storage/game_conflict.py): the client sends the play
    token its copy grew from as `X-Base-Play`. When the server's play has
    moved on since, the copy with the most recent recorded play is kept and
    the response says which (`kept`), and when the losing copy held play of
    its own, `conflict` describes the backup written to the game's
    conflicts/ folder (the newest 100 kept per game). `play` is the stored play's token, present only when
    this writer's play was stored: the client's next base. A client with
    `kept: "server"` must pull the game before it syncs again.

    Requires: Coach or Stat Keeper access to the game's team (for a new
    game, the team claimed by the body's teamId — the same parsed body that
    gets stored).
    """
    if "team" not in game_data or "opponent" not in game_data:
        raise HTTPException(status_code=400, detail="Invalid game data: missing team or opponent")

    # The document's shape, before anything reads it. A wrong type where the
    # server reads is a 400. Anything else that is off is repaired in place
    # and noted, so that a sync is never lost over a long name.
    try:
        repairs = document_checks.check_game(game_data)
    except document_checks.Refused as refused:
        raise HTTPException(status_code=400, detail=refused.detail)

    # A device's base belongs in the X-Base-Play header, never in the stored
    # game: a copy pulled later would carry a token that no longer describes
    # it. Current clients strip it; this is for any that don't.
    game_data.pop("basePlay", None)

    # What this account has stored today: asked before the write, counted
    # after it.
    quotas.may_write_game(user.get("id"))

    # Determine whether this writer owns the game's play data. The Active
    # Coach owns points/scores/events; a Line Coach (or any other coach)
    # syncing while someone else holds the Active Coach role may only
    # contribute line selections — their possibly-stale game data must not
    # roll back the Active Coach's recorded play. With no Active Coach claimed
    # (solo coaching), the writer is authoritative.
    authoritative = True
    try:
        active_coach = get_controller_state(game_id).get("activeCoach")
        if active_coach and active_coach.get("userId") != user.get("id"):
            authoritative = False
    except Exception:
        authoritative = True

    stored: Dict[str, Any] = {}

    def at_the_write(incoming: Dict[str, Any], existing: Optional[Dict[str, Any]]) -> None:
        """Runs with the save lock held, just before the game is written
        (``save_game_version``'s ``guard``). What was settled when the
        request came in is settled again here, because only here does the
        answer still hold when the write happens."""
        stored_team_id = existing.get("teamId") if isinstance(existing, dict) else None
        claimed = incoming.get("teamId")
        if not (isinstance(claimed, str) and claimed) and stored_team_id:
            # A stored game keeps its team, whatever a later sync leaves out.
            incoming["teamId"] = stored_team_id
        team_id = incoming.get("teamId")
        stored["team"] = team_id
        stored["first"] = existing is None
        stored["event"] = existing.get("eventId") if isinstance(existing, dict) else None

        # A game may name an event of its own team, or one that is not
        # stored (yet: an event made off line can arrive after its games).
        # One that is stored and belongs to another team is left out.
        named = incoming.get("eventId")
        if isinstance(named, str) and named and _is_event_of_another_team(named, team_id):
            incoming.pop("eventId", None)
            stored["refused_event"] = True
            repairs.append("eventId named an event of another team and was left out")

        # May this caller still record for the team? It can have been
        # deleted since the dependency looked, and their membership with it.
        recheck_game_recorder(user, stored_team_id or team_id)

        # A game that is not stored yet counts against how many its team may
        # have and how many this account may start in a day. Asked here, with
        # the lock held, so that two first syncs cannot both pass on the same
        # count.
        if existing is None:
            quotas.may_start_game(user.get("id"), lambda: len(get_team_games(team_id)))

        # Erasure guard. This body is a whole game document from a client
        # that may not have synced since a player was erased — its event log
        # and roster snapshot would otherwise reinstate the name, and since
        # every sync writes a version backup, into a brand-new permanent file
        # as well. Scrub before storing rather than rejecting: the rest of
        # the sync is legitimate play data, and refusing it would lose a live
        # game's points. Only erasures that reached this game's team apply.
        # The stored copy is scrubbed too: an erasure that began a moment ago
        # may not have reached this game yet, and what is written next is
        # made from both.
        scrub_erased_from_game(incoming, team_id)
        if isinstance(existing, dict):
            scrub_erased_from_game(existing, team_id)

    # Save with versioning. Run off the event loop: the storage write does
    # fsync'd file I/O (and optional blocking git subprocess calls) that would
    # otherwise stall the whole single-worker server during every sync.
    outcome: Dict[str, Any] = {}
    try:
        version_file = await run_in_threadpool(
            save_game_version, game_id, game_data,
            authoritative_game_data=authoritative,
            base_play=x_base_play or None,
            outcome=outcome,
            guard=at_the_write,
        )
    except TeamClosed as closed:
        raise team_closed_error(closed)

    quotas.wrote_game(user.get("id"), outcome.pop("grew", 0))

    if repairs:
        logger.warning("Game %s was stored with repairs: %s", game_id, "; ".join(repairs))

    # Keep the events' lists of games in step with the game as it is stored
    # now. After the save, so that a game that was refused is on no list.
    #
    # Which event the stored game names: this body's, if this body is what
    # was stored (the game's first write, or this writer's play was stored
    # and ``outcome`` carries its token); otherwise the stored copy was kept
    # (another coach holds the play, or it had the more recent play) and
    # names what it named before.
    body_stored = stored.get("first") or "play" in outcome
    event_id = game_data.get('eventId') if body_stored else stored.get("event")
    previous_event = stored.get("event")
    listing: Dict[str, Any] = {}
    if body_stored and stored.get("refused_event"):
        # The body named an event it may not join: say so, as before.
        listing = {"eventListed": False}
    if isinstance(event_id, str) and event_id:
        try:
            listing = _list_in_event(game_id, event_id, stored.get("team"))
        except Exception:
            # Non-fatal: log but don't fail the sync
            logger.warning(
                "Could not put game %s on the list of event %s",
                game_id, event_id, exc_info=True,
            )
    if (isinstance(previous_event, str) and previous_event
            and previous_event != event_id):
        # Taken out of an event, or moved to another: off the old list,
        # which is what that event's share link shows.
        try:
            remove_game_from_event(previous_event, game_id)
        except Exception:
            logger.warning(
                "Could not take game %s off the list of event %s",
                game_id, previous_event, exc_info=True,
            )

    version_timestamp = Path(version_file).stem

    return {
        "status": "synced",
        "game_id": game_id,
        "version": version_timestamp,
        "timestamp": datetime.now().isoformat(),
        **outcome,
        **listing,
    }


def _is_event_of_another_team(event_id: str, team_id: Any) -> bool:
    """Whether ``event_id`` names a stored event of a team other than
    ``team_id``. An event that is not stored, or that names no team, is
    nobody's, and so not another team's; and a game without a team has no
    other team to speak of. Such a game keeps naming its event; whether it
    gets onto the event's list is ``_list_in_event``'s question."""
    try:
        if not (isinstance(team_id, str) and team_id) or not event_exists(event_id):
            return False
        owner = get_event(event_id).get("teamId")
        return isinstance(owner, str) and bool(owner) and owner != team_id
    except (OSError, ValueError, AttributeError):
        return False


def _list_in_event(game_id: str, event_id: str, team_id: Any) -> Dict[str, Any]:
    """Put a stored game on the list of the event it names, and say how that
    went, for the sync's answer: ``eventListed``, and ``eventFull`` when the
    event has no room.

    Only an event of the game's own team: an event's list is what its share
    link shows, and what the team's event screens add up. A game and an event
    that both name no team are not of the same team.
    """
    listed = False
    full = False
    if event_exists(event_id):
        same_team = (isinstance(team_id, str) and bool(team_id)
                     and get_event(event_id).get("teamId") == team_id)
        if same_team:
            listed = add_game_to_event(event_id, game_id)
            full = not listed
        else:
            logger.warning(
                "Game %s names event %s, which is not its team's; "
                "it was not added to that event", game_id, event_id,
            )
    answer: Dict[str, Any] = {"eventListed": listed}
    if full:
        answer["eventFull"] = True
    return answer


@router.get("/api/games/{game_id}")
async def get_game(game_id: str, user: dict = Depends(require_game_team_access)):
    """
    Get current game state.

    Carries the change stamp as `X-Game-Stamp`, so a caller that has just
    pulled the whole game can tell the in-game refresh loop what it now holds
    instead of the loop pulling the identical payload again a tick later (the
    wake-recovery path did exactly that). Same token as the ping's `gameStamp`
    and the share poll's `version`.

    It's a header rather than a body field on purpose: the body IS the game
    object, which the client persists and syncs back, so a stamp in there would
    become part of the game model and eventually be echoed to the server.

    Requires: Coach or Viewer access to the game's team.
    """
    if not game_exists(game_id):
        raise HTTPException(status_code=404, detail=f"Game {game_id} not found")

    # Stat BEFORE reading, never after. A write landing in between then makes
    # the stamp OLDER than the payload we return, so the client re-pulls
    # needlessly — wasteful but correct. Stat afterwards and the stamp would be
    # NEWER than the payload, and the client would skip the very update it
    # describes.
    stamp = get_game_current_mtime_ns(game_id)
    game_data = get_game_current(game_id)

    headers = {"X-Game-Stamp": str(stamp)} if stamp is not None else {}
    # The play token of exactly this payload: what a client that adopts it
    # sends back as X-Base-Play (see sync_game). A header for the same reason
    # as the stamp: the body is the game, and the client syncs it back.
    headers["X-Game-Play"] = play_token(game_data)
    return SafeJSONResponse(content=jsonable_encoder(game_data), headers=headers)


@router.get("/api/games/{game_id}/poll")
async def poll_game(
    request: Request, game_id: str, user: dict = Depends(require_game_team_access)
):
    """
    Lightweight change poll for a game — returns only change stamps: the
    game's, and that of its team.

    The authenticated twin of GET /api/share/{hash}/poll. Callers refetch the
    full game via GET /api/games/{game_id} only when the stamp differs from the
    one they hold, instead of pulling the whole payload every few seconds.

    Coaches don't need this: POST /api/games/{game_id}/ping already carries the
    same `gameStamp` and they already call it every 2s. It exists for the
    in-game paths that hold no controller session and therefore never ping —
    viewers, most of all, and a coach who has opened the roster from the game,
    for whom the `teamStamp` is what counts.

    Requires: Coach or Viewer access to the game's team.
    """
    stamp = get_game_current_mtime_ns(game_id)
    if stamp is None:
        raise HTTPException(status_code=404, detail=f"Game {game_id} not found")

    team_id = checked_game(request, game_id).get("teamId")
    team_stamp = get_team_mtime_ns(team_id) if team_id else None
    return {
        "version": str(stamp),
        "teamStamp": str(team_stamp) if team_stamp is not None else None,
    }


def _enrich_game_with_activity(game: dict) -> None:
    """Enrich a game dict with lastActivity and activeCoaches from controller state."""
    game_id = game.get("game_id")
    if not game_id:
        return

    last_activity, active_coaches = get_recent_activity(game_id)
    game["lastActivity"] = last_activity
    game["activeCoaches"] = active_coaches


@router.get("/api/games")
async def list_games_endpoint(user: Optional[dict] = Depends(get_optional_user)):
    """
    List all games with metadata.

    Returns only games for teams the user has access to.
    Anonymous users get an empty list.

    Includes activity info: lastActivity timestamp and activeCoaches list
    for games with recent controller activity (within 5 minutes).
    """
    if not user:
        return {"games": [], "count": 0}

    # Whose games: every team's for an administrator, otherwise the caller's
    # teams', and nothing is read at all for someone who is on no team. Off
    # the event loop: the first listing after a restart reads every game.
    if is_admin(user["id"]):
        games = await run_in_threadpool(list_all_games)
    else:
        accessible_teams = set(get_user_teams(user["id"]))
        if not accessible_teams:
            return {"games": [], "count": 0}
        games = await run_in_threadpool(list_all_games, accessible_teams)

    # Enrich games with activity info from controller state
    for game in games:
        _enrich_game_with_activity(game)

    return {"games": games, "count": len(games)}


@router.patch("/api/games/{game_id}/phase")
async def patch_game_phase(
    game_id: str,
    body: dict,
    user: dict = Depends(require_game_team_coach)
):
    """
    Update only the `phase` label on a game (retroactive labeling within
    an event). Does not create a new version backup — phase is metadata.

    Body: { "phase": "Day 1" | null }
    """
    if not game_exists(game_id):
        raise HTTPException(status_code=404, detail=f"Game {game_id} not found")
    phase = body.get("phase")
    if phase is not None and not isinstance(phase, str):
        raise HTTPException(status_code=400, detail="phase must be a string or null")
    if phase is not None:
        # The same form a sync and the event itself give a label.
        phase = document_checks.clean_phase(phase)
    try:
        updated = update_game_metadata(game_id, {"phase": phase})
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"Game {game_id} not found")
    return {"status": "updated", "game_id": game_id, "phase": updated.get("phase")}


# The squad-definition fields of a scrimmage half, and how each is validated.
_SQUAD_NAME_FIELDS = ("team", "opponent")


def _squad_text(value: str) -> str:
    """A squad's name or a scrimmage's label: one line, no longer than a
    name may be."""
    return document_checks.clean_line(value)[:config.MAX_NAME_CHARS].rstrip()


def _validate_roster_snapshot(snapshot) -> dict:
    """A rosterSnapshot as the client writes it: {players: [{id, name, …}],
    capturedAt}. Loose on purpose (the document is schema-free JSON), strict
    on the two things the app relies on — every player has a string id and
    name, and the snapshot is stamped."""
    if not isinstance(snapshot, dict):
        raise HTTPException(status_code=400, detail="rosterSnapshot must be an object")
    players = snapshot.get("players")
    if not isinstance(players, list) or not players:
        raise HTTPException(status_code=400, detail="rosterSnapshot.players must be a non-empty list")
    for player in players:
        if (not isinstance(player, dict)
                or not isinstance(player.get("id"), str) or not player["id"]
                or not isinstance(player.get("name"), str) or not player["name"]):
            raise HTTPException(status_code=400, detail="each rosterSnapshot player needs a string id and name")
    if not isinstance(snapshot.get("capturedAt"), str):
        raise HTTPException(status_code=400, detail="rosterSnapshot.capturedAt must be an ISO timestamp")
    return snapshot


@router.patch("/api/games/{game_id}/scrimmage")
async def patch_scrimmage_squad(
    game_id: str,
    body: dict,
    user: dict = Depends(require_game_team_coach)
):
    """
    Update the squad definition of one half of an intrasquad scrimmage:
    `rosterSnapshot` (who is on this squad), `team` / `opponent` (this
    squad's name and the other's) and `scrimmageName` (the label). Metadata,
    like /phase: no version backup.

    A full /sync is the wrong tool for this. The editing coach is usually not
    in this game — they track the other squad, or are on the team list — so
    the copy of its play data they hold is stale, and a sync would either
    roll the game back (no Active Coach claimed) or be ignored (one is). The
    stored snapshot's capturedAt versions the squad; see
    update_squad_definition for the stamp rule and ARCHITECTURE.md
    § Intrasquad Scrimmages for the whole flow.

    Body: any of { "rosterSnapshot": {players: [...], capturedAt},
                   "team": "Dark", "opponent": "Light",
                   "scrimmageName": "Tuesday practice" | null }
    Returns the stored squad definition.
    """
    if not game_exists(game_id):
        raise HTTPException(status_code=404, detail=f"Game {game_id} not found")
    stored_game = get_game_current(game_id)
    if not stored_game.get("scrimmageId"):
        raise HTTPException(status_code=400, detail="Not a scrimmage game")

    # What this route stores goes into the game document, so it meets the
    # rules a sync meets: the nesting limit, and what ``settle`` repairs.
    try:
        document_checks.check_depth(body)
    except document_checks.Refused as refused:
        raise HTTPException(status_code=400, detail=refused.detail)
    document_checks.settle(body)

    updates: Dict[str, Any] = {}
    if "rosterSnapshot" in body:
        updates["rosterSnapshot"] = _validate_roster_snapshot(body["rosterSnapshot"])
    for key in _SQUAD_NAME_FIELDS:
        if key in body:
            name = body[key]
            name = _squad_text(name) if isinstance(name, str) else ""
            if not name:
                raise HTTPException(status_code=400, detail=f"{key} must be a non-empty string")
            updates[key] = name
    if "scrimmageName" in body:
        label = body["scrimmageName"]
        if label is not None and not isinstance(label, str):
            raise HTTPException(status_code=400, detail="scrimmageName must be a string or null")
        updates["scrimmageName"] = _squad_text(label or "") or None
    if not updates:
        raise HTTPException(status_code=400, detail="Nothing to update")

    # Erasure guard, as on /sync: a squad built from a stale roster could
    # carry an erased player's name back into the game document. Asked at
    # the write, as there, so that an erasure cannot come in between.
    def at_the_write(incoming: Dict[str, Any], stored_now: Dict[str, Any]) -> None:
        scrub_erased_from_game(incoming, stored_now.get("teamId"))

    outcome: Dict[str, Any] = {}
    try:
        stored = update_squad_definition(game_id, updates, guard=at_the_write, outcome=outcome)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"Game {game_id} not found")
    # Counted like a save, and never refused: it stores no version.
    quotas.wrote_game(user.get("id"), outcome.get("grew", 0))
    return {"status": "updated", "game_id": game_id, **stored}


@router.patch("/api/games/{game_id}/end")
async def patch_game_end(
    game_id: str,
    body: dict,
    user: dict = Depends(require_game_team_coach)
):
    """
    End a game from outside it — the team card's End Scrimmage, which ends
    both squads' games at once. Metadata, like /phase: no version backup.
    The first end wins (an already-ended game keeps its stamp), and a coach
    still tracking the game is sent back to the team list by their next
    refresh, exactly as when another coach ends it from inside.

    A full /sync is the wrong tool for the same reason as /scrimmage: the
    coach pressing End is not in the game, so their copy of its play data
    is stale. The stamp survives the tracking coach's next full sync through
    the merge in save_game_version (_adopt_game_end).

    Body: { "gameEndTimestamp": "2026-09-28T20:15:00.000Z" }  (optional; now)
    Returns the gameEndTimestamp now stored.
    """
    if not game_exists(game_id):
        raise HTTPException(status_code=404, detail=f"Game {game_id} not found")
    raw = body.get("gameEndTimestamp") if isinstance(body, dict) else None
    if raw is None:
        now = datetime.now(timezone.utc)
        stamp = now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"
    else:
        if not isinstance(raw, str):
            raise HTTPException(status_code=400, detail="gameEndTimestamp must be an ISO timestamp")
        try:
            datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            raise HTTPException(status_code=400, detail="gameEndTimestamp must be an ISO timestamp")
        stamp = raw
    try:
        stored = end_game(game_id, stamp)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"Game {game_id} not found")
    return {"status": "ended", "game_id": game_id, "gameEndTimestamp": stored}


@router.delete("/api/games/{game_id}")
async def delete_game_endpoint(game_id: str, user: dict = Depends(require_game_team_coach)):
    """
    Delete a game with all its versions and its share links, and drop it from
    its event's gameIds. A share link to the event stays, and shows the
    event's other games.

    Requires: Coach access to the game's team.
    """
    if not game_exists(game_id):
        raise HTTPException(status_code=404, detail=f"Game {game_id} not found")

    # Read the event link before the files go: sync adds a game to its
    # event's gameIds, so delete takes it back out.
    try:
        event_id = get_game_current(game_id).get('eventId')
    except (FileNotFoundError, ValueError):
        event_id = None

    deleted = delete_game(game_id)
    if not deleted:
        raise HTTPException(status_code=500, detail="Failed to delete game")

    if event_id and event_exists(event_id):
        try:
            remove_game_from_event(event_id, game_id)
        except Exception:
            # Non-fatal, as on sync: the game itself is gone
            logger.warning(
                "Could not remove game %s from event %s", game_id, event_id,
                exc_info=True,
            )
    return {"status": "deleted", "game_id": game_id}


# Version endpoints

@router.get("/api/games/{game_id}/versions")
async def list_versions(game_id: str, user: dict = Depends(require_game_team_access)):
    """
    List all versions of a game.

    Requires: Coach or Viewer access to the game's team.
    """
    if not game_exists(game_id):
        raise HTTPException(status_code=404, detail=f"Game {game_id} not found")

    versions = list_game_versions(game_id)
    return {"game_id": game_id, "versions": versions}


@router.get("/api/games/{game_id}/versions/{timestamp}")
async def get_version(game_id: str, timestamp: str, user: dict = Depends(require_game_team_access)):
    """
    Get specific version of a game.

    Requires: Coach or Viewer access to the game's team.
    """
    validate_id(timestamp, "timestamp")
    if not game_exists(game_id):
        raise HTTPException(status_code=404, detail=f"Game {game_id} not found")

    try:
        game_data = get_game_version(game_id, timestamp)
        return game_data
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"Version {timestamp} not found")


@router.post("/api/games/{game_id}/restore/{timestamp}")
async def restore_version(game_id: str, timestamp: str, user: dict = Depends(require_game_team_coach)):
    """
    Restore game to a specific version.

    This is a FAITHFUL rollback: the restored snapshot becomes the new
    current state verbatim — no pendingNextLine re-merge against the state
    being rolled back (merge_pending_lines=False). A restore can be undone:
    when no version holds the state it replaces, that is stored as one first,
    and when it cannot be, the answer is 503 and nothing changes.

    Requires: Coach access to the game's team.
    """
    validate_id(timestamp, "timestamp")
    if not game_exists(game_id):
        raise HTTPException(status_code=404, detail=f"Game {game_id} not found")

    # A restore stores a version like a sync does, and counts like one.
    quotas.may_write_game(user.get("id"))

    try:
        game_data = get_game_version(game_id, timestamp)
        # A version is written back as it is, so it is only asked whether it
        # has the shape of a game; the repairs a sync would get are not made.
        # The nesting is asked first: a copy of a document nested too deeply
        # cannot even be made.
        try:
            document_checks.check_depth(game_data, "This version")
            document_checks.check_game(copy.deepcopy(game_data))
        except document_checks.Refused:
            raise HTTPException(
                status_code=400,
                detail="This version does not have the shape of a game and cannot be restored",
            )
        outcome: Dict[str, Any] = {}
        await run_in_threadpool(
            save_game_version, game_id, game_data,
            merge_pending_lines=False,
            outcome=outcome,
        )
        quotas.wrote_game(user.get("id"), outcome.get("grew", 0))
        return {"status": "restored", "game_id": game_id, "timestamp": timestamp}
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"Version {timestamp} not found")
    except NoVersionKept as failure:
        logger.error("No version of game %s was restored: the game as it stands could "
                     "not be stored as a version first (%s)", game_id, failure)
        raise HTTPException(
            status_code=503,
            detail="The game as it stands could not be kept as a version, so nothing was restored",
        )
