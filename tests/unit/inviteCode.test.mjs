/*
 * The invite code an invite page was opened for (landing/inviteCode.js).
 *
 * The page reads the code from its address and puts it into the address of
 * the two requests it sends to the API, the second of which joins a team in
 * the name of whoever is signed in. So only something with the shape of a
 * code is a code, and the page puts it into those addresses encoded.
 *
 * The script is a classic one (the landing pages load no modules), so it is
 * run here as shipped, with a stand-in for window.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { scriptCode } from './sourceText.mjs';

const repoRoot = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
const read = path => readFileSync(join(repoRoot, path), 'utf8');

/** landing/inviteCode.js as shipped, run on a stand-in window. */
function load() {
    const window = { URLSearchParams };
    new Function('window', read('landing/inviteCode.js'))(window);
    return window.BREAKSIDE_INVITE_CODE;
}

const invite = load();

// ── what is a code ─────────────────────────────────────────────────────

test('letters and digits, sixteen at most, are a code, and it is read in capitals', () => {
    assert.equal(invite.clean('ABCD1234'), 'ABCD1234');
    assert.equal(invite.clean('abcd1234'), 'ABCD1234');
    assert.equal(invite.clean('a'), 'A');
    assert.equal(invite.clean('A1b2C3d4E5f6G7h8'), 'A1B2C3D4E5F6G7H8');
});

test('nothing else is a code', () => {
    for (const value of [
        '', ' ', 'ABCD 1234', ' ABCD1234', 'ABCD1234 ', 'ABCD-1234', 'ABCD_1234',
        'A1b2C3d4E5f6G7h8X',                 // seventeen
        'ABCD/1234', 'ABCD.1234', 'ABCD1234/', 'ABCD1234?x=1', 'ABCD1234#x',
        'ABCD%201234', '%41BCD1234', 'ABCD\n1234', 'ÀBCD1234', 'ＡＢＣＤ１２３４',
        null, undefined, 42, {}, ['ABCD1234'],
    ]) {
        assert.equal(invite.clean(value), null, JSON.stringify(value));
    }
});

// ── reading it from the address ────────────────────────────────────────

test('the code is read from the query of the page, or from a /join/ path', () => {
    assert.equal(invite.fromAddress('/landing/join.html', '?code=ABCD1234'), 'ABCD1234');
    assert.equal(invite.fromAddress('/landing/join.html', '?code=abcd1234'), 'ABCD1234');
    assert.equal(invite.fromAddress('/landing/join.html', '?api=reset&code=abcd1234'), 'ABCD1234');
    assert.equal(invite.fromAddress('/join/abcd1234', ''), 'ABCD1234');
    assert.equal(invite.fromAddress('/join/abcd1234/', ''), 'ABCD1234');
    // The path wins, as it always has.
    assert.equal(invite.fromAddress('/join/abcd1234', '?code=WXYZ9876'), 'ABCD1234');
});

test('an address with no code, or with something that is not one, has none', () => {
    for (const [pathname, search] of [
        ['/landing/join.html', ''],
        ['/landing/join.html', '?code='],
        ['/landing/join.html', '?other=ABCD1234'],
        // The query is decoded once before it is looked at: none of these
        // is letters and digits afterwards.
        ['/landing/join.html', '?code=ABCD%2F1234'],
        ['/landing/join.html', '?code=ABCD%252F1234'],
        ['/landing/join.html', '?code=ABCD.1234'],
        ['/landing/join.html', '?code=ABCD%201234'],
        ['/landing/join.html', '?code=ABCD1234%3F'],
        ['/landing/join.html', '?code=A1b2C3d4E5f6G7h8X'],
        ['/join/', ''],
        ['/join/abcd1234/more', ''],
        ['/join/abcd-1234', ''],
        ['/somewhere/join/abcd1234', ''],
    ]) {
        assert.equal(invite.fromAddress(pathname, search), null, pathname + search);
    }
});

test('a path that is not a code does not fall back to the query', () => {
    // Otherwise a link could show one code in its path and act on another.
    assert.equal(invite.fromAddress('/join/abcd-1234', '?code=WXYZ9876'), null);
});

// ── the note for the way back from Google ──────────────────────────────

/** A stand-in for localStorage. */
function storageWith(entries = {}) {
    const held = new Map(Object.entries(entries));
    return {
        getItem: key => (held.has(key) ? held.get(key) : null),
        setItem: (key, value) => { held.set(key, String(value)); },
        removeItem: (key) => { held.delete(key); },
        has: key => held.has(key),
    };
}

const NOTE = 'pendingInviteCode';
const NOON = Date.parse('2026-06-01T12:00:00Z');
const MINUTE = 60 * 1000;

test('a note left for an invite finishes that invite, once', () => {
    const storage = storageWith();
    invite.keepForReturn(storage, 'ABCD1234', NOON);
    assert.equal(invite.takeReturn(storage, 'ABCD1234', NOON + 2 * MINUTE), true);
    assert.equal(storage.has(NOTE), false, 'the note is used up');
    assert.equal(invite.takeReturn(storage, 'ABCD1234', NOON + 3 * MINUTE), false);
});

test('it finishes no other invite, and is used up by the look', () => {
    const storage = storageWith();
    invite.keepForReturn(storage, 'ABCD1234', NOON);
    assert.equal(invite.takeReturn(storage, 'WXYZ9876', NOON + MINUTE), false);
    assert.equal(storage.has(NOTE), false);
    // Not kept for the right invite either, once another page has looked.
    assert.equal(invite.takeReturn(storage, 'ABCD1234', NOON + MINUTE), false);
});

test('it is good for ten minutes, and not from before it was left', () => {
    for (const [after, good] of [[0, true], [10 * MINUTE, true], [10 * MINUTE + 1, false], [24 * 60 * MINUTE, false], [-1, false]]) {
        const storage = storageWith();
        invite.keepForReturn(storage, 'ABCD1234', NOON);
        assert.equal(invite.takeReturn(storage, 'ABCD1234', NOON + after), good, `${after} ms after`);
        assert.equal(storage.has(NOTE), false);
    }
});

test('a page opened for no invite uses the note up all the same', () => {
    const storage = storageWith();
    invite.keepForReturn(storage, 'ABCD1234', NOON);
    assert.equal(invite.takeReturn(storage, null, NOON + MINUTE), false);
    assert.equal(storage.has(NOTE), false);
});

test('a note in any other form counts for nothing, and is removed', () => {
    for (const kept of [
        'ABCD1234',                                   // as an older page kept it: the bare code
        '12345678',
        '"ABCD1234"',
        '{"code":"ABCD1234"}',                        // no time
        '{"code":"ABCD1234","at":"' + NOON + '"}',    // the time as text
        '{"code":"ABCD-1234","at":' + NOON + '}',
        '{"at":' + NOON + '}',
        '[]', 'null', '{', '',
    ]) {
        const storage = storageWith({ [NOTE]: kept });
        assert.equal(invite.takeReturn(storage, 'ABCD1234', NOON + MINUTE), false, kept);
        assert.equal(storage.has(NOTE), false, kept);
    }
});

test('a note for the code in small letters is a note for the code', () => {
    const storage = storageWith({ [NOTE]: JSON.stringify({ code: 'abcd1234', at: NOON }) });
    assert.equal(invite.takeReturn(storage, 'ABCD1234', NOON + MINUTE), true);
});

test('storage that cannot be used means no note, and no error', () => {
    const broken = {
        getItem() { throw new Error('storage is off'); },
        setItem() { throw new Error('storage is off'); },
        removeItem() { throw new Error('storage is off'); },
    };
    assert.doesNotThrow(() => invite.keepForReturn(broken, 'ABCD1234', NOON));
    assert.equal(invite.takeReturn(broken, 'ABCD1234', NOON), false);
});

// ── the page uses it ───────────────────────────────────────────────────

test('the invite page loads the script before its own, and reads its code through it', () => {
    const page = read('landing/join.html');
    const helper = page.indexOf('<script src="/landing/inviteCode.js"></script>');
    const own = page.indexOf('<script src="/landing/join.js"></script>');
    assert.ok(helper !== -1, 'join.html loads /landing/inviteCode.js');
    assert.ok(own !== -1 && helper < own, 'and loads it before /landing/join.js');

    const code = scriptCode(read('landing/join.js'));
    assert.match(code, /BREAKSIDE_INVITE_CODE\.fromAddress\(window\.location\.pathname, window\.location\.search\)/);
    // Nothing else in the page's script takes a code out of the address.
    assert.doesNotMatch(code, /\.get\(\s*['"]code['"]\s*\)/);
    assert.doesNotMatch(code, /\/join\\\//);
});

test('the invite page joins from three places only: the button, its own forms, the way back from Google', () => {
    const code = scriptCode(read('landing/join.js'));
    const calls = code.split('\n').filter(line => /redeemInvite\(\)/.test(line) && !/function redeemInvite/.test(line));
    // Two forms (sign in, create account), and the way back from Google.
    assert.equal(calls.length, 3, calls.join('\n'));
    assert.match(code, /joinTeamBtn\?\.addEventListener\('click', redeemInvite\)/);
    // The one that follows a sign-in the page did not see happen is behind
    // the note, and belongs to the page's start-up: a session announced
    // later, by whichever tab signs in, is only shown.
    assert.equal((code.match(/if \(backFromGoogle\) redeemInvite\(\);/g) || []).length, 1);
    const listener = code.slice(code.indexOf('onAuthStateChange('));
    assert.ok(listener.length > 1);
    assert.doesNotMatch(listener, /redeemInvite/);
    // The page reads and writes the note through the script, never by itself.
    assert.doesNotMatch(code, /pendingInviteCode/);
});

test('the invite page puts the code into an API address encoded, every time', () => {
    const code = scriptCode(read('landing/join.js'));
    const uses = code.match(/\/api\/invites\/\$\{[^}]*\}/g) || [];
    assert.ok(uses.length >= 2, `the info and the redeem request (found ${uses.length})`);
    for (const use of uses) {
        assert.match(use, /^\/api\/invites\/\$\{encodeURIComponent\(\w+\)\}$/, use);
    }
});
