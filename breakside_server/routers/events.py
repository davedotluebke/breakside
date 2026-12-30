"""
Event endpoints (tournaments / multi-game events).

Authorization runs through the shared require_* dependencies (which
centralize admin bypass + the AUTH_REQUIRED short-circuit), like the rest
of the API — no inline ``if auth_required():`` checks here.
"""
import logging
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException

from ._shared import (
    event_exists,
    get_event,
    get_json_body,
    import_server_module,
    list_team_events,
    require_body_team_coach,
    require_event_team_access,
    require_event_team_coach,
    require_team_access,
    save_event,
    strip_erased_from_event,
    team_exists,
    update_event,
    validate_id,
)
from ._shared import delete_event as delete_event_storage

logger = logging.getLogger(__name__)

# The shape of an event document (document_checks.py).
document_checks = import_server_module("document_checks")

# How much an account or a team may make or use (quotas.py).
quotas = import_server_module("quotas")


def _checked_event(event_data: Dict[str, Any], stored: Optional[dict] = None) -> list:
    """Settle the shape of an inbound event, in place, or refuse the request
    (``document_checks.check_event``). Returns the notes of what was cut or
    left out."""
    try:
        return document_checks.check_event(event_data, stored=stored)
    except document_checks.Refused as refused:
        raise HTTPException(status_code=400, detail=refused.detail)


def _log_repairs(event_id: str, repairs: list) -> None:
    if repairs:
        logger.warning("Event %s was stored with repairs: %s", event_id, "; ".join(repairs))

router = APIRouter()


@router.post("/api/events")
async def create_event(
    event_data: Dict[str, Any] = Depends(get_json_body),
    user: dict = Depends(require_body_team_coach)
):
    """Create a new event. Requires coach access to the event's team.

    The event starts with no games, whatever the body lists: games join an
    event through sync and leave it through delete, as for an update (below).
    """
    # require_body_team_coach already enforced this when auth is on; repeat
    # for auth-disabled dev servers so events never land without a team.
    if not event_data.get('teamId'):
        raise HTTPException(status_code=400, detail="teamId is required")
    validate_id(event_data['teamId'], "teamId")

    repairs = _checked_event(event_data)
    quotas.may_create_event(
        user.get("id"), lambda: len(list_team_events(event_data['teamId'])))
    event_data['gameIds'] = []
    # A device that has not caught up with an erasure still lists the player.
    strip_erased_from_event(event_data, event_data['teamId'])
    event_id = save_event(event_data)
    _log_repairs(event_id, repairs)
    return {"status": "created", "event_id": event_id, "event": get_event(event_id)}


@router.get("/api/events/{event_id}")
async def get_event_endpoint(
    event_id: str,
    user: dict = Depends(require_event_team_access)
):
    """Get an event by ID. Requires coach or viewer access to the event's team."""
    validate_id(event_id, "event_id")
    if not event_exists(event_id):
        raise HTTPException(status_code=404, detail=f"Event {event_id} not found")
    return get_event(event_id)


@router.put("/api/events/{event_id}")
async def update_event_endpoint(
    event_id: str,
    event_data: Dict[str, Any] = Depends(get_json_body),
    user: dict = Depends(require_event_team_coach)
):
    """Update an event. Requires coach access to the event's team.

    The body replaces the stored event, except createdAt and gameIds, which
    the server keeps (games join and leave an event through sync and delete).
    """
    validate_id(event_id, "event_id")
    if not event_exists(event_id):
        raise HTTPException(status_code=404, detail=f"Event {event_id} not found")

    existing = get_event(event_id)
    repairs = _checked_event(event_data, stored=existing)
    # Preserve teamId from existing — an update can't move the event to
    # another team (authorization above checked the stored team).
    event_data['teamId'] = existing.get('teamId')
    # The body is the whole event as the device last saw it. A player erased
    # since then is taken out; the rest of the edit is kept.
    strip_erased_from_event(event_data, event_data['teamId'])
    update_event(event_id, event_data)
    _log_repairs(event_id, repairs)
    return {"status": "updated", "event": get_event(event_id)}


@router.delete("/api/events/{event_id}")
async def delete_event_endpoint(
    event_id: str,
    user: dict = Depends(require_event_team_coach)
):
    """Delete an event with its share links. Its games stay, with the links
    of their own. Requires coach access to the event's team."""
    validate_id(event_id, "event_id")
    if not event_exists(event_id):
        raise HTTPException(status_code=404, detail=f"Event {event_id} not found")

    delete_event_storage(event_id)
    return {"status": "deleted", "event_id": event_id}


@router.get("/api/teams/{team_id}/events")
async def get_team_events(
    team_id: str,
    user: dict = Depends(require_team_access("team_id"))
):
    """List all events for a team. Requires coach or viewer access to the team."""
    if not team_exists(team_id):
        raise HTTPException(status_code=404, detail=f"Team {team_id} not found")

    events = list_team_events(team_id)
    return {"events": events}
