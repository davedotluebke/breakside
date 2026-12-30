/*
 * Data Storage and Serialization
 * Handles all data persistence operations
 * 
 * Phase 2 update: Support for ID-based player references alongside name-based (legacy)
 */

// initializeTeams() runs at module load and can reach getPlayerFromName via
// the deserializeEvent chain. The helpers.js ↔ storage.js import cycle is safe:
// both sides only reference the other's hoisted function declarations at
// call time (never during module evaluation).
import {
    Role, Gender, PlayerPosition, DefaultLine, UNKNOWN_PLAYER,
    Player, Game, Team, TournamentEvent,
    Throw, Turnover, Violation, Defense, Other, Pull, Pickup,
    Possession, Point, assignEventFields,
} from './models.js';
import { canManageTeam } from './roles.js';
import { getPlayerFromName, currentGame } from '../utils/helpers.js';
import { log } from '../utils/logger.js';
import { normalizePointTimers } from './pointTimerNormalizer.js';
import { isScrimmageGame, squadRoster } from './scrimmage.js';
import { normalizeRules, recountScores } from './scrimmageRules.js';
import { normalizeGameInfo, applyGameInfo } from './gameInfo.js';
import { isNobodys } from '../auth/deviceData.js';

/**
 * Serialize an event to JSON
 * Supports both legacy (name-based) and new (ID-based) player references
 * @param {Event} event - The event object to serialize
 * @param {boolean} useIds - If true, include player IDs (new format). Default: true for new games
 */
function serializeEvent(event, useIds = true) {
    const serializedEvent = { type: event.type };
    // Create a new instance of the event with default values
    const defaultEvent = new event.constructor({});

    // Player reference ID fields are handled separately in the player reference section below
    // We must exclude them here to avoid duplicating IDs when player lookup fails during deserialization
    const playerIdFields = ['throwerId', 'receiverId', 'pullerId', 'defenderId', 'assistId', 'hockeyAssistId'];

    // Serialize only the properties that are different from the default instance
    for (const prop in event) {
        if (Object.prototype.hasOwnProperty.call(event, prop) && event[prop] !== defaultEvent[prop]) {
            // Skip player ID fields - they're handled in the player reference section
            if (playerIdFields.includes(prop)) {
                continue;
            }
            serializedEvent[prop] = event[prop];
        }
    }

    // Serialize player references
    // Legacy format: store player name (for backward compatibility)
    // New format: also store player ID for direct lookup
    if (event.thrower) {
        serializedEvent.thrower = event.thrower.name;
        if (useIds && event.thrower.id) {
            serializedEvent.throwerId = event.thrower.id;
        }
    }
    if (event.receiver) {
        serializedEvent.receiver = event.receiver.name;
        if (useIds && event.receiver.id) {
            serializedEvent.receiverId = event.receiver.id;
        }
    }
    if (event.puller) {
        serializedEvent.puller = event.puller.name;
        if (useIds && event.puller.id) {
            serializedEvent.pullerId = event.puller.id;
        }
    }
    if (event.defender) {
        serializedEvent.defender = event.defender.name;
        if (useIds && event.defender.id) {
            serializedEvent.defenderId = event.defender.id;
        }
    }
    // Assist (Throw scores) is a Player reference like the others — store
    // name + id rather than the full object the generic loop would copy.
    if (event.assist) {
        serializedEvent.assist = event.assist.name;
        if (useIds && event.assist.id) {
            serializedEvent.assistId = event.assist.id;
        }
    }
    if (event.hockeyAssist) {
        serializedEvent.hockeyAssist = event.hockeyAssist.name;
        if (useIds && event.hockeyAssist.id) {
            serializedEvent.hockeyAssistId = event.hockeyAssist.id;
        }
    }

    return serializedEvent;
}

/**
 * Serialize a single player to a plain object
 */
function serializePlayer(player) {
    return {
        id: player.id,
        name: player.name,
        nickname: player.nickname,
        gender: player.gender,
        number: player.number,
        position: player.position,
        defaultLine: player.defaultLine,
        createdAt: player.createdAt,
        updatedAt: player.updatedAt,
        // Legacy stats (kept for backward compatibility)
        totalPointsPlayed: player.totalPointsPlayed,
        consecutivePointsPlayed: player.consecutivePointsPlayed,
        pointsPlayedPreviousGames: player.pointsPlayedPreviousGames,
        totalTimePlayed: player.totalTimePlayed,
        completedPasses: player.completedPasses,
        turnovers: player.turnovers,
        goals: player.goals,
        assists: player.assists,
        pointsWon: player.pointsWon,
        pointsLost: player.pointsLost
    };
}

/**
 * Serialize a single game to a plain object
 * Phase 6b update: includes gameDurationMinutes, roundEndTime
 */
function serializeGame(game) {
    return {
        id: game.id,
        teamId: game.teamId,  // New: reference to team by ID
        eventId: game.eventId || null,  // TournamentEvent ID
        phase: game.phase || null,  // Optional phase label within the event
        // Intrasquad scrimmage linkage (store/scrimmage.js); null on real games
        scrimmageId: game.scrimmageId || null,
        scrimmageSquad: game.scrimmageSquad || null,
        scrimmageName: game.scrimmageName || null,
        // Scrimmage variation (store/scrimmageRules.js); null unless one is set
        scrimmageRules: normalizeRules(game.scrimmageRules),
        team: game.team,       // Legacy: team name string
        opponent: game.opponent,
        startingPosition: game.startingPosition,
        scores: game.scores,
        gameStartTimestamp: game.gameStartTimestamp.toISOString(),
        gameEndTimestamp: game.gameEndTimestamp ? game.gameEndTimestamp.toISOString() : null,
        alternateGenderRatio: game.alternateGenderRatio,
        alternateGenderPulls: game.alternateGenderPulls,
        startingGenderRatio: game.startingGenderRatio,
        lastLineUsed: game.lastLineUsed,
        rosterSnapshot: game.rosterSnapshot,  // New: snapshot of player data at game time
        // Phase 6b: Timer/cap settings
        gameDurationMinutes: game.gameDurationMinutes ?? 50,
        roundEndTime: game.roundEndTime || null,
        // Game info (store/gameInfo.js): each null unless the coach set it
        ...normalizeGameInfo(game),
        // Phase 6b: Pending next line selections for multi-device sync
        // Note: activeType is local-only (not synced) - each user views/edits independently
        // lineupReadyAt / lineupReadyBy are the LC→AC ping (fire-and-forget,
        // surfaces a toast on the AC's polling refresh; no persistent latch
        // beyond that). lineCoachViewing / lineCoachViewingAt let the AC's
        // panel show "Line Coach: viewing the X line" without forcing the
        // AC's own view to follow, and drive Priority 1 of the Intent Rule.
        pendingNextLine: game.pendingNextLine ? {
            oLine: game.pendingNextLine.oLine || [],
            dLine: game.pendingNextLine.dLine || [],
            odLine: game.pendingNextLine.odLine || [],
            oLineModifiedAt: game.pendingNextLine.oLineModifiedAt || null,
            dLineModifiedAt: game.pendingNextLine.dLineModifiedAt || null,
            odLineModifiedAt: game.pendingNextLine.odLineModifiedAt || null,
            // On Deck line (point-after-next). Synced, unlike activeType.
            odOnDeckLine: game.pendingNextLine.odOnDeckLine || [],
            odOnDeckLineModifiedAt: game.pendingNextLine.odOnDeckLineModifiedAt || null,
            // Combined vs Separate planning mode — synced, last-writer-wins.
            useSeparateLines: game.pendingNextLine.useSeparateLines || false,
            useSeparateLinesAt: game.pendingNextLine.useSeparateLinesAt || null,
            lineupReadyAt: game.pendingNextLine.lineupReadyAt || null,
            lineupReadyBy: game.pendingNextLine.lineupReadyBy || null,
            lineCoachViewing: game.pendingNextLine.lineCoachViewing || null,
            lineCoachViewingAt: game.pendingNextLine.lineCoachViewingAt || null
        } : null,
        points: game.points.map(point => ({
            players: point.players,
            startingPosition: point.startingPosition,
            winner: point.winner,
            startTimestamp: point.startTimestamp ? point.startTimestamp.toISOString() : null,
            endTimestamp: point.endTimestamp ? point.endTimestamp.toISOString() : null,
            totalPointTime: point.totalPointTime,
            lastPauseTime: point.lastPauseTime ? (typeof point.lastPauseTime === 'string' ? point.lastPauseTime : point.lastPauseTime.toISOString()) : null,
            // Clock armed, waiting for the first touch (store/pointClock.js).
            // Written only while true so stored games stay byte-identical.
            ...(point.clockPending ? { clockPending: true } : {}),
            // Clock stopped for a stoppage (timeout / injury / manual); same rule.
            ...(point.clockStopped ? { clockStopped: point.clockStopped } : {}),
            // Scrimmage variations (store/scrimmageRules.js); same rule.
            ...(point.pendingConversion ? { pendingConversion: point.pendingConversion } : {}),
            ...(point.pendingConversion && point.pendingValue ? { pendingValue: point.pendingValue } : {}),
            ...(point.winner && point.pointValue !== 1 ? { pointValue: point.pointValue } : {}),
            ...(point.banked ? { banked: true } : {}),
            substitutedOutPlayers: point.substitutedOutPlayers || [],  // Players subbed out mid-point
            substitutedInPlayers: point.substitutedInPlayers || [],    // Players subbed in mid-point
            playerStatsCounted: !!point.playerStatsCounted,  // live counters applied id-aware (pointStats.js)
            modes: point.getModes(),  // PBP modes recorded during this point (union of possessions)
            possessions: point.possessions.map(possession => ({
                offensive: possession.offensive,
                modes: possession.modes || [],  // PBP modes events were recorded under in this possession
                set: possession.set || null,  // set label (zone tracking) — null when untagged
                startedAt: (typeof possession.startedAt === 'number') ? possession.startedAt : null,  // epoch ms; null for legacy data
                events: possession.events.map(event => serializeEvent(event))
            }))
        }))
    };
}

/**
 * Simplify the team & game objects into serializable objects and output JSON
 * Phase 2 update: includes id, playerIds, createdAt, updatedAt
 * Phase 6b update: includes teamSymbol, iconUrl
 */
function serializeTeam(team) {
    const serializedTeam = {
        // New fields
        id: team.id,
        createdAt: team.createdAt,
        updatedAt: team.updatedAt,
        playerIds: team.playerIds || [],
        
        // Phase 6b: Team identity for header display
        teamSymbol: team.teamSymbol || null,
        iconUrl: team.iconUrl || null,

        // Per-possession set tagging opt-in + label lists
        setsEnabled: !!team.setsEnabled,
        sets: team.sets || { offensive: [], defensive: [] },

        // Viewer stats restriction (utils/statsAudience.js)
        viewerStatsLevel: team.viewerStatsLevel || null,

        // Scrimmage squad names (store/scrimmage.js teamSquadNames)
        squadNames: team.squadNames || null,

        // Existing fields
        name: team.name,
        
        // Legacy: embedded roster (kept for backward compatibility)
        teamRoster: team.teamRoster.map(player => serializePlayer(player)),
        
        // Legacy: embedded games (kept for backward compatibility during migration).
        // basePlay and its mark are saved with the copy they describe, never
        // in serializeGame: that output is what syncs and exports
        // (ARCHITECTURE.md § Diverged game copies).
        games: team.games.map(game => (game.basePlay
            ? {
                ...serializeGame(game),
                basePlay: game.basePlay,
                ...(game.baseMark ? { baseMark: game.baseMark } : {}),
            }
            : serializeGame(game))),
        
        lines: team.lines
    };
    return JSON.stringify(serializedTeam, null, 4);
}

/**
 * Log team data to the console
 */
function logTeamData(team) {
    log("Team data: ");
    log(team);
    log("Serialized team data: ");
    log(serializeTeam(team));
}

// Durable-storage request. localStorage is "best-effort" by default: a browser
// under storage pressure may evict it, and on iOS Safari a *non-installed* PWA's
// storage is dropped after 7 days without interaction — so a coach who opens the
// app after a two-week gap can find an empty roster.
// navigator.storage.persist() asks for the durable tier instead.
//
// Deliberately fired on the first real data write rather than at load: browsers
// weigh site engagement when deciding (and Firefox prompts outright), so asking
// at the moment the user first has something to lose both scores better and
// reads better. Attempted once per session; never throws.
let persistenceRequested = false;

async function requestPersistentStorage() {
    if (persistenceRequested) return;
    persistenceRequested = true;

    try {
        if (!navigator.storage?.persist || !navigator.storage?.persisted) {
            log('Storage: persistence API unavailable; local data is evictable');
            return;
        }
        if (await navigator.storage.persisted()) {
            log('Storage: already persistent');
            return;
        }
        const granted = await navigator.storage.persist();
        log(granted
            ? 'Storage: persistence granted — local data is durable'
            : 'Storage: persistence denied — local data may be evicted under pressure');
    } catch (e) {
        // Diagnostic only — a failed request must never disturb a save.
        console.warn('Storage: persistence request failed:', e);
    }
}

/**
 * Persist every team (and its games) to localStorage, and push the current
 * game to the cloud. `syncCurrentGame: false` skips that push — for a save
 * whose point is that a game was just deleted, so the tail of team.games
 * must not be re-synced into existence.
 */
function saveAllTeamsData({ syncCurrentGame = true } = {}) {
    // Somebody has signed out and nobody has signed in since: this page is on
    // its way out. What it was still waiting for, such as the answer to a
    // refresh, must not put the teams back on the device.
    if (isNobodys(localStorage) && !window.breakside?.auth?.isAuthenticated?.()) return;

    // Serialize each team in the global teams array
    const serializedTeams = teams.map(team => JSON.parse(serializeTeam(team)));

    // Save the serialized array to local storage
    localStorage.setItem('teamsData', JSON.stringify(serializedTeams));

    // First write of the session — ask the browser to keep this durably.
    // Fire-and-forget: it must not delay or fail the save above.
    requestPersistentStorage();

    // Note: Team data logging disabled to reduce console noise
    // Uncomment for debugging: teams.forEach(team => logTeamData(team));

    // SYNC: Attempt to sync current game to cloud if available.
    // syncGameToCloud is a late-bound back-edge (store/sync.js lives "above"
    // this layer; importing it here would add a storage↔sync eval-time cycle) —
    // resolved via the window shim sync.js keeps deliberately.
    if (syncCurrentGame && typeof window.syncGameToCloud === 'function' && typeof currentGame === 'function') {
        try {
            const game = currentGame();
            if (game) {
                window.syncGameToCloud(game);
            }
        } catch (e) {
            // Ignore errors if no current game (e.g. during initialization)
            log("Skipping cloud sync: " + e.message);
        }
    }
}

/** 
 * Given eventData created when deserializing an Event from JSON, create an
 * Event object of the proper subclass and convert any player references into
 * Player instances.
 * 
 * Phase 2 update: Supports both ID-based (new) and name-based (legacy) lookups
 * - If throwerId/receiverId/etc exists, use ID lookup
 * - Otherwise fall back to name lookup (legacy)
 */
function deserializeEvent(eventData) {
    let event;

    switch (eventData.type) {
        case 'Throw': event = new Throw({ /* default parameters */ }); break;
        case 'Turnover': event = new Turnover({ /* default parameters */ }); break;
        case 'Violation': event = new Violation({ /* default parameters */ }); break;
        case 'Defense': event = new Defense({ /* default parameters */ }); break;
        case 'Pull': event = new Pull({ /* default parameters */ }); break;
        case 'Pickup': event = new Pickup({ /* default parameters */ }); break;
        case 'Other': event = new Other({ /* default parameters */ }); break;
        default:
            throw new Error(`Unknown event type: ${eventData.type}`);
    }
    // Now set any properties that were serialized (because they differed
    // from the default instance). Only fields: see assignEventFields().
    assignEventFields(event, eventData);

    // Legacy-flag alias: "dump" was renamed to "reset" (reset is the
    // canonical term in code, logs, and stats). Games stored before the
    // rename carry dump_flag; normalize here — the single chokepoint every
    // rebuild path (localStorage load, cloud refresh, viewer sync) funnels
    // through — and drop the stray so serializeEvent (which diffs against a
    // default instance) writes back reset_flag only.
    if (event.dump_flag) {
        event.reset_flag = true;
    }
    delete event.dump_flag;


    // Now replace player references with Player instances
    // Try ID-based lookup first (new format), fall back to name lookup (legacy)
    switch (eventData.type) {
        case 'Throw':
            event.thrower = resolvePlayerReference(eventData.throwerId, eventData.thrower);
            event.receiver = resolvePlayerReference(eventData.receiverId, eventData.receiver);
            if (eventData.assist || eventData.assistId) {
                event.assist = resolvePlayerReference(eventData.assistId, eventData.assist);
            }
            if (eventData.hockeyAssist || eventData.hockeyAssistId) {
                event.hockeyAssist = resolvePlayerReference(eventData.hockeyAssistId, eventData.hockeyAssist);
            }
            break;
        case 'Turnover':
            if (eventData.thrower || eventData.throwerId) {
                event.thrower = resolvePlayerReference(eventData.throwerId, eventData.thrower);
            }
            if (eventData.receiver || eventData.receiverId) {
                event.receiver = resolvePlayerReference(eventData.receiverId, eventData.receiver);
            }
            break;
        case 'Defense':
            if (eventData.defender || eventData.defenderId) {
                event.defender = resolvePlayerReference(eventData.defenderId, eventData.defender);
            }
            break;
        case 'Pull':
            if (eventData.puller || eventData.pullerId) {
                event.puller = resolvePlayerReference(eventData.pullerId, eventData.puller);
            }
            break;
        case 'Pickup':
            if (eventData.receiver || eventData.receiverId) {
                event.receiver = resolvePlayerReference(eventData.receiverId, eventData.receiver);
            }
            break;
        // Add other event types here, if they refer to players
    }
    return event;
}

/**
 * Resolve a player reference - try ID first, then name
 * @param {string|null} playerId - Player ID (new format)
 * @param {string|null} playerName - Player name (legacy format)
 * @returns {Player|Object|null} The resolved Player object, a minimal object with name/id, or null
 */
function resolvePlayerReference(playerId, playerName) {
    // Try ID lookup first (new format)
    if (playerId) {
        const player = getPlayerById(playerId);
        if (player) return player;
    }
    // Fall back to name lookup (legacy format)
    if (playerName) {
        const player = getPlayerFromName(playerName);
        if (player) return player;
    }
    
    // If we have a name and/or ID but couldn't find the player,
    // create a minimal object to preserve the data for serialization
    // This prevents data loss when currentTeam isn't set during deserialization
    if (playerName || playerId) {
        return {
            name: playerName || UNKNOWN_PLAYER,
            id: playerId || null,
            gender: Gender.UNKNOWN
        };
    }
    
    return null;
}

/**
 * Get a player by their unique ID
 * Searches the current team's roster for a player with matching ID
 * @param {string} playerId - The player's unique ID
 * @returns {Player|null} The Player object or null if not found
 */
function getPlayerById(playerId) {
    if (!playerId) return null;
    if (!currentTeam || !currentTeam.teamRoster) return null;
    return currentTeam.teamRoster.find(player => player.id === playerId) || null;
}

/**
 * Deserialize a single player from data
 * Handles both legacy (no id) and new (with id) formats
 */
function deserializePlayer(playerData) {
    // Create player with id if available, otherwise it will be generated
    const player = new Player(
        playerData.name, 
        playerData.nickname || "", 
        playerData.gender || Gender.UNKNOWN, 
        playerData.number || null,
        playerData.id || null  // Pass existing id if available
    );
    
    // Copy over all properties (handles legacy stats)
    Object.assign(player, playerData);
    
    // Ensure required fields are set
    if (!player.gender) {
        player.gender = Gender.UNKNOWN;
    }
    if (!player.createdAt) {
        player.createdAt = new Date().toISOString();
    }
    if (!player.updatedAt) {
        player.updatedAt = player.createdAt;
    }
    
    return player;
}

/**
 * Coerce a stored alternateGenderRatio value to its string form.
 * Legacy games stored a boolean; current games store 'Alternating'/'No'.
 */
function normalizeAlternateGenderRatio(value) {
    if (value === true) return 'Alternating';
    if (value === false || !value) return 'No';
    return value;
}

/**
 * Rebuild Point/Possession/Event instances from serialized point data
 * (the format produced by serializeGame, whether read back from
 * localStorage or from the server).
 * Shared by deserializeGame, loadGameFromCloud, and
 * refreshGameStateFromCloud so the rebuild logic can't drift between the
 * local-load and cloud-refresh paths.
 * @param {Array} pointsData - Serialized points array
 * @returns {Array} Array of Point instances
 */
function deserializePointsFromServer(pointsData) {
    const points = (pointsData || []).map(pointData => {
        const point = new Point(pointData.players || [], pointData.startingPosition);
        point.startTimestamp = pointData.startTimestamp ? new Date(pointData.startTimestamp) : null;
        point.endTimestamp = pointData.endTimestamp ? new Date(pointData.endTimestamp) : null;
        point.winner = pointData.winner;
        point.totalPointTime = pointData.totalPointTime || 0;
        point.lastPauseTime = pointData.lastPauseTime ? new Date(pointData.lastPauseTime) : null;
        point.clockPending = pointData.clockPending === true;  // absent on legacy data
        point.clockStopped = typeof pointData.clockStopped === 'string' ? pointData.clockStopped : null;
        point.pendingConversion = (pointData.pendingConversion === Role.TEAM || pointData.pendingConversion === Role.OPPONENT)
            ? pointData.pendingConversion : null;
        point.pendingValue = Number.isFinite(Number(pointData.pendingValue)) ? Number(pointData.pendingValue) : 0;
        point.pointValue = Number.isFinite(Number(pointData.pointValue)) ? Number(pointData.pointValue) : 1;
        point.banked = pointData.banked === true;
        point.substitutedOutPlayers = pointData.substitutedOutPlayers || [];  // Players subbed out mid-point
        point.substitutedInPlayers = pointData.substitutedInPlayers || [];    // Players subbed in mid-point
        point.playerStatsCounted = !!pointData.playerStatsCounted;  // absent on pre-fix data → legacy revert path
        if (pointData.possessions && Array.isArray(pointData.possessions)) {
            point.possessions = pointData.possessions.map(possessionData => {
                const possession = new Possession(possessionData.offensive);
                possession.modes = possessionData.modes || [];  // empty for legacy data
                possession.set = possessionData.set || null;  // null for legacy/untagged data
                // Constructor stamped "now"; legacy data has no startedAt and
                // must NOT inherit the load time.
                possession.startedAt = (typeof possessionData.startedAt === 'number') ? possessionData.startedAt : null;
                if (possessionData.events && Array.isArray(possessionData.events)) {
                    possession.events = possessionData.events.map(eventData => deserializeEvent(eventData));
                }
                return possession;
            });
        }
        point.modes = point.getModes();  // derive from restored possessions (empty for legacy data)
        return point;
    });
    // Repair zombie running timers left by pre-2026-07 score-path bugs (why
    // + rules: store/pointTimerNormalizer.js). Every load path funnels
    // through here, and the repaired state persists on the next save/sync.
    const repaired = normalizePointTimers(points);
    if (repaired > 0) {
        log(`Normalized ${repaired} stale running point timer(s) on load`);
    }
    return points;
}

/**
 * Deserialize a single game from data
 * Handles both legacy and new formats
 */
function deserializeGame(gameData) {
    const game = new Game(
        gameData.team,
        gameData.opponent,
        gameData.startingPosition,
        gameData.teamId || null  // New: team ID reference
    );
    
    game.id = gameData.id;
    game.eventId = gameData.eventId || null;
    game.phase = gameData.phase || null;
    game.scrimmageId = gameData.scrimmageId || null;
    game.scrimmageSquad = gameData.scrimmageSquad || null;
    game.scrimmageName = gameData.scrimmageName || null;
    game.scrimmageRules = normalizeRules(gameData.scrimmageRules);
    game.gameStartTimestamp = new Date(gameData.gameStartTimestamp);
    game.gameEndTimestamp = gameData.gameEndTimestamp ? new Date(gameData.gameEndTimestamp) : null;
    
    // Handle backward compatibility: convert boolean to string format
    game.alternateGenderRatio = normalizeAlternateGenderRatio(gameData.alternateGenderRatio);
    
    game.alternateGenderPulls = gameData.alternateGenderPulls || false;
    game.startingGenderRatio = gameData.startingGenderRatio || null;
    game.lastLineUsed = gameData.lastLineUsed || null;
    game.rosterSnapshot = gameData.rosterSnapshot || null;  // New: roster snapshot
    game.scores = gameData.scores || { [Role.TEAM]: 0, [Role.OPPONENT]: 0 };
    
    // Phase 6b: Timer/cap settings
    game.gameDurationMinutes = gameData.gameDurationMinutes ?? 50;
    game.roundEndTime = gameData.roundEndTime || null;
    game.basePlay = (typeof gameData.basePlay === 'string' && gameData.basePlay) || null;
    game.baseMark = (game.basePlay && typeof gameData.baseMark === 'string' && gameData.baseMark) || null;
    applyGameInfo(game, gameData);
    
    // Phase 6b: Pending next line selections (migrate from existing games)
    // Note: activeType is local-only - each user manages their own view state
    if (gameData.pendingNextLine) {
        // Normalize any legacy 'split' values to 'od' — split view was
        // removed in the simplify-line-selection branch. activeType is
        // forced to 'od' on every load anyway, but lineCoachViewing is
        // a synced field that can carry an old 'split' value across
        // devices; coerce it.
        const lcViewRaw = gameData.pendingNextLine.lineCoachViewing;
        const lcView = (lcViewRaw === 'split') ? 'od' : (lcViewRaw || null);
        game.pendingNextLine = {
            oLine: gameData.pendingNextLine.oLine || [],
            dLine: gameData.pendingNextLine.dLine || [],
            odLine: gameData.pendingNextLine.odLine || [],
            oLineModifiedAt: gameData.pendingNextLine.oLineModifiedAt || null,
            dLineModifiedAt: gameData.pendingNextLine.dLineModifiedAt || null,
            odLineModifiedAt: gameData.pendingNextLine.odLineModifiedAt || null,
            // On Deck line (point-after-next) — synced; promoted into odLine
            // at point start.
            odOnDeckLine: gameData.pendingNextLine.odOnDeckLine || [],
            odOnDeckLineModifiedAt: gameData.pendingNextLine.odOnDeckLineModifiedAt || null,
            // Combined vs Separate planning mode (synced, last-writer-wins).
            useSeparateLines: gameData.pendingNextLine.useSeparateLines || false,
            useSeparateLinesAt: gameData.pendingNextLine.useSeparateLinesAt || null,
            // Lineup Ready ping fields — preserved across serialization so
            // the Active Coach can read what the Line Coach wrote.
            lineupReadyAt: gameData.pendingNextLine.lineupReadyAt || null,
            lineupReadyBy: gameData.pendingNextLine.lineupReadyBy || null,
            // LC-viewing fields — the LC's currently-viewed activeType,
            // synced so the AC's panel can render an awareness sub-header
            // and so the Intent Rule's Priority 1 can pick combined-OD vs
            // side-specific.
            lineCoachViewing: lcView,
            lineCoachViewingAt: gameData.pendingNextLine.lineCoachViewingAt || null,
            activeType: 'od'  // Local-only, always starts at 'od'
        };
    }
    // If no pendingNextLine, the default from Game constructor is used
    
    game.points = deserializePointsFromServer(gameData.points);
    
    // Recalculate scores from points to ensure consistency
    // This fixes cases where gameData.scores is missing, incorrect, or out of sync
    const completedPoints = game.points.filter(p => p.winner);
    if (completedPoints.length > 0) {
        // Each scored point counts its pointValue (2 for a two-point play or
        // a converted extra point); a no-score drill rep counts nothing.
        const calculatedScores = recountScores(completedPoints);

        // Use calculated scores if they differ from stored (or if stored are 0-0 with completed points)
        const storedTotal = (game.scores[Role.TEAM] || 0) + (game.scores[Role.OPPONENT] || 0);
        const calculatedTotal = calculatedScores[Role.TEAM] + calculatedScores[Role.OPPONENT];
        if (storedTotal !== calculatedTotal) {
            log(`📊 Recalculated scores from ${game.scores[Role.TEAM]}-${game.scores[Role.OPPONENT]} to ${calculatedScores[Role.TEAM]}-${calculatedScores[Role.OPPONENT]}`);
            game.scores = calculatedScores;
        }
    }
    
    return game;
}

/**
 * Convert serialized team data back into team objects
 * Phase 2 update: handles id, playerIds, createdAt, updatedAt fields
 */
function deserializeTeams(serializedData) {
    const parsedData = JSON.parse(serializedData);
    return parsedData.map(teamData => {
        // Create team with id if available
        const team = new Team(teamData.name, [], teamData.id || null);
        currentTeam = team; // Set current team before deserializing events
        
        // Restore metadata
        team.createdAt = teamData.createdAt || new Date().toISOString();
        team.updatedAt = teamData.updatedAt || team.createdAt;
        
        // Phase 6b: Restore team identity fields
        team.teamSymbol = teamData.teamSymbol || null;
        team.iconUrl = teamData.iconUrl || null;

        // Set tagging: default off / empty lists for legacy data
        team.setsEnabled = !!teamData.setsEnabled;
        team.sets = {
            offensive: teamData.sets?.offensive || [],
            defensive: teamData.sets?.defensive || [],
        };
        team.viewerStatsLevel = teamData.viewerStatsLevel || null;
        team.squadNames = teamData.squadNames || null;

        // Deserialize the roster
        team.teamRoster = teamData.teamRoster.map(playerData => deserializePlayer(playerData));
        
        // Build playerIds from roster (ensures consistency)
        // If playerIds exists in data, use it; otherwise build from roster
        if (teamData.playerIds && teamData.playerIds.length > 0) {
            team.playerIds = teamData.playerIds;
        } else {
            team.playerIds = team.teamRoster.map(p => p.id);
        }
        
        // Deserialize games
        team.games = teamData.games.map(gameData => deserializeGame(gameData));
        
        // Set the lines data
        team.lines = teamData.lines || [];
        
        return team;
    });
}

/**
 * Load team data from local storage
 */
function loadTeams(silent = false) {
    const serializedTeams = localStorage.getItem('teamsData');
    if (serializedTeams) {
        teams = deserializeTeams(serializedTeams);
    } else {
        log("No saved team data found.");
        if (!silent) {
            alert('No saved team data found.');
        }
    }
}

/**
 * Initialize teams from local storage or create a sample team
 */
function initializeTeams() {
    loadTeams(true)
    if (teams.length === 0) {
        const sampleNames = ["Alice","Bob","Charlie","Dana","Eve","Hank","Iris","Jake","Kris","Mia"];
        sampleTeam = new Team("Sample Team", sampleNames);  // A sample team with 10 players
        teams.push(sampleTeam);         // Add the sample team to the teams array
    }
    currentTeam = teams[0];         // there will be at least one team in the array
}

/*
 * Shared application state — owned by this module.
 * Exported as live bindings below; modules read them via import and write
 * through the exported setters. (The one surviving window accessor —
 * window.teams — is documented at the bottom of this file.)
 */
let teams = [];                 // An array of teams
let currentTeam = null;         // The current team being tracked
let currentEvent = null;        // The current TournamentEvent (null when standalone game)
let sampleTeam = null;          // A sample team with 10 players, used if no teams are found
let currentTeamRole = null;     // The user's role on the current team (store/roles.js; null = local-only team)

const UNKNOWN_PLAYER_OBJ = new Player(UNKNOWN_PLAYER);

function setCurrentTeam(team) { currentTeam = team; }
function setCurrentEvent(event) { currentEvent = event; }
function setTeams(newTeams) { teams = newTeams; }

// Initialize teams on module load
initializeTeams();

/**
 * Clear all teams data from memory.
 * Called on sign out to prevent data leaking between accounts.
 */
function clearAllTeamsData() {
    log('Clearing in-memory teams data...');
    teams = [];
    currentTeam = null;
    currentEvent = null;
    sampleTeam = null;
    currentTeamRole = null;
}

/**
 * Serialize a TournamentEvent to a plain object
 */
function serializeTournamentEvent(event) {
    return {
        id: event.id,
        name: event.name,
        teamId: event.teamId,
        status: event.status,
        defaults: event.defaults || {},
        roster: event.roster || { playerIds: [], pickupPlayers: [] },
        gameIds: event.gameIds || [],
        phases: event.phases || [],
        createdAt: event.createdAt,
        updatedAt: event.updatedAt
    };
}

/**
 * Deserialize a TournamentEvent from data
 */
function deserializeTournamentEvent(data) {
    const event = new TournamentEvent(data.name, data.teamId, data.id);
    event.status = data.status || 'open';
    event.defaults = data.defaults || {};
    event.roster = data.roster || { playerIds: [], pickupPlayers: [] };
    event.gameIds = data.gameIds || [];
    event.phases = data.phases || [];
    event.createdAt = data.createdAt || new Date().toISOString();
    event.updatedAt = data.updatedAt || event.createdAt;
    return event;
}

/**
 * Get the active roster for the current game context.
 * A scrimmage squad-game fields only its squad; otherwise the event roster
 * when currentEvent is set, else the team roster.
 * @returns {Array} Array of player objects
 */
function getActiveRoster() {
    // The current game is the last one on the team (utils/helpers.js
    // currentGame — not imported here: helpers sits above this module).
    const game = currentTeam && currentTeam.games && currentTeam.games.length
        ? currentTeam.games[currentTeam.games.length - 1] : null;
    if (isScrimmageGame(game) && game.rosterSnapshot && game.rosterSnapshot.players) {
        // The squad picked when the scrimmage was created (plus anyone added
        // mid-game), resolved to live Players. Checked before the event
        // branch: a stale currentEvent from an earlier session must not
        // widen a squad back to the event roster.
        return squadRoster(game, currentTeam.teamRoster);
    }
    if (currentEvent && currentEvent.roster && currentTeam) {
        const eventPlayerIds = currentEvent.roster.playerIds || [];
        const teamPlayers = currentTeam.teamRoster.filter(p => eventPlayerIds.includes(p.id));
        const pickups = (currentEvent.roster.pickupPlayers || []).map(p => {
            // Create Player-like objects for pickups. Pickup position/line live
            // in the pickup dict (they have no team-Player to inherit from), so
            // carry them onto the reconstructed object.
            const player = new Player(p.name, '', p.gender || Gender.UNKNOWN, p.number || null, p.id);
            player.position = p.position || null;
            player.defaultLine = p.defaultLine || null;
            return player;
        });
        return [...teamPlayers, ...pickups];
    }
    return currentTeam ? currentTeam.teamRoster : [];
}

/**
 * Resolve a player's EFFECTIVE Auto-line position for the current context.
 * A per-event override (currentEvent.roster.overrides[id].position) wins over
 * the player's own position; anything unset/malformed resolves to HYBRID.
 * Team players are live roster refs (their own position); pickups carry their
 * position on the reconstructed object — the override map only holds team-player
 * overrides, so a single lookup covers both.
 * @param {object} player
 * @returns {string} PlayerPosition value (never null)
 */
function getEffectivePosition(player) {
    if (!player) return PlayerPosition.HYBRID;
    const ov = currentEvent && currentEvent.roster && currentEvent.roster.overrides
        ? currentEvent.roster.overrides[player.id] : null;
    const pos = (ov && ov.position) || player.position;
    return (pos === PlayerPosition.HANDLER || pos === PlayerPosition.CUTTER)
        ? pos : PlayerPosition.HYBRID;
}

/**
 * Resolve a player's EFFECTIVE default-line preference for the current context.
 * Per-event override wins; anything unset/malformed resolves to CROSSOVER.
 * @param {object} player
 * @returns {string} DefaultLine value (never null)
 */
function getEffectiveDefaultLine(player) {
    if (!player) return DefaultLine.CROSSOVER;
    const ov = currentEvent && currentEvent.roster && currentEvent.roster.overrides
        ? currentEvent.roster.overrides[player.id] : null;
    const line = (ov && ov.defaultLine) || player.defaultLine;
    return (line === DefaultLine.O || line === DefaultLine.D) ? line : DefaultLine.CROSSOVER;
}

function getCurrentTeamRole() { return currentTeamRole; }
function setCurrentTeamRole(role) { currentTeamRole = role; }
function isViewer() { return currentTeamRole === 'viewer'; }
function isStatKeeper() { return currentTeamRole === 'statkeeper'; }
/** May the user administer the current team (roster, settings, invites,
 *  mail, shares)? False for a viewer or a stat keeper; see store/roles.js. */
function canManageCurrentTeam() { return canManageTeam(currentTeamRole); }

/**
 * Create a sample team with predefined players
 * Used for initial setup when no teams exist
 */
function createSampleTeam() {
    const sampleNames = ["Alice","Bob","Charlie","Dana","Eve","Hank","Iris","Jake","Kris","Mia"];
    return new Team("Sample Team", sampleNames);
}

// --- ES-module exports. State vars are live bindings: importers see
// --- reassignments; cross-module writes go through the set* functions.
export {
    teams, currentTeam, currentEvent, sampleTeam, currentTeamRole,
    UNKNOWN_PLAYER_OBJ,
    setCurrentTeam, setCurrentEvent, setTeams,
    serializeEvent, serializePlayer, serializeGame, serializeTeam,
    logTeamData, saveAllTeamsData,
    deserializeEvent, resolvePlayerReference, getPlayerById, deserializePlayer,
    normalizeAlternateGenderRatio, deserializePointsFromServer,
    deserializeGame, deserializeTeams, loadTeams, initializeTeams,
    clearAllTeamsData,
    serializeTournamentEvent, deserializeTournamentEvent, getActiveRoster,
    getEffectivePosition, getEffectiveDefaultLine,
    getCurrentTeamRole, setCurrentTeamRole, isViewer, isStatKeeper, canManageCurrentTeam,
    createSampleTeam,
};

// window survivor: late-bound state accessor (read by store/models.js
// isTestGame — models evaluates before this file and cannot import from it).
// Live accessor: a plain copy would go stale on reassignment.
Object.defineProperty(window, 'teams', { configurable: true, get: () => teams, set: v => { teams = v; } });
// window survivor: late-bound back-edge hook (called by auth/auth.js on sign-out;
// auth evaluates before this file and cannot import from it)
window.clearAllTeamsData = clearAllTeamsData;
// window survivor: late-bound back-edge hook (called window-qualified by
// ui/panelSystem.js, game/controllerState.js, game/gameScreenEvents.js,
// game/gameScreenSync.js)
window.isViewer = isViewer;

