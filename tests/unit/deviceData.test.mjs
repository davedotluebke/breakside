/*
 * Whose data this device holds, and what goes when it changes hands
 * (auth/deviceData.js).
 *
 * Both directions are destructive. Too eager, and a coach loses games that
 * never reached the server; too lazy, and the next coach at a shared tablet
 * is shown the last one's rosters. Each rule of the module is held here from
 * both sides, over a plain stand-in for localStorage.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

import {
    makeDeviceData, onArrival, takeOverQuestion, leaveQuestion, storedChanges, waitingElsewhere, aboutSetAside,
    isNobodys,
    OWNER_KEY, NOBODY, LOCAL_DATA_KEYS, LEGACY_DATA_KEYS, PERSONAL_KEYS, SYNC_QUEUE_KEY, DEAD_LETTER_KEY,
    CLIPS_DATABASE, CLIPS_USED_KEY, SETTINGS_KEY, KEEP_CLIPS_SETTING,
} from '../../auth/deviceData.js';
import { makeSignOutBackup, SIGNOUT_BACKUP_KEY } from '../../auth/signOutBackup.js';
import { TEAM_LIST_PREFS_KEY } from '../../store/teamListPrefs.js';
import { SYNC_CONFLICTS_KEY } from '../../store/syncConflicts.js';

const repoRoot = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
const source = (...path) => readFileSync(join(repoRoot, ...path), 'utf8');

// ── helpers ─────────────────────────────────────────────────────────────

/** Minimal Storage stand-in: string values, null for absent, nothing else. */
function fakeStorage(initial = {}) {
    const map = new Map(Object.entries(initial).map(([k, v]) => [k, String(v)]));
    return {
        getItem: (k) => (map.has(k) ? map.get(k) : null),
        setItem: (k, v) => { map.set(k, String(v)); },
        removeItem: (k) => { map.delete(k); },
        keys: () => [...map.keys()].sort(),
        dump: () => Object.fromEntries(map),
    };
}

const ALICE = '00000000-0000-4000-8000-00000000000a';
const BOB = '00000000-0000-4000-8000-00000000000b';

const ROSTER = JSON.stringify([{ id: 'Team-A-1a2b', name: 'Team A', teamRoster: [{ name: 'Alice', number: 7 }] }]);
const QUEUE = JSON.stringify([{ type: 'game', id: 'g-1' }, { type: 'player', id: 'Bob-3c4d' }]);
const SET_ASIDE = JSON.stringify([{ type: 'game', id: 'g-0' }]);

/** A device as one coach leaves it mid-season: every kind of thing the app keeps. */
function usedDevice({ owner = ALICE, unsynced = false, clips = true } = {}) {
    const everything = {
        teamsData: ROSTER,
        breakside_local_players: '{"Bob-3c4d":{}}',
        breakside_local_teams: '{}',
        breakside_local_games: '{}',
        breakside_team_list_prefs: '{"pinned":["Team-A-1a2b"]}',
        breakside_sync_conflicts: '[]',
        breakside_team_icons: '{"Team-A-1a2b":"https://example.org/a.png"}',
        breakside_feedback_draft: 'The score went backwards',
        pendingInviteCode: '{"code":"ABCD1234","at":1}',
        // The device's own settings and preferences, which are nobody's data.
        [SETTINGS_KEY]: JSON.stringify({ 'display.theme': 'dark', [KEEP_CLIPS_SETTING]: clips, 'hints.hideAll': true }),
        breakside_panel_states: '{"log":"open"}',
        breakside_debug: 'false',
        rosterStatsLevel: 'full',
    };
    if (clips) everything[CLIPS_USED_KEY] = '1';
    if (unsynced) {
        everything[SYNC_QUEUE_KEY] = QUEUE;
        everything[DEAD_LETTER_KEY] = SET_ASIDE;
    }
    if (owner) everything[OWNER_KEY] = owner;
    return fakeStorage(everything);
}

function harness(storage = usedDevice(), { deleteFails = false, noDatabase = false } = {}) {
    const logs = [];
    const warns = [];
    const deleted = [];
    const backup = makeSignOutBackup({ storage, now: () => Date.parse('2026-12-29T12:00:00Z') });
    const device = makeDeviceData({
        storage,
        backup,
        deleteDatabase: noDatabase ? null : (name) => {
            deleted.push(name);
            return deleteFails ? Promise.reject(new Error('blocked')) : Promise.resolve();
        },
        log: (...args) => logs.push(args.join(' ')),
        warn: (...args) => warns.push(args.join(' ')),
    });
    return { device, storage, backup, deleted, logs, warns };
}

const readBackup = (storage) => {
    const raw = storage.getItem(SIGNOUT_BACKUP_KEY);
    return raw === null ? null : JSON.parse(raw);
};
const settings = (storage) => JSON.parse(storage.getItem(SETTINGS_KEY));
const DEVICE_PREFS = ['breakside_debug', 'breakside_panel_states', 'rosterStatsLevel', SETTINGS_KEY];

// ── The lists ───────────────────────────────────────────────────────────

test('the list of a coach\'s data names each key as its owning module spells it', () => {
    const sync = source('store', 'sync.js');
    const named = (name) => new RegExp(`^const ${name} = '([^']+)';`, 'm').exec(sync)?.[1];
    assert.deepEqual(LOCAL_DATA_KEYS, [
        'teamsData',
        named('SYNC_QUEUE_KEY'),
        named('LOCAL_PLAYERS_KEY'),
        named('LOCAL_TEAMS_KEY'),
        named('LOCAL_GAMES_KEY'),
        named('DEAD_LETTER_KEY'),
        TEAM_LIST_PREFS_KEY,
        SYNC_CONFLICTS_KEY,
    ]);
    assert.equal(SYNC_QUEUE_KEY, named('SYNC_QUEUE_KEY'));
    assert.equal(DEAD_LETTER_KEY, named('DEAD_LETTER_KEY'));
    assert.match(source('store', 'storage.js'), /localStorage\.setItem\('teamsData'/);
    // What the sync module itself clears at sign-out is on the list.
    const cleared = /function clearSyncData\(\) \{[\s\S]*?\n\}/.exec(sync)[0];
    for (const [, constant] of cleared.matchAll(/localStorage\.removeItem\((\w+)\)/g)) {
        assert.ok(LOCAL_DATA_KEYS.includes(named(constant)), constant);
    }
});

test('the list of what else is one person\'s names each key as its owning module spells it', () => {
    assert.deepEqual(PERSONAL_KEYS, [
        /^const ICON_CACHE_KEY = '([^']+)';/m.exec(source('teams', 'teamSettings.js'))[1],
        /^const DRAFT_KEY = '([^']+)';/m.exec(source('ui', 'feedbackDialog.js'))[1],
        /var RETURN_KEY = '([^']+)';/.exec(source('landing', 'inviteCode.js'))[1],
    ]);
    assert.equal(CLIPS_DATABASE, /^const DB_NAME = '([^']+)';/m.exec(source('narration', 'clipStore.js'))[1]);
    const recorder = source('narration', 'clipRecorder.js');
    assert.equal(CLIPS_USED_KEY, /const USED_KEY = '([^']+)';/.exec(recorder)[1]);
    assert.equal(KEEP_CLIPS_SETTING, /const SETTING_KEY = '([^']+)';/.exec(recorder)[1]);
    assert.equal(SETTINGS_KEY, /const STORAGE_KEY = '([^']+)';/.exec(source('settings', 'advancedSettings.js'))[1]);
});

test('no key is on both lists, and the stamp and the kept copy are on neither', () => {
    const all = [...LOCAL_DATA_KEYS, ...PERSONAL_KEYS];
    assert.equal(new Set(all).size, all.length);
    for (const key of [OWNER_KEY, SIGNOUT_BACKUP_KEY, SETTINGS_KEY, CLIPS_USED_KEY]) {
        assert.ok(!all.includes(key), key);
    }
});

test('the older names of the same data are the ones the app\'s start-up renames, and go wherever the copy goes', async () => {
    const renames = [...source('store', 'storageKeyMigration.js').matchAll(/\['(ultistats_\w+)', '(breakside_\w+)'\]/g)];
    assert.ok(renames.length >= 4);
    // Each older name of a key on the list; the device's own settings (the
    // API address) are not a coach's data under either name.
    assert.deepEqual(LEGACY_DATA_KEYS, renames.filter(([, , now]) => LOCAL_DATA_KEYS.includes(now)).map(([, old]) => old));

    const stale = Object.fromEntries(LEGACY_DATA_KEYS.map(key => [key, '["stale"]']));
    for (const act of [
        (device) => device.clearData({ userId: ALICE }),
        (device) => device.leave({ userId: ALICE }),
        (device) => device.takeOver(BOB),
    ]) {
        const storage = fakeStorage({ ...usedDevice({ unsynced: true }).dump(), ...stale });
        const { device } = harness(storage);
        await act(device);
        for (const key of LEGACY_DATA_KEYS) assert.equal(storage.getItem(key), null, key);
        // A stale copy is not what the kept copy is for.
        const kept = readBackup(storage);
        if (kept) for (const key of LEGACY_DATA_KEYS) assert.ok(!(key in kept.data), key);
    }
});

// ── The stamp ───────────────────────────────────────────────────────────

test('a copy is its own account\'s, another\'s, or unclaimed', () => {
    const { device, storage } = harness(usedDevice({ owner: ALICE }));
    assert.equal(device.owner(), ALICE);
    assert.equal(device.whose(ALICE), 'own');
    assert.equal(device.whose(BOB), 'another');

    storage.removeItem(OWNER_KEY);
    assert.equal(device.owner(), null);
    assert.equal(device.whose(ALICE), 'unclaimed');
    assert.equal(device.whose(BOB), 'unclaimed');

    assert.equal(device.claim(BOB), true);
    assert.equal(device.whose(BOB), 'own');
    assert.equal(device.whose(ALICE), 'another');
});

test('a device stamped as nobody\'s is another\'s to every account', () => {
    const { device } = harness(usedDevice({ owner: NOBODY }));
    assert.equal(device.whose(ALICE), 'another');
    assert.equal(device.whose(BOB), 'another');
    // An account whose id is the word itself is not a thing; no id is.
    assert.equal(device.whose(''), 'another');
    assert.equal(device.whose(null), 'another');
});

test('a device is nobody\'s from a sign-out until an account has it', () => {
    const { device, storage } = harness(usedDevice({ owner: ALICE }));
    assert.equal(isNobodys(storage), false);
    device.leave({ userId: ALICE });
    assert.equal(isNobodys(storage), true);
    device.takeOver(BOB);
    assert.equal(isNobodys(storage), false);
});

test('a device without a stamp, or one that cannot be read, is not nobody\'s', () => {
    assert.equal(isNobodys(fakeStorage()), false);
    assert.equal(isNobodys({ getItem: () => { throw new Error('blocked'); } }), false);
});

test('an empty stamp is no stamp', () => {
    const { device } = harness(fakeStorage({ [OWNER_KEY]: '' }));
    assert.equal(device.owner(), null);
    assert.equal(device.whose(ALICE), 'unclaimed');
});

// ── Unsent work ─────────────────────────────────────────────────────────

test('unsent work is what waits to be sent plus what was set aside', () => {
    assert.equal(harness(usedDevice()).device.unsyncedCount(), 0);
    assert.equal(harness(usedDevice({ unsynced: true })).device.unsyncedCount(), 3);
    assert.equal(harness(fakeStorage({ [SYNC_QUEUE_KEY]: '[]', [DEAD_LETTER_KEY]: '[]' })).device.unsyncedCount(), 0);
    assert.equal(harness(fakeStorage({ [DEAD_LETTER_KEY]: SET_ASIDE })).device.unsyncedCount(), 1);
});

test('the two kinds of unsent work can be told apart', () => {
    assert.deepEqual(storedChanges(usedDevice()), { waiting: 0, setAside: 0 });
    assert.deepEqual(storedChanges(usedDevice({ unsynced: true })), { waiting: 2, setAside: 1 });
    assert.deepEqual(storedChanges(fakeStorage({ [SYNC_QUEUE_KEY]: '{not json', [DEAD_LETTER_KEY]: SET_ASIDE })), { waiting: 1, setAside: 1 });
});

test('a page can tell the changes another tab of the app wrote from its own', () => {
    const entry = (id, timestamp, more = {}) => ({ type: 'game', id, timestamp, ...more });
    const elsewhere = (stored, own) => waitingElsewhere(fakeStorage({ [SYNC_QUEUE_KEY]: JSON.stringify(stored) }), own);
    assert.equal(waitingElsewhere(fakeStorage(), []), 0);
    assert.equal(elsewhere([], [entry('g-1', 1)]), 0);
    assert.equal(elsewhere([entry('g-1', 1)], []), 1);
    // Its own, tried and failed meanwhile, is still its own.
    assert.equal(elsewhere([entry('g-1', 1, { retryCount: 2 })], [entry('g-1', 1)]), 0);
    // One here and one there is not the same as one.
    assert.equal(elsewhere([entry('g-2', 1)], [entry('g-1', 1)]), 1);
    assert.equal(elsewhere([entry('g-1', 1), entry('g-2', 2), entry('g-3', 3)], [entry('g-1', 1)]), 2);
    // A later change of the same game, made in the other tab; and an entry of
    // another kind that goes by the game's id.
    assert.equal(elsewhere([entry('g-1', 9)], [entry('g-1', 1)]), 1);
    assert.equal(elsewhere([entry('g-1', 1, { type: 'squad' })], [entry('g-1', 1)]), 1);
    // What cannot be read is taken for something this page does not have.
    assert.equal(waitingElsewhere(fakeStorage({ [SYNC_QUEUE_KEY]: '{not json' }), []), 1);
    assert.equal(waitingElsewhere(fakeStorage({ [SYNC_QUEUE_KEY]: '[null]' }), []), 1);
});

test('what is said of changes that were set aside: which they are, and that they are not sent again', () => {
    const never = /set aside after repeated errors and will not be sent again\.$/;
    assert.equal(aboutSetAside({ waiting: 3, setAside: 0 }), '');
    assert.match(aboutSetAside({ waiting: 0, setAside: 1 }), /^It was set aside/);
    assert.match(aboutSetAside({ waiting: 0, setAside: 2 }), /^They were set aside/);
    assert.match(aboutSetAside({ waiting: 1, setAside: 1 }), /^1 of them was set aside/);
    assert.match(aboutSetAside({ waiting: 1, setAside: 2 }), /^2 of them were set aside/);
    for (const [waiting, setAside] of [[0, 1], [0, 2], [1, 1], [1, 2]]) assert.match(aboutSetAside({ waiting, setAside }), never);
});

test('a list that cannot be read counts as unsent work, so that someone is asked', () => {
    assert.equal(harness(fakeStorage({ [SYNC_QUEUE_KEY]: '{not json' })).device.unsyncedCount(), 1);
    assert.equal(harness(fakeStorage({ [SYNC_QUEUE_KEY]: '{"type":"game"}' })).device.unsyncedCount(), 1);
    assert.equal(harness(fakeStorage({ [SYNC_QUEUE_KEY]: 'null', [DEAD_LETTER_KEY]: '7' })).device.unsyncedCount(), 2);
    // The browser itself may refuse to read one.
    const refusing = fakeStorage();
    refusing.getItem = (key) => { if (key === SYNC_QUEUE_KEY) throw new Error('The storage is locked'); return null; };
    assert.equal(harness(refusing).device.unsyncedCount(), 1);
});

// ── What to do with a session that arrives ──────────────────────────────

test('a session for the account the page runs for is carried on with, whatever the stamp says', () => {
    for (const state of ['own', 'unclaimed', 'another']) {
        assert.equal(onArrival({ pageUserId: ALICE, arrivingUserId: ALICE, state, unsynced: 3 }), 'carry-on');
    }
});

test('a session for another account, in a page running for someone, starts the page again', () => {
    for (const state of ['own', 'unclaimed', 'another']) {
        for (const unsynced of [0, 3]) {
            assert.equal(onArrival({ pageUserId: ALICE, arrivingUserId: BOB, state, unsynced }), 'restart');
        }
    }
});

test('in a page running for nobody, the stamp decides', () => {
    const arriving = { pageUserId: null, arrivingUserId: BOB };
    assert.equal(onArrival({ ...arriving, state: 'own', unsynced: 3 }), 'keep');
    assert.equal(onArrival({ ...arriving, state: 'unclaimed', unsynced: 3 }), 'adopt');
    assert.equal(onArrival({ ...arriving, state: 'another', unsynced: 0 }), 'clear');
    assert.equal(onArrival({ ...arriving, state: 'another', unsynced: 1 }), 'ask');
    assert.equal(onArrival({ ...arriving, state: 'another', unsynced: 3 }), 'ask');
});

test('a session the page turned away is not taken when it turns up again, and a session for no account never is', () => {
    assert.equal(onArrival({ arrivingUserId: BOB, turnedAway: true, state: 'own' }), 'refuse');
    assert.equal(onArrival({ arrivingUserId: BOB, turnedAway: true, state: 'another', unsynced: 2 }), 'refuse');
    // Not the question again, which is what the mark is for.
    assert.equal(onArrival({ arrivingUserId: BOB, turnedAway: false, state: 'another', unsynced: 2 }), 'ask');
    assert.equal(onArrival({ arrivingUserId: null, state: 'unclaimed' }), 'refuse');
    assert.equal(onArrival({ pageUserId: ALICE, arrivingUserId: null, state: 'own' }), 'refuse');
    assert.equal(onArrival(), 'refuse');
});

test('the question before a device is taken over names the count and says that it cannot be undone', () => {
    const one = takeOverQuestion(1, 'bob@example.org');
    assert.match(one, /^This device holds 1 change that another account never synced/);
    assert.match(one, /If you continue as bob@example\.org, it is erased from this device\. This cannot be undone\./);
    assert.match(one, /Press OK to erase it and continue, or Cancel to sign out and leave it for the other account\.$/);
    const many = takeOverQuestion(3, '');
    assert.match(many, /holds 3 changes that another account never synced/);
    assert.match(many, /If you continue, they are erased/);

    // Written back after a sign-out by a page that was still open: no
    // account's, and the question does not say that it is another's.
    const orphans = takeOverQuestion(2, 'bob@example.org', { nobodys: true });
    assert.match(orphans, /^This device holds 2 changes that never synced to the cloud\. They were written after the last sign-out here, by a page that was still open\.\n\n/);
    assert.doesNotMatch(orphans, /another account|other account/);
    assert.match(orphans, /If you continue as bob@example\.org, they are erased from this device\. This cannot be undone\./);
    assert.match(orphans, /or Cancel to sign out and leave them where they are\.$/);
    const orphan = takeOverQuestion(1, '', { nobodys: true });
    assert.match(orphan, /holds 1 change that never synced to the cloud\. It was written after/);
    assert.match(orphan, /leave it where it is\.$/);
});

test('the question before a sign-out on a landing page says how many, what would help, and that it is final', () => {
    const last = /This cannot be undone\.\n\nSign out anyway\?$/;
    const one = leaveQuestion({ waiting: 1, setAside: 0 });
    assert.match(one, /^1 change on this device has not synced to the cloud yet\./);
    assert.match(one, /Opening the app while online first would let it sync\./);
    const four = leaveQuestion({ waiting: 4, setAside: 0 });
    assert.match(four, /^4 changes on this device have not synced to the cloud yet\./);
    assert.match(four, /Opening the app while online first would let them sync\./);

    // Opening the app does nothing for a change it has given up on.
    const setAside = leaveQuestion({ waiting: 0, setAside: 2 });
    assert.match(setAside, /^2 changes on this device have not synced to the cloud yet\.\n\nThey were set aside/);
    assert.doesNotMatch(setAside, /Opening the app/);
    const both = leaveQuestion({ waiting: 1, setAside: 2 });
    assert.match(both, /^3 changes on this device have not synced to the cloud yet\.\n\n2 of them were set aside/);
    assert.match(both, /Opening the app while online first would let the rest sync\./);
    for (const question of [one, four, setAside, both]) assert.match(question, last);
});

// ── Clear Cache: the copy only ──────────────────────────────────────────

test('clearing the copy removes teams, games and unsent work, and nothing else', () => {
    const { device, storage, deleted } = harness(usedDevice({ unsynced: true }));
    const before = storage.dump();
    device.clearData({ userId: ALICE });

    for (const key of LOCAL_DATA_KEYS) assert.equal(storage.getItem(key), null, key);
    // Still this account's device: the stamp, the personal odds and ends,
    // the clips and their switch, and the device's settings all stay.
    for (const key of [OWNER_KEY, ...PERSONAL_KEYS, CLIPS_USED_KEY, ...DEVICE_PREFS]) {
        assert.equal(storage.getItem(key), before[key], key);
    }
    assert.equal(settings(storage)[KEEP_CLIPS_SETTING], true);
    assert.deepEqual(deleted, []);
});

test('with unsent work a copy is kept for the account the data is stamped for; with none, no copy stays', () => {
    const unsent = harness(usedDevice({ unsynced: true }));
    unsent.device.clearData({ userId: ALICE });
    const kept = readBackup(unsent.storage);
    assert.equal(kept.userId, ALICE);
    assert.deepEqual(Object.keys(kept.data).sort(), [...LOCAL_DATA_KEYS].sort());
    assert.equal(kept.data.teamsData, ROSTER);
    assert.equal(kept.data[SYNC_QUEUE_KEY], QUEUE);

    // Nothing unsent: nothing is kept, and a copy left from before goes.
    const synced = harness(usedDevice());
    synced.storage.setItem(SIGNOUT_BACKUP_KEY, JSON.stringify({ savedAt: '2026-12-29T11:00:00Z', userId: ALICE, data: { teamsData: ROSTER } }));
    synced.device.clearData({ userId: ALICE });
    assert.equal(readBackup(synced.storage), null);
    assert.ok(!JSON.stringify(synced.storage.dump()).includes('Team A'), 'no roster left anywhere');
});

test('the copy is kept for the stamp\'s account, not for whoever happens to be signed in', () => {
    // Bob is signed in on a page that never loaded the app; the data is Alice's.
    const { device, storage } = harness(usedDevice({ owner: ALICE, unsynced: true }));
    device.clearData({ userId: BOB });
    assert.equal(readBackup(storage).userId, ALICE);

    // No stamp: whoever is signed in is taken for the owner, as the app does.
    const unstamped = harness(usedDevice({ owner: null, unsynced: true }));
    unstamped.device.clearData({ userId: BOB });
    assert.equal(readBackup(unstamped.storage).userId, BOB);

    // Nobody's: kept for no one, which the next sign-in by anyone removes.
    const nobodys = harness(usedDevice({ owner: NOBODY, unsynced: true }));
    nobodys.device.clearData({ userId: BOB });
    assert.equal(readBackup(nobodys.storage).userId, null);
    assert.equal(nobodys.backup.reconcileSignIn(BOB), true);
    assert.equal(readBackup(nobodys.storage), null);
});

test('the caller may say whether work is unsent, and is believed', () => {
    // The app knows from memory; storage alone would say no here.
    const { device, storage } = harness(usedDevice());
    device.clearData({ userId: ALICE, unsynced: true });
    assert.equal(readBackup(storage).userId, ALICE);

    const other = harness(usedDevice({ unsynced: true }));
    other.device.clearData({ userId: ALICE, unsynced: false });
    assert.equal(readBackup(other.storage), null);
});

// ── Leaving on purpose ──────────────────────────────────────────────────

test('leaving removes everything that is one person\'s and stamps the device as nobody\'s', async () => {
    const { device, storage, deleted } = harness(usedDevice());
    const before = storage.dump();
    assert.equal(await device.leave({ userId: ALICE }), true);

    for (const key of [...LOCAL_DATA_KEYS, ...PERSONAL_KEYS, CLIPS_USED_KEY]) {
        assert.equal(storage.getItem(key), null, key);
    }
    assert.equal(storage.getItem(OWNER_KEY), NOBODY);
    assert.deepEqual(deleted, [CLIPS_DATABASE]);
    // The switch is off for whoever comes next; the device's other settings stay.
    assert.deepEqual(settings(storage), { 'display.theme': 'dark', 'hints.hideAll': true });
    for (const key of DEVICE_PREFS.filter(k => k !== SETTINGS_KEY)) assert.equal(storage.getItem(key), before[key], key);
    // Nothing was unsent, so no copy stays and no trace of the roster is left.
    assert.equal(readBackup(storage), null);
    const left = JSON.stringify(storage.dump());
    for (const trace of ['Team A', 'Team-A-1a2b', 'Alice', 'Bob-3c4d', 'ABCD1234', 'score went backwards']) {
        assert.ok(!left.includes(trace), trace);
    }
});

test('leaving with unsent work keeps the one copy, for the account it belongs to', async () => {
    const { device, storage } = harness(usedDevice({ unsynced: true }));
    await device.leave({ userId: ALICE });
    const kept = readBackup(storage);
    assert.equal(kept.userId, ALICE);
    assert.equal(kept.data[SYNC_QUEUE_KEY], QUEUE);
    assert.equal(kept.data[DEAD_LETTER_KEY], SET_ASIDE);
    // The copy is the only place the roster still is.
    const rest = { ...storage.dump() };
    delete rest[SIGNOUT_BACKUP_KEY];
    assert.ok(!JSON.stringify(rest).includes('Team A'));
    assert.equal(storage.getItem(OWNER_KEY), NOBODY);
});

test('a device that never kept a clip has no clip database looked for', async () => {
    const { device, storage, deleted } = harness(usedDevice({ clips: false }));
    assert.equal(await device.leave({ userId: ALICE }), false);
    assert.deepEqual(deleted, []);
    assert.deepEqual(settings(storage), { 'display.theme': 'dark', 'hints.hideAll': true });
});

test('clips that could not be deleted stay marked, so that the next leave tries again', async () => {
    const failing = harness(usedDevice(), { deleteFails: true });
    assert.equal(await failing.device.leave({ userId: ALICE }), false);
    assert.equal(failing.storage.getItem(CLIPS_USED_KEY), '1');
    assert.equal(failing.warns.length, 1);
    // Everything else went all the same.
    assert.equal(failing.storage.getItem('teamsData'), null);
    assert.equal(failing.storage.getItem(OWNER_KEY), NOBODY);
    assert.equal(settings(failing.storage)[KEEP_CLIPS_SETTING], undefined);

    // Where there is no way to delete a database at all, the mark stays too.
    const without = harness(usedDevice(), { noDatabase: true });
    assert.equal(await without.device.leave({ userId: ALICE }), false);
    assert.equal(without.storage.getItem(CLIPS_USED_KEY), '1');
});

test('a clip database deleted through a request object is waited for', async () => {
    const storage = usedDevice();
    const requests = [];
    const device = makeDeviceData({
        storage,
        deleteDatabase: (name) => { const request = { name }; requests.push(request); return request; },
    });
    let settled = null;
    const leaving = device.leave({ userId: ALICE }).then((ok) => { settled = ok; });
    await Promise.resolve();
    assert.equal(settled, null, 'not settled before the browser says so');
    assert.equal(storage.getItem(CLIPS_USED_KEY), '1');
    requests[0].onsuccess();
    await leaving;
    assert.equal(settled, true);
    assert.equal(storage.getItem(CLIPS_USED_KEY), null);

    // And a request that fails.
    const again = usedDevice();
    const failing = makeDeviceData({
        storage: again,
        deleteDatabase: () => { const request = { error: new Error('no') }; requests.push(request); return request; },
    });
    const second = failing.leave({ userId: ALICE });
    requests[1].onerror();
    assert.equal(await second, false);
    assert.equal(again.getItem(CLIPS_USED_KEY), '1');
});

test('settings that cannot be read are left as they are, and leaving goes on', async () => {
    const storage = usedDevice();
    storage.setItem(SETTINGS_KEY, '{not json');
    const { device, warns } = harness(storage);
    await device.leave({ userId: ALICE });
    assert.equal(storage.getItem(SETTINGS_KEY), '{not json');
    assert.equal(storage.getItem('teamsData'), null);
    assert.equal(warns.length, 1);

    // No settings at all: none are written.
    const bare = fakeStorage({ teamsData: ROSTER });
    await harness(bare).device.leave({ userId: ALICE });
    assert.deepEqual(bare.keys(), [OWNER_KEY]);
});

test('a storage that refuses is not a reason to stop half way', async () => {
    const inner = usedDevice({ unsynced: true });
    const refusing = {
        getItem: inner.getItem,
        setItem: (k, v) => { if (k === OWNER_KEY) throw new Error('quota'); inner.setItem(k, v); },
        removeItem: (k) => { if (k === 'breakside_local_teams') throw new Error('locked'); inner.removeItem(k); },
    };
    const warns = [];
    const device = makeDeviceData({ storage: refusing, warn: (...a) => warns.push(a.join(' ')) });
    await device.leave({ userId: ALICE });
    for (const key of LOCAL_DATA_KEYS.filter(k => k !== 'breakside_local_teams')) assert.equal(inner.getItem(key), null, key);
    for (const key of PERSONAL_KEYS) assert.equal(inner.getItem(key), null, key);
    assert.equal(warns.length, 2);
});

// ── Taking over ─────────────────────────────────────────────────────────

test('taking over removes everything the other account left, keeps no copy, and stamps the new account', async () => {
    const { device, storage, deleted } = harness(usedDevice({ owner: ALICE, unsynced: true }));
    const before = storage.dump();
    assert.equal(await device.takeOver(BOB), true);

    for (const key of [...LOCAL_DATA_KEYS, ...PERSONAL_KEYS, CLIPS_USED_KEY]) {
        assert.equal(storage.getItem(key), null, key);
    }
    assert.equal(storage.getItem(OWNER_KEY), BOB);
    assert.equal(device.whose(BOB), 'own');
    assert.deepEqual(deleted, [CLIPS_DATABASE]);
    assert.equal(settings(storage)[KEEP_CLIPS_SETTING], undefined);
    assert.equal(readBackup(storage), null, 'no copy of another account\'s data is made');
    for (const key of DEVICE_PREFS.filter(k => k !== SETTINGS_KEY)) assert.equal(storage.getItem(key), before[key], key);
    const left = JSON.stringify(storage.dump());
    for (const trace of ['Team A', 'Team-A-1a2b', 'Alice', 'Bob-3c4d', 'g-1', 'g-0', 'ABCD1234', 'score went backwards']) {
        assert.ok(!left.includes(trace), trace);
    }
});

test('taking over leaves the copy kept at an earlier sign-out to the rule that owns it', async () => {
    // Alice signed out with unsent work (a copy is kept for her) and comes back.
    const { device, storage, backup } = harness(usedDevice({ owner: ALICE, unsynced: true }));
    await device.leave({ userId: ALICE });
    assert.equal(device.whose(ALICE), 'another', 'nobody\'s, even to the account that left');
    await device.takeOver(ALICE);
    assert.equal(readBackup(storage).userId, ALICE);
    assert.equal(backup.reconcileSignIn(ALICE), false, 'her own copy stays for her');
    assert.equal(readBackup(storage).data.teamsData, ROSTER);

    // Had Bob come instead, the same rule removes it.
    const other = harness(usedDevice({ owner: ALICE, unsynced: true }));
    await other.device.leave({ userId: ALICE });
    await other.device.takeOver(BOB);
    assert.equal(other.backup.reconcileSignIn(BOB), true);
    assert.equal(readBackup(other.storage), null);
});

test('what a page left open writes back after a sign-out belongs to nobody, and goes at the next sign-in', async () => {
    const { device, storage } = harness(usedDevice({ owner: ALICE }));
    await device.leave({ userId: ALICE });
    // A second tab, still showing Alice's team, saves it again.
    storage.setItem('teamsData', ROSTER);
    storage.setItem(SYNC_QUEUE_KEY, QUEUE);

    for (const next of [ALICE, BOB]) {
        assert.equal(device.whose(next), 'another');
        assert.equal(onArrival({ arrivingUserId: next, state: device.whose(next), unsynced: device.unsyncedCount() }), 'ask');
    }
    await device.takeOver(BOB);
    assert.equal(storage.getItem('teamsData'), null);
    assert.equal(storage.getItem(SYNC_QUEUE_KEY), null);
    assert.equal(device.whose(BOB), 'own');
});

test('a whole season of hands: each account keeps its own and gets nothing of the other\'s', async () => {
    const storage = fakeStorage();
    const { device } = harness(storage);
    const arrive = (userId) => onArrival({ arrivingUserId: userId, state: device.whose(userId), unsynced: device.unsyncedCount() });

    // A new device: Alice signs in and the copy becomes hers.
    assert.equal(arrive(ALICE), 'adopt');
    device.claim(ALICE);
    storage.setItem('teamsData', ROSTER);
    // Her sign-in runs out at the field; she signs in again and keeps it all.
    assert.equal(arrive(ALICE), 'keep');
    assert.equal(storage.getItem('teamsData'), ROSTER);
    // It runs out again, and this time Bob picks the tablet up.
    assert.equal(arrive(BOB), 'clear');
    await device.takeOver(BOB);
    assert.equal(storage.getItem('teamsData'), null);
    // Bob records a game with no signal, and Alice signs in over it.
    storage.setItem(SYNC_QUEUE_KEY, QUEUE);
    assert.equal(arrive(ALICE), 'ask');
    // She says no: nothing moves, and it is still Bob's.
    assert.equal(storage.getItem(SYNC_QUEUE_KEY), QUEUE);
    assert.equal(arrive(BOB), 'keep');
});
