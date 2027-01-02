/*
 * Unit tests for what an upload of a team stores (store/teamMerge.js).
 *
 * A device's copy of a team can be old, and the server replaces the stored
 * team with what it is sent. What these pin: an upload brings the change that
 * was made here, and nothing else on the stored team gets lost with it.
 *
 * The same through the app, with two coaches and a game that is on:
 * tests/scenarios/48-team-upload.spec.ts.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';

import {
    noteChange, mergeTeam, samePersonHere, replaceIdOnTeam, replaceIdOnEvent, replaceIdInGame,
} from '../../store/teamMerge.js';

const ALICE = 'Alice-a1a1';
const BOB = 'Bob-b0b0';
const DANA = 'Dana-d0d0';
const OMAR = 'Omar-0a0a';

const line = (name, ...players) => ({ name, players, lastUsed: null });

/** A team as an upload carries it (store/sync.js syncTeamToCloud). */
const team = (changes = {}) => ({
    id: 'Riverside-aa11',
    name: 'Riverside',
    playerIds: [ALICE, BOB],
    lines: [line('Handlers', 'Alice')],
    createdAt: '2026-05-01T10:00:00.000Z',
    updatedAt: '2026-05-01T10:00:00.000Z',
    teamSymbol: 'RIV',
    iconUrl: null,
    setsEnabled: false,
    sets: { offensive: [], defensive: [] },
    ...changes,
});

/** The upload of `here` after `change`, with nobody else taken off this session. */
function upload(here, stored, change) {
    const changes = noteChange(undefined, change);
    return mergeTeam(here, stored, changes, id => changes.removed.playerIds.includes(id));
}

// ── players ─────────────────────────────────────────────────────────────

test('a player added here joins the ones another coach has added', () => {
    const merged = upload(team({ playerIds: [ALICE, BOB, OMAR] }), team({ playerIds: [ALICE, BOB, DANA] }));
    assert.deepEqual(merged.playerIds, [ALICE, BOB, DANA, OMAR]);
});

test('a player taken off here is left off, and nobody else', () => {
    const merged = upload(
        team({ playerIds: [ALICE] }), team({ playerIds: [ALICE, BOB, DANA] }), { removed: { playerIds: [BOB] } });
    assert.deepEqual(merged.playerIds, [ALICE, DANA]);
});

test('a player who was taken off here and is back on this copy is on the team', () => {
    const merged = mergeTeam(team(), team(), noteChange(), id => id === BOB);
    assert.deepEqual(merged.playerIds, [ALICE, BOB]);
});

// ── lines ───────────────────────────────────────────────────────────────

test('a line made here joins the ones another coach has made', () => {
    const merged = upload(
        team({ lines: [line('Handlers', 'Alice'), line('Deep', 'Bob')] }),
        team({ lines: [line('Handlers', 'Alice'), line('Zone', 'Alice', 'Bob')] }));
    assert.deepEqual(merged.lines.map(l => l.name), ['Handlers', 'Zone', 'Deep']);
});

test('a line deleted here is left out, and no other of its name', () => {
    const merged = upload(
        team({ lines: [] }),
        team({ lines: [line('Handlers', 'Alice'), line('Handlers', 'Alice', 'Bob')] }),
        { removed: { lines: [line('Handlers', 'Alice')] } });
    assert.deepEqual(merged.lines, [line('Handlers', 'Alice', 'Bob')]);
});

test('a line deleted and made again is there', () => {
    const merged = upload(team(), team(), { removed: { lines: [line('Handlers', 'Alice')] } });
    assert.deepEqual(merged.lines, [line('Handlers', 'Alice')]);
});

// ── settings ────────────────────────────────────────────────────────────

test('a setting changed here is stored, and the others stay as stored', () => {
    const merged = upload(
        team({ setsEnabled: true, sets: { offensive: ['Vert'], defensive: [] } }),
        team({ name: 'Riverside Ultimate', teamSymbol: 'RTT', iconUrl: 'data:image/png;base64,AAAA' }),
        { fields: ['setsEnabled', 'sets'] });
    assert.equal(merged.setsEnabled, true);
    assert.deepEqual(merged.sets, { offensive: ['Vert'], defensive: [] });
    assert.equal(merged.name, 'Riverside Ultimate');
    assert.equal(merged.teamSymbol, 'RTT');
    assert.equal(merged.iconUrl, 'data:image/png;base64,AAAA');
});

test('a setting that was emptied is a change like any other', () => {
    assert.equal(upload(team({ teamSymbol: null }), team(), { fields: ['teamSymbol'] }).teamSymbol, null);
    assert.equal(upload(team({ iconUrl: 'data:old' }), team({ iconUrl: null })).iconUrl, null);
});

test('a setting the stored team does not have is the one from here', () => {
    const { sets, ...older } = team();
    assert.deepEqual(upload(team({ sets: { offensive: ['Vert'], defensive: [] } }), older).sets,
        { offensive: ['Vert'], defensive: [] });
});

test('the upload has the time it was made, and the fields of this version of the app', () => {
    const merged = upload(team({ updatedAt: '2026-05-02T10:00:00.000Z' }), team({ createdBy: 'somebody' }));
    assert.equal(merged.updatedAt, '2026-05-02T10:00:00.000Z');
    assert.deepEqual(Object.keys(merged), Object.keys(team()));
});

test('neither copy is changed', () => {
    const here = team({ playerIds: [ALICE, OMAR] });
    const stored = team({ playerIds: [ALICE, DANA], lines: [line('Zone', 'Dana')] });
    const before = JSON.stringify([here, stored]);
    upload(here, stored, { fields: ['name'] });
    assert.equal(JSON.stringify([here, stored]), before);
});

test('a stored team of an odd shape does not stop the upload', () => {
    for (const stored of [null, {}, 'team', { playerIds: null, lines: {} }, { playerIds: [null], lines: [null] }]) {
        const merged = upload(team(), stored);
        assert.ok(merged.playerIds.includes(ALICE) && merged.playerIds.includes(BOB), JSON.stringify(stored));
        assert.ok(merged.lines.some(l => l?.name === 'Handlers'), JSON.stringify(stored));
        assert.equal(merged.name, 'Riverside');
    }
});

// ── the note ────────────────────────────────────────────────────────────

test('an upload that replaces a waiting one brings the changes of both', () => {
    const first = noteChange(undefined, { fields: ['teamSymbol'], removed: { playerIds: [BOB] } });
    const second = noteChange(first, { fields: ['sets', 'teamSymbol'], removed: { lines: [line('Zone', 'Bob')] } });
    assert.deepEqual(second, {
        fields: ['teamSymbol', 'sets'],
        removed: { playerIds: [BOB], lines: [{ name: 'Zone', players: ['Bob'] }] },
    });
    assert.deepEqual(noteChange(second), second);
});

// ── one person under two ids ────────────────────────────────────────────

test('the same person is the one player of that name whom the stored team does not list', () => {
    const here = [{ id: ALICE, name: 'Alice' }, { id: 'Dana-1111', name: 'Dana' }];
    const stored = new Set([ALICE, DANA]);
    assert.equal(samePersonHere(here, { name: 'Dana' }, stored), here[1]);
    assert.equal(samePersonHere(here, { name: 'Omar' }, stored), null);
    // Two of that name, or one who is on the stored team, too: it could be anybody.
    assert.equal(samePersonHere([...here, { id: 'Dana-2222', name: 'Dana' }], { name: 'Dana' }, stored), null);
    assert.equal(samePersonHere([{ id: ALICE, name: 'Alice' }], { name: 'Alice' }, stored), null);
});

test('a new id takes the place of the old one on the team, once', () => {
    const t = team({ playerIds: [ALICE, 'Dana-1111', BOB] });
    assert.equal(replaceIdOnTeam(t, 'Dana-1111', DANA), true);
    assert.deepEqual(t.playerIds, [ALICE, DANA, BOB]);
    assert.equal(replaceIdOnTeam(t, 'Dana-1111', DANA), false);

    const both = team({ playerIds: ['Dana-1111', DANA] });
    replaceIdOnTeam(both, 'Dana-1111', DANA);
    assert.deepEqual(both.playerIds, [DANA]);
});

test('an event keeps what is set for the player there', () => {
    const event = { roster: { playerIds: [ALICE, 'Dana-1111'], overrides: { 'Dana-1111': { position: 'handler' } } } };
    assert.equal(replaceIdOnEvent(event, 'Dana-1111', DANA), true);
    assert.deepEqual(event.roster.playerIds, [ALICE, DANA]);
    assert.deepEqual({ ...event.roster.overrides }, { [DANA]: { position: 'handler' } });
    assert.equal(replaceIdOnEvent({ roster: { playerIds: [ALICE] } }, 'Dana-1111', DANA), false);
});

test("a game's list of players gets the new id, and a new time", () => {
    const game = {
        rosterSnapshot: {
            players: [{ id: ALICE, name: 'Alice' }, { id: 'Dana-1111', name: 'Dana', number: '22' }],
            capturedAt: '2026-05-01T10:00:00.000Z',
        },
    };
    assert.equal(replaceIdInGame(game, 'Dana-1111', DANA, new Date('2026-05-01T11:00:00.000Z')), true);
    assert.deepEqual(game.rosterSnapshot.players, [{ id: ALICE, name: 'Alice' }, { id: DANA, name: 'Dana', number: '22' }]);
    assert.equal(game.rosterSnapshot.capturedAt, '2026-05-01T11:00:00.000Z');
    assert.equal(replaceIdInGame(game, 'Dana-1111', DANA), false);
    assert.equal(game.rosterSnapshot.capturedAt, '2026-05-01T11:00:00.000Z');
});

test('where there is no event and no game, there is nothing to replace', () => {
    for (const nothing of [null, undefined, {}, { roster: null }, { rosterSnapshot: null }]) {
        assert.equal(replaceIdOnTeam(nothing, BOB, DANA), false);
        assert.equal(replaceIdOnEvent(nothing, BOB, DANA), false);
        assert.equal(replaceIdInGame(nothing, BOB, DANA), false);
    }
});
