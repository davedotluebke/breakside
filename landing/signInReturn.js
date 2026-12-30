/**
 * Classic-script twin of utils/signInReturn.js, for the landing page and the
 * invite page.
 *
 * `landing/` is one of the two documented exceptions to the ES-module rule
 * (ARCHITECTURE.md § Module Loading), so it cannot `import` the app's copy.
 * The logic is duplicated deliberately and must be kept in step with
 * utils/signInReturn.js; see that file for the rules.
 * tests/unit/signInReturn.test.mjs runs both copies through the same cases.
 *
 * Short version: what a sign-in left in the address is text anyone can write
 * into a link. Its words are never shown: a failure is told in one of the
 * sentences below. And a session is taken from an address only as the answer
 * to a sign-in this browser started: the button that sends a visitor to
 * Google leaves a note first, good for ten minutes and for one answer.
 *
 * This file is loaded in the page's head, before the sign-in library's client
 * is made (supabaseInit.js). The address is read here, as the page was
 * opened, and what becomes of its result is settled here, once.
 * supabaseInit.js lets the library read the address only when
 * `fromAddress.take` says so; a page that does not load this file takes
 * nothing from its address.
 *
 * Exposes: window.BREAKSIDE_SIGNIN_RETURN
 *            .fromAddress         -> { take, answered, message } for this page
 *            .clearAddress()      take the result off this page's address
 *            .noteStarted(storage, now)   leave the note, before the visitor goes
 *          and, for the tests, what those are made of:
 *            .read(hash, search)  -> { session, ofMailLink, failed, message }
 *            .settle(found, storage, now) -> { take, answered, message }
 *            .without(pathname, search)   -> an address without a result
 *            and the four sentences
 */
(function () {
    'use strict';

    var LINK_RAN_OUT = 'That link no longer works: it has run out or was used already. Ask for a new one.';
    var SIGN_IN_NOT_FINISHED = 'That sign-in could not be finished. Please try again.';
    var SIGN_IN_NOT_ASKED_HERE = 'That sign-in took too long, or was not started in this browser. Please try again.';
    var LINK_OF_OLDER_KIND = 'That link is of a kind this site no longer takes. Sign in, or ask for a new mail.';

    var STARTED_KEY = 'breakside_signin_started';
    var RETURN_WITHIN_MS = 10 * 60 * 1000;

    // What a sign-in's result is named by in an address: the names the
    // sign-in library reads.
    var RESULT_NAMES = [
        'access_token', 'refresh_token', 'expires_in', 'expires_at', 'token_type',
        'provider_token', 'provider_refresh_token',
        'error', 'error_code', 'error_description',
    ];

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
        var session = !failed && !!given.get('access_token');
        return {
            session: session,
            ofMailLink: session && !!given.get('type'),
            failed: failed,
            message: !failed ? null : (given.get('error_code') === 'otp_expired' ? LINK_RAN_OUT : SIGN_IN_NOT_FINISHED),
        };
    }

    // Note that this browser is leaving for a sign-in that will come back
    // with a session in the address. `now` is in milliseconds.
    function noteStarted(storage, now) {
        try {
            storage.setItem(STARTED_KEY, JSON.stringify({ at: now }));
        } catch (_) { /* storage off: the answer will not be taken, and the page says so */ }
    }

    // Look at the note and remove it, whatever it says. True only when it
    // was left within the last ten minutes (or the next ten, for a clock
    // that was set back meanwhile).
    function takeStarted(storage, now) {
        var raw = null;
        try {
            raw = storage.getItem(STARTED_KEY);
            storage.removeItem(STARTED_KEY);
        } catch (_) {
            return false;
        }
        if (!raw) return false;
        var note = null;
        try { note = JSON.parse(raw); } catch (_) { return false; }
        if (!note || typeof note !== 'object' || typeof note.at !== 'number') return false;
        return Math.abs(now - note.at) <= RETURN_WITHIN_MS;
    }

    // What becomes of the result an address carries. Only an address that
    // could be the answer uses the note up: one with a session of no mail
    // link, or one with a failure.
    function settle(found, storage, now) {
        var couldAnswer = found.failed || (found.session && !found.ofMailLink);
        var asked = couldAnswer && takeStarted(storage, now);
        var take = found.session && asked;
        var message = found.message;
        if (take) message = SIGN_IN_NOT_FINISHED;
        else if (found.session) message = found.ofMailLink ? LINK_OF_OLDER_KIND : SIGN_IN_NOT_ASKED_HERE;
        return { take: take, answered: found.session || found.failed, message: message };
    }

    // An address without a sign-in's result: no fragment, and the query
    // without the names a result goes by. The rest of the query stays.
    function without(pathname, search) {
        var query = new window.URLSearchParams(String(search || '').replace(/^\?/, ''));
        var carried = false;
        RESULT_NAMES.forEach(function (name) {
            if (query.has(name)) carried = true;
            query.delete(name);
        });
        // The tag belongs to the result it came with.
        if (carried) query.delete('type');
        var rest = query.toString();
        return String(pathname || '/') + (rest ? '?' + rest : '');
    }

    var fromAddress = { take: false, answered: false, message: null };
    try {
        if (window.location) {
            var storage = null;
            try { storage = window.localStorage; } catch (_) { /* storage off: no note, nothing taken */ }
            fromAddress = settle(read(window.location.hash, window.location.search), storage, Date.now());
        }
    } catch (_) { /* an address that cannot be read says nothing, and nothing is taken from it */ }

    // Take the result off this page's address: at once when the sign-in
    // library is not given it, and once it has read it when it is.
    function clearAddress() {
        try {
            window.history.replaceState(window.history.state, '', without(window.location.pathname, window.location.search));
        } catch (_) { /* the address stays as it is; nothing reads it again */ }
    }

    window.BREAKSIDE_SIGNIN_RETURN = {
        fromAddress: fromAddress,
        clearAddress: clearAddress,
        noteStarted: noteStarted,
        read: read,
        settle: settle,
        without: without,
        LINK_RAN_OUT: LINK_RAN_OUT,
        SIGN_IN_NOT_FINISHED: SIGN_IN_NOT_FINISHED,
        SIGN_IN_NOT_ASKED_HERE: SIGN_IN_NOT_ASKED_HERE,
        LINK_OF_OLDER_KIND: LINK_OF_OLDER_KIND,
    };
})();
