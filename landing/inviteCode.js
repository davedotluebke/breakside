/**
 * The invite code an invite page was opened for.
 *
 * The page (join.js) reads the code from its address and puts it into the
 * address of its requests to the API, which carry a signed-in visitor's
 * token. So a value is taken for a code only when it has the shape of one:
 * letters and digits, sixteen at most (the server makes them eight long).
 * Anything else is no code at all, and the page says so instead of asking
 * the API about it.
 *
 * A classic script, like the rest of landing/ (ARCHITECTURE.md § Module
 * Loading), loaded before join.js. tests/unit/inviteCode.test.mjs runs it as
 * shipped.
 *
 * Also here: the note the page leaves itself when its visitor chooses Google.
 * Signing in with Google takes the visitor away from the page and brings
 * them back to it on a fresh load, and the page joins a team only when its
 * visitor asked for that. The note is how the fresh load knows they did: it
 * names the invite and the time, is good for that invite alone and for ten
 * minutes, and is removed the first time any load of the page looks at it.
 *
 * Exposes: window.BREAKSIDE_INVITE_CODE
 *   .clean(value)                    -> the code in capitals, or null
 *   .fromAddress(pathname, search)   -> the code the address names, or null
 *   .keepForReturn(storage, code, now)
 *   .takeReturn(storage, code, now)  -> true when the visitor left this
 *                                       invite for Google and is back for it
 */
(function () {
    'use strict';

    var SHAPE = /^[A-Za-z0-9]{1,16}$/;
    // /join/<code>, with or without a slash at the end, and nothing else.
    var JOIN_PATH = /^\/join\/([^/]*)\/?$/;

    /** `value` as a code, in capitals; null when it does not have the shape of one. */
    function clean(value) {
        return typeof value === 'string' && SHAPE.test(value) ? value.toUpperCase() : null;
    }

    /**
     * The code an address names: /join/<code>, or ?code=<code> on any other
     * page. A /join/ path that holds something else names no code, whatever
     * the query says, so that a link cannot show one and act on another.
     */
    function fromAddress(pathname, search) {
        var inPath = JOIN_PATH.exec(String(pathname || ''));
        if (inPath) return clean(inPath[1]);
        return clean(new window.URLSearchParams(String(search || '')).get('code'));
    }

    var RETURN_KEY = 'pendingInviteCode';
    var RETURN_WITHIN_MS = 10 * 60 * 1000;

    /** Note that the visitor is leaving for Google to join `code`. `now` is in milliseconds. */
    function keepForReturn(storage, code, now) {
        try {
            storage.setItem(RETURN_KEY, JSON.stringify({ code: code, at: now }));
        } catch (_) { /* storage off: they press Join Team when they are back */ }
    }

    /**
     * Look at the note and remove it, whatever it says. True only when it
     * names `code` and was left within the last ten minutes. A note in any
     * other form (an older page kept the bare code) counts for nothing.
     */
    function takeReturn(storage, code, now) {
        var raw = null;
        try {
            raw = storage.getItem(RETURN_KEY);
            storage.removeItem(RETURN_KEY);
        } catch (_) {
            return false;
        }
        if (!raw || !code) return false;
        var note = null;
        try { note = JSON.parse(raw); } catch (_) { return false; }
        if (!note || typeof note !== 'object' || typeof note.at !== 'number') return false;
        var age = now - note.at;
        return clean(note.code) === code && age >= 0 && age <= RETURN_WITHIN_MS;
    }

    window.BREAKSIDE_INVITE_CODE = {
        clean: clean,
        fromAddress: fromAddress,
        keepForReturn: keepForReturn,
        takeReturn: takeReturn,
    };
})();
