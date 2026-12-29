/*
 * Data Model Definitions
 * Contains all core data structures for game tracking
 */

// Role constants for team vs opponent
const Role = {
    TEAM: "team",
    OPPONENT: "opponent",
};

// Unknown player constant and singleton instance
const UNKNOWN_PLAYER = "Unknown Player";

// Gender constants
const Gender = {
    MMP: "MMP",
    FMP: "FMP",
    UNKNOWN: "Unknown"
};

// Player position constants. A player with no (or a malformed) position is
// treated as HYBRID — i.e. eligible to fill either a handler or a cutter slot.
// Used by the Auto line-selection heuristics (game/selectLine.js).
const PlayerPosition = {
    HANDLER: "handler",
    CUTTER: "cutter",
    HYBRID: "hybrid"
};

// Default-line preference constants. Independent of the coach-managed O/D lines
// in the Select-Line panel — this is the player's own preference for which
// point type they'd rather play. CROSSOVER (or no/malformed value) = either is
// fine. Used by the Auto line-selection heuristics.
const DefaultLine = {
    O: "O",
    D: "D",
    CROSSOVER: "Crossover"
};

// =============================================================================
// Short ID Generation (matches server-side logic)
// =============================================================================

/**
 * Generate a short, human-readable ID.
 * Format: {sanitized-name}-{4-char-hash}
 * Example: "Alice-7f3a", "Sample-Team-b2c4"
 * 
 * @param {string} name - The name to generate an ID from
 * @returns {string} A short, human-readable ID
 */
function generateShortId(name) {
    // Sanitize: keep alphanumeric and spaces, convert spaces to hyphens
    let safeName = name.replace(/[^a-zA-Z0-9\s-]/g, '');
    safeName = safeName.replace(/\s+/g, '-').replace(/^-+|-+$/g, '');
    safeName = safeName.substring(0, 20);
    safeName = safeName.replace(/-+$/, ''); // Trim trailing hyphens
    
    if (!safeName) {
        safeName = 'entity';
    }
    
    // Generate 4-char alphanumeric hash
    const chars = 'abcdefghijklmnopqrstuvwxyz0123456789';
    let hash = '';
    for (let i = 0; i < 4; i++) {
        hash += chars.charAt(Math.floor(Math.random() * chars.length));
    }
    
    return `${safeName}-${hash}`;
}

/**
 * Generate a player ID
 * @param {string} name - Player name
 * @returns {string} Player ID like "Alice-7f3a"
 */
function generatePlayerId(name) {
    return generateShortId(name || 'Player');
}

/**
 * Generate a team ID
 * @param {string} name - Team name  
 * @returns {string} Team ID like "Sample-Team-b2c4"
 */
function generateTeamId(name) {
    return generateShortId(name || 'Team');
}

// Player data structure
// Phase 2 update: Added id, createdAt, updatedAt fields
// Cumulative stats (totalPointsPlayed, etc.) are now derived from game events, not stored on player
function Player(name, nickname = "", gender = Gender.UNKNOWN, number = null, id = null) {
    this.id = id || generatePlayerId(name);  // Short ID like "Alice-7f3a"
    this.name = name;
    this.nickname = nickname;
    this.gender = gender;
    this.number = number; // Jersey number
    // Auto line-selection attributes (see PlayerPosition / DefaultLine enums).
    // null = unset; the Auto heuristics treat unset position as HYBRID and
    // unset line as CROSSOVER. Per-event overrides live in the event roster.
    this.position = null;   // PlayerPosition value or null
    this.defaultLine = null; // DefaultLine value or null
    this.createdAt = new Date().toISOString();
    this.updatedAt = new Date().toISOString();
    
    // Legacy stats - kept for backward compatibility during migration
    // In the new model, these are computed from game events
    this.totalPointsPlayed = 0;
    this.consecutivePointsPlayed = 0;
    this.pointsPlayedPreviousGames = 0;
    this.totalTimePlayed = 0;  // in milliseconds
    this.completedPasses = 0;
    this.turnovers = 0;
    this.goals = 0;
    this.assists = 0;
    this.pointsWon = 0;
    this.pointsLost = 0;
}

// Note: UNKNOWN_PLAYER_OBJ singleton will be created in store/storage.js after Player is defined

// Game data structure; includes a list of 'points'
// Phase 2 update: Added teamId, rosterSnapshot for cloud-first architecture
// Phase 6b update: Added gameDurationMinutes, roundEndTime for cap countdown
function Game(teamName, opponentName, startOn, teamId = null) {
    // New model: reference team by ID
    this.teamId = teamId || null;  // Team ID like "Sample-Team-b2c4"
    
    // Legacy: team name string (kept for backward compatibility and display)
    this.team = teamName;
    
    // Opponent is kept as string (opponent team may not be in our system)
    this.opponent = opponentName;
    
    this.startingPosition = startOn;
    this.scores = {
        [Role.TEAM]: 0,
        [Role.OPPONENT]: 0,
    };
    this.id = null; // Unique Game ID (e.g., YYYY-MM-DD_Team_vs_Opponent_Timestamp)
    this.eventId = null; // TournamentEvent ID if game is part of an event
    this.phase = null; // Optional phase label within the event (e.g. "Day 1", "Pool play")
    // Intrasquad scrimmage (store/scrimmage.js): a scrimmage is two Games,
    // one per squad, sharing scrimmageId. Each is an ordinary game from its
    // squad's side — `team` is this squad's name, `opponent` the other's,
    // `rosterSnapshot` this squad's players. All three are null on a real game.
    this.scrimmageId = null;
    this.scrimmageSquad = null;   // 'X' | 'Y'
    this.scrimmageName = null;    // optional label the coach gave the scrimmage
    // Scrimmage variation (store/scrimmageRules.js): { variation, twoPointPlays,
    // puller } on a squad-game played under one; null otherwise.
    this.scrimmageRules = null;
    this.points = [];  // An array of Point objects
    this.gameStartTimestamp = new Date();
    this.gameEndTimestamp = null;
    this.lastLineUsed = null; // Track the last line used in this game
    this.alternateGenderRatio = 'No'; // Gender ratio enforcement: 'No', 'Alternating', or ratio string like '4:3'
    this.alternateGenderPulls = false; // Whether to follow Mixed rules for alternating gender pulls
    this.startingGenderRatio = null; // 'FMP' or 'MMP' - the gender that should have more players on the first point
    
    // New model: Snapshot of player info at game time for historical accuracy
    // This preserves player data (id, name, nickname, number, gender) at the time of the game
    this.rosterSnapshot = null;  // { players: [{id, name, nickname, number, gender}, ...], capturedAt: ISO timestamp }
    
    // Phase 6b: Timer/cap settings
    this.gameDurationMinutes = 50;  // Default game length in minutes
    this.roundEndTime = null;       // ISO timestamp override for cap (e.g., from tournament schedule)

    // The server's play token for the state this copy grew from: set by a
    // sync of this device's play or a pull it adopted, sent back on the next
    // sync as X-Base-Play so the server can tell a continuation from a copy
    // that diverged (ARCHITECTURE.md § Diverged game copies). Saved with the
    // copy in teamsData but never part of the synced game document. Null:
    // unknown (last write wins).
    this.basePlay = null;
    // This device's own mark of the play it held when basePlay was set
    // (store/playMark.js): play that no longer matches it has not been
    // synced. Saved with basePlay; never synced. Null: unknown.
    this.baseMark = null;

    // Game info (store/gameInfo.js): optional facts a coach may fill in on
    // the Game Settings screen. All null until then; a blank one is shown
    // nowhere. Published to share viewers (breakside_server/routers/shares.py).
    this.gameTo = null;             // target score
    this.softCapMinutes = null;     // minutes after the start
    this.hardCapMinutes = null;     // minutes after the start
    this.scheduledStart = null;     // ISO timestamp of the round's scheduled start
    this.fieldName = null;          // free text
    
    // Phase 6b: Pending next line selections (for multi-coach sync)
    // Tracks three separate lines: O (offense), D (defense), O/D (unified/must-win)
    // Timestamps track when each line was last modified for auto-selection logic.
    //
    // Multi-coach sync convention: every value field is paired with its own
    // ISO `*ModifiedAt` (or epoch-ms `*At`) timestamp so the server-side
    // `merge_pending_next_line` and client-side sync read-merge can resolve
    // conflicts last-writer-wins per field. When adding new fields here,
    // also extend `merge_pending_next_line` in
    // `breakside_server/storage/game_storage.py` and the read-merge in
    // `store/sync.js`. See TODO.md § "Multi-Coach Line Selection".
    this.pendingNextLine = {
        oLine: [],                  // Player names for O line (used when team loses)
        dLine: [],                  // Player names for D line (used when team wins)
        odLine: [],                 // Player names for O/D (must-win) line
        oLineModifiedAt: null,      // ISO timestamp of last modification
        dLineModifiedAt: null,      // ISO timestamp of last modification
        odLineModifiedAt: null,     // ISO timestamp of last modification

        // On Deck line: a single, side-agnostic line the Line Coach can
        // prepare for the point *after* Next ("two points ahead"), so an
        // otherwise-idle LC can plan while the current point is in progress.
        // Promoted into odLine at point start (see startNextPoint) — NOT a
        // full o/d/od mirror. Empty = "not set" = promotion no-op.
        odOnDeckLine: [],           // Player names for the point-after-next
        odOnDeckLineModifiedAt: null, // ISO timestamp of last modification

        // Combined vs Separate line planning (synced, per-game). false =
        // Combined: one Next line (odLine) plus an On Deck line. true =
        // Separate: distinct O and D lines, no On Deck. Drives which buckets
        // the line-type toggle exposes; the *ModifiedAt timestamp is for
        // last-writer-wins merge across coaches.
        useSeparateLines: false,
        useSeparateLinesAt: null,
        activeType: 'od',           // Locally-viewed line type: 'o' | 'd' | 'od' | 'odOnDeck' (NOT synced)

        // Lineup Ready signal: LC presses "Lineup Ready" to tell the AC
        // the line is finalized. Fire-and-forget: the AC's polling refresh
        // sees the new timestamp and shows a toast. Not used by the Intent
        // Rule — the LC's actual VIEW (lineCoachViewing below) is what
        // drives auto-select at point-end.
        lineupReadyAt: null,        // epoch ms timestamp of most recent press
        lineupReadyBy: null,        // Display name of who pressed (informational)

        // LC-viewing signal: the Line Coach (only) writes their current
        // activeType here so the AC's panel can render a "Line Coach:
        // viewing/editing the X line" sub-header without the AC's own
        // view being forced to follow. Also drives Priority 1 of the
        // Intent Rule at point-end (combined-OD vs side-specific).
        // Gated on `isLineCoach()` at write time so the AC's local
        // activeType never leaks. The local `activeType` field above is
        // intentionally NOT synced.
        lineCoachViewing: null,     // 'o' | 'd' | 'od' | null
        lineCoachViewingAt: null    // ISO timestamp of most recent write
    };
}

/**
 * Create a roster snapshot from a team's current roster or an event roster
 * Call this when starting a new game to capture player info for historical accuracy
 * @param {Team} team - The team object with players
 * @param {TournamentEvent} [event] - Optional event; if provided, uses event roster
 * @returns {Object} Roster snapshot with players array and timestamp
 */
function createRosterSnapshot(team, event) {
    if (!team || !team.teamRoster) {
        return null;
    }

    let players;
    if (event && event.roster) {
        players = eventSnapshotPlayers(team, event);
    } else {
        players = team.teamRoster.map(player => ({
            id: player.id,
            name: player.name,
            nickname: player.nickname || '',
            number: player.number || null,
            gender: player.gender || Gender.UNKNOWN,
            position: player.position || null,
            defaultLine: player.defaultLine || null
        }));
    }

    // Don't persist an empty snapshot. If the roster wasn't populated yet
    // (e.g. game started before the team's players loaded, or before any were
    // added), capturing {players: []} would freeze a misleading "nobody was on
    // the roster" record and blank every snapshot-driven view. Returning null
    // instead lets those views fall back to the live roster / who actually
    // played. See teams/gameSummary.js and teams/rosterManagement.js.
    if (!players || players.length === 0) {
        return null;
    }

    return {
        players: players,
        capturedAt: new Date().toISOString()
    };
}

/**
 * The snapshot entries an event game captures: the team players the event
 * roster checks, with their EFFECTIVE position/line (the per-event override
 * wins), then the event's pickups. Shared by createRosterSnapshot at game
 * start and by the in-game event roster save, which merges them into the
 * running game's snapshot (mergeRosterSnapshot).
 * @param {Team} team
 * @param {TournamentEvent} event
 * @returns {Array<object>} [{id, name, nickname, number, gender, position, defaultLine}]
 */
function eventSnapshotPlayers(team, event) {
    const roster = (team && team.teamRoster) || [];
    const eventRoster = (event && event.roster) || {};
    const eventPlayerIds = eventRoster.playerIds || [];
    const overrides = eventRoster.overrides || {};
    const teamPlayers = roster.filter(p => eventPlayerIds.includes(p.id)).map(player => {
        const ov = overrides[player.id] || {};
        return {
            id: player.id,
            name: player.name,
            nickname: player.nickname || '',
            number: player.number || null,
            gender: player.gender || Gender.UNKNOWN,
            position: ov.position || player.position || null,
            defaultLine: ov.defaultLine || player.defaultLine || null
        };
    });
    const pickups = (eventRoster.pickupPlayers || []).map(p => ({
        id: p.id,
        name: p.name,
        nickname: '',
        number: p.number || null,
        gender: p.gender || Gender.UNKNOWN,
        position: p.position || null,
        defaultLine: p.defaultLine || null
    }));
    return teamPlayers.concat(pickups);
}

/**
 * Grow a game's roster snapshot to include `players`, the roster as the
 * game is being played: the event roster was edited during the game and the
 * snapshot, captured at game start, would otherwise never list the late
 * arrival who then played (Review and the per-game export list the snapshot,
 * teams/gameSummary.js resolveSummaryPlayers). Additive only — a player
 * taken off the event roster stays listed, since they may already have been
 * on the field. When anything is added the snapshot gets a fresh capturedAt:
 * the server keeps the newer snapshot whoever syncs it
 * (breakside_server/storage/game_storage.py _adopt_newer_squad), so the
 * addition survives the Active Coach's next sync of the copy their phone
 * held when a Line Coach made the edit. A game with no snapshot (none was
 * captured at start — the roster was empty then) gets one now.
 * @param {Game} game - mutated in place
 * @param {Array<object>} players - snapshot entries (eventSnapshotPlayers)
 * @param {Date} [now]
 * @returns {Array<object>} the entries added (empty when nothing changed)
 */
function mergeRosterSnapshot(game, players, now = new Date()) {
    if (!game || !Array.isArray(players) || players.length === 0) return [];
    if (!game.rosterSnapshot || !Array.isArray(game.rosterSnapshot.players)) {
        game.rosterSnapshot = { players: [], capturedAt: now.toISOString() };
    }
    const have = new Set(game.rosterSnapshot.players.map(p => p && p.id).filter(Boolean));
    const added = [];
    players.forEach(p => {
        if (!p || !p.id || have.has(p.id)) return;
        have.add(p.id);
        added.push({ ...p });
    });
    if (added.length === 0) return [];
    game.rosterSnapshot.players.push(...added);
    game.rosterSnapshot.capturedAt = now.toISOString();
    return added;
}

// Team data structure
// Phase 2 update: Added id, playerIds, createdAt, updatedAt
// Phase 6b update: Added teamSymbol, iconUrl for header display
// In the new model: games are separate entities, players are referenced by ID
// During transition: teamRoster and games are kept for backward compatibility
function Team(name = "My Team", initialRoster = [], id = null) {
    this.id = id || generateTeamId(name);  // Short ID like "Sample-Team-b2c4"
    this.name = name;
    this.createdAt = new Date().toISOString();
    this.updatedAt = new Date().toISOString();
    
    // Team identity for header display (optional)
    this.teamSymbol = null;  // 4-char max abbreviation (e.g., "BRK", "RVL")
    this.iconUrl = null;     // URL or data URL to team icon PNG

    // Per-possession set tagging (zone tracking etc.) — team-level opt-in.
    // Invisible everywhere unless setsEnabled; label lists are coach-defined
    // in Team Settings (e.g. defensive: Zone, Match; offensive: Vert, Ho).
    this.setsEnabled = false;
    this.sets = { offensive: [], defensive: [] };

    // The one stats level the team's viewers (and share-link guests) may see:
    // 'fun' or null for no restriction. See utils/statsAudience.js.
    this.viewerStatsLevel = null;

    // What this team calls its two scrimmage squads ({X, Y}; pinnie colours,
    // usually), or null for the defaults (store/scrimmage.js
    // DEFAULT_SQUAD_NAMES). Set in Team Settings and remembered from the
    // last New Scrimmage; squad narration listens for these words.
    this.squadNames = null;

    // New model: array of player IDs (references to Player entities)
    this.playerIds = [];
    
    // Legacy: array of Games played by this team (kept for backward compatibility)
    this.games = [];
    
    // Legacy: array of Players on the team (kept for backward compatibility)
    // In the new model, use playerIds instead and look up players by ID
    this.teamRoster = [];
    
    // Pre-defined player lines
    this.lines = [];
    
    // Handle initial roster (legacy behavior)
    initialRoster.forEach(playerName => {
        let newPlayer = new Player(playerName);
        this.teamRoster.push(newPlayer);
        this.playerIds.push(newPlayer.id);  // Also populate playerIds
    });
}

// Base Event class
class Event {
    constructor(type) {
        this.type = type;
        // Whether the event was inferred by the system (e.g. inserted by the
        // Full PBP O/D pill toggle to represent an unobserved possession
        // change) rather than being entered as a real observed event. Set
        // post-construction by callers that synthesize events; defaults
        // false. Surfaces in summarize() output as an "(inferred)" prefix
        // so logs/reviewers know the event is the system's best guess.
        this.inferred_flag = false;
        // When the event was recorded, epoch ms (Date.now()). Stamped by
        // Possession.addEvent / stampEvent at record time; null on every
        // event recorded before 2026-09 and on freshly constructed events.
        // Consumers (the replay viewer) treat null as "no timing known" and
        // never synthesize one — see docs/replay-viewer-plan.md.
        this.at = null;
    }

    // Default summarize method for generic events
    summarize() {
        return `${this.inferred_flag ? '(inferred) ' : ''}Event of type: ${this.type}`;
    }
}

// Throw event class
class Throw extends Event {
    constructor({thrower = "voidthrower", receiver = "voidreceiver", huck = false, breakmark = false, reset = false, swing = false, hammer = false, sky = false, layout = false, score = false, from = null, to = null, assist = null, hockeyAssist = null, hockeyAssistHuck = false, noHockeyAssist = false}) {
        super('Throw');
        this.thrower = thrower;
        this.receiver = receiver;
        this.huck_flag = huck;
        this.break_flag = breakmark;
        // Short backward pass to a handler. Coaches say "reset" or "dump" —
        // "reset" is the canonical term everywhere in code, logs, and stats
        // (2026-07-19 design call). deserializeEvent aliases legacy stored
        // dump_flag onto this.
        this.reset_flag = reset;
        this.swing_flag = swing;   // significant lateral (cross-field) throw (auto-set by Field mode, editable)
        this.hammer_flag = hammer;
        this.sky_flag = sky;
        this.layout_flag = layout;
        this.score_flag = score;
        // Field-position (canonical orientation-independent coords; see
        // playByPlay/fieldPbp.js). from = release point, to = catch point,
        // each {l, w} or null. Optional — only the Field tab populates them.
        this.from = from;   // {l, w} | null
        this.to = to;       // {l, w} | null
        // Explicit assist attribution for scores: a Player reference, like
        // thrower, or null (the default) meaning the thrower holds the assist.
        // Every reader credits `assist || thrower`. No entry surface sets it
        // today: the Field tab's editable Assist chip was replaced by the
        // shared Score Attribution dialog before it shipped.
        this.assist = assist;
        // Hockey assist (scores only): the coach's judgment call, recorded by
        // the Score Attribution dialog. `hockeyAssist` is a Player reference
        // (the player whose throw set up the assist, usually but not always
        // the previous thrower) or null; `hockeyAssistHuck_flag` marks that
        // enabling throw as a huck. `noHockeyAssist_flag` is the explicit
        // "none" — set when the dialog committed with the box unchecked — and
        // is what separates a judged score from a legacy or narrated one, for
        // which utils/statAccumulator.js still derives the HA from the throw
        // before the scoring pass. See ARCHITECTURE.md § Derived Statistics.
        this.hockeyAssist = hockeyAssist;
        this.hockeyAssistHuck_flag = hockeyAssistHuck;
        this.noHockeyAssist_flag = noHockeyAssist;
    }

    // Override summarize for Throw events
    summarize() {
        let verb = `${this.huck_flag ? 'hucks' : 'throws'}`;
        let summary = `${this.inferred_flag ? '(inferred) ' : ''}${this.thrower.name} ${verb} `;
        let throwType = '';
        let receiver = this.receiver ? this.receiver.name : '';
        if (this.break_flag)        { throwType += 'break '; }
        if (this.hammer_flag)       { throwType += 'hammer '; }
        if (this.reset_flag)        { throwType += 'reset '; }
        if (this.swing_flag)        { throwType += 'swing '; }
        if (throwType)              { summary += `a ${throwType}`; }
        if (receiver)               { summary += `to ${this.receiver.name} `; }
        if (this.sky_flag || this.layout_flag) {
            summary += `for a ${this.sky_flag ? "sky ":""}${this.layout_flag ? "layout ":""}catch `;
        }        
        if (this.score_flag) summary += 'for the score!';
        if (this.score_flag && this.hockeyAssist && this.hockeyAssist.name) {
            summary += ` (${this.hockeyAssistHuck_flag ? 'huck ' : ''}hockey assist: ${this.hockeyAssist.name})`;
        }

        return summary;
    }
}

// Turnover event class
class Turnover extends Event {
    constructor({thrower = null, receiver = null, throwaway = false, huck = false, receiverError = false, goodDefense = false, stall = false, from = null, to = null}) {
        super('Turnover');
        this.thrower = thrower;
        this.receiver = receiver;
        this.throwaway_flag = throwaway;
        this.huck_flag = huck;
        this.drop_flag = receiverError;
        this.defense_flag = goodDefense;
        this.stall_flag = stall;
        // Field-position (canonical coords; see playByPlay/fieldPbp.js).
        // from = release point, to = where it landed / the drop spot. Optional.
        this.from = from;   // {l, w} | null
        this.to = to;       // {l, w} | null
    }

    /**
     * A drop with no thrower is a dropped pull: nobody on our team threw it.
     * Every entry path (Simple, Full, Field, narration) credits Unknown Player
     * for a teammate's throw it can't attribute, so a null thrower is
     * unambiguous and no separate flag is stored. pbpPossession.createTurnover
     * enforces the convention: a drop is only written thrower-less when the
     * caller says `pullDrop`.
     */
    isPullDrop() {
        return !!this.drop_flag && !this.thrower;
    }

    // Override summarize for Turnover events
    summarize() {
        const prefix = this.inferred_flag ? '(inferred) ' : '';
        const t = this.thrower ? this.thrower.name : "voidthrower"
        const r = this.receiver ? this.receiver.name : "voidreceiver"
        const hucktxt = this.huck_flag ? 'on a huck' : '';
        const defensetxt = this.defense_flag ? 'due to good defense' : '';
        if (this.throwaway_flag)    { return `${prefix}${t} throws it away ${hucktxt} ${defensetxt}`; }
        if (this.isPullDrop())      { return `${prefix}${r} drops the pull`; }
        if (this.drop_flag){ return `${prefix}${r} misses the catch from ${t} ${hucktxt} ${defensetxt}`; }
        if (this.defense_flag)  { return `${prefix}Turnover ${defensetxt}`; }
        if (this.stall_flag)        { return `${prefix}${t} gets stalled ${defensetxt}`; }
        // Fallback for unspecified turnovers
        return `${prefix}Turnover by ${t}`;
    }
}

// Violation event class
class Violation extends Event {
    constructor({offensive = false, strip = false, pick = false, travel = false, contested = false, doubleTeam = false}) {
        super('Violation');
        this.ofoul_flag = offensive;
        this.strip_flag = strip;
        this.pick_flag = pick;
        this.travel_flag = travel;
        this.contest_flag = contested;
        this.dblteam_flag = doubleTeam;
    }
    
    // Override summarize for Violation events  
    summarize() {
        let summary = 'Violation called: ';
        if (this.ofoul_flag)            { summary += 'Offensive foul '; }
        if (this.strip_flag)            { summary += 'Strip '; }
        if (this.pick_flag)             { summary += 'Pick '; }
        if (this.travel_flag)           { summary += 'Travel '; }
        if (this.contest_flag)          { summary += 'Contested foul '; }
        if (this.dblteam_flag)          { summary += 'Double team '; }
        return summary;
    }
}

// Defense event class
class Defense extends Event {
    constructor({defender = null, block = false, interception = false, layout = false, sky = false, Callahan = false, stall = false, unforcedError = false, to = null}) {
        super('Defense');
        this.defender = defender;       // null indicates an unforced turnover by opponent
        this.block_flag = block;        // disc deflected (footblock, knockdown) — not caught
        this.interception_flag = interception;  // disc caught out of the air by defender
        this.layout_flag = layout;
        this.sky_flag = sky;
        this.Callahan_flag = Callahan;
        this.stall_flag = stall;
        this.unforcedError_flag = unforcedError;
        // Field-position (canonical coords; see playByPlay/fieldPbp.js).
        // to = where the block / interception / stall happened. Optional;
        // a Defense has no meaningful "from" so only `to` is tracked.
        this.to = to;       // {l, w} | null
    }

    // Override summarize for Defense events
    summarize() {
        const prefix = this.inferred_flag ? '(inferred) ' : '';
        let summary = '';
        let defender = this.defender ? this.defender.name : '';
        if (this.block_flag)            { summary += 'Block '; }
        if (this.interception_flag)     { summary += 'Interception '; }
        if (this.layout_flag)           { summary += 'Layout D '; }
        if (this.sky_flag)              { summary += 'Sky D '; }
        if (this.Callahan_flag)         { summary += 'Callahan '; }
        if (this.stall_flag)            { summary += 'Stall '; }
        if (this.unforcedError_flag)    { summary += 'Unforced error '; }
        if (this.defender) {
            if (summary) {
                summary += `by ${defender}`;
            } else {
                summary = `Defensive play by ${defender}: turnover caused`;
            }
        } else {
            summary = (summary ? summary : 'Unforced turnover by opponent');
        }
        return prefix + summary;
    }
}

// Other event class
class Other extends Event {
    constructor({timeout = null, injury = null, timecap = null, switchsides = null, halftime = null, forceswap = null, lineupCorrection = null, description = null, calledBy = null, calledByName = null, betweenPoints = null, playersBefore = null, subbedOutBefore = null, subbedInBefore = null, playTimeAtSub = null}) {
        super('Other');
        this.timeout_flag = timeout;
        this.injury_flag = injury;
        this.timecap_flag = timecap;
        this.switchsides_flag = switchsides;
        this.halftime_flag = halftime;
        // Manual correction: invert which team pulls the next point (stats
        // started mid-game, or O/D was entered backwards). Unlike halftime /
        // switchsides this is NOT a period break — it flips whatever the
        // normal rules would compute, and doesn't touch the field display.
        this.forceswap_flag = forceswap;
        // Manual correction: a player was entered on the line by mistake and
        // this point's events/membership were reassigned to the right player
        // (see gameScreenEvents.js applyLineupCorrection). Unlike injury_flag
        // this is NOT a substitution — the mistaken player never played.
        this.lineupCorrection_flag = lineupCorrection;
        this.description = description; // Generic description for custom events (e.g., substitutions)
        this.calledBy = calledBy; // Timeout attribution: 'us' | 'them' | 'neither' | null (legacy/unknown)
        this.calledByName = calledByName; // Display name for calledBy, resolved at creation (team/opponent name)
        // True when recorded after the point ended (event lives on the
        // completed point, but log renderers print it after the score lines
        // so the stream reads in real-world order).
        this.betweenPoints = betweenPoints;
        // Injury-sub restoration snapshots (roster arrays as stored on the
        // point — id-era entries stay ids), taken just before the sub was
        // applied. undoEvent uses them to restore point.players /
        // point.substitutedOutPlayers when the sub event is undone — without
        // them a sub was irreversible (the event popped but the roster change
        // survived). null on non-sub events and on legacy pre-fix sub events
        // (undo skips restoration when absent).
        this.playersBefore = playersBefore;
        this.subbedOutBefore = subbedOutBefore;
        this.subbedInBefore = subbedInBefore;
        // The point's play clock (ms of totalPointTime) when the sub was
        // recorded — the clock has stopped for the sub by then, so this is
        // the play time up to the stoppage. store/pointPlayTime.js splits
        // the point's time between the outgoing and incoming players at it.
        // null on non-sub events and on sub events recorded before the field
        // existed (such a point is credited in full to everyone on it).
        this.playTimeAtSub = playTimeAtSub;
    }

    // Override summarize for Other events
    summarize() {
        let summary = '';
        if (this.description)       { summary += this.description + ' '; }
        if (this.timeout_flag) {
            if (this.calledByName)             { summary += `Timeout called by ${this.calledByName}. `; }
            else if (this.calledBy === 'us')   { summary += 'Timeout called by us. '; }
            else if (this.calledBy === 'them') { summary += 'Timeout called by them. '; }
            else                               { summary += 'Timeout called. '; }
        }
        if (this.injury_flag)       { summary += 'Injury sub called '; }
        if (this.timecap_flag)      { summary += 'Hard cap called; game over '; }
        if (this.switchsides_flag)  { summary += 'O and D switch sides '; }
        if (this.halftime_flag)     { summary += 'Halftime — teams switch ends. '; }
        if (this.forceswap_flag)    { summary += 'Swapped O & D — pulling team corrected. '; }
        // description (set at creation) carries the in/out names for a
        // lineup correction; this fallback covers a flag with no description.
        if (this.lineupCorrection_flag && !this.description) { summary += 'Lineup corrected '; }
        return summary;
    }
}

// Pull event class
class Pull extends Event {
    constructor({puller = null, pullerGender = Gender.UNKNOWN, quality = null, flick = false, roller = false, io = false, oi = false, from = null, to = null, hang = null, brick = false}) {
        super('Pull');
        this.puller = puller; // Player object or null for Unknown Player
        this.pullerGender = pullerGender; // 'FMP', 'MMP', or 'Unknown'
        this.quality = quality; // 'Good Pull', 'Okay Pull', 'Poor Pull', or 'Brick'
        this.flick_flag = flick;
        this.roller_flag = roller;
        this.io_flag = io;
        this.oi_flag = oi;
        // Field-position (canonical coords; see playByPlay/fieldPbp.js).
        // from = the defending goal line we pull from, to = where it landed.
        this.from = from;       // {l, w} | null
        this.to = to;           // {l, w} | null
        this.hang = hang;       // hang time in milliseconds | null
        this.brick_flag = brick; // landed out the back / brought to the brick
    }
    
    // Override summarize for Pull events
    summarize() {
        let pullerName = this.puller ? this.puller.name : UNKNOWN_PLAYER;
        let summary = `Pull by ${pullerName}`;
        if (this.quality) {
            summary += ` (${this.quality})`;
        }
        let pullType = [];
        if (this.flick_flag) pullType.push('Flick');
        if (this.roller_flag) pullType.push('Roller');
        if (this.io_flag) pullType.push('IO');
        if (this.oi_flag) pullType.push('OI');
        if (pullType.length > 0) {
            summary += ` - ${pullType.join(', ')}`;
        }
        // Hang time (ms, recorded by Field mode's stopwatch) in parentheses
        if (typeof this.hang === 'number' && this.hang > 0) {
            summary += ` (${(this.hang / 1000).toFixed(1)}s hang)`;
        }
        return summary;
    }
}

// Pickup event class — a player takes possession of a live disc without a
// throw from a teammate: catching the pull (pullCatch_flag) or picking it up
// off the ground — after the pull lands, or after a block / stall / opponent
// error left it there (an interception needs none: the defender holds). The
// Full and Field tabs log it whenever nobody holds the disc on offense; at
// the start of an offensive point it is the "first touch" that starts the
// point clock (store/pointClock.js). The player lives in `receiver` so every
// player-reference pipeline (serialization, hydration, erasure, id backfill,
// lineup correction) covers it without learning a new role name.
class Pickup extends Event {
    constructor({receiver = null, pullCatch = false, to = null}) {
        super('Pickup');
        this.receiver = receiver;       // Player object (Unknown Player when unseen)
        this.pullCatch_flag = pullCatch; // caught the pull in the air, vs picked it up
        // Field-position (canonical coords; see playByPlay/fieldPbp.js):
        // where the disc was caught / picked up. Optional. A Pickup has no
        // `from`; the next throw is released from this `to`.
        this.to = to;       // {l, w} | null
    }

    // Override summarize for Pickup events
    summarize() {
        const prefix = this.inferred_flag ? '(inferred) ' : '';
        const name = this.receiver ? this.receiver.name : UNKNOWN_PLAYER;
        return `${prefix}${name} ${this.pullCatch_flag ? 'catches the pull' : 'picks up the disc'}`;
    }
}

// Which play-by-play surface ('simple' | 'full' | 'field') is active right now,
// per the UI. Returns null when the panel system hasn't loaded yet (e.g. during
// deserialization), in which case nothing is stamped. Lives here so addEvent can
// self-stamp the recording mode without each call site having to thread it in.
/**
 * Stamp `event.at` (epoch ms) if it has no timestamp yet. Idempotent, so an
 * event that arrives with its own `at` (a future narration offset, a
 * re-added undo target) keeps it. Possession.addEvent calls this for every
 * PBP event; the one bypass — the pull dialog's unshift — calls it directly.
 */
function stampEvent(event) {
    if (event && (event.at === null || event.at === undefined)) {
        event.at = Date.now();
    }
    return event;
}

function captureCurrentMode() {
    // late-bound back-edge (getCurrentMode's owner ui/panelSystem.js lives
    // "above" this layer); see ARCHITECTURE.md § ES modules — the window shim
    // at the owner is kept deliberately.
    return (typeof window !== 'undefined' && typeof window.getCurrentMode === 'function')
        ? window.getCurrentMode()
        : null;
}

// Possession class
class Possession {
    constructor(offensive, set = null) {
        this.offensive = offensive; // true for offensive, false for defensive
        this.events = [];
        // Distinct PBP modes ('simple' | 'full' | 'field') under which events
        // were actually *recorded* into this possession, in first-seen order.
        // Stamped on event entry (see addEvent / addMode) — NOT on creation or
        // tab switches — so merely browsing tabs or starting in the wrong tab
        // leaves no trace; only meaningful recording taps count. Drives later
        // analytics: e.g. 'field' alone => location data for every throw;
        // 'simple' present => individual throws likely weren't all recorded.
        this.modes = [];
        // Set label for this possession (zone/ho-stack/…, from the team's
        // configured lists) — null = unspecified. Only teams with
        // setsEnabled ever write it; legacy data simply lacks the key.
        this.set = set;
        // When this possession began, epoch ms. Possessions are created on
        // their first recorded event (or on a They-turnover / They-score tap),
        // so construction time is the possession change. Deserialization
        // overwrites it with the stored value (null for legacy data).
        this.startedAt = Date.now();
    }

    addEvent(event) {
        stampEvent(event);
        this.events.push(event);
        // Stamp the surface this event was recorded under. addEvent is the
        // chokepoint for all PBP events (throws, turnovers, scores, defense);
        // the pull, which is unshifted in directly, stamps itself separately.
        this.addMode(captureCurrentMode());
    }

    // Record that `mode` was active (an event was recorded) during this
    // possession (deduped, ignores null/empty).
    addMode(mode) {
        if (mode && !this.modes.includes(mode)) {
            this.modes.push(mode);
        }
    }
}

// Point class
class Point {
    constructor(playingPlayers, startOn) {
        this.possessions = [];
        this.players = playingPlayers;  // An array of player names who played the point
        this.startingPosition = startOn;  // Either 'offense' or 'defense'
        // 'team' or 'opponent' once scored; "" while live. 'none' (NO_SCORE in
        // store/scrimmageRules.js) for a drill rep that ended with no score.
        this.winner = "";
        // Scrimmage variations (store/scrimmageRules.js). The side that has
        // scored and must now convert under a double-score / extra-point
        // rule, null otherwise; and the points the winner earned when the
        // point ended (1 ordinarily, 2 for a two-point play or a converted
        // extra point, 0 for a no-score rep). Both absent on stored points
        // recorded before the fields existed.
        this.pendingConversion = null;
        this.pendingValue = 0;   // what the pending side has at stake (the unbanked run under Bank)
        this.pointValue = 1;
        this.banked = false;     // the point ended on a Bank (no event marks it; Undo needs this)
        this.startTimestamp = null;
        this.endTimestamp = null;
        this.totalPointTime = 0;  // Accumulated time tracking
        this.lastPauseTime = null;  // Track when the point was last paused
        // True while a started offensive point waits for its first touch to
        // start the clock (store/pointClock.js). Persisted; absent/false on
        // points recorded before the field existed.
        this.clockPending = false;
        // Why the clock is stopped mid-point ('timeout' | 'injury' | 'manual'),
        // null while it runs (store/pointClock.js § Stoppages). Persisted;
        // absent on points recorded before the field existed.
        this.clockStopped = null;
        this.substitutedOutPlayers = [];  // Players who were subbed out mid-point (for injury/fatigue)
        this.substitutedInPlayers = [];   // Players who came in mid-point (partial point, like subbed-out)
        // True once updateScore applied per-player live counters via id-aware
        // membership matching — revert keys off it (see game/pointStats.js).
        // Absent/false on points scored before that fix.
        this.playerStatsCounted = false;
        // Distinct PBP modes recorded during this point — derived from its
        // possessions (see getModes). Kept as a field for convenient in-memory
        // reads; serialization writes the freshly-derived value.
        this.modes = [];
    }

    addPossession(possession) {
        this.possessions.push(possession);
    }

    // Union of the modes recorded across this point's possessions, in
    // first-seen order. This is the authoritative value; a point "used" a mode
    // iff some possession in it recorded an event under that mode.
    getModes() {
        const seen = [];
        for (const possession of this.possessions) {
            for (const mode of (possession.modes || [])) {
                if (!seen.includes(mode)) { seen.push(mode); }
            }
        }
        return seen;
    }
}

// =============================================================================
// Exports
// =============================================================================

/**
 * Generate an event ID
 * @param {string} name - Event name
 * @returns {string} Event ID like "Spring-League-a3f2"
 */
function generateEventId(name) {
    return generateShortId(name || 'Event');
}

/**
 * TournamentEvent data structure
 * Groups games for a team within a tournament or league.
 * Named TournamentEvent to avoid collision with play-by-play Event base class.
 */
function TournamentEvent(name = "New Event", teamId = null, id = null) {
    this.id = id || generateEventId(name);
    this.name = name;
    this.teamId = teamId;
    this.status = 'open'; // 'open' or 'closed'
    this.defaults = {
        alternateGenderRatio: 'No',
        alternateGenderPulls: false,
        playersPerSide: 7
    };
    this.roster = {
        playerIds: [],
        pickupPlayers: [] // [{id, name, gender, number}]
    };
    this.gameIds = [];
    this.phases = []; // Ordered list of free-form phase labels (e.g. ["Day 1", "Day 2"])
    this.createdAt = new Date().toISOString();
    this.updatedAt = new Date().toISOString();
}

/**
 * Dev-testing helpers.
 *
 * A team/game is treated as a "test" entity when its name contains "test"
 * (case-insensitive). These are the single source of truth for suppressing
 * dev-only friction on throwaway test data — the idle-game wake prompt and the
 * leave/end/delete confirmations. Every such suppression is gated on these
 * helpers so the behavior change can never touch a real team's data.
 */
function isTestName(name) {
    // Word-boundary match so "Test"/"Offline Test"/"my-test-team" qualify but
    // incidental substrings like "Greatest" or "Contestants" do not.
    return typeof name === 'string' && /\btest\b/i.test(name);
}

function isTestTeam(team) {
    return !!team && isTestName(team.name);
}

function isTestGame(game) {
    if (!game) return false;
    // `game.team` holds the team-name string (kept for display). Fall back to a
    // teamId lookup against the global `teams` array when the name isn't on the
    // game object itself.
    if (isTestName(game.team)) return true;
    // late-bound state read (store/storage.js lives "above" this layer — its
    // window.teams accessor is kept deliberately; importing would invert the
    // models←storage dependency). See ARCHITECTURE.md § ES modules.
    if (game.teamId && Array.isArray(window.teams)) {
        const team = window.teams.find(t => t && t.id === game.teamId);
        if (team && isTestName(team.name)) return true;
    }
    return false;
}

// =============================================================================
// Hydration: serialized (JSON) events → model instances.
//
// The public share viewer receives games as raw JSON from /api/share/{hash}
// (thrower/receiver/... are NAME strings, *Id fields beside them) and cannot
// reach store/storage.js's deserializer, which resolves players against the
// device roster. The replay stack (utils/gameLogRenderer.js, playByPlay/
// replayEngine.js) only needs events that summarize() and carry {name}
// player refs — that is what these build. Pure: no globals, no roster.
// =============================================================================
const EVENT_CLASSES = { Throw, Turnover, Violation, Defense, Pull, Pickup, Other };
const EVENT_PLAYER_REFS = [['thrower', 'throwerId'], ['receiver', 'receiverId'],
    ['defender', 'defenderId'], ['puller', 'pullerId'], ['assist', 'assistId'],
    ['hockeyAssist', 'hockeyAssistId']];

/**
 * Copy the fields of a serialized event onto a model event. A field is
 * whatever the document names it, so a name that is not a field's is left
 * out: one spelled like a method of the event (summarize, constructor,
 * toString, ...) or "__proto__". The event keeps its class and its methods
 * whatever the document holds. `type` is the constructor's business.
 * @param {Event} event - a freshly constructed model event
 * @param {object} raw - its serialized form
 * @returns {Event} the same event
 */
function assignEventFields(event, raw) {
    for (const key of Object.keys(raw)) {
        if (key === 'type' || key === '__proto__' || typeof event[key] === 'function') continue;
        event[key] = raw[key];
    }
    return event;
}

/**
 * Build a model event from its serialized form. Player refs become
 * `{ name, id }` objects (never roster Players); `resolveName(id, name)`
 * may supply a display name when the JSON carries only an id. A type that
 * names no event class comes back as a plain Event of that type with a
 * generic summarize(); a type that is missing, empty or not a string, as a
 * plain Event of type "Unknown".
 * The input is not mutated.
 */
function hydrateEvent(raw, resolveName) {
    if (!raw || typeof raw !== 'object') return null;
    // A type is a string or it is none: a lookup by anything else would
    // turn it into text first (an array of one name reads as that name).
    const type = typeof raw.type === 'string' ? raw.type : '';
    const Cls = Object.prototype.hasOwnProperty.call(EVENT_CLASSES, type) ? EVENT_CLASSES[type] : null;
    const ev = Cls ? new Cls({}) : new Event(type || 'Unknown');
    assignEventFields(ev, raw);
    if (ev.dump_flag) ev.reset_flag = true;      // legacy alias, as deserializeEvent
    delete ev.dump_flag;
    EVENT_PLAYER_REFS.forEach(([field, idField]) => {
        const name = raw[field], id = raw[idField];
        delete ev[idField];
        if (!(field in ev) && name == null && id == null) return;
        if (name == null && id == null) { ev[field] = null; return; }
        if (name && typeof name === 'object') { ev[field] = name; return; }   // already a ref
        const display = (typeof resolveName === 'function' ? resolveName(id, name) : null) || name || id;
        ev[field] = { name: String(display), id: id || null };
    });
    return ev;
}

/**
 * A game-shaped copy whose events are model instances (see hydrateEvent);
 * points and possessions are shallow copies, everything else is shared.
 */
function hydrateGame(raw, resolveName) {
    if (!raw || typeof raw !== 'object') return raw;
    const game = Object.assign({}, raw);
    game.points = (raw.points || []).map(point => Object.assign({}, point, {
        possessions: (point.possessions || []).map(poss => Object.assign({}, poss, {
            events: (poss.events || []).map(e => hydrateEvent(e, resolveName)).filter(Boolean),
        })),
    }));
    return game;
}

// --- ES-module exports. `Event` is deliberately NOT exported under that name
// --- onto window anywhere — it would clobber the DOM Event constructor.
export {
    Role, Gender, PlayerPosition, DefaultLine, UNKNOWN_PLAYER, stampEvent,
    Player, Game, Team, TournamentEvent,
    Event, Throw, Turnover, Violation, Defense, Other, Pull, Pickup,
    Possession, Point,
    createRosterSnapshot, eventSnapshotPlayers, mergeRosterSnapshot, captureCurrentMode,
    generateShortId, generatePlayerId, generateTeamId, generateEventId,
    isTestName, isTestTeam, isTestGame,
    hydrateEvent, hydrateGame, assignEventFields,
};

