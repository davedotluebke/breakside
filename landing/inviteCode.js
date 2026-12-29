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
 * Exposes: window.BREAKSIDE_INVITE_CODE
 *   .clean(value)                 -> the code in capitals, or null
 *   .fromAddress(pathname, search) -> the code the address names, or null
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

    window.BREAKSIDE_INVITE_CODE = { clean: clean, fromAddress: fromAddress };
})();
