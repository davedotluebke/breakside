/*
 * Tables keyed by an id from a document: the per-player stats map
 * (utils/statAccumulator.js), the connections matrix (utils/connections.js),
 * the helpers such tables are made with (utils/idTable.js), the team list's
 * order (store/teamListPrefs.js), and where the screens and the sync layer
 * keep theirs.
 *
 * An id is whatever the document says. One that happens to be spelled like a
 * property every JavaScript object has ("constructor", "toString",
 * "__proto__") must be counted like any other player, team, game or event,
 * must not be found on the table before it is added, and must leave every
 * other object alone.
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

test('the stats of no game are an empty table, not a plain object', () => {
    for (const stats of [getGamePlayerStats(null), getGamePlayerStats(undefined)]) {
        assert.equal(Object.getPrototypeOf(stats), null);
        for (const id of ODD_IDS) assert.equal(stats[id], undefined);
    }
});

// ── utils/idTable.js: the helpers other tables are made with ────────────

const { newIdTable, toIdTable, groupById, ownEntry } = await import('../../utils/idTable.js');
// Every name an ordinary object answers to without having been given it.
const INHERITED = Object.getOwnPropertyNames(Object.prototype);

test('a new table holds no name until it is given one', () => {
    const table = newIdTable();
    assert.equal(Object.getPrototypeOf(table), null);
    for (const name of INHERITED) {
        assert.equal(table[name], undefined, name);
        assert.equal(name in table, false, name);
    }
    assert.deepEqual(Object.keys(table), []);
    assert.equal(JSON.stringify(table), '{}');
});

test('a table made from parsed JSON keeps every entry, under any spelling', () => {
    const before = sharedState();
    // JSON.parse gives "__proto__" as an entry of its own.
    const parsed = JSON.parse('{"Alice-7f3a":{"n":1},"__proto__":{"n":2},"constructor":{"n":3},"toString":{"n":4}}');
    const table = toIdTable(parsed);

    assert.equal(Object.getPrototypeOf(table), null);
    assert.deepEqual(Object.keys(table).sort(), ['Alice-7f3a', '__proto__', 'constructor', 'toString']);
    assert.deepEqual(table['__proto__'], { n: 2 });
    assert.deepEqual(table.constructor, { n: 3 });
    assert.equal(table.hasOwnProperty, undefined);

    // Writing through an entry changes that entry and nothing else.
    table['__proto__'].basePlay = 'x';
    table.constructor.phase = 'y';
    assert.equal({}.basePlay, undefined);
    assert.equal({}.phase, undefined);
    assert.deepEqual(sharedState(), before, 'no other object changed');

    // It still serialises with all four entries.
    assert.deepEqual(Object.keys(JSON.parse(JSON.stringify(table))).sort(),
        ['Alice-7f3a', '__proto__', 'constructor', 'toString']);
});

test('a table made from something that is not a record is empty', () => {
    for (const source of [null, undefined, 'text', 7, ['a', 'b'], true]) {
        assert.deepEqual(Object.keys(toIdTable(source)), [], String(source));
        assert.equal(Object.getPrototypeOf(toIdTable(source)), null);
    }
});

test('grouping files each item under its key, whatever the key is spelled like', () => {
    const before = sharedState();
    const games = [
        { game_id: 'g1', teamId: 'toString' },
        { game_id: 'g2', teamId: 'constructor' },
        { game_id: 'g3', teamId: 'toString' },
        { game_id: 'g4', teamId: '__proto__' },
        { game_id: 'g5', teamId: 'hasOwnProperty' },
        { game_id: 'g6', teamId: 'valueOf' },
        { game_id: 'g7', teamId: 'Team-A-1a2b' },
        { game_id: 'g8' },
    ];
    const byTeam = groupById(games, game => game.teamId || null);

    assert.equal(Object.getPrototypeOf(byTeam), null);
    assert.deepEqual(byTeam.toString.map(g => g.game_id), ['g1', 'g3']);
    assert.deepEqual(byTeam.constructor.map(g => g.game_id), ['g2']);
    assert.deepEqual(byTeam['__proto__'].map(g => g.game_id), ['g4']);
    assert.deepEqual(byTeam.hasOwnProperty.map(g => g.game_id), ['g5']);
    assert.deepEqual(byTeam.valueOf.map(g => g.game_id), ['g6']);
    assert.deepEqual(byTeam['Team-A-1a2b'].map(g => g.game_id), ['g7']);
    assert.deepEqual(byTeam['null'].map(g => g.game_id), ['g8']);
    // A team with no game is absent, so `|| []` gives the caller an empty list.
    for (const name of INHERITED) {
        if (!games.some(g => g.teamId === name)) assert.equal(byTeam[name], undefined, name);
    }
    assert.deepEqual(Object.keys(groupById(null, g => g.teamId)), []);
    assert.deepEqual(sharedState(), before, 'no other object changed');
});

test('reading a plain object by id finds only what it was given', () => {
    const labels = { coach: 'Coach', player: 'Player' };
    assert.equal(ownEntry(labels, 'coach'), 'Coach');
    for (const name of INHERITED) assert.equal(ownEntry(labels, name), undefined, name);
    assert.equal(ownEntry(null, 'coach'), undefined);
    assert.equal(ownEntry('text', 'length'), undefined);
    assert.equal(ownEntry(JSON.parse('{"__proto__":1}'), '__proto__'), 1);
});

// ── The team list's order (store/teamListPrefs.js) ──────────────────────

const { arrangeTeams } = await import('../../store/teamListPrefs.js');

test('a team whose id is spelled like a built-in name is ordered like any other', () => {
    const entry = (id, name) => ({ team: { id, name } });
    const teams = [entry('constructor', 'Team C'), entry('Team-B-1a2b', 'Team B'), entry('toString', 'Team A')];

    // Nothing opened yet: by name. An inherited member must not pass for a
    // time the team was opened.
    const untouched = arrangeTeams(teams, { pinned: [], lastViewed: {} });
    assert.deepEqual(untouched.others.map(e => e.team.name), ['Team A', 'Team B', 'Team C']);

    // Opened: the stored time counts, also for such an id.
    const opened = arrangeTeams(teams, { pinned: [], lastViewed: { constructor: 2000, 'Team-B-1a2b': 1000 } });
    assert.deepEqual(opened.others.map(e => e.team.name), ['Team C', 'Team B', 'Team A']);

    const pinned = arrangeTeams(teams, { pinned: ['toString'], lastViewed: {} });
    assert.deepEqual(pinned.pinned.map(e => e.team.name), ['Team A']);
});

// ── Where the app keeps such tables ─────────────────────────────────────
//
// The modules below build screens or talk to the server, so they are not
// loaded here; what is pinned is that each of their id-keyed tables is made
// with the helpers above and not written as a plain object again.

const { readFileSync } = await import('node:fs');
const { fileURLToPath } = await import('node:url');
const source = path => readFileSync(fileURLToPath(new URL(`../../${path}`, import.meta.url)), 'utf8');

test('the sync layer\'s offline tables are made without a prototype', () => {
    const sync = source('store/sync.js');
    assert.match(sync, /function loadEntityTable\(storageKey\) \{[\s\S]*?return toIdTable\(/);
    for (const table of ['localPlayers', 'localTeams', 'localGames']) {
        assert.ok(!new RegExp(`\\b${table} = \\{\\}`).test(sync), `${table} is reset to a plain object`);
        assert.ok(new RegExp(`\\b${table} = newIdTable\\(\\)`).test(sync), `${table} is reset with newIdTable()`);
    }
    assert.ok(!/JSON\.parse\(stored\) : \{\}/.test(sync), 'a stored table is used as parsed');
});

test('the team list groups games and events in tables without a prototype', () => {
    const list = source('teams/teamList.js');
    assert.match(list, /const gamesByTeamId = groupById\(/);
    assert.match(list, /const gamesByEventId = groupById\(/);
    assert.match(list, /const eventMap = newIdTable\(\)/);
    assert.match(list, /let eventsByTeamId = newIdTable\(\)/);
    assert.match(list, /eventsByTeamId = toIdTable\(/);
    assert.ok(!/(gamesByTeamId|gamesByEventId|eventMap|eventsByTeamId) = \{\}/.test(list));
});

test('the other id-keyed tables of the screens are made the same way', () => {
    assert.match(source('teams/teamSettings.js'), /function readIconCache\(\) \{[\s\S]*?return toIdTable\(/);
    assert.equal(source('teams/teamSettings.js').split('localStorage.getItem(ICON_CACHE_KEY)').length - 1, 1,
        'the icon cache is read in one place, readIconCache()');
    assert.match(source('teams/shareGuest.js'), /playerIdToName = newIdTable\(\)/);
    assert.ok(!/playerIdToName = \{\}/.test(source('teams/shareGuest.js')));
    assert.match(source('teams/eventRoster.js'), /eventRosterOverrides = newIdTable\(\)/);
    assert.ok(!/eventRosterOverrides = \{\}/.test(source('teams/eventRoster.js')));
    assert.match(source('teams/teamMail.js'), /const byPlayer = newIdTable\(\)/);
    for (const table of ['KIND_LABELS', 'LIST_LABELS', 'LIST_BLURBS']) {
        assert.match(source('teams/teamMail.js'), new RegExp(`const ${table} = toIdTable\\(\\{`), table);
    }
    for (const table of ['REASON_LABELS', 'HELD_ADVICE']) {
        assert.match(source('teams/mailReasons.js'), new RegExp(`const ${table} = toIdTable\\(\\{`), table);
    }
});

test('an event share page keeps its games and their stamps in tables without a prototype', () => {
    // Keyed by a game id, and the address can name one (&game=<id>).
    const guest = source('teams/shareGuest.js');
    assert.match(guest, /eventShare = \{[^}]*\bgames: newIdTable\(\), stamps: newIdTable\(\) \}/);
    assert.ok(!/\b(games|stamps): \{\}/.test(guest.replace(/\/\/.*$/gm, '')), 'neither is written as a plain object');
});

test('where a screen has no stats yet, the stand-in is a table without a prototype too', () => {
    // Stats are keyed by a player id and read as stats[player.id]: the empty
    // stand-in must find nothing under any id, like the real table.
    const cases = [
        ['game/selectLine.js', /cachedPanelEventStats = stats \|\| newIdTable\(\)/, /cachedPanelEventStats = \{\}/],
        ['game/selectLine.js', /\.catch\(\(\) => \{ cachedPanelEventStats = newIdTable\(\); \}\)/, /stats \|\| \{\}/],
        ['teams/eventRoster.js', /let eventPlayerStats = newIdTable\(\)/, /eventPlayerStats = \{\}/],
        ['teams/gameSummary.js', /\? getGamePlayerStats\(game\) : newIdTable\(\)/, /getGamePlayerStats\(game\) : \{\}/],
        ['teams/rosterManagement.js', /\? getGamePlayerStats\(currentGame\(\)\) : newIdTable\(\)/, /getGamePlayerStats\(currentGame\(\)\) : \{\}/],
        ['teams/rosterManagement.js', /renderRosterTable\(scope, newIdTable\(\), true\b/, /renderRosterTable\(scope, \{\}, true\b/],
        ['teams/rosterManagement.js', /_rosterStatsCache = \{ key: null, byId: newIdTable\(\) \}/, /byId: \{\}/],
    ];
    for (const [path, wanted, unwanted] of cases) {
        assert.match(source(path), wanted, `${path}: ${wanted}`);
        assert.ok(!unwanted.test(source(path)), `${path}: ${unwanted}`);
    }
    assert.ok(!/Promise\.resolve\(\{\}\)/.test(source('teams/rosterManagement.js')));
    // The stats functions themselves answer with such a table when there is
    // nothing to count.
    assert.equal(source('utils/eventStats.js').split('return newStatsMap()').length - 1, 2);
});
