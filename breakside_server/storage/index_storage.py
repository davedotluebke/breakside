"""
Index storage for efficient cross-entity queries.
Maintains mappings between players, teams, and games.
The index is stored in a single file and can be rebuilt on demand.
"""
import importlib
import json
import logging
from pathlib import Path
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from ._config import config
from .file_utils import atomic_write_json, entity_lock

try:  # Both import modes, as for config (see _config.py).
    is_valid_id = importlib.import_module("validation").is_valid_id
except (ImportError, AttributeError):
    is_valid_id = importlib.import_module("breakside_server.validation").is_valid_id

logger = logging.getLogger(__name__)

INDEX_FILE = config.INDEX_FILE
GAMES_DIR = config.GAMES_DIR
TEAMS_DIR = config.TEAMS_DIR
PLAYERS_DIR = config.PLAYERS_DIR

# Serializes read-modify-write of the cross-entity index file.
_INDEX_LOCK_KEY = "entity-index"


_INDEX_MAPS = ("playerGames", "teamGames", "gameRoster", "playerTeams")


def _load_index() -> dict:
    """Load the index from disk, or return empty structure if not exists.

    A file that does not hold an index (not an object, or one of its four
    maps is not a map) counts as no file: the next reader rebuilds it."""
    if INDEX_FILE.exists():
        try:
            with open(INDEX_FILE, 'r') as f:
                index = json.load(f)
            if isinstance(index, dict) and all(
                    isinstance(index.get(name), dict) for name in _INDEX_MAPS):
                return index
        except (ValueError, OSError, RecursionError):
            pass

    return {
        "lastRebuilt": None,
        "playerGames": {},    # playerId -> [gameId, ...]
        "teamGames": {},      # teamId -> [gameId, ...]
        "gameRoster": {},     # gameId -> [playerId, ...]
        "playerTeams": {},    # playerId -> [teamId, ...]
    }


def _save_index(index: dict) -> None:
    """Save the index to disk atomically."""
    atomic_write_json(INDEX_FILE, index)


def _as_list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _game_player_ids(game_data: dict) -> Set[str]:
    """The player IDs a game document lists, as the index understands them.

    From the roster snapshot where there is one, and from the points: every
    event's ID fields, and every lineup entry that contains a hyphen. That
    last test is a guess (older games hold display names in their lineups, and
    an ID always has a hyphen before its suffix), so a hyphenated display name
    is listed here as if it were an ID. Nothing looks a player up by it, but
    it does mean a name can sit in the index file; see ``reindex_games``.

    A stored game is whatever a client once sent. Only what could be an ID
    is taken (``is_valid_id``), a part of the document that is not in the
    form it should have names nobody, and at most
    ``config.MAX_GAME_PLAYER_IDS`` are kept: the snapshot's first, then the
    points' in the order they come.
    """
    if not isinstance(game_data, dict):
        return set()
    found: Dict[str, None] = {}  # insertion-ordered, so that a cut is repeatable

    snapshot = game_data.get('rosterSnapshot')
    for player in _as_list(snapshot.get('players')) if isinstance(snapshot, dict) else []:
        if isinstance(player, dict) and is_valid_id(player.get('id')):
            found[player['id']] = None

    # From points (fallback for legacy or additional tracking)
    for point in _as_list(game_data.get('points')):
        if not isinstance(point, dict):
            continue
        # point.players might be IDs or names
        for player_ref in _as_list(point.get('players')):
            if isinstance(player_ref, str) and '-' in player_ref and is_valid_id(player_ref):
                # Looks like an ID (has hash suffix)
                found[player_ref] = None

        for possession in _as_list(point.get('possessions')):
            if not isinstance(possession, dict):
                continue
            for event in _as_list(possession.get('events')):
                if not isinstance(event, dict):
                    continue
                for key in ['throwerId', 'receiverId', 'defenderId', 'pullerId']:
                    if is_valid_id(event.get(key)):
                        found[event[key]] = None

    limit = config.MAX_GAME_PLAYER_IDS
    if len(found) > limit:
        logger.warning(
            "A game lists %d player IDs; the index keeps the first %d",
            len(found), limit,
        )
        return set(list(found)[:limit])
    return set(found)


def rebuild_index() -> dict:
    """
    Rebuild the entire index by scanning all entities.
    
    Returns:
        The rebuilt index with stats
    """
    index = {
        "lastRebuilt": datetime.now().isoformat(),
        "playerGames": {},
        "teamGames": {},
        "gameRoster": {},
        "playerTeams": {},
    }
    
    # Build playerTeams from teams
    if TEAMS_DIR.exists():
        for team_file in TEAMS_DIR.glob("*.json"):
            try:
                with open(team_file, 'r') as f:
                    team_data = json.load(f)
                team_id = team_data.get('id', team_file.stem)
                player_ids = roster_ids(team_data)

                for player_id in player_ids:
                    if player_id not in index["playerTeams"]:
                        index["playerTeams"][player_id] = []
                    if team_id not in index["playerTeams"][player_id]:
                        index["playerTeams"][player_id].append(team_id)
            except (json.JSONDecodeError, KeyError, AttributeError, TypeError, OSError):
                # One team file that does not read as a team is no reason to
                # leave every other team out of the index.
                continue
    
    # Build game-related indexes from games
    if GAMES_DIR.exists():
        for game_dir in GAMES_DIR.iterdir():
            if not game_dir.is_dir():
                continue
            
            current_file = game_dir / "current.json"
            if not current_file.exists():
                continue
            
            try:
                with open(current_file, 'r') as f:
                    game_data = json.load(f)
                if not isinstance(game_data, dict):
                    # Not a game: one such file is no reason to leave every
                    # other game out of the index.
                    continue

                game_id = game_dir.name
                team_id = game_data.get('teamId')

                # Add to teamGames
                if is_valid_id(team_id):
                    if team_id not in index["teamGames"]:
                        index["teamGames"][team_id] = []
                    if game_id not in index["teamGames"][team_id]:
                        index["teamGames"][team_id].append(game_id)
                
                # Extract player IDs from rosterSnapshot or points
                player_ids = _game_player_ids(game_data)

                # Store gameRoster
                index["gameRoster"][game_id] = list(player_ids)
                
                # Update playerGames
                for player_id in player_ids:
                    if player_id not in index["playerGames"]:
                        index["playerGames"][player_id] = []
                    if game_id not in index["playerGames"][player_id]:
                        index["playerGames"][player_id].append(game_id)

            except (ValueError, KeyError, OSError, RecursionError):
                continue
    
    _save_index(index)
    return index


def get_index() -> dict:
    """
    Get the current index, rebuilding if necessary.
    
    Returns:
        The index dictionary
    """
    index = _load_index()
    if index.get("lastRebuilt") is None:
        index = rebuild_index()
    return index


def get_index_status() -> dict:
    """
    Get status information about the index.
    
    Returns:
        Dictionary with index stats
    """
    index = _load_index()
    return {
        "lastRebuilt": index.get("lastRebuilt"),
        "playerCount": len(index.get("playerGames", {})),
        "teamCount": len(index.get("teamGames", {})),
        "gameCount": len(index.get("gameRoster", {})),
        "indexExists": INDEX_FILE.exists(),
    }


def get_player_games(player_id: str) -> List[str]:
    """
    Get all game IDs for a player.
    
    Args:
        player_id: The player's ID
        
    Returns:
        List of game IDs
    """
    index = get_index()
    return index.get("playerGames", {}).get(player_id, [])


def get_team_games(team_id: str) -> List[str]:
    """
    Get all game IDs for a team.
    
    Args:
        team_id: The team's ID
        
    Returns:
        List of game IDs
    """
    index = get_index()
    return index.get("teamGames", {}).get(team_id, [])


def get_game_players(game_id: str) -> List[str]:
    """
    Get all player IDs for a game.
    
    Args:
        game_id: The game's ID
        
    Returns:
        List of player IDs
    """
    index = get_index()
    return index.get("gameRoster", {}).get(game_id, [])


def get_player_teams(player_id: str) -> List[str]:
    """
    Get all team IDs for a player.
    
    Args:
        player_id: The player's ID
        
    Returns:
        List of team IDs
    """
    index = get_index()
    return index.get("playerTeams", {}).get(player_id, [])


def update_index_for_game(game_id: str, game_data: dict) -> None:
    """
    Update the index for a specific game (incremental update).
    
    Args:
        game_id: The game's ID
        game_data: The game data
    """
    with entity_lock(_INDEX_LOCK_KEY):
        index = _load_index()
        if index.get("lastRebuilt") is None:
            # No index yet, do full rebuild
            rebuild_index()
            return

        team_id = game_data.get('teamId') if isinstance(game_data, dict) else None

        # Update teamGames
        if is_valid_id(team_id):
            if team_id not in index["teamGames"]:
                index["teamGames"][team_id] = []
            if game_id not in index["teamGames"][team_id]:
                index["teamGames"][team_id].append(game_id)

        # Extract player IDs
        player_ids = _game_player_ids(game_data)

        # Update gameRoster
        index["gameRoster"][game_id] = list(player_ids)

        # Update playerGames
        for player_id in player_ids:
            if player_id not in index["playerGames"]:
                index["playerGames"][player_id] = []
            if game_id not in index["playerGames"][player_id]:
                index["playerGames"][player_id].append(game_id)

        _save_index(index)


# Beside its roster a team file keeps the players the roster used to list
# (storage/team_storage.py). Named here because this module reads team files
# without going through that one, which imports this.
FORMER_ROSTER_FIELD = "formerPlayerIds"


def id_list(value: Any) -> List[str]:
    """``value`` as a list of ID strings. Anything else in it is left out,
    and anything that is not a list is no list at all.

    A team file is stored much as it was sent, and files from before the
    server checked the roster's shape may hold anything there. A roster that
    is a string must not be searched as text, nor one that is an object be
    read by its keys; an entry that is a list or an object cannot be looked
    up. Such a roster names nobody.
    """
    if not isinstance(value, list):
        return []
    return [entry for entry in value if isinstance(entry, str) and entry]


def roster_ids(team_data: Any) -> List[str]:
    """The player IDs on a team document's roster (see ``id_list``)."""
    if not isinstance(team_data, dict):
        return []
    return id_list(team_data.get('playerIds'))


def scan_teams_for_player(player_id: str) -> Tuple[List[str], List[str]]:
    """Which stored teams have ``player_id`` on the roster, and which only
    remember having had them: ``(listing, remembering)``. Read from disk.

    Source of truth, bypassing the index entirely. O(number of teams).
    """
    listing: List[str] = []
    remembering: List[str] = []
    if not TEAMS_DIR.exists():
        return listing, remembering

    for team_file in sorted(TEAMS_DIR.glob("*.json")):
        try:
            with open(team_file, 'r') as f:
                team_data = json.load(f)
        except (json.JSONDecodeError, OSError):
            continue
        if not isinstance(team_data, dict):
            continue
        team_id = team_data.get('id')
        if not isinstance(team_id, str) or not team_id:
            team_id = team_file.stem
        if player_id in roster_ids(team_data):
            listing.append(team_id)
        elif player_id in id_list(team_data.get(FORMER_ROSTER_FIELD)):
            remembering.append(team_id)

    return listing, remembering


def _scan_rosters_for_player(player_id: str) -> List[str]:
    """Team IDs whose stored roster contains ``player_id``, read from disk."""
    return scan_teams_for_player(player_id)[0]


def get_teams_listing_player(player_id: str) -> List[str]:
    """Team IDs whose stored roster lists ``player_id``, read from disk.

    The rosters are the authority and the index is a cache of them. Use this
    where the answer decides something that cannot be taken back, and the
    index (``get_player_teams``) where it is only displayed.
    """
    return _scan_rosters_for_player(player_id)


def get_player_teams_verified(player_id: str) -> List[str]:
    """A player's team IDs, confirming an empty index answer against disk.

    Use this for AUTHORIZATION; ``get_player_teams`` is fine for display.

    ``playerTeams`` is a cache, and a miss is not evidence that a player is
    unrostered. The callers in ``auth/dependencies.py`` treat "no teams" as
    "orphaned player, any Coach may read/edit/delete it", so a stale miss
    fails OPEN. That is not hypothetical: an August 2026 audit of production
    found the index had not been rebuilt in eight months, leaving 298 of 316
    player records — 206 of them on live rosters — reachable by any account
    that created a throwaway team.

    Only a miss pays for the disk scan, so the hot path is unchanged.
    """
    teams = get_player_teams(player_id)
    if teams:
        return teams
    return _scan_rosters_for_player(player_id)


def link_player_to_team(player_id: str, team_id: str) -> None:
    """Record that ``player_id`` belongs to ``team_id``, immediately.

    Player creation and the team sync that adds them to a roster are two
    separate requests. Between them the player exists with no team, and the
    authorization layer reads "no team" as "orphan". Calling this at creation
    closes that window, so a player is never teamless even briefly.

    The next ``update_index_for_team`` reconciles the roster authoritatively,
    so a link written here is corrected if the team sync disagrees.
    """
    with entity_lock(_INDEX_LOCK_KEY):
        index = _load_index()
        if index.get("lastRebuilt") is None:
            rebuild_index()
            index = _load_index()
        teams = index.setdefault("playerTeams", {}).setdefault(player_id, [])
        if team_id not in teams:
            teams.append(team_id)
            _save_index(index)


def set_player_teams(player_id: str, team_ids: List[str]) -> None:
    """Make the index say exactly which teams ``player_id`` belongs to.

    For the moment a player record is created: whatever the index held under
    that ID before (a row left by an earlier record of the same ID, or by a
    roster since rewritten) is replaced by what the rosters say now.
    """
    with entity_lock(_INDEX_LOCK_KEY):
        index = _load_index()
        if index.get("lastRebuilt") is None:
            rebuild_index()
            index = _load_index()
        player_teams = index.setdefault("playerTeams", {})
        wanted = list(dict.fromkeys(team_ids))
        if wanted:
            if player_teams.get(player_id) == wanted:
                return
            player_teams[player_id] = wanted
        elif player_teams.pop(player_id, None) is None:
            return
        _save_index(index)


def replace_player_in_index(player_id: str, tombstone_id: str, *,
                            game_ids: Optional[Iterable[str]] = None,
                            team_ids: Optional[Iterable[str]] = None) -> bool:
    """Swap an erased player's index rows for their tombstone's.

    Called by ``storage.erasure`` after the game documents have been scrubbed,
    and shaped so the index matches what ``rebuild_index`` would now produce:

    - ``gameRoster`` buckets: the tombstone now appears in those games'
      documents, so it takes the player's place rather than vanishing.
    - ``playerGames``: the player's row is renamed to the tombstone's.
    - ``playerTeams``: dropped outright. Erasure removes the player from every
      roster and leaves no tombstone there, so a rebuild would produce no row.

    With ``game_ids`` and ``team_ids`` given, the erasure reached only those
    games and those teams' rosters (a player with no record is erased from
    the caller's own teams and no further), and only their rows change: the
    player keeps the rows for the games and teams that still hold them.

    Idempotent: a second call finds nothing and writes nothing.

    Returns:
        True if the index changed.
    """
    whole = game_ids is None and team_ids is None
    games = None if whole else set(game_ids or [])
    teams = None if whole else set(team_ids or [])

    with entity_lock(_INDEX_LOCK_KEY):
        index = _load_index()
        changed = False

        game_roster = index.setdefault("gameRoster", {})
        for game_id, player_ids in game_roster.items():
            if games is not None and game_id not in games:
                continue
            if player_id in player_ids:
                game_roster[game_id] = [
                    tombstone_id if pid == player_id else pid for pid in player_ids
                ]
                changed = True

        player_games = index.setdefault("playerGames", {})
        if player_id in player_games:
            listed = player_games[player_id]
            moved = [g for g in listed if games is None or g in games]
            if moved:
                existing = player_games.setdefault(tombstone_id, [])
                for game_id in moved:
                    if game_id not in existing:
                        existing.append(game_id)
            left = [g for g in listed if g not in moved]
            if left:
                if left != listed:
                    player_games[player_id] = left
                    changed = True
            else:
                del player_games[player_id]
                changed = True

        player_teams = index.setdefault("playerTeams", {})
        if player_id in player_teams:
            if teams is None:
                del player_teams[player_id]
                changed = True
            else:
                left = [t for t in player_teams[player_id] if t not in teams]
                if left != player_teams[player_id]:
                    if left:
                        player_teams[player_id] = left
                    else:
                        del player_teams[player_id]
                    changed = True

        if changed:
            _save_index(index)
        return changed


def reindex_games(game_ids: Iterable[str]) -> bool:
    """Make these games' index rows match their stored documents again.

    For a caller that has just rewritten those documents in place, which is
    what an erasure does. ``replace_player_in_index`` moves the erased ID's
    rows; this drops whatever else the games no longer list. A lineup entry
    with a hyphen in it is indexed as an ID (``_game_player_ids``), so an
    erased player's hyphenated display name can be in this file under no ID
    the erasure could have named in advance.

    ``update_index_for_game`` only ever adds a game to a player's row, which
    is right for a sync (a player once in a game stays findable while later
    edits arrive) and wrong here.

    A game whose current file is missing or unreadable keeps its rows.
    Returns True if the index changed.
    """
    wanted = [g for g in game_ids if isinstance(g, str)]
    if not wanted:
        return False

    with entity_lock(_INDEX_LOCK_KEY):
        index = _load_index()
        if index.get("lastRebuilt") is None:
            # No index yet: the next reader builds it from the documents.
            return False

        game_roster = index.setdefault("gameRoster", {})
        player_games = index.setdefault("playerGames", {})
        changed = False

        for game_id in wanted:
            try:
                with open(GAMES_DIR / game_id / "current.json", 'r') as f:
                    game_data = json.load(f)
            except (OSError, ValueError):
                continue
            if not isinstance(game_data, dict):
                continue

            listed = _game_player_ids(game_data)
            if set(game_roster.get(game_id) or []) != listed or game_id not in game_roster:
                game_roster[game_id] = list(listed)
                changed = True

            for other_id in list(player_games):
                games = player_games[other_id]
                if game_id in games and other_id not in listed:
                    games = [g for g in games if g != game_id]
                    if games:
                        player_games[other_id] = games
                    else:
                        del player_games[other_id]
                    changed = True
            for listed_id in listed:
                games = player_games.setdefault(listed_id, [])
                if game_id not in games:
                    games.append(game_id)
                    changed = True

        if changed:
            _save_index(index)
        return changed


def remove_game_from_index(game_id: str) -> bool:
    """Take a deleted game out of the index: its ``gameRoster`` row, and its
    place on its team's ``teamGames`` list and on each player's
    ``playerGames`` list. A list left empty goes with it, as a rebuild would
    write none. ``playerTeams`` is about rosters and is left as it is.

    Called by ``game_storage.delete_game``, so that the lists made from
    these buckets stop naming the game, and the row that says who played in
    it does not stay on the server after the game is gone.

    Idempotent. Returns True if the index changed.
    """
    with entity_lock(_INDEX_LOCK_KEY):
        index = _load_index()
        if index.get("lastRebuilt") is None:
            # No index yet: the next reader builds it from the documents,
            # and this game is no longer one of them.
            return False

        changed = False
        game_roster = index.setdefault("gameRoster", {})
        if game_id in game_roster:
            del game_roster[game_id]
            changed = True

        for bucket in ("teamGames", "playerGames"):
            rows = index.setdefault(bucket, {})
            for key, games in list(rows.items()):
                if not isinstance(games, list) or game_id not in games:
                    continue
                kept = [g for g in games if g != game_id]
                if kept:
                    rows[key] = kept
                else:
                    del rows[key]
                changed = True

        if changed:
            _save_index(index)
        return changed


def remove_team_from_index(team_id: str, game_ids: List[str]) -> bool:
    """Drop an erased team and its games from every index bucket.

    ``game_ids`` are the games deleted with the team; their ``gameRoster`` rows
    and their appearances in ``playerGames`` go too, and so do those of every
    game the index itself lists under the team: an erase that stopped partway
    and is asked for again no longer finds the games it deleted the first
    time, and their rows are still here. Players themselves are not removed
    — one may still be on another team — they simply lose this team and these
    games.

    Idempotent. Returns True if the index changed.
    """
    doomed = set(game_ids)
    with entity_lock(_INDEX_LOCK_KEY):
        index = _load_index()
        changed = False

        listed = index.setdefault("teamGames", {}).pop(team_id, None)
        if listed is not None:
            changed = True
            doomed.update(g for g in id_list(listed))

        game_roster = index.setdefault("gameRoster", {})
        for game_id in list(game_roster):
            if game_id in doomed:
                del game_roster[game_id]
                changed = True

        player_games = index.setdefault("playerGames", {})
        for player_id, games in list(player_games.items()):
            kept = [g for g in games if g not in doomed]
            if len(kept) != len(games):
                changed = True
                if kept:
                    player_games[player_id] = kept
                else:
                    del player_games[player_id]

        player_teams = index.setdefault("playerTeams", {})
        for player_id, teams in list(player_teams.items()):
            if team_id in teams:
                teams.remove(team_id)
                changed = True
            if not teams:
                del player_teams[player_id]

        if changed:
            _save_index(index)
        return changed


def update_index_for_team(team_id: str, team_data: dict) -> None:
    """
    Update the index for a specific team (incremental update).

    Reconciles ``playerTeams`` in BOTH directions: players on the roster gain
    the link, and players no longer on it lose it. An add-only update would
    leave a removed player still indexed against this team, which the
    authorization layer reads as continued Coach access to that player.

    Args:
        team_id: The team's ID
        team_data: The team data
    """
    with entity_lock(_INDEX_LOCK_KEY):
        index = _load_index()
        if index.get("lastRebuilt") is None:
            rebuild_index()
            return

        player_ids = set(roster_ids(team_data))
        player_teams = index.setdefault("playerTeams", {})

        # Link every player currently on the roster.
        for player_id in player_ids:
            teams = player_teams.setdefault(player_id, [])
            if team_id not in teams:
                teams.append(team_id)

        # Unlink players dropped from this roster since the last write.
        for player_id, teams in list(player_teams.items()):
            if player_id in player_ids:
                continue
            if team_id in teams:
                teams.remove(team_id)
            if not teams:
                del player_teams[player_id]

        _save_index(index)

