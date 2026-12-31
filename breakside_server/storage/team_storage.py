"""
Team storage using JSON files.
Each team is stored as a separate JSON file: data/teams/{team_id}.json

CRUD mechanics live in the shared JsonEntityStore; this module binds it to
TEAMS_DIR and keeps the long-standing public function API.
"""
from typing import Iterable, List, Optional

from ._config import config
from .entity_store import JsonEntityStore
from .file_utils import atomic_write_json, entity_lock
from .id_utils import generate_entity_id
from .index_storage import FORMER_ROSTER_FIELD, id_list, roster_ids, update_index_for_team
from .player_storage import get_player

TEAMS_DIR = config.TEAMS_DIR

# The players a team's roster used to list, latest last. Kept by the server
# beside the roster and never taken from a request: it is how a coach who did
# not create a player can put them back after a write from another device
# left them off (auth.admit_roster_entries). It is not part of the team as
# the API returns it.
FORMER_FIELD = FORMER_ROSTER_FIELD
MAX_FORMER_PLAYERS = 500


def _team_defaults(team_data: dict) -> None:
    # A roster is a list of player IDs, whatever was handed in.
    team_data['playerIds'] = roster_ids(team_data)


# dir_getter re-reads the module global so tests can patch TEAMS_DIR.
_store = JsonEntityStore(
    kind="Team",
    dir_getter=lambda: TEAMS_DIR,
    sort_key=lambda t: t.get('name', '').lower(),
    strip_fields=('_localOnly',),
    # An update keeps the stored value of this field and ignores the caller's.
    server_fields=(FORMER_FIELD,),
    apply_defaults=_team_defaults,
)


def team_lock(team_id: str):
    """The lock an update of this team's file holds from its read to its
    write. For anything else that reads the file and writes it back."""
    return entity_lock(f"{_store.key}:{team_id}")


def generate_team_id(name: str) -> str:
    """
    Generate a short, human-readable team ID.
    Format: {sanitized-name}-{4-char-hash}
    Example: "Sample-Team-b2c4", "Thunder-a1f3"
    """
    return generate_entity_id(name, "team")


def save_team(team_data: dict, team_id: Optional[str] = None) -> str:
    """
    Save a team. If no ID provided, generates one from the name.

    Args:
        team_data: Team data dictionary (must include 'name')
        team_id: Optional existing team ID (for updates)

    Returns:
        The team ID
    """
    # A team that is being created has had no players before these.
    team_data.pop(FORMER_FIELD, None)
    saved_id = _store.save(team_data, team_id)
    # Keep playerTeams current on every roster write, mirroring how
    # game_storage calls update_index_for_game. Without this the index only
    # moves on an admin rebuild, and authorization reads a stale cache.
    update_index_for_team(saved_id, team_data)
    return saved_id


def get_team(team_id: str) -> dict:
    """
    Get a team by ID.

    Raises:
        FileNotFoundError: If team doesn't exist
    """
    team = _store.get(team_id)
    if isinstance(team, dict):
        team.pop(FORMER_FIELD, None)
    return team


def get_team_mtime_ns(team_id: str) -> Optional[int]:
    """Change stamp for a team: its file's mtime in ns, or None if missing.

    A coach in a game gets it with every ping, and learns from it that
    another coach has added a player to the team.
    """
    try:
        return _store._file(team_id).stat().st_mtime_ns
    except (FileNotFoundError, ValueError):
        return None


def list_teams() -> List[dict]:
    """List all teams with their data, sorted by name."""
    teams = _store.list()
    for team in teams:
        if isinstance(team, dict):
            team.pop(FORMER_FIELD, None)
    return teams


def former_player_ids(team_id: str) -> List[str]:
    """The players ``team_id``'s roster used to list and no longer does,
    latest last. Empty when there is no such team."""
    try:
        team = _store.get(team_id)
    except (FileNotFoundError, ValueError):
        return []
    if not isinstance(team, dict):
        return []
    return id_list(team.get(FORMER_FIELD))


def set_former_player_ids(team_id: str, player_ids: Iterable[str]) -> bool:
    """Replace what ``team_id`` remembers of its earlier roster. Only the
    latest ``MAX_FORMER_PLAYERS`` are kept. The rest of the team document is
    left as it is, its ``updatedAt`` included: this is the server's own note,
    not a change to the team. Returns True if the file was written."""
    wanted = list(dict.fromkeys(id_list(list(player_ids))))[-MAX_FORMER_PLAYERS:]
    with entity_lock(f"{_store.key}:{team_id}"):
        try:
            team = _store.get(team_id)
        except (FileNotFoundError, ValueError):
            return False
        if not isinstance(team, dict):
            return False
        if id_list(team.get(FORMER_FIELD)) == wanted and (wanted or FORMER_FIELD not in team):
            return False
        if wanted:
            team[FORMER_FIELD] = wanted
        else:
            team.pop(FORMER_FIELD, None)
        atomic_write_json(_store._file(team_id), team)
        return True


def forget_former_player(team_id: str, player_id: str) -> bool:
    """Take ``player_id`` out of what ``team_id`` remembers of its earlier
    roster. Returns True if it was there."""
    remembered = former_player_ids(team_id)
    if player_id not in remembered:
        return False
    return set_former_player_ids(team_id, [p for p in remembered if p != player_id])


def update_team(team_id: str, team_data: dict) -> str:
    """
    Update an existing team (preserves createdAt).

    Raises:
        FileNotFoundError: If team doesn't exist
    """
    result = _store.update(team_id, team_data)
    update_index_for_team(team_id, team_data)
    return result


def remove_player_from_roster(team_id: str, player_id: str) -> bool:
    """Take ``player_id`` off the stored roster of ``team_id``.

    The rest of the team document is left as it is. Returns True if the
    roster listed the player.
    """
    if not team_exists(team_id):
        return False
    team = get_team(team_id)
    roster = roster_ids(team)
    kept = [entry for entry in roster if entry != player_id]
    if len(kept) == len(roster):
        return False
    team['playerIds'] = kept
    update_team(team_id, team)
    return True


def delete_team(team_id: str) -> bool:
    """Delete a team. Returns True if deleted, False if didn't exist."""
    return _store.delete(team_id)


def team_exists(team_id: str) -> bool:
    """Check if a team exists."""
    return _store.exists(team_id)


def get_team_players(team_id: str) -> List[dict]:
    """
    Get all players for a team (resolved from playerIds).

    Args:
        team_id: The team's unique ID

    Returns:
        List of player data dictionaries

    Raises:
        FileNotFoundError: If team doesn't exist
    """
    team = get_team(team_id)
    player_ids = roster_ids(team)

    players = []
    for player_id in player_ids:
        try:
            player = get_player(player_id)
        except (FileNotFoundError, ValueError):
            # Player was deleted, or the entry is not something a player
            # could be stored under (a roster from before entries were
            # checked): skip
            continue
        if isinstance(player, dict):
            players.append(player)

    return players
