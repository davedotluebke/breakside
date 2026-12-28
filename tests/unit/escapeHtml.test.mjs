/*
 * utils/escapeHtml.js — the one escaper for values placed into markup, and
 * its companions for numbers, icon addresses and link addresses.
 *
 * Also keeps it the only one: the last test reads the app's modules and
 * fails if another function that escapes markup is defined anywhere but the
 * places listed there. A second escaper is how two call sites come to
 * disagree about which characters matter.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { join, relative, sep } from 'node:path';

import {
    escapeHtml, escapeAttr, safeNumber, safeIconUrl, safeHttpsUrl,
} from '../../utils/escapeHtml.js';

// ── escapeHtml ──────────────────────────────────────────────────────────

test('escapeHtml escapes & < > and both quote characters', () => {
    assert.equal(escapeHtml('a & b < c > d'), 'a &amp; b &lt; c &gt; d');
    assert.equal(escapeHtml('say "hi"'), 'say &quot;hi&quot;');
    assert.equal(escapeHtml("O'Neil"), 'O&#39;Neil');
    assert.equal(escapeHtml('<b title="x">\'&\'</b>'),
        '&lt;b title=&quot;x&quot;&gt;&#39;&amp;&#39;&lt;/b&gt;');
});

test('escapeHtml escapes the ampersand of an existing entity, so text is never read as one', () => {
    assert.equal(escapeHtml('&lt;'), '&amp;lt;');
    assert.equal(escapeHtml('&amp;'), '&amp;amp;');
});

test('escapeHtml maps null and undefined to empty and turns other values into strings', () => {
    assert.equal(escapeHtml(null), '');
    assert.equal(escapeHtml(undefined), '');
    assert.equal(escapeHtml(''), '');
    assert.equal(escapeHtml(0), '0');
    assert.equal(escapeHtml(7), '7');
    assert.equal(escapeHtml(false), 'false');
    assert.equal(escapeHtml(['a<', 'b']), 'a&lt;,b');
    assert.equal(escapeHtml({ toString: () => '<i>' }), '&lt;i&gt;');
});

test('escapeHtml gives empty text for a value that cannot be turned into a string', () => {
    // What a synced document can hold where a name belongs: a record whose
    // own "toString" is not a function, or one with no prototype at all.
    // The screen that shows it must still be drawn.
    assert.equal(escapeHtml(JSON.parse('{"toString": 1}')), '');
    assert.equal(escapeHtml(JSON.parse('{"toString": null, "valueOf": null}')), '');
    assert.equal(escapeHtml(Object.create(null)), '');
    assert.equal(escapeHtml([JSON.parse('{"toString": 1}')]), '');
    assert.equal(escapeHtml({ toString() { throw new Error('no'); } }), '');
    // An ordinary record still reads as one, so a mistake stays visible.
    assert.equal(escapeHtml({}), '[object Object]');
});

test('escapeHtml leaves ordinary names alone', () => {
    for (const name of ['Alice', 'Cyrus L', 'Zoë Müller', 'Ng', '#12 Bob', 'Riverside (U17)']) {
        assert.equal(escapeHtml(name), name);
    }
});

test('escapeAttr is the same function', () => {
    assert.equal(escapeAttr, escapeHtml);
});

test('an escaped value stays inside the element or the quoted attribute it was put in', () => {
    // No character that could end the text, the attribute value or the tag
    // survives, whichever quote the template used.
    const marks = `"'><&`;
    const out = escapeHtml(marks);
    assert.doesNotMatch(out, /["'<>]/);
    assert.equal(out.replace(/&(amp|lt|gt|quot|#39);/g, ''), '');
});

// ── safeNumber ──────────────────────────────────────────────────────────

test('safeNumber passes finite numbers and replaces everything else', () => {
    assert.equal(safeNumber(0), 0);
    assert.equal(safeNumber(15), 15);
    assert.equal(safeNumber(-2.5), -2.5);
    assert.equal(safeNumber('15'), 0);
    assert.equal(safeNumber('<b>3</b>'), 0);
    assert.equal(safeNumber(null), 0);
    assert.equal(safeNumber(undefined), 0);
    assert.equal(safeNumber(NaN), 0);
    assert.equal(safeNumber(Infinity), 0);
    assert.equal(safeNumber({ valueOf: () => 4 }), 0);
    assert.equal(safeNumber('x', 1), 1);
    assert.equal(safeNumber(undefined, null), null);
});

// ── safeIconUrl ─────────────────────────────────────────────────────────

test('safeIconUrl accepts an inline raster image and nothing else', () => {
    const png = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUg==';
    assert.equal(safeIconUrl(png), png);
    assert.equal(safeIconUrl('data:image/jpeg;base64,/9j/4AAQ'), 'data:image/jpeg;base64,/9j/4AAQ');
    assert.equal(safeIconUrl('data:image/webp;base64,UklGRg=='), 'data:image/webp;base64,UklGRg==');
    assert.equal(safeIconUrl('DATA:IMAGE/PNG;BASE64,AAAA'), 'DATA:IMAGE/PNG;BASE64,AAAA');

    for (const other of [
        'https://example.org/logo.png',
        'http://example.org/logo.png',
        '//example.org/logo.png',
        '/images/logo.png',
        'data:image/svg+xml;base64,PHN2Zz4=',
        'data:text/html;base64,PGI+',
        'data:image/png;base64,AAAA" title="x',
        'data:image/png;base64,',
        'data:image/png,AAAA',
        ' data:image/png;base64,AAAA',
        'mailto:coach@example.org',
        '',
        null,
        undefined,
        42,
        { toString: () => png },
    ]) {
        assert.equal(safeIconUrl(other), '', `not an icon: ${String(other)}`);
    }
});

// ── safeHttpsUrl ────────────────────────────────────────────────────────

test('safeHttpsUrl accepts an absolute https address and nothing else', () => {
    const sheet = 'https://docs.google.com/spreadsheets/d/abc123/edit';
    assert.equal(safeHttpsUrl(sheet), sheet);
    for (const other of [
        'http://docs.google.com/spreadsheets/d/abc123/edit',
        'mailto:coach@example.org',
        'ftp://example.org/sheet',
        'data:text/plain,hello',
        '/spreadsheets/d/abc123',
        'docs.google.com/spreadsheets',
        '',
        null,
        undefined,
        { toString: () => sheet },
    ]) {
        assert.equal(safeHttpsUrl(other), '', `not a link: ${String(other)}`);
    }
});

// ── the only escaper ────────────────────────────────────────────────────

const ROOT = fileURLToPath(new URL('../../', import.meta.url));

// Not app modules: dependencies, tests, prototypes, the server, tooling.
// These are the folders at the top of the tree; one of the same name
// further down is read.
const SKIP_DIRS = new Set([
    'node_modules', 'tests', 'vendor', 'mockups', 'breakside_server', 'breakside_vision',
    'scripts', 'docs', 'data', 'images', 'css', 'fonts',
]);

/**
 * Where a function that escapes markup may live besides utils/escapeHtml.js:
 *   - the QR encoder, a self-contained leaf with no imports, escapes the one
 *     label it writes into its SVG (pinned in qrCode.test.mjs);
 *   - the landing page's scripts are classic scripts and cannot import.
 */
const ALLOWED = new Set(['utils/escapeHtml.js', 'utils/qrCode.js', 'landing/publicGames.js']);

function appModules(dir = ROOT, found = []) {
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
        if (entry.name.startsWith('.')) continue;
        const full = join(dir, entry.name);
        if (entry.isDirectory()) {
            if (!SKIP_DIRS.has(relative(ROOT, full).split(sep).join('/'))) appModules(full, found);
        } else if (entry.name.endsWith('.js')) {
            found.push(relative(ROOT, full).split(sep).join('/'));
        }
    }
    return found;
}

test('no app module defines an escaper of its own', () => {
    const files = appModules();
    assert.ok(files.includes('utils/escapeHtml.js') && files.length > 100,
        `the scan should cover the app (found ${files.length} files)`);

    // A definition by name (function esc(…), const escapeAttr = s => …), or
    // by what it does: replacing "<" with its entity (replace with any
    // flags, replaceAll, split and join), or reading back the innerHTML of
    // an element that was given the text (textContent, a text node).
    //
    // This catches the usual ways of writing an escaper. It is a check of
    // names and shapes, so it cannot prove there is no other, and it says
    // nothing about a value that was not escaped at all: the shown-as-typed
    // browser tests (tests/scenarios/31-*.spec.ts) are what covers that.
    const byName = /\b(?:function\s+(esc\w*|htmlEscape\w*)\s*\(|(?:const|let|var)\s+(esc\w*|htmlEscape\w*)\s*=\s*(?:function\b|\(?[\w\s,={}]*\)?\s*=>))/;
    const byBody = new RegExp([
        String.raw`replace(?:All)?\(\s*\/<\/[a-z]*\s*,\s*['"\`]&lt;`,          // .replace(/</g, '&lt;')
        String.raw`replace(?:All)?\(\s*['"\`]<['"\`]\s*,\s*['"\`]&lt;`,        // .replaceAll('<', '&lt;')
        String.raw`replace(?:All)?\(\s*\/\[[^\]]*<[^\]]*\]\/[a-z]*\s*,`,        // .replace(/[&<>]/g, …)
        String.raw`split\(\s*['"\`]<['"\`]\s*\)\s*\.join\(\s*['"\`]&lt;`,     // .split('<').join('&lt;')
    ].join('|'));
    const byDom = /\.textContent\s*=[^;]*;\s*return\s+\w+\.innerHTML|createTextNode\([^)]*\)[\s\S]{0,160}?\.innerHTML/;

    // The patterns themselves, tried on the forms they are for.
    for (const sample of [
        'function escapeName(s) { return s; }',
        'const escapeAttr = s => String(s)',
        "s.replace(/</g, '&lt;')",
        "s.replace(/</gi, '&lt;')",
        "s.replaceAll('<', '&lt;')",
        's.replace(/[&<>]/gi, c => MAP[c])',
        "s.split('<').join('&lt;')",
        'el.textContent = s; return el.innerHTML',
        'div.appendChild(document.createTextNode(s)); return div.innerHTML',
    ]) {
        assert.ok(byName.test(sample) || byBody.test(sample) || byDom.test(sample), `not recognised: ${sample}`);
    }

    const offenders = [];
    for (const file of files) {
        if (ALLOWED.has(file)) continue;
        const source = readFileSync(join(ROOT, file), 'utf8');
        for (const [what, pattern] of [['name', byName], ['replace', byBody], ['dom', byDom]]) {
            const hit = pattern.exec(source);
            if (hit) offenders.push(`${file} (${what}): ${hit[0].replace(/\s+/g, ' ').slice(0, 60)}`);
        }
    }
    assert.deepEqual(offenders, [],
        'escape markup with utils/escapeHtml.js, not a local helper:\n' + offenders.join('\n'));
});
