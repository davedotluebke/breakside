/*
 * The hop from the app to the landing page (utils/landingHop.js), and the
 * rule that a hop which comes straight back is not made again.
 *
 * The app sends a visitor who is not signed in to the landing page. When
 * that page cannot be had, the app's own page answers in its place and goes
 * back to the app's address; the mark on the address is how the app then
 * knows to stay. The header of utils/landingHop.js has the whole of it; the
 * browser side (the real service worker, the network taken away) is
 * tests/scenarios/35-content-security-policy.spec.ts.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { runBoot, repoRoot } from './bootPage.mjs';
import { leaveUnlessAtAppAddress } from '../../utils/appAddress.js';
import {
    LANDING_PAGE, HOP_MARK, landingHopAddress, leaveForLanding, cameBackFromLanding, addressWithoutHopMark,
} from '../../utils/landingHop.js';

const read = path => readFileSync(join(repoRoot, path), 'utf8');

/** A stand-in for window.location at an address. */
function locationAt(href) {
    const url = new URL(href);
    const location = {
        pathname: url.pathname,
        search: url.search,
        hash: url.hash,
        href,
        replacedWith: null,
        replace(to) { location.replacedWith = to; },
    };
    return location;
}

/** Source with whole-line and block comments taken out. */
function code(path) {
    return read(path).replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '');
}

/** Every script of ours that the site serves. */
function shippedScripts() {
    const files = [];
    (function walk(dir) {
        for (const name of readdirSync(join(repoRoot, dir))) {
            const rel = dir ? `${dir}/${name}` : name;
            if (/^(node_modules|tests|mockups|scripts|breakside_server|breakside_vision|data|vendor|docs|\..*)$/.test(name)) continue;
            if (statSync(join(repoRoot, rel)).isDirectory()) walk(rel);
            else if (name.endsWith('.js')) files.push(rel);
        }
    })('');
    return files.sort();
}

test('the hop goes to the landing page, marked in the fragment', () => {
    assert.equal(LANDING_PAGE, '/landing/');
    assert.match(HOP_MARK, /^#[a-z-]+$/);
    assert.equal(landingHopAddress(), LANDING_PAGE + HOP_MARK);

    const location = locationAt('https://www.breakside.pro/');
    leaveForLanding(location);
    assert.equal(location.href, '/landing/' + HOP_MARK);
    // A fragment, and nothing else: no query for a server or a cache to key on.
    assert.equal(new URL(location.href, 'https://www.breakside.pro').search, '');
    assert.equal(new URL(location.href, 'https://www.breakside.pro').pathname, '/landing/');
});

test('only the mark itself says that the page came back', () => {
    assert.equal(cameBackFromLanding(locationAt('https://www.breakside.pro/' + HOP_MARK)), true);
    assert.equal(cameBackFromLanding(locationAt('https://www.breakside.pro/?open=mail&team=Team-A-1a2b' + HOP_MARK)), true);
    for (const rest of [
        '', '#', HOP_MARK + '2', HOP_MARK.toUpperCase(), '#x' + HOP_MARK.slice(1),
        '#access_token=abc&refresh_token=def', '#error_description=Email+link+is+invalid+or+has+expired',
        '?from-app', '?x=' + encodeURIComponent(HOP_MARK),
    ]) {
        assert.equal(cameBackFromLanding(locationAt('https://www.breakside.pro/' + rest)), false, rest || '(nothing)');
    }
});

test('the mark is not one of the things a sign-in link carries', () => {
    // main.js tells a sign-in link coming back by these words in the
    // fragment; the mark must never read as one.
    for (const word of ['access_token', 'refresh_token', 'error_description', 'type=recovery']) {
        assert.ok(!HOP_MARK.includes(word), word);
    }
});

test('the way back to the app\'s address keeps the mark, by either half of the guard', () => {
    // The landing page could not be had and the app's page answered in its
    // place, at the landing page's address. Both /boot.js and the first
    // module send that page to the root; what arrives there must still
    // carry the mark.
    for (const query of ['', '?api=http://localhost:8005']) {
        const href = `https://www.breakside.pro${LANDING_PAGE}${query}${HOP_MARK}`;
        const byBoot = runBoot({ href }).replacedWith;
        const location = locationAt(href);
        leaveUnlessAtAppAddress(location);
        assert.equal(byBoot, '/' + query + HOP_MARK, href);
        assert.equal(location.replacedWith, byBoot, href);
        assert.equal(cameBackFromLanding(locationAt('https://www.breakside.pro' + byBoot)), true, href);
    }
});

test('taking the mark off keeps the path and the query', () => {
    assert.equal(addressWithoutHopMark(locationAt('https://www.breakside.pro/' + HOP_MARK)), '/');
    assert.equal(addressWithoutHopMark(locationAt('https://www.breakside.pro/index.html' + HOP_MARK)), '/index.html');
    assert.equal(
        addressWithoutHopMark(locationAt('https://www.breakside.pro/?open=mail&team=Team-A-1a2b' + HOP_MARK)),
        '/?open=mail&team=Team-A-1a2b');
});

test('every hop the app makes to the landing page goes through the helper', () => {
    // A hop made any other way carries no mark, and the app could not tell
    // that it came back.
    const direct = /(?:location(?:\.href)?\s*=|location\.(?:assign|replace)\()\s*['"`]\/landing\/(?:index\.html)?['"`#?]/;
    const scripts = shippedScripts();
    assert.ok(scripts.includes('main.js') && scripts.includes('teams/accountDeletion.js'), 'the scan sees the app');
    for (const path of scripts) {
        if (path === 'utils/landingHop.js') continue;
        assert.ok(!direct.test(code(path)), `${path} goes to the landing page without the helper`);
    }
    // And the scan can see one: the helper itself is such a hop, spelled out.
    assert.ok(direct.test("window.location.href = '/landing/';"));
    assert.ok(direct.test('location.replace("/landing/#x")'));
    assert.ok(direct.test("location = '/landing/index.html'"));
    // That scan reads an address written out where the page is sent. A hop
    // put together from the helper's own pieces would get past it, so those
    // stay in the helper: no other script names the address or its constant.
    const pieces = /\b(?:LANDING_PAGE|landingHopAddress|HOP_MARK)\b/;
    for (const path of scripts) {
        if (path === 'utils/landingHop.js') continue;
        assert.ok(!pieces.test(code(path)), `${path} takes the landing page's address from the helper`);
    }
    assert.ok(pieces.test('location.href = LANDING_PAGE;'));
    // What neither sees: an address assembled out of parts at run time, and
    // the links a visitor follows (index.html has three to /landing/). A
    // link is not the app leaving; off line it comes back to the app's page
    // like any address that cannot be had, and the app goes on from there.

    for (const path of ['main.js', 'teams/accountDeletion.js', 'auth/auth.js']) {
        assert.match(code(path), /leaveForLanding\(window\.location\)/, path);
    }
});

test('main.js reads the mark once, takes it off, and stays when it was there', () => {
    const main = code('main.js');
    // Read before anything can change the address, and taken off at once.
    assert.match(main, /const backFromLanding = cameBackFromLanding\(window\.location\);\s*if \(backFromLanding\) \{\s*history\.replaceState\(history\.state, '', addressWithoutHopMark\(window\.location\)\);/);
    // The one place the start-up leaves for the landing page.
    assert.match(main, /if \(!hasAuthCallback && !backFromLanding\) \{[^}]*leaveForLanding\(window\.location\);\s*return;\s*\}/);
    assert.equal(main.split('leaveForLanding(window.location)').length - 1, 2, 'start-up and sign-out, and no third');
});

test('the landing page takes the same mark off its own address', () => {
    // A classic script with no imports, so it has its own copy of the mark.
    const landing = code('landing/landing.js');
    const strip = landing.match(/if \(window\.location\.hash === '([^']+)'\) \{\s*history\.replaceState\(history\.state, '', window\.location\.pathname \+ window\.location\.search\);\s*\}/);
    assert.ok(strip, 'landing/landing.js no longer takes the mark off');
    assert.equal(strip[1], HOP_MARK);
    // Before the page reads its address for anything else.
    assert.ok(landing.indexOf(strip[0]) < landing.indexOf('window.location.hash.slice(1)'));
    assert.ok(landing.indexOf(strip[0]) < landing.indexOf('type=recovery'));
});
