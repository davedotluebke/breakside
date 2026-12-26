/*
 * Unit tests for utils/otherCopies.js: the "this account also has this game
 * open on another device" warning fires once per other copy, however often
 * that copy drops off and comes back.
 *
 * The server's side (which copies it names, and that a copy keeps one token)
 * is breakside_server/test_controller.py.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test, beforeEach } from 'node:test';
import assert from 'node:assert/strict';

const store = new Map();
let storageBroken = false;
globalThis.sessionStorage = {
    getItem: k => {
        if (storageBroken) throw new Error('denied');
        return store.has(k) ? store.get(k) : null;
    },
    setItem: (k, v) => {
        if (storageBroken) throw new Error('denied');
        store.set(k, String(v));
    },
};

const { unannouncedCopies, announceNewCopies, ANNOUNCED_COPIES_KEY } =
    await import('../../utils/otherCopies.js');

beforeEach(() => { store.clear(); storageBroken = false; });

test('a copy is new once, then known', () => {
    assert.deepEqual(unannouncedCopies(['aaa'], []), ['aaa']);
    assert.deepEqual(unannouncedCopies(['aaa'], ['aaa']), []);
    assert.deepEqual(unannouncedCopies(['aaa', 'bbb'], ['aaa']), ['bbb']);
});

test('nothing reported, or a server that sends no list, announces nothing', () => {
    assert.deepEqual(unannouncedCopies([], ['aaa']), []);
    assert.deepEqual(unannouncedCopies(undefined, []), []);
    assert.deepEqual(unannouncedCopies(null, []), []);
    assert.deepEqual(unannouncedCopies('aaa', []), []);
});

test('junk in the list is ignored, and a repeat counts once', () => {
    assert.deepEqual(unannouncedCopies(['aaa', 7, null, '', {}, 'aaa'], []), ['aaa']);
});

test('the warning fires for a copy once, across it leaving and returning', () => {
    assert.equal(announceNewCopies(['phone']), true);      // the phone joins
    assert.equal(announceNewCopies(['phone']), false);     // next ping
    assert.equal(announceNewCopies([]), false);            // airplane mode: it ages out
    assert.equal(announceNewCopies(['phone']), false);     // back again: the same copy
    assert.equal(announceNewCopies([]), false);
    assert.equal(announceNewCopies(['phone']), false);
});

test('a second other copy is announced on its own', () => {
    announceNewCopies(['phone']);
    assert.equal(announceNewCopies(['phone', 'tablet']), true);
    assert.equal(announceNewCopies(['phone', 'tablet']), false);
    assert.equal(announceNewCopies(['tablet']), false);
});

test('what was announced survives a reload of this tab', () => {
    announceNewCopies(['phone']);
    assert.deepEqual(JSON.parse(store.get(ANNOUNCED_COPIES_KEY)), ['phone']);
    // A reload re-reads sessionStorage; nothing else is carried over.
    assert.equal(announceNewCopies(['phone']), false);
});

test('the remembered list is bounded', () => {
    for (let i = 0; i < 80; i++) announceNewCopies([`copy-${i}`]);
    const kept = JSON.parse(store.get(ANNOUNCED_COPIES_KEY));
    assert.equal(kept.length, 50);
    assert.equal(kept.at(-1), 'copy-79');
});

test('without sessionStorage it still warns once per copy, for this page load', () => {
    storageBroken = true;
    assert.equal(announceNewCopies(['phone']), true);
    assert.equal(announceNewCopies(['phone']), false);
    assert.equal(announceNewCopies([]), false);
    assert.equal(announceNewCopies(['phone']), false);
});

test('a corrupt stored list never throws, and is replaced by a good one', () => {
    store.set(ANNOUNCED_COPIES_KEY, '{not json');
    // Falls back to what this page load remembers, so a copy not seen yet warns.
    assert.equal(announceNewCopies(['a-copy-not-seen-before']), true);
    assert.ok(JSON.parse(store.get(ANNOUNCED_COPIES_KEY)).includes('a-copy-not-seen-before'));
    assert.equal(announceNewCopies(['a-copy-not-seen-before']), false);
});
