/**
 * Breakside Authentication Module
 * 
 * Manages user authentication state and provides auth tokens for API calls.
 * Uses Supabase for authentication.
 * 
 * Usage:
 *   // Check if user is logged in
 *   if (isAuthenticated()) { ... }
 *   
 *   // Get current user
 *   const user = getCurrentUser();
 *   
 *   // Get auth headers for API calls
 *   const headers = await getAuthHeaders();
 *   fetch(url, { headers });
 *   
 *   // Sign out
 *   await signOut();
 */
import { authFetch, getSyncStatus, getDeadLetterCount, DEAD_LETTER_KEY } from '../store/sync.js';
import { BREAKSIDE_AUTH } from './config.js';
import { createCaptcha, describeCaptchaError } from './captcha.js';
import { makeSignOutBackup } from './signOutBackup.js';
import { TEAM_LIST_PREFS_KEY } from '../store/teamListPrefs.js';
import { SYNC_CONFLICTS_KEY } from '../store/syncConflicts.js';
import { log } from '../utils/logger.js';
import { leaveForLanding } from '../utils/landingHop.js';

// =============================================================================
// State
// =============================================================================

let supabaseClient = null;
let currentSession = null;
let currentUser = null;
let authInitialized = false;
let authStateListeners = [];

// The sign-in check (./captcha.js): a challenge token for the requests below
// that a Supabase project with "CAPTCHA protection" on asks one for. With no
// site key in ./config.js it does nothing and getToken() answers undefined.
// The key is read from the imported binding, not from window, so it is the
// value that file declares whatever order the modules were evaluated in.
const signInCheck = createCaptcha({
    siteKey: BREAKSIDE_AUTH.TURNSTILE_SITE_KEY,
    win: window,
    doc: document,
});

/**
 * An error from the sign-in service, with its message put in plain words when
 * the request was refused over the sign-in check. Any other error is returned
 * as it came. Whether this copy of the app has the check switched on decides
 * the advice: a copy without a site key is out of date and needs reloading.
 */
function inPlainWords(error) {
    const refused = describeCaptchaError(error, signInCheck.enabled);
    if (!refused) return error;
    return { name: error.name, status: error.status, code: 'captcha_failed', message: refused };
}

// =============================================================================
// Initialization
// =============================================================================

/**
 * Initialize the Supabase client and check for existing session.
 * Call this on app startup.
 */
async function initializeAuth() {
    if (authInitialized) return;

    // Boot sweep: a sign-out snapshot past its retention window is a copy of
    // someone's rosters that nobody is coming back for. Runs before the
    // Supabase checks below so it still happens when auth can't come up at all.
    signOutBackup.expireIfStale();

    // Check if Supabase is available
    // supabase: classic CDN script global (index.html)
    if (typeof window.supabase === 'undefined') {
        console.warn('Supabase JS not loaded. Auth features disabled.');
        authInitialized = true;
        return;
    }
    
    // Get config
    const config = window.BREAKSIDE_AUTH;
    if (!config || !config.SUPABASE_URL || !config.SUPABASE_ANON_KEY) {
        console.warn('Supabase config not found. Auth features disabled.');
        authInitialized = true;
        return;
    }
    
    try {
        // No-op lock function to disable Navigator Locks API
        // Prevents Chrome debugger pausing on internal promise rejections during page reload
        const noOpLock = async (name, acquireTimeout, fn) => {
            return await fn();
        };
        
        // Initialize client
        supabaseClient = window.supabase.createClient(
            config.SUPABASE_URL,
            config.SUPABASE_ANON_KEY,
            {
                auth: {
                    lock: noOpLock,
                }
            }
        );
        
        // Get existing session
        const { data: { session }, error } = await supabaseClient.auth.getSession();
        
        if (error) {
            console.error('Error getting session:', error);
        } else if (session) {
            currentSession = session;
            currentUser = session.user;
            log('Auth: Restored session for', currentUser.email);

            // Explicit rather than relying on the INITIAL_SESSION event the
            // subscription below happens to fire — this is a data-destruction
            // decision and shouldn't hang on supabase-js emission order.
            signOutBackup.reconcileSignIn(currentUser?.id || null);

            // Sync user's teams from server on session restore. Run immediately
            // (no blocking await of initializeAuth, no magic 500ms delay) and
            // signal completion via a 'breakside:teams-synced' event so the UI
            // re-renders the team list deterministically when the data lands —
            // rather than rendering empty then repopulating on a timer.
            (async () => {
                if (typeof window.syncUserTeams === 'function') {
                    try {
                        const result = await window.syncUserTeams();
                        if (result.synced > 0) {
                            log(`Auth: Synced ${result.synced} teams from server`);
                        }
                    } catch (e) {
                        console.warn('Failed to sync user teams on session restore:', e);
                    }
                }

                window.dispatchEvent(new CustomEvent('breakside:teams-synced'));

                // Start auto-sync polling
                if (typeof window.startAutoSync === 'function') {
                    window.startAutoSync();
                }
            })();
        }
        
        // Listen for auth state changes
        supabaseClient.auth.onAuthStateChange((event, session) => {
            log('Auth state changed:', event);
            // Supabase fires transient events (INITIAL_SESSION, TOKEN_REFRESHED,
            // etc.) that can carry a null session; don't let those clobber a
            // valid in-memory session and flip isAuthenticated() to false
            // mid-use. Only clear on an explicit SIGNED_OUT.
            if (session) {
                currentSession = session;
                currentUser = session.user || null;
                // Any active session — password sign-in, the OAuth redirect
                // landing back on /app/, or a restore on boot — settles who
                // this device belongs to now. A snapshot left by anyone else
                // goes here; one left by this same account survives, because
                // that's the mis-tap it exists to undo.
                signOutBackup.reconcileSignIn(currentUser?.id || null);
            } else if (event === 'SIGNED_OUT') {
                currentSession = null;
                currentUser = null;
            }
            // else: spurious null session — keep the existing one.

            // Notify listeners
            authStateListeners.forEach(listener => {
                try {
                    listener(event, currentUser);
                } catch (e) {
                    console.error('Auth listener error:', e);
                }
            });
        });
        
        authInitialized = true;
        log('Auth: Initialized');
        
    } catch (error) {
        console.error('Auth initialization failed:', error);
        authInitialized = true;
    }
}

// =============================================================================
// Auth State
// =============================================================================

/**
 * Check if a user is currently authenticated.
 * @returns {boolean}
 */
function isAuthenticated() {
    return currentUser !== null && currentSession !== null;
}

/**
 * Whether the app can safely act on the user's behalf despite not having a
 * confirmed authenticated session — i.e. distinguish "genuinely signed out"
 * from "we can't reach Supabase to know".
 *
 * Offline-first surfaces (e.g. create-team) should fall back to a local +
 * queue-for-sync path when this returns true, and only hard-block on
 * "please sign in" when it returns false.
 *
 * @returns {boolean} true if authenticated OR auth status is indeterminate
 *                    (device offline / Supabase client unavailable);
 *                    false only when genuinely signed out while online.
 */
function canActOffline() {
    // A confirmed session always qualifies.
    if (isAuthenticated()) return true;

    // No session — figure out whether that's authoritative. If the device is
    // offline, or the Supabase client never came up (JS not loaded, config
    // missing, or init failed), we can't actually know the auth state, so
    // treat it as "offline/degraded" rather than "signed out".
    if (typeof navigator !== 'undefined' && navigator.onLine === false) return true;
    if (typeof window.supabase === 'undefined') return true;
    if (!supabaseClient) return true;

    // Online, Supabase available, and no session → genuinely signed out.
    return false;
}

/**
 * Enable test mode: inject a fake authenticated session without Supabase.
 * For automated testing only — never call this in production.
 * @param {string} userId - Test user ID (default: 'test-user')
 */
let _testModeUserId = null;

function enableTestMode(userId = 'test-user') {
    // Defense in depth: test mode is for local dev / agent debug servers only.
    // Refuse to inject a fake session anywhere but localhost so a ?testMode=true
    // URL can never become an auth bypass against staging/production.
    if (!['localhost', '127.0.0.1'].includes(location.hostname)) {
        console.warn('[Test] enableTestMode ignored outside localhost');
        return;
    }
    _testModeUserId = userId;
    currentUser = { id: userId, email: `${userId}@breakside.test` };
    currentSession = { user: currentUser, access_token: 'test-mode-token' };
    authInitialized = true;
    log('[Test] Auth: test mode enabled, userId =', userId);
}

/**
 * Get the current user object.
 * @returns {object|null} User object or null if not authenticated
 */
function getCurrentUser() {
    return currentUser;
}

/**
 * Get the current session.
 * @returns {object|null} Session object or null
 */
function getCurrentSession() {
    return currentSession;
}

/**
 * Register a listener for auth state changes.
 * @param {function} listener - Called with (event, user) on state changes
 * @returns {function} Unsubscribe function
 */
function onAuthStateChange(listener) {
    authStateListeners.push(listener);
    return () => {
        authStateListeners = authStateListeners.filter(l => l !== listener);
    };
}

// =============================================================================
// Auth Headers
// =============================================================================

// Refresh the access token when it's expired or within this many seconds of
// expiring. getSession() returns the *cached* session and does NOT proactively
// refresh, so on a long sideline session the token can expire and API calls go
// out with a stale bearer → 401. We check expires_at ourselves and refresh.
const TOKEN_REFRESH_MARGIN_S = 60;

/**
 * Get a non-expired session, refreshing if the cached token is at/near expiry.
 * Single source of truth for token freshness so a future tweak lands in one
 * place. Updates the in-memory session/user on a successful refresh.
 * @returns {Promise<object|null>} A current session, or null if unavailable.
 */
async function getFreshSession() {
    if (!supabaseClient) return null;

    let session;
    try {
        const { data, error } = await supabaseClient.auth.getSession();
        if (error || !data || !data.session) return null;
        session = data.session;
    } catch (error) {
        console.error('Error getting session:', error);
        return null;
    }

    const expiresAt = session.expires_at;  // epoch seconds
    const nowS = Math.floor(Date.now() / 1000);
    if (expiresAt && (expiresAt - nowS) <= TOKEN_REFRESH_MARGIN_S) {
        try {
            const { data, error } = await supabaseClient.auth.refreshSession();
            if (!error && data && data.session) {
                currentSession = data.session;
                currentUser = data.session.user || null;
                return data.session;
            }
            console.warn('Token refresh near expiry failed; using cached session');
        } catch (e) {
            console.warn('Token refresh threw; using cached session:', e);
        }
    }
    return session;
}

/**
 * Force an immediate session refresh, regardless of how close to expiry the
 * cached token looks. Used by store/sync.js's authFetch when the server
 * rejects a bearer with a 401: the expiry-margin check above can miss a token
 * the server considers stale (clock skew, revocation), so the 401 itself is
 * the ground truth. Updates the in-memory session/user on success.
 *
 * Refuses to run in test mode (the fake token isn't a real JWT — nothing to
 * refresh) and when Supabase is unavailable. Callers treat null as "no fresh
 * token; don't retry".
 *
 * @returns {Promise<object|null>} The refreshed session, or null.
 */
async function forceRefreshSession() {
    if (_testModeUserId) return null;
    if (!supabaseClient) return null;

    try {
        const { data, error } = await supabaseClient.auth.refreshSession();
        if (!error && data && data.session) {
            currentSession = data.session;
            currentUser = data.session.user || null;
            return data.session;
        }
        console.warn('Forced session refresh failed:', error?.message || 'no session returned');
        return null;
    } catch (e) {
        console.warn('Forced session refresh threw:', e);
        return null;
    }
}

/**
 * Get authorization headers for API calls.
 * Returns headers with Bearer token if authenticated, empty object otherwise.
 *
 * @returns {Promise<object>} Headers object
 */
async function getAuthHeaders() {
    // In test mode, send X-Test-User-Id instead of a real JWT
    if (_testModeUserId) {
        return { 'X-Test-User-Id': _testModeUserId };
    }

    if (!isAuthenticated() || !supabaseClient) {
        return {};
    }

    const session = await getFreshSession();
    if (!session) {
        console.warn('Failed to get session for auth headers');
        return {};
    }

    return {
        'Authorization': `Bearer ${session.access_token}`,
    };
}

/**
 * Get the current access token.
 * @returns {Promise<string|null>} Access token or null
 */
async function getAccessToken() {
    if (!isAuthenticated() || !supabaseClient) {
        return null;
    }

    const session = await getFreshSession();
    return session?.access_token || null;
}

// =============================================================================
// Sign Out
// =============================================================================

// The localStorage keys clearLocalData() wipes. One list, and the single
// source of truth for "everything on this device that belongs to a coach":
// the snapshot below is taken from it, teams/teamList.js's Clear Cache button
// goes through the same clearLocalData() rather than keeping its own list, and
// the two used to disagree — Clear Cache removed a key nothing had ever
// written and left every roster in place.
const LOCAL_DATA_KEYS = [
    'teamsData',
    'breakside_sync_queue',
    'breakside_local_players',
    'breakside_local_teams',
    'breakside_local_games',
    DEAD_LETTER_KEY,
    // Pins and last-opened times for the teams screen. Team ids embed team
    // names, so they leave with the rest (store/teamListPrefs.js).
    TEAM_LIST_PREFS_KEY,
    // Sync conflicts this device was told about (store/syncConflicts.js).
    SYNC_CONFLICTS_KEY,
];

// The snapshot's whole lifecycle — when it may be written, and the two events
// that destroy it — lives in ./signOutBackup.js.
const signOutBackup = makeSignOutBackup({
    storage: localStorage,
    log,
    warn: (...args) => console.warn(...args),
});

/**
 * Is there work on this device that the cloud does not have?
 *
 * Gates the sign-out snapshot: with nothing stranded there is nothing to
 * protect, and taking a copy of every roster and game log anyway is pure
 * exposure. Both stranded-work stores count — the live queue, and the
 * quarantined items that gave up retrying.
 *
 * Errs towards true when it cannot tell: losing a coach's tournament is worse
 * than a snapshot, which the retention window and the sign-in reconcile in
 * signOutBackup.js will clean up regardless.
 */
function hasUnsyncedWork() {
    try {
        if ((getSyncStatus().pendingCount || 0) > 0) return true;
        return getDeadLetterCount() > 0;
    } catch (e) {
        console.warn('Could not determine pending sync state; assuming unsynced work:', e);
        return true;
    }
}

/**
 * Clear all locally stored game/team data.
 *
 * Called on sign out to prevent data leaking between accounts, and by the
 * Clear Cache button on the teams screen (teams/teamList.js) — sharing this
 * one implementation is deliberate, see LOCAL_DATA_KEYS above.
 *
 * Destructive by design — but callers must give the user a way out first when
 * anything is unsynced; see confirmSignOutWithPending() in teams/syncStatusUI.js.
 */
function clearLocalData() {
    log('Clearing local data...');

    // Snapshot first, but only when there is stranded work worth a net.
    // Otherwise drop whatever snapshot is there: a previous coach's copy must
    // not survive this wipe just because this one had nothing to save.
    if (hasUnsyncedWork()) {
        signOutBackup.stash(LOCAL_DATA_KEYS, { userId: currentUser?.id || null });
    } else {
        signOutBackup.discard('nothing was unsynced when local data was cleared');
    }

    // Clear main teams/games data, and the sync-related keys (also cleared by
    // clearSyncData, but ensure it's done).
    LOCAL_DATA_KEYS.forEach(key => localStorage.removeItem(key));

    // Clear any in-memory state in the store module
    if (typeof window.clearAllTeamsData === 'function') {
        window.clearAllTeamsData();
    }

    // Clear sync module's in-memory caches
    if (typeof window.clearSyncData === 'function') {
        window.clearSyncData();
    }

    log('Local data cleared');
}

/**
 * Sign out the current user.
 */
async function signOut() {
    // Stop auto-sync polling
    if (typeof window.stopAutoSync === 'function') {
        window.stopAutoSync();
    }
    
    // Clear local data to prevent leaking between accounts
    clearLocalData();
    
    if (!supabaseClient) {
        currentSession = null;
        currentUser = null;
        return;
    }
    
    try {
        const { error } = await supabaseClient.auth.signOut();
        if (error) throw error;
        
        currentSession = null;
        currentUser = null;
        
    } catch (error) {
        console.error('Sign out error:', error);
        // Clear state anyway
        currentSession = null;
        currentUser = null;
    }
}

/**
 * Sign out after the server has deleted the account itself.
 *
 * Same wipe as signOut(), plus the one thing sign-out deliberately keeps: the
 * local-data snapshot. That snapshot exists so a coach who mis-tapped Sign Out
 * can get their unsynced tournament back — but there is no account to sync it
 * to any more, and leaving a verbatim copy of the rosters on the device is
 * exactly what deleting the account was supposed to prevent.
 *
 * Called only by teams/accountDeletion.js, and only after DELETE
 * /api/auth/me has returned 200. A failed delete must NOT come through here:
 * the account still exists and the user is still signed in to it.
 */
async function signOutAfterAccountDeletion() {
    await signOut();
    try {
        // Spelled literally rather than via the constant above: ownership of
        // this key is moving to auth/signOutBackup.js (in flight on the
        // sec-client-privacy branch), and this destructive path must keep
        // working either way.
        localStorage.removeItem('breakside_signout_backup');
    } catch (e) {
        console.warn('Could not clear the sign-out backup after account deletion:', e);
    }
}

// =============================================================================
// Redirect to Login
// =============================================================================

/**
 * Redirect user to the landing page for login.
 * Use when auth is required but user is not authenticated.
 */
function redirectToLogin() {
    // Store current URL for redirect after login
    const returnUrl = window.location.href;
    sessionStorage.setItem('breakside_return_url', returnUrl);
    
    // Redirect to landing page
    leaveForLanding(window.location);
}

/**
 * Check for stored return URL and redirect if present.
 * Call this after successful login on the landing page.
 */
function handleLoginRedirect() {
    const returnUrl = sessionStorage.getItem('breakside_return_url');
    if (returnUrl) {
        sessionStorage.removeItem('breakside_return_url');
        window.location.href = returnUrl;
    }
}

// =============================================================================
// API Helpers
// =============================================================================

// authFetch: this file's local 401-retry variant was DELETED at C8 — it had been
// shadowed dead code since pre-migration (store/sync.js's classic-script authFetch
// overwrote the global, so every runtime call already got sync's version; see the
// C1 commit). G4 closed the follow-up: the 401-retry semantics were ported into
// the one surviving implementation (store/sync.js authFetch, core logic in
// store/authFetchLogic.js), which calls back into forceRefreshSession() above
// via the window.breakside.auth namespace.

/**
 * Sync current user to our backend.
 * Creates/updates user record on our server.
 * Call this after successful login.
 */
async function syncUserToBackend() {
    if (!isAuthenticated()) return null;
    
    try {
        const response = await authFetch(`${window.BREAKSIDE_AUTH?.API_BASE_URL || ''}/api/auth/me`);
        
        if (!response.ok) {
            console.error('Failed to sync user to backend:', response.status);
            return null;
        }
        
        return await response.json();
        
    } catch (error) {
        console.error('Error syncing user to backend:', error);
        return null;
    }
}

// =============================================================================
// Sign In/Up Functions (for loginScreen.js)
// =============================================================================

/**
 * Sign in with email and password.
 * @param {string} email
 * @param {string} password
 * @returns {Promise<{user: object|null, error: object|null}>}
 */
async function signIn(email, password) {
    if (!supabaseClient) {
        return { user: null, error: { message: 'Auth not initialized' } };
    }
    
    try {
        const captchaToken = await signInCheck.getToken();
        const { data, error } = await supabaseClient.auth.signInWithPassword({
            email,
            password,
            options: { captchaToken },
        });
        
        if (error) {
            return { user: null, error: inPlainWords(error) };
        }
        
        currentSession = data.session;
        currentUser = data.user;

        // Settle the previous coach's sign-out snapshot before any of the
        // sync work below can fail and leave it sitting there. Same account →
        // kept; anyone else → destroyed. See ./signOutBackup.js.
        signOutBackup.reconcileSignIn(currentUser?.id || null);

        // Sync user to backend
        await syncUserToBackend();
        
        // Sync user's teams from server (pull down any teams they have access to)
        if (typeof window.syncUserTeams === 'function') {
            try {
                await window.syncUserTeams();
            } catch (e) {
                console.warn('Failed to sync user teams:', e);
            }
        }
        
        // Start auto-sync polling
        if (typeof window.startAutoSync === 'function') {
            window.startAutoSync();
        }
        
        return { user: data.user, error: null };
        
    } catch (error) {
        console.error('Sign in error:', error);
        return { user: null, error: { message: error.message || 'Sign in failed' } };
    }
}

/**
 * Sign up with email and password.
 * @param {string} email
 * @param {string} password
 * @param {string} [name] - Optional display name
 * @returns {Promise<{user: object|null, error: object|null}>}
 */
async function signUp(email, password, name) {
    if (!supabaseClient) {
        return { user: null, error: { message: 'Auth not initialized' } };
    }
    
    try {
        const options = {
            // Where the confirmation mail's link comes back to: this site's
            // root, which is the app (see resetPassword below for why not a
            // path under it). Said outright so that an account made on a
            // staging or local copy is confirmed on that copy. Left out, the
            // sign-in service goes by the request's Referer header where it
            // has one, and by its own Site URL (production) where a browser
            // sends none.
            emailRedirectTo: `${window.location.origin}/`,
        };

        // Include name in user metadata if provided
        if (name) {
            options.data = { full_name: name };
        }

        const captchaToken = await signInCheck.getToken();
        if (captchaToken) {
            options.captchaToken = captchaToken;
        }
        
        const { data, error } = await supabaseClient.auth.signUp({
            email,
            password,
            options,
        });
        
        if (error) {
            return { user: null, error: inPlainWords(error) };
        }
        
        return { user: data.user, error: null };
        
    } catch (error) {
        console.error('Sign up error:', error);
        return { user: null, error: { message: error.message || 'Sign up failed' } };
    }
}

/**
 * Send password reset email.
 * @param {string} email
 * @returns {Promise<{error: object|null}>}
 */
async function resetPassword(email) {
    if (!supabaseClient) {
        return { error: { message: 'Auth not initialized' } };
    }
    
    try {
        const captchaToken = await signInCheck.getToken();
        const { error } = await supabaseClient.auth.resetPasswordForEmail(email, {
            captchaToken,
            // The app root, not /app/: that path exists only as S3's 404
            // fallback serving index.html, whose relative asset URLs then
            // resolve under /app/ and break. main.js recognises the recovery
            // hash the link arrives with and opens the set-new-password
            // dialog (teams/accountPassword.js). Supabase honours redirectTo
            // only for URLs on the project's Redirect URL allowlist and
            // otherwise falls back to the Site URL, i.e. the production root.
            redirectTo: `${window.location.origin}/`,
        });
        
        return { error: error ? inPlainWords(error) : error };
        
    } catch (error) {
        console.error('Reset password error:', error);
        return { error: { message: error.message || 'Password reset failed' } };
    }
}

/**
 * Check the signed-in user's current password without disturbing the app's
 * session. Talks to GoTrue's password grant directly rather than through
 * supabase-js: signing in on this client would replace the session and fire
 * SIGNED_IN (main.js re-renders the Teams screen on that), and a second
 * client instance logs a "Multiple GoTrueClient instances" warning. The
 * throwaway session the grant creates is revoked straight away (scope=local,
 * so only that one).
 * @param {string} password
 * @returns {Promise<{ok: boolean, error: object|null}>}
 */
async function verifyCurrentPassword(password) {
    const email = currentUser?.email;
    const config = window.BREAKSIDE_AUTH;
    if (!email || !supabaseClient || !config?.SUPABASE_URL || !config?.SUPABASE_ANON_KEY) {
        return { ok: false, error: { message: 'Not signed in' } };
    }

    const base = `${config.SUPABASE_URL}/auth/v1`;
    const headers = {
        apikey: config.SUPABASE_ANON_KEY,
        'Content-Type': 'application/json',
    };

    // This grant is a password sign-in like any other, so a project with the
    // sign-in check on wants a token with it, in the place supabase-js puts
    // one. Without a token the body is the two fields it always was.
    const grant = { email, password };
    const captchaToken = await signInCheck.getToken();
    if (captchaToken) {
        grant.gotrue_meta_security = { captcha_token: captchaToken };
    }

    let response;
    try {
        response = await fetch(`${base}/token?grant_type=password`, {
            method: 'POST',
            headers,
            body: JSON.stringify(grant),
        });
    } catch (e) {
        return { ok: false, error: { name: 'AuthRetryableFetchError', status: 0, message: e.message } };
    }

    let body = {};
    try {
        body = await response.json();
    } catch (e) {
        /* non-JSON body; the status code carries the answer */
    }

    if (response.ok) {
        if (body.access_token) {
            fetch(`${base}/logout?scope=local`, {
                method: 'POST',
                headers: { ...headers, Authorization: `Bearer ${body.access_token}` },
            }).catch(() => { /* best effort; the session expires on its own */ });
        }
        return { ok: true, error: null };
    }

    // GoTrue answers {error_code, msg} today and {error, error_description}
    // on older versions, where a 400 on this grant means bad credentials.
    const code = body.error_code || (response.status === 400 ? 'invalid_credentials' : '');
    return {
        ok: false,
        error: inPlainWords({
            code,
            status: response.status,
            message: body.msg || body.error_description || body.message
                || `Password check failed (${response.status})`,
        }),
    };
}

/**
 * Set a new password on the signed-in account. Serves both the change-password
 * dialog (after verifyCurrentPassword) and the emailed reset link, whose
 * recovery session is the proof of identity. Fires USER_UPDATED, which the
 * listener above folds into currentUser.
 * @param {string} newPassword
 * @param {{signOutOthers?: boolean}} [options] also revoke every other
 *        session of this account; this device stays signed in
 * @returns {Promise<{error: object|null, othersSignedOut: boolean}>}
 */
async function updatePassword(newPassword, { signOutOthers = false } = {}) {
    if (!supabaseClient) {
        return { error: { message: 'Auth not initialized' }, othersSignedOut: false };
    }

    try {
        const { data, error } = await supabaseClient.auth.updateUser({ password: newPassword });
        if (error) {
            return { error, othersSignedOut: false };
        }
        if (data?.user) {
            currentUser = data.user;
        }

        let othersSignedOut = false;
        if (signOutOthers) {
            // scope 'others' leaves this session and its storage alone and
            // fires no SIGNED_OUT, so main.js does not bounce to the landing
            // page. A failure here is not a failed password change.
            const { error: signOutError } = await supabaseClient.auth.signOut({ scope: 'others' });
            othersSignedOut = !signOutError;
            if (signOutError) {
                console.warn('Signing out other devices failed:', signOutError);
            }
        }

        log('Auth: password updated');
        return { error: null, othersSignedOut };

    } catch (error) {
        console.error('Update password error:', error);
        return { error: { message: error.message || 'Password update failed' }, othersSignedOut: false };
    }
}

/**
 * Sign in with Google OAuth.
 * @returns {Promise<{error: object|null}>}
 */
async function signInWithGoogle() {
    if (!supabaseClient) {
        return { error: { message: 'Auth not initialized' } };
    }
    
    try {
        const { error } = await supabaseClient.auth.signInWithOAuth({
            provider: 'google',
            options: {
                // The app root, for the same reason as resetPassword() above:
                // /app/ is not a route. tests/unit/noAppPathRedirect.test.mjs
                // pins this.
                redirectTo: `${window.location.origin}/`,
            },
        });
        
        return { error };
        
    } catch (error) {
        console.error('Google sign in error:', error);
        return { error: { message: error.message || 'Google sign in failed' } };
    }
}

// =============================================================================
// Exports
// =============================================================================

// The auth namespace consumed by main.js, store/sync.js, game/controllerState.js,
// teams/syncStatusUI.js, and teams/teamSettings.js — all reach it via
// window.breakside.auth at call time; auth/loginScreen.js also merges its own
// namespace into window.breakside. Note: authFetch here is store/sync.js's
// version (imported above) — the runtime winner since pre-migration, and since
// G4 it carries the restored 401-retry.
// window.BreaksideAuth (a legacy duplicate of this object) was dropped at C8:
// grep found zero references anywhere (code, tests, landing/, HTML).
const breaksideAuth = {
    // Initialization
    initializeAuth,

    // State queries
    isAuthenticated,
    isLoggedIn: isAuthenticated,  // alias for consistency
    canActOffline,
    getCurrentUser,
    getCurrentSession,
    getSession: getCurrentSession,  // alias

    // Event listeners
    onAuthStateChange,

    // Token management
    getAuthHeaders,
    getAccessToken,
    forceRefreshSession,  // used by store/sync.js authFetch's 401-retry

    // Sign in/up/out
    signIn,
    signUp,
    signOut,
    // Exposed for the Clear Cache button on the teams screen
    // (teams/teamList.js), which needs exactly this wipe without the sign-out.
    // Window-qualified there rather than imported: auth is upstream of
    // teamList in the module graph (auth → sync → controllerState → teamList),
    // so a static import would close that cycle.
    clearLocalData,
    signOutAfterAccountDeletion,
    resetPassword,
    // Change-password dialog (teams/accountPassword.js)
    verifyCurrentPassword,
    updatePassword,
    signInWithGoogle,
    // Gets the sign-in check ready when a form that will need it comes up
    // (auth/loginScreen.js, teams/accountPassword.js). Does nothing without
    // a site key.
    prepareSignInCheck: () => signInCheck.prepare(),

    // Utilities
    redirectToLogin,
    handleLoginRedirect,
    authFetch,
    syncUserToBackend,

    // Test support
    enableTestMode,
};

// --- ES-module export ---
export { breaksideAuth };
// window survivor: auth namespace surface — window.breakside.auth is the
// documented API consumed window-qualified by main.js and app modules; the
// merge pattern (auth + loginScreen each contribute their namespace) is
// deliberate and kept.
window.breakside = window.breakside || {};
window.breakside.auth = breaksideAuth;
