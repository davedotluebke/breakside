/*
 * The app runs at one address: the root of its site (/, or /index.html).
 *
 * Why it matters. The static origin answers a path it has no file for with
 * the app's page (that is how a short link reaches /boot.js on an origin with
 * no edge redirect), and that answer does not carry the headers the site sets
 * on its pages, the content security policy among them (ARCHITECTURE.md
 * § Content security policy, "One address"). So nothing of the app may start
 * from such a page.
 *
 * Two guards, and either one is enough:
 *
 *   - /boot.js, the first script of the page, sends any other path to /
 *     (query and fragment kept) before a stylesheet is applied. That is the
 *     quick half: the visitor is on their way before anything else loads.
 *   - This module, the FIRST one main.js imports, does the same and then
 *     throws. A module that throws while it is evaluated stops every module
 *     after it from being evaluated at all, so no code of the app runs at
 *     another path: not if /boot.js never arrived, and not in the moment
 *     between asking the browser to leave and the browser leaving.
 *
 * No imports, on purpose: whatever this file imported would run before it.
 * tests/unit/appAddress.test.mjs keeps it first, import-free, and in step
 * with /boot.js.
 */

/** Is this a path the app runs at? */
export function isAppAddress(pathname) {
    return pathname === '/' || pathname === '/index.html';
}

/**
 * Where a page opened at another path belongs: the root, with its query and
 * its fragment. Always a path on this site: it begins with one slash, and
 * what follows that slash is '?', '#' or nothing.
 */
export function appAddressFor(location) {
    return '/' + (location.search || '') + (location.hash || '');
}

/**
 * Send the page to the app's address if it is anywhere else.
 * @returns {boolean} true if the page is leaving
 */
export function leaveUnlessAtAppAddress(location) {
    if (isAppAddress(location.pathname)) return false;
    location.replace(appAddressFor(location));
    return true;
}

if (typeof window !== 'undefined' && window.location && leaveUnlessAtAppAddress(window.location)) {
    throw new Error('Breakside runs only at the root of its site. Going there; nothing else was started.');
}
