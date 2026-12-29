/*
 * boot.js: what has to happen before the app's stylesheets and modules.
 *
 * A classic script, loaded first in index.html's <head> and by no other page.
 * It is a file, not inline <script> blocks, so that the pages can be served
 * under a content security policy that allows no inline script
 * (ARCHITECTURE.md § Content security policy). index.html names it by its
 * ABSOLUTE path, /boot.js: at a short link (/view/<hash>, /join/<code>) that
 * same index.html is what gets served, and a relative reference would resolve
 * under /view/ or /join/ and never load.
 *
 * In order:
 *   1. The address: send a link from a sign-in mail on to the page that
 *      finishes it, bounce the short links /join/<code> and /view/<hash> to
 *      where they live, and any other path that is not the app's own to /.
 *   2. Staging: note it (window._isStaging, and the class "staging" on
 *      <html>) for the steps below, the stylesheets and the modules.
 *   3. Theme: resolve light or dark and set it on <html> before any
 *      stylesheet applies, so the first paint is the right colour.
 *   4. The links that differ by site or by theme: icons, manifest, the
 *      wordmark preload; and on staging the title.
 *   5. The one thing that needs the <body>, which does not exist yet when
 *      this runs: in the dark theme, the dark source of each two-tone image
 *      (the wordmark on the splash), given as the parser adds the image.
 *
 * Everything the page gives this script comes in through `window` and
 * `document`, so tests/unit/boot.test.mjs can run the file as shipped against
 * a stand-in page (tests/unit/shortLinkShim.test.mjs does the same for step 1).
 */
(function (window, document) {
    'use strict';

    var location = window.location;

    // ── 1. The address ──────────────────────────────────────────────────

    // A link from a sign-in mail (…#token_hash=<hash>&type=<kind>) comes
    // back to the page that asked for the mail, and for the app that is
    // this one. It is finished on a page of its own, which uses the link up
    // only when its reader presses a button (landing/confirm.js says why).
    // So send it on: the address it came to as ?next=, the fragment as it
    // is. Nothing of the app looks at the token.
    // utils/appAddress.js has the same rule for the module graph, and
    // landing/mailLink.js for the landing pages; tests/unit/mailLink.test.mjs
    // runs the three over one list of addresses.
    var MAIL_LINK_PAGE = '/landing/confirm.html';
    function carriesMailLink() {
        return /(?:^#|&)token_hash=/.test(location.hash);
    }
    function sendMailLinkOn() {
        location.replace(MAIL_LINK_PAGE + '?next=' + encodeURIComponent(location.pathname + location.search) + location.hash);
    }
    var c = false;
    if (location.pathname === MAIL_LINK_PAGE) {
        // This page, answering in place of that one (the static origin does
        // that for a file it does not have). Sending the link on would only
        // come back here, without end; so go to the root with nothing, and
        // the link is left unused for another try.
        c = true;
        location.replace('/');
    } else if (carriesMailLink()) {
        c = true;
        sendMailLinkOn();
    }
    // A link pasted into the address bar of a tab that already shows this
    // page changes only the fragment: the browser loads nothing, and this
    // script does not run again. That is an arrival too.
    window.addEventListener('hashchange', function () {
        if (location.pathname !== MAIL_LINK_PAGE && carriesMailLink()) sendMailLinkOn();
    });

    // Invite short links (/join/<code>): S3/CloudFront has no route for
    // them, so its 404 fallback serves index.html, the app, instead of the
    // join page. Bounce to the canonical join page before booting.
    var m = c ? null : location.pathname.match(/^\/join\/([A-Za-z0-9]+)\/?$/);
    if (m) location.replace('/landing/join.html?code=' + m[1]);

    // Game share links (/view/<hash>) land here the same way. The app itself
    // opens them as a read-only guest session (teams/shareGuest.js, checked
    // first in initializeApp), but NOT from this path: every other asset
    // reference in index.html is relative, so at /view/<hash> they would
    // resolve under /view/ and 404 (the "unstyled page of bare elements" of
    // 2026-09-02). Boot from the root instead, carrying the hash as ?share=
    // and keeping any other query (a dev ?api= override) intact.
    // Until 2026-09 this bounced to a separate /viewer/ app.
    var v = c ? null : location.pathname.match(/^\/view\/([A-Za-z0-9]+)\/?$/);
    if (v) {
        // On www/staging a CloudFront Function answers this redirect at the
        // edge (scripts/cloudfront-short-links-function.js), so this branch
        // is the fallback for dev servers and any origin without it. It is a
        // poor primary: the parser's preload scanner has already queued every
        // <link>/<script> of index.html relative to /view/ by the time this
        // runs, and on S3 each of those 404s is answered with the whole page.
        var q = new window.URLSearchParams(location.search);
        q.set('share', v[1]);
        location.replace('/?' + q.toString());
    }

    // Any other path that is not the app's own (/, or /index.html): go to /,
    // with the query and the fragment. The app runs at one address. The
    // static origin answers a path it has no file for with this page, and
    // that answer does not carry the headers the site sets on its pages, the
    // content security policy among them (ARCHITECTURE.md § Content security
    // policy, "One address"); so nothing of the app may start from it. This
    // is the quick half. utils/appAddress.js, the first module main.js
    // loads, is the half that holds if this file never arrived: it refuses
    // to let any module after it run at another path.
    if (!c && !m && !v && location.pathname !== '/' && location.pathname !== '/index.html') {
        location.replace('/' + location.search + location.hash);
    }

    // ── 2. Staging ──────────────────────────────────────────────────────

    // window survivor: read by teams/syncStatusUI.js, which loads long after.
    var isStaging = location.hostname === 'staging.breakside.pro';
    window._isStaging = isStaging;
    // Staging wears its own colours (css: html.staging). The class goes on
    // <html>, the one element that exists already, so it is there before the
    // first stylesheet is applied and nothing has to wait for the <body>.
    if (isStaging) document.documentElement.classList.add('staging');

    // ── 3. Theme ────────────────────────────────────────────────────────

    // Must run BEFORE the stylesheets are applied, because the dark palette
    // is keyed on the data-theme attribute: set it any later and the app
    // paints white and then snaps to black. utils/theme.js owns everything
    // after this point (OS-change tracking, the settings control, image
    // swapping); this is deliberately the smallest possible duplicate of its
    // read-and-resolve step, and the two must agree on the storage keys.
    var pref = 'dark';   // default; see getPreference() in utils/theme.js
    // A share-link guest (/view/<hash>, teams/shareGuest.js) follows the
    // device instead: the dark default is for sideline battery life, not a
    // spectator's phone. A stored preference still wins. Which addresses are
    // a share link is matchShareRoute()'s rule there, and it decides whether
    // the app starts as a guest: the whole value of ?share= is a hash, or it
    // is none. utils/theme.js has the third copy, and tests/unit/boot.test.mjs
    // runs the three side by side.
    var shareParam = new window.URLSearchParams(location.search).get('share');
    var isShare = /^\/view\/[A-Za-z0-9]+\/?$/.test(location.pathname)
        || (!!shareParam && /^[A-Za-z0-9]+$/.test(shareParam));
    if (isShare) pref = 'auto';
    try {
        var s = JSON.parse(window.localStorage.getItem('breakside_advanced_settings') || '{}') || {};
        if (s['display.theme'] === 'light' || s['display.theme'] === 'dark' || s['display.theme'] === 'auto') {
            pref = s['display.theme'];
        }
    } catch (e) { /* private mode / corrupt JSON: fall back to the default */ }
    // A guest's own toggle (the footer button) outranks both. Read apart from
    // the settings, as utils/theme.js reads it: settings that cannot be
    // parsed must not hide it.
    try {
        var g = isShare ? window.localStorage.getItem('breakside_share_theme') : null;
        if (g === 'light' || g === 'dark') pref = g;
    } catch (e) { /* private mode: nothing stored to follow */ }
    var dark = pref === 'dark' || (pref === 'auto'
        && !!window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches);
    document.documentElement.setAttribute('data-theme', dark ? 'dark' : 'light');
    // window survivor: the resolved theme, for anything that runs before
    // utils/theme.js has loaded.
    window._darkTheme = dark;

    // ── 4. Links that differ by site or by theme ────────────────────────

    // Added here and not written as static tags because each depends on a
    // value only known at run time. They land in <head> right after this
    // script's own tag, which is where the static tags would have been.
    function addLink(attributes) {
        var link = document.createElement('link');
        Object.keys(attributes).forEach(function (name) {
            link.setAttribute(name, attributes[name]);
        });
        document.head.appendChild(link);
    }

    // Favicon and icons. Staging has its own set, so an installed staging
    // app is told apart from the real one on a home screen.
    var iconBase = isStaging ? 'images/staging/' : 'images/';
    addLink({ rel: 'icon', type: 'image/x-icon', href: iconBase + 'favicon.ico' });
    ['16x16', '32x32', '48x48', '96x96', '192x192', '512x512'].forEach(function (size) {
        addLink({ rel: 'icon', type: 'image/png', sizes: size, href: iconBase + 'favicon-' + size + '.png' });
    });
    addLink({ rel: 'apple-touch-icon', sizes: '180x180', href: iconBase + 'favicon-192x192.png' });

    // Manifest, and the names an installed staging app goes by.
    addLink({ rel: 'manifest', href: isStaging ? 'manifest-staging.json' : 'manifest.json' });
    if (isStaging) {
        var appTitle = document.getElementById('appTitle');
        if (appTitle) appTitle.setAttribute('content', 'Breakside STG');
        document.title = 'Breakside STG';
    }

    // The boot splash's wordmark. Preloaded so its fetch starts now, in
    // parallel with the render-blocking CSS, instead of waiting for the
    // splash <img> to be discovered. Same file as the header logo, so this
    // costs no extra bytes. The dark theme preloads its own variant (light
    // lettering, transparent background) instead of fetching the light one
    // and discarding it.
    addLink({ rel: 'preload', as: 'image', href: 'images/logo.wordmark' + (dark ? '.dark' : '') + '.png' });

    // ── 5. What needs the <body> ────────────────────────────────────────

    // Two-tone images (the wordmark) get their dark variant. This used to
    // be an inline script right after the splash image, which ran during the
    // parse and so before the first paint. A script file in the body gives
    // no such promise (the browser may paint what it has while the file is
    // fetched), so it is done from here instead: the observer is told of
    // every element the parser adds, and by the HTML standard its callback
    // runs before the browser next paints. Not every browser keeps to that
    // under all conditions, so the page does not depend on it: css/base.css
    // does not show a two-tone image in the dark theme until it carries
    // data-light-src, the mark this pass and utils/theme.js leave on an
    // image they have handled. The worst case is a wordmark that appears a
    // frame late, never the wrong one. utils/theme.js runs the same pass
    // when it loads (it leaves an image that is already right alone) and
    // owns later changes.
    function settle() {
        var images = document.querySelectorAll('[data-dark-src]');
        for (var i = 0; i < images.length; i++) {
            var img = images[i];
            var light = img.getAttribute('src');
            if (!light || img.getAttribute('data-light-src')) continue;
            img.setAttribute('data-light-src', light);
            img.setAttribute('src', img.getAttribute('data-dark-src'));
        }
    }

    if (dark) {
        var observer = typeof window.MutationObserver === 'function'
            ? new window.MutationObserver(settle)
            : null;
        if (observer) observer.observe(document.documentElement, { childList: true, subtree: true });
        // The parse is over: one last pass, then nothing more to watch for.
        document.addEventListener('DOMContentLoaded', function () {
            settle();
            if (observer) observer.disconnect();
        });
    }
})(window, document);
