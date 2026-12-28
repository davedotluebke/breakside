/*
 * The app runs at one address: utils/appAddress.js, and its quick half in
 * /boot.js.
 *
 * A page opened anywhere but at the root of the site is sent there, and no
 * module of the app is evaluated first. Why that matters is in the header of
 * utils/appAddress.js; the browser side (a site that answers an unknown path
 * with the app's page and without the policy header) is
 * tests/scenarios/35-content-security-policy.spec.ts.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { runBoot, repoRoot } from './bootPage.mjs';
import { isAppAddress, appAddressFor, leaveUnlessAtAppAddress } from '../../utils/appAddress.js';

const MODULE_PATH = join(repoRoot, 'utils', 'appAddress.js');
const MODULE_SOURCE = readFileSync(MODULE_PATH, 'utf8');
const MAIN_SOURCE = readFileSync(join(repoRoot, 'main.js'), 'utf8');

/** A stand-in for window.location at an address. */
function locationAt(href) {
    const url = new URL(href);
    const location = {
        pathname: url.pathname,
        search: url.search,
        hash: url.hash,
        replacedWith: null,
        replace(to) { location.replacedWith = to; },
    };
    return location;
}

// Paths the static origin answers with the app's page though they are not
// the app's address. One segment each, so main.js (named relatively in
// index.html) still resolves to the real file and the module graph loads.
const ONE_SEGMENT = ['/x', '/app', '/view', '/join', '/index.htm', '/INDEX.HTML', '/index.html.bak', '/no-such-page'];

test('the app\'s address is the root of the site, and nothing else', () => {
    assert.equal(isAppAddress('/'), true);
    assert.equal(isAppAddress('/index.html'), true);
    for (const path of [...ONE_SEGMENT, '', '//', '/index.html/', '/app/', '/landing/', '/view/a8f3e2b1c9d4']) {
        assert.equal(isAppAddress(path), false, path);
    }
});

test('a page elsewhere belongs at the root, with its query and its fragment', () => {
    assert.equal(appAddressFor(locationAt('https://www.breakside.pro/x')), '/');
    assert.equal(appAddressFor(locationAt('https://www.breakside.pro/x?share=a8f3e2b1c9d4')), '/?share=a8f3e2b1c9d4');
    assert.equal(appAddressFor(locationAt('https://www.breakside.pro/x#access_token=abc')), '/#access_token=abc');
    assert.equal(appAddressFor(locationAt('https://www.breakside.pro/x?a=1&b=2#c')), '/?a=1&b=2#c');
    // Nothing of the path survives, so the result cannot name another host.
    for (const href of [
        'https://www.breakside.pro//example.org/',
        'https://www.breakside.pro//example.org/?x=1',
        'https://www.breakside.pro/x?//example.org',
        'https://www.breakside.pro/x#//example.org',
    ]) {
        assert.match(appAddressFor(locationAt(href)), /^\/(\?|#|$)/, href);
    }
});

test('at its own address the page stays; anywhere else it leaves', () => {
    for (const href of ['https://www.breakside.pro/', 'https://www.breakside.pro/index.html?testMode=true#x']) {
        const location = locationAt(href);
        assert.equal(leaveUnlessAtAppAddress(location), false, href);
        assert.equal(location.replacedWith, null, href);
    }
    const elsewhere = locationAt('https://www.breakside.pro/x?share=a8f3e2b1c9d4#top');
    assert.equal(leaveUnlessAtAppAddress(elsewhere), true);
    assert.equal(elsewhere.replacedWith, '/?share=a8f3e2b1c9d4#top');
});

// ── The module as the browser loads it ──────────────────────────────────

let loads = 0;
/** Evaluate the module afresh with `location` as the page's address. */
async function loadAt(href) {
    const location = locationAt(href);
    globalThis.window = { location };
    try {
        await import(`${pathToFileURL(MODULE_PATH).href}?load=${++loads}`);
        return { location, thrown: null };
    } catch (error) {
        return { location, thrown: error };
    } finally {
        delete globalThis.window;
    }
}

test('loaded at the app\'s address, the module does nothing', async () => {
    for (const href of ['https://www.breakside.pro/', 'http://localhost:3000/index.html?testMode=true']) {
        const { location, thrown } = await loadAt(href);
        assert.equal(thrown, null, href);
        assert.equal(location.replacedWith, null, href);
    }
});

test('loaded anywhere else, the module sends the page to the root and throws', async () => {
    for (const path of ONE_SEGMENT) {
        const { location, thrown } = await loadAt(`https://www.breakside.pro${path}?share=a8f3e2b1c9d4#top`);
        assert.equal(location.replacedWith, '/?share=a8f3e2b1c9d4#top', path);
        // The throw is the point: it is what keeps every module after this
        // one from being evaluated.
        assert.ok(thrown instanceof Error, `${path}: the module must throw`);
        assert.match(thrown.message, /runs only at the root of its site/);
    }
});

// ── Where it sits ───────────────────────────────────────────────────────

test('it is the first module main.js imports', () => {
    const code = MAIN_SOURCE.replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '');
    const imports = code.match(/^\s*import\b[^;]*;/gm) || [];
    assert.ok(imports.length > 100, 'main.js imports the whole app');
    assert.equal(imports[0].trim(), "import './utils/appAddress.js';");
    // Nothing runs before the imports of a module but the imports themselves;
    // and index.html has one module script, main.js.
    const html = readFileSync(join(repoRoot, 'index.html'), 'utf8').replace(/<!--[\s\S]*?-->/g, '');
    const modules = html.match(/<script\b[^>]*type="module"[^>]*>/g) || [];
    assert.deepEqual(modules, ['<script type="module" src="main.js">']);
    assert.ok(!/rel="modulepreload"/.test(html), 'a preloaded module is not evaluated, but keep the page simple');
});

test('it imports nothing, so nothing of the app can run before it', () => {
    const code = MODULE_SOURCE.replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '');
    assert.ok(!/\bimport\b/.test(code), 'no static or dynamic import in utils/appAddress.js');
    assert.ok(!/\bawait\b/.test(code), 'and no top-level await: the check must be over before the next module starts');
});

test('the check is the last thing in the file, and it throws', () => {
    const code = MODULE_SOURCE.replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '').trim();
    assert.match(code, /if \(typeof window !== 'undefined' && window\.location && leaveUnlessAtAppAddress\(window\.location\)\) \{\s*throw new Error\([^)]*\);\s*\}$/);
});

// ── In step with /boot.js ───────────────────────────────────────────────

test('boot.js and the module send a page to the same place', () => {
    // Wherever both can run. At a short link (/view/<hash>, /join/<code>)
    // only boot.js does: main.js is named relatively and is not a file
    // under those paths, so the module graph never loads there.
    for (const path of ONE_SEGMENT) {
        for (const rest of ['', '?share=a8f3e2b1c9d4', '#access_token=abc', '?testMode=true&api=http://localhost:8005#x']) {
            const href = `https://www.breakside.pro${path}${rest}`;
            const location = locationAt(href);
            leaveUnlessAtAppAddress(location);
            assert.equal(runBoot({ href }).replacedWith, location.replacedWith, href);
            assert.ok(location.replacedWith, href);
        }
    }
    for (const href of ['https://www.breakside.pro/', 'https://www.breakside.pro/index.html', 'https://www.breakside.pro/?share=a8f3e2b1c9d4']) {
        const location = locationAt(href);
        assert.equal(leaveUnlessAtAppAddress(location), false, href);
        assert.equal(runBoot({ href }).replacedWith, null, href);
    }
});

test('index.html loads these four scripts and no other', () => {
    // The module graph starts with the address check (above). A classic
    // script does not go through it: it runs at whatever address the page
    // was opened at. So the page has the start-up script, which does its own
    // check first, the two vendored libraries, and nothing else outside the
    // module graph; a new script is a module imported by main.js.
    const html = readFileSync(join(repoRoot, 'index.html'), 'utf8').replace(/<!--[\s\S]*?-->/g, '');
    assert.deepEqual(html.match(/<script\b[^>]*>/g), [
        '<script src="/boot.js">',
        '<script src="vendor/supabase-js.min.js">',
        '<script src="vendor/xlsx.mini.min.js">',
        '<script type="module" src="main.js">',
    ]);
});

test('index.html names main.js relatively, which is why a short link never reaches the module', () => {
    // If main.js were ever named by its absolute path, the module would run
    // at /view/<hash> and its bounce to / would override boot.js's bounce to
    // /?share=<hash>. This is the fact the comment above leans on.
    const html = readFileSync(join(repoRoot, 'index.html'), 'utf8');
    assert.ok(html.includes('<script type="module" src="main.js">'));
    assert.ok(!html.includes('src="/main.js"'));
});
