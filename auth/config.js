/**
 * Breakside Authentication Configuration
 * 
 * Shared configuration for Supabase authentication.
 * Used by both the landing page and the PWA.
 */

// Supabase project configuration. The key is the project's publishable API
// key (`sb_publishable_...`): public by design, and the successor of the
// legacy `anon` key, whose name the constant still carries. See
// ARCHITECTURE.md § Token verification.
const BREAKSIDE_SUPABASE_URL = 'https://mfuziqztsfqaqnnxjcrr.supabase.co';
const BREAKSIDE_SUPABASE_ANON_KEY = 'sb_publishable_HIed6wMiYWcs_IWirjOKuA_jQBZx1up';

// API base URL
const BREAKSIDE_API_BASE_URL = 'https://api.breakside.pro';

// Google OAuth web client for "Export → Google Sheets" (utils/sheetsExport.js).
// Public by design, like the anon key above. Empty = the Google Sheets option
// is hidden from the Export dialog. The client needs the Sheets API enabled,
// the drive.file scope on its consent screen, and each origin the PWA is
// served from as an authorized JavaScript origin. See ARCHITECTURE.md
// § Statistics Export.
const BREAKSIDE_GOOGLE_CLIENT_ID = '328597433158-dgpl69c1p412pvmevtauqo0n856r3v6a.apps.googleusercontent.com';

// Cloudflare Turnstile site key for the sign-in check (auth/captcha.js).
// Public by design, like the keys above; the widget's SECRET key never goes
// in this repository (it is entered in the Supabase dashboard).
// Empty = the check is off: no Cloudflare script is loaded and sign-in,
// sign-up and reset requests carry no token.
// Set it here AND in landing/supabaseInit.js (the same value; a unit test
// compares them), and ship that BEFORE "CAPTCHA protection" is turned on in
// the Supabase project, never after. See ARCHITECTURE.md § Sign-in check.
const BREAKSIDE_TURNSTILE_SITE_KEY = '';

// --- ES-module export. landing/ pages do NOT load this file — they carry
// --- their own config.
export const BREAKSIDE_AUTH = {
    SUPABASE_URL: BREAKSIDE_SUPABASE_URL,
    SUPABASE_ANON_KEY: BREAKSIDE_SUPABASE_ANON_KEY,
    API_BASE_URL: BREAKSIDE_API_BASE_URL,
    GOOGLE_CLIENT_ID: BREAKSIDE_GOOGLE_CLIENT_ID,
    TURNSTILE_SITE_KEY: BREAKSIDE_TURNSTILE_SITE_KEY,
};

// window survivor: auth namespace surface (read window-qualified by
// auth/auth.js; the window namespace is the documented auth config surface)
window.BREAKSIDE_AUTH = BREAKSIDE_AUTH;

