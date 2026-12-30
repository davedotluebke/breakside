"""
Miscellaneous endpoints: API info, health check, image proxy, index admin.
"""
from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.responses import JSONResponse

from ._shared import (
    clear_erased_player,
    clear_erased_team,
    get_current_user,
    get_index_status,
    import_server_module,
    rebuild_index,
    require_admin,
    validate_id,
    verification_problem,
)

router = APIRouter()

# Sending for a picture and making an icon of it (image_errand.py).
image_errand = import_server_module("image_errand")

# How much an account or a team may make or use (quotas.py).
quotas = import_server_module("quotas")


@router.get("/api")
async def api_info():
    """API information endpoint."""
    return {
        "message": "Breakside API Server",
        "version": "1.0.0",
        "status": "running"
    }


# Health check
@router.get("/health")
async def health():
    """Health check endpoint.

    200 while the process is up, with one exception: 503 when no sign-in
    token at all can be verified because of how the server is configured
    (``auth.verification_problem``). That fault only shows once the project's
    key set has been fetched, so the startup check cannot refuse it; this is
    what makes the deploy script's health check fail on it. The log has the
    reason in full; the answer here stays short because anyone can read it.
    """
    if verification_problem():
        return JSONResponse(
            status_code=503,
            content={"status": "unhealthy", "detail": "sign-in tokens cannot be verified"},
        )
    return {"status": "healthy"}


# =============================================================================
# Image Proxy endpoint
# =============================================================================

@router.post("/api/proxy-image")
async def proxy_image(body: dict = Body(...), user: dict = Depends(get_current_user)):
    """
    Fetch a picture from a web address and return it as a team icon.

    The browser cannot read a picture from another site, so the server
    fetches it, makes it at most 256 pixels a side, and returns it inline.
    What it will fetch, how much, and what it will decode: image_fetch.py.
    The process that is done in: image_errand.py.

    Requires a signed-in user.

    Request body:
        url: str - the picture's address (http or https)

    Returns:
        dataUrl: str - the icon as an inline PNG
        originalUrl: str - the address that was fetched

    Refusals carry one of a few fixed sentences as ``detail``: 400 for an
    address that is not allowed or gave no usable picture, 504 when it took
    too long, 503 (with Retry-After) when the server is busy fetching others
    or the caller's last one is still under way, 503 when the server cannot
    process pictures. 429 (with Retry-After) when the caller has had its
    pictures for this minute or this day (quotas.py).
    """
    url = body.get("url") if isinstance(body, dict) else None
    if not url:
        raise HTTPException(status_code=400, detail="Missing 'url' in request body")
    quotas.may_fetch_picture(user.get("id"))
    try:
        data_url = await image_errand.icon_from(url, user["id"])
    except image_errand.Refused as refused:
        raise HTTPException(
            status_code=refused.status, detail=refused.detail, headers=refused.headers)
    return {"dataUrl": data_url, "originalUrl": url}


# =============================================================================
# Index endpoints
# =============================================================================

@router.post("/api/index/rebuild")
async def rebuild_index_endpoint(user: dict = Depends(require_admin)):
    """
    Force rebuild of the index.

    Requires: Admin access.
    """
    index = rebuild_index()
    return {
        "status": "rebuilt",
        "lastRebuilt": index.get("lastRebuilt"),
        "playerCount": len(index.get("playerGames", {})),
        "teamCount": len(index.get("teamGames", {})),
        "gameCount": len(index.get("gameRoster", {})),
    }


@router.get("/api/index/status")
async def get_index_status_endpoint(user: dict = Depends(require_admin)):
    """
    Get index status and statistics.

    Requires: Admin access. The counts say how many teams, players and games
    the server holds, which is nobody else's to know.
    """
    return get_index_status()


# =============================================================================
# The list of erased IDs
# =============================================================================

@router.post("/api/erased/clear")
async def clear_erased_entry(
    body: dict = Body(...),
    user: dict = Depends(require_admin),
):
    """
    Take one ID off the list of erased players and teams.

    Body: ``{"playerId": "..."}`` or ``{"teamId": "..."}``, exactly one.

    An erasure leaves its ID on that list for good, so that a device which
    has not caught up cannot bring the player or team back. This is the way
    out for an entry that should not be there: an erasure made by mistake, or
    an ID someone needs to use again. It gives nothing back — the documents
    the erasure rewrote stay rewritten — it only lets the ID be created again
    and stops later writes being scrubbed on its account. For a player it
    also drops the display names remembered with the ID.

    Returns ``{"cleared": true}``, or ``false`` when the ID was not on the list.

    Requires: Admin access.
    """
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Body must be an object")
    player_id = body.get("playerId")
    team_id = body.get("teamId")
    if bool(player_id) == bool(team_id):
        raise HTTPException(
            status_code=400, detail="Give exactly one of playerId and teamId")
    if player_id:
        if not isinstance(player_id, str):
            raise HTTPException(status_code=400, detail="Invalid playerId")
        validate_id(player_id, "playerId")
        return {"cleared": clear_erased_player(player_id), "playerId": player_id}
    if not isinstance(team_id, str):
        raise HTTPException(status_code=400, detail="Invalid teamId")
    validate_id(team_id, "teamId")
    return {"cleared": clear_erased_team(team_id), "teamId": team_id}
