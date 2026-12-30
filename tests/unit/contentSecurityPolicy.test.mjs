/*
 * The content security policy, held against the code it has to fit.
 *
 * The policy lives in scripts/cloudfront-csp-function.js, a CloudFront
 * Function that is published by hand and is in no deploy. The app and the
 * policy can therefore drift apart silently, and the failure is of the worst
 * kind: nothing errors in development (a local server sends no policy), and
 * on the live site a feature just stops, for everyone, with a line in the
 * console. These tests are the tripwire. They fail when:
 *
 *   - a page of the site grows an inline script or an inline event handler,
 *     or generated markup grows one (the policy allows neither);
 *   - a page loads a script, stylesheet, image, clip, frame or manifest from
 *     an address the policy does not allow for that kind of thing;
 *   - a script writes out an outside address that nobody has said the use
 *     of, or one whose stated use the policy does not allow (host AND path);
 *   - the list of outside hosts under any directive changes at all: each
 *     list is written out below, so widening one is a change to this file;
 *   - a script makes an object address, a worker or a socket in a place
 *     nobody has looked at;
 *   - the function itself would not run, or the two copies of the policy
 *     disagree.
 *
 * What they cannot see: an address put together from parts at run time,
 * a constant reused for another purpose than the one stated here, and what
 * the vendored scripts or an outside script do once loaded. They read
 * source text; they do not follow a value to where it is used. What a real
 * browser refuses under the policy is
 * tests/scenarios/35-content-security-policy.spec.ts, for the flows it
 * drives. Background: ARCHITECTURE.md § Content security policy.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join, relative } from 'node:path';
import { pageCode, scriptCode, stylesheetCode } from './sourceText.mjs';

const repoRoot = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
const read = path => readFileSync(join(repoRoot, path), 'utf8');

const FUNCTION_PATH = 'scripts/cloudfront-csp-function.js';
const FUNCTION_SOURCE = read(FUNCTION_PATH);

/** Evaluate the function file and hand back what it defines. */
function loadFunction(source = FUNCTION_SOURCE) {
    return new Function(`${source}\nreturn { handler: handler, POLICY: POLICY, ENFORCE_ON: ENFORCE_ON };`)();
}

const { POLICY } = loadFunction();

/** "a b; c d" -> Map { a: ['b'], c: ['d'] } */
function parsePolicy(text) {
    const directives = new Map();
    for (const part of text.split(';')) {
        const words = part.trim().split(/\s+/).filter(Boolean);
        if (!words.length) continue;
        assert.ok(!directives.has(words[0]), `directive ${words[0]} appears twice`);
        directives.set(words[0], words.slice(1));
    }
    return directives;
}

const policy = parsePolicy(POLICY);

const DEFAULT_PORT = { 'http:': '80', 'https:': '443', 'ws:': '80', 'wss:': '443' };

/**
 * Does one source expression of a policy allow this address?
 * The subset of the matching rules this policy uses: 'self' (handled by the
 * caller), scheme sources (data:), and host sources with an optional path,
 * where a path ending in "/" allows everything under it and any other path
 * allows only itself.
 */
function sourceAllows(source, url) {
    if (/^[a-z][a-z0-9+.-]*:$/.test(source)) return url.protocol === source;
    const m = source.match(/^([a-z][a-z0-9+.-]*):\/\/([^/:]+)(?::(\d+|\*))?(\/.*)?$/);
    if (!m) return false;
    const [, scheme, host, port, path] = m;
    if (url.protocol !== `${scheme}:`) return false;
    if (host.startsWith('*.')) {
        if (!url.hostname.endsWith(host.slice(1))) return false;
    } else if (url.hostname !== host) {
        return false;
    }
    const urlPort = url.port || DEFAULT_PORT[url.protocol];
    if (port !== '*' && (port || DEFAULT_PORT[url.protocol]) !== urlPort) return false;
    if (!path) return true;
    return path.endsWith('/') ? url.pathname.startsWith(path) : url.pathname === path;
}

/** Is this outside address allowed by the named directive? */
function allowed(directive, address) {
    const url = new URL(address);
    const sources = policy.get(directive) || policy.get('default-src') || [];
    return sources.some(source => sourceAllows(source, url));
}

function assertAllowed(directive, address, why) {
    assert.ok(
        allowed(directive, address),
        `${address} is not allowed by ${directive} (${(policy.get(directive) || []).join(' ')}). ${why} `
        + `Add it to ${FUNCTION_PATH} in the same change, and say in the hand-over that the function needs publishing.`
    );
}

/** The value of `const NAME = '...'` in a source file. */
function constant(path, name) {
    const m = read(path).match(new RegExp(`\\b(?:const|var|let)\\s+${name}\\s*=\\s*'([^']*)'`));
    assert.ok(m, `${path} no longer declares ${name} as a plain string; update this test to find it`);
    return m[1];
}

// ── The policy itself ───────────────────────────────────────────────────

test('the policy parses, and says each thing once', () => {
    assert.ok(policy.size >= 10);
    for (const [name, sources] of policy) {
        assert.ok(/^[a-z-]+$/.test(name), name);
        assert.ok(sources.length > 0, `${name} has no value`);
    }
    // One line, plain characters: it travels as an HTTP header.
    assert.ok(/^[\x20-\x7e]+$/.test(POLICY));
    assert.ok(POLICY.length < 2000, 'a header this long is worth a second look');
});

test('script may come only from named places: nothing inline, nothing evaluated, no open-ended source', () => {
    for (const name of ['script-src', 'default-src']) {
        const sources = policy.get(name);
        for (const banned of ["'unsafe-inline'", "'unsafe-eval'", "'unsafe-hashes'", "'wasm-unsafe-eval'", 'data:', 'blob:', 'http:', 'https:', '*']) {
            assert.ok(!sources.includes(banned), `${name} must not contain ${banned}`);
        }
    }
    // These fall back to script-src only while they are not set apart.
    assert.ok(!policy.has('script-src-elem') && !policy.has('script-src-attr'));
});

test('no directive that names hosts uses a wildcard host or a bare scheme', () => {
    for (const name of ['script-src', 'frame-src', 'connect-src', 'style-src', 'font-src', 'worker-src', 'manifest-src', 'default-src']) {
        for (const source of policy.get(name)) {
            assert.ok(!source.includes('*'), `${name}: ${source}`);
            assert.ok(!/^(https?|wss?):$/.test(source), `${name}: ${source}`);
        }
    }
});

test('the fixed protections are in place', () => {
    assert.deepEqual(policy.get('default-src'), ["'self'"]);
    assert.deepEqual(policy.get('object-src'), ["'none'"]);
    assert.deepEqual(policy.get('base-uri'), ["'self'"]);
    assert.deepEqual(policy.get('form-action'), ["'self'"]);
    assert.deepEqual(policy.get('frame-ancestors'), ["'none'"]);
    assert.deepEqual(policy.get('worker-src'), ["'self'"]);
    assert.deepEqual(policy.get('manifest-src'), ["'self'"]);
    // Team icons are inline data: images (utils/escapeHtml.js safeIconUrl).
    assert.deepEqual(policy.get('img-src'), ["'self'", 'data:']);
});

test('the outside hosts under each directive, written out', () => {
    // Written out on purpose. A host added to one of these lists, or a path
    // widened, has to show here as a change somebody chose to make: the
    // scans further down read what the code names and cannot tell a use the
    // policy allows from one that merely names a host it knows.
    const api = constant('auth/config.js', 'BREAKSIDE_API_BASE_URL');
    const signIn = constant('auth/config.js', 'BREAKSIDE_SUPABASE_URL');
    assert.deepEqual(policy.get('script-src'), [
        "'self'",
        'https://challenges.cloudflare.com',        // the sign-in check's script
        'https://accounts.google.com/gsi/client',   // Google's sign-in script, that one file
    ]);
    assert.deepEqual(policy.get('frame-src'), [
        'https://challenges.cloudflare.com',        // the sign-in check's widget
        'https://accounts.google.com/gsi/',         // Google's sign-in script's own frames
    ]);
    assert.deepEqual(policy.get('connect-src'), [
        "'self'",
        api,                                        // the API
        signIn,                                     // the sign-in service
        'wss://api.openai.com',                     // the narration socket
        'https://sheets.googleapis.com',            // the Sheets export
        'https://accounts.google.com/gsi/',         // Google's sign-in script's own calls
    ]);
    assert.deepEqual(policy.get('style-src'), [
        "'self'",
        "'unsafe-inline'",                          // style attributes in generated markup
        'https://fonts.googleapis.com',             // the landing, join, docs and privacy pages
        'https://accounts.google.com/gsi/style',    // Google's sign-in script's stylesheet
    ]);
    assert.deepEqual(policy.get('font-src'), ["'self'", 'https://fonts.gstatic.com']);
    assert.deepEqual(policy.get('media-src'), ["'self'"]);
    // And there is no directive this file does not know.
    assert.deepEqual([...policy.keys()].sort(), [
        'base-uri', 'connect-src', 'default-src', 'font-src', 'form-action', 'frame-ancestors', 'frame-src',
        'img-src', 'manifest-src', 'media-src', 'object-src', 'script-src', 'style-src', 'worker-src',
    ]);
});

// ── The policy against the hosts the code uses ──────────────────────────

test('the sign-in check: its script and its frame are allowed', () => {
    const app = constant('auth/captcha.js', 'SCRIPT_URL');
    const landing = constant('landing/captcha.js', 'SCRIPT_URL');
    assert.equal(landing, app);
    assertAllowed('script-src', app, 'auth/captcha.js loads the challenge script from there.');
    // The widget is an <iframe> from the same host (Cloudflare's documented
    // requirement: the host in script-src and in frame-src).
    assertAllowed('frame-src', new URL('/cdn-cgi/challenge-platform/', app).href, 'The challenge widget is a frame from that host.');
});

test('the Sheets export: Google\'s sign-in script, its frames and style, and the Sheets API are allowed', () => {
    const gis = constant('utils/sheetsExport.js', 'GIS_SRC');
    assertAllowed('script-src', gis, 'utils/sheetsExport.js loads Google\'s sign-in script from there.');
    // Google's documented list for that script: its parent address in
    // connect-src and frame-src, and its stylesheet in style-src.
    const parent = new URL('./', gis).href;
    assert.equal(parent, 'https://accounts.google.com/gsi/');
    assertAllowed('connect-src', `${parent}status`, 'Google\'s sign-in script calls its own endpoints there.');
    assertAllowed('frame-src', `${parent}iframe/select`, 'Google\'s sign-in script frames its own pages there.');
    assertAllowed('style-src', `${parent}style`, 'Google\'s sign-in script loads its stylesheet from there.');

    const sheets = constant('utils/sheetsExport.js', 'SHEETS_API');
    assertAllowed('connect-src', sheets, 'utils/sheetsExport.js writes the spreadsheet there.');
    assertAllowed('connect-src', `${sheets}/abc123:batchUpdate`, 'utils/sheetsExport.js formats the spreadsheet there.');
});

test('the API, the sign-in service and the narration socket are allowed as connections', () => {
    const api = constant('auth/config.js', 'BREAKSIDE_API_BASE_URL');
    assertAllowed('connect-src', `${api}/api/games`, 'Every API request goes there.');

    const supabase = constant('auth/config.js', 'BREAKSIDE_SUPABASE_URL');
    assert.equal(constant('landing/supabaseInit.js', 'SUPABASE_URL'), supabase);
    assertAllowed('connect-src', `${supabase}/auth/v1/token?grant_type=password`, 'Sign-in goes there.');

    const socket = constant('narration/realtimeSession.js', 'OPENAI_REALTIME_URL');
    assert.ok(socket.startsWith('wss://'));
    assertAllowed('connect-src', `${socket}?intent=transcription`, 'Voice narration opens its socket there.');
});

// ── The pages ───────────────────────────────────────────────────────────

// Every HTML page the deploy publishes as part of the site. The mockups
// under mockups/ are design prototypes, not part of it, and are not held to
// this (they would not work under the policy).
const PAGES = ['index.html', 'docs.html', 'privacy.html', '404.html', 'landing/index.html', 'landing/join.html', 'landing/confirm.html'];

test('the list of pages above is every page of the site', () => {
    const found = [];
    (function walk(dir) {
        for (const name of readdirSync(join(repoRoot, dir))) {
            const rel = dir ? `${dir}/${name}` : name;
            // The folders at the top of the tree that are not the site.
            if (name.startsWith('.') || ['node_modules', 'tests', 'mockups', 'scripts', 'breakside_server', 'data', 'vendor'].includes(rel)) continue;
            if (statSync(join(repoRoot, rel)).isDirectory()) walk(rel);
            else if (name.endsWith('.html')) found.push(rel);
        }
    })('');
    assert.deepEqual(found.sort(), [...PAGES].sort());
});

/** A page's markup with its comments taken out, as a browser takes them (./sourceText.mjs). */
const markup = page => pageCode(read(page));

for (const page of PAGES) {
    test(`${page} has no inline script, no inline handler and no javascript: link`, () => {
        const html = markup(page);
        for (const tag of html.match(/<script\b[^>]*>/gi) || []) {
            // \s, not \b: data-src="..." is not a source.
            assert.ok(/\ssrc\s*=/.test(tag), `inline script block in ${page}: ${tag}. Put it in a file.`);
        }
        const handlers = html.match(/<[^>]*\son[a-z]+\s*=[^>]*>/gi) || [];
        assert.deepEqual(handlers.map(tag => tag.slice(0, 80)), [],
            `inline event handler in ${page}. Use a listener, or data-app-action (utils/actions.js).`);
        assert.ok(!/javascript\s*:/i.test(html), `javascript: address in ${page}`);
        assert.ok(!/<meta[^>]+http-equiv\s*=\s*["']?content-security-policy/i.test(html),
            `${page} sets a policy of its own; the one policy is ${FUNCTION_PATH}`);
        assert.ok(!/<base\b/i.test(html), `${page} sets a <base>`);
    });

    test(`${page} loads nothing from a host the policy does not allow for that kind of thing`, () => {
        const html = markup(page);
        const outside = value => /^(https?:)?\/\//i.test(value);
        const absolute = value => (value.startsWith('//') ? `https:${value}` : value);
        const check = (pattern, directive, what) => {
            for (const m of html.matchAll(pattern)) {
                const value = m[1].replace(/&amp;/g, '&');
                if (outside(value)) assertAllowed(directive, absolute(value), `${page} loads ${what} from there.`);
            }
        };
        check(/<script\b[^>]*?\bsrc\s*=\s*["']([^"']+)["']/gi, 'script-src', 'a script');
        check(/<link\b(?=[^>]*\brel\s*=\s*["']?stylesheet)[^>]*?\bhref\s*=\s*["']([^"']+)["']/gi, 'style-src', 'a stylesheet');
        check(/<img\b[^>]*?\bsrc\s*=\s*["']([^"']+)["']/gi, 'img-src', 'an image');
        check(/<(?:video|audio|source)\b[^>]*?\bsrc\s*=\s*["']([^"']+)["']/gi, 'media-src', 'a clip');
        check(/<i?frame\b[^>]*?\bsrc\s*=\s*["']([^"']+)["']/gi, 'frame-src', 'a frame');
        check(/<link\b(?=[^>]*\brel\s*=\s*["']?manifest)[^>]*?\bhref\s*=\s*["']([^"']+)["']/gi, 'manifest-src', 'a manifest');
        check(/<form\b[^>]*?\baction\s*=\s*["']([^"']+)["']/gi, 'form-action', 'a form target');
        // A stylesheet from Google Fonts pulls its font files from gstatic.
        if (/fonts\.googleapis\.com/.test(html)) {
            assertAllowed('font-src', 'https://fonts.gstatic.com/s/spacegrotesk/v16/font.woff2', `${page} uses Google Fonts.`);
        }
    });
}

// ── Shipped code ────────────────────────────────────────────────────────

const NOT_SHIPPED = new Set(['node_modules', 'tests', 'mockups', 'scripts', 'breakside_server', 'breakside_vision', 'data', 'vendor', 'docs']);

/** Every file of ours that the site serves and that can hold markup or an address. */
function shippedFiles() {
    const files = [];
    (function walk(dir) {
        for (const name of readdirSync(join(repoRoot, dir))) {
            const rel = dir ? `${dir}/${name}` : name;
            // Not deployed, not ours (vendor/), or not part of the site
            // (mockups/): the folders of these names at the top of the tree.
            if (name.startsWith('.') || NOT_SHIPPED.has(rel)) continue;
            if (statSync(join(repoRoot, rel)).isDirectory()) walk(rel);
            else if (/\.(js|html|css)$/.test(name)) files.push(rel);
        }
    })('');
    return files.sort();
}

/**
 * Source with its comments taken out, by the reader for its kind
 * (./sourceText.mjs says what each leaves in, and why).
 */
function code(path) {
    const text = read(path);
    if (path.endsWith('.html')) return pageCode(text);
    if (path.endsWith('.js')) return scriptCode(text);
    return stylesheetCode(text);
}

test('the scan below sees the app (so an empty result means something)', () => {
    const files = shippedFiles();
    for (const expected of ['main.js', 'boot.js', 'docs.js', 'service-worker.js', 'index.html', 'auth/auth.js',
        'landing/landing.js', 'utils/sheetsExport.js', 'narration/realtimeSession.js', 'css/base.css']) {
        assert.ok(files.includes(expected), `${expected} is not in the scan`);
    }
    assert.ok(files.length > 100);
});

test('no shipped script builds markup with an inline event handler or a javascript: address', () => {
    const offenders = [];
    for (const path of shippedFiles().filter(file => file.endsWith('.js'))) {
        code(path).split('\n').forEach((line, index) => {
            // on...= inside a tag being written as a string: <button onclick="..."> or
            // ... onclick="${...}" continued from the line before.
            if (/<[a-z][^>]*\son[a-z]+\s*=\s*\\?["'$]/i.test(line) || /^\s*on[a-z]+\s*=\s*\\?["']/.test(line)) {
                offenders.push(`${path}:${index + 1}: ${line.trim().slice(0, 100)}`);
            }
            if (/setAttribute\(\s*['"]on[a-z]+['"]/.test(line)) offenders.push(`${path}:${index + 1}: ${line.trim().slice(0, 100)}`);
            if (/['"`]\s*javascript\s*:/i.test(line)) offenders.push(`${path}:${index + 1}: ${line.trim().slice(0, 100)}`);
        });
    }
    assert.deepEqual(offenders, [],
        'The policy runs no inline handler. Use addEventListener, or data-app-action (utils/actions.js).');
});

test('no shipped script evaluates a string as code', () => {
    const offenders = [];
    for (const path of shippedFiles().filter(file => file.endsWith('.js'))) {
        code(path).split('\n').forEach((line, index) => {
            if (/\beval\s*\(|\bnew\s+Function\s*\(|\bset(?:Timeout|Interval)\s*\(\s*['"`]/.test(line)) {
                offenders.push(`${path}:${index + 1}: ${line.trim().slice(0, 100)}`);
            }
        });
    }
    assert.deepEqual(offenders, [], 'The policy has no \'unsafe-eval\'.');
});

// Outside addresses that appear in shipped code but are never loaded,
// framed or connected to by a page of the site, each with the reason. An
// address that IS loaded belongs in the policy, not here.
const NAMED_NOT_LOADED = {
    'https://github.com': 'a link in page footers',
    'https://www.breakside.pro': 'the site itself: canonical links and the address invites are built from',
    'https://developers.google.com': 'a link to documentation in an error message',
    'https://www.googleapis.com': 'the NAME of the permission the Sheets export asks Google for, not an address it calls',
    'https://example.com': 'placeholder text in an input',
    'http://www.w3.org': 'the SVG namespace',
    'http://localhost:8000': 'the API of a page that is itself on localhost, where no policy is sent',
};

test('every outside address in shipped code is either allowed by the policy or known not to be loaded', () => {
    const fetchDirectives = ['script-src', 'frame-src', 'connect-src', 'style-src', 'font-src', 'img-src', 'media-src'];
    const seen = new Map();   // origin -> first file
    for (const path of shippedFiles()) {
        for (const m of code(path).matchAll(/\b(https?|wss?):\/\/[A-Za-z0-9.-]+(?::\d+)?/g)) {
            if (!seen.has(m[0])) seen.set(m[0], path);
        }
    }
    assert.ok(seen.size >= 8, 'the scan found too little to be working');

    const undecided = [];
    for (const [origin, path] of seen) {
        const inPolicy = fetchDirectives.some(name => (policy.get(name) || []).some(source => source === origin || source.startsWith(`${origin}/`)));
        if (!inPolicy && !(origin in NAMED_NOT_LOADED)) undecided.push(`${origin} (first seen in ${path})`);
    }
    assert.deepEqual(undecided, [],
        `New outside address. If a page loads, frames or connects to it, add it to ${FUNCTION_PATH} under the right `
        + 'directive (and the function then needs publishing). If it is only a link or a name, add it to '
        + 'NAMED_NOT_LOADED in this test with the reason.');

    // And the other way round: nothing stays on either list after the code stops naming it.
    const stale = Object.keys(NAMED_NOT_LOADED).filter(origin => !seen.has(origin));
    assert.deepEqual(stale, [], 'NAMED_NOT_LOADED lists an address the code no longer mentions');
    for (const name of ['script-src', 'frame-src', 'connect-src', 'style-src', 'font-src']) {
        for (const source of policy.get(name)) {
            if (source.startsWith("'")) continue;
            const origin = new URL(source).origin.replace(/^null$/, source);
            assert.ok(seen.has(origin), `${name} allows ${source}, which no shipped code mentions any more. Remove it.`);
        }
    }
});

// Every outside address a shipped script writes out, and what the script
// does with it: the directive it has to be allowed under (checked against
// the policy by host and path), or, for an address no page loads, frames or
// connects to, the reason in words. A new address, or an old one put to a
// new use, is a change to this table.
const SCRIPT_ADDRESSES = {
    'https://api.breakside.pro': 'connect-src',
    [constant('auth/config.js', 'BREAKSIDE_SUPABASE_URL')]: 'connect-src',
    'wss://api.openai.com/v1/realtime': 'connect-src',
    'https://sheets.googleapis.com/v4/spreadsheets': 'connect-src',
    'https://accounts.google.com/gsi/client': 'script-src',
    'https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit': 'script-src',
    'https://www.googleapis.com/auth/drive.file': 'a name: the permission the Sheets export asks Google for',
    'https://www.breakside.pro/join/': 'a link: the address an invite is shared as',
    'http://www.w3.org/2000/svg': 'a name: the SVG namespace',
    'http://localhost:8000': 'the API of a page that is itself on localhost, where no policy is sent',
};

const DIRECTIVE = /^[a-z]+-src$/;

test('every outside address a shipped script writes out has a stated use, and the policy allows that use', () => {
    const found = new Map();   // address -> first file
    for (const path of shippedFiles().filter(file => file.endsWith('.js'))) {
        for (const m of code(path).matchAll(/\b(?:https?|wss?):\/\/[^\s'"`<>\\)]+/g)) {
            // A template string: the fixed part, up to the first value put into it.
            const address = m[0].split('${')[0];
            if (!found.has(address)) found.set(address, path);
        }
    }
    assert.ok(found.size >= 8, 'the scan found too little to be working');

    const unstated = [...found].filter(([address]) => !(address in SCRIPT_ADDRESSES))
        .map(([address, path]) => `${address} (${path})`);
    assert.deepEqual(unstated, [],
        'A script writes out an outside address this test has no use for. Add it to SCRIPT_ADDRESSES with the '
        + `directive it is used under (and to ${FUNCTION_PATH}, if the policy does not allow it yet; the function `
        + 'then needs publishing), or with the reason no page loads it.');

    for (const [address, use] of Object.entries(SCRIPT_ADDRESSES)) {
        assert.ok(found.has(address), `SCRIPT_ADDRESSES lists ${address}, which no shipped script writes out any more`);
        if (DIRECTIVE.test(use)) assertAllowed(use, address, `${found.get(address)} uses it that way.`);
    }
    // The table is checked by host AND path: these would each be refused.
    assert.ok(!allowed('connect-src', 'https://fonts.googleapis.com/css2'));
    assert.ok(!allowed('connect-src', 'https://challenges.cloudflare.com/turnstile/v0/api.js'));
    assert.ok(!allowed('connect-src', 'https://accounts.google.com/o/oauth2/v2/auth'));
    assert.ok(!allowed('script-src', 'https://accounts.google.com/gsi/other.js'));
    assert.ok(!allowed('script-src', 'https://fonts.googleapis.com/x.js'));
});

/** Each place in shipped scripts where `pattern` matches, as "file: the line". */
function places(pattern) {
    const hits = [];
    for (const path of shippedFiles().filter(file => file.endsWith('.js'))) {
        const text = code(path);
        for (const m of text.matchAll(pattern)) {
            const line = text.slice(text.lastIndexOf('\n', m.index) + 1).split('\n')[0].trim();
            hits.push(`${path}: ${line.slice(0, 90)}`);
        }
    }
    return hits;
}

test('object addresses are made only for downloads', () => {
    // blob: is in no directive: an image, a clip, a worker or a script with
    // an object address as its source is refused. A download (a link with
    // the download attribute, clicked) is not something the policy governs.
    // Each of these three makes one for that and nothing else.
    assert.deepEqual(places(/\bcreateObjectURL\s*\(/g), [
        'game/gameLogic.js: const url = URL.createObjectURL(blob);',
        'narration/clipRecorder.js: const url = URL.createObjectURL(file);',
        'ui/exportDialog.js: const url = URL.createObjectURL(new Blob([text], { type }));',
    ]);
    for (const file of ['game/gameLogic.js', 'narration/clipRecorder.js', 'ui/exportDialog.js']) {
        const text = code(file);
        const at = text.search(/\bcreateObjectURL\s*\(/);
        const after = text.slice(at, at + 600);
        assert.match(after, /\.download\s*=/, `${file}: the object address is for a download`);
        assert.match(after, /\.href\s*=\s*url\b/, `${file}: and it goes on a link`);
    }
});

test('the one worker is the service worker, and the one socket is the narration socket', () => {
    // worker-src 'self': a worker from an object address or a data: address
    // is refused. connect-src names one socket host.
    assert.deepEqual(places(/\bnew\s+(?:Shared)?Worker\s*\(|\bimportScripts\s*\(|\bnew\s+EventSource\s*\(|\bsendBeacon\s*\(|\bXMLHttpRequest\b/g), []);
    assert.deepEqual(places(/\bnew\s+WebSocket\s*\(/g), ['narration/realtimeSession.js: ws = new WebSocket(']);
    // One registration, whatever file it names: any call of a register()
    // method in the shipped scripts is counted, and it is this one.
    assert.deepEqual(places(/\.\s*register\s*\(/g), ["main.js: .register('./service-worker.js')"]);
    assert.deepEqual(places(/\bserviceWorker\s*\[/g), [], 'and none spelled so that the scan would miss it');
});

test('the vendored scripts evaluate no string as code', () => {
    // They are not held to the rest of this file (their addresses are not
    // ours to list), but the policy has no 'unsafe-eval' for them either.
    const vendored = readdirSync(join(repoRoot, 'vendor')).filter(name => name.endsWith('.js'));
    assert.deepEqual(vendored.sort(), ['supabase-js.min.js', 'xlsx.mini.min.js']);
    for (const name of vendored) {
        const text = read(`vendor/${name}`);
        assert.ok(!/\beval\s*\(/.test(text), `vendor/${name} calls eval`);
        assert.ok(!/\bFunction\s*\(/.test(text), `vendor/${name} builds a function from a string`);
    }
    // Every page that loads one of them loads it from this site.
    for (const page of PAGES) {
        for (const m of markup(page).matchAll(/<script\b[^>]*?\ssrc\s*=\s*["']([^"']+)["']/gi)) {
            if (/supabase|xlsx/i.test(m[1])) assert.ok(!/^(https?:)?\/\//.test(m[1]), `${page} loads ${m[1]} from outside`);
        }
    }
});

// ── The function ────────────────────────────────────────────────────────

const SITE_HOSTS = ['www.breakside.pro', 'staging.breakside.pro'];

function respond(fn, host) {
    const response = { statusCode: 200, headers: { 'content-type': { value: 'text/html' } } };
    const event = { response };
    if (host !== undefined) event.request = { headers: { host: { value: host } } };
    return { returned: fn.handler(event), response };
}

/** The function as it would be with this list of hosts to enforce on. */
function withEnforceOn(hosts) {
    const line = /^var ENFORCE_ON = \[[^\]]*\];$/m;
    assert.ok(line.test(FUNCTION_SOURCE), 'the ENFORCE_ON line is no longer one plain line; update this test');
    return loadFunction(FUNCTION_SOURCE.replace(line, `var ENFORCE_ON = ${JSON.stringify(hosts)};`));
}

test('as committed, the function names only the site\'s own hosts for enforcement', () => {
    const { ENFORCE_ON } = loadFunction();
    assert.ok(Array.isArray(ENFORCE_ON));
    for (const host of ENFORCE_ON) assert.ok(SITE_HOSTS.includes(host), host);
});

test('on a host that is not listed the policy is report-only: one header, nothing else touched', () => {
    const fn = withEnforceOn([]);
    for (const host of [...SITE_HOSTS, 'example.com']) {
        const { returned, response } = respond(fn, host);
        assert.equal(returned, response);
        assert.deepEqual(response.headers, {
            'content-type': { value: 'text/html' },
            'content-security-policy-report-only': { value: POLICY },
        });
        assert.equal(response.statusCode, 200);
    }
});

test('on a listed host the same policy is enforced, and only there', () => {
    const fn = withEnforceOn(['staging.breakside.pro']);
    const staging = respond(fn, 'staging.breakside.pro').response;
    assert.deepEqual(Object.keys(staging.headers).sort(), ['content-security-policy', 'content-type']);
    assert.deepEqual(staging.headers['content-security-policy'], { value: POLICY });

    const production = respond(fn, 'www.breakside.pro').response;
    assert.deepEqual(Object.keys(production.headers).sort(), ['content-security-policy-report-only', 'content-type']);

    const both = withEnforceOn(SITE_HOSTS);
    for (const host of SITE_HOSTS) {
        assert.deepEqual(Object.keys(respond(both, host).response.headers).sort(), ['content-security-policy', 'content-type']);
    }
});

test('the host is matched whole and without regard to case', () => {
    const fn = withEnforceOn(['staging.breakside.pro']);
    assert.ok('content-security-policy' in respond(fn, 'Staging.Breakside.PRO').response.headers);
    for (const host of ['staging.breakside.pro.example.com', 'notstaging.breakside.pro', 'breakside.pro', '']) {
        assert.ok('content-security-policy-report-only' in respond(fn, host).response.headers, host);
    }
});

test('a response with no request or no Host to go by still gets the header, report-only, and nothing throws', () => {
    const fn = withEnforceOn(SITE_HOSTS);
    assert.ok('content-security-policy-report-only' in respond(fn, undefined).response.headers);
    const response = { headers: {} };
    assert.equal(fn.handler({ response, request: { headers: {} } }), response);
    assert.ok('content-security-policy-report-only' in response.headers);
    assert.equal(fn.handler({ response: { headers: {} }, request: { headers: { host: {} } } }).headers['content-security-policy-report-only'].value, POLICY);
});

test('the function is plain enough for the edge runtime', () => {
    const body = FUNCTION_SOURCE.replace(/^\s*\/\/.*$/gm, '');
    for (const [what, pattern] of [
        ['an arrow function', /=>/], ['let', /\blet\s/], ['const', /\bconst\s/], ['a template string', /`/],
        ['a class', /\bclass\s/], ['async', /\basync\s/], ['import or require', /\b(import|require)\b/],
    ]) {
        assert.ok(!pattern.test(body), `${FUNCTION_PATH} uses ${what}`);
    }
    assert.ok(/^function handler\(event\) \{$/m.test(body), 'the entry point is handler(event)');
    assert.ok(Buffer.byteLength(FUNCTION_SOURCE) < 10000, 'CloudFront Functions are limited to 10 KB');
});

test('the response-headers policy file carries the same policy', () => {
    const config = JSON.parse(read('scripts/cloudfront-security-headers.json'));
    const items = config.CustomHeadersConfig.Items;
    assert.equal(items.length, config.CustomHeadersConfig.Quantity);
    const csp = items.filter(item => /^content-security-policy/i.test(item.Header));
    assert.equal(csp.length, 1);
    assert.equal(csp[0].Value, POLICY);
    // Report-only, and that is all this file ever says: which hosts enforce
    // is decided in one place, ENFORCE_ON in the function.
    assert.equal(csp[0].Header, 'Content-Security-Policy-Report-Only');
    assert.match(config.Comment, /report-only/);
});

test('this file is listed where the policy says it is read', () => {
    const here = relative(repoRoot, fileURLToPath(import.meta.url));
    assert.ok(FUNCTION_SOURCE.includes(here));
    assert.ok(FUNCTION_SOURCE.includes('tests/scenarios/35-content-security-policy.spec.ts'));
});
