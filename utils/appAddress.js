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
 * One kind of address is not the app's even at the root: a link from a
 * sign-in mail (…#token_hash=<hash>&type=<kind>). It comes back to the page
 * that asked for the mail, which for the app is this one, and it is finished
 * on a page of its own, landing/confirm.html, where its reader presses a
 * button first (landing/confirm.js says why). Both guards send such an
 * address there, with the address it came to as ?next= and the fragment as
 * it is; and because this one throws, no module of the app ever sees the
 * token, and the app's own start-up cannot send the page somewhere else
 * while the browser is on its way. ARCHITECTURE.md § Sign-in mail links.
 *
 * No imports, on purpose: whatever this file imported would run before it.
 * tests/unit/appAddress.test.mjs keeps it first, import-free, and in step
 * with /boot.js; tests/unit/mailLink.test.mjs holds the mail-link rule to
 * /boot.js's and landing/mailLink.js's.
 */

/** The page a link from a sign-in mail is finished on. */
export const MAIL_LINK_PAGE = '/landing/confirm.html';

/** Is this a path the app runs at? */
export function isAppAddress(pathname) {
    return pathname === '/' || pathname === '/index.html';
}

/** Does this fragment carry a link from a sign-in mail? */
export function carriesMailLink(hash) {
    return /(?:^#|&)token_hash=/.test(hash || '');
}

/**
 * Where a page that is not at the app's address belongs. Always a path on
 * this site, and one of three:
 *
 *   - a link from a sign-in mail: the page that finishes it, with the
 *     address the link came to (encoded, as ?next=) and the fragment;
 *   - this page answering in place of that one, which the static origin does
 *     for a file it does not have: the root with nothing. Sending the link
 *     on would only come back here, without end; left alone, it can still be
 *     used on another try;
 *   - anything else: the root, with the query and the fragment. It begins
 *     with one slash, and what follows that slash is '?', '#' or nothing.
 */
export function appAddressFor(location) {
    const search = location.search || '';
    const hash = location.hash || '';
    if (location.pathname === MAIL_LINK_PAGE) return '/';
    if (carriesMailLink(hash)) {
        return MAIL_LINK_PAGE + '?next=' + encodeURIComponent(location.pathname + search) + hash;
    }
    return '/' + search + hash;
}

/**
 * Send the page where it belongs if that is not here: it is at another
 * path, or it carries a link from a sign-in mail.
 * @returns {boolean} true if the page is leaving
 */
export function leaveUnlessAtAppAddress(location) {
    if (isAppAddress(location.pathname) && !carriesMailLink(location.hash)) return false;
    location.replace(appAddressFor(location));
    return true;
}

if (typeof window !== 'undefined' && window.location && leaveUnlessAtAppAddress(window.location)) {
    throw new Error('Breakside runs only at the root of its site, and a link from a sign-in mail is finished on its own page. Going where this address belongs; nothing else was started.');
}
