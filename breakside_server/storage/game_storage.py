"""
Game storage using JSON files with versioning support.
"""
import json
import logging
import math
import os
import subprocess
import threading
from pathlib import Path
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
import shutil

from . import share_storage, tombstones
from ._config import config
from .file_utils import atomic_write_json
from .game_conflict import play_token, resolve_divergence
from .index_storage import is_valid_id, remove_game_from_index, update_index_for_game

logger = logging.getLogger(__name__)

GAMES_DIR = config.GAMES_DIR
ENABLE_GIT_VERSIONING = config.ENABLE_GIT_VERSIONING

# Cap retained version backups per game to bound disk growth. The most recent
# MAX_VERSIONS are always kept; older ones are thinned to one-per-day so some
# history survives without unbounded accumulation (a live game synced every
# few seconds for hours otherwise produces thousands of full-state copies).
MAX_VERSIONS = int(os.getenv("BREAKSIDE_MAX_VERSIONS", "200"))

# Conflict backups (storage/game_conflict.py) are kept apart from the version
# pruning above, but not without limit: real conflicts are a handful a game,
# and an uncapped folder would let any coach account fill the disk with
# crafted divergent syncs. The oldest beyond this many are deleted.
MAX_CONFLICT_BACKUPS = int(os.getenv("BREAKSIDE_MAX_CONFLICT_BACKUPS", "100"))


# Serializes the read-merge-write of current.json so two coaches syncing at
# the same instant can't interleave and lose each other's edits. It is the
# same lock a team ID is closed under (storage/tombstones.py, "A team ID that
# takes no writes"), so a save and the closing of its team never overlap: the
# save is over before the ID is closed, or it is refused.
_SAVE_LOCK = tombstones.write_gate()


def _safe_game_dir(game_id: str) -> Path:
    """Resolve a game's directory and confirm it stays under GAMES_DIR.

    Defense-in-depth against path traversal: the API layer validates IDs
    (``validation.is_valid_id``), but this storage helper independently
    rejects any ``game_id`` that is not an ID or would escape GAMES_DIR, so
    a missed validation upstream still can't read/write outside the games
    tree, or make a folder there under a name no game can have. Raises
    FileNotFoundError (treated as "not found").
    """
    if not is_valid_id(game_id):
        raise FileNotFoundError("Invalid game id")
    base = GAMES_DIR.resolve()
    candidate = (base / game_id).resolve()
    if base != candidate and base not in candidate.parents:
        raise FileNotFoundError("Invalid game id")
    return candidate

# odOnDeckLine is the side-agnostic "On Deck" line (point-after-next); it
# merges with the same per-axis last-writer-wins rule as the O/D/OD lines.
_LINE_KEYS = ("oLine", "dLine", "odLine", "odOnDeckLine")


def _ts(value) -> float:
    """Coerce a modification marker into a comparable number.

    Handles both ISO-8601 strings (the line *ModifiedAt fields) and epoch
    milliseconds (lineupReadyAt). Missing/invalid markers sort oldest.
    """
    if value is None:
        return 0.0
    try:
        if isinstance(value, (int, float)):
            number = float(value)
            return number if math.isfinite(number) else 0.0
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (ValueError, OverflowError):
        # Not a time, or a number no clock holds.
        return 0.0


def merge_pending_next_line(existing: Optional[dict], incoming: Optional[dict]) -> Optional[dict]:
    """Merge two pendingNextLine dicts, last-writer-wins per field by timestamp.

    Each of the O / D / O-D lines carries its own *ModifiedAt, so an edit to
    one line type never clobbers a newer edit to another — and a stale writer
    (e.g. the Active Coach re-syncing mid-point with their old line copy) can't
    roll back a newer selection from the Line Coach. Mirrors the client-side
    read merge in store/sync.js so both directions agree.
    """
    if not existing:
        return incoming
    if not incoming:
        return existing

    merged = dict(existing)
    for line_key in _LINE_KEYS:
        mod_key = line_key.replace("Line", "LineModifiedAt")
        if _ts(incoming.get(mod_key)) > _ts(existing.get(mod_key)):
            merged[line_key] = incoming.get(line_key, [])
            merged[mod_key] = incoming.get(mod_key)

    # "Lineup Ready" signal: Line Coach writes, Active Coach reads.
    # Fire-and-forget ping — AC's polling shows a toast when lineupReadyAt
    # advances; no persistent latch beyond that.
    if _ts(incoming.get("lineupReadyAt")) > _ts(existing.get("lineupReadyAt")):
        merged["lineupReadyAt"] = incoming.get("lineupReadyAt")
        merged["lineupReadyBy"] = incoming.get("lineupReadyBy")

    # LC-viewing signal: only the Line Coach writes lineCoachViewing /
    # lineCoachViewingAt (client gates on isLineCoach). The Active Coach
    # reads it to render the "Line Coach: viewing the X line" sub-header.
    # Independent last-writer-wins on lineCoachViewingAt.
    if _ts(incoming.get("lineCoachViewingAt")) > _ts(existing.get("lineCoachViewingAt")):
        merged["lineCoachViewing"] = incoming.get("lineCoachViewing")
        merged["lineCoachViewingAt"] = incoming.get("lineCoachViewingAt")

    # Combined/Separate planning mode: either coach may flip it. Same
    # timestamped last-writer-wins as the groups above — without this, a
    # coach re-syncing full game state with an older copy would silently
    # revert the other coach's newer mode flip.
    if _ts(incoming.get("useSeparateLinesAt")) > _ts(existing.get("useSeparateLinesAt")):
        merged["useSeparateLines"] = bool(incoming.get("useSeparateLines"))
        merged["useSeparateLinesAt"] = incoming.get("useSeparateLinesAt")

    # activeType is local UI state; honor the most recent writer's value if set.
    if "activeType" in incoming:
        merged["activeType"] = incoming["activeType"]

    return merged


# ── squad definition of an intrasquad scrimmage half ──────────────────────
#
# A scrimmage half's squad is its rosterSnapshot, and the snapshot's
# `capturedAt` is the squad's version: every squad edit rewrites the whole
# snapshot with a fresh stamp (client: store/scrimmage.js). The squad names
# (`team` / `opponent`) and the label (`scrimmageName`) are edited the same
# way and travel with the snapshot, so one stamp versions all four.
#
# Squad edits arrive by PATCH (update_squad_definition below), usually from a
# coach who is NOT in this game. The coach who is — the Active Coach — keeps
# syncing the whole game, with the snapshot their phone held when they last
# pulled; without a rule that copy would revert the edit on the next sync.
# So the merge keeps the newer squad definition whoever wrote it. A real game
# rewrites its snapshot only to add players — the event roster edited from
# the in-game menu (client: teams/eventRoster.js, store/models.js
# mergeRosterSnapshot), stamped fresh when it grew — so the same rule keeps
# that addition whoever syncs next; otherwise the stamps are equal and the
# writer's own copy stands, exactly as before.
_SQUAD_NAME_KEYS = ("team", "opponent", "scrimmageName")


def _squad_stamp(game: Optional[dict]) -> Optional[float]:
    """The rosterSnapshot's capturedAt as a comparable number; None when the
    game has no stamped snapshot (nothing to compare)."""
    snapshot = game.get("rosterSnapshot") if isinstance(game, dict) else None
    if not isinstance(snapshot, dict) or snapshot.get("capturedAt") is None:
        return None
    stamp = _ts(snapshot.get("capturedAt"))
    return stamp if stamp > 0 else None


def _adopt_newer_squad(final_data: dict, other: Optional[dict]) -> bool:
    """Replace final_data's squad definition with `other`'s when that one is
    strictly newer by capturedAt.

    `final_data` holds whichever side the merge defaults to (the writer's
    body for an authoritative writer, the server's copy otherwise); `other`
    is the opposite side. The names ride along only on a scrimmage half:
    a real game's team and opponent are not the snapshot's business.
    Returns whether anything was adopted.
    """
    if not isinstance(other, dict):
        return False
    theirs = _squad_stamp(other)
    ours = _squad_stamp(final_data)
    if theirs is None or ours is None or theirs <= ours:
        return False
    final_data["rosterSnapshot"] = other["rosterSnapshot"]
    if other.get("scrimmageId") or final_data.get("scrimmageId"):
        for key in _SQUAD_NAME_KEYS:
            if key in other:
                final_data[key] = other[key]
    return True


def _size(path: Path) -> int:
    """A file's size in bytes; 0 when there is none."""
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _unlink(path: Path) -> int:
    """Delete a file and return the bytes that freed."""
    size = _size(path)
    path.unlink()
    return size


def room_for_versions() -> bool:
    """Whether the disk has the free space that versions have to leave
    (``config.KEEP_FREE_DISK_BYTES``).

    A version of a game that is saved again in a moment is an extra; the game
    itself is not, nor is the losing copy of a conflict, which is nowhere
    else. The room that is left is for those.
    """
    keep = config.KEEP_FREE_DISK_BYTES
    if keep <= 0:
        return True
    try:
        return shutil.disk_usage(GAMES_DIR).free >= keep
    except OSError:
        return True                     # not known: writing it will tell


class NoVersionKept(Exception):
    """What a restore would replace is in no version of the game, and could
    not be stored as one. Nothing was changed."""


def _keep_replaced(versions_dir: Path, current_file: Path, existing: dict,
                   room: bool) -> int:
    """See to it that a version holds the stored game when a restore has
    replaced it, and return the bytes that took.

    The newest does, to the byte, unless the game was saved while no version
    could be written, or was changed in place since (its phase, a squad, its
    end). With ``room`` the restore writes a version of its own and older ones
    are pruned after it, so only the newest counts. Without, it does neither,
    and any version will do.

    Raises:
        NoVersionKept: None does, and none could be stored.
    """
    try:
        stored = current_file.read_bytes()
        versions = sorted(versions_dir.glob("*.json"), reverse=True)
        for version in versions[:1] if room else versions:
            if _size(version) == len(stored) and version.read_bytes() == stored:
                return 0
        if not room:
            raise NoVersionKept("the disk is nearly full")
        kept = versions_dir / f"{_unique_version_file(versions_dir)}.json"
        atomic_write_json(kept, existing)
        return _size(kept)
    except OSError as failure:
        raise NoVersionKept(str(failure)) from failure


def _iso_ms(timestamp: float) -> str:
    """Epoch seconds → the ISO form the client writes (`Date.toISOString()`)."""
    stamp = datetime.fromtimestamp(timestamp, tz=timezone.utc)
    return stamp.strftime("%Y-%m-%dT%H:%M:%S.") + f"{stamp.microsecond // 1000:03d}Z"


def _adopt_game_end(final_data: dict, other: Optional[dict]) -> bool:
    """An end, once recorded, sticks: when `other` carries a gameEndTimestamp
    and `final_data` has none, copy it over.

    Nothing in the app reopens an ended game, so a sync without the stamp
    is a copy that never saw the end, not a decision to undo it. Two cases
    depend on this. A scrimmage ended from the team card (end_game) lands
    while the tracking coach's phone may still have a full sync in flight
    with its pre-end copy; and a Line Coach's own End Game reaches the server
    in a sync the merge otherwise ignores (non-authoritative writer).
    Returns whether anything was adopted.
    """
    if not isinstance(other, dict) or not other.get("gameEndTimestamp"):
        return False
    if final_data.get("gameEndTimestamp"):
        return False
    final_data["gameEndTimestamp"] = other["gameEndTimestamp"]
    return True


def save_game_version(game_id: str, game_data: dict,
                      authoritative_game_data: bool = True,
                      merge_pending_lines: bool = True,
                      base_play: Optional[str] = None,
                      outcome: Optional[dict] = None,
                      guard: Optional[Callable[[dict, Optional[dict]], None]] = None) -> str:
    """
    Save game with versioning.

    Creates a timestamped version file and updates current.json.
    Optionally commits to git if git versioning is enabled.
    A game stored under an ID that no stored game has starts with no share
    link (_take_leftover_links).

    Incoming state is merged against the existing current.json so that
    concurrent coaches don't clobber each other:
      - pendingNextLine is merged per-field by timestamp (see
        merge_pending_next_line) — a stale line copy never reverts a newer one.
      - The squad definition (rosterSnapshot, versioned by its capturedAt,
        plus the squad names on a scrimmage half) keeps the newer side, so a
        squad edit patched in by another coach survives the Active Coach's
        next full sync (see _adopt_newer_squad).
      - A gameEndTimestamp held by either side is kept (see _adopt_game_end):
        an end recorded from the team card, or by a Line Coach, survives the
        Active Coach's next sync of a copy that predates it.
      - When authoritative_game_data is False, the caller is a writer who does
        NOT own the game's play data (e.g. a Line Coach syncing while another
        coach holds the Active Coach role). Their points/scores/events are
        ignored and the server's existing game data is preserved; only their
        merged line selections (a newer squad definition, and an end stamp)
        are applied.
      - merge_pending_lines=False disables ALL merging: game_data is written
        verbatim as the new current state. Used by version restore, which must
        be a faithful rollback — a pendingNextLine newer than the snapshot
        being restored must not survive the restore. What it replaces is
        stored as a version first when no version holds it (_keep_replaced).
      - base_play, from an authoritative writer, is the play token its copy
        grew from (storage/game_conflict.py). When it is not the stored
        play's token and the play differs, the two copies diverged: the one
        with the most recent recorded play is kept (the stored one is then
        kept the way a non-authoritative sync keeps it, lines and squads
        still merged in), and a loser with play of its own is written to
        ``conflicts/``, which version pruning leaves alone (capped at the
        newest MAX_CONFLICT_BACKUPS).

    Args:
        game_id: Unique game identifier
        game_data: Complete game data dictionary
        authoritative_game_data: Whether this writer owns the play data
        merge_pending_lines: Merge pendingNextLine against current state
            (False = write game_data verbatim; implies authoritative)
        base_play: The writer's base play token (None: an old client; no
            divergence check)
        guard: Called as ``guard(game_data, existing)`` with the save lock
            held, after the stored copy is read and before anything is
            derived from either or written. What a caller decided before it
            got here (may this user write to this team; who has been erased)
            can have changed by now, and this is where it asks again: the
            guard may change either document in place, or raise, and then
            nothing is written. ``existing`` is None for a new game.
        outcome: If given, filled in place with what the save did:
            ``play`` (the stored play token, set only when the writer's
            play was stored, so a client may adopt it as its base),
            ``kept`` ('incoming' | 'server', set only on a divergence),
            ``conflict`` (the conflict record, set only when play was lost
            from the kept copy's point of view and backed up) and ``grew``
            (the bytes the save added to the game's folder, less what its
            pruning removed; never below 0)

    Returns:
        Path to the version file that was created. Best-effort: if the
        backup write failed (unwritable versions dir), the path's file does
        not exist but the save of current.json still succeeded — see
        _write_game_version.

    Raises:
        tombstones.TeamClosed: The game's team has been erased, or is being
            deleted. Nothing is written, not even the game's directory.
        NoVersionKept: With merge_pending_lines=False only: what would be
            replaced is in no version and could not be stored as one.
            Nothing is written.
    """
    game_dir = _safe_game_dir(game_id)
    versions_dir = game_dir / "versions"
    current_file = game_dir / "current.json"

    with _SAVE_LOCK:
        existing = None
        new_game = not current_file.exists()
        if not new_game:
            try:
                with open(current_file, 'r') as f:
                    existing = json.load(f)
            except (json.JSONDecodeError, OSError):
                existing = None

        if guard is not None:
            guard(game_data, existing)
        # Asked here and not by the caller: the answer has to hold until the
        # write below is done, and it does only under this lock.
        for document in (existing, game_data):
            if isinstance(document, dict):
                tombstones.refuse_if_closed(document.get("teamId"))
        if new_game:
            _take_leftover_links(game_id)

        game_dir.mkdir(parents=True, exist_ok=True)
        try:
            versions_dir.mkdir(exist_ok=True)
        except OSError:
            # Unwritable game dir (e.g. root-owned). Don't fail the sync here:
            # the version-backup write below degrades gracefully, and if the
            # game dir truly can't be written the current.json write will raise
            # the real error.
            pass

        # Asked once: what is kept, written and pruned follows from one answer.
        room = room_for_versions()
        grew = 0
        decision = None
        if existing is not None and merge_pending_lines and authoritative_game_data:
            decision = resolve_divergence(existing, game_data, base_play)
            if decision is not None:
                grew += _record_divergence(game_dir, game_id, existing, game_data, decision)
                if decision["kept"] == "server":
                    # The stored copy recorded more recently: keep its play,
                    # exactly as for a writer that does not own the play.
                    authoritative_game_data = False

        if existing is not None and merge_pending_lines:
            merged_pnl = merge_pending_next_line(
                existing.get("pendingNextLine"), game_data.get("pendingNextLine")
            )
            if authoritative_game_data:
                final_data = dict(game_data)
                # A squad edit (or an end) landed since this writer last
                # pulled: keep it.
                _adopt_newer_squad(final_data, existing)
                _adopt_game_end(final_data, existing)
            else:
                # Preserve the play-data owner's game state; take only lines
                # — and a squad edit or an end this writer made (or carried)
                # that the server hasn't seen.
                final_data = dict(existing)
                _adopt_newer_squad(final_data, game_data)
                _adopt_game_end(final_data, game_data)
            if merged_pnl is not None:
                final_data["pendingNextLine"] = merged_pnl
        else:
            # First write for this game (nothing to merge against), or a
            # merge_pending_lines=False restore (snapshot written verbatim).
            if existing is not None:
                grew += _keep_replaced(versions_dir, current_file, existing, room)
            final_data = game_data

        path, written = _write_game_version(game_dir, versions_dir, current_file,
                                            game_id, final_data, room)
        grew += written

    if outcome is not None:
        outcome["grew"] = max(0, grew)
        if authoritative_game_data:
            outcome["play"] = play_token(final_data)
        if decision is not None:
            outcome["kept"] = decision["kept"]
            if decision.get("record"):
                outcome["conflict"] = decision["record"]
    return path


def _take_leftover_links(game_id: str) -> None:
    """A new game starts with no share link: before the first write under an
    ID, take the links it still has from a game that is gone
    (``share_storage.delete_leftover_shares``). Called under _SAVE_LOCK, as
    ``delete_game`` takes a game's links. Storing the game comes first: what
    goes wrong here is logged, and the game is stored all the same."""
    try:
        share_storage.delete_leftover_shares(game_id)
    except Exception:
        # Without the ID, which is made of the two teams' names.
        logger.warning("Could not delete the share links filed under the ID of a new game",
                       exc_info=True)


def _prune_conflict_backups(conflicts_dir: Path,
                            keep: Optional[int] = None) -> int:
    """Delete all but the newest ``keep`` conflict backups (names start with
    their timestamp, so name order is age order). Returns the bytes freed."""
    keep = MAX_CONFLICT_BACKUPS if keep is None else keep
    backups = sorted(p for p in conflicts_dir.glob("*.json") if p.is_file())
    freed = 0
    for old in backups[:max(0, len(backups) - keep)]:
        try:
            freed += _unlink(old)
        except OSError:
            logger.warning("Could not prune conflict backup %s", old, exc_info=True)
    return freed


def _record_divergence(game_dir: Path, game_id: str, existing: dict,
                       incoming: dict, decision: dict) -> int:
    """Back up the losing copy of a conflict to ``conflicts/`` and log it.
    Returns the bytes that added to the folder, less what was pruned from it.

    Called under _SAVE_LOCK. Sets ``decision["record"]`` (what the sync
    response reports) when there was something to back up. A divergence
    where the loser held no play of its own is only logged. A failed backup
    write is logged and reported without a file name, never raised: the
    sync itself must still land, as for the version backups.
    """
    kept = decision["kept"]
    if not decision["conflict"]:
        logger.info("Game %s: diverged copies, kept %s; the other held no play of its own",
                    game_id, kept)
        return 0
    loser = existing if kept == "incoming" else incoming
    conflicts_dir = game_dir / "conflicts"
    backup_name = None
    grew = 0
    try:
        conflicts_dir.mkdir(exist_ok=True)
        stem = _unique_version_file(conflicts_dir)
        backup_name = f"{stem}-{'server' if kept == 'incoming' else 'incoming'}.json"
        atomic_write_json(conflicts_dir / backup_name, loser)
        grew = _size(conflicts_dir / backup_name)
        grew -= _prune_conflict_backups(conflicts_dir)
    except OSError:
        logger.error("CONFLICT BACKUP FAILED for game %s in %s", game_id, conflicts_dir,
                     exc_info=True)
        backup_name = None

    def iso(ms):
        # Never raises: game_conflict already ignores implausible stamps, and a
        # report must not turn a sync that has been decided into a 500.
        try:
            return (datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).isoformat()
                    if ms else None)
        except (OverflowError, ValueError, OSError):
            return None

    decision["record"] = {
        "kept": kept,
        "backup": backup_name,
        "lostItems": decision["lostItems"],
        "keptNewestAt": iso(decision["keptNewestMs"]),
        "otherNewestAt": iso(decision["otherNewestMs"]),
    }
    logger.warning("Game %s: CONFLICT between diverged copies; kept %s, %d play item(s) "
                   "only in the other, backed up as %s",
                   game_id, kept, decision["lostItems"], backup_name)
    return grew


def _prune_versions(versions_dir: Path, max_versions: int = MAX_VERSIONS) -> int:
    """Bound the number of retained version files. Returns the bytes freed.

    Keeps the most recent ``max_versions`` files in full; for everything older,
    keeps only the last version of each calendar day (a daily snapshot) and
    deletes the rest. Version stems start with ``YYYY-MM-DDT...`` so the date is
    the first 10 chars and lexical order matches chronological order.
    """
    if max_versions <= 0:
        return 0
    try:
        files = sorted(versions_dir.glob("*.json"), key=lambda p: p.stem)
    except OSError:
        return 0
    if len(files) <= max_versions:
        return 0

    older = files[:-max_versions]  # everything except the most-recent N
    # Among the older files, keep the last one per day (its date prefix).
    keep_per_day = {}
    for f in older:
        day = f.stem[:10]  # YYYY-MM-DD
        keep_per_day[day] = f  # later file for the same day overwrites → last wins
    keep = set(keep_per_day.values())

    freed = 0
    for f in older:
        if f not in keep:
            try:
                freed += _unlink(f)
            except OSError:
                pass
    return freed


def _unique_version_file(versions_dir: Path) -> str:
    """Build a collision-free version filename stem.

    Includes microseconds (``%f``) so two syncs in the same wall-clock second
    no longer overwrite each other, and appends an incrementing counter on the
    astronomically-rare same-microsecond collision. Stem stays within
    ``[A-Za-z0-9_-]`` so it round-trips through the ID validator.
    """
    base = datetime.now().strftime("%Y-%m-%dT%H-%M-%S-%f")
    candidate = versions_dir / f"{base}.json"
    counter = 1
    while candidate.exists():
        candidate = versions_dir / f"{base}_{counter:03d}.json"
        counter += 1
    return candidate.stem


def _write_game_version(game_dir: Path, versions_dir: Path, current_file: Path,
                        game_id: str, game_data: dict, room: bool) -> Tuple[str, int]:
    """Persist game_data as a new timestamped version + current.json.

    Without ``room`` (room_for_versions) no version is written or pruned.
    The version backup is best-effort: a failed backup write (e.g. a
    root-owned ``versions/`` dir — the real 2026-07-03 staging incident) is
    logged loudly but does NOT fail the save. current.json — the state the
    sync exists to persist — is still written; only the restore point for
    this particular sync is lost. A current.json failure still raises.

    Returns:
        Path of the version file (as str), and the bytes the game's folder
        grew by (below 0 when pruning removed more than was written). If the
        backup write failed, the file at that path does not exist — the stem
        still serves as the sync's timestamp label.
    """
    # Create timestamped, collision-free version
    timestamp = _unique_version_file(versions_dir)
    version_file = versions_dir / f"{timestamp}.json"

    # Write version file and current.json atomically (temp file + os.replace)
    # so a crash/concurrent read never sees a torn JSON file.
    backup_ok = False
    grew = -_size(current_file)
    if not room:
        logger.error(
            "VERSION BACKUP FAILED for game %s: the disk is nearly full. The "
            "sync continues (current.json is still updated) but NO restore "
            "point was created for this sync. Versions are stored again when "
            "%d bytes are free (BREAKSIDE_KEEP_FREE_DISK_BYTES).",
            game_id, config.KEEP_FREE_DISK_BYTES,
        )
    else:
        try:
            atomic_write_json(version_file, game_data)
            grew += _size(version_file)
            backup_ok = True
        except OSError:
            # Filesystem-level failure only (OSError): permissions/ownership,
            # missing dir, disk full. Anything else (e.g. unserializable data)
            # would fail the current.json write too and should surface there.
            logger.error(
                "VERSION BACKUP FAILED for game %s: could not write %s. "
                "The sync continues (current.json is still updated) but NO "
                "restore point was created for this sync. Check ownership/"
                "permissions on %s — a root-owned dir breaks the service "
                "user's writes; never run servers/scripts touching the data "
                "dir as root.",
                game_id, version_file, versions_dir, exc_info=True,
            )
    atomic_write_json(current_file, game_data)
    grew += _size(current_file)

    # Prune old version backups to bound disk growth. Pointless (and
    # noisy) against a versions dir we just failed to write into.
    if backup_ok:
        grew -= _prune_versions(versions_dir)

    # Optional: Git commit
    if ENABLE_GIT_VERSIONING:
        git_dir = game_dir / ".git"
        if git_dir.exists():
            # Add files
            subprocess.run(
                ["git", "-C", str(game_dir), "add", "versions/", "current.json"],
                check=False,
                capture_output=True
            )
            # Commit
            subprocess.run(
                ["git", "-C", str(game_dir), "commit", "-m", f"Sync at {timestamp}"],
                check=False,
                capture_output=True
            )
        else:
            # Initialize git repo if it doesn't exist
            subprocess.run(
                ["git", "-C", str(game_dir), "init"],
                check=False,
                capture_output=True
            )
            # Create .gitignore
            gitignore_file = game_dir / ".gitignore"
            if not gitignore_file.exists():
                with open(gitignore_file, 'w') as f:
                    f.write("__pycache__/\n*.pyc\n")
            # Add and commit
            subprocess.run(
                ["git", "-C", str(game_dir), "add", "."],
                check=False,
                capture_output=True
            )
            subprocess.run(
                ["git", "-C", str(game_dir), "commit", "-m", f"Initial commit at {timestamp}"],
                check=False,
                capture_output=True
            )

    # Update the index. Still under the save lock (_write_game_version is
    # called with it held): an erasure that begins after this save must find
    # the index as this save left it, not have it written over afterwards.
    update_index_for_game(game_id, game_data)

    return str(version_file), grew


def get_game_current(game_id: str) -> dict:
    """
    Get current version of game.
    
    Args:
        game_id: Unique game identifier
        
    Returns:
        Game data dictionary
        
    Raises:
        FileNotFoundError: If game doesn't exist
    """
    current_file = _safe_game_dir(game_id) / "current.json"
    if not current_file.exists():
        raise FileNotFoundError(f"Game {game_id} not found")

    with open(current_file, 'r') as f:
        return json.load(f)


def get_game_current_mtime_ns(game_id: str) -> Optional[int]:
    """
    Cheap change-detection stamp for a game: current.json's mtime in ns.

    Every sync rewrites current.json (atomic os.replace), so the mtime is a
    reliable "something changed" signal without parsing or sending the game
    JSON. Used by the public share poll endpoint, where anonymous viewers
    poll every few seconds.

    Returns:
        Nanosecond mtime, or None if the game doesn't exist.
    """
    current_file = _safe_game_dir(game_id) / "current.json"
    try:
        return current_file.stat().st_mtime_ns
    except FileNotFoundError:
        return None


def get_game_version(game_id: str, timestamp: str) -> dict:
    """
    Get specific version of game.
    
    Args:
        game_id: Unique game identifier
        timestamp: Version timestamp (format: YYYY-MM-DDTHH-MM-SS)
        
    Returns:
        Game data dictionary
        
    Raises:
        FileNotFoundError: If version doesn't exist
    """
    versions_dir = (_safe_game_dir(game_id) / "versions").resolve()
    version_file = (versions_dir / f"{timestamp}.json").resolve()
    # Confirm the timestamp didn't escape the versions directory.
    if versions_dir not in version_file.parents:
        raise FileNotFoundError(f"Version {timestamp} not found for game {game_id}")
    if not version_file.exists():
        raise FileNotFoundError(f"Version {timestamp} not found for game {game_id}")

    with open(version_file, 'r') as f:
        return json.load(f)


def list_game_versions(game_id: str) -> List[str]:
    """
    List all versions of a game.
    
    Args:
        game_id: Unique game identifier
        
    Returns:
        List of version timestamps (newest first)
    """
    versions_dir = GAMES_DIR / game_id / "versions"
    if not versions_dir.exists():
        return []
    
    versions = sorted([f.stem for f in versions_dir.glob("*.json")], reverse=True)
    return versions


def update_game_metadata(game_id: str, updates: dict) -> dict:
    """
    Update lightweight metadata fields on the current game JSON without
    creating a new version. Intended for retroactive labels (phase, etc.).

    Args:
        game_id: Unique game identifier
        updates: Dict of fields to merge into the current game JSON

    Returns:
        Updated game data dict

    Raises:
        FileNotFoundError: If game doesn't exist
        tombstones.TeamClosed: as ``save_game_version``; nothing is written.
    """
    current_file = _safe_game_dir(game_id) / "current.json"
    if not current_file.exists():
        raise FileNotFoundError(f"Game {game_id} not found")

    # Serialize against save_game_version's read-merge-write of current.json
    # and write atomically so a concurrent sync can't be clobbered or read a
    # torn file.
    with _SAVE_LOCK:
        game_data = _stored_for_change(current_file)

        game_data.update(updates)

        atomic_write_json(current_file, game_data)
        update_index_for_game(game_id, game_data)

    return game_data


def _stored_for_change(current_file: Path) -> dict:
    """The stored game, for a change made to it in place. Called with the
    save lock held, where the answer to "does this game's team still take
    writes" holds until the change is written (``save_game_version``)."""
    with open(current_file, 'r') as f:
        game_data = json.load(f)
    tombstones.refuse_if_closed(game_data.get("teamId"))
    return game_data


def update_squad_definition(game_id: str, updates: dict, *,
                            guard: Optional[Callable[[dict, dict], None]] = None,
                            outcome: Optional[Dict[str, Any]] = None) -> dict:
    """
    Replace the squad definition of an intrasquad scrimmage half: any of
    rosterSnapshot (the squad), team / opponent (the squad names) and
    scrimmageName (the label). Metadata like update_game_metadata — no
    version backup — but with one rule of its own: the incoming snapshot's
    capturedAt must end up strictly newer than the stored one, or the merge
    in save_game_version would let the Active Coach's next sync (carrying
    the stored stamp) put the old squad back. A stamp that isn't newer — a
    phone whose clock runs behind another coach's — is bumped to just past
    the stored one, and the caller gets the stored definition back so its
    own copy can carry the same stamp.

    Args:
        game_id: Unique game identifier
        updates: Fields to replace, already validated by the caller
        guard: Called as ``guard(updates, stored_game)`` with the save lock
            held, before anything is written: as for ``save_game_version``,
            the place to take out of ``updates`` whoever has been erased by
            now. It may change ``updates`` in place, or raise.
        outcome: When given, ``grew`` is set in it: the bytes by which the
            stored game grew.

    Returns:
        The stored squad definition: rosterSnapshot, team, opponent,
        scrimmageName as now on disk

    Raises:
        FileNotFoundError: If game doesn't exist
        tombstones.TeamClosed: as ``save_game_version``; nothing is written.
    """
    current_file = _safe_game_dir(game_id) / "current.json"
    if not current_file.exists():
        raise FileNotFoundError(f"Game {game_id} not found")

    with _SAVE_LOCK:
        game_data = _stored_for_change(current_file)
        if guard is not None:
            guard(updates, game_data)

        snapshot = updates.get("rosterSnapshot")
        if isinstance(snapshot, dict):
            stored = _squad_stamp(game_data)
            incoming = _ts(snapshot.get("capturedAt"))
            if stored is not None and incoming <= stored:
                snapshot = dict(snapshot, capturedAt=_iso_ms(stored + 0.001))
            updates = dict(updates, rosterSnapshot=snapshot)

        game_data.update(updates)
        before = _size(current_file)
        atomic_write_json(current_file, game_data)
        if outcome is not None:
            outcome["grew"] = max(0, _size(current_file) - before)
        update_index_for_game(game_id, game_data)

    return {key: game_data.get(key) for key in ("rosterSnapshot",) + _SQUAD_NAME_KEYS}


def end_game(game_id: str, game_end_timestamp: str) -> str:
    """
    End a game from outside it: stamp gameEndTimestamp on the current
    document. Metadata like update_game_metadata — no version backup — and
    the first end wins: a game that already carries an end stamp keeps it,
    so two coaches ending the same scrimmage a second apart agree on when.

    The caller is usually not in this game (the team card's End Scrimmage
    ends both squads' games, and the coach pressing it tracks at most one),
    so a full sync would carry a stale copy of its play data; the stamp
    survives the tracking coach's next sync through _adopt_game_end.

    Args:
        game_id: Unique game identifier
        game_end_timestamp: ISO timestamp, already validated by the caller

    Returns:
        The gameEndTimestamp now on disk

    Raises:
        FileNotFoundError: If game doesn't exist
        tombstones.TeamClosed: as ``save_game_version``; nothing is written.
    """
    current_file = _safe_game_dir(game_id) / "current.json"
    if not current_file.exists():
        raise FileNotFoundError(f"Game {game_id} not found")

    with _SAVE_LOCK:
        game_data = _stored_for_change(current_file)

        if not game_data.get("gameEndTimestamp"):
            game_data["gameEndTimestamp"] = game_end_timestamp
            atomic_write_json(current_file, game_data)
        update_index_for_game(game_id, game_data)

    return game_data["gameEndTimestamp"]


def game_exists(game_id: str) -> bool:
    """
    Check if a game exists.
    
    Args:
        game_id: Unique game identifier
        
    Returns:
        True if game exists, False otherwise
    """
    try:
        current_file = _safe_game_dir(game_id) / "current.json"
    except FileNotFoundError:
        return False
    return current_file.exists()


def delete_game(game_id: str) -> bool:
    """
    Delete a game and all its versions, take it out of the index, and delete
    its share links.

    The index and the links follow the files: once the game's current file is
    gone the game is on no list of the index (``remove_game_from_index``) and
    no link opens it (``share_storage.delete_game_shares``), and that holds
    when the folder could only be removed in part, and when there was no
    folder and only rows or links. A game whose current file is still there
    after a failed delete keeps both: it is still a game.

    Under the save lock, as every other change to a game is. A save of this
    game that is under way finishes first, and what it stored and indexed
    goes with the game; one that begins afterwards stores the game anew and
    indexes it, with no link to it. Without the lock a delete in the middle
    of a save could take out the rows that the save was about to write, or
    leave them.

    Args:
        game_id: Unique game identifier

    Returns:
        True if game was deleted, False if it didn't exist
    """
    try:
        game_dir = _safe_game_dir(game_id)
    except FileNotFoundError:
        return False

    with _SAVE_LOCK:
        existed = game_dir.exists()
        try:
            if existed:
                shutil.rmtree(game_dir)
        finally:
            if not (game_dir / "current.json").exists():
                try:
                    remove_game_from_index(game_id)
                finally:
                    share_storage.delete_game_shares(game_id)
    return existed


# A game's line in the list of games, remembered with the modification time
# and size of the file it was read from. A listing then opens only the games
# that changed since the last one, instead of parsing every stored game each
# time anyone opens the app. Lost on restart, when the first listing reads
# everything once. An entry of None is a file no line could be made of.
_SUMMARY_CACHE: Dict[str, Tuple[Tuple[int, int, int], Optional[Dict[str, Any]]]] = {}
_SUMMARY_LOCK = threading.Lock()


# The longest a time written as text gets, with room to spare, and the
# longest word the app picks from a fixed list (which squad of a scrimmage).
_TIME_CHARS = 40
_WORD_CHARS = 40


def _line_text(value: Any, limit: int) -> Optional[str]:
    """``value`` if it is text, cut to ``limit`` characters; else None."""
    return value[:limit] if isinstance(value, str) else None


def _line_time(value: Any) -> Any:
    """A time as the list carries it: text, or a number a clock could hold.
    Anything else, a number that is not finite among them, is None."""
    if isinstance(value, str):
        return value[:_TIME_CHARS]
    if type(value) is int:
        return value if abs(value) < 10 ** 15 else None
    if type(value) is float:
        return value if math.isfinite(value) and abs(value) < 1e15 else None
    return None


def _whole_number(value: Any) -> int:
    """A score as stored, if it is a whole number (and not ``True``)."""
    return value if type(value) is int else 0


def _summarize_game(game_id: str, game_data: Any) -> Optional[Dict[str, Any]]:
    """One game's line in the list of games, or None for a document that is
    not a game at all. A stored game is whatever a client once sent, so each
    field is taken only in the form, and up to the length, the list has for
    it: an odd value costs its own field and nothing else."""
    if not isinstance(game_data, dict):
        return None
    scores = game_data.get("scores")
    scores = scores if isinstance(scores, dict) else {}
    points = game_data.get("points")
    return {
        "game_id": game_id,
        "team": _line_text(game_data.get("team"), config.MAX_NAME_CHARS) or "Unknown",
        "teamId": _line_text(game_data.get("teamId"), config.MAX_ID_CHARS),
        "opponent": _line_text(game_data.get("opponent"), config.MAX_NAME_CHARS) or "Unknown",
        "game_start_timestamp": _line_time(game_data.get("gameStartTimestamp")),
        "game_end_timestamp": _line_time(game_data.get("gameEndTimestamp")),
        "scores": {
            "team": _whole_number(scores.get("team")),
            "opponent": _whole_number(scores.get("opponent")),
        },
        "points_count": len(points) if isinstance(points, list) else 0,
        "eventId": _line_text(game_data.get("eventId"), config.MAX_ID_CHARS),
        "phase": _line_text(game_data.get("phase"), config.MAX_PHASE_CHARS),
        # Intrasquad scrimmage: two games share a scrimmageId, one
        # per squad. The team list groups them by it, so the summary
        # has to carry it; null on every ordinary game.
        "scrimmageId": _line_text(game_data.get("scrimmageId"), config.MAX_ID_CHARS),
        "scrimmageSquad": _line_text(game_data.get("scrimmageSquad"), _WORD_CHARS),
        "scrimmageName": _line_text(game_data.get("scrimmageName"), config.MAX_NAME_CHARS),
    }


def _game_summary(game_dir: Path) -> Optional[Dict[str, Any]]:
    """The remembered line for the game in ``game_dir``, read again only if
    its current file changed. None when there is no file or no line.

    A file that could not be read this time says nothing about the game, so
    nothing is remembered of it: the line from before stands, if there is
    one, and the next listing tries again."""
    game_id = game_dir.name
    current_file = game_dir / "current.json"
    try:
        info = current_file.stat()
    except OSError:
        return None
    # Every write puts a new file in place, so the file's number changes
    # even when two writes share a time and a size.
    stamp = (info.st_mtime_ns, info.st_size, info.st_ino)
    key = str(current_file)
    with _SUMMARY_LOCK:
        cached = _SUMMARY_CACHE.get(key)
    if cached is not None and cached[0] == stamp:
        return cached[1]
    try:
        with open(current_file, 'r') as f:
            summary = _summarize_game(game_id, json.load(f))
    except OSError as failure:
        logger.warning("Game %s could not be read for the list (%s)", game_id, type(failure).__name__)
        return cached[1] if cached is not None else None
    except (ValueError, RecursionError):
        summary = None
    if summary is None:
        # Said once per change of the file, not on every listing.
        logger.warning("Game %s is left out of the list: its file does not read as a game", game_id)
    with _SUMMARY_LOCK:
        _SUMMARY_CACHE[key] = (stamp, summary)
    return summary


def list_all_games(team_ids: Optional[Iterable[str]] = None) -> List[Dict[str, Any]]:
    """
    List games with metadata.

    Args:
        team_ids: Only games of these teams. None lists every game.

    Returns:
        List of dictionaries with game_id and metadata. A stored file that
        does not read as a game is left out and logged; it does not stop the
        others from being listed.
    """
    games = []
    wanted = None if team_ids is None else set(team_ids)
    # Guard like entity_store.list() / index_storage: the dir doesn't exist
    # until the first game is saved (fresh BREAKSIDE_DATA_DIR, or the e2e
    # suite wiping tests/test-data-dir), and iterdir() on a missing dir made
    # GET /api/games 500 with FileNotFoundError.
    if not GAMES_DIR.exists() or (wanted is not None and not wanted):
        return games
    seen = set()
    for game_dir in GAMES_DIR.iterdir():
        if not game_dir.is_dir():
            continue
        summary = _game_summary(game_dir)
        if summary is None:
            continue
        seen.add(str(game_dir / "current.json"))
        if wanted is not None and summary["teamId"] not in wanted:
            continue
        # A copy: callers add to what they are given.
        games.append({**summary, "scores": dict(summary["scores"])})

    # Forget games that are gone, so the memory follows what is stored.
    with _SUMMARY_LOCK:
        for key in [k for k in _SUMMARY_CACHE if k not in seen]:
            if not os.path.exists(key):
                del _SUMMARY_CACHE[key]

    return games

