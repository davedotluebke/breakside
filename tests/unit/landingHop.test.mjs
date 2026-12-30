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
import { pageCode, scriptCode, scriptLines, statementLines } from './sourceText.mjs';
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

/** A script without its comment lines (./sourceText.mjs says what that leaves in). */
function code(path) {
    return scriptCode(read(path));
}

/**
 * Every script of the app's that the site serves, or every page. The
 * folders left out are those at the top of the tree; one of the same name
 * further down is read. The design mockups are served as well and are left
 * out: they are pages of their own, and no part of the app.
 */
function shipped(ending) {
    const notOurs = new Set(['node_modules', 'tests', 'mockups', 'scripts', 'breakside_server', 'breakside_vision', 'data', 'vendor', 'docs']);
    const files = [];
    (function walk(dir) {
        for (const name of readdirSync(join(repoRoot, dir))) {
            const rel = dir ? `${dir}/${name}` : name;
            if (name.startsWith('.') || notOurs.has(rel)) continue;
            if (statSync(join(repoRoot, rel)).isDirectory()) walk(rel);
            else if (name.endsWith(ending)) files.push(rel);
        }
    })('');
    return files.sort();
}
const shippedScripts = () => shipped('.js');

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

/*
 * The places, outside the helper, where a served script spells the landing
 * page's address. None of them is the app leaving for that page.
 */
const ADDRESS_SPELLED_ELSEWHERE = {
    // /join/<code> is sent on to the join page, which is another page. A
    // link from a sign-in mail is sent on to the page that finishes it,
    // another page again (that hop is held by tests/unit/mailLink.test.mjs).
    'boot.js': ["location.replace('/landing/join.html?code=' + m[1])", "var MAIL_LINK_PAGE = '/landing/confirm.html';"],
    // The same page, for the module graph.
    'utils/appAddress.js': ["export const MAIL_LINK_PAGE = '/landing/confirm.html';"],
    // And for the landing pages; with it, the pages a finished link may lead
    // on to. Whoever is sent to one of those has just signed in.
    'landing/mailLink.js': [
        "var MAIL_LINK_PAGE = '/landing/confirm.html';",
        "var OWN_PAGES = ['/', '/index.html', '/landing/', '/landing/index.html', '/landing/join.html'];",
    ],
    // Where a password-reset link comes back to: the sign-in service is told
    // it, and nobody is sent there by this line.
    'landing/landing.js': ["redirectTo: window.location.origin + '/landing/?reset=true'"],
    // A link the visitor may follow, to the install instructions.
    'main.js': ["instructionsLink.href = '/landing/#install'"],
};

/**
 * The landing page's address as text: /landing, and no more of a name after
 * it. A backslash counts as the slash a browser reads it as.
 */
const ADDRESS_TEXT = /[/\\]landing(?![\w-])/;
/**
 * The same address written without its first slash. The app runs at the
 * root, so from there it is the same page. Two shapes: the word with a
 * slash after it, wherever it stands ('landing/', ' landing/',
 * `${root}landing/`), unless it is the end of a longer name (my-landing/,
 * a.landing/); and the word where a string or a ${ } ends before it and
 * the string, a fragment or a query follows ('landing', 'landing#x',
 * `${root}landing`). A message that ends with the word is neither.
 */
const ADDRESS_TEXT_BARE = /(?<![\w$.#/\\-])landing(?=[/\\])|['"`}]landing(?=['"`#?])/;
/** The helper's own names for the address, the hop and the mark. */
const HELPER_PIECES = /\b(?:LANDING_PAGE|landingHopAddress|HOP_MARK)\b/;

/**
 * The lines of a script, other than its comment lines, that spell the
 * landing page's address or use one of the helper's names for it; the
 * places in `known` are taken out of a line before it is looked at.
 */
function addressLines(path, source, known = []) {
    const found = [];
    scriptLines(source).forEach((line, i) => {
        const rest = known.reduce((text, place) => text.split(place).join(''), line);
        if (ADDRESS_TEXT.test(rest) || ADDRESS_TEXT_BARE.test(rest) || HELPER_PIECES.test(rest)) found.push(`${path}:${i + 1}: ${line.trim()}`);
    });
    return found;
}

test('every hop the app makes to the landing page goes through the helper', () => {
    // A hop made any other way carries no mark, and the app could not tell
    // that it came back. A test cannot know where a script will send the
    // page, so this one asks for something it can see: outside the helper,
    // no served script spells the landing page's address, or uses the
    // helper's names for it, anywhere but in the places listed above. That
    // covers an address assigned to the page, to its path, opened as a
    // window, kept in a variable first, or written without its last slash,
    // or without its first in the two shapes ADDRESS_TEXT_BARE names.
    const scripts = shippedScripts();
    for (const path of ['main.js', 'teams/accountDeletion.js', 'landing/join.js', 'service-worker.js']) {
        assert.ok(scripts.includes(path), `the scan sees ${path}`);
    }
    for (const path of Object.keys(ADDRESS_SPELLED_ELSEWHERE)) {
        assert.ok(scripts.includes(path), `${path} is still a served script`);
        for (const place of ADDRESS_SPELLED_ELSEWHERE[path]) {
            assert.ok(read(path).includes(place), `${path} still has: ${place}`);
        }
    }
    const found = scripts
        .filter(path => path !== 'utils/landingHop.js')
        .flatMap(path => addressLines(path, read(path), ADDRESS_SPELLED_ELSEWHERE[path]));
    assert.deepEqual(found, [], 'the landing page\'s address, spelled outside the helper');

    // The scan sees each of these.
    for (const hop of [
        "window.location.href = '/landing/';",
        'location.replace("/landing/#x")',
        "location = '/landing/index.html'",
        "window.location.pathname = '/landing/';",
        "const whereTo = '/landing/'; window.location.href = whereTo;",
        "window.location.href = '/landing';",
        "window.location.href = 'landing/';",
        'location.assign("landing");',
        "location.href = 'landing/index.html';",
        "location.href = new URL('landing/', location.href).href;",
        'location.href = `landing#${mark}`;',
        "location.href = './landing/';",
        'location.href = `${APP_ROOT}landing/`;',
        "location.href = ' landing/';",
        "location.href = '\\\\landing\\\\';",
        "location.href = base + 'landing';",
        'location.href = `${APP_ROOT}landing`;',
        'location.href = `${APP_ROOT}landing#top`;',
        "window.open('/landing/', '_self');",
        "window.location.href = window.location.origin + '/landing/';",
        'location.href = LANDING_PAGE;',
        'location.href = landingHopAddress();',
        "location.href = '/landing/' + HOP_MARK;",
        "doSomething(); // then on to '/landing/'",
    ]) {
        assert.equal(addressLines('x.js', hop).length, 1, hop);
    }
    // Also below a line comment that holds a slash-star, where a remover of
    // comments by pattern would have taken the code for a comment.
    assert.equal(addressLines('x.js', "// same-origin /api/* and the rest\nlocation.href = '/landing/';\n/* end */").length, 1);
    // And it leaves these alone: the helper's file name, a comment line, a
    // word that only begins the same way.
    for (const fine of [
        "import { leaveForLanding } from '../utils/landingHop.js';",
        "// the visitor is sent to /landing/ from here",
        "/* '/landing/' */",
        "fetch('/landing-pages.json');",
        "fetch('landing-pages.json');",
        "el.classList.add('landingHero');",
        "const where = 'the landing page';",
        "document.querySelector('.landing');",
        "document.querySelector('#landing');",
        "fetch('my-landing/page.json');",
        "label.textContent = seconds + 's — tap on landing';",
        "label.textContent = 'Tap on landing?';",
        'leaveForLanding(window.location);',
    ]) {
        assert.deepEqual(addressLines('x.js', fine), [], fine);
    }
    // What it cannot see: an address put together at run time from pieces
    // that do not spell it (also one with a tab or a line end inside the
    // word, which a browser drops), and the links in the pages themselves
    // (index.html has three to /landing/), whether the visitor follows one
    // or a script clicks it. A link is not the app leaving; off line it
    // comes back to the app's page like any address that cannot be had,
    // and the app goes on from there. (A page that sent itself on would be
    // another way round; the test after this one holds that none does.)
    // And the price of reading whole lines: a comment at the end of a line
    // of code may not spell the address or the helper's names either, and
    // neither may a message, nor a string that is the one word "landing"
    // for some other reason.

    // These three have to make the hop, and with the helper. The call counts
    // only as a statement on a line of its own, outside any template or
    // string: the reader keeps a comment after code on a line, and one that
    // spelled the call would otherwise stand in for it, as would a line of
    // a template that read like it. (Whether the statement is reached, no
    // scan can say; for main.js the test below holds it in its place.)
    const hopStatement = /^[ \t]*leaveForLanding\(window\.location\);[ \t]*$/m;
    const statements = source => statementLines(source).join('\n');
    for (const path of ['main.js', 'teams/accountDeletion.js', 'auth/auth.js']) {
        assert.match(statements(read(path)), hopStatement, path);
    }
    assert.match(statements('if (signedOut) {\n    leaveForLanding(window.location);\n}'), hopStatement);
    assert.doesNotMatch(statements('stay(); // leaveForLanding(window.location);'), hopStatement);
    assert.doesNotMatch(statements('stay(); /* leaveForLanding(window.location); */'), hopStatement);
    assert.doesNotMatch(statements('// leaveForLanding(window.location);'), hopStatement);
    assert.doesNotMatch(statements('const how = `\n    leaveForLanding(window.location);\n    `;\nreturn how;'), hopStatement);
});

test('no page sends itself on', () => {
    // A refresh in a page's head is a hop no script makes, with no mark on
    // it, and to anywhere. No page of the site has one.
    const REFRESH = /<meta\b[^>]*\shttp-equiv\s*=\s*["']?\s*refresh/i;
    const pages = shipped('.html');
    for (const path of ['index.html', 'landing/index.html', 'landing/join.html']) {
        assert.ok(pages.includes(path), `the scan sees ${path}`);
    }
    for (const path of pages) {
        assert.doesNotMatch(pageCode(read(path)), REFRESH, path);
    }
    assert.match('<meta http-equiv="refresh" content="0; url=/landing/">', REFRESH);
    assert.match("<META CONTENT='0;URL=/landing/' HTTP-EQUIV=Refresh>", REFRESH);
    assert.doesNotMatch('<meta http-equiv="content-type" content="text/html">', REFRESH);
    assert.doesNotMatch(pageCode('<!-- <meta http-equiv="refresh" content="5"> -->'), REFRESH);
});

test('main.js reads the mark once, takes it off, and stays when it was there', () => {
    const main = code('main.js');
    // Read before anything can change the address, and taken off at once.
    assert.match(main, /const backFromLanding = cameBackFromLanding\(window\.location\);\s*if \(backFromLanding\) \{\s*history\.replaceState\(history\.state, '', addressWithoutHopMark\(window\.location\)\);/);
    // The one place the start-up leaves for the landing page.
    assert.match(main, /if \(!fromAddress\.answered && !backFromLanding\) \{[^}]*leaveForLanding\(window\.location\);\s*return;\s*\}/);
    assert.equal(main.split('leaveForLanding(window.location)').length - 1, 2, 'start-up and sign-out, and no third');
});

test('the landing page takes the same mark off its own address', () => {
    // A classic script with no imports, so it has its own copy of the mark.
    const landing = code('landing/landing.js');
    const strip = landing.match(/if \(window\.location\.hash === '([^']+)'\) \{\s*history\.replaceState\(history\.state, '', window\.location\.pathname \+ window\.location\.search\);\s*\}/);
    assert.ok(strip, 'landing/landing.js no longer takes the mark off');
    assert.equal(strip[1], HOP_MARK);
    // Before the script uses the address for anything else. (What a sign-in
    // link left in the address is read earlier still, in the page's head;
    // tests/unit/signInReturn.test.mjs has that the mark says nothing to
    // that reader.)
    const first = name => { const at = landing.indexOf(name); assert.ok(at > 0, `${name} is not in landing/landing.js`); return at; };
    assert.ok(landing.indexOf(strip[0]) < first('window.BREAKSIDE_MAIL_LINK'));
    assert.ok(landing.indexOf(strip[0]) < first('window.BREAKSIDE_SIGNIN_RETURN'));
    assert.equal(landing.match(/window\.location\.hash/g).length, 1, 'landing/landing.js reads the fragment itself for the mark and nothing else');
});
