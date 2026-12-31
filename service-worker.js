const cacheName = 'build-dev';

// The app shell, injected at deploy time by `increment-version.py stamp` from
// the files actually being uploaded — see VERSIONING.md. Empty in the committed
// file, which is correct for local dev (main.js doesn't register a SW on
// localhost at all) and means a stamped deploy is the only way this is non-empty.
//
// Generated rather than hand-listed on purpose. Everything below this line used
// to be populated purely by runtime caching, which meant "does the app work
// offline" depended on whether the user happened to request every asset during
// some online session AFTER the current deploy — each deploy changes cacheName
// and `activate` deletes the old cache. A cold launch could therefore find the
// module graph half-present: index.html paints (it's markup) but main.js never
// runs, so the splash never retracts. That is a real failure that was observed
// on staging, not a hypothetical.
const PRECACHE_URLS = [];

self.addEventListener('install', (e) => {
    console.log('Service Worker: Installed');
    self.skipWaiting(); // Force activation
    e.waitUntil(precacheAppShell());
});

/**
 * Populate the new cache with the app shell before this worker takes over.
 *
 * Deliberately NOT cache.addAll(): that is all-or-nothing, so a single 404 —
 * a CloudFront edge that hasn't caught up with the deploy yet, one stale entry
 * in a generated manifest — would reject the whole install and leave the app
 * with NO precache at all. Per-URL adds degrade instead: whatever fetched is
 * cached, the rest falls back to runtime caching, and the count is logged so a
 * systematically broken manifest is visible rather than silent.
 *
 * `cache: 'reload'` so we store what the server has right now rather than
 * whatever the browser's HTTP cache is still holding from the previous build.
 */
async function precacheAppShell() {
    if (!PRECACHE_URLS.length) return;
    const cache = await caches.open(cacheName);
    const results = await Promise.allSettled(
        PRECACHE_URLS.map(url => cache.add(new Request(url, { cache: 'reload' })))
    );
    const failed = results
        .map((r, i) => (r.status === 'rejected' ? PRECACHE_URLS[i] : null))
        .filter(Boolean);
    console.log(
        `Service Worker: precached ${results.length - failed.length}/${results.length}`,
        failed.length ? `— failed: ${failed.join(', ')}` : '');
}

self.addEventListener('activate', (e) => {
    console.log('Service Worker: Activated');
    // Take control of all clients immediately
    e.waitUntil(clients.claim());
    
    // Remove unwanted caches
    e.waitUntil(
        caches.keys().then(cacheNames => {
            return Promise.all(
                cacheNames.map(cache => {
                    if (cache !== cacheName) {
                        console.log('Service Worker: Clearing old cache');
                        return caches.delete(cache);
                    }
                })
            );
        })
    );
});

self.addEventListener('fetch', e => {
    // Only cache GET requests
    if (e.request.method !== 'GET') {
        return;
    }

    let requestUrl;
    try {
        requestUrl = new URL(e.request.url);
    } catch (_) {
        return;  // non-parseable URL — let the browser handle it untouched
    }

    // Don't cache API calls. Match by path prefix (covers same-origin /api/* and
    // any dev backend, e.g. dev-backend.sh's :8001+ ports) plus the known API
    // hosts — robust where the old substring host/port matching was not.
    const API_HOSTS = ['api.breakside.pro', 'api.breakside.us'];
    if (requestUrl.pathname.startsWith('/api/') || API_HOSTS.includes(requestUrl.hostname)) {
        return;
    }

    // Nothing under /.well-known/ is part of the app: it is there for readers
    // from outside, and security.txt says until when it holds. Left to the
    // browser too, so that no copy of it is ever kept or answered from here.
    if (requestUrl.pathname.startsWith('/.well-known/')) {
        return;
    }

    // Another origin's request is not ours to answer: leave it to the browser
    // (no respondWith), exactly as if no worker were installed. Such a
    // response was never cached here anyway, which is why the app shell
    // vendors its fonts, icons and supabase-js instead of loading them from a
    // CDN (the landing pages still use Google Fonts, and need the network to
    // sign in anyway).
    //
    // It also has to be this way under the content security policy
    // (ARCHITECTURE.md § Content security policy). A request this worker
    // re-issues with fetch() is checked against the worker's own policy as a
    // CONNECTION (connect-src), whatever the page wanted it for. Passing a
    // page's outside stylesheet, font or script through here would therefore
    // need every such host listed among the hosts script may send data to,
    // or the load fails once the policy is enforced.
    if (requestUrl.origin !== self.location.origin) {
        return;
    }

    // A PAGE is stored under its path alone, without its query. The query
    // is read from the address by the page itself and never by the server,
    // so one copy answers for every query (navigationFallbacks() below looks
    // a page up under its bare path). And a query can carry what should not
    // stay on the device after the visit: an invite's code, a share link's
    // code. Any other file is stored as it was asked for.
    const storeAs = e.request.mode === 'navigate'
        ? requestUrl.origin + requestUrl.pathname
        : e.request;

    // For our OWN (largely unversioned) assets, bypass the browser HTTP cache on
    // the network attempt so a redeploy is picked up immediately instead of the
    // browser handing back a stale cached landing.css/logo/etc.
    const networkFirst = withTimeout(fetch(reloadRequest(e.request)))
        .then(networkResponse => {
            // Only cache successful responses. Caching an error response
            // (404/500) would let stale/invalid content be served offline
            // as valid.
            if (networkResponse && networkResponse.ok) {
                const responseClone = networkResponse.clone();
                caches.open(cacheName)
                    .then(cache => {
                        cache.put(storeAs, responseClone);
                    });
            }
            return networkResponse;
        });

    if (e.request.mode === 'navigate') {
        // A NAVIGATION (address bar, a tapped link, a home-screen launch)
        // that the network fails or is too slow for is answered from what
        // this worker holds: the page asked for if it has it, else the app
        // shell (navigationFallbacks() below has the order and the reasons).
        // The shell is the last resort and not an error: a path that exists
        // only as the origin's 404 fallback, like a /view/<hash> share link,
        // has no copy of its own, and the shell's start-up script sends it
        // where it belongs. Before the shell was a fallback, an installed
        // PWA opening a share link from Messages on a slow cold start died
        // with "no cached response found" (2026-09-02).
        e.respondWith(
            networkFirst.catch(() => matchFirst(navigationFallbacks(e.request, requestUrl))
                .then(hit => hit || Promise.reject('No cached app shell')))
        );
        return;
    }

    e.respondWith(
        networkFirst.catch(() => {
            // If network fails or times out, try cache
            return caches.match(e.request)
                .then(cacheResponse => {
                    return cacheResponse || Promise.reject('No cached response found');
                });
        })
    );
});

const NETWORK_TIMEOUT_MS = 5000;

/** The network attempt, abandoned after NETWORK_TIMEOUT_MS. */
function withTimeout(promise) {
    return Promise.race([
        promise,
        new Promise((_, reject) => {
            setTimeout(() => reject(new Error('Timeout')), NETWORK_TIMEOUT_MS);
        }),
    ]);
}

/**
 * A copy of `request` that bypasses the browser HTTP cache. Built up front
 * (not via fetch(request, init)) and guarded: some engines refuse to derive
 * a new Request from a navigation request with a non-empty init, and a
 * synchronous TypeError there would reject the whole network attempt before
 * it started. Falling back to the original request costs only freshness.
 */
function reloadRequest(request) {
    try {
        return new Request(request, { cache: 'reload' });
    } catch (_) {
        return request;
    }
}

/**
 * What may answer a navigation the network did not, best first:
 *
 *   1. the address as asked for;
 *   2. the same page without its query. The precache holds each page under
 *      its bare path, a page that was loaded is stored under it too (the
 *      fetch handler above), and a page reads its query from the address
 *      itself (/landing/join.html?code=...);
 *   3. for a directory, its index file. The precache lists files, so it
 *      holds /landing/index.html and not /landing/, the address every link
 *      and redirect uses;
 *   4. the app shell.
 *
 * 2 and 3 are not niceties. The shell runs at one address only and sends a
 * page opened anywhere else to / (utils/appAddress.js); the app at / sends a
 * visitor who is not signed in to /landing/. Answering /landing/ with the
 * shell, when the landing page itself is held under its file name, would
 * turn those two rules into a circle for as long as the network is away.
 */
function navigationFallbacks(request, url) {
    const keys = [request];
    if (url.search) keys.push(url.pathname);
    if (url.pathname.endsWith('/') && url.pathname !== '/') keys.push(url.pathname + 'index.html');
    keys.push('/index.html', '/');
    return keys;
}

/** The first cache hit among `keys` (Request objects or URL strings), else undefined. */
function matchFirst(keys) {
    return keys.reduce(
        (chain, key) => chain.then(hit => hit || caches.match(key)),
        Promise.resolve(undefined));
}