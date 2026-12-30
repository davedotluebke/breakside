/**
 * Classic-script twin of utils/signInReturn.js, for the landing page.
 *
 * `landing/` is one of the two documented exceptions to the ES-module rule
 * (ARCHITECTURE.md § Module Loading), so it cannot `import` the app's copy.
 * The logic is duplicated deliberately and must be kept in step with
 * utils/signInReturn.js; see that file for the rules.
 * tests/unit/signInReturn.test.mjs runs both copies through the same cases.
 *
 * Short version: what a sign-in link left in the address is text anyone can
 * write into a link. Its words are never shown: a failure is told in one of
 * the sentences below. And the tag that says "password reset" opens the form
 * for a new password only for the session the address itself carried, once
 * the sign-in library holds that very session.
 *
 * This file is loaded in the page's head, before the sign-in library's
 * client is made: the library takes its part of the address away once it has
 * read it, so the address is read here, as the page was opened.
 *
 * Exposes: window.BREAKSIDE_SIGNIN_RETURN
 *            .read(hash, search)  -> { recoveryToken, failed, message }
 *            .isRecoverySession(found, session) -> boolean
 *            .atLoad              -> read() of this page's address, or null
 *            .LINK_RAN_OUT, .SIGN_IN_NOT_FINISHED
 */
(function () {
    'use strict';

    var LINK_RAN_OUT = 'That link no longer works: it has run out or was used already. Ask for a new one.';
    var SIGN_IN_NOT_FINISHED = 'That sign-in could not be finished. Please try again.';

    // The address's parameters as the sign-in library reads them: the
    // fragment first, then the query over it, and of a name given twice the
    // last one.
    function parametersOf(hash, search) {
        var found = new Map();
        [String(hash || '').replace(/^#/, ''), String(search || '').replace(/^\?/, '')].forEach(function (part) {
            new window.URLSearchParams(part).forEach(function (value, key) { found.set(key, value); });
        });
        return found;
    }

    function read(hash, search) {
        var given = parametersOf(hash, search);
        var failed = given.has('error') || given.has('error_code') || given.has('error_description');
        var token = given.get('access_token');
        return {
            recoveryToken: !failed && given.get('type') === 'recovery' && token ? token : null,
            failed: failed,
            message: !failed ? null : (given.get('error_code') === 'otp_expired' ? LINK_RAN_OUT : SIGN_IN_NOT_FINISHED),
        };
    }

    function isRecoverySession(signInReturn, session) {
        var token = signInReturn ? signInReturn.recoveryToken : null;
        return typeof token === 'string' && token !== '' && !!session && session.access_token === token;
    }

    var atLoad = null;
    try {
        if (window.location) atLoad = read(window.location.hash, window.location.search);
    } catch (_) { /* an address that cannot be read says nothing */ }

    window.BREAKSIDE_SIGNIN_RETURN = {
        read: read,
        isRecoverySession: isRecoverySession,
        atLoad: atLoad,
        LINK_RAN_OUT: LINK_RAN_OUT,
        SIGN_IN_NOT_FINISHED: SIGN_IN_NOT_FINISHED,
    };
})();
