/*
 * A sign-out leaves no session on the device (endSession in
 * auth/deviceData.js), run against the sign-in library itself: the copy in
 * vendor/, which is the one the pages load.
 *
 * What the library does with its session when a request fails, or is answered
 * late, is its own affair and changes between versions, and endSession() uses
 * three names the library does not document. Replacing the vendored copy has
 * to pass here.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

import { endSession } from '../../auth/deviceData.js';

const bundle = readFileSync(new URL('../../vendor/supabase-js.min.js', import.meta.url), 'utf8');
const { createClient } = new Function(`${bundle}\n;return supabase;`)();

const KEY = 'test-auth-token';
const nowS = () => Math.floor(Date.now() / 1000);

/** A session of the shape the library keeps, good for `validForS` seconds more. */
function session(validForS, { id = 'account-a', refresh = 'refresh-a' } = {}) {
    const part = (value) => Buffer.from(JSON.stringify(value)).toString('base64url');
    const exp = nowS() + validForS;
    return {
        access_token: `${part({ alg: 'HS256', typ: 'JWT' })}.${part({ sub: id, exp })}.c2ln`,
        refresh_token: refresh,
        token_type: 'bearer',
        expires_in: 3600,
        expires_at: exp,
        user: { id, email: `${id}@example.org`, aud: 'authenticated', app_metadata: {}, user_metadata: {} },
    };
}

/**
 * A device with a session on it, and a page that has the library running.
 * `service(path, query)` answers a request to the sign-in service, or throws
 * as fetch() does with no network.
 */
function device(stored, service) {
    const map = new Map([[KEY, JSON.stringify(stored)]]);
    const requests = [];
    const refuses = new Set();
    const ignores = new Set();
    const storage = {
        getItem: (k) => (map.has(k) ? map.get(k) : null),
        setItem: (k, v) => { map.set(k, String(v)); },
        removeItem: (k) => {
            if (refuses.has(k)) throw new Error('The storage is locked');
            if (!ignores.has(k)) map.delete(k);
        },
    };
    const page = () => createClient('http://sign-in.test', 'anon', {
        auth: {
            storage, storageKey: KEY, autoRefreshToken: false, detectSessionInUrl: false,
            lock: async (_name, _timeout, run) => run(),
        },
        global: {
            fetch: async (url) => {
                const { pathname, search } = new URL(String(url));
                requests.push(pathname.replace('/auth/v1', '') + search);
                return service(pathname.replace('/auth/v1', ''), search);
            },
        },
    }).auth;
    return {
        page, requests, refuses, ignores,
        holds: () => map.has(KEY),
        /** The account whose session is on the device. */
        whose: () => (map.has(KEY) ? JSON.parse(map.get(KEY)).user.id : null),
    };
}

const json = (body, status = 200) => new Response(JSON.stringify(body), {
    status, headers: { 'content-type': 'application/json' },
});
const noNetwork = () => { throw new TypeError('Failed to fetch'); };
const works = (path) => (path === '/token' ? json(session(3600)) : new Response(null, { status: 204 }));

const aMoment = (ms = 20) => new Promise((resolve) => setTimeout(resolve, ms));

/**
 * A service that answers one path only when told to, and signs the second
 * account in whenever it is asked.
 */
function slowAt(path) {
    const waiting = [];
    const service = (asked, query) => {
        if (asked === '/token' && query.includes('grant_type=password')) return json(session(3600, { id: 'account-b', refresh: 'refresh-of-b' }));
        if (asked === path) return new Promise((resolve, reject) => { waiting.push({ resolve, reject }); });
        return works(asked);
    };
    const answer = async (how) => {
        for (const { resolve, reject } of waiting.splice(0)) {
            try { resolve(how()); } catch (e) { reject(e); }
        }
        await aMoment();
    };
    return { service, answer };
}

const signInAsTheSecond = async (auth) => {
    const { error } = await auth.signInWithPassword({ email: 'account-b@example.org', password: 'a password' });
    assert.equal(error, null);
};

/** The events a page hears from now on. */
async function hears(auth) {
    const events = [];
    auth.onAuthStateChange((event) => { events.push(event); });
    await new Promise((resolve) => setTimeout(resolve, 0));
    events.length = 0;
    return events;
}

/** Who a page with a working network finds signed in on this device afterwards. */
async function nextPageFinds(dev) {
    const { data } = await dev.page().getSession();
    return data.session?.user.id ?? null;
}

test('with a network: the service is told and the session is gone', async () => {
    const dev = device(session(3600), works);
    const auth = dev.page();
    const events = await hears(auth);
    assert.deepEqual(await endSession(auth), { ended: true, error: null });
    assert.deepEqual(dev.requests, ['/logout?scope=global']);
    assert.equal(dev.holds(), false);
    assert.deepEqual(events, ['SIGNED_OUT']);
});

test('only this device\'s session, when that is what is asked', async () => {
    const dev = device(session(3600), works);
    assert.equal((await endSession(dev.page(), { scope: 'local' })).ended, true);
    assert.deepEqual(dev.requests, ['/logout?scope=local']);
});

test('a session the service no longer knows is gone all the same', async () => {
    const dev = device(session(3600), () => json({ code: 403, error_code: 'session_not_found', msg: 'Session not found' }, 403));
    assert.deepEqual(await endSession(dev.page()), { ended: true, error: null });
    assert.equal(dev.holds(), false);
});

test('with no network: the session is gone, and what went wrong is told', async () => {
    const dev = device(session(3600), noNetwork);
    const { ended, error } = await endSession(dev.page());
    assert.equal(ended, true);
    assert.ok(error);
    assert.equal(dev.holds(), false);
});

test('a session that has run out, with no network: gone within the wait, for this page, the others and the next', async () => {
    let service = noNetwork;
    const dev = device(session(-60), (path) => service(path));
    const auth = dev.page();
    const events = await hears(auth);
    const started = Date.now();
    const { ended, error } = await endSession(auth, undefined, 150);
    assert.equal(ended, true);
    assert.ok(error);
    assert.ok(Date.now() - started < 2000, 'it did not wait for the library to give up');
    assert.equal(dev.holds(), false);
    assert.deepEqual(events, ['SIGNED_OUT']);
    // The network is back: nobody is signed in on this device.
    service = works;
    assert.equal(await nextPageFinds(dev), null);
});

test('the case above is one the library does not settle by itself', async (t) => {
    // What endSession() is for. Should a new copy of the library take the
    // session away here too, this says that the extra step can go. The
    // library keeps trying for a while first, so the clock is moved along.
    let service = noNetwork;
    const dev = device(session(-60), (path) => service(path));
    t.mock.timers.enable({ apis: ['setTimeout', 'Date'], now: Date.now() });
    let done = false;
    const signingOut = dev.page().signOut().then(() => { done = true; });
    for (let second = 0; second < 120 && !done; second += 1) {
        await new Promise((resolve) => setImmediate(resolve));
        t.mock.timers.tick(1000);
    }
    await signingOut;
    t.mock.timers.reset();

    assert.equal(dev.holds(), true);
    service = works;
    assert.equal(await nextPageFinds(dev), 'account-a');
});

// What the service answers once nobody waits for it any more.
const LATE_ANSWERS = [
    ['that it is done', () => new Response(null, { status: 204 })],
    ['that it does not know the session', () => json({ code: 403, error_code: 'session_not_found', msg: 'Session not found' }, 403)],
    ['with a fault of its own', () => json({ code: 500, error_code: 'unexpected_failure', msg: 'No' }, 500)],
    ['not at all: the connection is lost', noNetwork],
];

for (const [answered, how] of LATE_ANSWERS) {
    test(`a sign-out that is answered after the wait, ${answered}, takes nobody else's session away`, async () => {
        const { service, answer } = slowAt('/logout');
        const dev = device(session(3600), service);
        const auth = dev.page();
        assert.equal((await endSession(auth, undefined, 50)).ended, true);
        assert.deepEqual(dev.requests, ['/logout?scope=global']);

        // The page shows its sign-in form, and the next person signs in.
        await signInAsTheSecond(auth);
        const events = await hears(auth);
        // What the page asks for next does not wait for the old answer.
        const asked = await Promise.race([auth.getSession(), aMoment(1000).then(() => 'still waiting')]);
        assert.equal(asked.data?.session?.user.id, 'account-b');

        await answer(how);
        assert.equal(dev.whose(), 'account-b');
        assert.equal((await auth.getSession()).data.session?.user.id, 'account-b');
        assert.deepEqual(events, []);
        assert.equal(dev.requests.filter((r) => r.startsWith('/logout')).length, 1);
    });
}

test('that is not so of the library\'s own sign-out', async () => {
    // Why endSession() does not use it: when its answer comes it takes away
    // whatever session the device holds by then. Should a new copy of the
    // library look whose that is, this says so.
    const { service, answer } = slowAt('/logout');
    const dev = device(session(3600), service);
    const auth = dev.page();
    const signingOut = auth.signOut();
    await aMoment();
    await signInAsTheSecond(auth);
    assert.equal(dev.whose(), 'account-b');
    await answer(LATE_ANSWERS[0][1]);
    await signingOut;
    assert.equal(dev.whose(), null);
});

for (const [answered, how] of [
    ['with a new session', () => json(session(3600, { refresh: 'refresh-b' }))],
    ['with a refusal', () => json({ code: 400, error_code: 'refresh_token_not_found', msg: 'Invalid Refresh Token' }, 400)],
]) {
    test(`a renewal that is answered after the wait, ${answered}, takes nobody else's session away either`, async () => {
        // The session had run out, so the library renews it first.
        let renew;
        const dev = device(session(-60), (path, query) => {
            if (path !== '/token') return works(path);
            if (query.includes('grant_type=password')) return json(session(3600, { id: 'account-b', refresh: 'refresh-of-b' }));
            return new Promise((resolve) => { renew = () => resolve(how()); });
        });
        const auth = dev.page();
        assert.equal((await endSession(auth, undefined, 50)).ended, true);
        await signInAsTheSecond(auth);
        renew();
        await aMoment(50);
        assert.equal(dev.whose(), 'account-b');
        // And the service is not told that the second account signed out.
        assert.deepEqual(dev.requests.filter((r) => r.startsWith('/logout')), []);
    });
}

test('a session that is found only after the wait is not the one to end', async () => {
    // The library does one thing at a time: a page that is renewing its
    // session answers the sign-out's question about it afterwards, and by
    // then the device can hold the next person's.
    let renew;
    const dev = device(session(-60), (path, query) => {
        if (path !== '/token') return works(path);
        if (query.includes('grant_type=password')) return json(session(3600, { id: 'account-b', refresh: 'refresh-of-b' }));
        return new Promise((resolve) => { renew = () => resolve(json({ code: 400, error_code: 'refresh_token_not_found', msg: 'No' }, 400)); });
    });
    const auth = dev.page();
    const underWay = auth.getSession();
    await aMoment();
    assert.equal((await endSession(auth, undefined, 50)).ended, true);
    await signInAsTheSecond(auth);
    renew();
    await underWay;
    await aMoment(50);
    assert.equal(dev.whose(), 'account-b');
    assert.deepEqual(dev.requests.filter((r) => r.startsWith('/logout')), []);
});

test('a renewal that arrives after the wait does not bring the session back', async () => {
    let renew;
    const dev = device(session(-60), (path) => (path === '/token'
        ? new Promise((resolve) => { renew = () => resolve(json(session(3600, { refresh: 'refresh-b' }))); })
        : new Response(null, { status: 204 })));
    const auth = dev.page();
    assert.equal((await endSession(auth, undefined, 50)).ended, true);
    assert.equal(dev.holds(), false);
    renew();
    await new Promise((resolve) => setTimeout(resolve, 50));
    assert.equal(dev.holds(), false);
});

test('a service that never answers is not waited for', async () => {
    const dev = device(session(3600), () => new Promise(() => {}));
    const { ended, error } = await endSession(dev.page(), undefined, 50);
    assert.equal(ended, true);
    assert.match(error.message, /did not answer in time/);
    assert.equal(dev.holds(), false);
});

test('no session to begin with is no session afterwards', async () => {
    const dev = device(session(3600), works);
    const auth = dev.page();
    await endSession(auth);
    dev.requests.length = 0;
    assert.equal((await endSession(auth)).ended, true);
    assert.deepEqual(dev.requests, []);
});

test('a storage that refuses to let go is reported, not glossed over', async () => {
    const dev = device(session(3600), works);
    dev.refuses.add(KEY);
    const { ended, error } = await endSession(dev.page());
    assert.equal(ended, false);
    assert.ok(error);
    assert.equal(dev.holds(), true);
});

test('nor is one that keeps the session without a word', async () => {
    const dev = device(session(3600), works);
    dev.ignores.add(KEY);
    assert.equal((await endSession(dev.page())).ended, false);
    assert.equal(dev.holds(), true);
});

test('a client that throws is treated like one that reports an error', async () => {
    const broken = () => { throw new Error('broken'); };
    const signedIn = async () => ({ data: { session: { access_token: 'token-a' } }, error: null });
    for (const [what, client] of [
        ['asked for the session', { getSession: broken, admin: { signOut: async () => ({ error: null }) } }],
        ['asked to tell the service', { getSession: signedIn, admin: { signOut: broken } }],
        ['without the call for it', { getSession: signedIn }],
    ]) {
        const map = new Map([['k', '{}']]);
        const auth = {
            ...client,
            storageKey: 'k',
            storage: { getItem: (k) => map.get(k) ?? null, removeItem: (k) => { map.delete(k); } },
        };
        const { ended, error } = await endSession(auth);
        assert.equal(ended, true, what);
        assert.ok(error instanceof Error, what);
        assert.equal(map.size, 0, what);
    }
});
