/*
 * What a sign-in left in the address of the page it came back to
 * (utils/signInReturn.js, and its classic twin landing/signInReturn.js).
 *
 * An address is text that anyone can write into a link. So a failure is told
 * in a sentence of the site's own, never in the address's words; and a
 * session is taken from an address only as the answer to a sign-in this
 * browser started: the button that sends a visitor to Google makes up a
 * value, notes it, and the answer has to bring it back. A session with a mail
 * link's tag is never taken.
 *
 * What the sign-in library reads from an address, and when, is asked of the
 * library itself: the copy in vendor/, which is the one the pages load.
 * Replacing that copy has to pass here.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import { readFile } from 'node:fs/promises';
import { pageCode, scriptCode } from './sourceText.mjs';

import {
    LINK_RAN_OUT, SIGN_IN_NOT_FINISHED, SIGN_IN_NOT_ASKED_HERE, LINK_OF_OLDER_KIND,
    SIGN_IN_STARTED_KEY, SIGN_IN_RETURN_WITHIN_MS, SIGN_IN_MARK,
    readSignInReturn, noteSignInStarted, settleSignInReturn, addressWithoutSignInResult,
} from '../../utils/signInReturn.js';

const twinSource = await readFile(new URL('../../landing/signInReturn.js', import.meta.url), 'utf8');
const twinWindow = { URL, URLSearchParams, crypto };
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
const NOTHING = { session: false, ofMailLink: false, failed: false, mark: null, message: null };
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
/** The page the answer is asked to come back to. */
const PAGE = 'https://site.test/';

/**
 * The button was pressed `ago` milliseconds before NOW: the storage it left
 * its note in, and the query of the address its answer comes back to.
 */
function pressed(copy, ago = 5000, storage = storageWith()) {
    const back = new URL(copy.noteStarted(PAGE, storage, NOW - ago));
    return { storage, search: back.search, mark: back.searchParams.get(SIGN_IN_MARK) };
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
            // Named and left empty is named.
            ['#error_description=', copy.SIGN_IN_NOT_FINISHED],
            ['#error=', copy.SIGN_IN_NOT_FINISHED],
            [`${SESSION}&error_code=`, copy.SIGN_IN_NOT_FINISHED],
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
        const { storage, search } = pressed(copy);
        assert.deepEqual(storage.keys(), [SIGN_IN_STARTED_KEY]);
        // The sentence is for a page that finds nobody signed in afterwards:
        // the sign-in service may still say no.
        assert.deepEqual(copy.settle(copy.read(SESSION, search), storage, NOW),
            { take: true, answered: true, message: copy.SIGN_IN_NOT_FINISHED });
        // The note is used up: the same address again is not taken.
        assert.deepEqual(storage.keys(), []);
        assert.deepEqual(copy.settle(copy.read(SESSION, search), storage, NOW),
            { take: false, answered: true, message: copy.SIGN_IN_NOT_ASKED_HERE });
    });

    test(`${name}: while a sign-in is under way, only its own answer is taken`, () => {
        // Google was chosen and given up, or is still being asked. An address
        // from anywhere else cannot name the value the button made up, and
        // leaves the note for the answer that can.
        const { storage, search, mark } = pressed(copy);
        const foreign = [
            '', '?', `?${SIGN_IN_MARK}=`, `?${SIGN_IN_MARK}=1`, `?${SIGN_IN_MARK}=null`, `?${SIGN_IN_MARK}=${mark.slice(1)}`,
            `?${SIGN_IN_MARK}=${mark.toUpperCase()}x`, `?${SIGN_IN_MARK}=${mark}&${SIGN_IN_MARK}=`, `?${SIGN_IN_MARK}s=${mark}`,
        ];
        for (const query of foreign) {
            assert.deepEqual(copy.settle(copy.read(SESSION, query), storage, NOW),
                { take: false, answered: true, message: copy.SIGN_IN_NOT_ASKED_HERE }, query);
            // A failure that is not its own does not end it either.
            assert.equal(copy.settle(copy.read('#error=access_denied', query), storage, NOW).take, false, query);
            assert.deepEqual(storage.keys(), [SIGN_IN_STARTED_KEY], query);
        }
        assert.equal(copy.settle(copy.read(SESSION, search), storage, NOW).take, true);
    });

    test(`${name}: of two presses the later one counts`, () => {
        const first = pressed(copy);
        const second = pressed(copy, 1000, first.storage);
        assert.notEqual(first.mark, second.mark);
        assert.equal(copy.settle(copy.read(SESSION, first.search), first.storage, NOW).take, false);
        assert.equal(copy.settle(copy.read(SESSION, second.search), first.storage, NOW).take, true);
    });

    test(`${name}: the answer is asked for at the same page, with a value of its own in the query`, () => {
        const back = (page, storage = storageWith()) => copy.noteStarted(page, storage, NOW);
        const values = new Set();
        for (let i = 0; i < 50; i++) {
            const address = new URL(back(PAGE));
            assert.equal(address.origin + address.pathname, PAGE);
            assert.equal(address.hash, '');
            assert.deepEqual([...address.searchParams.keys()], [SIGN_IN_MARK]);
            assert.match(address.searchParams.get(SIGN_IN_MARK), /^[0-9a-f]{32}$/);
            values.add(address.searchParams.get(SIGN_IN_MARK));
        }
        assert.equal(values.size, 50);
        // The rest of the query stays, an earlier value does not, and nothing
        // is left after a # for the answer to be written behind.
        const invite = new URL(back('https://site.test/landing/join.html?code=ABCD1234&api=http%3A%2F%2Flocalhost%3A8005&signin=old#top'));
        assert.equal(invite.pathname, '/landing/join.html');
        assert.equal(invite.searchParams.get('code'), 'ABCD1234');
        assert.equal(invite.searchParams.get('api'), 'http://localhost:8005');
        assert.equal(invite.searchParams.getAll(SIGN_IN_MARK).length, 1);
        assert.notEqual(invite.searchParams.get(SIGN_IN_MARK), 'old');
        assert.equal(invite.hash, '');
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
            for (const { storage, search } of [{ storage: storageWith(), search: '' }, pressed(copy)]) {
                const before = storage.keys();
                assert.deepEqual(copy.settle(copy.read(`${SESSION}&type=${tag}`, search), storage, NOW),
                    { take: false, answered: true, message: copy.LINK_OF_OLDER_KIND }, tag);
                assert.deepEqual(storage.keys(), before, `${tag}: the note is left for the answer from Google`);
            }
        }
    });

    test(`${name}: the note is good for ten minutes, either way of the clock`, () => {
        const settledAfter = (ago) => {
            const { storage, search } = pressed(copy, ago);
            return copy.settle(copy.read(SESSION, search), storage, NOW).take;
        };
        for (const ago of [0, 1, 5 * MINUTE, SIGN_IN_RETURN_WITHIN_MS, -1, -5 * MINUTE, -SIGN_IN_RETURN_WITHIN_MS]) {
            assert.equal(settledAfter(ago), true, String(ago));
        }
        for (const ago of [SIGN_IN_RETURN_WITHIN_MS + 1, 60 * MINUTE, -SIGN_IN_RETURN_WITHIN_MS - 1, -60 * MINUTE]) {
            assert.equal(settledAfter(ago), false, String(ago));
        }
        assert.equal(SIGN_IN_RETURN_WITHIN_MS, 10 * MINUTE);
    });

    test(`${name}: a note that is not one, or has run out, counts for nothing and is removed`, () => {
        for (const raw of [
            '', '1', 'true', 'null', '{}', '[]', 'not json', '{"at":',
            // The value without a time, or with something that is none.
            '{"mark":"m"}', `{"mark":"m","at":"${NOW}"}`, '{"mark":"m","at":null}', `{"mark":"m","at":${NOW - 11 * MINUTE}}`,
            // A time without a value, which any address could answer.
            `{"at":${NOW}}`, `{"mark":"","at":${NOW}}`, `{"mark":null,"at":${NOW}}`, `{"mark":7,"at":${NOW}}`,
        ]) {
            for (const query of ['', `?${SIGN_IN_MARK}=`, `?${SIGN_IN_MARK}=m`, `?${SIGN_IN_MARK}=null`, `?${SIGN_IN_MARK}=7`, `?${SIGN_IN_MARK}=undefined`]) {
                const storage = storageWith({ [SIGN_IN_STARTED_KEY]: raw });
                assert.equal(copy.settle(copy.read(SESSION, query), storage, NOW).take, false, raw + query);
                assert.deepEqual(storage.keys(), [], raw + query);
            }
        }
    });

    test(`${name}: an address with no result leaves the note for the one that has it`, () => {
        // Another page of the site, opened while the visitor is away at Google.
        const { storage, search } = pressed(copy);
        for (const hash of ['', '#from-app', '#type=recovery', '#token_hash=abc&type=signup', '#refresh_token=refresh-a']) {
            for (const query of ['', search]) {
                assert.deepEqual(copy.settle(copy.read(hash, query), storage, NOW), UNTOUCHED, hash + query);
                assert.deepEqual(storage.keys(), [SIGN_IN_STARTED_KEY], hash + query);
            }
        }
        assert.equal(copy.settle(copy.read(SESSION, search), storage, NOW).take, true);
    });

    test(`${name}: a failure ends the sign-in that was started, and is never taken`, () => {
        for (const hash of ['#error=access_denied', '#error_code=otp_expired&error_description=x', `${SESSION}&error=x`]) {
            const { storage, search } = pressed(copy);
            const found = copy.read(hash, search);
            const settled = copy.settle(found, storage, NOW);
            assert.deepEqual(settled, { take: false, answered: true, message: found.message }, hash);
            assert.deepEqual(storage.keys(), [], hash);
            assert.equal(copy.settle(copy.read(SESSION, search), storage, NOW).take, false, hash);
        }
    });

    test(`${name}: with storage off nothing is taken, and nothing throws`, () => {
        const off = {
            getItem() { throw new Error('off'); }, setItem() { throw new Error('off'); }, removeItem() { throw new Error('off'); },
        };
        for (const storage of [off, null, undefined]) {
            const { search } = pressed(copy, 0, storage);
            assert.deepEqual(copy.settle(copy.read(SESSION, search), storage, NOW),
                { take: false, answered: true, message: copy.SIGN_IN_NOT_ASKED_HERE });
        }
        // A note that cannot be used up would answer twice: it does not once.
        const kept = pressed(copy);
        kept.storage.removeItem = () => { throw new Error('off'); };
        assert.equal(copy.settle(copy.read(SESSION, kept.search), kept.storage, NOW).take, false);
    });

    test(`${name}: the address without a result keeps the rest of its query`, () => {
        for (const [pathname, search, rest] of [
            ['/', '', '/'],
            ['/', '?api=reset', '/?api=reset'],
            ['/landing/join.html', '?code=ABCD1234', '/landing/join.html?code=ABCD1234'],
            ['/landing/join.html', '?code=ABCD1234&access_token=a&refresh_token=b&expires_in=1&expires_at=2&token_type=bearer&type=signup', '/landing/join.html?code=ABCD1234'],
            ['/landing/', '?reset=true&error=a&error_code=b&error_description=c', '/landing/?reset=true'],
            ['/', '?provider_token=a&provider_refresh_token=b&testMode=true', '/?testMode=true'],
            // The value the answer brought back goes with it.
            ['/', '?signin=0f0f', '/'],
            ['/landing/join.html', '?code=ABCD1234&signin=0f0f&error=a', '/landing/join.html?code=ABCD1234'],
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
    const leftByTwin = pressed(twin);
    assert.equal(settleSignInReturn(readSignInReturn(SESSION, leftByTwin.search), leftByTwin.storage, NOW).take, true);
    const leftByApp = pressed(COPIES[0][1]);
    assert.equal(twin.settle(twin.read(SESSION, leftByApp.search), leftByApp.storage, NOW).take, true);
    for (const hash of [
        '', '#', '#from-app', SESSION, `${SESSION}&type=recovery`, `${SESSION}&type=signup`, '#type=recovery',
        '#error=access_denied&error_code=otp_expired&error_description=Email+link+is+invalid+or+has+expired',
        '#error_description=anything', `${SESSION}&type=recovery&error=x`, '#access_token=token-a&type=recovery&type=signup',
        '#type=signup&access_token=token-b&type=recovery&access_token=token-a', 'access_token=token-a&type=recovery',
        '#%zz', '#access_token=a%20b&type=recovery',
    ]) {
        assert.deepEqual(twin.read(hash), readSignInReturn(hash), hash);
        for (const ago of [null, 5000, 11 * MINUTE]) {
            const settledBy = (copy) => {
                const { storage, search } = ago === null ? { storage: storageWith(), search: '' } : pressed(copy, ago);
                return { ...copy.settle(copy.read(hash, search), storage, NOW), left: storage.keys() };
            };
            assert.deepEqual(settledBy(twin), settledBy(COPIES[0][1]), `${hash}, pressed ${ago} ms ago`);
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
        const page = { URL, URLSearchParams, crypto, location: { hash, search, pathname: '/landing/join.html' }, localStorage: storage };
        const replaced = [];
        page.history = { state: { a: 1 }, replaceState: (state, _title, to) => { replaced.push([state, to]); } };
        new Function('window', twinSource)(page);
        return { api: page.BREAKSIDE_SIGNIN_RETURN, replaced };
    };
    const asked = storageWith();
    const { search } = new URL(noteSignInStarted('https://site.test/landing/join.html?code=ABCD1234', asked, Date.now() - 1000));
    assert.equal(load(SESSION, '?code=ABCD1234', asked).api.fromAddress.take, false, 'an answer without the value');
    assert.equal(load(SESSION, search, asked).api.fromAddress.take, true);
    assert.deepEqual(asked.keys(), [], 'used up as the page was opened');
    assert.equal(load(SESSION, search, asked).api.fromAddress.take, false);
    assert.deepEqual(load(SESSION, '', storageWith()).api.fromAddress,
        { take: false, answered: true, message: SIGN_IN_NOT_ASKED_HERE });
    assert.deepEqual(load('#error_code=otp_expired', '', storageWith()).api.fromAddress,
        { take: false, answered: true, message: LINK_RAN_OUT });
    assert.deepEqual(load('', '?code=ABCD1234', storageWith()).api.fromAddress, UNTOUCHED);
    // Loaded with no address to read (as in the tests above): nothing, and no fault.
    assert.deepEqual(twin.fromAddress, UNTOUCHED);
    // A page whose storage cannot be had takes nothing, and does not throw.
    const page = { URL, URLSearchParams, crypto, location: { hash: SESSION, search: '' }, get localStorage() { throw new Error('off'); } };
    new Function('window', twinSource)(page);
    assert.deepEqual(page.BREAKSIDE_SIGNIN_RETURN.fromAddress,
        { take: false, answered: true, message: SIGN_IN_NOT_ASKED_HERE });
    // Taking the result off keeps the invite code and the entry's state.
    const opened = load(SESSION, '?code=ABCD1234&access_token=x&signin=0f0f', storageWith());
    opened.api.clearAddress();
    assert.deepEqual(opened.replaced, [[{ a: 1 }, '/landing/join.html?code=ABCD1234']]);
});

// ── The sign-in library's own reading ───────────────────────────────────

const text = async path => readFile(new URL(`../../${path}`, import.meta.url), 'utf8');
const LIBRARY = new vm.Script(await text('vendor/supabase-js.min.js'), { filename: 'vendor/supabase-js.min.js' });
const READER = new vm.Script(twinSource, { filename: 'landing/signInReturn.js' });
const BOOTSTRAP = new vm.Script(await text('landing/supabaseInit.js'), { filename: 'landing/supabaseInit.js' });

/**
 * A stand-in page at `address`, for the library and the landing pages' own
 * scripts to run in. Its address behaves as a browser's does, and
 * `addressChanges` has every change made to it. `service(path)` answers the
 * library's requests.
 */
function pageAt(address, { held = {}, service = () => { throw new TypeError('Failed to fetch'); } } = {}) {
    const here = new URL(address, 'https://site.test/');
    const addressChanges = [];
    const requests = [];
    const storage = storageWith(held);
    const location = {
        get href() { return here.href; },
        get origin() { return here.origin; },
        get host() { return here.host; },
        get hostname() { return here.hostname; },
        get protocol() { return here.protocol; },
        get pathname() { return here.pathname; },
        get search() { return here.search; },
        get hash() { return here.hash; },
        // A browser that is given the fragment it has already does nothing.
        set hash(to) { if (here.hash !== to) { here.hash = to; addressChanges.push(`a new entry, ${here.href}`); } },
    };
    const page = {
        location, localStorage: storage, navigator: { userAgent: 'test' },
        history: { state: { a: 1 }, replaceState: (_state, _title, to) => { here.href = new URL(to, here).href; addressChanges.push(here.href); } },
        document: { visibilityState: 'visible', addEventListener() {}, removeEventListener() {} },
        addEventListener() {}, removeEventListener() {},
        console: { log() {}, info() {}, debug() {}, warn() {}, error() {}, trace() {} },
        setTimeout, clearTimeout, setInterval: () => 0, clearInterval() {}, queueMicrotask, structuredClone,
        URL, URLSearchParams, Headers, Request, Response, AbortController, Blob, FormData, TextEncoder, TextDecoder,
        crypto, atob, btoa, performance, WebSocket: class {},
        fetch: async (url) => {
            const path = new URL(String(url)).pathname.replace('/auth/v1', '');
            requests.push(path);
            return service(path);
        },
    };
    page.window = page;
    page.self = page;
    vm.createContext(page);
    LIBRARY.runInContext(page);
    return { page, storage, addressChanges, requests, goTo: (to) => { here.href = new URL(to, 'https://site.test/').href; }, address: () => here };
}

/** What the library reads from an address: it hands it to a function given as detectSessionInUrl. */
const askTheLibrary = (() => {
    const { page, goTo } = pageAt('/');
    return (address) => {
        goTo(address);
        let read = null;
        page.supabase.createClient('https://sign-in.test', 'anon', { auth: {
            persistSession: false, autoRefreshToken: false, lock: async (_name, _timeout, run) => run(),
            detectSessionInUrl: (_url, found) => { read = { ...found }; return false; },
        } });
        assert.ok(read, 'the library no longer reads the address as its client is made');
        return read;
    };
})();

test('an address says to the reader what it says to the sign-in library', () => {
    const addresses = [
        `/${SESSION}`, `/?${SESSION.slice(1)}`, `/${SESSION}&type=recovery`, `/?type=recovery${SESSION}`,
        // A question mark or a number sign too many belongs to a name, for both.
        `/??type=${SESSION}&type=recovery`, `/??type=recovery${SESSION}`, `/???type=${SESSION}&type=recovery`,
        `/??access_token=a`, `/??error=a${SESSION}`, `/#?${SESSION.slice(1)}&type=recovery`, `/##${SESSION.slice(1)}`,
        `/?#?type=${SESSION.slice(1)}`, `/?&type=&${SESSION}&type=recovery`, `/?type${SESSION}&type=recovery`,
    ];
    // And some thousands put together at random, the same ones every time.
    let seed = 7;
    const below = (n) => { seed = (Math.imul(seed, 1103515245) + 12345) & 0x7fffffff; return (seed >> 8) % n; };
    const pick = list => list[below(list.length)];
    const names = ['access_token', 'access_token', 'refresh_token', 'type', 'type', 'error', 'error_code', 'error_description',
        'signin', 'code', '?type', '?access_token', 'Type', 'access%5Ftoken', 't%79pe', 'type%00', '+type', ' type', 'amp;type'];
    const values = ['', 'a', 'recovery', 'signup', '%20', '+', '%zz', 'a%26type=recovery', '=', '?', 'x;y'];
    const part = () => Array.from({ length: below(6) }, () => `${pick(names)}${below(8) ? '=' : ''}${pick(values)}`).join(pick(['&', '&', '&', '&&', ';', '&?']));
    const lead = () => pick(['', '', '', '?', '??', '&', '/']);
    for (let i = 0; i < 4000; i++) addresses.push(`/${below(3) ? `?${lead()}${part()}` : ''}${below(5) ? `#${lead()}${part()}` : ''}`);

    let sessions = 0;
    let tagged = 0;
    for (const address of addresses) {
        const { hash, search } = new URL(address, 'https://site.test/');
        const library = askTheLibrary(address);
        for (const [name, copy] of COPIES) {
            const found = copy.read(hash, search);
            const said = `${name}: ${address}`;
            // Each thing the library would act on, the reader sees too.
            if (library.access_token) assert.ok(found.session || found.failed, `${said}: a session`);
            if (library.error || library.error_code || library.error_description) assert.ok(found.failed, `${said}: a failure`);
            if (library.access_token && library.type && !found.failed) assert.ok(found.ofMailLink, `${said}: a mail link's tag`);
            // And no session the library would not find.
            if (found.session) assert.ok(library.access_token, `${said}: no session`);
            assert.equal(found.mark, library.signin || null, `${said}: the value`);
        }
        if (library.access_token) sessions++;
        if (library.access_token && library.type) tagged++;
    }
    assert.ok(sessions > 500 && tagged > 200, `too few of the addresses say anything: ${sessions} sessions, ${tagged} tagged`);
});

for (const [name, copy] of COPIES) {
    test(`${name}: the answer is read as it comes, whatever the page's own address said of a sign-in`, () => {
        // The page's query goes along and comes back beside the answer, and
        // the library reads the query over the fragment: a name of its own
        // left in there would count for more than the answer's.
        const names = ['access_token', 'refresh_token', 'expires_in', 'expires_at', 'token_type',
            'provider_token', 'provider_refresh_token', 'error', 'error_code', 'error_description', 'type'];
        const answer = askTheLibrary(`/landing/join.html${SESSION}`);
        assert.deepEqual(Object.keys(answer).sort(), ['access_token', 'expires_in', 'refresh_token', 'token_type']);
        for (const own of [
            ...names.map(one => `${one}=1`), ...names.map(one => `${one}=`), names.map(one => `${one}=1`).join('&'),
            'type=a&type=b', 'refresh%5Ftoken=1', 't%79pe=1', '&&type=1',
        ]) {
            const storage = storageWith();
            const page = `https://site.test/landing/join.html?${own}&code=ABCD1234&${own}&api=http%3A%2F%2Flocalhost%3A8005`;
            const { pathname, search } = new URL(copy.noteStarted(page, storage, NOW));
            const { signin, code, api, ...read } = askTheLibrary(pathname + search + SESSION);
            assert.deepEqual(read, answer, own);
            // The invite, and what else is not a sign-in's, stay.
            assert.deepEqual([code, api], ['ABCD1234', 'http://localhost:8005'], own);
            assert.equal(copy.settle(copy.read(SESSION, search), storage, NOW).take, true, own);
        }
    });
}

test('the landing pages take the result off the address as soon as the library has it', async () => {
    const user = { id: 'account-a', email: 'a@example.org', aud: 'authenticated', app_metadata: {}, user_metadata: {} };
    const part = value => Buffer.from(JSON.stringify(value)).toString('base64url');
    const exp = Math.floor(Date.now() / 1000) + 3600;
    const token = `${part({ alg: 'HS256', typ: 'JWT' })}.${part({ sub: user.id, exp })}.c2ln`;
    const session = `#access_token=${token}&expires_in=3600&expires_at=${exp}&refresh_token=refresh-a&token_type=bearer`;
    const knows = () => new Response(JSON.stringify(user), { status: 200, headers: { 'content-type': 'application/json' } });

    /** The page the answer came back to: its scripts run in the page's order, up to the client. */
    const open = (address, { storage = storageWith(), service } = {}) => {
        const held = Object.fromEntries(storage.keys().map(key => [key, storage.getItem(key)]));
        const opened = pageAt(address, { held, service });
        READER.runInContext(opened.page);
        BOOTSTRAP.runInContext(opened.page);
        const client = vm.runInContext('supabaseClient', opened.page);
        return { ...opened, signedIn: async () => (await client.auth.getSession()).data.session?.user.id ?? null };
    };
    const back = (storage) => {
        const address = new URL(noteSignInStarted('https://site.test/landing/join.html?code=ABCD1234', storage, Date.now()));
        return address.pathname + address.search;
    };
    const CLEAN = 'https://site.test/landing/join.html?code=ABCD1234';

    // The answer to a sign-in started here: off the address before the sign-in
    // service has said a word, and taken all the same.
    const storage = storageWith();
    const taken = open(back(storage) + session, { storage, service: knows });
    assert.equal(taken.address().href, CLEAN);
    assert.equal(await taken.signedIn(), 'account-a');
    assert.deepEqual(taken.requests, ['/user']);
    // In place: the browser's history has no entry with the session in it.
    assert.deepEqual(taken.addressChanges, [CLEAN]);

    // Whatever else the page was opened with: the session on the device is
    // the answer's, and all of it.
    const other = new URL(noteSignInStarted('https://site.test/landing/join.html?code=ABCD1234&refresh_token=refresh-b', storage, Date.now()));
    const same = open(other.pathname + other.search + session, { storage, service: knows });
    assert.equal(await same.signedIn(), 'account-a');
    assert.deepEqual(same.requests, ['/user']);
    const kept = same.storage.keys().map(key => same.storage.getItem(key)).join();
    assert.match(kept, /refresh-a/);
    assert.doesNotMatch(kept, /refresh-b/);

    // The same with no connection: nobody is signed in, and the address is as clean.
    const dropped = open(back(storage) + session, { storage });
    assert.equal(dropped.address().href, CLEAN);
    assert.equal(await dropped.signedIn(), null);
    assert.deepEqual(dropped.addressChanges, [CLEAN]);

    // A session nobody here asked for: the library is not given it.
    const foreign = open(`/landing/join.html?code=ABCD1234${session}`, { service: knows });
    assert.equal(foreign.address().href, CLEAN);
    assert.equal(await foreign.signedIn(), null);
    assert.deepEqual(foreign.requests, []);

    // And an address with nothing of a sign-in in it is left as it is.
    const plain = open('/landing/join.html?code=ABCD1234#top', { service: knows });
    assert.deepEqual(plain.addressChanges, []);

    // With no library at all the page does not work, but its address is clean.
    const without = pageAt(back(storage) + session, { held: Object.fromEntries(storage.keys().map(key => [key, storage.getItem(key)])) });
    READER.runInContext(without.page);
    delete without.page.supabase;
    vm.runInContext('window.supabase = undefined;', without.page);
    assert.throws(() => BOOTSTRAP.runInContext(without.page));
    assert.equal(without.address().href, CLEAN);
});

// ── The pages that use it ───────────────────────────────────────────────

test('the sign-in library reads an address only where that was settled', async () => {
    // The landing pages: the bootstrap goes by what the head's script settled.
    // (The tests above run it, with the library.)
    const landing = scriptCode(await text('landing/supabaseInit.js'));
    assert.match(landing, /detectSessionInUrl: signInReturn\?\.fromAddress\.take === true/);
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
        ['auth/auth.js', /const redirectTo = noteSignInStarted\(`\$\{window\.location\.origin\}\/`, window\.localStorage, Date\.now\(\)\);/],
        ['landing/landing.js', /const redirectTo = window\.BREAKSIDE_SIGNIN_RETURN\.noteStarted\(`\$\{window\.location\.origin\}\/`, localStorage, Date\.now\(\)\);/],
        ['landing/join.js', /const redirectTo = window\.BREAKSIDE_SIGNIN_RETURN\.noteStarted\(window\.location\.href, localStorage, Date\.now\(\)\);/],
    ]) {
        const code = scriptCode(await text(name));
        const leaves = code.split('signInWithOAuth(').length - 1;
        assert.equal(leaves, 1, `${name} sends a visitor away in one place`);
        const noted = code.match(note);
        assert.ok(noted, `${name} leaves no note`);
        const left = code.indexOf('signInWithOAuth(');
        assert.ok(noted.index < left, `${name} leaves the note after the visitor has gone`);
        assert.ok(left - noted.index < 400, `${name}: the note belongs right before it`);
        // And asks for the answer at the address that brings the value back.
        assert.match(code.slice(left, left + 160), /signInWithOAuth\(\{\s*provider: 'google',\s*options: \{ redirectTo \},?\s*\}\)/, name);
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
    const started = main.indexOf('const authStarting = window.breakside.auth.initializeAuth({ sessionFromAddress: fromAddress.take });');
    assert.ok(started > settled, 'main.js no longer tells its sign-in module what was settled');
    // The address is clean before the page waits for anything: the library
    // has read it by then, since the module makes its client first.
    const cleaned = main.search(/if \(fromAddress\.answered\) \{\s*history\.replaceState\(history\.state, '', addressWithoutSignInResult\(window\.location\.pathname, window\.location\.search\)\);/);
    const waited = main.indexOf('await authStarting;');
    assert.ok(started < cleaned && cleaned < waited, 'main.js no longer takes the result off its address before it waits for the sign-in module');
    assert.ok(!/\bawait\b/.test(main.slice(started, waited)), 'main.js waits for something in between');
    const auth = scriptCode(await text('auth/auth.js'));
    const start = auth.slice(auth.indexOf('async function initializeAuth('));
    const untilTheClient = start.slice(0, start.indexOf('createClient('));
    assert.deepEqual(untilTheClient.match(/\bawait [^;]+/g), ['await fn()'], 'auth/auth.js waits for something before it makes its client');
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
