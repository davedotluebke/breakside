/*
 * What a sign-in link left in the address of the page it came back to
 * (utils/signInReturn.js, and its classic twin landing/signInReturn.js).
 *
 * The fragment of an address is text that anyone can write into a link. So a
 * failure is told in a sentence of the site's own, never in the address's
 * words; and the tag that says "this is a password reset" opens the form that
 * sets a new password only for the session the address itself carried, once
 * the sign-in library holds that very session.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { pageCode, scriptCode } from './sourceText.mjs';

import {
    LINK_RAN_OUT, SIGN_IN_NOT_FINISHED, readSignInReturn, isRecoverySession,
} from '../../utils/signInReturn.js';

const twinSource = await readFile(new URL('../../landing/signInReturn.js', import.meta.url), 'utf8');
const twinWindow = { URLSearchParams };
new Function('window', twinSource)(twinWindow);
const twin = twinWindow.BREAKSIDE_SIGNIN_RETURN;

/** Both copies, held to the same cases. */
const COPIES = [
    ['utils/signInReturn.js', { read: readSignInReturn, isRecoverySession, LINK_RAN_OUT, SIGN_IN_NOT_FINISHED }],
    ['landing/signInReturn.js', twin],
];

const SESSION = '#access_token=token-a&expires_in=3600&refresh_token=refresh-a&token_type=bearer';

for (const [name, copy] of COPIES) {
    test(`${name}: an address with nothing of a sign-in link says nothing`, () => {
        for (const hash of ['', '#', '#from-app', '#features', undefined, null]) {
            assert.deepEqual(copy.read(hash), { recoveryToken: null, failed: false, message: null }, String(hash));
        }
    });

    test(`${name}: a session that came back is a reset only when it is tagged as one`, () => {
        assert.equal(copy.read(SESSION).recoveryToken, null);
        assert.equal(copy.read(`${SESSION}&type=signup`).recoveryToken, null);
        assert.equal(copy.read(`${SESSION}&type=recovery`).recoveryToken, 'token-a');
        assert.equal(copy.read(`#type=recovery&${SESSION.slice(1)}`).recoveryToken, 'token-a');
        assert.equal(copy.read(`${SESSION}&type=recovery`).failed, false);
        // The tag is the whole word.
        assert.equal(copy.read(`${SESSION}&type=recovery2`).recoveryToken, null);
        assert.equal(copy.read(`${SESSION}&kind=recovery`).recoveryToken, null);
    });

    test(`${name}: the tag with no session names no reset`, () => {
        for (const hash of [
            '#type=recovery', '#type=recovery&access_token=', '#access_token&type=recovery',
            '#token_hash=abc&type=recovery',
        ]) {
            assert.equal(copy.read(hash).recoveryToken, null, hash);
        }
    });

    test(`${name}: only the session the address carried counts as the reset`, () => {
        const reset = copy.read(`${SESSION}&type=recovery`);
        assert.equal(copy.isRecoverySession(reset, { access_token: 'token-a' }), true);
        // Somebody was signed in here already, and the address's own session was not taken.
        assert.equal(copy.isRecoverySession(reset, { access_token: 'token-of-the-one-signed-in' }), false);
        assert.equal(copy.isRecoverySession(reset, null), false);
        assert.equal(copy.isRecoverySession(reset, {}), false);
        assert.equal(copy.isRecoverySession(reset, { access_token: '' }), false);
        // No reset in the address: no session is one, whatever it is.
        for (const hash of ['', '#type=recovery', SESSION, `${SESSION}&type=signup`]) {
            assert.equal(copy.isRecoverySession(copy.read(hash), { access_token: 'token-a' }), false, hash);
        }
        assert.equal(copy.isRecoverySession(copy.read('#type=recovery'), { access_token: '' }), false);
        assert.equal(copy.isRecoverySession(copy.read('#type=recovery'), {}), false);
        assert.equal(copy.isRecoverySession(null, { access_token: 'token-a' }), false);
    });

    test(`${name}: a failure is told in the site's own words, never the address's`, () => {
        const words = 'words+written+into+the+address';
        const cases = [
            ['#error=access_denied&error_code=otp_expired&error_description=Email+link+is+invalid+or+has+expired', copy.LINK_RAN_OUT],
            [`#error_code=otp_expired&error_description=${words}`, copy.LINK_RAN_OUT],
            ['#error_description=Email+link+is+invalid+or+has+expired', copy.SIGN_IN_NOT_FINISHED],
            [`#error_description=${words}`, copy.SIGN_IN_NOT_FINISHED],
            [`#error=access_denied&error_description=${words}`, copy.SIGN_IN_NOT_FINISHED],
            [`#error=server_error&error_code=unexpected_failure&error_description=${words}`, copy.SIGN_IN_NOT_FINISHED],
            [`#error_code=${words}`, copy.SIGN_IN_NOT_FINISHED],
            [`#error=${words}`, copy.SIGN_IN_NOT_FINISHED],
            ['#error_description=', copy.SIGN_IN_NOT_FINISHED],
        ];
        for (const [hash, sentence] of cases) {
            const found = copy.read(hash);
            assert.equal(found.failed, true, hash);
            assert.equal(found.message, sentence, hash);
            assert.ok(!/written|into/.test(found.message), hash);
        }
        // Each sentence is a sentence, and they differ.
        for (const sentence of [copy.LINK_RAN_OUT, copy.SIGN_IN_NOT_FINISHED]) {
            assert.match(sentence, /^[A-Z].{20,}\.$/);
        }
        assert.notEqual(copy.LINK_RAN_OUT, copy.SIGN_IN_NOT_FINISHED);
    });

    test(`${name}: an address that says it failed names no reset, session or not`, () => {
        for (const hash of [
            `${SESSION}&type=recovery&error_description=x`,
            `#error_description=x&type=recovery`,
            `#error_code=otp_expired&type=recovery&${SESSION.slice(1)}`,
        ]) {
            const found = copy.read(hash);
            assert.equal(found.failed, true, hash);
            assert.equal(found.recoveryToken, null, hash);
            assert.equal(copy.isRecoverySession(found, { access_token: 'token-a' }), false, hash);
        }
    });
}

test('the two copies say the same', () => {
    assert.equal(twin.LINK_RAN_OUT, LINK_RAN_OUT);
    assert.equal(twin.SIGN_IN_NOT_FINISHED, SIGN_IN_NOT_FINISHED);
    const session = { access_token: 'token-a' };
    for (const hash of [
        '', '#', '#from-app', SESSION, `${SESSION}&type=recovery`, `${SESSION}&type=signup`, '#type=recovery',
        '#error=access_denied&error_code=otp_expired&error_description=Email+link+is+invalid+or+has+expired',
        '#error_description=anything', `${SESSION}&type=recovery&error=x`, '#access_token=token-a&type=recovery&type=signup',
        '#type=signup&access_token=token-b&type=recovery&access_token=token-a', 'access_token=token-a&type=recovery',
        '#%zz', '#access_token=a%20b&type=recovery',
    ]) {
        assert.deepEqual(twin.read(hash), readSignInReturn(hash), hash);
        assert.equal(twin.isRecoverySession(twin.read(hash), session), isRecoverySession(readSignInReturn(hash), session), hash);
    }
});

test('where an address names a thing twice, the reader takes what the sign-in library takes', () => {
    // The library reads the fragment into a table and then the query over
    // it, so the last of two wins, and the query wins over the fragment.
    for (const [name, copy] of COPIES) {
        const found = copy.read('#type=signup&access_token=token-b&type=recovery&access_token=token-a');
        assert.equal(found.recoveryToken, 'token-a', name);
        assert.equal(copy.read('#access_token=token-a&type=recovery&type=signup').recoveryToken, null, name);
        assert.equal(copy.read(`${SESSION}&type=signup`, '?type=recovery').recoveryToken, 'token-a', name);
        assert.equal(copy.read(`${SESSION}&type=recovery`, '?type=signup').recoveryToken, null, name);
        assert.equal(copy.read(`${SESSION}&type=recovery`, '?access_token=token-q').recoveryToken, 'token-q', name);
        assert.equal(copy.read(`${SESSION}&type=recovery`, '?api=http://localhost:8005&reset=true').recoveryToken, 'token-a', name);
        // A failure named in the query counts as one, as it does for the library.
        assert.deepEqual(copy.read(`${SESSION}&type=recovery`, '?error_code=otp_expired'),
            { recoveryToken: null, failed: true, message: copy.LINK_RAN_OUT }, name);
        assert.deepEqual(copy.read('', '?error=access_denied'),
            { recoveryToken: null, failed: true, message: copy.SIGN_IN_NOT_FINISHED }, name);
    }
});

test('the landing copy reads its own page\'s address when it is loaded, and only then', () => {
    const at = (hash, search) => {
        const page = { URLSearchParams, location: { hash, search } };
        new Function('window', twinSource)(page);
        return page.BREAKSIDE_SIGNIN_RETURN.atLoad;
    };
    assert.deepEqual(at(`${SESSION}&type=recovery`, '?reset=true'), { recoveryToken: 'token-a', failed: false, message: null });
    assert.deepEqual(at('#type=recovery', ''), { recoveryToken: null, failed: false, message: null });
    assert.deepEqual(at('#error_code=otp_expired', ''), { recoveryToken: null, failed: true, message: LINK_RAN_OUT });
    // Loaded with no address to read (as in the tests above): nothing, and no fault.
    assert.equal(twin.atLoad, null);
});

// ── The pages that use it ───────────────────────────────────────────────

const text = async path => readFile(new URL(`../../${path}`, import.meta.url), 'utf8');

test('the landing page reads its address in the head, before the sign-in library has a client', async () => {
    // The library takes its part of the address away once it has read it.
    const page = pageCode(await text('landing/index.html'));
    const scripts = [...page.matchAll(/<script\b[^>]*\bsrc="([^"]+)"/g)].map(found => found[1]);
    const at = name => { const index = scripts.findIndex(src => src.endsWith(name)); assert.ok(index >= 0, `${name} is not loaded`); return index; };
    assert.ok(at('/landing/signInReturn.js') < at('/vendor/supabase-js.min.js'));
    assert.ok(at('/landing/signInReturn.js') < at('supabaseInit.js'));
    assert.ok(at('/landing/signInReturn.js') < at('landing.js'));
    assert.ok(page.split('</head>')[0].includes('<script src="/landing/signInReturn.js"></script>'), 'in the head');
});

test('the app reads its address before its sign-in module starts', async () => {
    const main = scriptCode(await text('main.js'));
    const read = main.indexOf('const signInReturn = readSignInReturn(window.location.hash, window.location.search);');
    assert.ok(read > 0, 'main.js no longer reads what a sign-in link left');
    assert.ok(read < main.indexOf('await window.breakside.auth.initializeAuth();'));
});

test('neither page shows what the address says, and neither goes by the tag alone', async () => {
    const main = scriptCode(await text('main.js'));
    const landing = scriptCode(await text('landing/landing.js'));
    for (const [name, code] of [['main.js', main], ['landing/landing.js', landing]]) {
        // No reading of the failure's words, and no reading of the tag, outside the reader.
        assert.ok(!/get\(\s*['"]error(_description|_code)?['"]\s*\)/.test(code), `${name} reads a failure from the address itself`);
        assert.ok(!/type=recovery/.test(code), `${name} looks for the tag itself`);
    }
    // The form that asks for no current password opens in two places each:
    // for the session the address carried, and for the library's own event.
    assert.match(main, /if \(isRecoverySession\(signInReturn, window\.breakside\.auth\.getCurrentSession\(\)\)\) \{\s*showChangePasswordDialog\(\{ recovery: true \}\);/);
    assert.equal(main.match(/showChangePasswordDialog\(\{ recovery: true \}\)/g).length, 2);
    assert.match(main, /case 'PASSWORD_RECOVERY':\s*showChangePasswordDialog\(\{ recovery: true \}\);/);
    assert.match(landing, /if \(signInReturn && window\.BREAKSIDE_SIGNIN_RETURN\.isRecoverySession\(signInReturn, session\)\) \{\s*showNewPasswordForm\(\);/);
    assert.match(landing, /if \(event === 'PASSWORD_RECOVERY'\) \{\s*if \(!inRecoveryMode\(\)\) showNewPasswordForm\(\);/);
    assert.equal(landing.match(/showNewPasswordForm\(\)/g).length, 3, 'the function itself and its two callers');
});
