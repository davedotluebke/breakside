"""
Event storage using JSON files.
Each event is stored as a separate JSON file: data/events/{event_id}.json

CRUD mechanics live in the shared JsonEntityStore; this module binds it to
EVENTS_DIR and keeps the long-standing public function API.
"""
import logging
from typing import List, Optional

from . import share_storage
from ._config import config
from .entity_store import JsonEntityStore
from .file_utils import entity_lock
from .id_utils import generate_entity_id
from .index_storage import is_valid_id

EVENTS_DIR = config.EVENTS_DIR

logger = logging.getLogger(__name__)

# The most games one event holds. A share link to an event shows every game
# on its list to anyone who has the link, and the server walks that list for
# each of them, so the list has to have an end. A tournament is a dozen games
# and a season of scrimmages some dozens; this is far above both.
MAX_EVENT_GAMES = 200


def _event_defaults(event_data: dict) -> None:
    # Ensure required fields
    if 'gameIds' not in event_data:
        event_data['gameIds'] = []
    if 'status' not in event_data:
        event_data['status'] = 'open'
    if 'defaults' not in event_data:
        event_data['defaults'] = {}
    if 'roster' not in event_data:
        event_data['roster'] = {'playerIds': [], 'pickupPlayers': []}


# dir_getter re-reads the module global so tests can patch EVENTS_DIR.
_store = JsonEntityStore(
    kind="Event",
    dir_getter=lambda: EVENTS_DIR,
    sort_key=lambda e: e.get('createdAt', ''),
    sort_reverse=True,
    # gameIds belongs to the server: game sync adds a game, game delete
    # removes it. PUT /api/events/{id} sends a whole event document, and a
    # client copy fetched before a delete (or before a new game's first sync)
    # would otherwise put a deleted game back, or drop a new one.
    server_fields=('gameIds',),
    apply_defaults=_event_defaults,
)


def event_lock(event_id: str):
    """The lock every read-and-write-back of this event's file holds
    (``update_event``, ``add_game_to_event``, ``remove_game_from_event``)."""
    return entity_lock(f"{_store.key}:{event_id}")


def generate_event_id(name: str) -> str:
    """
    Generate a short, human-readable event ID.
    Format: {sanitized-name}-{4-char-hash}
    """
    return generate_entity_id(name, "event")


def save_event(event_data: dict, event_id: Optional[str] = None) -> str:
    """
    Save an event. If no ID provided, generates one from the name.
    Returns the event ID.
    """
    return _store.save(event_data, event_id)


def get_event(event_id: str) -> dict:
    """Get an event by ID."""
    return _store.get(event_id)


def get_event_mtime_ns(event_id: str) -> Optional[int]:
    """Change stamp for an event: its file's mtime in ns, or None if missing.

    The event-share poll folds this in with the games' stamps so a renamed
    event or a changed phase list reaches a guest without a reload.
    """
    try:
        return _store._file(event_id).stat().st_mtime_ns
    except (FileNotFoundError, ValueError):
        return None


def list_events() -> List[dict]:
    """List all events, newest first."""
    return _store.list()


def update_event(event_id: str, event_data: dict) -> str:
    """Update an existing event. Its stored gameIds are kept (see _store)."""
    return _store.update(event_id, event_data)


def delete_event(event_id: str) -> bool:
    """
    Delete an event and its share links. Its games stay, each with the share
    links of its own.

    The links go first. A delete that fails in between then leaves an event,
    which can be deleted again. The other way round it would leave links to
    an event that is gone, and only erasing the team would take those: a
    request about an event starts from the stored event, and a new event gets
    an ID of its own.

    Returns:
        True if the event was deleted, False if it didn't exist (links that
        name it are taken all the same)
    """
    share_storage.delete_event_shares(event_id)
    return _store.delete(event_id)


def event_exists(event_id: str) -> bool:
    """Check if an event exists."""
    return _store.exists(event_id)


def list_team_events(team_id: str) -> List[dict]:
    """List all events for a specific team."""
    all_events = list_events()
    return [e for e in all_events if e.get('teamId') == team_id]


def listed_game_ids(event: dict) -> List[str]:
    """The game IDs on an event's list, at most ``MAX_EVENT_GAMES`` of them.
    A list from before there was a limit can be longer: the newest are kept,
    since a game joins at the end. A share link to the event shows those of
    them that are stored and are the event's team's (``routers/shares.py``)."""
    listed = event.get("gameIds")
    if not isinstance(listed, list):
        return []
    return [g for g in listed[-MAX_EVENT_GAMES:] if isinstance(g, str) and g]


def add_game_to_event(event_id: str, game_id: str) -> bool:
    """Add a game ID to an event's gameIds list (idempotent).

    An event that already holds ``MAX_EVENT_GAMES`` games takes no more.
    Whether the game belongs in the event at all (same team) is the caller's
    question: see ``routers/games.py``.

    Only an ID names a game or an event: anything else is added nowhere.

    Returns:
        True if the event lists the game afterwards.
    """
    if not is_valid_id(event_id) or not is_valid_id(game_id):
        return False
    # Serialize so two games syncing into the same event concurrently can't
    # each read the old gameIds and drop one another's addition. Uses the same
    # lock key as update_event (via the store's "event:{id}" convention).
    with entity_lock(f"event:{event_id}"):
        event = get_event(event_id)
        game_ids = event.get('gameIds') or []
        if game_id in game_ids:
            return True
        if len(game_ids) >= MAX_EVENT_GAMES:
            logger.warning(
                "Event %s already holds %d games; game %s was not added",
                event_id, len(game_ids), game_id,
            )
            return False
        event['gameIds'] = list(game_ids) + [game_id]
        save_event(event, event_id)
        return True


def remove_game_from_event(event_id: str, game_id: str) -> bool:
    """Remove a game ID from an event's gameIds list (idempotent).

    The reverse of add_game_to_event, for a deleted game. A missing event, or
    one that doesn't list the game, is left alone.

    Returns:
        True if the event listed the game and was rewritten without it.
    """
    with entity_lock(f"event:{event_id}"):
        if not event_exists(event_id):
            return False
        event = get_event(event_id)
        game_ids = event.get('gameIds', [])
        if game_id not in game_ids:
            return False
        event['gameIds'] = [gid for gid in game_ids if gid != game_id]
        save_event(event, event_id)
        return True
