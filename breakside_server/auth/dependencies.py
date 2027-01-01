"""
Authorization dependencies for role-based access control.

These dependencies check if the authenticated user has the required
permissions for a given operation.

Usage:
    @app.delete("/api/teams/{team_id}")
    async def delete_team(
        team_id: str,
        user: dict = Depends(require_team_coach("team_id"))
    ):
        ...
"""

from typing import Any, Callable, Collection, Dict, List, Optional
from fastapi import Body, Depends, HTTPException, status, Request

from .jwt_validation import get_current_user, get_optional_user

# Single source of truth for whether auth is enforced (defaults true).
try:
    from config import auth_required
    from validation import is_valid_id, validate_id
except ImportError:
    from breakside_server.config import auth_required
    from breakside_server.validation import is_valid_id, validate_id

# Import storage - handle both relative and absolute imports
try:
    from storage.user_storage import get_user, user_exists
    from storage.membership_storage import (
        GAME_RECORDER_ROLES, ROLES, assert_memberships_readable, get_user_team_role,
        get_user_memberships,
    )
    from storage.game_storage import game_exists, get_game_current
    from storage.event_storage import event_exists, get_event
    from storage.index_storage import (
        get_player_teams_verified, get_teams_listing_player, scan_teams_for_player,
        set_player_teams,
    )
    from storage.player_storage import get_player, player_exists
    from storage.team_storage import (
        forget_former_player, remove_player_from_roster, team_exists,
    )
    from storage.erasure import TOMBSTONE_RE
    from storage import tombstones
    from storage.tombstones import team_erasure_requested_by
except ImportError:
    from breakside_server.storage.user_storage import get_user, user_exists
    from breakside_server.storage.membership_storage import (
        GAME_RECORDER_ROLES, ROLES, assert_memberships_readable, get_user_team_role,
        get_user_memberships,
    )
    from breakside_server.storage.game_storage import game_exists, get_game_current
    from breakside_server.storage.event_storage import event_exists, get_event
    from breakside_server.storage.index_storage import (
        get_player_teams_verified, get_teams_listing_player, scan_teams_for_player,
        set_player_teams,
    )
    from breakside_server.storage.player_storage import get_player, player_exists
    from breakside_server.storage.team_storage import (
        forget_former_player, remove_player_from_roster, team_exists,
    )
    from breakside_server.storage.erasure import TOMBSTONE_RE
    from breakside_server.storage import tombstones
    from breakside_server.storage.tombstones import team_erasure_requested_by


async def get_json_body(body: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    """Shared parsed-body dependency.

    Endpoints that need the request body in BOTH an authorization dependency
    and the handler declare ``Depends(get_json_body)`` in both places: FastAPI
    parses the body once (dependency cache) and hands the same dict to each.
    This replaces the old pattern of calling ``request.json()`` inside a
    dependency and ``Body(...)`` in the handler — two reads of the stream that
    were only safe because Starlette happens to buffer the body.
    """
    return body


def is_admin(user_id: str) -> bool:
    """
    Check if a user is a global admin.
    
    Args:
        user_id: The user's ID
        
    Returns:
        True if the user exists and is an admin, False otherwise
    """
    if not user_exists(user_id):
        return False
    user_data = get_user(user_id)
    return user_data.get("isAdmin", False)


def coach_team_ids(user_id: str) -> set:
    """Return the set of team ids where ``user_id`` holds the Coach role.

    A membership that the server cannot read is not among them. Whoever is
    about to refuse something because a team is missing here asks
    ``holds_role`` instead.
    """
    return set(
        m["teamId"] for m in get_user_memberships(user_id) if m["role"] == "coach"
    )


def holds_role(user_id: str, roles: Collection[str],
               teams: Optional[Collection[str]] = None) -> bool:
    """Whether ``user_id`` has one of these ``roles`` on one of these
    ``teams``, or on any team at all. For whoever refuses something if not.

    Raises RecordsUnreadable if the server cannot tell
    (``assert_memberships_readable``).
    """
    for _ in range(2):
        if any(m["role"] in roles and (teams is None or m["teamId"] in teams)
               for m in get_user_memberships(user_id)):
            return True
        assert_memberships_readable(user_id, teams)
        # A file that was put right just now is found by the second look.
    return False


# The two team-role questions every write dependency below asks, with the
# 403 detail each produces. Team administration (roster, settings, invites,
# members, mail, shares, deleting games) is Coach-only; writing game state
# (sync, controller roles) is open to any role in GAME_RECORDER_ROLES — the
# Stat Keeper role exists precisely so someone can track a game without
# being handed the team's contact lists.
_COACH = frozenset({"coach"})
COACH_ONLY_DETAIL = "Coach access required for this team"
RECORDER_DETAIL = "Coach or stat keeper access required for this team"


TEAM_ERASED_DETAIL = "This team was permanently erased."
TEAM_BEING_DELETED_DETAIL = "This team is being deleted. Try again in a moment."


def team_closed_error(closed: "tombstones.TeamClosed") -> HTTPException:
    """The answer to a write under a team ID that takes none."""
    if closed.erased:
        return HTTPException(status_code=status.HTTP_410_GONE, detail=TEAM_ERASED_DETAIL)
    return HTTPException(status_code=status.HTTP_409_CONFLICT,
                         detail=TEAM_BEING_DELETED_DETAIL)


def refuse_closed_team(team_id: Any) -> None:
    """Raise 410 when ``team_id`` has been erased or its erase is under way
    (409 while a delete of it is at work).

    For a caller who has just been found to hold the role a write needs, and
    for nobody else: what everyone else is told about an ID does not change
    with its state. From the moment an erase begins nothing more is to be
    stored under the team's ID, and its coaches still pass every role check
    until the erase deletes their memberships, which it does last. The erase
    routes do not ask this; they are how an erase that stopped partway is
    finished.
    """
    try:
        tombstones.refuse_if_closed(team_id)
    except tombstones.TeamClosed as closed:
        raise team_closed_error(closed)


def _assert_role(user_id: str, team_id: str, allowed: frozenset, detail: str) -> None:
    """Raise 403 unless ``user_id`` is an admin or holds one of ``allowed`` on
    ``team_id``; then 410 if the team takes no writes (``refuse_closed_team``).
    Every caller is a write."""
    if not is_admin(user_id):
        role = get_user_team_role(user_id, team_id)
        if role not in allowed:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail)
    refuse_closed_team(team_id)


def recheck_game_recorder(user: dict, team_id: Any) -> None:
    """What ``require_game_sync_recorder`` asked when the request came in,
    asked again at the moment the game is written (``save_game_version``'s
    ``guard``): the team can have been deleted, or the caller removed from
    it, in between."""
    if not auth_required() or not (isinstance(team_id, str) and team_id):
        return
    assert_team_recorder(user["id"], team_id)


def assert_team_coach(user_id: str, team_id: str) -> None:
    """403 unless admin or Coach of ``team_id``."""
    _assert_role(user_id, team_id, _COACH, COACH_ONLY_DETAIL)


def assert_team_recorder(user_id: str, team_id: str) -> None:
    """403 unless admin, Coach or Stat Keeper of ``team_id``."""
    _assert_role(user_id, team_id, GAME_RECORDER_ROLES, RECORDER_DETAIL)


async def require_admin(user: dict = Depends(get_current_user)) -> dict:
    """
    Dependency that requires the user to be a global admin.
    
    Returns:
        The user dict if they are an admin
        
    Raises:
        HTTPException 403: If user is not an admin
    """
    if not is_admin(user["id"]):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin access required"
        )
    
    return user


def require_team_coach(team_id_param: str = "team_id") -> Callable:
    """
    Factory that creates a dependency requiring coach access to a team.
    
    Args:
        team_id_param: Name of the path parameter containing the team ID
        
    Returns:
        A dependency function
        
    Usage:
        @app.post("/api/teams/{team_id}/games")
        async def create_game(
            team_id: str,
            user: dict = Depends(require_team_coach("team_id"))
        ):
            ...
    """
    async def dependency(
        request: Request,
        user: dict = Depends(get_current_user)
    ) -> dict:
        team_id = request.path_params.get(team_id_param)
        if not team_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Missing path parameter: {team_id_param}"
            )
        validate_id(team_id, "team_id")

        # Admins have coach access to all teams
        if not is_admin(user["id"]):
            # Check team membership
            role = get_user_team_role(user["id"], team_id)
            if role != "coach":
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Coach access required for this team"
                )

        # Everything behind this dependency is team administration, and none
        # of it is for a team that is being erased.
        refuse_closed_team(team_id)
        return user

    return dependency


def require_team_access(team_id_param: str = "team_id") -> Callable:
    """
    Factory that creates a dependency requiring any access to a team
    (coach or viewer).
    
    Args:
        team_id_param: Name of the path parameter containing the team ID
        
    Returns:
        A dependency function
    """
    async def dependency(
        request: Request,
        user: dict = Depends(get_current_user)
    ) -> dict:
        team_id = request.path_params.get(team_id_param)
        if not team_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Missing path parameter: {team_id_param}"
            )
        validate_id(team_id, "team_id")

        # Admins have access to all teams
        if is_admin(user["id"]):
                return user

        # Check team membership (any role grants access)
        role = get_user_team_role(user["id"], team_id)
        if role is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You don't have access to this team"
            )

        return user

    return dependency


def assert_team_edit_access(user: dict, team_id: str) -> None:
    """Raise HTTP 403 unless ``user`` may overwrite the EXISTING team ``team_id``.

    The team counterpart to ``assert_player_edit_access``, and it exists for
    the same reason: ``POST /api/teams`` doubles as the offline-sync upsert,
    so a body carrying an ``id`` that already exists REPLACES that team's
    document. That branch must require Coach access to the team being
    overwritten. ``require_team_coach`` can't be used — it reads
    ``request.path_params``, and here the id arrives in the request body.

    Admins always pass. When AUTH_REQUIRED is false (local dev / test
    backends) the membership check is skipped, matching every other
    ``require_*``/``assert_*`` helper — otherwise a synthetic dev user with no
    memberships could never sync an offline-created team.
    """
    if not auth_required():
        return

    if not is_admin(user["id"]) and get_user_team_role(user["id"], team_id) != "coach":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Coach access required for this team"
        )
    refuse_closed_team(team_id)


def _stored_game_team_id(request: Request) -> str:
    """Resolve the team that owns the EXISTING game named in the path.

    Shared by the game write dependencies. Validates the id before the auth
    short-circuit so traversal is rejected even with auth disabled; 404s a
    missing game; 400s a game with no teamId. Leaves the parsed game for a
    handler that needs a field of it (``checked_game``).
    """
    game_id = request.path_params.get("game_id")
    if not game_id or not game_exists(game_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Game {game_id} not found"
        )

    game = get_game_current(game_id)
    request.state.game = game
    team_id = game.get("teamId")
    if not team_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Game has no teamId"
        )
    return team_id


def checked_game(request: Request, game_id: str) -> dict:
    """The stored game named in the path, as the access check of this request
    has read it, so that it is not parsed a second time. Only with auth
    disabled, where nothing was checked, is it read here."""
    game = getattr(request.state, "game", None) or get_game_current(game_id)
    return game if isinstance(game, dict) else {}


async def require_game_team_coach(
    request: Request,
    user: dict = Depends(get_current_user)
) -> dict:
    """
    Dependency for the ADMINISTRATIVE writes on an EXISTING game: delete,
    restore a version, the metadata patches made from the team list (phase,
    squads, end-from-outside), and share links. The teamId always comes from
    the stored game — the request body is never consulted.

    Requires Coach access to the game's team. Recording the game itself
    (sync, controller roles) is ``require_game_team_recorder``, which a Stat
    Keeper passes too.
    When AUTH_REQUIRED is false, skips the membership check.

    Returns:
        The user dict if authorized

    Raises:
        HTTPException 404: If the game doesn't exist
        HTTPException 400: If game has no teamId
        HTTPException 403: If user is not a coach for the team
    """
    game_id = request.path_params.get("game_id")
    if game_id is not None:
        validate_id(game_id, "game_id")

    if not auth_required():
        return user

    assert_team_coach(user["id"], _stored_game_team_id(request))
    return user


async def require_game_team_recorder(
    request: Request,
    user: dict = Depends(get_current_user)
) -> dict:
    """
    Dependency for the RECORDING writes on an EXISTING game: the controller
    endpoints (claim Active/Line Coach, release, handoff response, ping).
    The teamId always comes from the stored game.

    Requires Coach or Stat Keeper access to the game's team
    (``GAME_RECORDER_ROLES``). The one endpoint that can create a game (sync)
    uses ``require_game_sync_recorder`` instead.
    When AUTH_REQUIRED is false, skips the membership check.

    Returns:
        The user dict if authorized

    Raises:
        HTTPException 404: If the game doesn't exist
        HTTPException 400: If game has no teamId
        HTTPException 403: If user may not record games for the team
    """
    game_id = request.path_params.get("game_id")
    if game_id is not None:
        validate_id(game_id, "game_id")

    if not auth_required():
        return user

    assert_team_recorder(user["id"], _stored_game_team_id(request))
    return user


async def require_game_sync_recorder(
    request: Request,
    game_data: Dict[str, Any] = Depends(get_json_body),
    user: dict = Depends(get_current_user)
) -> dict:
    """
    Dependency for POST /api/games/{game_id}/sync — the only game write that
    may CREATE a game, so the teamId can come from the body.

    - Existing game: authorizes against the STORED game's teamId, and rejects
      a body whose teamId disagrees — sync replaces full game state, so a
      mismatched body would silently move the game to another team.
    - New game: authorizes against the body's teamId. The authorized teamId
      and the stored content can't diverge by construction: the same parsed
      body (shared via ``get_json_body``) is what the handler stores.

    Requires Coach or Stat Keeper access to the team (``GAME_RECORDER_ROLES``):
    sync is how a game is started, tracked and ended, which is the whole of
    what a Stat Keeper is for.
    When AUTH_REQUIRED is false, skips the membership check.

    Returns:
        The user dict if authorized

    Raises:
        HTTPException 400: If neither the stored game nor the body has a teamId
        HTTPException 403: If user may not record, or body teamId mismatches
    """
    game_id = request.path_params.get("game_id")
    if game_id is not None:
        validate_id(game_id, "game_id")

    # The body's teamId is looked up below, so it is an ID or it is nothing
    # (absent, null or ""; a stored game then keeps the team it has).
    claimed_team_id = game_data.get("teamId")
    if claimed_team_id is not None and claimed_team_id != "" and not is_valid_id(claimed_team_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid teamId"
        )

    if not auth_required():
        return user

    stored_team_id = None
    if game_id and game_exists(game_id):
        stored_team_id = get_game_current(game_id).get("teamId")

    team_id = stored_team_id or claimed_team_id

    if not team_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Game must have a teamId"
        )

    # Admin bypass
    if is_admin(user["id"]):
        return user

    if stored_team_id and claimed_team_id and claimed_team_id != stored_team_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Body teamId does not match the game's team"
        )

    assert_team_recorder(user["id"], team_id)
    return user


async def require_game_team_access(
    request: Request,
    user: dict = Depends(get_current_user)
) -> dict:
    """
    Dependency for game read endpoints.

    Requires Coach or Viewer access to the game's team.
    When AUTH_REQUIRED is false, skips the membership check.

    Returns:
        The user dict if authorized

    Raises:
        HTTPException 404: If game doesn't exist
        HTTPException 400: If game has no teamId
        HTTPException 403: If user doesn't have team access
    """
    game_id = request.path_params.get("game_id")
    if game_id is not None:
        validate_id(game_id, "game_id")

    if not auth_required():
        return user

    if not game_id or not game_exists(game_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Game {game_id} not found"
        )

    game_data = get_game_current(game_id)
    request.state.game = game_data   # for checked_game
    team_id = game_data.get("teamId")

    if not team_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Game has no teamId"
        )

    # Admin bypass
    if is_admin(user["id"]):
        return user

    # Verify any team access
    role = get_user_team_role(user["id"], team_id)
    if role is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You don't have access to this team"
        )

    return user


async def require_event_team_access(
    request: Request,
    user: dict = Depends(get_current_user)
) -> dict:
    """
    Dependency for event read endpoints (GET /api/events/{event_id}).

    Requires Coach or Viewer access to the event's team.
    When AUTH_REQUIRED is false, skips the membership check.

    Raises:
        HTTPException 404: If the event doesn't exist
        HTTPException 403: If user doesn't have team access
    """
    event_id = request.path_params.get("event_id")
    if event_id is not None:
        validate_id(event_id, "event_id")

    if not auth_required():
        return user

    if not event_id or not event_exists(event_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Event {event_id} not found"
        )

    team_id = get_event(event_id).get("teamId")

    # Admin bypass (also covers legacy events with no teamId: admin-only)
    if is_admin(user["id"]):
        return user

    if not team_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Event has no teamId"
        )

    role = get_user_team_role(user["id"], team_id)
    if role is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You don't have access to this team"
        )

    return user


async def require_event_team_coach(
    request: Request,
    user: dict = Depends(get_current_user)
) -> dict:
    """
    Dependency for write endpoints on an EXISTING event (PUT/DELETE
    /api/events/{event_id}). The teamId always comes from the stored event.
    Event creation (POST /api/events) uses ``require_body_team_coach``.

    Requires Coach access to the event's team.
    When AUTH_REQUIRED is false, skips the membership check.

    Raises:
        HTTPException 404: If the event doesn't exist
        HTTPException 403: If user is not a coach for the team
    """
    event_id = request.path_params.get("event_id")
    if event_id is not None:
        validate_id(event_id, "event_id")

    if not auth_required():
        return user

    if not event_id or not event_exists(event_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Event {event_id} not found"
        )

    team_id = get_event(event_id).get("teamId")

    # Admin bypass (also covers legacy events with no teamId: admin-only)
    if is_admin(user["id"]):
        refuse_closed_team(team_id)
        return user

    if not team_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Event has no teamId"
        )

    role = get_user_team_role(user["id"], team_id)
    if role != "coach":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Coach access required for this team"
        )

    refuse_closed_team(team_id)
    return user


async def require_body_team_coach(
    body: Dict[str, Any] = Depends(get_json_body),
    user: dict = Depends(get_current_user)
) -> dict:
    """
    Dependency for create endpoints where the new entity's team is claimed by
    the request body's ``teamId`` (e.g. POST /api/events).

    Requires Coach access to the claimed team. The authorized teamId and the
    stored content can't diverge: the handler stores the same parsed body
    (shared via ``get_json_body``) whose teamId was checked here.
    When AUTH_REQUIRED is false, skips the membership check.

    Raises:
        HTTPException 400: If the body has no teamId
        HTTPException 403: If user is not a coach for the claimed team
    """
    if not auth_required():
        return user

    team_id = body.get("teamId")
    if not team_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="teamId is required"
        )
    validate_id(team_id, "team_id")

    # Admin bypass
    if not is_admin(user["id"]):
        role = get_user_team_role(user["id"], team_id)
        if role != "coach":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Coach access required for this team"
            )

    refuse_closed_team(team_id)
    return user


async def require_body_team_recorder(
    body: Dict[str, Any] = Depends(get_json_body),
    user: dict = Depends(get_current_user)
) -> dict:
    """
    Dependency for recording-side endpoints that name a TEAM in their request
    body and have no game to authorize against yet (POST
    /api/narration/squads: the squads of a scrimmage that is still being set
    up, which spends the operator's LLM budget on behalf of whoever is
    setting it up).

    Requires Coach or Stat Keeper access to the body's ``teamId`` — the same
    roles that may create the scrimmage's games through sync, so whoever may
    start the scrimmage may narrate its squads. Nothing is stored from the
    body, so unlike ``require_body_team_coach`` there is no stored content
    for the checked teamId to diverge from.
    When AUTH_REQUIRED is false, skips the membership check.

    Raises:
        HTTPException 400: If the body has no teamId
        HTTPException 403: If user may not record for the claimed team
    """
    team_id = body.get("teamId")
    # Validate before the auth short-circuit, as require_body_game_recorder
    # does for game_id.
    if team_id is not None:
        validate_id(team_id, "team_id")

    if not auth_required():
        return user

    if not team_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="teamId is required"
        )

    assert_team_recorder(user["id"], team_id)
    return user


async def require_body_game_recorder(
    body: Dict[str, Any] = Depends(get_json_body),
    user: dict = Depends(get_current_user)
) -> dict:
    """
    Dependency for endpoints that name an EXISTING game in their request body
    rather than in the path (the narration routes: POST
    /api/narration/finalize and POST /api/narration/lineup, which spend the
    operator's LLM budget on behalf of whoever is recording one game).

    ``require_game_team_recorder`` can't be used — it reads
    ``request.path_params``. Like it, this authorizes against the STORED
    game's teamId; the body's only say is *which* game, never which team.
    The body arrives via ``get_json_body`` so FastAPI parses it once and the
    handler is handed the very same dict (see ``require_game_sync_recorder``).

    Requires Coach or Stat Keeper access to the game's team: narration is a
    way of recording the game, so whoever may sync it may narrate it.
    When AUTH_REQUIRED is false, skips the membership check.

    Raises:
        HTTPException 400: If the body has no game_id, or the game has no teamId
        HTTPException 404: If the game doesn't exist
        HTTPException 403: If user may not record the game's team
    """
    game_id = body.get("game_id")
    # Validate before the auth short-circuit so traversal is rejected even
    # when auth is disabled for local dev.
    if game_id is not None:
        validate_id(game_id, "game_id")

    if not auth_required():
        return user

    if not game_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="game_id is required"
        )

    if not game_exists(game_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Game {game_id} not found"
        )

    team_id = get_game_current(game_id).get("teamId")
    if not team_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Game has no teamId"
        )

    assert_team_recorder(user["id"], team_id)
    return user


async def require_any_recorder(user: dict = Depends(get_current_user)) -> dict:
    """
    Dependency for endpoints that spend a server-side resource on a caller's
    behalf but have no specific game to authorize against — POST
    /api/narration/token, which mints a live OpenAI credential against the
    operator's key and is legitimately called before any game exists (the
    practice-narration flow).

    Requires the caller to record for at least one team (a Coach or Stat
    Keeper membership). That is weaker than recorder-of-this-game, but it is
    the strongest question this endpoint can ask, and it is what keeps a
    drive-by Supabase signup (self-signup is open) from spending the
    operator's OpenAI budget: both roles are handed out by a coach's invite.

    When AUTH_REQUIRED is false, skips the membership check — a synthetic dev
    user holds no memberships.

    Raises:
        HTTPException 403: If the user records for no team at all
    """
    if not auth_required():
        return user

    # Admin bypass
    if is_admin(user["id"]):
        return user

    if not holds_role(user["id"], GAME_RECORDER_ROLES):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Coach or stat keeper access required"
        )

    return user


def assert_player_edit_access(
    user: dict,
    player_id: Optional[str],
    claimed_team_id: Optional[str] = None,
    created_by: Optional[str] = None,
) -> None:
    """Raise HTTP 403 unless ``user`` may create/edit/delete ``player_id``.

    Authorization model: the user must be a Coach of a team that has this
    player on its roster. Admins always pass.

    Three distinct cases, deliberately separated — they used to share one
    permissive branch:

    1. ``player_id is None`` — creating a brand-new record. Harmless to anyone
       else, so any Coach may. If ``claimed_team_id`` is given the caller must
       coach *that* team, which is what lets the caller be linked immediately
       and skip the orphan state entirely.
    2. Player exists AND resolves to teams — caller must coach one of them.
    3. Player exists but resolves to NO team. This is the dangerous case: it
       used to permit any Coach, which in August 2026 meant 298 of 316 real
       records were readable, overwritable and deletable by anyone who created
       a throwaway team. Now only the record's creator (or an admin) passes.

    Case 3 still has a legitimate occurrence: the offline flow creates a
    player, syncs it, then syncs the team, and a retry in that window touches
    a record that is briefly teamless. ``created_by`` is what keeps that
    working — the creator gets through, nobody else does.

    When AUTH_REQUIRED is false (local dev / test backends), the coach-
    membership check is skipped, matching ``require_game_edit_access`` and
    ``require_game_team_access`` — otherwise a synthetic dev user with no
    memberships can never sync offline-created players.
    """
    if not auth_required():
        return

    if is_admin(user["id"]):
        return

    # Case 1: brand-new record.
    if not player_id:
        if claimed_team_id is not None:
            if not holds_role(user["id"], _COACH, [claimed_team_id]):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Coach access required for this team"
                )
            return
        if holds_role(user["id"], _COACH):
            return
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Coach access required to edit players"
        )

    player_teams = set(get_player_teams_verified(player_id))

    # Case 3: existing record with no team — creator only.
    if not player_teams:
        if created_by and created_by == user["id"]:
            return
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You must be a Coach of a team with this player"
        )

    # Case 2: existing record on a roster.
    if not holds_role(user["id"], _COACH, player_teams):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You must be a Coach of a team with this player"
        )


def can_edit_player(user: dict, player_id: str) -> bool:
    """Whether ``user`` may edit the EXISTING record ``player_id``.

    The yes-or-no form of ``assert_player_edit_access`` for a caller that has
    to decide something about each of many players and must not raise. (Except
    ``RecordsUnreadable``, when the server cannot tell: that is no "no".)
    """
    if not player_exists(player_id):
        return False
    try:
        assert_player_edit_access(
            user, player_id, created_by=get_player(player_id).get("createdBy")
        )
    except HTTPException:
        return False
    return True


def admit_roster_entries(user: dict, team_data: dict, stored_roster=(),
                         former_roster=()) -> List[str]:
    """Drop from an inbound team document the roster entries ``user`` may not add.

    A roster entry is a grant: the members of a team that lists a player may
    read that player's record and its coaches may change it. So ``playerIds``
    is not stored as sent. An entry is kept when

    - the team's stored roster already has it (``stored_roster``; a coach
      re-sending the roster adds nothing), or
    - the team's roster had it before (``former_roster``, which the server
      keeps and no request can set): two devices do not always agree on the
      roster, and whichever coach notices may put a player back, or
    - the player has a record and the caller may already edit it: they coach
      a team that lists the player, or the player is on no roster and they
      created the record, or
    - the player has no record yet. The app's queue can deliver the team
      before the player, so such an entry has to be accepted; it grants
      nothing while there is no record, and ``release_roster_entries`` takes
      it away again when someone who does not coach this team creates one.

    Anything else is removed from ``team_data`` in place and the rest of the
    write goes ahead, the way erased players are stripped: failing the whole
    request would lose a coach's legitimate changes over one stale entry.

    Admins, and a server running with sign-in switched off, store what was
    sent. Returns the entries that were dropped.

    The roster's shape is the caller's to settle first (a list of IDs:
    ``routers/teams.py``); one that is not a list is left alone here.
    """
    if not auth_required() or is_admin(user["id"]):
        return []

    incoming = team_data.get("playerIds")
    if not isinstance(incoming, list):
        return []

    already = {entry for entry in stored_roster if isinstance(entry, str)}
    already |= {entry for entry in former_roster if isinstance(entry, str)}
    decided: Dict[str, bool] = {}
    kept = []
    for entry in incoming:
        if isinstance(entry, str) and entry not in already:
            if entry not in decided:
                decided[entry] = (
                    not player_exists(entry) or can_edit_player(user, entry)
                )
            if not decided[entry]:
                continue
        kept.append(entry)

    dropped = [entry for entry in incoming
               if isinstance(entry, str) and entry not in already
               and not decided.get(entry, True)]
    if len(kept) != len(incoming):
        team_data["playerIds"] = kept
    return list(dict.fromkeys(dropped))


def release_roster_entries(user: dict, player_id: str, keep_teams=()) -> int:
    """End the roster entries a new player's creator has no say over.

    Called when ``user`` is about to create the record ``player_id``. A team
    may have listed that ID while it had no record (``admit_roster_entries``
    accepts that). Once the record exists every listing team's members can
    read it, so the entries on teams the creator does not coach are removed
    first, and the index is reset to the entries that remain: a row left under
    this ID by an earlier record must not carry over either. What such a team
    remembers of having listed the ID goes as well: the record that is being
    created is a new one, and nobody has a way back to it from an old entry.

    ``keep_teams`` are teams whose entry stays although the creator does not
    coach them: the team an administrator names when creating a player for it.
    An administrator is otherwise treated like any other creator, because the
    entry that would be left standing is somebody else's.

    Reads the rosters from disk; the index alone does not decide this.
    Returns how many rosters were changed.
    """
    if not auth_required():
        return 0

    mine = {team for team in keep_teams if isinstance(team, str) and team}
    listing, remembering = scan_teams_for_player(player_id)
    # Before anything is changed: if the server cannot tell whether one of
    # them is the creator's, the player is created by the next try.
    mine |= {team for team in {*listing, *remembering} - mine
             if holds_role(user["id"], _COACH, [team])}
    kept = []
    released = 0
    for team_id in listing:
        if team_id in mine:
            kept.append(team_id)
        elif remove_player_from_roster(team_id, player_id):
            released += 1
    for team_id in remembering:
        if team_id not in mine:
            forget_former_player(team_id, player_id)
    set_player_teams(player_id, kept)
    return released


async def require_player_edit_access(
    request: Request,
    user: dict = Depends(get_current_user)
) -> dict:
    """
    Dependency for player edit/delete endpoints.

    Verifies the user is a Coach of at least one team that has this player
    on their roster.

    Returns:
        The user dict if authorized

    Raises:
        HTTPException 400: If player_id is missing/invalid
        HTTPException 403: If user is not a coach of any team with this player
    """
    player_id = request.path_params.get("player_id")

    if not player_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing player_id"
        )
    validate_id(player_id, "player_id")

    # created_by lets the creator still reach a record that is briefly
    # teamless between the player sync and the team sync that rosters them.
    stored = get_player(player_id) if player_exists(player_id) else None
    assert_player_edit_access(
        user, player_id, created_by=(stored or {}).get("createdBy")
    )
    return user


async def require_player_read_access(
    request: Request,
    user: dict = Depends(get_current_user)
) -> dict:
    """
    Dependency for player read endpoints.

    Player records are private. A player is visible only to members
    (coaches OR viewers) of a team the player belongs to — which covers both
    "coaches of the player's team" and "viewers invited to a game" featuring
    that player (game viewers hold a viewer membership on the team). Admins
    see all.

    This is the read-side complement to ``require_player_edit_access`` and
    closes the gap where any caller could read any player's data.

    Returns:
        The user dict if authorized

    Raises:
        HTTPException 400: If player_id is missing/invalid
        HTTPException 403: If the user shares no team with this player
    """
    player_id = request.path_params.get("player_id")

    if not player_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing player_id"
        )
    validate_id(player_id, "player_id")

    # Admin bypass
    if is_admin(user["id"]):
        return user

    player_teams = set(get_player_teams_verified(player_id))

    if not player_teams:
        # Existing record that resolves to no team. This used to admit ANY
        # coach, which made every unrostered player world-readable to anyone
        # who created a throwaway team. Only the creator may read it back —
        # which is what the offline create-then-sync-team flow needs, and
        # nothing more.
        stored = get_player(player_id) if player_exists(player_id) else None
        if stored and stored.get("createdBy") == user["id"]:
            return user
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You don't have access to this player"
        )

    if not holds_role(user["id"], ROLES, player_teams):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You don't have access to this player"
        )

    return user


async def require_player_erase_access(
    request: Request,
    user: dict = Depends(get_current_user)
) -> dict:
    """Dependency for the player erase / erase-preview endpoints: the part of
    the decision that needs no search of the stored games.

    A player **with a record** falls under the ordinary edit rule here (Coach
    of a team the player is on, or the creator of a record on no team), which
    is necessary and not sufficient: the endpoint then refuses if a team the
    caller does not coach also lists the player on its roster (``erase_scope``
    and ``storage.erasure``).

    A player **without one** cannot be judged here at all. It may be a pickup
    player of the caller's own team, a player this same caller erased a
    moment ago and is asking about again, or an ID that never existed; the
    caller's memberships do not tell these apart, and the last two must be
    answered even to someone who no longer coaches anything (erasing your only
    team and then repeating a player erasure is a retry of your own request).
    So nothing is refused here, and the endpoint answers from what the search
    of the caller's own teams finds: erased, already erased, or not found.

    An ID shaped like the placeholder an erasure leaves behind is nobody's to
    erase and is answered as not found.
    """
    player_id = request.path_params.get("player_id")

    if not player_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing player_id"
        )
    validate_id(player_id, "player_id")

    if TOMBSTONE_RE.match(player_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Player not found"
        )

    if player_exists(player_id):
        stored = get_player(player_id)
        assert_player_edit_access(
            user, player_id, created_by=stored.get("createdBy")
        )

    return user


def erase_scope(user: dict) -> Optional[set]:
    """The teams whose documents ``user`` may have rewritten by an erasure:
    the ones they coach. None means no limit (an administrator, or a server
    running with sign-in switched off).

    Raises RecordsUnreadable if they may coach one more: an erasure that
    takes a team of theirs for somebody else's leaves its documents as they
    are, or is refused because of it."""
    if not auth_required() or is_admin(user["id"]):
        return None
    assert_memberships_readable(user["id"])
    return coach_team_ids(user["id"])


async def require_team_erase_access(
    request: Request,
    user: dict = Depends(get_current_user)
) -> dict:
    """Dependency for the team erase / erase-preview endpoints.

    A Coach of the team, as ``require_team_coach`` requires, and that holds
    whether or not the team still has a record: what a deleted team left
    behind (its games, events, share links, email lists) is erased and looked
    at by the people whose memberships of that exact ID are still there, and
    by nobody else.

    One more caller is answered: the one who had this team erased. Erasing a
    team deletes its memberships, theirs included, so without this a retry of
    the request they just made would be refused. After an erase that finished
    it finds nothing left and changes nothing; after one that stopped partway
    it finishes it, whatever was left.

    Everyone else gets the same 403 whether the team exists, is gone or never
    was, so the answer says nothing about the ID.
    """
    team_id = request.path_params.get("team_id")

    if not team_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing team_id"
        )
    validate_id(team_id, "team_id")

    if not auth_required():
        return user

    if is_admin(user["id"]):
        return user

    if get_user_team_role(user["id"], team_id) == "coach":
        return user

    if team_erasure_requested_by(team_id, user["id"]):
        return user

    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Coach access required for this team"
    )


def may_claim_team_id(user: dict, team_id: str) -> bool:
    """Whether ``user`` may create a team under an ID that has no record but
    still has data stored under it (``storage.erasure.team_dependants``).

    That data comes with the ID, so creating the team hands all of it to the
    creator: for a Coach in the memberships that are still there, or an
    administrator.
    """
    if not auth_required() or is_admin(user["id"]):
        return True
    return get_user_team_role(user["id"], team_id) == "coach"
