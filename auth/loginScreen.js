/**
 * Login Screen UI for Breakside PWA
 * 
 * Handles the visual login/signup interface and user interactions
 */
import { exitGameScreen } from '../game/gameScreenSync.js';
import { showSelectTeamScreen } from '../teams/teamList.js';
import { log } from '../utils/logger.js';
import { MIN_PASSWORD_LENGTH } from './passwordRules.js';

// Track current mode: 'login' | 'signup' | 'reset'
let authMode = 'login';
let isLoading = false;
// What each button holds of its own (words, and Google's icon) while it says
// "Loading...".
const buttonContents = new Map();

/**
 * Initialize the login screen
 */
function initializeLoginScreen() {
    // Set up event listeners
    const loginForm = document.getElementById('loginForm');
    const signupForm = document.getElementById('signupForm');
    const resetForm = document.getElementById('resetPasswordForm');
    
    if (loginForm) {
        loginForm.addEventListener('submit', handleLogin);
    }
    
    if (signupForm) {
        signupForm.addEventListener('submit', handleSignup);
    }
    
    if (resetForm) {
        resetForm.addEventListener('submit', handlePasswordReset);
    }
    
    // Mode toggle buttons
    document.getElementById('showSignupBtn')?.addEventListener('click', () => switchAuthMode('signup'));
    document.getElementById('showLoginBtn')?.addEventListener('click', () => switchAuthMode('login'));
    document.getElementById('showResetBtn')?.addEventListener('click', () => switchAuthMode('reset'));
    document.getElementById('backToLoginBtn')?.addEventListener('click', () => switchAuthMode('login'));
    
    // Google sign-in button
    document.getElementById('googleSignInBtn')?.addEventListener('click', handleGoogleSignIn);
    
    // Skip/continue without account (for development/demo)
    document.getElementById('continueWithoutAccountBtn')?.addEventListener('click', handleContinueWithoutAccount);

    // Choosing Google leaves this page with its buttons waiting. A visitor who
    // comes back with the browser's Back button can be given the page just as
    // they left it, and would find every button dead.
    window.addEventListener('pageshow', (e) => { if (e.persisted) setAuthLoading(false); });
}

/**
 * Switch between login, signup, and reset modes
 * @param {string} mode - 'login' | 'signup' | 'reset'
 */
function switchAuthMode(mode) {
    authMode = mode;
    
    const loginSection = document.getElementById('loginSection');
    const signupSection = document.getElementById('signupSection');
    const resetSection = document.getElementById('resetPasswordSection');
    
    // Hide all sections
    if (loginSection) loginSection.style.display = 'none';
    if (signupSection) signupSection.style.display = 'none';
    if (resetSection) resetSection.style.display = 'none';
    
    // Show the appropriate section
    switch (mode) {
        case 'login':
            if (loginSection) loginSection.style.display = 'block';
            break;
        case 'signup':
            if (signupSection) signupSection.style.display = 'block';
            break;
        case 'reset':
            if (resetSection) resetSection.style.display = 'block';
            break;
    }
    
    clearAuthError();
}

/**
 * Show an error message
 * @param {string} message 
 */
function showAuthError(message) {
    const errorDiv = document.getElementById('authError');
    if (errorDiv) {
        errorDiv.textContent = message;
        errorDiv.style.display = 'block';
    }
}

/**
 * Clear the error message
 */
function clearAuthError() {
    const errorDiv = document.getElementById('authError');
    if (errorDiv) {
        errorDiv.textContent = '';
        errorDiv.style.display = 'none';
    }
}

/**
 * Show a success message
 * @param {string} message 
 */
function showAuthSuccess(message) {
    const successDiv = document.getElementById('authSuccess');
    if (successDiv) {
        successDiv.textContent = message;
        successDiv.style.display = 'block';
    }
}

/**
 * Clear the success message
 */
function clearAuthSuccess() {
    const successDiv = document.getElementById('authSuccess');
    if (successDiv) {
        successDiv.textContent = '';
        successDiv.style.display = 'none';
    }
}

/**
 * Set loading state on buttons
 * @param {boolean} loading 
 */
function setAuthLoading(loading) {
    isLoading = loading;
    
    const buttons = document.querySelectorAll('#authScreen button[type="submit"], #authScreen .auth-button');
    buttons.forEach(btn => {
        btn.disabled = loading;
        if (loading) {
            // Only capture the real contents the first time — a double-submit
            // while already loading would otherwise record "Loading..." as the
            // original and leave the button stuck on it after completion.
            if (!buttonContents.has(btn)) {
                buttonContents.set(btn, [...btn.childNodes]);
            }
            btn.textContent = 'Loading...';
        } else if (buttonContents.has(btn)) {
            btn.replaceChildren(...buttonContents.get(btn));
            buttonContents.delete(btn);
        }
    });
}

/**
 * Handle login form submission
 * @param {Event} e 
 */
async function handleLogin(e) {
    e.preventDefault();
    if (isLoading) return;
    
    clearAuthError();
    clearAuthSuccess();
    setAuthLoading(true);
    
    const email = document.getElementById('loginEmail').value;
    const password = document.getElementById('loginPassword').value;
    
    try {
        const { user, error } = await window.breakside.auth.signIn(email, password);
        
        if (error) {
            showAuthError(error.message || 'Failed to sign in');
        } else if (user) {
            // Auth state change listener will handle showing the app
            log('Login successful');
        }
    } catch (err) {
        showAuthError('An unexpected error occurred');
        console.error('Login error:', err);
    } finally {
        setAuthLoading(false);
    }
}

/**
 * Handle signup form submission
 * @param {Event} e 
 */
async function handleSignup(e) {
    e.preventDefault();
    if (isLoading) return;
    
    clearAuthError();
    clearAuthSuccess();
    
    const name = document.getElementById('signupName')?.value?.trim();
    const email = document.getElementById('signupEmail').value;
    const password = document.getElementById('signupPassword').value;
    const confirmPassword = document.getElementById('signupConfirmPassword').value;
    
    // Validate name is provided
    if (!name) {
        showAuthError('Please enter your name');
        return;
    }
    
    // Validate passwords match
    if (password !== confirmPassword) {
        showAuthError('Passwords do not match');
        return;
    }
    
    // The same minimum as every other form that sets a password
    // (auth/passwordRules.js). The input's own minlength stops a typed value
    // first; this covers a value the browser's check does not see.
    if (password.length < MIN_PASSWORD_LENGTH) {
        showAuthError(`Password must be at least ${MIN_PASSWORD_LENGTH} characters`);
        return;
    }
    
    setAuthLoading(true);
    
    try {
        const { user, error } = await window.breakside.auth.signUp(email, password, name);
        
        if (error) {
            showAuthError(error.message || 'Failed to create account');
        } else if (user) {
            showAuthSuccess('Account created! Check your email for a message from "Breakside" and click the link to activate your account.');
            // Clear the form
            document.getElementById('signupForm').reset();
        }
    } catch (err) {
        showAuthError('An unexpected error occurred');
        console.error('Signup error:', err);
    } finally {
        setAuthLoading(false);
    }
}

/**
 * Handle password reset form submission
 * @param {Event} e 
 */
async function handlePasswordReset(e) {
    e.preventDefault();
    if (isLoading) return;
    
    clearAuthError();
    clearAuthSuccess();
    setAuthLoading(true);
    
    const email = document.getElementById('resetEmail').value;
    
    try {
        const { error } = await window.breakside.auth.resetPassword(email);
        
        if (error) {
            showAuthError(error.message || 'Failed to send reset email');
        } else {
            // The sign-in service answers the same way whether or not the
            // address has an account, so this cannot say that a mail went out.
            showAuthSuccess('If this email is associated with a Breakside account, a password reset email has been sent.');
        }
    } catch (err) {
        showAuthError('An unexpected error occurred');
        console.error('Password reset error:', err);
    } finally {
        setAuthLoading(false);
    }
}

/**
 * Handle Google sign-in
 */
async function handleGoogleSignIn() {
    if (isLoading) return;
    
    clearAuthError();
    setAuthLoading(true);
    
    try {
        const { error } = await window.breakside.auth.signInWithGoogle();
        
        if (error) {
            showAuthError(error.message || 'Failed to sign in with Google');
            setAuthLoading(false);
        }
        // If successful, the page will redirect to Google
    } catch (err) {
        showAuthError('An unexpected error occurred');
        console.error('Google sign-in error:', err);
        setAuthLoading(false);
    }
}

/**
 * Handle continue without account (demo/offline mode)
 */
function handleContinueWithoutAccount() {
    // Hide auth screen and show the app
    hideAuthScreen();
    showSelectTeamScreen(true);
}

/**
 * Show the auth screen
 */
function showAuthScreen() {
    const authScreen = document.getElementById('authScreen');
    if (authScreen) {
        authScreen.style.display = 'flex';
    }
    
    // Hide other top-level screens
    const topLevelScreenIds = [
        'selectTeamScreen', 'teamRosterScreen', 'teamSettingsScreen',
        'gameSummaryScreen'
    ];
    topLevelScreenIds.forEach(id => {
        const screen = document.getElementById(id);
        if (screen) screen.style.display = 'none';
    });

    // Also hide the header and game screen
    const header = document.querySelector('header');
    if (header) header.style.display = 'none';
    if (typeof exitGameScreen === 'function') {
        exitGameScreen();
    }
    
    // Reset to login mode
    switchAuthMode('login');

    // Someone is about to sign in: get the sign-in check ready, so the first
    // submit only waits for the challenge itself. Nothing happens without a
    // site key (auth/captcha.js).
    window.breakside?.auth?.prepareSignInCheck?.();
}

/**
 * Hide the auth screen
 */
function hideAuthScreen() {
    const authScreen = document.getElementById('authScreen');
    if (authScreen) {
        authScreen.style.display = 'none';
    }
    
    // Show header
    const header = document.querySelector('header');
    if (header) header.style.display = '';
}

// The loginScreen namespace consumed by main.js and teams/syncStatusUI.js —
// both reach it via window.breakside.loginScreen at call time; auth/auth.js
// merges its own namespace into window.breakside the same way.
const breaksideLoginScreen = {
    initializeLoginScreen,
    showAuthScreen,
    hideAuthScreen,
    switchAuthMode
};

// --- ES-module export ---
export { breaksideLoginScreen };
// window survivor: auth namespace surface — window.breakside.loginScreen is
// the documented API consumed window-qualified by main.js; merge pattern kept
// (see auth/auth.js).
window.breakside = window.breakside || {};
window.breakside.loginScreen = breaksideLoginScreen;

