/*
 * Pins the service worker's fetch strategy, in particular the NAVIGATION
 * fallback: any in-scope navigation whose network attempt fails must be
 * answered from what the worker holds, never by "no cached response found".
 * That is the error an installed PWA showed when a share link (/view/<hash> —
 * a path that exists only as an S3 404 fallback) was opened from Messages on
 * a slow cold start (2026-09-02).
 *
 * What answers, best first: the address as asked for; the same page without
 * its query; for a directory, its index file; and last the precached app
 * shell (/index.html, then /). The order matters: the shell runs at one
 * address only and sends a page opened anywhere else to /, and the app at /
 * sends a visitor who is not signed in to /landing/. If /landing/ were
 * answered with the shell while the landing page is held under its file
 * name, an installed app with no network and nobody signed in would go
 * round and round (tests/scenarios/35-content-security-policy.spec.ts runs
 * that in a browser).
 *
 * And what is stored: a page goes into the cache under its path alone. Its
 * query is read from the address by the page itself, so one copy answers for
 * every query; and a query can carry what should not stay on the device
 * after the visit (an invite's code, a share link's code).
 *
 * The worker is evaluated from its real source (no copy) inside a vm context
 * with stubbed `self` / `caches` / `fetch`, so this exercises the shipped
 * handler. The stamp step only rewrites two declarations
 * (cacheName / PRECACHE_URLS), which this leaves at their committed values.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import vm from 'node:vm';

const repoRoot = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
const SW_SOURCE = readFileSync(join(repoRoot, 'service-worker.js'), 'utf8');
const ORIGIN = 'https://www.breakside.pro';

/** A minimal Request: the handler reads method, url and mode. */
class FakeRequest {
    constructor(url, init = {}) {
        if (url instanceof FakeRequest) { init = { ...url, ...init }; url = url.url; }
        this.url = url;
        this.method = init.method || 'GET';
        this.mode = init.mode || 'cors';
        this.cache = init.cache || 'default';
    }
}

/** A minimal Response: ok + a clone() the caching path calls. */
class FakeResponse {
    constructor(body, { status = 200 } = {}) { this.body = body; this.status = status; this.ok = status >= 200 && status < 300; }
    clone() { return new FakeResponse(this.body, { status: this.status }); }
}

/**
 * Load the worker with a stubbed environment.
 * @param {object} opts
 * @param {(req: FakeRequest) => Promise<FakeResponse>} opts.fetch - the network
 * @param {Object<string, FakeResponse>} [opts.cached] - cache contents keyed by URL
 * @returns {{dispatch: (req: FakeRequest) => Promise<FakeResponse|undefined>, puts: string[]}}
 *   puts: the address each stored response was stored under, in order. What
 *   is stored can be found again: it goes into `cached` under that address.
 */
function loadWorker({ fetch, cached = {}, RequestCtor = FakeRequest }) {
    const handlers = {};
    const puts = [];
    const cacheApi = {
        // As a real cache matches: the whole address, query included,
        // fragment left out.
        match: async key => {
            const url = new URL(typeof key === 'string' ? key : key.url, ORIGIN + '/');
            url.hash = '';
            return cached[url.href];
        },
        // As a real cache stores: under a Request or under an address.
        put: async (key, res) => {
            const url = new URL(typeof key === 'string' ? key : key.url, ORIGIN + '/');
            url.hash = '';
            puts.push(typeof key === 'string' ? key : key.url);
            cached[url.href] = res;
        },
        add: async () => {},
    };
    const context = {
        self: {
            location: { origin: ORIGIN },
            addEventListener: (type, fn) => { handlers[type] = fn; },
            skipWaiting: () => {},
        },
        caches: {
            open: async () => cacheApi,
            match: cacheApi.match,
            keys: async () => [],
            delete: async () => true,
        },
        clients: { claim: async () => {} },
        fetch,
        Request: RequestCtor,
        URL,
        console: { log: () => {}, warn: () => {}, error: () => {} },
        setTimeout: (fn, ms) => setTimeout(fn, Math.min(ms, 30)),   // shrink the 5 s race
        Promise,
        Error,
    };
    vm.createContext(context);
    vm.runInContext(SW_SOURCE, context, { filename: 'service-worker.js' });

    async function dispatch(request) {
        let responded = null;
        handlers.fetch({ request, respondWith: p => { responded = p; } });
        return responded === null ? undefined : responded;
    }
    return { dispatch, puts };
}

const shell = new FakeResponse('<!doctype html>app shell');
const nav = url => new FakeRequest(url, { mode: 'navigate' });

test('a navigation whose network attempt fails gets the precached app shell', async () => {
    const { dispatch } = loadWorker({
        fetch: async () => { throw new TypeError('Load failed'); },
        cached: { [ORIGIN + '/index.html']: shell },
    });
    const res = await dispatch(nav(ORIGIN + '/view/a8f3e2b1c9d4'));
    assert.equal(res, shell);
});

test('a navigation that times out gets the shell too', async () => {
    const { dispatch } = loadWorker({
        fetch: () => new Promise(() => {}),   // never settles
        cached: { [ORIGIN + '/index.html']: shell },
    });
    const res = await dispatch(nav(ORIGIN + '/view/a8f3e2b1c9d4'));
    assert.equal(res, shell);
});

test('the bare origin is the second-choice shell key', async () => {
    const rootShell = new FakeResponse('root');
    const { dispatch } = loadWorker({
        fetch: async () => { throw new Error('offline'); },
        cached: { [ORIGIN + '/']: rootShell },
    });
    assert.equal(await dispatch(nav(ORIGIN + '/view/a8f3e2b1c9d4')), rootShell);
});

test('a cached copy of the exact navigation URL still wins over the shell', async () => {
    const exact = new FakeResponse('exact');
    const { dispatch } = loadWorker({
        fetch: async () => { throw new Error('offline'); },
        cached: { [ORIGIN + '/index.html']: shell, [ORIGIN + '/app/']: exact },
    });
    assert.equal(await dispatch(nav(ORIGIN + '/app/')), exact);
});

// ── What the worker holds comes before the shell ────────────────────────

const landing = new FakeResponse('<!doctype html>landing page');
const joinPage = new FakeResponse('<!doctype html>join page');
const offline = async () => { throw new TypeError('Load failed'); };

test('a directory the network cannot serve gets the index file held for it', async () => {
    // The precache lists files: it holds /landing/index.html, and not
    // /landing/, the address every link and redirect uses.
    const { dispatch } = loadWorker({
        fetch: offline,
        cached: { [ORIGIN + '/index.html']: shell, [ORIGIN + '/']: shell, [ORIGIN + '/landing/index.html']: landing },
    });
    assert.equal(await dispatch(nav(ORIGIN + '/landing/')), landing);
    // With the mark the app puts on its hop there (utils/landingHop.js), and
    // with a query.
    assert.equal(await dispatch(nav(ORIGIN + '/landing/#from-app')), landing);
    assert.equal(await dispatch(nav(ORIGIN + '/landing/?utm=x')), landing);
    assert.equal(await dispatch(nav(ORIGIN + '/landing/?utm=x#from-app')), landing);
});

test('the same when the network is only too slow', async () => {
    const { dispatch } = loadWorker({
        fetch: () => new Promise(() => {}),   // never settles
        cached: { [ORIGIN + '/index.html']: shell, [ORIGIN + '/landing/index.html']: landing },
    });
    assert.equal(await dispatch(nav(ORIGIN + '/landing/')), landing);
});

test('a page asked for with a query gets the copy held under its bare path', async () => {
    const { dispatch } = loadWorker({
        fetch: offline,
        cached: { [ORIGIN + '/index.html']: shell, [ORIGIN + '/landing/join.html']: joinPage },
    });
    assert.equal(await dispatch(nav(ORIGIN + '/landing/join.html?code=ABCD1234')), joinPage);
    assert.equal(await dispatch(nav(ORIGIN + '/landing/join.html')), joinPage);
});

test('a copy of the exact address wins over the bare path and over the index file', async () => {
    const exactDirectory = new FakeResponse('the directory address, as once loaded');
    const exactQuery = new FakeResponse('the join page with this very query, as once loaded');
    const { dispatch } = loadWorker({
        fetch: offline,
        cached: {
            [ORIGIN + '/index.html']: shell,
            [ORIGIN + '/landing/']: exactDirectory,
            [ORIGIN + '/landing/index.html']: landing,
            [ORIGIN + '/landing/join.html']: joinPage,
            [ORIGIN + '/landing/join.html?code=ABCD1234']: exactQuery,
        },
    });
    assert.equal(await dispatch(nav(ORIGIN + '/landing/')), exactDirectory);
    assert.equal(await dispatch(nav(ORIGIN + '/landing/join.html?code=ABCD1234')), exactQuery);
    assert.equal(await dispatch(nav(ORIGIN + '/landing/join.html?code=WXYZ5678')), joinPage);
});

test('what the worker holds no page for still gets the shell', async () => {
    const { dispatch } = loadWorker({
        fetch: offline,
        cached: { [ORIGIN + '/index.html']: shell, [ORIGIN + '/landing/index.html']: landing },
    });
    for (const path of [
        '/view/a8f3e2b1c9d4', '/view/a8f3e2b1c9d4?api=http://localhost:8005', '/join/ABCD1234',
        '/no-such-directory/', '/no-such-directory/?x=1', '/landing', '/landing/nothing.html?x=1',
        '/', '/?share=a8f3e2b1c9d4', '/index.html?share=a8f3e2b1c9d4', '/#from-app',
    ]) {
        assert.equal(await dispatch(nav(ORIGIN + path)), shell, path);
    }
});

test('only a navigation is answered this way: a file asked for with a query gets its own copy or nothing', async () => {
    const css = new FakeResponse('css');
    const { dispatch } = loadWorker({
        fetch: offline,
        cached: { [ORIGIN + '/index.html']: shell, [ORIGIN + '/css/base.css']: css, [ORIGIN + '/landing/index.html']: landing },
    });
    await assert.rejects(dispatch(new FakeRequest(ORIGIN + '/css/base.css?v=2')));
    await assert.rejects(dispatch(new FakeRequest(ORIGIN + '/landing/')));
});

test('with nothing precached at all, a failed navigation rejects (nothing to serve)', async () => {
    const { dispatch } = loadWorker({ fetch: async () => { throw new Error('offline'); } });
    await assert.rejects(dispatch(nav(ORIGIN + '/view/a8f3e2b1c9d4')));
});

test('a navigation that reaches the network returns the network response, cached only when ok', async () => {
    const page = new FakeResponse('page');
    const fallback404 = new FakeResponse('shell-as-404', { status: 404 });
    const w = loadWorker({ fetch: async req => req.url.endsWith('/view/x') ? fallback404 : page });
    assert.equal(await w.dispatch(nav(ORIGIN + '/')), page);
    assert.deepEqual(w.puts, [ORIGIN + '/']);
    // The S3 404 fallback body is the app (it boots fine) but must not be
    // cached under the share URL as if it were a real page.
    assert.equal(await w.dispatch(nav(ORIGIN + '/view/x')), fallback404);
    assert.deepEqual(w.puts, [ORIGIN + '/']);
});

test('an engine that refuses to re-init a navigation Request still gets a network attempt', async () => {
    class StrictRequest extends FakeRequest {
        constructor(url, init) {
            if (url instanceof FakeRequest && url.mode === 'navigate' && init && Object.keys(init).length) {
                throw new TypeError("Cannot construct a Request with a Request object that has mode 'navigate' and a non-empty RequestInit.");
            }
            super(url, init);
        }
    }
    const page = new FakeResponse('page');
    const seen = [];
    const { dispatch } = loadWorker({
        fetch: async req => { seen.push(req.cache); return page; },
        RequestCtor: StrictRequest,
    });
    assert.equal(await dispatch(new StrictRequest(ORIGIN + '/', { mode: 'navigate' })), page);
    assert.deepEqual(seen, ['default']);   // fell back to the original request
});

test('a same-origin asset request falls back to its own cached copy, not the shell', async () => {
    const css = new FakeResponse('css');
    const { dispatch } = loadWorker({
        fetch: async () => { throw new Error('offline'); },
        cached: { [ORIGIN + '/index.html']: shell, [ORIGIN + '/css/base.css']: css },
    });
    assert.equal(await dispatch(new FakeRequest(ORIGIN + '/css/base.css')), css);
    await assert.rejects(dispatch(new FakeRequest(ORIGIN + '/css/missing.css')));
});

test('API requests and non-GET requests are left to the browser', async () => {
    const { dispatch } = loadWorker({ fetch: async () => { throw new Error('should not be called'); } });
    assert.equal(await dispatch(new FakeRequest(ORIGIN + '/api/share/abc')), undefined);
    assert.equal(await dispatch(new FakeRequest('https://api.breakside.pro/api/games')), undefined);
    assert.equal(await dispatch(new FakeRequest(ORIGIN + '/', { method: 'POST', mode: 'navigate' })), undefined);
});

// security.txt says until when it holds, so a copy from an earlier visit must
// never be what a reader is shown (tests/unit/securityTxt.test.mjs).
test('a file under /.well-known/ is left to the browser, opened as a page or not', async () => {
    const file = ORIGIN + '/.well-known/security.txt';
    const { dispatch, puts } = loadWorker({
        fetch: async () => { throw new Error('should not be called'); },
        cached: { [ORIGIN + '/index.html']: shell, [file]: new FakeResponse('an old copy') },
    });
    assert.equal(await dispatch(nav(file)), undefined);
    assert.equal(await dispatch(new FakeRequest(file)), undefined);
    assert.deepEqual(puts, []);
});

// A request the worker re-issues with fetch() is checked against the WORKER's
// content security policy as a connection (connect-src), whatever the page
// wanted it for. So a page's outside stylesheet, font, script or API call must
// never pass through here: under an enforced policy it would be refused unless
// its host were on the list of hosts script may send data to. See
// ARCHITECTURE.md § Content security policy;
// tests/scenarios/35-content-security-policy.spec.ts shows the same thing in a
// real browser.
test('another origin\'s request is left to the browser, whatever it is for', async () => {
    const { dispatch, puts } = loadWorker({ fetch: async () => { throw new Error('should not be called'); } });
    for (const url of [
        'https://fonts.googleapis.com/css2?family=Space+Grotesk',          // a landing page's stylesheet
        'https://fonts.gstatic.com/s/spacegrotesk/v16/font.woff2',         // and its font
        'https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit',   // the sign-in check
        'https://accounts.google.com/gsi/client',                          // Google's sign-in, for the Sheets export
        'https://sheets.googleapis.com/v4/spreadsheets/abc',
        'https://mfuziqztsfqaqnnxjcrr.supabase.co/auth/v1/user',
        'http://localhost:8000/health',
        'https://staging.breakside.pro/main.js',                           // a sibling site is another origin too
        'http://www.breakside.pro/main.js',                                // and so is another scheme
    ]) {
        assert.equal(await dispatch(new FakeRequest(url)), undefined, url);
        assert.equal(await dispatch(new FakeRequest(url, { mode: 'no-cors' })), undefined, url);
    }
    assert.deepEqual(puts, []);
});

test('this origin\'s own files are still answered here, and cached when they load', async () => {
    const js = new FakeResponse('js');
    const seen = [];
    const { dispatch, puts } = loadWorker({ fetch: async req => { seen.push([req.url, req.cache]); return js; } });
    assert.equal(await dispatch(new FakeRequest(ORIGIN + '/boot.js')), js);
    // Fetched past the browser's HTTP cache, so a redeploy shows at once.
    assert.deepEqual(seen, [[ORIGIN + '/boot.js', 'reload']]);
    assert.deepEqual(puts, [ORIGIN + '/boot.js']);
});

// ── What a page is stored under ─────────────────────────────────────────

/** The worker stores after it has answered; give that a turn to happen. */
const stored = () => new Promise(resolve => setTimeout(resolve, 5));

test('a page is stored under its path alone, whatever query it was opened with', async () => {
    const page = new FakeResponse('page');
    const w = loadWorker({ fetch: async () => page });
    const opened = [
        ['/?share=a8f3e2b1c9d4', '/'],
        ['/landing/join.html?code=ABCD1234', '/landing/join.html'],
        ['/landing/join.html?code=WXYZ5678&api=http://localhost:8005', '/landing/join.html'],
        ['/landing/?reset=true', '/landing/'],
        ['/index.html?open=mail&team=Team-A-1a2b', '/index.html'],
        ['/landing/confirm.html?next=%2Flanding%2Fjoin.html%3Fcode%3DABCD1234', '/landing/confirm.html'],
        ['/docs.html', '/docs.html'],
        ['/', '/'],
    ];
    for (const [address] of opened) {
        assert.equal(await w.dispatch(nav(ORIGIN + address)), page, address);
        await stored();
    }
    assert.deepEqual(w.puts, opened.map(([, path]) => ORIGIN + path));
    for (const key of w.puts) assert.ok(!/[?#]/.test(key), `${key} keeps a query`);
});

test('that one copy answers for the page with any query once the network is away', async () => {
    let network = async () => new FakeResponse('the join page, as loaded');
    const w = loadWorker({ fetch: req => network(req), cached: { [ORIGIN + '/index.html']: shell } });
    const loaded = await w.dispatch(nav(ORIGIN + '/landing/join.html?code=ABCD1234'));
    await stored();
    network = offline;
    for (const address of ['/landing/join.html?code=ABCD1234', '/landing/join.html?code=WXYZ5678', '/landing/join.html']) {
        assert.equal((await w.dispatch(nav(ORIGIN + address))).body, loaded.body, address);
    }
    // And a share link opened in the app leaves the shell's copy, nothing of its own.
    network = async () => new FakeResponse('the app, as loaded');
    await w.dispatch(nav(ORIGIN + '/?share=a8f3e2b1c9d4'));
    await stored();
    network = offline;
    assert.equal((await w.dispatch(nav(ORIGIN + '/?share=ffffffffffff'))).body, 'the app, as loaded');
    assert.deepEqual(w.puts, [ORIGIN + '/landing/join.html', ORIGIN + '/']);
});

test('a file that is not a page is stored as it was asked for', async () => {
    // Only a navigation is stored under its bare path: for any other file
    // the copy that answers later is looked up by the address as asked for.
    const file = new FakeResponse('file');
    const w = loadWorker({ fetch: async () => file });
    await w.dispatch(new FakeRequest(ORIGIN + '/css/base.css'));
    await w.dispatch(new FakeRequest(ORIGIN + '/css/base.css?v=2'));
    await stored();
    assert.deepEqual(w.puts, [ORIGIN + '/css/base.css', ORIGIN + '/css/base.css?v=2']);
});
