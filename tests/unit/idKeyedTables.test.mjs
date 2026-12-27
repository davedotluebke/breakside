/*
 * Tables keyed by a player id from a game document: the per-player stats map
 * (utils/statAccumulator.js) and the connections matrix (utils/connections.js).
 *
 * An id is whatever the document says. One that happens to be spelled like a
 * property every JavaScript object has ("constructor", "toString",
 * "__proto__") must be counted like any other player, must not be found on
 * the table before it is added, and must leave every other object alone.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';

// utils/helpers.js publishes window hooks via store/storage.js at import time.
globalThis.window = globalThis;
globalThis.localStorage = { getItem: () => null, setItem: () => {}, removeItem: () => {} };

const { accumulateGameStats, getGamePlayerStats, getGamesPlayerStats, newStatsMap } =
    await import('../../utils/statAccumulator.js');
const { buildConnections, buildConnectionMatrix } = await import('../../utils/connections.js');
// Review the game the way a share guest does: no team of the device's own.
const { setCurrentTeam } = await import('../../store/storage.js');
setCurrentTeam(null);

const ODD_IDS = ['constructor', 'toString', '__proto__', 'hasOwnProperty'];

// Alice..Dana, each under one of the odd ids.
const NAMES = ['Alice', 'Bob', 'Charlie', 'Dana'];
const ROSTER = NAMES.map((name, i) => ({ name, id: ODD_IDS[i] }));
const ref = name => ROSTER.find(p => p.name === name);

function game() {
    const events = [];
    // Each player throws one completed pass to the next; the last one scores.
    NAMES.forEach((name, i) => {
        const next = NAMES[(i + 1) % NAMES.length];
        events.push({ type: 'Throw', thrower: ref(name), receiver: ref(next), score_flag: i === NAMES.length - 1 });
    });
    return {
        team: 'Team A', opponent: 'Team B',
        rosterSnapshot: { players: ROSTER },
        points: [{
            winner: 'team', startingPosition: 'offense', totalPointTime: 60000,
            players: ROSTER.map(p => p.id),
            possessions: [{ offensive: true, events }],
        }],
    };
}

/** Everything reachable from the shared prototype, to compare before and after. */
function sharedState() {
    return {
        objectKeys: Object.getOwnPropertyNames(Object.prototype).sort(),
        functionKeys: Object.getOwnPropertyNames(Function.prototype).sort(),
        objectStatics: Object.getOwnPropertyNames(Object).sort(),
        toStringKeys: Object.getOwnPropertyNames(Object.prototype.toString).sort(),
        hasOwnKeys: Object.getOwnPropertyNames(Object.prototype.hasOwnProperty).sort(),
    };
}

test('the stats map counts players whose ids are spelled like built-in properties', () => {
    const before = sharedState();
    const stats = getGamePlayerStats(game());

    assert.deepEqual(Object.keys(stats).sort(), [...ODD_IDS].sort());
    for (const p of ROSTER) {
        const s = stats[p.id];
        assert.equal(s.name, p.name);
        assert.equal(s.pointsPlayed, 1, `${p.name} played the point`);
        assert.equal(s.completions, 1, `${p.name} completed one pass`);
    }
    assert.equal(stats[ref('Dana').id].assists, 1);
    assert.equal(stats[ref('Alice').id].goals, 1);

    assert.deepEqual(sharedState(), before, 'no other object changed');
    assert.equal({}.pointsPlayed, undefined);
});

test('a fresh stats map holds nothing until a player is added', () => {
    const stats = newStatsMap();
    for (const id of ODD_IDS) assert.equal(stats[id], undefined);
    assert.deepEqual(Object.keys(getGamesPlayerStats([])), []);
    assert.equal(getGamesPlayerStats([])['constructor'], undefined);
});

test('a caller\'s own plain object works as the stats map, with the same result', () => {
    const before = sharedState();
    const stats = {};
    accumulateGameStats(game(), stats);
    accumulateGameStats(game(), stats);   // a second game adds to the same entries

    assert.deepEqual(Object.keys(stats).sort(), [...ODD_IDS].sort());
    for (const p of ROSTER) {
        assert.equal(stats[p.id].name, p.name);
        assert.equal(stats[p.id].pointsPlayed, 2);
    }
    assert.equal(Object.getPrototypeOf(stats), Object.prototype, 'the map is still the caller\'s plain object');
    assert.deepEqual(sharedState(), before, 'no other object changed');
});

test('the connections matrix finds each pair under ids spelled like built-in properties', () => {
    const before = sharedState();
    const conn = buildConnections(game());
    const m = buildConnectionMatrix(conn);

    assert.equal(conn.pairs.length, NAMES.length);
    NAMES.forEach((name, i) => {
        const next = NAMES[(i + 1) % NAMES.length];
        const pair = m.cells[ref(name).id][ref(next).id];
        assert.equal(pair.throwerName, name);
        assert.equal(pair.receiverName, next);
        assert.equal(pair.completions, 1);
    });
    // A pair nobody threw is absent, not something inherited.
    assert.equal(m.cells[ref('Alice').id][ref('Dana').id], undefined);
    assert.equal(m.cells['Nobody-0000'], undefined);

    assert.deepEqual(sharedState(), before, 'no other object changed');
});
