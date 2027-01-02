/*
 * Unit tests pinning the post-erasure local cleanup (store/erasureCleanup.js).
 *
 * The failure this exists to prevent: a coach erases a player, and a stale
 * queue item on their device keeps trying to re-POST that person forever. The
 * server refuses it (410), so nothing is resurrected — but the retried payload
 * carries the erased name, sitting in localStorage, which is exactly what the
 * coach asked to be rid of.
 *
 * The opposite failure is asserted too, and matters more: nothing here may
 * throw away a coach's unsynced work. A queued game is a tournament that never
 * reached the cloud.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';

import {
    stripPlayerFromTeamRecord,
    stripPlayerFromEventRecord,
    purgePlayerFromQueue,
    purgeTeamFromQueue,
    dropFromEntityMap,
    purgeDeadLetter,
} from '../../store/erasureCleanup.js';

// ── fixtures ────────────────────────────────────────────────────────────

const ALICE = 'Alice-7f3a';
const BOB = 'Bob-1c2d';
const NORA = 'Nora-5e6f';

/** A team shaped like the real serialized payload (store/storage.js serializeTeam). */
function team(overrides = {}) {
    return {
        id: 'Riverside-aa11',
        name: 'Riverside',
        playerIds: [ALICE, BOB],
        teamRoster: [
            { id: ALICE, name: 'Alice', number: '7' },
            { id: BOB, name: 'Bob', number: '3' },
        ],
        // lines[].players holds display strings: IDs in modern data, bare names
        // in older data. Both have to go.
        lines: [
            { name: 'O', players: [ALICE, BOB] },
            { name: 'D', players: ['Alice', 'Bob'] },
        ],
        ...overrides,
    };
}

/**
 * A tournament event as it is queued (store/storage.js serializeTournamentEvent):
 * its people are under `roster`, as a list of IDs, a table of settings by
 * player ID, and the records of the pickup players.
 */
function tournamentEvent(roster = {}) {
    return {
        id: 'Regionals-9k2m',
        name: 'Regionals',
        teamId: 'Riverside-aa11',
        status: 'open',
        defaults: { alternateGenderRatio: 'No', alternateGenderPulls: false, playersPerSide: 7 },
        roster: {
            playerIds: [ALICE, BOB],
            pickupPlayers: [{ id: NORA, name: 'Nora', gender: 'FMP', number: '12' }],
            overrides: { [ALICE]: { position: 'handler' }, [BOB]: { defaultLine: 'D' } },
            ...roster,
        },
        gameIds: ['g-1'],
        phases: ['Day 1'],
        createdAt: '2026-12-01T10:00:00.000Z',
        updatedAt: '2026-12-01T10:00:00.000Z',
    };
}

// ── stripPlayerFromTeamRecord ───────────────────────────────────────────

test('strips the player from playerIds, roster and ID-keyed lines', () => {
    const t = team();
    assert.equal(stripPlayerFromTeamRecord(t, ALICE, 'Alice'), true);

    assert.deepEqual(t.playerIds, [BOB]);
    assert.deepEqual(t.teamRoster.map(p => p.id), [BOB]);
    assert.deepEqual(t.lines[0].players, [BOB]);
});

test('strips name-keyed line entries only when the name is supplied', () => {
    const withName = team();
    stripPlayerFromTeamRecord(withName, ALICE, 'Alice');
    assert.deepEqual(withName.lines[1].players, ['Bob']);

    // No name given: the ID-keyed line is cleaned, the legacy name-keyed one is
    // left alone rather than guessed at.
    const withoutName = team();
    stripPlayerFromTeamRecord(withoutName, ALICE);
    assert.deepEqual(withoutName.lines[0].players, [BOB]);
    assert.deepEqual(withoutName.lines[1].players, ['Alice', 'Bob']);
});

test('matches the nickname as well as the name — the app renders nickname || name', () => {
    // A line stored while the roster displayed her nickname.
    const t = team({ lines: [{ name: 'O', players: ['Ali', 'Bob'] }] });
    // Name alone misses it: this is the bug the nickname pass exists to fix.
    const nameOnly = team({ lines: [{ name: 'O', players: ['Ali', 'Bob'] }] });
    stripPlayerFromTeamRecord(nameOnly, ALICE, 'Alice');
    assert.deepEqual(nameOnly.lines[0].players, ['Ali', 'Bob']);

    assert.equal(stripPlayerFromTeamRecord(t, ALICE, ['Alice', 'Ali']), true);
    assert.deepEqual(t.lines[0].players, ['Bob']);
});

test('leaves a team that never had the player untouched, and reports no change', () => {
    const t = team({ playerIds: [BOB], teamRoster: [{ id: BOB, name: 'Bob' }], lines: [] });
    assert.equal(stripPlayerFromTeamRecord(t, ALICE, 'Alice'), false);
    assert.deepEqual(t.playerIds, [BOB]);
});

test('survives malformed teams instead of throwing mid-cleanup', () => {
    assert.equal(stripPlayerFromTeamRecord(null, ALICE), false);
    assert.equal(stripPlayerFromTeamRecord({}, ALICE), false);
    assert.equal(stripPlayerFromTeamRecord({ playerIds: null, lines: [null] }, ALICE), false);
    assert.equal(stripPlayerFromTeamRecord(team(), ''), false);
});

// ── stripPlayerFromEventRecord ──────────────────────────────────────────

test('strips the player from an event roster and from the settings filed under their ID', () => {
    const event = tournamentEvent();
    assert.equal(stripPlayerFromEventRecord(event, ALICE, 'Alice'), true);

    assert.deepEqual(event.roster.playerIds, [BOB]);
    assert.deepEqual(Object.keys(event.roster.overrides), [BOB]);
    // Nobody else's entry is touched, and neither is the rest of the event.
    assert.deepEqual(event.roster.pickupPlayers.map(p => p.id), [NORA]);
    assert.deepEqual(event.gameIds, ['g-1']);
    assert.doesNotMatch(JSON.stringify(event), /Alice/);
});

test('strips a pickup player, whose record is in the event itself', () => {
    const event = tournamentEvent();
    assert.equal(stripPlayerFromEventRecord(event, NORA, 'Nora'), true);

    assert.deepEqual(event.roster.pickupPlayers, []);
    assert.deepEqual(event.roster.playerIds, [ALICE, BOB]);
    assert.doesNotMatch(JSON.stringify(event), /Nora/);
});

test('a pickup record with an ID goes by the ID, one without goes by the name', () => {
    // Another Alice came as a pickup player. Her record has its own ID, so
    // erasing the Alice of the team does not take her.
    const event = tournamentEvent({
        pickupPlayers: [
            { id: 'Alice-0b0b', name: 'Alice', gender: 'FMP', number: '4' },
            { name: 'Alice', gender: 'FMP', number: '9' },
            { name: 'Nora', gender: 'FMP', number: '12' },
        ],
    });
    assert.equal(stripPlayerFromEventRecord(event, ALICE, ['Alice', 'Ali']), true);

    assert.deepEqual(event.roster.pickupPlayers, [
        { id: 'Alice-0b0b', name: 'Alice', gender: 'FMP', number: '4' },
        { name: 'Nora', gender: 'FMP', number: '12' },
    ]);
});

test('a name never takes an entry out of the list of IDs', () => {
    // A player whose ID is spelled like the erased player's name is somebody else.
    const event = tournamentEvent({ playerIds: ['Alice', BOB], overrides: { Alice: { position: 'cutter' } } });
    assert.equal(stripPlayerFromEventRecord(event, ALICE, 'Alice'), false);
    assert.deepEqual(event.roster.playerIds, ['Alice', BOB]);
    assert.deepEqual(Object.keys(event.roster.overrides), ['Alice']);
});

test('finds the settings in a table without a prototype, as the app keeps them', () => {
    const overrides = Object.create(null);
    overrides[ALICE] = { position: 'handler' };
    const event = tournamentEvent({ overrides });
    assert.equal(stripPlayerFromEventRecord(event, ALICE), true);
    assert.deepEqual(Object.keys(event.roster.overrides), []);
});

test('leaves an event that never had the player untouched, and reports no change', () => {
    const event = tournamentEvent({ playerIds: [BOB], overrides: {} });
    const before = JSON.stringify(event);
    assert.equal(stripPlayerFromEventRecord(event, ALICE, 'Alice'), false);
    assert.equal(JSON.stringify(event), before);
});

test('survives malformed events instead of throwing mid-cleanup', () => {
    assert.equal(stripPlayerFromEventRecord(null, ALICE), false);
    assert.equal(stripPlayerFromEventRecord({}, ALICE), false);
    assert.equal(stripPlayerFromEventRecord({ roster: null }, ALICE), false);
    assert.equal(stripPlayerFromEventRecord({ roster: 'everyone' }, ALICE), false);
    assert.equal(stripPlayerFromEventRecord(
        { roster: { playerIds: 'all', pickupPlayers: [null, 'Alice'], overrides: [] } }, ALICE, 'Alice'), false);
    assert.equal(stripPlayerFromEventRecord(tournamentEvent(), ''), false);
});

// ── purgePlayerFromQueue ────────────────────────────────────────────────

test('drops the erased player own queued write — the re-POST that would 410', () => {
    const queue = [
        { type: 'player', action: 'update', id: ALICE, data: { name: 'Alice' } },
        { type: 'player', action: 'update', id: BOB, data: { name: 'Bob' } },
    ];
    const result = purgePlayerFromQueue(queue, ALICE, 'Alice');

    assert.equal(result.dropped, 1);
    assert.deepEqual(result.queue.map(i => i.id), [BOB]);
});

test('scrubs the player out of queued team and event payloads without dropping them', () => {
    const queue = [
        { type: 'team', action: 'update', id: 'Riverside-aa11', data: team() },
        { type: 'event', action: 'update', id: 'Regionals-9k2m', data: tournamentEvent() },
    ];
    const result = purgePlayerFromQueue(queue, ALICE, 'Alice');

    // Both survive — the rest of each update is legitimate work.
    assert.equal(result.queue.length, 2);
    assert.equal(result.dropped, 0);
    assert.equal(result.scrubbed, 2);
    assert.deepEqual(result.queue[0].data.playerIds, [BOB]);
    assert.deepEqual(result.queue[1].data.roster.playerIds, [BOB]);
    assert.deepEqual(Object.keys(result.queue[1].data.roster.overrides), [BOB]);
    // And the name is genuinely gone from the payload that stays on the device.
    assert.equal(JSON.stringify(result.queue).includes('Alice'), false);
});

test('scrubs the player out of the note of what was removed from a team', () => {
    // Taken off the team here before they were erased, and the upload that
    // says so still waits. The player's id has their name in it.
    const queue = [{
        type: 'team', id: 'Riverside-aa11', data: team({ playerIds: [BOB], teamRoster: [], lines: [] }),
        changes: { fields: [], removed: { playerIds: [ALICE], lines: [{ name: 'O', players: ['Alice', 'Bob'] }] } },
    }];
    const out = purgePlayerFromQueue(queue, ALICE, 'Alice');

    assert.equal(out.scrubbed, 1);
    assert.doesNotMatch(JSON.stringify(out.queue), /Alice/);
    // The server took the player out of that line as well, so it is found.
    assert.deepEqual(out.queue[0].changes.removed.lines, [{ name: 'O', players: ['Bob'] }]);
});

test('never drops a queued game — unsynced work outranks a local tidy-up', () => {
    const queue = [
        { type: 'game', action: 'update', id: 'g-1', data: { teamId: 'Riverside-aa11' } },
        { type: 'player', action: 'update', id: ALICE, data: {} },
    ];
    const result = purgePlayerFromQueue(queue, ALICE, 'Alice');

    assert.deepEqual(result.queue.map(i => i.type), ['game']);
    // Reported, so the receipt can say the server will scrub them on arrival.
    assert.equal(result.queuedGames, 1);
});

test('an empty or absent queue is not an error', () => {
    assert.deepEqual(purgePlayerFromQueue([], ALICE).queue, []);
    assert.deepEqual(purgePlayerFromQueue(undefined, ALICE).queue, []);
    assert.equal(purgePlayerFromQueue(null, ALICE).dropped, 0);
});

// ── purgeTeamFromQueue ──────────────────────────────────────────────────

test('drops the team, its listed games, and its events', () => {
    const queue = [
        { type: 'team', action: 'update', id: 'Riverside-aa11', data: {} },
        { type: 'game', action: 'update', id: 'g-1', data: {} },
        { type: 'event', action: 'update', id: 'e-1', data: { teamId: 'Riverside-aa11' } },
        { type: 'team', action: 'update', id: 'Other-bb22', data: {} },
        { type: 'game', action: 'update', id: 'g-9', data: { teamId: 'Other-bb22' } },
    ];
    const result = purgeTeamFromQueue(queue, 'Riverside-aa11', ['g-1']);

    assert.equal(result.dropped, 3);
    assert.deepEqual(result.queue.map(i => i.id), ['Other-bb22', 'g-9']);
});

test('catches a game the caller could not name, via its payload teamId', () => {
    const queue = [
        { type: 'game', action: 'update', id: 'g-unlisted', data: { teamId: 'Riverside-aa11' } },
    ];
    // gameIds is empty — this device queued a game the caller never listed.
    const result = purgeTeamFromQueue(queue, 'Riverside-aa11', []);
    assert.equal(result.dropped, 1);
    assert.deepEqual(result.queue, []);
});

test('leaves another team entirely alone', () => {
    const queue = [
        { type: 'team', action: 'update', id: 'Other-bb22', data: {} },
        { type: 'game', action: 'update', id: 'g-9', data: { teamId: 'Other-bb22' } },
        { type: 'player', action: 'update', id: ALICE, data: {} },
    ];
    const result = purgeTeamFromQueue(queue, 'Riverside-aa11', []);
    assert.equal(result.dropped, 0);
    assert.equal(result.queue.length, 3);
});

// ── dropFromEntityMap ───────────────────────────────────────────────────

test('drops matching entries from an offline entity cache', () => {
    const localGames = {
        'g-1': { teamId: 'Riverside-aa11' },
        'g-2': { teamId: 'Other-bb22' },
    };
    const removed = dropFromEntityMap(
        localGames, (id, g) => g.teamId === 'Riverside-aa11');

    assert.equal(removed, 1);
    assert.deepEqual(Object.keys(localGames), ['g-2']);
});

test('a missing entity map is not an error', () => {
    assert.equal(dropFromEntityMap(null, () => true), 0);
    assert.equal(dropFromEntityMap(undefined, () => true), 0);
});

// ── purgeDeadLetter ─────────────────────────────────────────────────────

test('drops quarantined payloads for the erased player', () => {
    const entries = [
        { type: 'player', id: ALICE, data: { name: 'Alice' } },
        { type: 'player', id: BOB, data: { name: 'Bob' } },
    ];
    const result = purgeDeadLetter(entries, { playerId: ALICE });

    assert.equal(result.dropped, 1);
    assert.equal(JSON.stringify(result.entries).includes('Alice'), false);
});

test('cleans the erased player out of a set-aside team or event, and keeps the upload', () => {
    // Never sent again, so the server never cleans these: without this they
    // list the player until the device is signed out.
    const entries = [
        { type: 'team', id: 'Riverside-aa11', data: team(), retryCount: 5,
          changes: { fields: [], removed: { playerIds: [ALICE], lines: [] } } },
        { type: 'event', id: 'Regionals-9k2m', data: tournamentEvent(), retryCount: 5 },
        { type: 'player', id: BOB, data: { name: 'Bob' }, retryCount: 5 },
    ];
    const result = purgeDeadLetter(entries, { playerId: ALICE, playerNames: ['Alice'] });

    // Still three: what else each upload holds is work that never reached the
    // server, and a sign-out still asks about it.
    assert.equal(result.dropped, 0);
    assert.equal(result.scrubbed, 2);
    assert.deepEqual(result.entries.map(e => e.id), ['Riverside-aa11', 'Regionals-9k2m', BOB]);
    assert.deepEqual(result.entries[0].data.playerIds, [BOB]);
    assert.deepEqual(result.entries[0].changes.removed.playerIds, []);
    assert.deepEqual(result.entries[1].data.roster.playerIds, [BOB]);
    assert.doesNotMatch(JSON.stringify(result.entries), /Alice/);
});

test('reports nothing cleaned when no set-aside upload lists the player', () => {
    const entries = [
        { type: 'team', id: 'Riverside-aa11', data: team({ playerIds: [BOB], teamRoster: [], lines: [] }) },
        { type: 'event', id: 'Regionals-9k2m', data: tournamentEvent({ playerIds: [BOB], overrides: {} }) },
    ];
    const result = purgeDeadLetter(entries, { playerId: ALICE, playerNames: ['Alice'] });
    assert.equal(result.dropped, 0);
    assert.equal(result.scrubbed, 0);
});

test('leaves a set-aside game as it is', () => {
    // As in the queue: a game that did not reach the server is not rewritten here.
    const game = { type: 'game', id: 'g-1', data: { teamId: 'Riverside-aa11', rosterSnapshot: { players: [{ id: ALICE, name: 'Alice' }] } } };
    const result = purgeDeadLetter([game], { playerId: ALICE, playerNames: ['Alice'] });
    assert.equal(result.dropped, 0);
    assert.equal(result.scrubbed, 0);
    assert.deepEqual(result.entries, [game]);
});

test('drops quarantined payloads for the erased team, its games and its events', () => {
    const entries = [
        { type: 'team', id: 'Riverside-aa11', data: {} },
        { type: 'event', id: 'e-1', data: { teamId: 'Riverside-aa11' } },
        { type: 'game', id: 'g-1', data: {} },
        { type: 'team', id: 'Other-bb22', data: {} },
    ];
    const result = purgeDeadLetter(entries, { teamId: 'Riverside-aa11', gameIds: ['g-1'] });

    assert.equal(result.dropped, 3);
    assert.deepEqual(result.entries.map(e => e.id), ['Other-bb22']);
});

test('an empty dead-letter list is not an error', () => {
    assert.deepEqual(purgeDeadLetter([], { playerId: ALICE }).entries, []);
    assert.equal(purgeDeadLetter(undefined, {}).dropped, 0);
    assert.equal(purgeDeadLetter([{ type: 'player', id: ALICE }], {}).dropped, 0);
});
