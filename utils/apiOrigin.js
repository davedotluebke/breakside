/**
 * The API-base override: `?api=<url>` and the value it saves in localStorage
 * (`breakside_api_url`). Which values are honoured, and what is kept of one.
 *
 * The API base is where authFetch sends every request, with the signed-in
 * user's token attached, so it is never taken as typed. Three rules:
 *
 *   1. ONLY AN ORIGIN IS KEPT AND USED: scheme, host and port, as
 *      `new URL(value).origin` gives them. A path, a query, a fragment or a
 *      user name in the value is dropped. `<base>/api/…` is therefore always
 *      a path of the app's own under that origin, and the saved value is
 *      always something a URL parser wrote, not something a person typed.
 *   2. THE PRODUCTION API is honoured from any page.
 *   3. A LOOPBACK OR LAN ADDRESS (a dev backend, a laptop on the same wifi)
 *      is honoured only when the PAGE asking is itself a development page:
 *      one served from a loopback or LAN host, or the staging site. A page on
 *      any other host accepts the production API or nothing.
 *
 * Every other host is refused, whatever the page.
 *
 * The workflows this keeps:
 *
 *   - `?api=http://localhost:8123` from a localhost preview, against a
 *     `scripts/dev-backend.sh` instance (ARCHITECTURE.md § Local development
 *     backends)
 *   - the same override from a staging page (AGENTS.md § Staging deployment)
 *   - a phone that loads the app from a laptop's dev server on the LAN
 *     (`http://192.168.1.100:3000/?api=http://192.168.1.100:8000`, or the
 *     `.local` mDNS spelling of the same)
 *
 * The saved value is run through the same rules on every load, so a value
 * saved by an older version is reduced to its origin, or dropped, the first
 * time the app starts.
 *
 * landing/apiOrigin.js is the classic-script twin of this file for the
 * landing pages; tests/unit/apiOrigin.test.mjs runs both through the same
 * cases so they cannot drift.
 */

// The one public origin the app is ever allowed to talk to. Keep in sync with
// auth/config.js BREAKSIDE_API_BASE_URL.
const PRODUCTION_API_ORIGINS = ['https://api.breakside.pro'];

// The one public page host that counts as a development page.
const STAGING_PAGE_HOSTS = ['staging.breakside.pro'];

// Loopback + RFC1918. Anchored, so a longer name that merely starts with
// these digits does not match.
const PRIVATE_IPV4 = /^(?:127|10)\.\d{1,3}\.\d{1,3}\.\d{1,3}$|^192\.168\.\d{1,3}\.\d{1,3}$|^172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}$/;

/** True for hostnames that can only resolve on the loopback interface or a LAN. */
function isPrivateHost(hostname) {
    const h = String(hostname).toLowerCase();
    // URL.hostname keeps the brackets on IPv6 in some engines and drops them
    // in others; accept both spellings of loopback.
    if (h === 'localhost' || h.endsWith('.localhost')) return true;
    if (h === '::1' || h === '[::1]') return true;
    if (h.endsWith('.local')) return true;       // mDNS / Bonjour
    return PRIVATE_IPV4.test(h);
}

/**
 * Is a page on this host a development page: one served from a loopback or
 * LAN host, or the staging site? (`location.hostname`; a page opened straight
 * off disk has none and is not one.)
 *
 * @param {unknown} pageHostname
 * @returns {boolean}
 */
export function isDevelopmentPage(pageHostname) {
    if (typeof pageHostname !== 'string' || pageHostname === '') return false;
    const h = pageHostname.toLowerCase();
    return STAGING_PAGE_HOSTS.includes(h) || isPrivateHost(h);
}

/**
 * The API origin an override value selects for a page, or null when the value
 * is not honoured there.
 *
 * `new URL()` does the reading: the host is what the parser says it is, never
 * what the string looks like, and the result is the parser's own
 * `scheme://host[:port]` with nothing else from the input.
 *
 * @param {unknown} value - the `?api=` parameter, or the saved value
 * @param {unknown} pageHostname - `location.hostname` of the page asking
 * @returns {string|null}
 */
export function apiOverrideOrigin(value, pageHostname) {
    if (typeof value !== 'string' || value === '') return null;

    let url;
    try {
        url = new URL(value);
    } catch {
        return null;
    }

    if (url.protocol !== 'http:' && url.protocol !== 'https:') return null;
    if (PRODUCTION_API_ORIGINS.includes(url.origin)) return url.origin;
    if (isPrivateHost(url.hostname) && isDevelopmentPage(pageHostname)) return url.origin;
    return null;
}

/**
 * What one page load does with the override. In: the `?api=` parameter the
 * page was opened with (null when absent), the value saved earlier (null when
 * none) and the page's hostname. Out:
 *
 *   origin  - the override in force, or null (the caller then uses the page's
 *             default API)
 *   save    - what the saved value must be from now on; null means none. It
 *             is always `origin`: nothing but an honoured origin is kept.
 *   refused - the values that were not honoured, for a console note
 *
 * `?api=reset` clears the saved value. A parameter that is refused leaves an
 * earlier saved value as it was (which is then itself checked).
 *
 * Pure, so the whole decision is unit-tested; store/sync.js getApiBaseUrl()
 * only reads the three inputs and writes `save` back.
 *
 * @param {{param?: string|null, saved?: string|null, pageHostname?: string}} input
 * @returns {{origin: string|null, save: string|null, refused: string[]}}
 */
export function resolveApiOverride({ param = null, saved = null, pageHostname = '' } = {}) {
    const refused = [];
    let candidate = saved || null;

    if (param) {
        if (param === 'reset') {
            candidate = null;
        } else {
            const fromParam = apiOverrideOrigin(param, pageHostname);
            if (fromParam) candidate = fromParam;
            else refused.push(String(param));
        }
    }

    let origin = null;
    if (candidate) {
        origin = apiOverrideOrigin(candidate, pageHostname);
        if (!origin) refused.push(String(candidate));
    }
    return { origin, save: origin, refused };
}
