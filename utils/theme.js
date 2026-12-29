/*
 * Theme (light / dark / auto)
 *
 * The palette itself lives in css/tokens.css: `:root` is light and
 * `:root[data-theme="dark"]` overrides it. This module owns the one thing CSS
 * can't do — deciding WHICH of those two applies — plus the bits of chrome
 * that live outside the stylesheet (the iOS/Android status bar color and the
 * two-tone wordmark).
 *
 * Why resolve "auto" in JS instead of wrapping the dark block in
 * `@media (prefers-color-scheme: dark)`:
 *   - the user can override the OS per-device, so the media query would have
 *     to be duplicated *and* fought with a data-theme escape hatch;
 *   - <meta name="theme-color"> has to be updated imperatively anyway, and it
 *     must agree with whatever the CSS decided.
 * So `data-theme` on <html> is always a RESOLVED value: "light" or "dark",
 * never "auto". css/tokens.css therefore needs exactly two blocks.
 *
 * First paint: /boot.js, the classic script index.html loads from <head>,
 * carries a small copy of the read-and-apply step so the attribute is set
 * before the first pixel. Without it the app paints white and then snaps to
 * black — the worst version of dark mode. It also swaps the images the page
 * ships with (the splash wordmark) as they are parsed, using the same
 * data-light-src bookkeeping as applyImages() below. This module re-applies
 * on load (idempotent) and then owns every later change.
 *
 * Dark mode is a real power feature here, not just taste: --surface-page is
 * #000, and on the OLED phone that's propped on a sideline for two hours an
 * off pixel draws no current.
 */

// Same key/shape advancedSettings.js persists, read directly so the boot path
// and this module can't disagree about where the preference lives.
const STORAGE_KEY = 'breakside_advanced_settings';
const SETTING_KEY = 'display.theme';

const VALID = ['auto', 'light', 'dark'];

// Status-bar color per theme. Light matches the white header; dark matches
// --surface-card so the bar reads as part of the header rather than a seam.
const THEME_COLOR = { light: '#ffffff', dark: '#0d0d0d' };

// iOS standalone status bar. "default" = white bar / dark glyphs; "black" =
// black bar / light glyphs. Deliberately NOT "black-translucent": that one
// extends the web view under the notch, which this app's top-anchored fixed
// elements (countdown timer, toasts) are not safe-area aware about. See the
// viewport note in index.html.
const STATUS_BAR_STYLE = { light: 'default', dark: 'black' };

const darkQuery = typeof window.matchMedia === 'function'
    ? window.matchMedia('(prefers-color-scheme: dark)')
    : null;

/**
 * The stored preference: 'auto' | 'light' | 'dark'. Defaults to 'dark' —
 * the app is used outdoors on a phone for hours at a stretch, and true black
 * is the battery-cheapest thing to show on an OLED panel, so dark is the
 * better default even for a user whose device is set to light. Changing this
 * means changing the pre-paint copy in /boot.js too (tests/unit/boot.test.mjs
 * runs the two side by side and fails when they resolve differently).
 */
function getPreference() {
    const share = isShareRoute();
    try {
        if (share) {
            // A share-link guest's own footer toggle (teams/shareGuest.js)
            // outranks the app setting — it never writes that setting, so a
            // coach's own phone keeps its app theme.
            const g = localStorage.getItem(GUEST_KEY);
            if (g === 'light' || g === 'dark') return g;
        }
        const store = JSON.parse(localStorage.getItem(STORAGE_KEY) || '{}') || {};
        const v = store[SETTING_KEY];
        if (VALID.includes(v)) return v;
    } catch (e) { /* fall through to the default */ }
    // Unset: the app is dark for sideline battery life; a spectator on a
    // share link just follows the device. The pre-paint copy in /boot.js
    // makes the same call.
    return share ? 'auto' : 'dark';
}

// Share links (/view/<hash>, booted as /?share=<hash>). The rule is
// matchShareRoute()'s in teams/shareGuest.js, which decides whether the app
// starts as a guest: the whole value of ?share= is a hash, or it is none.
// The pre-paint copy in /boot.js is the third; tests/unit/boot.test.mjs runs
// the three side by side.
const GUEST_KEY = 'breakside_share_theme';
function isShareRoute() {
    if (/^\/view\/[A-Za-z0-9]+\/?$/.test(location.pathname)) return true;
    const q = new URLSearchParams(location.search).get('share');
    return !!q && /^[A-Za-z0-9]+$/.test(q);
}

/** The preference collapsed against the OS: always 'light' or 'dark'. */
function resolve(pref) {
    const p = VALID.includes(pref) ? pref : getPreference();
    if (p === 'auto') return darkQuery && darkQuery.matches ? 'dark' : 'light';
    return p;
}

function isDark() {
    return document.documentElement.getAttribute('data-theme') === 'dark';
}

function setMeta(name, content) {
    let el = document.querySelector(`meta[name="${name}"]`);
    if (!el) {
        el = document.createElement('meta');
        el.setAttribute('name', name);
        document.head.appendChild(el);
    }
    el.setAttribute('content', content);
}

/**
 * Point every two-tone image at the variant for `resolved`.
 *
 * The wordmark ships as black-and-orange lettering; on a dark surface the
 * black half vanishes, so images/logo.wordmark.dark.png carries light
 * lettering with the same orange accent. Elements opt in by declaring both
 * sources: `src` is the light one, `data-dark-src` the dark one.
 *
 * `root` defaults to the document, but callers building markup can pass the
 * detached subtree they just created — document.querySelectorAll cannot see a
 * node that has not been inserted yet.
 */
function applyImages(resolved, root = document) {
    root.querySelectorAll('[data-dark-src]').forEach(img => {
        const light = img.getAttribute('data-light-src') || img.getAttribute('src');
        // Remember the light source the first time, before we overwrite src.
        if (!img.getAttribute('data-light-src')) img.setAttribute('data-light-src', light);
        const want = resolved === 'dark' ? img.getAttribute('data-dark-src') : img.getAttribute('data-light-src');
        // Compare resolved URLs: img.src reports absolute, the attribute is relative.
        if (want && !img.src.endsWith(want)) img.src = want;
    });
}

/**
 * Apply a theme preference: set the resolved value on <html>, sync the
 * browser chrome, and swap themed images. Safe to call repeatedly.
 * @param {'auto'|'light'|'dark'} [pref] defaults to the stored preference
 * @returns {'light'|'dark'} the resolved theme
 */
function applyTheme(pref) {
    const resolved = resolve(pref);
    const root = document.documentElement;
    if (root.getAttribute('data-theme') !== resolved) {
        root.setAttribute('data-theme', resolved);
    }
    setMeta('theme-color', THEME_COLOR[resolved]);
    setMeta('apple-mobile-web-app-status-bar-style', STATUS_BAR_STYLE[resolved]);
    setMeta('msapplication-TileColor', THEME_COLOR[resolved]);
    applyImages(resolved);
    // Canvas/SVG drawing code samples tokens at paint time and has no way to
    // know the palette moved under it (playByPlay/fieldPbp.js draws the field
    // with getComputedStyle values). Give it a hook.
    document.dispatchEvent(new CustomEvent('breakside:theme-changed', {
        detail: { theme: resolved, preference: pref || getPreference() }
    }));
    return resolved;
}

/** Persist a new preference and apply it immediately. */
function setPreference(pref) {
    if (!VALID.includes(pref)) return;
    try {
        const store = JSON.parse(localStorage.getItem(STORAGE_KEY) || '{}') || {};
        store[SETTING_KEY] = pref;
        localStorage.setItem(STORAGE_KEY, JSON.stringify(store));
    } catch (e) {
        console.warn('[theme] failed to persist preference:', e);
    }
    applyTheme(pref);
}

/** Re-resolve if (and only if) the OS is the thing deciding. */
function resyncWithSystem() {
    if (getPreference() === 'auto') applyTheme('auto');
}

// Follow the OS while the preference is 'auto'. (addEventListener on a
// MediaQueryList is Safari 14+; the addListener fallback covers older iOS.)
if (darkQuery) {
    if (typeof darkQuery.addEventListener === 'function') {
        darkQuery.addEventListener('change', resyncWithSystem);
    } else if (typeof darkQuery.addListener === 'function') {
        darkQuery.addListener(resyncWithSystem);
    }
}

// Belt and braces for the resumed-PWA case. This app spends whole games
// backgrounded on a sideline and is resumed rather than reloaded — and iOS in
// particular will flip to dark on a schedule while we are not running. A
// missed `change` event would otherwise leave a stale theme on screen until
// the next cold start, so re-resolve whenever the page comes back to the
// foreground. Both handlers are no-ops unless the preference is 'auto', and
// applyTheme is idempotent, so this costs an attribute read.
document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') resyncWithSystem();
});
window.addEventListener('pageshow', resyncWithSystem);

// Re-apply on module load. /boot.js already set data-theme and swapped the
// two-tone images the page shipped with; this call brings the browser chrome
// (meta theme-color) into line and picks up anything it did not reach.
applyTheme();
document.addEventListener('DOMContentLoaded', () => applyTheme());

/**
 * Re-point themed images after new markup is inserted.
 *
 * Call this from any module that builds an <img data-dark-src="…"> at runtime
 * (game/gameScreenPanels.js does, for the in-game header wordmark). applyTheme
 * only sees the DOM as it stood when the theme last changed, so freshly built
 * nodes keep whatever src their template hardcoded.
 *
 * @param {ParentNode} [root] the subtree to fix up; pass the element you just
 *   built if it is not attached to the document yet.
 */
function refreshThemedImages(root) {
    applyImages(isDark() ? 'dark' : 'light', root || document);
}

const theme = { applyTheme, setPreference, getPreference, resolve, isDark, refreshThemedImages };

export { theme, applyTheme, setPreference, getPreference, isDark, refreshThemedImages };
// window survivor: late-bound accessor for the Advanced Settings modal, which
// builds its rows from a data-driven schema and needs to react to this one
// setting immediately rather than on next load.
window.theme = theme;
