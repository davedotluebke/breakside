/*
 * What a sign-in left in the address of the page it came back to
 * (utils/signInReturn.js, and its classic twin landing/signInReturn.js).
 *
 * An address is text that anyone can write into a link. So a failure is told
 * in a sentence of the site's own, never in the address's words; and a
 * session is taken from an address only as the answer to a sign-in this
 * browser started, which the button that sends a visitor to Google notes
 * before they go. One with a mail link's tag is never taken.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { pageCode, scriptCode } from './sourceText.mjs';

import {
    LINK_RAN_OUT, SIGN_IN_NOT_FINISHED, SIGN_IN_NOT_ASKED_HERE, LINK_OF_OLDER_KIND,
    SIGN_IN_STARTED_KEY, SIGN_IN_RETURN_WITHIN_MS,
    readSignInReturn, noteSignInStarted, settleSignInReturn, addressWithoutSignInResult,
} from '../../utils/signInReturn.js';

const twinSource = await readFile(new URL('../../landing/signInReturn.js', import.meta.url), 'utf8');
const twinWindow = { URLSearchParams };
new Function('window', twinSource)(twinWindow);
const twin = twinWindow.BREAKSIDE_SIGNIN_RETURN;

/** Both copies, held to the same cases. */
const COPIES = [
    ['utils/signInReturn.js', {
        read: readSignInReturn, noteStarted: noteSignInStarted, settle: settleSignInReturn, without: addressWithoutSignInResult,
        LINK_RAN_OUT, SIGN_IN_NOT_FINISHED, SIGN_IN_NOT_ASKED_HERE, LINK_OF_OLDER_KIND,
    }],
    ['landing/signInReturn.js', twin],
];

const SESSION = '#access_token=token-a&expires_in=3600&refresh_token=refresh-a&token_type=bearer';

/** What an address with nothing of a sign-in in it reads as. */
const NOTHING = { session: false, ofMailLink: false, failed: false, message: null };
/** What is settled for it: nothing to take, to take off, or to say. */
const UNTOUCHED = { take: false, answered: false, message: null };

/** A storage as a page has it, that can be looked into. */
function storageWith(entries = {}) {
    const held = new Map(Object.entries(entries));
    return {
        getItem: key => (held.has(key) ? held.get(key) : null),
        setItem: (key, value) => { held.set(key, String(value)); },
        removeItem: key => { held.delete(key); },
        keys: () => [...held.keys()],
    };
}

const NOW = 1_800_000_000_000;
const MINUTE = 60 * 1000;
/** A storage in which the button was pressed `ago` milliseconds before NOW. */
function pressed(copy, ago = 5000) {
    const storage = storageWith();
    copy.noteStarted(storage, NOW - ago);
    return storage;
}

for (const [name, copy] of COPIES) {
    test(`${name}: an address with nothing of a sign-in link says nothing`, () => {
        for (const hash of ['', '#', '#from-app', '#features', undefined, null]) {
            assert.deepEqual(copy.read(hash), NOTHING, String(hash));
        }
    });

    test(`${name}: a session in the address, and whether it is a mail link's`, () => {
        assert.deepEqual(copy.read(SESSION), { ...NOTHING, session: true });
        for (const tag of ['recovery', 'signup', 'magiclink', 'invite', 'email_change', 'anything']) {
            assert.deepEqual(copy.read(`${SESSION}&type=${tag}`), { ...NOTHING, session: true, ofMailLink: true }, tag);
            assert.deepEqual(copy.read(`#type=${tag}&${SESSION.slice(1)}`), { ...NOTHING, session: true, ofMailLink: true }, tag);
        }
        // As Google's answer really comes: more names, one of them empty.
        assert.deepEqual(copy.read('#access_token=a&expires_at=2&expires_in=1&provider_token=p&refresh_token=b&sb=&token_type=bearer'),
            { ...NOTHING, session: true });
        // In the query as well: the sign-in library reads both.
        assert.deepEqual(copy.read('', '?access_token=token-q'), { ...NOTHING, session: true });
        // Half a session is one: the token is what names it.
        assert.equal(copy.read('#access_token=token-a').session, true);
    });

    test(`${name}: with no token there is no session, whatever else the address says`, () => {
        for (const hash of [
            '#type=recovery', '#type=signup&access_token=', '#access_token&type=recovery',
            '#refresh_token=refresh-a&type=signup', '#token_hash=abc&type=recovery', '#my_access_token=token-a',
        ]) {
            assert.deepEqual(copy.read(hash), NOTHING, hash);
        }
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

    test(`${name}: an address that says it failed carries no session, whatever stands beside it`, () => {
        for (const hash of [
            `${SESSION}&error_description=x`, `${SESSION}&type=recovery&error=x`,
            `#error_code=otp_expired&type=recovery&${SESSION.slice(1)}`,
        ]) {
            const found = copy.read(hash);
            assert.equal(found.failed, true, hash);
            assert.equal(found.session, false, hash);
            assert.equal(found.ofMailLink, false, hash);
        }
    });

    // ── Whether a session is taken ──────────────────────────────────────

    test(`${name}: a session is taken from the address when this browser asked for one, once`, () => {
        const storage = pressed(copy);
        assert.deepEqual(storage.keys(), [SIGN_IN_STARTED_KEY]);
        // The sentence is for a page that finds nobody signed in afterwards:
        // the sign-in service may still say no.
        assert.deepEqual(copy.settle(copy.read(SESSION), storage, NOW),
            { take: true, answered: true, message: copy.SIGN_IN_NOT_FINISHED });
        // The note is used up: the same address again, or another, is not taken.
        assert.deepEqual(storage.keys(), []);
        assert.deepEqual(copy.settle(copy.read(SESSION), storage, NOW),
            { take: false, answered: true, message: copy.SIGN_IN_NOT_ASKED_HERE });
    });

    test(`${name}: a session nobody here asked for is not taken, and is told as such`, () => {
        for (const [hash, search] of [
            [SESSION, ''],
            ['#access_token=token-a', ''],
            // In the query too, where the library would read it as well.
            ['', '?access_token=token-a&refresh_token=b&expires_in=3600&token_type=bearer'],
        ]) {
            assert.deepEqual(copy.settle(copy.read(hash, search), storageWith(), NOW),
                { take: false, answered: true, message: copy.SIGN_IN_NOT_ASKED_HERE }, hash + search);
        }
    });

    test(`${name}: a mail link's session is never taken, and is not what the note is for`, () => {
        for (const tag of ['recovery', 'signup', 'anything+at+all']) {
            for (const storage of [storageWith(), pressed(copy)]) {
                const before = storage.keys();
                assert.deepEqual(copy.settle(copy.read(`${SESSION}&type=${tag}`), storage, NOW),
                    { take: false, answered: true, message: copy.LINK_OF_OLDER_KIND }, tag);
                assert.deepEqual(storage.keys(), before, `${tag}: the note is left for the answer from Google`);
            }
        }
    });

    test(`${name}: the note is good for ten minutes, either way of the clock`, () => {
        const settledAfter = ago => copy.settle(copy.read(SESSION), pressed(copy, ago), NOW).take;
        for (const ago of [0, 1, 5 * MINUTE, SIGN_IN_RETURN_WITHIN_MS, -1, -5 * MINUTE, -SIGN_IN_RETURN_WITHIN_MS]) {
            assert.equal(settledAfter(ago), true, String(ago));
        }
        for (const ago of [SIGN_IN_RETURN_WITHIN_MS + 1, 60 * MINUTE, -SIGN_IN_RETURN_WITHIN_MS - 1, -60 * MINUTE]) {
            assert.equal(settledAfter(ago), false, String(ago));
        }
        assert.equal(SIGN_IN_RETURN_WITHIN_MS, 10 * MINUTE);
    });

    test(`${name}: a note that is not one counts for nothing, and is removed all the same`, () => {
        for (const raw of ['', '1', 'true', 'null', '{}', '[]', '{"at":"1800000000000"}', '{"at":null}', '{"at":NaN}', 'not json', '{"at":']) {
            const storage = storageWith({ [SIGN_IN_STARTED_KEY]: raw });
            assert.equal(copy.settle(copy.read(SESSION), storage, NOW).take, false, raw);
            assert.deepEqual(storage.keys(), [], raw);
        }
    });

    test(`${name}: an address with no result leaves the note for the one that has it`, () => {
        // Another page of the site, opened while the visitor is away at Google.
        for (const hash of ['', '#from-app', '#type=recovery', '#token_hash=abc&type=signup', '#refresh_token=refresh-a']) {
            const storage = pressed(copy);
            assert.deepEqual(copy.settle(copy.read(hash), storage, NOW), UNTOUCHED, hash);
            assert.deepEqual(storage.keys(), [SIGN_IN_STARTED_KEY], hash);
        }
        const storage = pressed(copy);
        copy.settle(copy.read(''), storage, NOW);
        assert.equal(copy.settle(copy.read(SESSION), storage, NOW).take, true);
    });

    test(`${name}: a failure ends the sign-in that was started, and is never taken`, () => {
        for (const hash of ['#error=access_denied', '#error_code=otp_expired&error_description=x', `${SESSION}&error=x`]) {
            const storage = pressed(copy);
            const found = copy.read(hash);
            const settled = copy.settle(found, storage, NOW);
            assert.deepEqual(settled, { take: false, answered: true, message: found.message }, hash);
            assert.deepEqual(storage.keys(), [], hash);
        }
    });

    test(`${name}: with storage off nothing is taken, and nothing throws`, () => {
        const off = {
            getItem() { throw new Error('off'); }, setItem() { throw new Error('off'); }, removeItem() { throw new Error('off'); },
        };
        copy.noteStarted(off, NOW);
        copy.noteStarted(null, NOW);
        for (const storage of [off, null, undefined]) {
            assert.deepEqual(copy.settle(copy.read(SESSION), storage, NOW),
                { take: false, answered: true, message: copy.SIGN_IN_NOT_ASKED_HERE });
        }
    });

    test(`${name}: the address without a result keeps the rest of its query`, () => {
        for (const [pathname, search, rest] of [
            ['/', '', '/'],
            ['/', '?api=reset', '/?api=reset'],
            ['/landing/join.html', '?code=ABCD1234', '/landing/join.html?code=ABCD1234'],
            ['/landing/join.html', '?code=ABCD1234&access_token=a&refresh_token=b&expires_in=1&expires_at=2&token_type=bearer&type=signup', '/landing/join.html?code=ABCD1234'],
            ['/landing/', '?reset=true&error=a&error_code=b&error_description=c', '/landing/?reset=true'],
            ['/', '?provider_token=a&provider_refresh_token=b&testMode=true', '/?testMode=true'],
            // The tag goes with a result, and stays without one.
            ['/', '?type=recovery', '/?type=recovery'],
            ['', '', '/'],
            [undefined, undefined, '/'],
        ]) {
            assert.equal(copy.without(pathname, search), rest, `${pathname}${search}`);
        }
        // No name a result goes by is left, whatever the order.
        const left = copy.without('/x', '?type=a&access_token=1&access_token=2&code=C');
        assert.equal(left, '/x?code=C');
    });
}

test('the two copies say the same', () => {
    assert.equal(twin.LINK_RAN_OUT, LINK_RAN_OUT);
    assert.equal(twin.SIGN_IN_NOT_FINISHED, SIGN_IN_NOT_FINISHED);
    assert.equal(twin.SIGN_IN_NOT_ASKED_HERE, SIGN_IN_NOT_ASKED_HERE);
    assert.equal(twin.LINK_OF_OLDER_KIND, LINK_OF_OLDER_KIND);
    // Each is a sentence or two of its own, and says what to do next.
    const sentences = [LINK_RAN_OUT, SIGN_IN_NOT_FINISHED, SIGN_IN_NOT_ASKED_HERE, LINK_OF_OLDER_KIND];
    assert.equal(new Set(sentences).size, sentences.length);
    for (const sentence of sentences) assert.match(sentence, /^[A-Z].{20,}(Please try again|[Aa]sk for a new (one|mail))\.$/);
    // One copy's note is the other's: the landing page starts a Google
    // sign-in that comes back to the app.
    const across = storageWith();
    twin.noteStarted(across, NOW);
    assert.equal(settleSignInReturn(readSignInReturn(SESSION), across, NOW).take, true);
    noteSignInStarted(across, NOW);
    assert.equal(twin.settle(twin.read(SESSION), across, NOW).take, true);
    for (const hash of [
        '', '#', '#from-app', SESSION, `${SESSION}&type=recovery`, `${SESSION}&type=signup`, '#type=recovery',
        '#error=access_denied&error_code=otp_expired&error_description=Email+link+is+invalid+or+has+expired',
        '#error_description=anything', `${SESSION}&type=recovery&error=x`, '#access_token=token-a&type=recovery&type=signup',
        '#type=signup&access_token=token-b&type=recovery&access_token=token-a', 'access_token=token-a&type=recovery',
        '#%zz', '#access_token=a%20b&type=recovery',
    ]) {
        assert.deepEqual(twin.read(hash), readSignInReturn(hash), hash);
        for (const storage of [() => storageWith(), () => pressed(twin), () => pressed(twin, 11 * MINUTE)]) {
            assert.deepEqual(twin.settle(twin.read(hash), storage(), NOW), settleSignInReturn(readSignInReturn(hash), storage(), NOW), hash);
        }
        const query = `?${hash.replace(/^#/, '')}&code=ABCD1234`;
        assert.equal(twin.without('/landing/', query), addressWithoutSignInResult('/landing/', query), query);
    }
});

test('where an address names a thing twice, the reader takes what the sign-in library takes', () => {
    // The library reads the fragment into a table and then the query over
    // it, so the last of two wins, and the query wins over the fragment.
    for (const [name, copy] of COPIES) {
        const tagged = (hash, search) => copy.read(hash, search).ofMailLink;
        assert.equal(tagged(`${SESSION}&type=signup&type=`), false, name);
        assert.equal(tagged(`${SESSION}&type=&type=signup`), true, name);
        assert.equal(tagged(SESSION, '?type=recovery'), true, name);
        assert.equal(tagged(`${SESSION}&type=recovery`, '?type='), false, name);
        assert.equal(copy.read(SESSION, '?access_token=').session, false, name);
        assert.equal(copy.read('#access_token=', '?access_token=token-q').session, true, name);
        assert.equal(copy.read(SESSION, '?api=http://localhost:8005&reset=true').session, true, name);
        // A failure named in the query counts as one, as it does for the library.
        assert.deepEqual(copy.read(`${SESSION}&type=recovery`, '?error_code=otp_expired'),
            { ...NOTHING, failed: true, message: copy.LINK_RAN_OUT }, name);
        assert.deepEqual(copy.read('', '?error=access_denied'),
            { ...NOTHING, failed: true, message: copy.SIGN_IN_NOT_FINISHED }, name);
    }
});

test('the landing copy settles what its page\'s address carries when it is loaded, with the page\'s own storage', () => {
    const load = (hash, search, storage) => {
        const page = { URLSearchParams, location: { hash, search, pathname: '/landing/join.html' }, localStorage: storage };
        const replaced = [];
        page.history = { state: { a: 1 }, replaceState: (state, _title, to) => { replaced.push([state, to]); } };
        new Function('window', twinSource)(page);
        return { api: page.BREAKSIDE_SIGNIN_RETURN, replaced };
    };
    const asked = storageWith({ [SIGN_IN_STARTED_KEY]: JSON.stringify({ at: Date.now() - 1000 }) });
    assert.equal(load(SESSION, '', asked).api.fromAddress.take, true);
    assert.deepEqual(asked.keys(), [], 'used up as the page was opened');
    assert.equal(load(SESSION, '', asked).api.fromAddress.take, false);
    assert.deepEqual(load(SESSION, '', storageWith()).api.fromAddress,
        { take: false, answered: true, message: SIGN_IN_NOT_ASKED_HERE });
    assert.deepEqual(load('#error_code=otp_expired', '', storageWith()).api.fromAddress,
        { take: false, answered: true, message: LINK_RAN_OUT });
    assert.deepEqual(load('', '?code=ABCD1234', storageWith()).api.fromAddress, UNTOUCHED);
    // Loaded with no address to read (as in the tests above): nothing, and no fault.
    assert.deepEqual(twin.fromAddress, UNTOUCHED);
    // A page whose storage cannot be had takes nothing, and does not throw.
    const page = { URLSearchParams, location: { hash: SESSION, search: '' }, get localStorage() { throw new Error('off'); } };
    new Function('window', twinSource)(page);
    assert.deepEqual(page.BREAKSIDE_SIGNIN_RETURN.fromAddress,
        { take: false, answered: true, message: SIGN_IN_NOT_ASKED_HERE });
    // Taking the result off keeps the invite code and the entry's state.
    const opened = load(`${SESSION}`, '?code=ABCD1234&access_token=x', storageWith());
    opened.api.clearAddress();
    assert.deepEqual(opened.replaced, [[{ a: 1 }, '/landing/join.html?code=ABCD1234']]);
});

// ── The pages that use it ───────────────────────────────────────────────

const text = async path => readFile(new URL(`../../${path}`, import.meta.url), 'utf8');

test('the sign-in library reads an address only where that was settled', async () => {
    // The landing pages: the bootstrap goes by what the head's script settled.
    const landing = scriptCode(await text('landing/supabaseInit.js'));
    assert.match(landing, /const SESSION_FROM_ADDRESS = !!\(window\.BREAKSIDE_SIGNIN_RETURN\s*&& window\.BREAKSIDE_SIGNIN_RETURN\.fromAddress\s*&& window\.BREAKSIDE_SIGNIN_RETURN\.fromAddress\.take === true\);/);
    assert.match(landing, /createClient\(SUPABASE_URL, SUPABASE_ANON_KEY, \{\s*auth: \{ lock: noOpLock, detectSessionInUrl: SESSION_FROM_ADDRESS \}\s*\}\);/);
    // The app: off unless main.js says so.
    const auth = scriptCode(await text('auth/auth.js'));
    assert.match(auth, /async function initializeAuth\(\{ sessionFromAddress = false \} = \{\}\) \{/);
    assert.match(auth, /detectSessionInUrl: sessionFromAddress === true,/);
    // And no other client is made.
    for (const [name, code] of [['landing/supabaseInit.js', landing], ['auth/auth.js', auth]]) {
        assert.equal(code.split('createClient(').length - 1, 1, name);
        assert.equal(code.split('detectSessionInUrl').length - 1, 1, name);
    }
});

test('every button that sends a visitor to Google leaves the note first', async () => {
    for (const [name, note] of [
        ['auth/auth.js', /noteSignInStarted\(window\.localStorage, Date\.now\(\)\);/],
        ['landing/landing.js', /window\.BREAKSIDE_SIGNIN_RETURN\.noteStarted\(localStorage, Date\.now\(\)\);/],
        ['landing/join.js', /window\.BREAKSIDE_SIGNIN_RETURN\.noteStarted\(localStorage, Date\.now\(\)\);/],
    ]) {
        const code = scriptCode(await text(name));
        const leaves = code.split('signInWithOAuth(').length - 1;
        assert.equal(leaves, 1, `${name} sends a visitor away in one place`);
        const noted = code.match(note);
        assert.ok(noted, `${name} leaves no note`);
        assert.ok(noted.index < code.indexOf('signInWithOAuth('), `${name} leaves the note after the visitor has gone`);
        assert.ok(code.indexOf('signInWithOAuth(') - noted.index < 400, `${name}: the note belongs right before it`);
    }
});

test('the landing page and the invite page read their address in the head, before the sign-in library has a client', async () => {
    // The library is told whether to read the address as its client is made.
    for (const [name, own] of [['landing/index.html', 'landing.js'], ['landing/join.html', '/landing/join.js']]) {
        const page = pageCode(await text(name));
        const scripts = [...page.matchAll(/<script\b[^>]*\bsrc="([^"]+)"/g)].map(found => found[1]);
        const at = file => { const index = scripts.findIndex(src => src.endsWith(file)); assert.ok(index >= 0, `${file} is not loaded by ${name}`); return index; };
        assert.ok(at('/landing/signInReturn.js') < at('/vendor/supabase-js.min.js'), name);
        assert.ok(at('/landing/signInReturn.js') < at('supabaseInit.js'), name);
        assert.ok(at('/landing/signInReturn.js') < at(own), name);
        assert.ok(page.split('</head>')[0].includes('<script src="/landing/signInReturn.js"></script>'), `${name}: in the head`);
    }
    // The confirm page has no use for one: a session in its address is
    // never taken (supabaseInit.js, with no reader loaded).
    assert.ok(!pageCode(await text('landing/confirm.html')).includes('signInReturn.js'));
});

test('the app reads its address, and settles what becomes of it, before its sign-in module starts', async () => {
    const main = scriptCode(await text('main.js'));
    const settled = main.search(/const fromAddress = settleSignInReturn\(\s*readSignInReturn\(window\.location\.hash, window\.location\.search\), noteStorage, Date\.now\(\)\);/);
    assert.ok(settled > 0, 'main.js no longer settles what a sign-in left in its address');
    // The one start of the sign-in module, told what was settled and nothing else.
    const started = main.indexOf('await window.breakside.auth.initializeAuth({ sessionFromAddress: fromAddress.take });');
    assert.ok(started > settled, 'main.js no longer tells its sign-in module what was settled');
    assert.equal(main.split('initializeAuth(').length - 1, 1, 'one start, and no other');
    assert.equal(main.split('settleSignInReturn(').length - 1, 1, 'settled once: the note is used up by it');
});

test('no page shows what the address says, and nothing an address says opens a form for a new password', async () => {
    const main = scriptCode(await text('main.js'));
    const landing = scriptCode(await text('landing/landing.js'));
    const join = scriptCode(await text('landing/join.js'));
    for (const [name, code] of [['main.js', main], ['landing/landing.js', landing], ['landing/join.js', join]]) {
        // No reading of the failure's words, of a session or of its tag, outside the reader.
        assert.ok(!/get\(\s*['"](error(_description|_code)?|access_token|type)['"]\s*\)/.test(code), `${name} reads a sign-in's result from the address itself`);
        assert.ok(!/['"`#?&](access_token|refresh_token|error_description|type=)/.test(code), `${name} looks for a sign-in's result itself`);
    }
    // The form that asks for no current password opens in one place each: for
    // the library's own event, when a reset link was finished on the confirm
    // page.
    assert.equal(main.match(/showChangePasswordDialog\(\{ recovery: true \}\)/g).length, 1);
    assert.match(main, /case 'PASSWORD_RECOVERY':\s*showChangePasswordDialog\(\{ recovery: true \}\);/);
    assert.equal(landing.match(/showNewPasswordForm\(\)/g).length, 2, 'the function itself and its one caller');
    assert.match(landing, /if \(event === 'PASSWORD_RECOVERY'\) \{\s*if \(!inRecoveryMode\(\)\) showNewPasswordForm\(\);/);
});
