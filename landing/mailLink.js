/*
 * mailLink.js: what a landing page does about a link from a sign-in mail,
 * before anything else on the page runs.
 *
 * A mail that asks its reader to confirm something (the address of a new
 * account, a password reset) carries a link to this site, with the sign-in
 * service's one-time token for that step in the fragment:
 *
 *     https://<this site>/<the page that asked>#token_hash=<hash>&type=<kind>
 *
 * (docs/sign-in-mail-templates.md has the mails; ARCHITECTURE.md § Sign-in
 * mail links has the whole path.) Such a link is finished on one page,
 * /landing/confirm.html, and only when its reader presses a button there.
 *
 * A classic script, the FIRST one in the <head> of every landing page, so
 * that it runs before the sign-in library and before the page's own script:
 *
 *   - On the confirm page it reads the link and where to go afterwards from
 *     the address, and takes both off the address at once. The token is then
 *     held in this file and handed over once, to landing/confirm.js (take()).
 *   - On any other landing page that a link came back to, it sends the page
 *     on to the confirm page: the address it came to as ?next=, the fragment
 *     as it is. `leaving` tells the page's own script (landing.js, join.js)
 *     to start nothing in the moment before the browser goes.
 *   - A link that arrives later, as a change of this page's fragment (its
 *     address pasted into a tab that already shows the page), is treated the
 *     same way.
 *
 * The app's page does the same hop from /boot.js and utils/appAddress.js;
 * the three copies of the rule are held together by
 * tests/unit/mailLink.test.mjs, which runs each as shipped over one list of
 * addresses.
 *
 * Everything the page gives this script comes in through `window`, so that
 * test can run the file against a stand-in.
 *
 * Exposes: window.BREAKSIDE_MAIL_LINK = { leaving, next, take() }
 */
(function (window) {
    'use strict';

    var location = window.location;

    // The page a link is finished on. /boot.js and utils/appAddress.js each
    // have this path too.
    var MAIL_LINK_PAGE = '/landing/confirm.html';

    // The kinds of link the sign-in service completes from a token hash, by
    // the names it gives them. landing/confirm.js has the words for each.
    var KINDS = ['signup', 'recovery', 'invite', 'magiclink', 'email', 'email_change'];

    // A token hash is hexadecimal today, with a short prefix in one of the
    // service's modes. Anything that is not letters, digits, "_" or "-", or
    // is too short or too long to be one, is not sent anywhere.
    var TOKEN_HASH = /^[A-Za-z0-9_-]{16,256}$/;

    // Where a visitor may be sent once a link is finished: the pages a
    // sign-in mail can have been asked from, and no other. The app (at its
    // one address), the landing page, the join page.
    var OWN_PAGES = ['/', '/index.html', '/landing/', '/landing/index.html', '/landing/join.html'];

    /** Does this fragment carry a link from a sign-in mail? */
    function carries(hash) {
        return /(?:^#|&)token_hash=/.test(hash || '');
    }

    /**
     * The link in a fragment, as { tokenHash, type }, or null when there is
     * none or it is not whole.
     */
    function read(hash) {
        var text = String(hash || '');
        if (text.charAt(0) === '#') text = text.slice(1);
        var params = new window.URLSearchParams(text);
        var tokenHash = params.get('token_hash');
        // "amp;type" is what arrives when a mail program hands the address
        // over with the "&amp;" of its markup still in it.
        var type = params.get('type') || params.get('amp;type');
        if (!tokenHash || !TOKEN_HASH.test(tokenHash)) return null;
        if (KINDS.indexOf(type) === -1) return null;
        return { tokenHash: tokenHash, type: type };
    }

    /**
     * `next` as a path on this site, with its query: one of OWN_PAGES, or
     * the app. Whatever was asked for, the answer begins with one slash and
     * names a page from that list, so it cannot lead anywhere else.
     */
    function ownPath(next, origin) {
        if (typeof next !== 'string' || next === '') return '/';
        var url;
        try {
            url = new window.URL(next, origin);
        } catch (e) {
            return '/';
        }
        if (url.origin !== origin) return '/';
        if (OWN_PAGES.indexOf(url.pathname) === -1) return '/';
        return url.pathname + url.search;
    }

    /** Send the link on this page's address on to the confirm page. */
    function sendOn() {
        location.replace(MAIL_LINK_PAGE + '?next=' + encodeURIComponent(location.pathname + location.search) + location.hash);
    }

    var link = null;
    var next = '/';
    var leaving = false;

    if (location.pathname === MAIL_LINK_PAGE) {
        link = read(location.hash);
        next = ownPath(new window.URLSearchParams(location.search).get('next'), location.origin);
        // Read once. Off the address now, whether or not it was whole: before
        // the sign-in library is loaded, before anything can copy the
        // address, and so that a reload or the back button finds no token.
        if (location.search || location.hash) {
            window.history.replaceState(window.history.state, '', MAIL_LINK_PAGE);
        }
    } else if (carries(location.hash)) {
        leaving = true;
        sendOn();
    }

    // A link pasted into the address bar of a tab that already shows the page
    // it leads to changes only the fragment: the browser loads nothing, and
    // nothing above runs again. That is an arrival too. On the confirm page
    // itself, load the page afresh, so the link is read and taken off the
    // address as above. (Taking it off does not raise this event.)
    window.addEventListener('hashchange', function () {
        if (!carries(location.hash)) return;
        if (location.pathname === MAIL_LINK_PAGE) location.reload();
        else sendOn();
    });

    window.BREAKSIDE_MAIL_LINK = {
        /** True on a page that is on its way to the confirm page. */
        leaving: leaving,
        /** Where to go once the link is finished: a path on this site. */
        next: next,
        /** The link, once. After that this file no longer has it. */
        take: function () {
            var taken = link;
            link = null;
            return taken;
        },
    };
})(window);
