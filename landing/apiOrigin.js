/**
 * Classic-script twin of utils/apiOrigin.js, for the landing pages.
 *
 * `landing/` is one of the two documented exceptions to the ES-module rule
 * (ARCHITECTURE.md § Module Loading): its pages load plain `<script src>` tags
 * and share state through globals, the same way supabaseInit.js does, so it
 * cannot `import` the app's copy. The logic is duplicated deliberately and
 * must be kept in step with utils/apiOrigin.js; see that file for the rules.
 * tests/unit/apiOrigin.test.mjs runs both copies through the same cases.
 *
 * Short version: `?api=` decides where these pages send their requests, a
 * signed-in user's token included, so the value is never used as typed. Only
 * its origin (scheme, host, port) is used; the production API is honoured
 * from any page; a loopback or LAN address only on a development page (one
 * served from such a host itself, or staging); nothing else at all.
 *
 * Exposes: window.BREAKSIDE_API_OVERRIDE_ORIGIN(value, pageHostname)
 *          -> the origin to use, or null
 */
(function () {
    'use strict';

    var PRODUCTION_API_ORIGINS = ['https://api.breakside.pro'];
    var STAGING_PAGE_HOSTS = ['staging.breakside.pro'];

    var PRIVATE_IPV4 = /^(?:127|10)\.\d{1,3}\.\d{1,3}\.\d{1,3}$|^192\.168\.\d{1,3}\.\d{1,3}$|^172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}$/;

    function isPrivateHost(hostname) {
        var h = String(hostname).toLowerCase();
        if (h === 'localhost' || h.slice(-10) === '.localhost') return true;
        if (h === '::1' || h === '[::1]') return true;
        if (h.slice(-6) === '.local') return true;
        return PRIVATE_IPV4.test(h);
    }

    function isDevelopmentPage(pageHostname) {
        if (typeof pageHostname !== 'string' || pageHostname === '') return false;
        var h = pageHostname.toLowerCase();
        return STAGING_PAGE_HOSTS.indexOf(h) !== -1 || isPrivateHost(h);
    }

    window.BREAKSIDE_API_OVERRIDE_ORIGIN = function (value, pageHostname) {
        if (typeof value !== 'string' || value === '') return null;

        var url;
        try {
            url = new URL(value);
        } catch (e) {
            return null;
        }

        if (url.protocol !== 'http:' && url.protocol !== 'https:') return null;
        if (PRODUCTION_API_ORIGINS.indexOf(url.origin) !== -1) return url.origin;
        if (isPrivateHost(url.hostname) && isDevelopmentPage(pageHostname)) return url.origin;
        return null;
    };
})();
