/**
 * Shared Supabase client bootstrap for the landing pages.
 *
 * Classic script — landing/ is intentionally not part of the ES-module
 * graph (see ARCHITECTURE.md § Module Loading). Load AFTER the supabase-js
 * CDN script and BEFORE landing.js / join.js; the `supabaseClient` binding
 * below is shared with them via the global lexical scope.
 *
 * Pass a no-op lock function to disable the Navigator Locks API. Without
 * this, Supabase tries to acquire an exclusive cross-tab lock on
 * "lock:sb-<project-ref>-auth-token" and fails immediately with
 * "Acquiring an exclusive Navigator LockManager lock ... immediately
 * failed" when another tab is open with the app — exactly the scenario
 * multi-coach testing requires. auth/auth.js applies the same fix for the
 * main app (it lives in a different execution context — ES module with
 * config from window.BREAKSIDE_AUTH — so it keeps its own copy).
 */
// The key is the project's publishable API key: public by design, and the
// successor of the legacy `anon` key, whose name the constant still carries.
// Same value as in auth/config.js; keep the two in step.
const SUPABASE_URL = 'https://mfuziqztsfqaqnnxjcrr.supabase.co';
const SUPABASE_ANON_KEY = 'sb_publishable_HIed6wMiYWcs_IWirjOKuA_jQBZx1up';

// Cloudflare Turnstile site key for the sign-in check (landing/captcha.js).
// Empty = the check is off. A hand-kept copy of BREAKSIDE_TURNSTILE_SITE_KEY
// in auth/config.js: read the note there before setting it, and set both to
// the same value (tests/unit/captcha.test.mjs compares them).
const TURNSTILE_SITE_KEY = '';

// The fewest characters a new password may have, for landing.js and join.js.
// A hand-kept copy of MIN_PASSWORD_LENGTH in auth/passwordRules.js, which
// these classic scripts cannot import; tests/unit/passwordRules.test.mjs
// fails if the two differ. See that module for which forms it applies to.
const MIN_PASSWORD_LENGTH = 8;

const noOpLock = async (name, acquireTimeout, fn) => fn();

/**
 * Make the client, and then leave nothing of a sign-in on this page's address.
 *
 * The sign-in library reads a session from the address only when this browser
 * asked for one: signInReturn.js, in the page's head, has settled that as the
 * page was opened. A page that does not load that file takes nothing from its
 * address. main.js and auth/auth.js do the same for the app.
 *
 * The library reads the address while its client is being made, so what a
 * sign-in left there comes off right after. What the library does next is ask
 * the sign-in service about the session, which can take long and can fail.
 * With no library at all, the address is cleaned just the same.
 */
function makeSupabaseClient() {
    const signInReturn = window.BREAKSIDE_SIGNIN_RETURN;
    try {
        return window.supabase.createClient(SUPABASE_URL, SUPABASE_ANON_KEY, {
            auth: { lock: noOpLock, detectSessionInUrl: signInReturn?.fromAddress.take === true }
        });
    } finally {
        if (signInReturn?.fromAddress.answered) signInReturn.clearAddress();
    }
}

const supabaseClient = makeSupabaseClient();
