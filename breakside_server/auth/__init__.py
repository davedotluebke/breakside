"""
Authentication module for Breakside.

Uses Supabase for authentication. JWTs issued by Supabase are validated
server-side to identify users.

Usage:
    from auth import get_current_user, get_optional_user, require_admin
    
    @app.get("/api/protected")
    async def protected_endpoint(user: dict = Depends(get_current_user)):
        return {"user_id": user["id"], "email": user["email"]}
    
    @app.get("/api/public-with-user-info")
    async def public_endpoint(user: dict | None = Depends(get_optional_user)):
        if user:
            return {"message": f"Hello {user['email']}"}
        return {"message": "Hello anonymous"}
"""

from .jwt_validation import (
    forget_signed_in_user,
    get_current_user,
    get_optional_user,
    verification_problem,
    verify_supabase_token,
)

from .dependencies import (
    get_json_body,
    is_admin,
    require_admin,
    require_team_coach,
    require_team_access,
    require_game_team_coach,
    require_game_team_recorder,
    require_game_sync_recorder,
    require_game_team_access,
    checked_game,
    require_event_team_coach,
    require_event_team_access,
    require_body_team_coach,
    require_body_team_recorder,
    require_body_game_recorder,
    require_any_recorder,
    require_player_edit_access,
    require_player_read_access,
    require_player_erase_access,
    require_team_erase_access,
    assert_player_edit_access,
    assert_team_edit_access,
    recheck_game_recorder,
    refuse_closed_team,
    team_closed_error,
    admit_roster_entries,
    release_roster_entries,
    erase_scope,
    may_claim_team_id,
)

__all__ = [
    "forget_signed_in_user",
    "get_current_user",
    "get_optional_user",
    "verification_problem",
    "verify_supabase_token",
    "get_json_body",
    "is_admin",
    "require_admin",
    "require_team_coach",
    "require_team_access",
    "require_game_team_coach",
    "require_game_team_recorder",
    "require_game_sync_recorder",
    "require_game_team_access",
    "checked_game",
    "require_event_team_coach",
    "require_event_team_access",
    "require_body_team_coach",
    "require_body_team_recorder",
    "require_body_game_recorder",
    "require_any_recorder",
    "require_player_edit_access",
    "require_player_read_access",
    "require_player_erase_access",
    "require_team_erase_access",
    "assert_player_edit_access",
    "assert_team_edit_access",
    "recheck_game_recorder",
    "refuse_closed_team",
    "team_closed_error",
    "admit_roster_entries",
    "release_roster_entries",
    "erase_scope",
    "may_claim_team_id",
]

