/*
 * Links from sign-in mails: getting one to the page that finishes it, what
 * that page reads from the address, and the mails themselves.
 *
 * A mail that asks its reader to confirm something carries a link to this
 * site with a one-time token in the fragment (…#token_hash=<hash>&type=<kind>).
 * The link comes back to whichever page asked for the mail, and every such
 * page sends it on to /landing/confirm.html, where it is used only when its
 * reader presses a button. ARCHITECTURE.md § Sign-in mail links has the path;
 * landing/confirm.js says why the button.
 *
 * Three scripts hold the rule that sends a link on, because three kinds of
 * page can receive one and none can share a file with another: /boot.js (the
 * app's page, before anything loads), utils/appAddress.js (the app's module
 * graph, which it also stops) and landing/mailLink.js (the landing pages).
 * Each is run here AS SHIPPED over one list of addresses, so they cannot
 * drift. The browser side (the press, the requests, the forms) is
 * tests/scenarios/38-mail-links.spec.ts.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { runBoot, repoRoot } from './bootPage.mjs';
import { pageCode, scriptCode } from './sourceText.mjs';
import { MAIL_LINK_PAGE, carriesMailLink, appAddressFor, leaveUnlessAtAppAddress } from '../../utils/appAddress.js';

const read = path => readFileSync(join(repoRoot, path), 'utf8');
const MAIL_LINK_SOURCE = read('landing/mailLink.js');

const SITE = 'https://www.breakside.pro';
/** A token hash as the sign-in service makes one: 56 hexadecimal digits. */
const TOKEN = '3f9a1c0b7e2d4a6895c1f0e3b2a7d4c6918e5f0a3b7c2d1e4f6a8b90';
assert.equal(TOKEN.length, 56);

/** A stand-in for window.location at an address. */
function locationAt(href) {
    const url = new URL(href);
    const location = {
        pathname: url.pathname,
        search: url.search,
        hash: url.hash,
        origin: url.origin,
        replacedWith: null,
        reloaded: false,
        replace(to) { location.replacedWith = to; },
        reload() { location.reloaded = true; },
    };
    return location;
}

/**
 * Run landing/mailLink.js, as shipped, on a page opened at `href`. Hands
 * back where the script sent the page (or null), what it set the address to
 * without leaving (or null), and what it left on window for the page.
 */
function runMailLink(href) {
    const location = locationAt(href);
    const page = { addressSetTo: null, location, listeners: {} };
    const window = {
        location,
        history: {
            state: null,
            replaceState(state, title, to) { page.addressSetTo = to; },
        },
        URL,
        URLSearchParams,
        addEventListener(type, listener) {
            (page.listeners[type] = page.listeners[type] || []).push(listener);
        },
    };
    new Function('window', MAIL_LINK_SOURCE)(window);
    page.replacedWith = location.replacedWith;
    page.mailLink = window.BREAKSIDE_MAIL_LINK;
    /**
     * The address bar is given another fragment for the page it shows: the
     * browser loads nothing and raises one event. Hands back where the
     * script sent the page then, or null.
     */
    page.changeFragment = (hash) => {
        location.hash = hash;
        location.replacedWith = null;
        (page.listeners.hashchange || []).forEach(listener => listener());
        return location.replacedWith;
    };
    return page;
}

/** The same for the app's page, run by boot.js. */
function changeBootFragment(page, hash) {
    page.window.location.hash = hash;
    page.replacedWith = null;
    (page.windowListeners.hashchange || []).forEach(listener => listener());
    return page.replacedWith;
}

/** Where the module half of the app's guard sends a page, or null. */
function byModule(href) {
    const location = locationAt(href);
    leaveUnlessAtAppAddress(location);
    return location.replacedWith;
}

const FRAGMENT = `#token_hash=${TOKEN}&type=signup`;
const hop = (next, fragment = FRAGMENT) => `${MAIL_LINK_PAGE}?next=${encodeURIComponent(next)}${fragment}`;

// ── Getting there ───────────────────────────────────────────────────────

test('the confirm page is one page, and all three scripts name it', () => {
    assert.equal(MAIL_LINK_PAGE, '/landing/confirm.html');
    assert.ok(read('landing/confirm.html').length > 0, 'the page exists');
    for (const path of ['boot.js', 'landing/mailLink.js']) {
        assert.match(scriptCode(read(path)), /var MAIL_LINK_PAGE = '\/landing\/confirm\.html';/, path);
    }
});

// Addresses a link can come back to, and the path and query each is known
// by afterwards. Whatever the path, the answer is the same from all three.
const LINKS = [
    // The app: a sign-up or a reset asked for there, or a mail sent from the
    // sign-in service's own dashboard, which knows only the site's root.
    ['/', '/'],
    ['/index.html', '/index.html'],
    ['/?api=http://localhost:8005', '/?api=http://localhost:8005'],
    // The landing page's reset form, and an invite's join page.
    ['/landing/?reset=true', '/landing/?reset=true'],
    ['/landing/', '/landing/'],
    ['/landing/join.html?code=ABCD1234', '/landing/join.html?code=ABCD1234'],
    // Paths no mail is asked from. The link still goes to the confirm page,
    // which does not take such a path as a place to go afterwards (below).
    ['/x', '/x'],
    ['/join/ABCD1234', '/join/ABCD1234'],
    ['/view/a8f3e2b1c9d4', '/view/a8f3e2b1c9d4'],
    ['/app/', '/app/'],
];

test('a link from a sign-in mail is sent on to the confirm page, the same way by all three scripts', () => {
    for (const [address, next] of LINKS) {
        for (const site of [SITE, 'https://staging.breakside.pro', 'http://localhost:3000']) {
            const href = `${site}${address}${FRAGMENT}`;
            const expected = hop(next);
            assert.equal(runBoot({ href }).replacedWith, expected, `boot.js at ${href}`);
            assert.equal(byModule(href), expected, `utils/appAddress.js at ${href}`);
            const page = runMailLink(href);
            assert.equal(page.replacedWith, expected, `landing/mailLink.js at ${href}`);
            assert.equal(page.mailLink.leaving, true, href);
            // On its way: nothing was read here, and the address was not touched.
            assert.equal(page.mailLink.take(), null, href);
            assert.equal(page.addressSetTo, null, href);
        }
    }
});

test('the fragment goes along as it is, whatever order it is in', () => {
    for (const fragment of [
        `#token_hash=${TOKEN}&type=recovery`,
        `#type=recovery&token_hash=${TOKEN}`,
        `#token_hash=${TOKEN}`,
        `#token_hash=${TOKEN}&amp;type=signup`,
        `#x=1&token_hash=${TOKEN}&type=email_change&y=2`,
    ]) {
        const href = `${SITE}/${fragment}`;
        const expected = hop('/', fragment);
        assert.equal(runBoot({ href }).replacedWith, expected, fragment);
        assert.equal(byModule(href), expected, fragment);
        assert.equal(runMailLink(`${SITE}/landing/${fragment}`).replacedWith, hop('/landing/', fragment), fragment);
    }
});

test('nothing else is taken for a link from a sign-in mail', () => {
    for (const rest of [
        '',
        '#',
        // The older kind of link, as it comes back from the sign-in service,
        // and its failure. The pages handle these themselves, as before.
        '#access_token=abc&refresh_token=def&type=recovery',
        '#access_token=abc&refresh_token=def&type=signup',
        '#error=access_denied&error_code=otp_expired&error_description=Email+link+is+invalid+or+has+expired',
        '#from-app',
        '#install',
        // A token in the query is not the link these pages are sent.
        `?token_hash=${TOKEN}&type=signup`,
        // The name must be whole.
        `#my_token_hash=${TOKEN}&type=signup`,
        `#xtoken_hash=${TOKEN}`,
        '#token_hash',
        `#type=signup&nottoken_hash=${TOKEN}`,
    ]) {
        assert.equal(carriesMailLink(new URL(`${SITE}/${rest}`).hash), false, rest || '(nothing)');
        // At its own address the app stays.
        assert.equal(runBoot({ href: `${SITE}/${rest}` }).replacedWith, null, `boot.js: ${rest}`);
        assert.equal(byModule(`${SITE}/${rest}`), null, `utils/appAddress.js: ${rest}`);
        // And so does a landing page.
        const page = runMailLink(`${SITE}/landing/${rest}`);
        assert.equal(page.replacedWith, null, `landing/mailLink.js: ${rest}`);
        assert.equal(page.mailLink.leaving, false, rest);
        assert.equal(page.addressSetTo, null, rest);
    }
});

test('the hop names the confirm page on this site and nothing else, whatever the address was', () => {
    for (const address of ['//example.org/', '//example.org/?x=1', '/%2F%2Fexample.org', '/x?//example.org', '/\\example.org']) {
        const href = `${SITE}${address}${FRAGMENT}`;
        for (const to of [runBoot({ href }).replacedWith, byModule(href), runMailLink(href).replacedWith]) {
            assert.ok(to.startsWith(`${MAIL_LINK_PAGE}?next=`), `${href} -> ${to}`);
            const url = new URL(to, SITE);
            assert.equal(url.origin, SITE, href);
            assert.equal(url.pathname, MAIL_LINK_PAGE, href);
            assert.equal(url.hash, FRAGMENT, href);
        }
    }
});

test('the app\'s page, answering in place of the confirm page, goes to the root with nothing', () => {
    // The static origin answers a file it does not have with the app's page.
    // Sending the link on from there would come straight back, without end;
    // and carrying it to the root would start the round again from there.
    for (const rest of ['', FRAGMENT, `?next=%2F${FRAGMENT}`, '?next=%2Flanding%2Fjoin.html%3Fcode%3DABCD1234#x']) {
        const href = `${SITE}${MAIL_LINK_PAGE}${rest}`;
        assert.equal(runBoot({ href }).replacedWith, '/', `boot.js at ${href}`);
        assert.equal(byModule(href), '/', `utils/appAddress.js at ${href}`);
        assert.equal(appAddressFor(locationAt(href)), '/', href);
    }
    // And the root, reached that way, stays.
    assert.equal(runBoot({ href: `${SITE}/` }).replacedWith, null);
    assert.equal(byModule(`${SITE}/`), null);
});

test('a link pasted into a tab that already shows its page is sent on as on arrival', () => {
    // A reader whose mail program switched the link off copies the address
    // written out under it. Pasted into the tab they asked for the mail
    // from, it differs from that tab's address by its fragment only, and a
    // change of fragment loads nothing.
    for (const [address, next] of [['/', '/'], ['/?api=http://localhost:8005', '/?api=http://localhost:8005']]) {
        const page = runBoot({ href: `${SITE}${address}` });
        assert.equal(page.replacedWith, null, address);
        assert.equal(changeBootFragment(page, FRAGMENT), hop(next), `boot.js at ${address}`);
    }
    for (const [address, next] of [
        ['/landing/', '/landing/'],
        ['/landing/?reset=true', '/landing/?reset=true'],
        ['/landing/join.html?code=ABCD1234', '/landing/join.html?code=ABCD1234'],
    ]) {
        const page = runMailLink(`${SITE}${address}`);
        assert.equal(page.replacedWith, null, address);
        assert.equal(page.changeFragment(FRAGMENT), hop(next), `landing/mailLink.js at ${address}`);
        assert.equal(page.location.reloaded, false, address);
    }

    // Any other change of fragment is left alone.
    for (const fragment of ['', '#install', '#from-app', '#access_token=abc&refresh_token=def&type=recovery', `#my_token_hash=${TOKEN}`]) {
        assert.equal(changeBootFragment(runBoot({ href: `${SITE}/` }), fragment), null, `boot.js: ${fragment}`);
        const page = runMailLink(`${SITE}/landing/`);
        assert.equal(page.changeFragment(fragment), null, `landing/mailLink.js: ${fragment}`);
        assert.equal(page.location.reloaded, false, fragment);
    }

    // On the confirm page itself the page is loaded afresh, so the link is
    // read and taken off the address the one way it ever is.
    const confirm = runMailLink(`${SITE}${MAIL_LINK_PAGE}`);
    assert.equal(confirm.changeFragment(FRAGMENT), null);
    assert.equal(confirm.location.reloaded, true);
    const idle = runMailLink(`${SITE}${MAIL_LINK_PAGE}`);
    assert.equal(idle.changeFragment('#x'), null);
    assert.equal(idle.location.reloaded, false);

    // And the app's page, answering in place of the confirm page, does not
    // start the round again.
    const stray = runBoot({ href: `${SITE}${MAIL_LINK_PAGE}` });
    assert.equal(stray.replacedWith, '/');
    assert.equal(changeBootFragment(stray, FRAGMENT), null);
});

test('at the root the app leaves only for a link; the module stops the app either way it leaves', async () => {
    // The throw is what keeps the app's own start-up from sending the page
    // somewhere else (a visitor who is not signed in goes to the landing
    // page) while the browser is on its way to the confirm page.
    const { pathToFileURL } = await import('node:url');
    const location = locationAt(`${SITE}/${FRAGMENT}`);
    globalThis.window = { location };
    let thrown = null;
    try {
        await import(`${pathToFileURL(join(repoRoot, 'utils', 'appAddress.js')).href}?mail-link`);
    } catch (error) {
        thrown = error;
    } finally {
        delete globalThis.window;
    }
    assert.equal(location.replacedWith, hop('/'));
    assert.ok(thrown instanceof Error, 'the module must throw');
});

// ── On the confirm page ─────────────────────────────────────────────────

const KINDS = ['signup', 'recovery', 'invite', 'magiclink', 'email', 'email_change'];

test('on the confirm page the link is read, handed over once, and taken off the address', () => {
    for (const type of KINDS) {
        const page = runMailLink(`${SITE}${hop('/', `#token_hash=${TOKEN}&type=${type}`)}`);
        assert.equal(page.replacedWith, null, 'the page stays');
        assert.equal(page.mailLink.leaving, false);
        // Off the address: the bare path, with no query and no fragment.
        assert.equal(page.addressSetTo, MAIL_LINK_PAGE, type);
        assert.deepEqual(page.mailLink.take(), { tokenHash: TOKEN, type }, type);
        assert.equal(page.mailLink.take(), null, 'once');
        assert.equal(page.mailLink.take(), null);
        // Nothing left on the object the page can reach.
        assert.ok(!JSON.stringify(page.mailLink).includes(TOKEN));
    }
});

test('a link is read in either order, with the service\'s prefix, and from an address copied with its markup', () => {
    const cases = [
        [`#type=recovery&token_hash=${TOKEN}`, { tokenHash: TOKEN, type: 'recovery' }],
        [`#token_hash=pkce_${TOKEN}&type=signup`, { tokenHash: `pkce_${TOKEN}`, type: 'signup' }],
        // A mail program that hands the address over with "&amp;" still in it.
        [`#token_hash=${TOKEN}&amp;type=recovery`, { tokenHash: TOKEN, type: 'recovery' }],
        [`#token_hash=${TOKEN}&type=signup&extra=1`, { tokenHash: TOKEN, type: 'signup' }],
    ];
    for (const [fragment, expected] of cases) {
        const page = runMailLink(`${SITE}${MAIL_LINK_PAGE}?next=%2F${fragment}`);
        assert.deepEqual(page.mailLink.take(), expected, fragment);
        assert.equal(page.addressSetTo, MAIL_LINK_PAGE, fragment);
    }
});

test('a link that is not whole is not read, and is still taken off the address', () => {
    for (const fragment of [
        `#token_hash=${TOKEN}`,                          // no kind
        `#token_hash=${TOKEN}&type=`,
        `#token_hash=${TOKEN}&type=sms`,                 // a kind this page does not finish
        `#token_hash=${TOKEN}&type=phone_change`,
        `#token_hash=${TOKEN}&type=SIGNUP`,
        '#token_hash=&type=signup',
        '#token_hash=abc&type=signup',                   // too short to be one
        `#token_hash=${'a'.repeat(300)}&type=signup`,    // too long
        `#token_hash=${TOKEN.slice(0, 30)}%3Cscript%3E&type=signup`,
        `#token_hash=${TOKEN.slice(0, 30)}%20${TOKEN.slice(30)}&type=signup`,
        `#token_hash=${TOKEN.slice(0, 30)}/../${TOKEN.slice(30)}&type=signup`,
        '#type=signup',
        '#access_token=abc&type=recovery',
    ]) {
        const page = runMailLink(`${SITE}${MAIL_LINK_PAGE}${fragment}`);
        assert.equal(page.mailLink.take(), null, fragment);
        assert.equal(page.addressSetTo, MAIL_LINK_PAGE, fragment);
        assert.equal(page.replacedWith, null, fragment);
    }
    // A token in the query is not read either, and does not stay there.
    const inQuery = runMailLink(`${SITE}${MAIL_LINK_PAGE}?token_hash=${TOKEN}&type=signup`);
    assert.equal(inQuery.mailLink.take(), null);
    assert.equal(inQuery.addressSetTo, MAIL_LINK_PAGE);
    // The bare page: nothing to read, nothing to take off.
    const bare = runMailLink(`${SITE}${MAIL_LINK_PAGE}`);
    assert.equal(bare.mailLink.take(), null);
    assert.equal(bare.addressSetTo, null);
    assert.equal(bare.mailLink.next, '/');
});

test('where to go afterwards is one of this site\'s own pages, or the app', () => {
    const nextFor = (next, site = SITE) =>
        runMailLink(`${site}${MAIL_LINK_PAGE}?next=${encodeURIComponent(next)}${FRAGMENT}`).mailLink.next;

    // The pages a mail can have been asked from, with their query.
    for (const own of [
        '/',
        '/index.html',
        '/?api=http://localhost:8005',
        '/landing/',
        '/landing/index.html',
        '/landing/?reset=true',
        '/landing/join.html?code=ABCD1234',
        '/landing/join.html?code=ABCD1234&api=http%3A%2F%2Flocalhost%3A8005',
    ]) {
        assert.equal(nextFor(own), own, own);
    }
    // The same page named in full is still that page; a fragment is dropped.
    assert.equal(nextFor(`${SITE}/landing/join.html?code=ABCD1234`), '/landing/join.html?code=ABCD1234');
    assert.equal(nextFor('/landing/join.html?code=ABCD1234#x'), '/landing/join.html?code=ABCD1234');
    assert.equal(nextFor('landing/'), '/landing/');

    // Anything else is the app.
    for (const other of [
        '',
        'https://example.org/',
        'https://example.org/landing/',
        '//example.org/',
        '//example.org/landing/',
        '/\\example.org',
        '\\\\example.org',
        'https:example.org',
        'javascript:alert(1)',
        'data:text/html,x',
        `${SITE}.example.org/landing/`,
        `https://www.breakside.pro@example.org/landing/`,
        'http://www.breakside.pro/landing/',          // another scheme is another origin
        'https://staging.breakside.pro/landing/',      // so is another copy of the site
        '/landing/confirm.html',                       // not back to this page
        '/landing/confirm.html?next=%2F',
        '/docs.html',
        '/privacy.html',
        '/x',
        '/join/ABCD1234',
        '/view/a8f3e2b1c9d4',
        '/landing/../x',
        '/landing//',
        '//landing/',
        '/LANDING/',
        '/landing/join.html/',
        '/landing/hero-carousel.js',
        'http://[',                                    // not an address at all
    ]) {
        assert.equal(nextFor(other), '/', other || '(empty)');
    }
    // No ?next= at all.
    assert.equal(runMailLink(`${SITE}${MAIL_LINK_PAGE}${FRAGMENT}`).mailLink.next, '/');

    // Whatever was asked for, the answer is a path on the page's own site.
    for (const site of [SITE, 'https://staging.breakside.pro', 'http://localhost:3000']) {
        for (const asked of ['/landing/join.html?code=ABCD1234', '//example.org/', 'https://example.org/x', `${site}/landing/`]) {
            const next = nextFor(asked, site);
            assert.match(next, /^\/(?!\/)/, `${site}: ${asked} -> ${next}`);
            assert.equal(new URL(next, site).origin, site, `${site}: ${asked}`);
        }
    }
});

// ── Where the scripts sit ───────────────────────────────────────────────

/** The scripts a page loads, in order. */
function scriptsOf(page) {
    return [...pageCode(read(page)).matchAll(/<script\b[^>]*\bsrc="([^"]+)"[^>]*>/g)].map(m => m[1]);
}

test('every landing page loads the mail-link script first, before the sign-in library', () => {
    for (const page of ['landing/index.html', 'landing/join.html', 'landing/confirm.html']) {
        const scripts = scriptsOf(page);
        assert.equal(scripts[0], '/landing/mailLink.js', `${page}: the first script`);
        assert.equal(scripts.filter(src => src.endsWith('mailLink.js')).length, 1, page);
        assert.ok(scripts.indexOf('/vendor/supabase-js.min.js') > 0, `${page} loads the sign-in library after it`);
        // In the head, so it has run before anything of the page is shown.
        const head = pageCode(read(page)).split('</head>')[0];
        assert.ok(head.includes('<script src="/landing/mailLink.js"></script>'), `${page}: in the head`);
    }
    // The app's page has the rule in /boot.js and loads no other script for it.
    assert.ok(!scriptsOf('index.html').some(src => src.includes('mailLink')));
});

test('the confirm page loads its own script last, after the client and the sign-in check', () => {
    assert.deepEqual(scriptsOf('landing/confirm.html'), [
        '/landing/mailLink.js',
        '/vendor/supabase-js.min.js',
        '/landing/supabaseInit.js',
        '/landing/captcha.js',
        '/landing/confirm.js',
    ]);
});

test('the landing and join pages start nothing while the browser is on its way', () => {
    const landing = scriptCode(read('landing/landing.js'));
    assert.match(landing, /const leavingForMailLink = !!\(window\.BREAKSIDE_MAIL_LINK && window\.BREAKSIDE_MAIL_LINK\.leaving\);/);
    // A link of the new kind for a reset also says type=recovery; it must
    // not be taken for the older kind, whose form this page has.
    assert.match(landing, /const signInReturn = \(!leavingForMailLink && window\.BREAKSIDE_SIGNIN_RETURN\)\s*\? window\.BREAKSIDE_SIGNIN_RETURN\.atLoad\s*: null;/);
    assert.match(landing, /async function initializeAuth\(\) \{\s*if \(leavingForMailLink\) return;/);
    const joinPage = scriptCode(read('landing/join.js'));
    assert.match(joinPage, /async function initialize\(\) \{\s*if \(window\.BREAKSIDE_MAIL_LINK && window\.BREAKSIDE_MAIL_LINK\.leaving\) return;/);
});

test('a mail is asked to come back to an address without a fragment', () => {
    // The mail writes the link's token into the fragment, after the address
    // it was given. An address with a fragment of its own would push the
    // token out of the place it is read from.
    const joinPage = scriptCode(read('landing/join.js'));
    assert.match(joinPage, /emailRedirectTo: window\.location\.origin \+ window\.location\.pathname \+ window\.location\.search,/);
    assert.ok(!/emailRedirectTo: window\.location\.href/.test(joinPage));
    // The app says where its sign-up mail comes back to, as its reset does.
    const auth = scriptCode(read('auth/auth.js'));
    assert.match(auth, /emailRedirectTo: `\$\{window\.location\.origin\}\/`,/);
    assert.match(auth, /redirectTo: `\$\{window\.location\.origin\}\/`,/);
});

// ── The confirm page's script ───────────────────────────────────────────

const CONFIRM = scriptCode(read('landing/confirm.js'));
const MAIL_LINK = scriptCode(MAIL_LINK_SOURCE);

test('the two scripts know the same kinds of link', () => {
    const listed = MAIL_LINK.match(/var KINDS = \[([^\]]*)\];/);
    assert.ok(listed, 'landing/mailLink.js no longer lists the kinds');
    assert.deepEqual(listed[1].split(',').map(s => s.trim().replace(/'/g, '')), KINDS);
    const words = CONFIRM.match(/const KINDS = \{([\s\S]*?)\n    \};/);
    assert.ok(words, 'landing/confirm.js no longer has the words for each kind');
    assert.deepEqual([...words[1].matchAll(/^        (\w+): \{$/gm)].map(m => m[1]), KINDS);
});

test('the token goes to the verify call and nowhere else', () => {
    // One call, with the token and its kind and nothing beside them: the
    // sign-in service refuses a request that names more.
    assert.equal(CONFIRM.split('verifyOtp(').length - 1, 1);
    assert.ok(CONFIRM.includes('auth.verifyOtp({ token_hash: link.tokenHash, type: link.type })'));
    // That line is the one place the token is read from the link.
    assert.equal(CONFIRM.split('tokenHash').length - 1, 1);
    // It is used when the button is pressed, and by nothing else.
    assert.equal(CONFIRM.split('finishLink').length - 1, 2, 'defined once, named once');
    assert.ok(CONFIRM.includes("el('confirmBtn').addEventListener('click', finishLink);"));
    // Neither script writes anything to the console, to storage that
    // outlives the page, or into markup.
    for (const [path, code] of [['landing/confirm.js', CONFIRM], ['landing/mailLink.js', MAIL_LINK]]) {
        assert.ok(!/\bconsole\s*\./.test(code), `${path} writes to the console`);
        assert.ok(!/\blocalStorage\b/.test(code), `${path} uses localStorage`);
        assert.ok(!/\bcookie\b/.test(code), `${path} touches cookies`);
        assert.ok(!/innerHTML|outerHTML|insertAdjacentHTML|document\.write/.test(code), `${path} writes markup`);
        assert.ok(!/\bfetch\s*\(|XMLHttpRequest|sendBeacon|WebSocket/.test(code), `${path} makes a request of its own`);
    }
    // The one thing kept for the next page is the mark below, and it is not the token.
    assert.equal(CONFIRM.split('sessionStorage').length - 1, 1);
    assert.ok(CONFIRM.includes("window.sessionStorage.setItem(JUST_SIGNED_IN_KEY, 'true');"));
    assert.ok(!/sessionStorage/.test(MAIL_LINK));
    // mailLink.js gives the token to one caller and keeps no copy.
    assert.match(MAIL_LINK, /take: function \(\) \{\s*var taken = link;\s*link = null;\s*return taken;\s*\}/);
});

test('the mark the confirm page leaves for the app is the one the app reads', () => {
    const key = CONFIRM.match(/const JUST_SIGNED_IN_KEY = '([^']+)';/);
    assert.ok(key, 'landing/confirm.js no longer names the mark');
    const main = scriptCode(read('main.js'));
    assert.ok(main.includes(`sessionStorage.getItem('${key[1]}')`), 'main.js reads it');
    assert.ok(main.includes(`sessionStorage.removeItem('${key[1]}')`), 'and takes it off');
});

// ── The mails ───────────────────────────────────────────────────────────

const TEMPLATES_DOC = read('docs/sign-in-mail-templates.md');

/** The templates in the doc: name, subject, body, in order. */
function templates() {
    const found = [];
    const sections = TEMPLATES_DOC.split(/^### /m).slice(1);
    for (const section of sections) {
        const title = section.split('\n')[0].trim();
        const subject = section.match(/Subject:\n\n```text\n([\s\S]*?)\n```/);
        const body = section.match(/Body:\n\n```html\n([\s\S]*?)\n```/);
        if (!subject || !body) continue;
        found.push({ title, name: title.replace(/^\d+\.\s*/, ''), subject: subject[1], body: body[1] });
    }
    return found;
}

// Supabase's six, by the names it gives them, and the kind of link each
// one's token is made for (the sign-in service refuses a token sent as
// another kind). The last has a code and no link.
const TEMPLATE_KINDS = {
    'Confirm sign up': 'signup',
    'Reset password': 'recovery',
    'Invite user': 'invite',
    'Magic link or OTP': 'magiclink',
    'Change email address': 'email_change',
    'Reauthentication': null,
};

test('the doc has a subject and a body for each of the six templates', () => {
    assert.deepEqual(templates().map(t => t.name).sort(), Object.keys(TEMPLATE_KINDS).sort());
    for (const t of templates()) {
        assert.match(t.title, /^\d\. /, t.title);
    }
});

test('every subject says Breakside, in characters that arrive as written', () => {
    for (const t of templates()) {
        assert.ok(t.subject.includes('Breakside'), `${t.name}: ${t.subject}`);
        assert.ok(!t.subject.includes('\n'), `${t.name}: one line`);
        // The subject is escaped as text: these would arrive as character codes.
        assert.doesNotMatch(t.subject, /['"&<>+]/, `${t.name}: ${t.subject}`);
        assert.ok(!t.subject.includes('{{'), `${t.name}: nothing is filled in`);
    }
});

test('every body is plain: no image, nothing loaded, no address but the one the service fills in', () => {
    for (const t of templates()) {
        assert.doesNotMatch(t.body, /<img\b|<picture\b|<svg\b|<video\b|<iframe\b|<object\b|<link\b|<style\b|<script\b|\bbackground\b/i, t.name);
        assert.doesNotMatch(t.body, /\bsrc\s*=|\bstyle\s*=|\bon[a-z]+\s*=/i, t.name);
        // No address written out: the only one is built from the service's values.
        assert.doesNotMatch(t.body, /https?:\/\/|www\.|\.supabase\./i, t.name);
        // Not the link through the sign-in service's own address.
        assert.ok(!t.body.includes('ConfirmationURL'), t.name);
        // Only values the service gives this template.
        const actions = [...t.body.matchAll(/\{\{\s*([^}]*?)\s*\}\}/g)].map(m => m[1]);
        const allowed = t.name === 'Reauthentication' ? ['.Token']
            : t.name === 'Change email address' ? ['.RedirectTo', '.TokenHash', '.Email', '.NewEmail']
            : ['.RedirectTo', '.TokenHash'];
        for (const action of actions) assert.ok(allowed.includes(action), `${t.name}: {{ ${action} }}`);
        // Says what it is for, in a few sentences, and that it can be ignored.
        assert.ok(t.body.includes('Breakside'), t.name);
        assert.match(t.body, /you can ignore this mail/, t.name);
        assert.match(t.body, /works once/, t.name);
    }
});

test('each link points at the page that asked, carries its kind, and is written out below as text', () => {
    for (const t of templates()) {
        const kind = TEMPLATE_KINDS[t.name];
        const links = [...t.body.matchAll(/<a\b[^>]*>/g)].map(m => m[0]);
        if (kind === null) {
            assert.deepEqual(links, [], `${t.name} has a code and no link`);
            assert.ok(t.body.includes('{{ .Token }}'), t.name);
            assert.ok(!t.body.includes('TokenHash'), t.name);
            continue;
        }
        assert.ok(KINDS.includes(kind), `${t.name}: the confirm page finishes ${kind}`);
        const address = `{{ .RedirectTo }}#token_hash={{ .TokenHash }}&amp;type=${kind}`;
        assert.deepEqual(links, [`<a href="${address}">`], t.name);
        // The same address as text, on a line of its own, after the link.
        const written = `<p>${address}</p>`;
        assert.ok(t.body.includes(written), `${t.name}: the address written out`);
        assert.ok(t.body.indexOf(written) > t.body.indexOf('<a href='), `${t.name}: below the link`);
        assert.equal(t.body.split(address).length - 1, 2, `${t.name}: once as a link, once as text`);
        // What the reader's browser is given, once the markup is read, is a link the confirm page reads.
        const fragment = address.split('#')[1].replace(/&amp;/g, '&').replace('{{ .TokenHash }}', TOKEN);
        const page = runMailLink(`${SITE}${MAIL_LINK_PAGE}#${fragment}`);
        assert.deepEqual(page.mailLink.take(), { tokenHash: TOKEN, type: kind }, t.name);
        // And one every page it can land on sends there.
        assert.equal(carriesMailLink(`#${fragment}`), true, t.name);
    }
});

test('the doc says which templates the app can cause to be sent, and the code agrees', () => {
    // Two calls make the sign-in service send a mail: a sign-up (and the
    // confirm page's "send it again") and a reset. Nothing asks for a magic
    // link, an invitation, a change of address or a reauthentication code.
    const callers = {
        signUp: ['auth/auth.js', 'landing/landing.js', 'landing/join.js'],
        resetPasswordForEmail: ['auth/auth.js', 'landing/landing.js', 'landing/confirm.js'],
        resend: ['landing/confirm.js'],
    };
    for (const [call, files] of Object.entries(callers)) {
        for (const file of files) {
            assert.match(scriptCode(read(file)), new RegExp(`\\.${call}\\(`), `${file} calls ${call}`);
        }
    }
    for (const file of ['auth/auth.js', 'auth/loginScreen.js', 'landing/landing.js', 'landing/join.js', 'landing/confirm.js', 'teams/accountPassword.js']) {
        const code = scriptCode(read(file));
        assert.doesNotMatch(code, /signInWithOtp|inviteUserByEmail|\.reauthenticate\(|generateLink/, file);
        // No call changes an account's address: updateUser is given a password only.
        for (const m of code.matchAll(/updateUser\(\{([^}]*)\}\)/g)) {
            assert.match(m[1].trim(), /^password(: \w+)?$/, `${file}: updateUser({${m[1]}})`);
        }
    }
    assert.match(TEMPLATES_DOC, /Breakside itself can cause only the first two to be sent\./);
});
