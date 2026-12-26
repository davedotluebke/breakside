/*
 * Unit tests for store/syncConflicts.js: what the coach is told when two
 * devices' copies of a game diverged, and the record kept of it.
 *
 * The decision itself is the server's (breakside_server/test_game_conflict.py);
 * the whole loop is tests/scenarios/13-offline-team-list.spec.ts.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test, beforeEach } from 'node:test';
import assert from 'node:assert/strict';

const store = new Map();
globalThis.localStorage = {
    getItem: k => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => { store.set(k, String(v)); },
    removeItem: k => { store.delete(k); },
};

const { conflictMessage, otherDeviceMessage, recordSyncConflict, listSyncConflicts, SYNC_CONFLICTS_KEY } =
    await import('../../store/syncConflicts.js');

beforeEach(() => store.clear());

test('message: this device kept names the game and says the other was backed up', () => {
    const text = conflictMessage({ kept: 'incoming', team: 'Sample Team', opponent: 'Rivals' });
    assert.match(text, /^Sample Team vs Rivals was also recorded on another device/);
    assert.match(text, /This device's version .* was kept/);
    assert.match(text, /the other was saved as a backup/);
});

test('message: the other device kept says this one now shows it, and ours was backed up', () => {
    const text = conflictMessage({ kept: 'server', team: 'Sample Team', opponent: 'Rivals' });
    assert.match(text, /recorded more recently on another device/);
    assert.match(text, /shown here now/);
    assert.match(text, /This device's version was saved as a backup/);
});

test('message: without names it still reads', () => {
    assert.match(conflictMessage({ kept: 'server' }), /^This game was recorded more recently/);
    assert.match(conflictMessage(), /^This game /);
});

test('record: newest first, stamped, capped at 20', () => {
    for (let i = 0; i < 25; i++) recordSyncConflict({ gameId: `g${i}`, kept: 'server' });
    const list = listSyncConflicts();
    assert.equal(list.length, 20);
    assert.equal(list[0].gameId, 'g24');
    assert.equal(list[19].gameId, 'g5');
    assert.equal(typeof list[0].reportedAt, 'number');
});

test('record: a corrupt or foreign value reads as empty and is replaced', () => {
    store.set(SYNC_CONFLICTS_KEY, '{not json');
    assert.deepEqual(listSyncConflicts(), []);
    store.set(SYNC_CONFLICTS_KEY, '{"a":1}');
    assert.deepEqual(listSyncConflicts(), []);
    recordSyncConflict({ gameId: 'g', kept: 'incoming' });
    assert.equal(listSyncConflicts().length, 1);
});

test('record: a storage that throws never throws to the caller', () => {
    const real = globalThis.localStorage.setItem;
    globalThis.localStorage.setItem = () => { throw new Error('QuotaExceededError'); };
    const warn = console.warn;
    console.warn = () => {};
    try {
        assert.doesNotThrow(() => recordSyncConflict({ gameId: 'g', kept: 'server' }));
    } finally {
        globalThis.localStorage.setItem = real;
        console.warn = warn;
    }
});

test('other-device message: says where the play came from and that it is shown', () => {
    const text = otherDeviceMessage({});
    assert.match(text, /^This game was updated on another device\./);
    assert.match(text, /now shows the latest play/);
    // Nothing was set aside, so it must not read like the conflict toast.
    assert.doesNotMatch(text, /backup|kept/);
});

test('other-device message: names the score when it changed', () => {
    assert.equal(
        otherDeviceMessage({ scoreChanged: true, us: 7, them: 5 }),
        'This game was updated on another device. The score is now 7\u20135.',
    );
    assert.match(otherDeviceMessage({ scoreChanged: true, us: 0, them: 1 }), /The score is now 0\u20131\./);
});

test('other-device message: no score without a change or without both numbers', () => {
    assert.doesNotMatch(otherDeviceMessage({ scoreChanged: false, us: 7, them: 5 }), /score/);
    assert.doesNotMatch(otherDeviceMessage({ scoreChanged: true, us: 7 }), /score/);
    assert.doesNotMatch(otherDeviceMessage(), /score/);
});
