/*
 * Pure player/team stat aggregation.
 *
 * Everything here is a plain function over already-loaded Game objects: no
 * network, no DOM, no app state. utils/eventStats.js layers the cloud-loading
 * event/team wrappers on top and re-exports all of this, so existing callers
 * can keep importing either module. Keeping the pure half free of the
 * store/sync.js import is what lets it be unit-tested (and imported by leaf
 * consumers) without pulling in the whole app graph.
 */

import { Role } from '../store/models.js';
import { everyoneOn, playTimeFor } from '../store/pointPlayTime.js';
import { buildPlayerNameResolver } from './helpers.js';

/**
 * A fresh playerId → stats map. Its keys are player ids from a game
 * document, so it is an object with no prototype: every id, whatever its
 * spelling, is just a key, and no id can be found on it before it is added.
 * Object.keys / entries / values and `in` work as on any object.
 */
function newStatsMap() {
    return Object.create(null);
}

/**
 * Accumulate stats from a single game into an existing stats map.
 * Shared by getGamePlayerStats and getEventPlayerStats.
 * @param {object} game - Deserialized Game object
 * @param {object} stats - Mutable map of playerId → stats (will be populated)
 */
function accumulateGameStats(game, stats) {
    const resolveName = buildPlayerNameResolver(game);

    function ensurePlayer(id, name) {
        // An own entry, added as an own entry: the id comes from the game
        // document, so it is never looked up on the map's prototype, and a
        // caller's plain-object map is as safe as one from newStatsMap().
        if (!Object.prototype.hasOwnProperty.call(stats, id)) {
            const entry = {
                name,
                pointsPlayed: 0,
                timePlayed: 0,
                goals: 0,
                assists: 0,
                hockeyAssists: 0,
                huckHockeyAssists: 0,
                turnovers: 0,
                plusMinus: 0,
                pointsWon: 0,
                pointsLost: 0,
                // +/- split by which line the point started on, so an O-line
                // player's rating isn't diluted by their D-line points (and
                // vice versa). O/D is the point's startingPosition, read the
                // same way classifyPoint reads it — anything not 'offense'
                // counts as a D point — so pointsPlayedO + pointsPlayedD
                // always equals pointsPlayed and the per-point rates below
                // have exact denominators.
                pointsPlayedO: 0,
                pointsPlayedD: 0,
                plusMinusO: 0,
                plusMinusD: 0,
                completions: 0,
                huckCompletions: 0,
                totalThrows: 0,
                totalHucks: 0,
                dPlays: 0,
                // "Full" stats level breakdowns. throwaways + drops split the
                // turnover total by fault: throwaways are charged to the
                // thrower (including stalls), drops to the intended receiver.
                // They don't sum to `turnovers` — a dropped pass charges the
                // thrower a turnover too (but not a throwaway).
                throwaways: 0,
                drops: 0,
                pulls: 0,
                pullsGood: 0,
                pullsOkay: 0,
                pullsPoor: 0,
                pullsBrick: 0,
                // Pull reception (ARCHITECTURE.md § Point clock and the
                // first touch). A Pickup with pullCatch_flag is the pull
                // caught in the air; a drop with no thrower is a dropped
                // pull, which stays inside `drops` / `turnovers` (it is
                // one) and is broken out here. Letting the pull land and
                // picking it up is neither.
                pullCatches: 0,
                pullDrops: 0
            };
            Object.defineProperty(stats, id, {
                value: entry, writable: true, enumerable: true, configurable: true,
            });
        }
        return stats[id];
    }

    // Resolve a player reference that may be a resolved object ({name, id, ...})
    // or (legacy/live) a bare name string, to a {name, id} pair.
    function resolveRef(ref) {
        if (ref && typeof ref === 'object') {
            return { name: ref.name, id: ref.id || (ref.name ? resolveName(ref.name) : null) };
        }
        if (ref) return { name: ref, id: resolveName(ref) };
        return { name: null, id: null };
    }

    const points = game.points || [];
    points.forEach(point => {
        if (!point.winner) return; // skip in-progress points

        const pointDuration = point.totalPointTime || 0;
        const isWin = point.winner === 'team' || point.winner === Role.TEAM;
        const startedOnO = point.startingPosition === 'offense';

        // Everyone on the field at any moment of the point counts as having
        // played it — a player substituted out after an injury included, as
        // the live counters (game/pointStats.js) have always done — and is
        // credited with their own stretch of its play time
        // (store/pointPlayTime.js: up to the sub, or from it on).
        const counted = new Set();
        everyoneOn(point).forEach(playerName => {
            const id = resolveName(playerName);
            if (counted.has(id)) return;
            counted.add(id);
            // playerName may itself be an id (id-era games) — prefer the
            // resolver's known display name so stats-only rows stay readable.
            const s = ensurePlayer(id, resolveName.nameOf(id) || playerName);
            s.pointsPlayed++;
            s.timePlayed += playTimeFor(point, pointDuration,
                list => (list || []).some(entry => resolveName(entry) === id));
            if (startedOnO) s.pointsPlayedO++;
            else s.pointsPlayedD++;
            if (isWin) {
                s.pointsWon++;
                s.plusMinus++;
                if (startedOnO) s.plusMinusO++;
                else s.plusMinusD++;
            } else {
                s.pointsLost++;
                s.plusMinus--;
                if (startedOnO) s.plusMinusO--;
                else s.plusMinusD--;
            }
        });

        // Count goals, assists, turnovers, completions, hucks, dPlays from events
        (point.possessions || []).forEach(poss => {
            const events = poss.events || [];
            events.forEach((event, idx) => {
                if (event.type === 'Throw') {
                    const thrower = resolveRef(event.thrower);
                    if (thrower.name) {
                        const s = ensurePlayer(thrower.id, thrower.name);
                        s.totalThrows++;
                        s.completions++;
                        if (event.huck_flag) {
                            s.totalHucks++;
                            s.huckCompletions++;
                        }
                    }
                    if (event.score_flag) {
                        const receiver = resolveRef(event.receiver);
                        if (receiver.name) ensurePlayer(receiver.id, receiver.name).goals++;

                        // The assist goes to the explicit assist holder when
                        // one was recorded, else to the thrower (Throw.assist
                        // in store/models.js).
                        const assister = resolveRef(event.assist || event.thrower);
                        if (assister.name) ensurePlayer(assister.id, assister.name).assists++;

                        // Hockey assist. A judged score (recorded through the
                        // Score Attribution dialog) carries the coach's call:
                        // an explicit holder, or noHockeyAssist_flag for
                        // "none". Everything else — legacy games, narrated
                        // scores, direct createThrow paths — falls back to
                        // the previous Throw in this possession, skipping
                        // non-Throw events (Violations etc).
                        if (event.hockeyAssist) {
                            const ha = resolveRef(event.hockeyAssist);
                            if (ha.name) {
                                const s = ensurePlayer(ha.id, ha.name);
                                s.hockeyAssists++;
                                if (event.hockeyAssistHuck_flag) s.huckHockeyAssists++;
                            }
                        } else if (!event.noHockeyAssist_flag) {
                            for (let j = idx - 1; j >= 0; j--) {
                                const prev = events[j];
                                if (prev.type === 'Throw') {
                                    const ha = resolveRef(prev.thrower);
                                    if (ha.name) {
                                        const s = ensurePlayer(ha.id, ha.name);
                                        s.hockeyAssists++;
                                        if (prev.huck_flag) s.huckHockeyAssists++;
                                    }
                                    break;
                                }
                            }
                        }
                    }
                } else if (event.type === 'Turnover') {
                    // Fault attribution: exactly one player is charged, and a
                    // drop goes wholly on the receiver. The throw itself was
                    // good, so a dropped pass touches NOTHING on the thrower —
                    // not the turnover, and not Throws/Hucks either, so it
                    // neither helps nor hurts their Comp%/Huck%. (Their Throws
                    // count is therefore completions + throwaways + stalls,
                    // which can be fewer than the passes they released.)
                    if (event.drop_flag) {
                        const receiver = resolveRef(event.receiver);
                        if (receiver.name) {
                            const s = ensurePlayer(receiver.id, receiver.name);
                            s.turnovers++;
                            s.drops++;
                            // Turnover.isPullDrop, inlined: a drop nobody on
                            // our team threw is the pull (every entry path
                            // credits Unknown Player for a teammate's throw it
                            // cannot attribute). Events here may be plain
                            // deserialized objects without the method.
                            if (!event.thrower) s.pullDrops++;
                        }
                    } else {
                        const thrower = resolveRef(event.thrower);
                        if (thrower.name) {
                            const s = ensurePlayer(thrower.id, thrower.name);
                            s.turnovers++;
                            s.throwaways++;
                            s.totalThrows++;
                            if (event.huck_flag) s.totalHucks++;
                        }
                    }
                } else if (event.type === 'Defense') {
                    const defender = resolveRef(event.defender);
                    if (defender.name) {
                        const s = ensurePlayer(defender.id, defender.name);
                        s.dPlays++;
                        // A Callahan is the point's goal: a D-play and a
                        // score, with no assist (nobody on our team threw
                        // it). The live counters already credit it
                        // (pbpPossession.js, gameScreenEvents.js).
                        if (event.Callahan_flag) s.goals++;
                    }
                } else if (event.type === 'Pull') {
                    const puller = resolveRef(event.puller);
                    if (puller.name) {
                        const s = ensurePlayer(puller.id, puller.name);
                        s.pulls++;
                        // Field mode records a brick via brick_flag without
                        // setting `quality`; the pull dialog sets `quality`.
                        if (event.quality === 'Good Pull') s.pullsGood++;
                        else if (event.quality === 'Okay Pull') s.pullsOkay++;
                        else if (event.quality === 'Poor Pull') s.pullsPoor++;
                        else if (event.quality === 'Brick' || event.brick_flag) s.pullsBrick++;
                    }
                } else if (event.type === 'Pickup') {
                    // The pull caught in the air. A pick-up off the ground —
                    // the pull landed, or the disc after a block / stall /
                    // opponent error — is possession, not a stat.
                    if (event.pullCatch_flag) {
                        const receiver = resolveRef(event.receiver);
                        if (receiver.name) ensurePlayer(receiver.id, receiver.name).pullCatches++;
                    }
                }
            });
        });
    });
}

// Every additive per-player counter accumulateGameStats maintains. Rate
// columns (Comp%, +/- per pt) are recomputed from these sums rather than
// averaged, so a Team row built by sumPlayerStats is correct for both.
const SUMMABLE_STAT_FIELDS = [
    'pointsPlayed', 'timePlayed', 'goals', 'assists',
    'hockeyAssists', 'huckHockeyAssists',
    'completions', 'totalThrows', 'huckCompletions', 'totalHucks',
    'dPlays', 'turnovers', 'throwaways', 'drops', 'plusMinus',
    'pointsPlayedO', 'pointsPlayedD', 'plusMinusO', 'plusMinusD',
    'pointsWon', 'pointsLost',
    'pulls', 'pullsGood', 'pullsOkay', 'pullsPoor', 'pullsBrick',
    'pullCatches', 'pullDrops'
];

/**
 * Sum a list of per-player stats objects into one Team-row stats object.
 * @param {Array<object>} psList
 * @returns {object} stats object with the same summable fields
 */
function sumPlayerStats(psList) {
    const tot = {};
    SUMMABLE_STAT_FIELDS.forEach(f => { tot[f] = 0; });
    (psList || []).forEach(ps => {
        if (!ps) return;
        SUMMABLE_STAT_FIELDS.forEach(f => { tot[f] += ps[f] || 0; });
    });
    return tot;
}

/**
 * Classify a completed point from the tracking team's perspective.
 * @param {object} point - Point with startingPosition, winner, possessions
 * @returns {'break' | 'cleanHold' | 'hold' | 'broken' | 'opponentHold' | 'noScore' | null}
 *   - 'break'        — started on D, we scored
 *   - 'cleanHold'    — started on O, we scored with no turnovers
 *   - 'hold'         — started on O, we scored after at least one turnover
 *   - 'broken'       — started on O, opponent scored
 *   - 'opponentHold' — started on D, opponent scored (we failed to break)
 *   - 'noScore'      — a scrimmage drill rep nobody scored (store/scrimmageRules.js)
 *   - null           — point is not yet complete or data is missing
 */
function classifyPoint(point) {
    if (!point || !point.winner) return null;
    if (point.winner === 'none') return 'noScore';
    const startedOnO = point.startingPosition === 'offense';
    const weWon = point.winner === 'team' || point.winner === Role.TEAM;
    const numPoss = (point.possessions || []).length;

    if (startedOnO && weWon) return numPoss <= 1 ? 'cleanHold' : 'hold';
    if (startedOnO && !weWon) return 'broken';
    if (!startedOnO && weWon) return 'break';
    return 'opponentHold';
}

/** A zeroed team-stats accumulator — the shape getGameTeamStats returns. */
function emptyTeamStats() {
    return {
        breaks: 0, opponentBreaks: 0,
        cleanHolds: 0, dirtyHolds: 0,
        holdOpps: 0, breakOpps: 0, breakPossOpps: 0,
        total: 0,
        sets: {}
    };
}

/** Every numeric key in emptyTeamStats() — `sets` merges structurally instead. */
const TEAM_STAT_COUNTERS = Object.keys(emptyTeamStats()).filter(k => k !== 'sets');

/**
 * Per-set records are keyed `${side}:${label}` so a label a team lists under
 * BOTH offensive and defensive sets stays two separate rows (the denominators
 * mean different things on each side).
 */
function setKey(offensive, label) {
    return `${offensive ? 'o' : 'd'}:${label}`;
}

function ensureSetRecord(sets, offensive, label) {
    const key = setKey(offensive, label);
    if (!sets[key]) {
        sets[key] = {
            label, offensive: !!offensive,
            possessions: 0, stops: 0, breaks: 0, scores: 0
        };
    }
    return sets[key];
}

/** Add one game's per-set records into an accumulating map. */
function mergeSetStats(target, source) {
    Object.keys(source || {}).forEach(key => {
        const src = source[key];
        if (!src) return;
        const dst = ensureSetRecord(target, src.offensive, src.label);
        dst.possessions += src.possessions || 0;
        dst.stops += src.stops || 0;
        dst.breaks += src.breaks || 0;
        dst.scores += src.scores || 0;
    });
    return target;
}

/**
 * Aggregate team-level point classifications for a single game.
 * @param {object} game - Deserialized Game object
 * @returns {object} { breaks, opponentBreaks, cleanHolds, dirtyHolds,
 *                     holdOpps, breakOpps, breakPossOpps, total, sets }
 *   - holdOpps = number of points started on O (chances to hold)
 *   - breakOpps = number of points started on D (chances to break)
 *   - breakPossOpps = number of defensive possessions across all completed
 *     points (a D-point can contain multiple D-possessions if the team
 *     gives the disc back; per-possession break rate is the truer measure
 *     of D-line conversion efficiency)
 *   - opponentBreaks = points we started on O but lost (= got broken)
 *   - sets = per-set possession outcomes, keyed by setKey(); empty {} unless
 *     the team opted into set tracking AND actually tagged possessions, so
 *     every downstream surface stays silent for teams that don't use it.
 *     Each record: { label, offensive, possessions, stops, breaks, scores }
 *       - stops  (D) — possessions where we got the disc back instead of being
 *         scored on. A defensive possession is a stop unless it is the last
 *         possession of a point we lost (that's the one they scored on); a
 *         defensive possession that ends a point we WON is a Callahan, which
 *         is both a stop and a score.
 *       - breaks (D) — credited to the set of the LAST defensive possession of
 *         a won D-point, i.e. the set that produced the stop we scored off.
 *         Only that one gets the credit; earlier sets in the same point keep
 *         their stop but not the break.
 *       - scores (O) — possessions that ended in our goal.
 */
function getGameTeamStats(game) {
    const totals = emptyTeamStats();
    if (!game) return totals;
    (game.points || []).forEach(point => {
        const kind = classifyPoint(point);
        if (!kind) return;
        totals.total++;
        if (point.startingPosition === 'offense') totals.holdOpps++;
        else totals.breakOpps++;

        const possessions = point.possessions || [];
        const weWon = point.winner === 'team' || point.winner === Role.TEAM;
        possessions.forEach((p, i) => {
            if (!p) return;
            const isDefensive = p.offensive === false;
            if (isDefensive) totals.breakPossOpps++;
            if (!p.set) return;
            const rec = ensureSetRecord(totals.sets, !isDefensive, p.set);
            rec.possessions++;
            const isLast = i === possessions.length - 1;
            if (isDefensive) {
                if (!(isLast && !weWon)) rec.stops++;
            } else if (isLast && weWon) {
                rec.scores++;
            }
        });
        if (kind === 'break') {
            // Walk back to the stop we converted and credit that set.
            for (let i = possessions.length - 1; i >= 0; i--) {
                const p = possessions[i];
                if (p && p.offensive === false) {
                    if (p.set) ensureSetRecord(totals.sets, false, p.set).breaks++;
                    break;
                }
            }
        }

        if (kind === 'break') totals.breaks++;
        else if (kind === 'cleanHold') totals.cleanHolds++;
        else if (kind === 'hold') totals.dirtyHolds++;
        else if (kind === 'broken') totals.opponentBreaks++;
    });
    return totals;
}

/**
 * Restrict an already-loaded game list to a phase and/or a single game.
 * Callers that load an event's games once (see loadEventGames) can then switch
 * filters without re-fetching. Both options null/undefined → everything.
 * @param {Array<object>} games
 * @param {object} [options] - { phase: string|null, gameId: string|null }
 * @returns {Array<object>}
 */
function filterGames(games, options = {}) {
    const { phase = null, gameId = null } = options;
    return (games || []).filter(game => {
        if (phase !== undefined && phase !== null && game.phase !== phase) return false;
        if (gameId !== undefined && gameId !== null && game.id !== gameId) return false;
        return true;
    });
}

/**
 * Aggregate player stats across an already-loaded list of games.
 * @param {Array<object>} games
 * @returns {Object} Map of playerId → stats
 */
function getGamesPlayerStats(games) {
    const stats = newStatsMap();
    (games || []).forEach(game => accumulateGameStats(game, stats));
    return stats;
}

/**
 * Aggregate team-level point classifications across an already-loaded list of
 * games. Same shape as getGameTeamStats.
 * @param {Array<object>} games
 */
function getGamesTeamStats(games) {
    const totals = emptyTeamStats();
    (games || []).forEach(game => {
        const g = getGameTeamStats(game);
        TEAM_STAT_COUNTERS.forEach(k => { totals[k] += g[k] || 0; });
        mergeSetStats(totals.sets, g.sets);
    });
    return totals;
}

/**
 * W/L/T record across an already-loaded list of games.
 * @param {Array<object>} games
 * @returns {{ wins: number, losses: number, ties: number }}
 */
function getGamesRecord(games) {
    let wins = 0, losses = 0, ties = 0;
    (games || []).forEach(game => {
        const teamScore = game.scores?.[Role.TEAM] || game.scores?.team || 0;
        const oppScore = game.scores?.[Role.OPPONENT] || game.scores?.opponent || 0;
        if (teamScore > oppScore) wins++;
        else if (oppScore > teamScore) losses++;
        else if (game.gameEndTimestamp) ties++;
    });
    return { wins, losses, ties };
}

/** "v. Storm" — how a single game is labelled in menus and sheet tabs. */
function formatGameLabel(game) {
    const opponent = (game && game.opponent) ? String(game.opponent).trim() : '';
    return opponent ? `v. ${opponent}` : 'v. (unnamed)';
}

/**
 * Render the per-set breakdown as display lines, one per set actually run.
 * Defensive sets read "Zone (D): 8/12 stops, 4 breaks"; offensive sets read
 * "Ho-stack (O): 5/8 scored" — the denominator is possessions tagged with
 * that set, so each line answers "is this set working?" on its own terms.
 *
 * Ordering puts defensive sets first (zone tracking is the v1 use case), then
 * most-used first, then alphabetical so the block is stable across renders.
 *
 * @param {object} sets - the `sets` map off a team-stats object
 * @returns {Array<string>} [] when nothing was tagged — which is every team
 *   that hasn't opted into set tracking, so the block never appears for them.
 */
function formatSetStatsLines(sets) {
    const records = Object.keys(sets || {})
        .map(k => sets[k])
        .filter(r => r && r.possessions > 0);
    if (records.length === 0) return [];
    records.sort((a, b) => {
        if (a.offensive !== b.offensive) return a.offensive ? 1 : -1;
        if (b.possessions !== a.possessions) return b.possessions - a.possessions;
        return String(a.label).localeCompare(String(b.label));
    });
    // Bulleted rather than space-indented: the on-screen container is
    // white-space: pre-line (css/tables.css .team-stats-line), which collapses
    // leading spaces, so a literal indent would show in the xlsx footer but
    // vanish on the stats screen.
    return records.map(r => (
        r.offensive
            ? `• ${r.label} (O): ${r.scores}/${r.possessions} scored`
            : `• ${r.label} (D): ${r.stops}/${r.possessions} stops, ` +
              `${r.breaks} break${r.breaks === 1 ? '' : 's'}`
    ));
}

/**
 * Format a team-stats object as a human-readable summary, one stat per line
 * so the breakdown doesn't wrap mid-stat on narrow phone screens.
 *
 * The per-set block is appended here rather than at each call site so both
 * stats screens and all three xlsx exports pick it up unchanged — they already
 * split this on '\n' (the screens via CSS white-space: pre-line, the exports
 * into footer rows).
 *
 * @param {object} t - team stats from getGameTeamStats / getEventTeamStats
 * @returns {string} newline-separated lines (render with CSS white-space: pre-line)
 */
function formatTeamStatsLine(t) {
    if (!t || t.total === 0) return '';
    const lines = [];
    lines.push(`Breaks: ${t.breaks}/${t.breakOpps} D-point${t.breakOpps === 1 ? '' : 's'}` +
               (t.breakPossOpps > 0
                    ? ` (${t.breaks}/${t.breakPossOpps} D-possession${t.breakPossOpps === 1 ? '' : 's'})`
                    : ''));
    lines.push(`Holds: ${t.cleanHolds} clean + ${t.dirtyHolds} dirty / ${t.holdOpps} O-point${t.holdOpps === 1 ? '' : 's'}`);
    const setLines = formatSetStatsLines(t.sets);
    if (setLines.length > 0) {
        lines.push('By set:');
        setLines.forEach(line => lines.push(line));
    }
    return lines.join('\n');
}

/**
 * Get player stats for a single game.
 * @param {object} game - Deserialized Game object
 * @returns {Object} Map of playerId → stats
 */
function getGamePlayerStats(game) {
    if (!game) return newStatsMap();
    const stats = newStatsMap();
    accumulateGameStats(game, stats);
    return stats;
}

// --- ES-module exports ---
export {
    newStatsMap,
    accumulateGameStats,
    sumPlayerStats,
    classifyPoint,
    getGameTeamStats,
    filterGames,
    getGamesPlayerStats,
    getGamesTeamStats,
    getGamesRecord,
    formatGameLabel,
    formatTeamStatsLine,
    formatSetStatsLines,
    getGamePlayerStats
};
