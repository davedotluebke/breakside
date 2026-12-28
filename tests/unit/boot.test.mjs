/*
 * boot.js: what index.html does before its stylesheets and modules.
 *
 * These used to be inline <script> blocks in index.html. They are one file
 * now so that the page can be served under a content security policy with no
 * inline script (ARCHITECTURE.md § Content security policy), and that makes
 * them testable: the file is run as shipped against a stand-in page
 * (./bootPage.mjs). The short-link bounce, the first thing the file does, has
 * its own tests in shortLinkShim.test.mjs.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { runBoot, BOOT_SOURCE, repoRoot } from './bootPage.mjs';

const settings = theme => ({ breakside_advanced_settings: JSON.stringify({ 'display.theme': theme }) });
const themeOf = page => page.html.getAttribute('data-theme');

// ── Theme ───────────────────────────────────────────────────────────────

test('with nothing stored the app is dark, whatever the device prefers', () => {
    for (const prefersDark of [true, false]) {
        const page = runBoot({ prefersDark });
        assert.equal(themeOf(page), 'dark');
        assert.equal(page.window._darkTheme, true);
    }
});

test('a stored light or dark preference is used as it is', () => {
    const light = runBoot({ storage: settings('light'), prefersDark: true });
    assert.equal(themeOf(light), 'light');
    assert.equal(light.window._darkTheme, false);

    const dark = runBoot({ storage: settings('dark'), prefersDark: false });
    assert.equal(themeOf(dark), 'dark');
    assert.equal(dark.window._darkTheme, true);
});

test('a stored "auto" follows the device', () => {
    assert.equal(themeOf(runBoot({ storage: settings('auto'), prefersDark: true })), 'dark');
    assert.equal(themeOf(runBoot({ storage: settings('auto'), prefersDark: false })), 'light');
});

test('the attribute is always a resolved value, never "auto"', () => {
    for (const stored of ['auto', 'light', 'dark', 'sepia', '']) {
        for (const prefersDark of [true, false]) {
            const theme = themeOf(runBoot({ storage: settings(stored), prefersDark }));
            assert.ok(theme === 'light' || theme === 'dark', `${stored} -> ${theme}`);
        }
    }
});

test('a stored value that is not a theme is ignored', () => {
    assert.equal(themeOf(runBoot({ storage: settings('sepia') })), 'dark');
    assert.equal(themeOf(runBoot({ storage: { breakside_advanced_settings: '{"display.theme":7}' } })), 'dark');
    assert.equal(themeOf(runBoot({ storage: { breakside_advanced_settings: 'null' } })), 'dark');
});

test('settings that cannot be read fall back to the default without stopping the script', () => {
    const corrupt = runBoot({ storage: { breakside_advanced_settings: '{not json' } });
    assert.equal(themeOf(corrupt), 'dark');
    assert.ok(corrupt.links().length > 0, 'the rest of the script still ran');

    const refused = runBoot({ storageThrows: true });
    assert.equal(themeOf(refused), 'dark');
    assert.ok(refused.links().length > 0, 'the rest of the script still ran');
});

test('a share-link guest follows the device instead of the dark default', () => {
    for (const href of [
        'https://www.breakside.pro/view/a8f3e2b1c9d4',
        'https://www.breakside.pro/?share=a8f3e2b1c9d4',
        'https://www.breakside.pro/?game=abc&share=a8f3e2b1c9d4',
    ]) {
        assert.equal(themeOf(runBoot({ href, prefersDark: false })), 'light', href);
        assert.equal(themeOf(runBoot({ href, prefersDark: true })), 'dark', href);
    }
});

test('on a share link a stored preference still wins, and the guest\'s own toggle outranks both', () => {
    const href = 'https://www.breakside.pro/?share=a8f3e2b1c9d4';
    assert.equal(themeOf(runBoot({ href, storage: settings('dark'), prefersDark: false })), 'dark');
    assert.equal(themeOf(runBoot({
        href, prefersDark: false,
        storage: { ...settings('dark'), breakside_share_theme: 'light' },
    })), 'light');
    assert.equal(themeOf(runBoot({
        href, prefersDark: false,
        storage: { breakside_share_theme: 'dark' },
    })), 'dark');
    // Not a theme: ignored.
    assert.equal(themeOf(runBoot({
        href, prefersDark: false,
        storage: { breakside_share_theme: 'auto' },
    })), 'light');
});

test('the guest toggle means nothing off a share link', () => {
    const page = runBoot({ storage: { breakside_share_theme: 'light' } });
    assert.equal(themeOf(page), 'dark');
});

test('settings that cannot be parsed do not hide a guest\'s own choice', () => {
    // utils/theme.js reads the guest's choice before it parses the settings,
    // so a corrupt settings value leaves the choice standing. The two must
    // resolve the same theme, or the page paints one and snaps to the other.
    const href = 'https://www.breakside.pro/?share=a8f3e2b1c9d4';
    for (const chosen of ['light', 'dark']) {
        for (const prefersDark of [true, false]) {
            assert.equal(themeOf(runBoot({
                href, prefersDark,
                storage: { breakside_advanced_settings: '{not json', breakside_share_theme: chosen },
            })), chosen);
        }
    }
});

// ── The same answer as utils/theme.js ───────────────────────────────────

// boot.js is a small copy of the read-and-resolve step of utils/theme.js (it
// has to run before any module can). Nothing but these tests holds the two
// together: change a storage key or the default in one and the page paints
// one theme and snaps to the other on every load.

const THEME_SOURCE = readFileSync(join(repoRoot, 'utils', 'theme.js'), 'utf8');

/** A string constant of utils/theme.js, by name. */
function themeConstant(name) {
    const declared = THEME_SOURCE.match(new RegExp(`^const ${name} = '([^']+)';`, 'm'));
    assert.ok(declared, `utils/theme.js no longer declares ${name} as a string constant`);
    return declared[1];
}

/**
 * getPreference() and resolve() of utils/theme.js, lifted out of the file
 * and run against the same storage, address and device as boot.js.
 */
function themeModuleResolves({ href, storage = {}, prefersDark = false }) {
    const url = new URL(href);
    const start = THEME_SOURCE.indexOf('const STORAGE_KEY');
    const end = THEME_SOURCE.indexOf('function isDark()');
    assert.ok(start > 0 && end > start, 'utils/theme.js is not laid out as this test expects');
    const body = THEME_SOURCE.slice(start, end);
    assert.match(body, /function getPreference\(\)/);
    assert.match(body, /function resolve\(pref\)/);
    const run = new Function('window', 'localStorage', 'location', `${body}\nreturn resolve();`);
    return run(
        { matchMedia: () => ({ matches: prefersDark }) },
        { getItem: key => (key in storage ? storage[key] : null) },
        { pathname: url.pathname, search: url.search },
    );
}

test('boot.js reads the theme from the storage keys utils/theme.js names', () => {
    const storageKey = themeConstant('STORAGE_KEY');
    const settingKey = themeConstant('SETTING_KEY');
    const guestKey = themeConstant('GUEST_KEY');
    for (const key of [storageKey, settingKey, guestKey]) {
        assert.ok(BOOT_SOURCE.includes(`'${key}'`), `boot.js does not read ${key}`);
    }
    // The guest's choice is written by teams/shareGuest.js, under a constant
    // of its own: a third copy of the key, and it must be the same one.
    const guestSource = readFileSync(join(repoRoot, 'teams', 'shareGuest.js'), 'utf8');
    assert.ok(guestSource.includes(`const GUEST_THEME_KEY = '${guestKey}';`),
        'teams/shareGuest.js writes the guest\'s theme under another key than utils/theme.js reads');
    // And the setting is stored where settings/advancedSettings.js stores it.
    const settingsSource = readFileSync(join(repoRoot, 'settings', 'advancedSettings.js'), 'utf8');
    assert.ok(settingsSource.includes(`'${storageKey}'`), 'settings/advancedSettings.js stores under another key');
    assert.ok(settingsSource.includes(`'${settingKey}': 'dark'`), 'the default of the setting is no longer dark');
    // And it does read them: a value under each key changes the outcome.
    assert.equal(themeOf(runBoot({ storage: { [storageKey]: JSON.stringify({ [settingKey]: 'light' }) } })), 'light');
    assert.equal(themeOf(runBoot({
        href: 'https://www.breakside.pro/?share=a8f3e2b1c9d4', prefersDark: true,
        storage: { [guestKey]: 'light' },
    })), 'light');
});

/**
 * matchShareRoute() of teams/shareGuest.js, lifted out of the file and run
 * at an address: the share hash, or null where the app does not start as a
 * share guest.
 */
function appFindsShareHashAt(href) {
    const url = new URL(href);
    const source = readFileSync(join(repoRoot, 'teams', 'shareGuest.js'), 'utf8');
    const declared = source.match(/^function matchShareRoute\(\) \{\n[\s\S]*?\n\}\n/m);
    assert.ok(declared, 'teams/shareGuest.js is not laid out as this test expects');
    const run = new Function('location', `${declared[0]}\nreturn matchShareRoute();`);
    return run({ pathname: url.pathname, search: url.search });
}

test('boot.js, utils/theme.js and the app agree on which addresses are a share link', () => {
    // Three copies of one rule. matchShareRoute() in teams/shareGuest.js
    // decides whether the app starts as a share guest, and main.js asks
    // nothing else. The other two decide the theme, before the first paint
    // and after it: on a share link the guest's own choice is read; anywhere
    // else it means nothing and the default is dark. So with the guest's
    // choice set to light and nothing else stored, "light" says the address
    // was taken for a share link.
    assert.match(readFileSync(join(repoRoot, 'main.js'), 'utf8'), /const shareHash = matchShareRoute\(\);/);
    const guestKey = themeConstant('GUEST_KEY');
    // Address -> the hash the app starts with, or null.
    const expected = {
        '/?share=a8f3e2b1c9d4': 'a8f3e2b1c9d4',
        '/?share=A8F3e2B1': 'A8F3e2B1',
        '/?game=abc&share=a8f3e2b1c9d4': 'a8f3e2b1c9d4',
        '/?share=a8f3e2b1c9d4&game=abc': 'a8f3e2b1c9d4',
        '/index.html?share=a8f3e2b1c9d4': 'a8f3e2b1c9d4',
        '/view/a8f3e2b1c9d4': 'a8f3e2b1c9d4',
        '/view/a8f3e2b1c9d4/': 'a8f3e2b1c9d4',
        // The path is looked at first.
        '/view/a8f3e2b1c9d4?share=b7c2': 'a8f3e2b1c9d4',
        '/view/a8f3e2b1c9d4?share=-': 'a8f3e2b1c9d4',
        // The value is read out of the query the way a browser reads it.
        '/?share=%61%38f3': 'a8f3',
        // Of two, the first.
        '/?share=a8f3&share=b7c2': 'a8f3',
        '/?share=a8f3&share=-': 'a8f3',
        '/': null,
        '/?shared=1': null,
        '/?share=': null,
        '/?share': null,
        '/?share=_a8f3': null,
        // The whole value is the hash, or there is none.
        '/?share=a8f3-e2b1': null,
        '/?share=a8f3e2b1c9d4.': null,
        '/?share=a8f3%20': null,
        '/?share=a8f3+b7c2': null,
        '/?share=a8f3/': null,
        '/?share=-&share=a8f3e2b1c9d4': null,
        '/?xshare=a8f3e2b1c9d4': null,
        '/?game=share=a8f3': null,
        '/#share=a8f3e2b1c9d4': null,
        '/view/': null,
        '/view/a8f3-e2b1': null,
        '/view/a8f3e2b1c9d4/more': null,
        '/viewer/a8f3e2b1c9d4': null,
        '/x/view/a8f3e2b1c9d4': null,
    };
    for (const [address, hash] of Object.entries(expected)) {
        const href = `https://www.breakside.pro${address}`;
        const scene = { href, storage: { [guestKey]: 'light' }, prefersDark: true };
        const wanted = hash ? 'light' : 'dark';
        assert.equal(appFindsShareHashAt(href), hash, `teams/shareGuest.js at ${address}`);
        assert.equal(themeModuleResolves(scene), wanted, `utils/theme.js at ${address}`);
        assert.equal(themeOf(runBoot(scene)), wanted, `boot.js at ${address}`);
    }
});

test('boot.js and utils/theme.js resolve the same theme, whatever is stored', () => {
    const storageKey = themeConstant('STORAGE_KEY');
    const settingKey = themeConstant('SETTING_KEY');
    const guestKey = themeConstant('GUEST_KEY');
    const settingsValues = [
        undefined, '{not json', 'null', '{}',
        ...['auto', 'light', 'dark', 'sepia', 7].map(value => JSON.stringify({ [settingKey]: value })),
    ];
    const guestValues = [undefined, 'light', 'dark', 'auto', ''];
    const addresses = [
        'https://www.breakside.pro/',
        'https://www.breakside.pro/?share=a8f3e2b1c9d4',
        'https://www.breakside.pro/?game=abc&share=a8f3e2b1c9d4',
        'https://www.breakside.pro/view/a8f3e2b1c9d4',
        'https://www.breakside.pro/?shared=1',
    ];
    let compared = 0;
    for (const href of addresses) {
        for (const stored of settingsValues) {
            for (const guest of guestValues) {
                for (const prefersDark of [true, false]) {
                    const storage = {};
                    if (stored !== undefined) storage[storageKey] = stored;
                    if (guest !== undefined) storage[guestKey] = guest;
                    const scene = { href, storage, prefersDark };
                    assert.equal(themeOf(runBoot(scene)), themeModuleResolves(scene), JSON.stringify(scene));
                    compared++;
                }
            }
        }
    }
    assert.equal(compared, addresses.length * settingsValues.length * guestValues.length * 2);
});

test('a browser with no matchMedia resolves "auto" to light and does not throw', () => {
    const page = runBoot({ storage: settings('auto'), matchMedia: false });
    assert.equal(themeOf(page), 'light');
    assert.equal(page.window._darkTheme, false);
});

// ── Staging ─────────────────────────────────────────────────────────────

test('only the staging host is staging', () => {
    assert.equal(runBoot({ href: 'https://staging.breakside.pro/' }).window._isStaging, true);
    assert.deepEqual(runBoot({ href: 'https://staging.breakside.pro/' }).html.classes, ['staging']);
    for (const href of [
        'https://www.breakside.pro/',
        'https://breakside.pro/',
        'http://localhost:3000/',
        'https://staging.breakside.pro.example.com/',
        'https://notstaging.breakside.pro/',
    ]) {
        assert.equal(runBoot({ href }).window._isStaging, false, href);
        assert.deepEqual(runBoot({ href }).html.classes, [], href);
    }
});

test('staging names itself in the title and the home-screen title; production is left alone', () => {
    const staging = runBoot({ href: 'https://staging.breakside.pro/' });
    assert.equal(staging.document.title, 'Breakside STG');
    assert.equal(staging.appTitleMeta.getAttribute('content'), 'Breakside STG');

    const production = runBoot();
    assert.equal(production.document.title, 'Breakside - Ultimate Frisbee Tracker');
    assert.equal(production.appTitleMeta.getAttribute('content'), 'Breakside');
});

test('a page without the home-screen title tag does not stop the script on staging', () => {
    const page = runBoot({ href: 'https://staging.breakside.pro/', appTitle: false });
    assert.equal(page.document.title, 'Breakside STG');
    assert.ok(page.links().some(link => link.rel === 'preload'), 'the last link was still added');
});

// ── The links that differ by site or theme ──────────────────────────────

const SIZES = ['16x16', '32x32', '48x48', '96x96', '192x192', '512x512'];

function expectedLinks(iconBase, manifest, wordmark) {
    return [
        { rel: 'icon', type: 'image/x-icon', href: `${iconBase}favicon.ico` },
        ...SIZES.map(size => ({ rel: 'icon', type: 'image/png', sizes: size, href: `${iconBase}favicon-${size}.png` })),
        { rel: 'apple-touch-icon', sizes: '180x180', href: `${iconBase}favicon-192x192.png` },
        { rel: 'manifest', href: manifest },
        { rel: 'preload', as: 'image', href: wordmark },
    ];
}

test('production gets its icons, its manifest and the wordmark preload, in that order', () => {
    assert.deepEqual(
        runBoot().links(),
        expectedLinks('images/', 'manifest.json', 'images/logo.wordmark.dark.png')
    );
});

test('staging gets its own icons and its own manifest', () => {
    assert.deepEqual(
        runBoot({ href: 'https://staging.breakside.pro/' }).links(),
        expectedLinks('images/staging/', 'manifest-staging.json', 'images/logo.wordmark.dark.png')
    );
});

test('the light theme preloads the light wordmark, and only one wordmark is ever preloaded', () => {
    const light = runBoot({ storage: settings('light') }).links().filter(link => link.rel === 'preload');
    assert.deepEqual(light, [{ rel: 'preload', as: 'image', href: 'images/logo.wordmark.png' }]);
    const dark = runBoot().links().filter(link => link.rel === 'preload');
    assert.deepEqual(dark, [{ rel: 'preload', as: 'image', href: 'images/logo.wordmark.dark.png' }]);
});

test('every icon and manifest the script can name is a file in the repository', () => {
    for (const href of ['https://www.breakside.pro/', 'https://staging.breakside.pro/']) {
        for (const stored of ['light', 'dark']) {
            for (const link of runBoot({ href, storage: settings(stored) }).links()) {
                assert.ok(existsSync(join(repoRoot, link.href)), `${link.href} does not exist`);
            }
        }
    }
});

// ── What needs the <body>: the dark source of a two-tone image ──────────

const WORDMARK = { src: 'images/logo.wordmark.png', 'data-dark-src': 'images/logo.wordmark.dark.png' };

test('in the dark theme a two-tone image gets its dark variant as soon as the parser adds it', () => {
    const page = runBoot();
    assert.equal(page.observers.length, 1);
    assert.deepEqual(page.observers[0].observed, [
        { target: page.html, options: { childList: true, subtree: true } },
    ]);

    const [splash] = page.parse([WORDMARK]);
    assert.equal(splash.getAttribute('src'), 'images/logo.wordmark.dark.png');
    assert.equal(splash.getAttribute('data-light-src'), 'images/logo.wordmark.png');
});

test('an image is swapped once: later passes leave it, and its remembered light source, alone', () => {
    const page = runBoot();
    const [splash] = page.parse([WORDMARK]);
    page.parse();
    page.parse();
    page.finishParsing();
    assert.equal(splash.getAttribute('src'), 'images/logo.wordmark.dark.png');
    assert.equal(splash.getAttribute('data-light-src'), 'images/logo.wordmark.png');
});

test('images further down the page are swapped as they arrive', () => {
    const page = runBoot();
    const [splash] = page.parse([WORDMARK]);
    const [header] = page.parse([WORDMARK]);
    assert.equal(splash.getAttribute('src'), 'images/logo.wordmark.dark.png');
    assert.equal(header.getAttribute('src'), 'images/logo.wordmark.dark.png');
});

test('an image with no source yet is left for the theme module', () => {
    const page = runBoot();
    const [img] = page.parse([{ 'data-dark-src': 'images/logo.wordmark.dark.png' }]);
    assert.equal(img.getAttribute('src'), null);
    assert.equal(img.getAttribute('data-light-src'), null);
});

test('in the light theme on production nothing watches the parse at all', () => {
    const page = runBoot({ storage: settings('light') });
    assert.equal(page.observers.length, 0);
    assert.equal(page.listeners.DOMContentLoaded, undefined);
    const [splash] = page.parse([WORDMARK]);
    page.finishParsing();
    assert.equal(splash.getAttribute('src'), 'images/logo.wordmark.png');
    assert.deepEqual(page.html.classes, []);
    assert.deepEqual(page.body.classes, []);
});

test('staging is marked on <html> at once, before there is a <body> to wait for', () => {
    // The class used to go on the <body>, by an observer, once the parser
    // had made one. <html> exists when the script runs, so there is nothing
    // to wait for and no browser can paint first.
    const page = runBoot({ href: 'https://staging.breakside.pro/', storage: settings('light') });
    assert.equal(page.body, null);
    assert.deepEqual(page.html.classes, ['staging']);
    // Light theme: nothing left to do once the parser gets going.
    assert.equal(page.observers.length, 0);
    assert.equal(page.listeners.DOMContentLoaded, undefined);
    page.parse();
    page.finishParsing();
    assert.deepEqual(page.html.classes, ['staging']);
    assert.deepEqual(page.body.classes, [], 'the class is on <html>, where the stylesheets look for it');
});

test('the stylesheets look for the staging class where the script puts it', () => {
    const sheets = ['css/splash.css', 'css/shell.css', 'ui/panelSystem.css']
        .map(file => readFileSync(join(repoRoot, file), 'utf8').replace(/\/\*[\s\S]*?\*\//g, ''))
        .join('\n');
    const selectors = sheets.match(/[^{}]*\.staging\b[^{}]*(?=\{)/g) || [];
    assert.equal(selectors.length, 3, 'the splash (two rules) and the header pill');
    for (const selector of selectors) {
        assert.match(selector.trim(), /^html\.staging\s/, selector.trim());
    }
});

test('production never gets the staging class', () => {
    const page = runBoot();
    page.parse([WORDMARK]);
    page.finishParsing();
    assert.deepEqual(page.html.classes, []);
    assert.deepEqual(page.body.classes, []);
});

test('light theme on staging: the class is set, the images are left light', () => {
    const page = runBoot({ href: 'https://staging.breakside.pro/', storage: settings('light') });
    const [splash] = page.parse([WORDMARK]);
    assert.deepEqual(page.html.classes, ['staging']);
    assert.equal(splash.getAttribute('src'), 'images/logo.wordmark.png');
    assert.equal(splash.getAttribute('data-light-src'), null);
});

test('when the parse is over there is one last pass, and the watching stops', () => {
    const page = runBoot({ href: 'https://staging.breakside.pro/' });
    // The parser added this without the observer being told (it may batch).
    const img = { attributes: { ...WORDMARK },
        getAttribute: name => (name in img.attributes ? img.attributes[name] : null),
        setAttribute: (name, value) => { img.attributes[name] = value; } };
    page.images.push(img);

    assert.equal(page.observers[0].disconnected, false);
    page.finishParsing();
    assert.equal(img.attributes.src, 'images/logo.wordmark.dark.png');
    assert.equal(page.observers[0].disconnected, true);
});

test('a browser with no MutationObserver still swaps the image, when the parse is over', () => {
    const page = runBoot({ href: 'https://staging.breakside.pro/', mutationObserver: false });
    assert.equal(page.observers.length, 0);
    assert.deepEqual(page.html.classes, ['staging'], 'the class needs no observer');
    const [splash] = page.parse([WORDMARK]);
    assert.equal(splash.getAttribute('src'), 'images/logo.wordmark.png', 'nothing told the script yet');
    page.finishParsing();
    assert.equal(splash.getAttribute('src'), 'images/logo.wordmark.dark.png');
});

test('in the dark theme an image nobody has reached yet is not shown', () => {
    // The observer's callback runs before the next paint by the standard,
    // and in practice; the page does not depend on it. Until an image
    // carries data-light-src (the mark boot.js and utils/theme.js leave on
    // one they have handled), the dark theme does not show it.
    const base = readFileSync(join(repoRoot, 'css', 'base.css'), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '');
    assert.match(base,
        /\[data-theme="dark"\] img\[data-dark-src\]:not\(\[data-light-src\]\)\s*\{\s*visibility:\s*hidden;\s*\}/);
    // The stylesheet is one the app page loads.
    assert.match(readFileSync(join(repoRoot, 'index.html'), 'utf8'), /<link rel="stylesheet" href="css\/base\.css">/);
    // Both passes leave the mark, in either theme.
    const [splash] = runBoot().parse([WORDMARK]);
    assert.equal(splash.getAttribute('data-light-src'), 'images/logo.wordmark.png');
    const applyImages = THEME_SOURCE.slice(THEME_SOURCE.indexOf('function applyImages('), THEME_SOURCE.indexOf('function applyTheme('));
    assert.match(applyImages, /if \(!img\.getAttribute\('data-light-src'\)\) img\.setAttribute\('data-light-src', light\);/);
});

// ── How the file is written and loaded ──────────────────────────────────

test('the script builds its tags; it never writes markup into the page', () => {
    // The stand-in document has no write(), so a call would already have
    // thrown above. This says it in so many words.
    assert.ok(!/document\s*\.\s*write/.test(BOOT_SOURCE));
    assert.ok(!/innerHTML|insertAdjacentHTML/.test(BOOT_SOURCE));
});

test('the script takes the page only through its two parameters', () => {
    // Run with nothing else in reach: a bare `localStorage` or `location`
    // would be a ReferenceError here (and untestable in the cases above).
    assert.doesNotThrow(() => runBoot());
    const code = BOOT_SOURCE.replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '');
    for (const bare of ['localStorage', 'matchMedia', 'MutationObserver', 'URLSearchParams']) {
        const uses = code.match(new RegExp(`(^|[^.\\w])${bare}\\b`, 'g')) || [];
        assert.deepEqual(uses, [], `${bare} is used without window.`);
    }
});

test('the file is one the deploy publishes, and so one the offline shell holds', () => {
    // The service worker's precache list is built at deploy time from every
    // .js the deploy publishes (increment-version.py, which the precache
    // tests in breakside_server/ cover). A cold offline launch needs this
    // file like any module, so it must not sit behind a deploy exclude.
    assert.ok(existsSync(join(repoRoot, 'boot.js')));
    const patterns = readFileSync(join(repoRoot, 'scripts', 'deploy-excludes.txt'), 'utf8')
        .split('\n').map(line => line.trim()).filter(line => line && !line.startsWith('#'));
    assert.ok(patterns.length > 10, 'the exclude list was not read');
    const asRegExp = glob => new RegExp(`^${glob.replace(/[.+^$(){}|[\]\\]/g, '\\$&').replace(/\*/g, '.*').replace(/\?/g, '.')}$`);
    for (const file of ['boot.js', 'docs.js']) {
        const hit = patterns.filter(pattern => asRegExp(pattern).test(file));
        assert.deepEqual(hit, [], `${file} is excluded from the deploy`);
    }
    // The matcher does match what the list means it to.
    assert.ok(patterns.some(pattern => asRegExp(pattern).test('increment-version.py')));
    assert.ok(patterns.some(pattern => asRegExp(pattern).test('service-worker.js')));
});

test('index.html loads it by absolute path, after the tag it edits and before every stylesheet and script', () => {
    const html = readFileSync(join(repoRoot, 'index.html'), 'utf8');
    const tag = '<script src="/boot.js"></script>';
    const at = html.indexOf(tag);
    assert.ok(at > 0, 'index.html must load /boot.js by its absolute path');
    assert.equal(html.indexOf(tag, at + 1), -1, 'once');

    // The home-screen title tag exists before the script that edits it.
    const appTitle = html.indexOf('id="appTitle"');
    assert.ok(appTitle > 0 && appTitle < at);

    // Nothing that fetches or styles comes first.
    const before = html.slice(0, at).replace(/<!--[\s\S]*?-->/g, '');
    assert.ok(!/<link\b/.test(before), 'no <link> before boot.js');
    assert.ok(!/<script\b/.test(before), 'no other script before boot.js');
    assert.ok(html.indexOf('<body') > at, 'in the head');
});
