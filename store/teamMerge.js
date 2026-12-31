/*
 * What an upload of a team stores: the change that was made on this device,
 * next to what other coaches have stored since it last saw the team.
 *
 * The server replaces the stored team with the one it is sent, and the copy on
 * a device can be old: while a game is on it takes over only what was added
 * (followStoredTeam), and a change made without a connection is sent before
 * anything is refreshed. So store/sync.js asks for the stored team before it
 * sends one (withStoredTeam), and what it sends is made here from the two
 * (mergeTeam):
 *
 *   players   everyone on this device's copy, and everyone on the stored team
 *             who was not taken off here.
 *   lines     in the same way: this device's, and the stored ones that were
 *             not deleted here.
 *   the rest  (name, short name, icon, sets, ...) as stored, but for the
 *             settings that were changed here.
 *
 * The two copies do not tell somebody who was taken off here from somebody
 * another coach has added, or an old setting from a new one. So an upload
 * carries a note of what was changed (noteChange), on its item in the queue.
 *
 * Pure: plain data in and out, no queue, no storage, no fetch. Nothing here
 * throws on a stored team of an odd shape: the queue would take a TypeError
 * for a lost connection. Unit-tested in tests/unit/teamMerge.test.mjs.
 */
import { toIdTable } from '../utils/idTable.js';

/**
 * What was changed on a team, for an upload of it.
 * @typedef {object} TeamChanges
 * @property {string[]} fields - the settings, by the name of their field
 * @property {{playerIds: string[], lines: object[]}} removed - who was taken
 *     off, and which lines were deleted. Named as in a team, so that an erase
 *     can clean it like one (store/erasureCleanup.js).
 */

/** The fields that are not settings: merged, or the upload's own. */
const NOT_A_SETTING = new Set(['id', 'updatedAt', 'playerIds', 'lines']);

const asList = value => (Array.isArray(value) ? value : []);
const union = (a, b) => [...new Set([...asList(a), ...asList(b)])];

/** Lines have no id: with the same name and players, two are the same. */
const lineKey = line => JSON.stringify([line?.name, line?.players]);

/**
 * Add a change to the note of an upload. A new upload takes the place of one
 * that still waits, and has to bring what that one was to bring as well.
 * @param {TeamChanges} [before] - the note of the upload that waits, if any
 * @param {Partial<TeamChanges>} [change] - nothing for a player or a line that
 *     was added: those are on this device's copy, which is uploaded in any case
 * @returns {TeamChanges}
 */
function noteChange(before, { fields, removed } = {}) {
    return {
        fields: union(before?.fields, fields),
        removed: {
            playerIds: union(before?.removed?.playerIds, removed?.playerIds),
            // Copies, because an erase cleans the note in place.
            lines: [...asList(before?.removed?.lines), ...asList(removed?.lines)]
                .map(({ name, players }) => ({ name, players: [...asList(players)] })),
        },
    };
}

/**
 * The team to upload.
 * @param {object} here - the team as this device has it (syncTeamToCloud)
 * @param {object} stored - the team as the server has it
 * @param {TeamChanges} changes - what was changed here
 * @param {(playerId: string) => boolean} wasTakenOff - whether a player was
 *     taken off this team here
 * @returns {object} a team with the fields of `here`
 */
function mergeTeam(here, stored, { fields, removed }, wasTakenOff) {
    const team = { ...here };
    for (const field of Object.keys(here)) {
        if (NOT_A_SETTING.has(field) || fields.includes(field)) continue;
        if (stored?.[field] !== undefined) team[field] = stored[field];
    }

    // The stored ones first, so that their order stays the same for everybody.
    team.playerIds = union(asList(stored?.playerIds).filter(id => !wasTakenOff(id)), here.playerIds);

    team.lines = mergeLines(here.lines, stored?.lines, removed.lines);
    return team;
}

/**
 * This device's lines, and the stored ones that were not deleted here; in
 * the same order as above.
 */
function mergeLines(here, stored, deletedHere) {
    const deleted = new Set(deletedHere.map(lineKey));
    const lines = [...asList(stored).filter(line => !deleted.has(lineKey(line))), ...asList(here)];
    return [...new Map(lines.map(line => [lineKey(line), line])).values()];
}

/**
 * The player on this device who is the same person as one on the stored team,
 * under another id: two coaches have each added them, or one has taken them
 * off and added them again. (A roster stored before players had ids gives them
 * a new one on every device, too.) Only the name tells, so there has to be
 * exactly one player of that name here whom the stored team does not list.
 * @param {object[]} roster - the players here
 * @param {{name: string}} player - the one on the stored team
 * @param {Set<string>} storedIds - the ids of everyone on the stored team
 * @returns {object|null}
 */
function samePersonHere(roster, player, storedIds) {
    const found = asList(roster).filter(p => p?.name === player.name && !storedIds.has(p.id));
    return found.length === 1 ? found[0] : null;
}

/** `ids` with `to` in the place of `from`, once. */
const withIdReplaced = (ids, from, to) => union(ids.map(id => (id === from ? to : id)));

/**
 * Give a player another id on a team, in place.
 * @returns {boolean} whether the team listed them under the old one
 */
function replaceIdOnTeam(team, from, to) {
    if (!asList(team?.playerIds).includes(from)) return false;
    team.playerIds = withIdReplaced(team.playerIds, from, to);
    return true;
}

/** The same on an event's roster, with what is set for the player at that event. */
function replaceIdOnEvent(event, from, to) {
    const roster = event?.roster;
    if (!asList(roster?.playerIds).includes(from)) return false;
    roster.playerIds = withIdReplaced(roster.playerIds, from, to);
    const overrides = toIdTable(roster.overrides);
    if (overrides[from]) {
        overrides[to] ??= overrides[from];
        delete overrides[from];
        roster.overrides = overrides;
    }
    return true;
}

/**
 * The same in the list of players a game keeps. That gets a new time: of two
 * such lists the newer one is kept, on the server and on the other coaches'
 * devices (store/scrimmage.js newerSquadDefinition).
 */
function replaceIdInGame(game, from, to, now = new Date()) {
    const snapshot = game?.rosterSnapshot;
    const players = asList(snapshot?.players);
    if (!players.some(p => p?.id === from)) return false;
    snapshot.players = players
        .filter(p => p?.id !== to)
        .map(p => (p?.id === from ? { ...p, id: to } : p));
    snapshot.capturedAt = now.toISOString();
    return true;
}

export {
    noteChange, mergeTeam, mergeLines, samePersonHere, replaceIdOnTeam, replaceIdOnEvent, replaceIdInGame,
};
