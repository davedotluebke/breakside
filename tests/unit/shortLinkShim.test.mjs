/*
 * Pins the short-link shim, the first thing boot.js does when index.html
 * loads it — the client half of BOTH short links:
 *
 *   /join/<code>  → /landing/join.html?code=<code>        (added 2026-07-22, 32a51ed)
 *   /view/<hash>  → left alone: the app opens it as a guest session
 *                   (teams/shareGuest.js; until 2026-09 → /viewer/?share=)
 *
 * Why a test at all: on www/staging neither path exists as a route. The S3
 * website config's ErrorDocument serves the PWA's index.html instead, and
 * this shim is what turns that 404-with-app-body into the right page. It
 * runs before the app boots, has no module to import, and can't be reached
 * from the e2e suite's happy paths — so it is exactly the kind of code that
 * silently rots. The server-side halves are pinned separately
 * (test_invite_redeem.py::TestJoinShortLink, test_shares.py::TestViewShortLink).
 *
 * boot.js is RUN AS SHIPPED against a stand-in page (./bootPage.mjs) rather
 * than duplicated here, so this test exercises the shipped code, not a copy
 * of it. Until 2026-12 the shim was an inline script in index.html; it moved
 * to a file so the page can run under a content security policy with no
 * inline script, which is also why index.html must name that file by its
 * absolute path (boot.test.mjs pins that): under /view/ or /join/ a relative
 * one would never load, and the shim with it.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { runBoot } from './bootPage.mjs';

/**
 * Run the real boot script at a URL, returning the location it redirected to
 * (or null when it left the page alone so the app boots normally).
 */
function resolve(href) {
    return runBoot({ href }).replacedWith;
}

// ── /view/<hash>?game=<id> — an event share pointing into one game ──────

test('a share link into one of an event\'s games keeps the game through the bounce', () => {
    assert.equal(
        resolve('https://www.breakside.pro/view/a8f3e2b1c9d4?game=2026-07-01_Riverside_vs_Storm_ab12'),
        '/?game=2026-07-01_Riverside_vs_Storm_ab12&share=a8f3e2b1c9d4'
    );
});

// ── /join/<code> — the 2026-07-22 invite-URL fix ────────────────────────

test('invite short link bounces to the canonical join page (same origin)', () => {
    assert.equal(
        resolve('https://www.breakside.pro/join/ABC12'),
        '/landing/join.html?code=ABC12'
    );
    // Staging behaves identically — its bucket gained the SPA ErrorDocument
    // fallback in the same era.
    assert.equal(
        resolve('https://staging.breakside.pro/join/ABC12'),
        '/landing/join.html?code=ABC12'
    );
});

test('invite codes keep their case (redemption is case-insensitive server-side)', () => {
    assert.equal(resolve('https://www.breakside.pro/join/abc12'),
        '/landing/join.html?code=abc12');
});

// ── /view/<hash> — share links ──────────────────────────────────────────

test('share link boots the app from the root with the hash as ?share=', () => {
    // Since 2026-09 the app renders share links itself (teams/shareGuest.js,
    // checked before auth) — but index.html's asset URLs are relative, so it
    // must boot from `/`, not from under /view/. Same origin, every origin.
    for (const host of [
        'www.breakside.pro', 'breakside.pro', 'staging.breakside.pro',
        'www.breakside.us', 'breakside.us', 'luebke.us', 'localhost:3019',
    ]) {
        assert.equal(
            resolve(`https://${host}/view/a8f3e2b1c9d4`),
            '/?share=a8f3e2b1c9d4',
            `wrong redirect for ${host}`
        );
    }
});

test('share link redirect keeps the rest of the query (a dev ?api= override)', () => {
    const to = resolve('http://localhost:3019/view/a8f3e2b1c9d4?api=http://localhost:8005');
    assert.ok(to && to.startsWith('/?'), to);
    const q = new URLSearchParams(to.slice(2));
    assert.equal(q.get('share'), 'a8f3e2b1c9d4');
    assert.equal(q.get('api'), 'http://localhost:8005');
});

// ── everything else must boot the app untouched ─────────────────────────

test('non-short-link paths are left alone', () => {
    for (const path of ['/', '/app/', '/index.html', '/view/', '/join/', '/viewer/']) {
        assert.equal(resolve(`https://www.breakside.pro${path}`), null,
            `${path} should not redirect`);
    }
});

test('malformed codes/hashes do not redirect', () => {
    // Non-alphanumerics and extra segments fall through to the app rather
    // than building a bogus destination URL.
    for (const path of [
        '/view/bad$hash', '/join/bad$code',
        '/view/abc/extra', '/join/abc/extra',
        '/view/viewer.js', '/join/join.js',
    ]) {
        assert.equal(resolve(`https://www.breakside.pro${path}`), null,
            `${path} should not redirect`);
    }
});

test('a trailing slash is tolerated on both links', () => {
    assert.equal(resolve('https://www.breakside.pro/view/a8f3e2b1c9d4/'),
        '/?share=a8f3e2b1c9d4');
    assert.equal(resolve('https://www.breakside.pro/join/ABC12/'),
        '/landing/join.html?code=ABC12');
});
