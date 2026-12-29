/*
 * Unit tests for utils/apiOrigin.js: which values the API-base override
 * (`?api=` and the saved `breakside_api_url`) honours, on which pages, and
 * what is kept of one. The file's header has the three rules.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';

import { apiOverrideOrigin, isDevelopmentPage, resolveApiOverride } from '../../utils/apiOrigin.js';

const PRODUCTION_API = 'https://api.breakside.pro';

// Pages the app is served from.
const PUBLIC_PAGES = ['www.breakside.pro', 'breakside.pro', 'breakside.us', 'www.breakside.us', 'club.example'];
const DEVELOPMENT_PAGES = [
    'localhost', '127.0.0.1', '[::1]', 'preview.localhost',
    '192.168.1.100', '10.0.0.5', '172.16.4.2', 'mylaptop.local',
    'staging.breakside.pro',
];

// ── which pages are development pages ──────────────────────────────────

test('a page on a loopback or LAN host, or on staging, is a development page', () => {
    for (const host of DEVELOPMENT_PAGES) assert.equal(isDevelopmentPage(host), true, host);
    assert.equal(isDevelopmentPage('LOCALHOST'), true);
    assert.equal(isDevelopmentPage('Staging.Breakside.Pro'), true);
});

test('every other page is not', () => {
    for (const host of PUBLIC_PAGES) assert.equal(isDevelopmentPage(host), false, host);
    for (const host of [
        '', null, undefined, 42,
        'staging.breakside.pro.other.example',
        'notstaging.breakside.pro',
        'localhost.other.example',
        '127.0.0.1.other.example',
        '172.15.0.1', '172.32.0.1',        // just outside the private 172 range
    ]) {
        assert.equal(isDevelopmentPage(host), false, String(host));
    }
});

// ── the production API ─────────────────────────────────────────────────

test('the production API is honoured from every page', () => {
    for (const page of [...PUBLIC_PAGES, ...DEVELOPMENT_PAGES]) {
        assert.equal(apiOverrideOrigin(PRODUCTION_API, page), PRODUCTION_API, page);
    }
});

// ── development backends ───────────────────────────────────────────────

const DEV_BACKENDS = [
    // scripts/dev-backend.sh picks a free port from 8000 upward.
    ['http://localhost:8000', 'http://localhost:8000'],
    ['http://localhost:8003', 'http://localhost:8003'],
    ['http://127.0.0.1:8000', 'http://127.0.0.1:8000'],
    ['https://localhost:8443', 'https://localhost:8443'],
    ['http://[::1]:8000', 'http://[::1]:8000'],
    // A laptop on the same network as the phone.
    ['http://192.168.1.100:8000', 'http://192.168.1.100:8000'],
    ['http://10.0.0.5:8000', 'http://10.0.0.5:8000'],
    ['http://172.16.4.2:8000', 'http://172.16.4.2:8000'],
    ['http://172.31.255.254:8000', 'http://172.31.255.254:8000'],
    ['http://mylaptop.local:8000', 'http://mylaptop.local:8000'],
    // Case does not matter; the origin comes back in the parser's spelling.
    ['http://LOCALHOST:8000', 'http://localhost:8000'],
    ['http://MyLaptop.Local:8000', 'http://mylaptop.local:8000'],
    // Other spellings of loopback are read as the address they are.
    ['http://127.1', 'http://127.0.0.1'],
    ['http://2130706433', 'http://127.0.0.1'],
    ['http://0x7f.0.0.1', 'http://127.0.0.1'],
];

test('a loopback or LAN backend is honoured on a development page', () => {
    for (const page of DEVELOPMENT_PAGES) {
        for (const [value, origin] of DEV_BACKENDS) {
            assert.equal(apiOverrideOrigin(value, page), origin, `${value} on ${page}`);
        }
    }
});

test('a loopback or LAN backend is not honoured on any other page', () => {
    for (const page of [...PUBLIC_PAGES, '', undefined]) {
        for (const [value] of DEV_BACKENDS) {
            assert.equal(apiOverrideOrigin(value, page), null, `${value} on ${page}`);
        }
    }
});

// ── only an origin is kept ─────────────────────────────────────────────

test('whatever else a value holds, the result is its origin', () => {
    const cases = [
        ['https://api.breakside.pro/', PRODUCTION_API],
        ['https://api.breakside.pro/some/path', PRODUCTION_API],
        ['https://api.breakside.pro/some/path?x=1', PRODUCTION_API],
        ['https://api.breakside.pro?x=', PRODUCTION_API],
        ['https://api.breakside.pro#part', PRODUCTION_API],
        ['https://api.breakside.pro/#part', PRODUCTION_API],
        ['https://someone@api.breakside.pro', PRODUCTION_API],
        ['https://api.breakside.pro ', PRODUCTION_API],
        [' https://api.breakside.pro', PRODUCTION_API],
        ['https://API.Breakside.Pro', PRODUCTION_API],
        ['https://api.breakside.pro:443', PRODUCTION_API],
    ];
    for (const [value, origin] of cases) {
        assert.equal(apiOverrideOrigin(value, 'www.breakside.pro'), origin, JSON.stringify(value));
    }
    const dev = [
        ['http://localhost:8123/some/path?x=1#part', 'http://localhost:8123'],
        ['http://someone@localhost:8123', 'http://localhost:8123'],
        ['http://192.168.1.100:8000/', 'http://192.168.1.100:8000'],
    ];
    for (const [value, origin] of dev) {
        assert.equal(apiOverrideOrigin(value, 'localhost'), origin, value);
    }
});

test('an honoured value is always a bare scheme://host[:port]', () => {
    const values = [
        PRODUCTION_API, 'https://api.breakside.pro/a/b?c=d#e', 'https://x:y@api.breakside.pro/',
        ...DEV_BACKENDS.map(([value]) => `${value}/some/path?x=1#part`),
    ];
    for (const value of values) {
        const origin = apiOverrideOrigin(value, 'localhost');
        assert.match(origin, /^https?:\/\/(\[[0-9a-f:]+\]|[a-z0-9.-]+)(:\d+)?$/, value);
        // Honouring the result again changes nothing.
        assert.equal(apiOverrideOrigin(origin, 'localhost'), origin, value);
    }
});

// ── everything else is refused, whatever the page ──────────────────────

const REFUSED = [
    // Other public hosts, and the production API at another scheme or port.
    'https://other.example',
    'http://other.example:8000',
    'https://collector.other.example/api',
    'http://api.breakside.pro',
    'https://api.breakside.pro:8443',
    'https://api.breakside.pro.',
    'https://www.breakside.pro',
    'https://staging.breakside.pro',
    // Names that only contain a private-looking or production-looking part.
    'https://breakside.pro.other.example',
    'https://api.breakside.pro.other.example',
    'https://notbreakside.pro',
    'http://127.0.0.1.other.example',
    'http://192.168.1.1.other.example',
    'http://localhost.other.example',
    'http://mylaptop.local.other.example',
    // The host is what the URL parser says it is.
    'http://localhost@other.example',
    'http://127.0.0.1@other.example:8000',
    'http://localhost:8000@other.example',
    'https://api.breakside.pro@other.example',
    'https://other.example#@localhost',
    'https://other.example/?x=localhost',
    // Addresses outside the private ranges.
    'http://172.15.0.1:8000',
    'http://172.32.0.1:8000',
    'http://0.0.0.0:8000',
    'http://169.254.1.1:8000',
    // Not http or https.
    'mailto:coach@example.org',
    'data:text/plain,hello',
    'file:///tmp/notes.txt',
    'ftp://files.example',
    'blob:https://other.example/x',
    'ws://localhost:8000',
    // Not a URL at all.
    '', '   ', 'not a url', '//other.example', 'localhost:8000', 'reset',
    null, undefined, 123, {}, [],
];

test('any other value is refused on every page', () => {
    for (const page of [...PUBLIC_PAGES, ...DEVELOPMENT_PAGES]) {
        for (const value of REFUSED) {
            assert.equal(apiOverrideOrigin(value, page), null, `${JSON.stringify(value)} on ${page}`);
        }
    }
});

// ── one page load ──────────────────────────────────────────────────────

test('load: nothing given, nothing in force', () => {
    assert.deepEqual(resolveApiOverride({ pageHostname: 'localhost' }), { origin: null, save: null, refused: [] });
    assert.deepEqual(resolveApiOverride(), { origin: null, save: null, refused: [] });
});

test('load: a parameter is saved as its origin', () => {
    assert.deepEqual(
        resolveApiOverride({ param: 'http://localhost:8123/some/path?x=1', saved: null, pageHostname: 'localhost' }),
        { origin: 'http://localhost:8123', save: 'http://localhost:8123', refused: [] },
    );
    // It replaces an earlier one.
    assert.deepEqual(
        resolveApiOverride({ param: 'http://localhost:8124', saved: 'http://localhost:8123', pageHostname: 'localhost' }),
        { origin: 'http://localhost:8124', save: 'http://localhost:8124', refused: [] },
    );
});

test('load: a saved value from an older version is reduced to its origin', () => {
    assert.deepEqual(
        resolveApiOverride({ saved: 'https://api.breakside.pro/some/path?x=', pageHostname: 'www.breakside.pro' }),
        { origin: PRODUCTION_API, save: PRODUCTION_API, refused: [] },
    );
    assert.deepEqual(
        resolveApiOverride({ saved: 'http://localhost:8123/', pageHostname: 'localhost' }),
        { origin: 'http://localhost:8123', save: 'http://localhost:8123', refused: [] },
    );
});

test('load: a saved value this page does not honour is dropped', () => {
    assert.deepEqual(
        resolveApiOverride({ saved: 'http://localhost:8123', pageHostname: 'www.breakside.pro' }),
        { origin: null, save: null, refused: ['http://localhost:8123'] },
    );
    assert.deepEqual(
        resolveApiOverride({ saved: 'https://other.example', pageHostname: 'localhost' }),
        { origin: null, save: null, refused: ['https://other.example'] },
    );
});

test('load: a parameter that is not honoured changes nothing that was saved', () => {
    assert.deepEqual(
        resolveApiOverride({ param: 'https://other.example', saved: 'http://localhost:8123', pageHostname: 'localhost' }),
        { origin: 'http://localhost:8123', save: 'http://localhost:8123', refused: ['https://other.example'] },
    );
    assert.deepEqual(
        resolveApiOverride({ param: 'http://localhost:8123', saved: null, pageHostname: 'www.breakside.pro' }),
        { origin: null, save: null, refused: ['http://localhost:8123'] },
    );
});

test('load: ?api=reset clears the saved value', () => {
    for (const page of ['localhost', 'staging.breakside.pro', 'www.breakside.pro']) {
        assert.deepEqual(
            resolveApiOverride({ param: 'reset', saved: 'http://localhost:8123', pageHostname: page }),
            { origin: null, save: null, refused: [] },
            page,
        );
    }
});

test('load: a production page ends with the production API or with nothing', () => {
    const inputs = [
        null, 'reset', PRODUCTION_API, 'https://api.breakside.pro/x?y=',
        ...DEV_BACKENDS.map(([value]) => value),
        ...REFUSED.filter(v => typeof v === 'string'),
    ];
    for (const page of PUBLIC_PAGES) {
        for (const param of inputs) {
            for (const saved of inputs) {
                const { origin, save } = resolveApiOverride({ param, saved, pageHostname: page });
                assert.ok(origin === null || origin === PRODUCTION_API, `${param} / ${saved} on ${page} gave ${origin}`);
                assert.equal(save, origin);
            }
        }
    }
});

// ── the landing/ twin must not drift ───────────────────────────────────
//
// landing/ pages are classic scripts and cannot import the module above, so
// landing/apiOrigin.js is a hand-kept copy. The join page sends a signed-in
// user's token as it loads, so the copy runs through the same cases here
// rather than being trusted to match.

test('landing/apiOrigin.js gives the same answer for every value on every page', async () => {
    const src = await readFile(new URL('../../landing/apiOrigin.js', import.meta.url), 'utf8');

    const fakeWindow = {};
    // The file is an IIFE whose only effect is assigning onto `window`.
    new Function('window', src)(fakeWindow);
    const landingImpl = fakeWindow.BREAKSIDE_API_OVERRIDE_ORIGIN;
    assert.equal(typeof landingImpl, 'function', 'the landing copy did not define its global');
    assert.deepEqual(Object.keys(fakeWindow), ['BREAKSIDE_API_OVERRIDE_ORIGIN']);

    const values = [
        PRODUCTION_API, 'https://api.breakside.pro/some/path?x=1#part', 'https://someone@api.breakside.pro',
        ...DEV_BACKENDS.map(([value]) => value),
        ...DEV_BACKENDS.map(([value]) => `${value}/some/path?x=1`),
        ...REFUSED,
    ];
    const pages = [...PUBLIC_PAGES, ...DEVELOPMENT_PAGES, '', null, undefined, 42, 'LOCALHOST', 'Staging.Breakside.Pro'];

    let compared = 0;
    for (const page of pages) {
        for (const value of values) {
            assert.equal(
                landingImpl(value, page), apiOverrideOrigin(value, page),
                `landing/apiOrigin.js differs on ${JSON.stringify(value)} from page ${JSON.stringify(page)}`,
            );
            compared++;
        }
    }
    assert.ok(compared > 1000, `compared ${compared} cases`);
});
