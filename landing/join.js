/**
 * Breakside Join Page
 * Handles invite redemption with Supabase authentication
 */

// =============================================================================
// Configuration
// =============================================================================

// API base URL. This page is served from the static origins (www/staging,
// via CloudFront→S3) where there is NO /api/* behind the same origin — the
// API lives at api.breakside.pro. Mirror store/sync.js getApiBaseUrl():
// breakside domains → api.breakside.pro; localhost → :8000 (with a
// transient ?api= override for dev backends on other ports); anything else
// (e.g. the api host itself) → same origin.
//
// This page sends a signed-in user's token to API_BASE as it loads, so the
// ?api= override is never used as typed: landing/apiOrigin.js (loaded before
// this script) decides whether a value is honoured on this page and reduces
// it to an origin. If that script is missing, no override is honoured.
const API_BASE = (() => {
    const apiParam = new URLSearchParams(window.location.search).get('api');
    if (apiParam && apiParam !== 'reset') {
        const origin = typeof window.BREAKSIDE_API_OVERRIDE_ORIGIN === 'function'
            ? window.BREAKSIDE_API_OVERRIDE_ORIGIN(apiParam, window.location.hostname)
            : null;
        if (origin) return origin;
        console.warn(`[join] API override not honoured on this page: ${apiParam}`);
    }

    const host = window.location.hostname;
    if (host === 'localhost' || host === '127.0.0.1') return 'http://localhost:8000';
    if (host === 'breakside.pro' || host.endsWith('.breakside.pro') ||
        host === 'breakside.us' || host.endsWith('.breakside.us') ||
        host === 'luebke.us') {
        return 'https://api.breakside.pro';
    }
    return window.location.origin;
})();

// The Supabase client (`supabaseClient`) is created by supabaseInit.js,
// loaded before this script — shared with landing.js via the global scope.

// =============================================================================
// State
// =============================================================================

let inviteCode = null;
let inviteInfo = null;
let currentUser = null;
// Guards against duplicate/concurrent redemptions — both the SIGNED_IN handler
// and the in-page form/button paths can fire redeemInvite() around the same time.
let redeemInProgress = false;

// =============================================================================
// DOM Elements
// =============================================================================

const loadingState = document.getElementById('loadingState');
const errorState = document.getElementById('errorState');
const invitePreview = document.getElementById('invitePreview');
const successState = document.getElementById('successState');

const errorTitle = document.getElementById('errorTitle');
const errorMessage = document.getElementById('errorMessage');

const teamName = document.getElementById('teamName');
const roleBadge = document.getElementById('roleBadge');
const roleIcon = document.getElementById('roleIcon');
const roleText = document.getElementById('roleText');
const invitedBy = document.getElementById('invitedBy');
const inviterName = document.getElementById('inviterName');
const expiresInfo = document.getElementById('expiresInfo');
const expiresDate = document.getElementById('expiresDate');

const authSection = document.getElementById('authSection');
const joinSection = document.getElementById('joinSection');
const userEmailDisplay = document.getElementById('userEmailDisplay');
const joinTeamBtn = document.getElementById('joinTeamBtn');
const switchAccountBtn = document.getElementById('switchAccountBtn');

const signinForm = document.getElementById('signinForm');
const signupForm = document.getElementById('signupForm');
const authMessage = document.getElementById('authMessage');
const authTabs = document.querySelectorAll('.auth-tab');
const googleSignInBtn = document.getElementById('googleSignInBtn');

const successTeamName = document.getElementById('successTeamName');
const successRole = document.getElementById('successRole');

// =============================================================================
// Sign-in check
// =============================================================================

// captcha.js, loaded before this script, gets a challenge token for the
// requests a Supabase project with its challenge switch on asks one for:
// here, a password sign-in and a sign-up. With no site key in
// supabaseInit.js it does nothing. These are written so that a page where
// captcha.js did not load behaves as if the check were off. The same helpers
// are in landing.js; the two pages share no script of their own.

// A token for the request about to be made, or undefined. Never rejects.
function signInCheckToken() {
    const check = window.BREAKSIDE_CAPTCHA;
    return check && typeof check.getToken === 'function' ? check.getToken() : Promise.resolve(undefined);
}

// Get the check ready when a form that will need it comes up.
function prepareSignInCheck() {
    const check = window.BREAKSIDE_CAPTCHA;
    if (check && typeof check.prepare === 'function') check.prepare();
}

// What to show for a failed request: plain words when the service refused it
// over the check, otherwise its own message.
function authErrorText(error, fallback) {
    const check = window.BREAKSIDE_CAPTCHA;
    const refused = check && typeof check.describeError === 'function' ? check.describeError(error) : null;
    return refused || (error && error.message) || fallback;
}

// =============================================================================
// Utility Functions
// =============================================================================

function showState(state) {
    loadingState.classList.add('hidden');
    errorState.classList.add('hidden');
    invitePreview.classList.add('hidden');
    successState.classList.add('hidden');
    
    state.classList.remove('hidden');
}

function showError(title, message) {
    errorTitle.textContent = title;
    errorMessage.textContent = message;
    showState(errorState);
}

function showAuthMessage(message, type = 'error') {
    authMessage.textContent = message;
    authMessage.className = `auth-message ${type}`;
    authMessage.classList.remove('hidden');
}

function clearAuthMessage() {
    authMessage.classList.add('hidden');
    authMessage.textContent = '';
}

function formatDate(isoString) {
    if (!isoString) return 'Never';
    try {
        const date = new Date(isoString);
        return date.toLocaleDateString('en-US', {
            month: 'long',
            day: 'numeric',
            year: 'numeric'
        });
    } catch (e) {
        return 'Unknown';
    }
}

async function getAuthHeaders() {
    const { data: { session } } = await supabaseClient.auth.getSession();
    if (!session?.access_token) {
        throw new Error('Not authenticated');
    }
    return {
        'Authorization': `Bearer ${session.access_token}`,
        'Content-Type': 'application/json'
    };
}

// =============================================================================
// Invite Code Extraction
// =============================================================================

// The code goes into the address of this page's requests to the API, so it
// is taken only when it has the shape of a code: landing/inviteCode.js
// (loaded before this script) reads it from /join/{code} or ?code={code} and
// answers null for anything else. If that script is missing, there is no code.
function getInviteCodeFromURL() {
    return window.BREAKSIDE_INVITE_CODE
        ? window.BREAKSIDE_INVITE_CODE.fromAddress(window.location.pathname, window.location.search)
        : null;
}

// =============================================================================
// Invite Info Fetching
// =============================================================================

async function fetchInviteInfo(code) {
    try {
        // Send auth when a session exists so the server can answer 409
        // (already a member) for the preview; anonymous works fine too.
        const headers = {};
        try {
            const { data: { session } } = await supabaseClient.auth.getSession();
            if (session?.access_token) {
                headers['Authorization'] = `Bearer ${session.access_token}`;
            }
        } catch (_) { /* treat as anonymous */ }

        const response = await fetch(`${API_BASE}/api/invites/${encodeURIComponent(code)}/info`, { headers });

        if (!response.ok) {
            // Tag the error with the HTTP status so callers classify on status,
            // not brittle message-text matching.
            let detail = null;
            try { detail = (await response.json()).detail; } catch (_) { /* no body */ }
            const err = new Error(detail || `Failed to load invite (${response.status})`);
            err.status = response.status;
            throw err;
        }

        return await response.json();
    } catch (error) {
        console.error('Fetch invite error:', error);
        throw error;
    }
}

// =============================================================================
// UI Updates
// =============================================================================

const ROLE_LABELS = { coach: 'Coach', statkeeper: 'Stat Keeper', viewer: 'Viewer' };
function roleLabel(role) { return ROLE_LABELS[role] || role || 'member'; }

function displayInvitePreview(info) {
    teamName.textContent = info.teamName;
    
    // Set role badge. Classic script: the labels are hand-kept from
    // store/roles.js, like apiOrigin.js.
    if (info.role === 'coach') {
        roleIcon.textContent = '🎯';
        roleText.textContent = 'Coach';
        roleBadge.classList.add('role-coach');
    } else if (info.role === 'statkeeper') {
        roleIcon.textContent = '📊';
        roleText.textContent = 'Stat Keeper';
        roleBadge.classList.add('role-statkeeper');
    } else {
        roleIcon.textContent = '👁️';
        roleText.textContent = 'Viewer';
        roleBadge.classList.add('role-viewer');
    }
    
    inviterName.textContent = info.invitedBy || 'A coach';
    
    if (info.expiresAt) {
        expiresDate.textContent = formatDate(info.expiresAt);
        expiresInfo.classList.remove('hidden');
    } else {
        expiresInfo.classList.add('hidden');
    }
    
    showState(invitePreview);
}

function updateUIForUser(user) {
    currentUser = user;
    
    if (user) {
        // User is logged in - show join section
        authSection.classList.add('hidden');
        joinSection.classList.remove('hidden');
        userEmailDisplay.textContent = user.email;
    } else {
        // User is not logged in - show auth section
        authSection.classList.remove('hidden');
        joinSection.classList.add('hidden');
    }
}

// =============================================================================
// Auth Tab Switching
// =============================================================================

function switchAuthTab(tabName) {
    authTabs.forEach(tab => {
        tab.classList.toggle('active', tab.dataset.tab === tabName);
    });
    
    signinForm.classList.toggle('hidden', tabName !== 'signin');
    signupForm.classList.toggle('hidden', tabName !== 'signup');
    
    clearAuthMessage();
}

authTabs.forEach(tab => {
    tab.addEventListener('click', () => switchAuthTab(tab.dataset.tab));
});

// =============================================================================
// Invite Redemption
// =============================================================================

async function redeemInvite() {
    if (!inviteCode || !currentUser) {
        showAuthMessage('Please sign in first');
        return;
    }
    if (redeemInProgress) return;  // already redeeming (or redeemed)
    redeemInProgress = true;

    joinTeamBtn.disabled = true;
    joinTeamBtn.textContent = 'Joining...';

    try {
        const headers = await getAuthHeaders();
        const response = await fetch(`${API_BASE}/api/invites/${encodeURIComponent(inviteCode)}/redeem`, {
            method: 'POST',
            headers
        });

        if (response.status === 409) {
            // Already a member — terminal success.
            showAuthMessage("You're already on this team!", 'success');
            setTimeout(() => {
                window.location.href = '/';   // not /app/: that path is not a route (see auth/auth.js resetPassword)
            }, 1500);
            return;
        }

        if (!response.ok) {
            const data = await response.json().catch(() => ({}));
            throw new Error(data.detail || 'Failed to join team');
        }

        const result = await response.json();

        // Show success state
        successTeamName.textContent = result.team?.name || inviteInfo?.teamName || 'the team';
        successRole.textContent = roleLabel(result.membership?.role || inviteInfo?.role);
        showState(successState);

    } catch (error) {
        console.error('Redeem error:', error);
        showAuthMessage(error.message || 'Failed to join team');
        redeemInProgress = false;  // allow a retry
    } finally {
        // Always restore the button: on success it's hidden behind the
        // success state, on 409 we redirect shortly, on error the user can
        // retry — previously the early 409 return left it stuck on
        // "Joining...".
        joinTeamBtn.disabled = false;
        joinTeamBtn.textContent = 'Join Team';
    }
}

// =============================================================================
// Sign In Handler
// =============================================================================

signinForm?.addEventListener('submit', async (e) => {
    e.preventDefault();
    clearAuthMessage();
    
    const email = document.getElementById('signinEmail').value;
    const password = document.getElementById('signinPassword').value;
    
    const submitBtn = signinForm.querySelector('button[type="submit"]');
    const originalText = submitBtn.textContent;
    submitBtn.textContent = 'Signing in...';
    submitBtn.disabled = true;
    
    try {
        const captchaToken = await signInCheckToken();
        const { data, error } = await supabaseClient.auth.signInWithPassword({
            email,
            password,
            options: { captchaToken },
        });
        
        if (error) throw error;
        
        showAuthMessage('Signed in! Joining team...', 'success');
        updateUIForUser(data.user);
        
        // Auto-redeem the invite
        setTimeout(() => redeemInvite(), 500);
        
    } catch (error) {
        console.error('Sign in error:', error);
        showAuthMessage(authErrorText(error, 'Failed to sign in'));
        submitBtn.textContent = originalText;
        submitBtn.disabled = false;
    }
});

// =============================================================================
// Sign Up Handler
// =============================================================================

signupForm?.addEventListener('submit', async (e) => {
    e.preventDefault();
    clearAuthMessage();
    
    const email = document.getElementById('signupEmail').value;
    const password = document.getElementById('signupPassword').value;
    const passwordConfirm = document.getElementById('signupPasswordConfirm').value;
    
    if (password !== passwordConfirm) {
        showAuthMessage('Passwords do not match');
        return;
    }

    // The input's own minlength stops a typed value first; this covers a
    // value the browser's check does not see. MIN_PASSWORD_LENGTH comes from
    // supabaseInit.js.
    if (password.length < MIN_PASSWORD_LENGTH) {
        showAuthMessage(`Your password needs at least ${MIN_PASSWORD_LENGTH} characters.`);
        return;
    }
    
    const submitBtn = signupForm.querySelector('button[type="submit"]');
    const originalText = submitBtn.textContent;
    submitBtn.textContent = 'Creating account...';
    submitBtn.disabled = true;
    
    try {
        const captchaToken = await signInCheckToken();
        const { data, error } = await supabaseClient.auth.signUp({
            email,
            password,
            options: {
                // The confirmation mail's link comes back to this join page,
                // invite code and all. Without a fragment: the mail puts the
                // link's own token there (docs/sign-in-mail-templates.md).
                emailRedirectTo: window.location.origin + window.location.pathname + window.location.search,
                captchaToken,
            }
        });
        
        if (error) throw error;

        // No session back from signUp = email confirmation required. (The
        // old `!data.user.confirmed_at` check is unreliable — the presence
        // of a session is what actually says "signed in now".)
        if (!data.session) {
            // Email confirmation required
            showAuthMessage('Check your email for a message from "Breakside" and click the link, then return here to join the team.', 'success');
            submitBtn.textContent = originalText;
            submitBtn.disabled = false;
        } else {
            // Instant signup (no email confirmation)
            showAuthMessage('Account created! Joining team...', 'success');
            updateUIForUser(data.user);
            setTimeout(() => redeemInvite(), 500);
        }
        
    } catch (error) {
        console.error('Sign up error:', error);
        showAuthMessage(authErrorText(error, 'Failed to create account'));
        submitBtn.textContent = originalText;
        submitBtn.disabled = false;
    }
});

// =============================================================================
// Google Sign In
// =============================================================================

googleSignInBtn?.addEventListener('click', async () => {
    try {
        // Google takes the visitor away and brings them back to a fresh load
        // of this page. Leave that load a note that they chose this, for
        // this invite, so that it can finish the join (landing/inviteCode.js).
        if (inviteCode && window.BREAKSIDE_INVITE_CODE) {
            window.BREAKSIDE_INVITE_CODE.keepForReturn(localStorage, inviteCode, Date.now());
        }
        // And one that they are away signing in at all: the session Google
        // sends them back with is in the address, and the fresh load takes
        // it only because of this (signInReturn.js).
        if (window.BREAKSIDE_SIGNIN_RETURN) {
            window.BREAKSIDE_SIGNIN_RETURN.noteStarted(localStorage, Date.now());
        }

        const { error } = await supabaseClient.auth.signInWithOAuth({
            provider: 'google',
            options: {
                redirectTo: window.location.href,
            }
        });
        
        if (error) throw error;
        
    } catch (error) {
        console.error('Google sign in error:', error);
        showAuthMessage(error.message || 'Failed to sign in with Google');
    }
});

// =============================================================================
// Join Button Handler
// =============================================================================

joinTeamBtn?.addEventListener('click', redeemInvite);

// =============================================================================
// Switch Account Handler
// =============================================================================

switchAccountBtn?.addEventListener('click', async () => {
    const switchMessage = document.getElementById('switchMessage');
    if (switchMessage) switchMessage.classList.add('hidden');
    switchAccountBtn.disabled = true;
    try {
        // Signing out here clears this device as signing out inside the app
        // does (leaveDevice.js): the next account is to find nothing of this
        // one's. False: there are changes on the device that never reached
        // the server, and the visitor chose to stay signed in.
        const left = await window.BREAKSIDE_LEAVE_DEVICE.signOutAndLeave({
            auth: supabaseClient.auth,
            userId: currentUser?.id || null,
        });
        if (left) {
            updateUIForUser(null);
            prepareSignInCheck();
        }
    } catch (error) {
        console.error('Sign out error:', error);
        if (switchMessage) {
            switchMessage.textContent = error.message || 'Failed to sign out';
            switchMessage.classList.remove('hidden');
        }
    } finally {
        switchAccountBtn.disabled = false;
    }
});

// =============================================================================
// Initialization
// =============================================================================

async function initialize() {
    // A link from a sign-in mail (…#token_hash=…&type=…) that came back to
    // this page is finished on the confirm page, and mailLink.js, the first
    // script of this page, has already asked the browser to go there. Start
    // nothing in the moment before it does; the confirm page sends the
    // visitor back here, signed in, with the invite still in the address.
    if (window.BREAKSIDE_MAIL_LINK && window.BREAKSIDE_MAIL_LINK.leaving) return;

    // Get invite code from URL
    inviteCode = getInviteCodeFromURL();

    // What a sign-in left in this page's address was read, and settled, as
    // the page was opened (signInReturn.js, in the head). A failure, or a
    // session this browser did not ask for, is not for the sign-in library:
    // off the address with it now. The invite code stays.
    const signInReturn = window.BREAKSIDE_SIGNIN_RETURN || null;
    const fromAddress = signInReturn ? signInReturn.fromAddress : null;
    if (fromAddress && fromAddress.answered && !fromAddress.take) signInReturn.clearAddress();

    // This page joins a team only when its visitor asks: by pressing Join
    // Team, or by signing in or creating an account here, which the forms
    // below finish themselves. Choosing Google is asking too, but it comes
    // back as a fresh load, so the page left itself a note before the
    // visitor went (landing/inviteCode.js). The note is taken here, on every
    // load and whatever it says: it counts only for the invite this address
    // names, only for a few minutes, and only once.
    const backFromGoogle = !!window.BREAKSIDE_INVITE_CODE
        && window.BREAKSIDE_INVITE_CODE.takeReturn(localStorage, inviteCode, Date.now());

    if (!inviteCode) {
        showError('No Invite Code', 'Please use the invite link shared with you.');
        return;
    }
    
    try {
        // Fetch invite info
        inviteInfo = await fetchInviteInfo(inviteCode);
        displayInvitePreview(inviteInfo);
        
        // Check if user is already logged in (session already hydrated by now).
        const { data: { session } } = await supabaseClient.auth.getSession();
        // The sign-in library has read the address by now, where it was
        // given it; what it leaves behind goes too.
        if (fromAddress && fromAddress.take) signInReturn.clearAddress();
        if (session?.user) {
            updateUIForUser(session.user);

            // Back from Google for this invite: finish the join they asked
            // for. The session that came with them is in place by now: the
            // sign-in library reads the address before it answers. Anyone
            // else who arrives signed in is shown the invite and the Join
            // Team button.
            if (backFromGoogle) redeemInvite();
        } else {
            // The sign-in forms are what this visitor sees.
            prepareSignInCheck();
            // With the reason, when a sign-in came back to this page and
            // signed nobody in: in the site's own words (signInReturn.js).
            if (fromAddress && fromAddress.message) showAuthMessage(fromAddress.message);
        }

        // Listen for auth changes, to show who is signed in, and for nothing
        // else. A sign-in announced here is no reason to join: the sign-in
        // library announces the session it already holds every time the page
        // comes back into view, and whoever signs in in another tab.
        supabaseClient.auth.onAuthStateChange((event, session) => {
            console.log('Auth state changed:', event);
            if (session?.user) updateUIForUser(session.user);
        });

    } catch (error) {
        console.error('Initialize error:', error);

        // Classify on HTTP status, not message text.
        if (error.status === 404) {
            showError('Invite Not Found', 'This invite code doesn\'t exist. Please check the link and try again.');
        } else if (error.status === 410) {
            showError('Invite Expired', error.message || 'This invite is no longer valid.');
        } else if (error.status === 409) {
            showError('Already a Member', 'You\'re already on this team. Open the app to get started.');
        } else {
            showError('Error Loading Invite', 'Something went wrong. Please try again later.');
        }
    }
}

// Initialize on page load
document.addEventListener('DOMContentLoaded', initialize);

