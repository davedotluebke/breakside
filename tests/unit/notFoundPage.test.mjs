/*
 * 404.html: the page a host can answer with at an address it has no file for
 * (ARCHITECTURE.md § Content security policy, "One address").
 *
 * The answer to an unknown address can arrive without the site's response
 * headers, so this page must be one that needs none of them: it runs no
 * script, loads nothing from another site, and names every file from the top
 * of the site, because it is shown at whatever path was asked for. The
 * stylesheets it links are held to the second rule with it.
 *
 * The checks read the page as text, so the page is also held to a plain way
 * of writing markup, in which text and a browser cannot disagree about where
 * a comment or a tag ends.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const repoRoot = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
const onDisk = path => join(repoRoot, ...path.split('/').filter(Boolean));
const SOURCE = readFileSync(onDisk('404.html'), 'utf8');

/** The page with its comments taken out: what a browser reads as markup. */
const MARKUP = SOURCE.replace(/<!--[\s\S]*?-->/g, '');

/** Every tag of the page, as [name, whole tag]. */
const tags = [...MARKUP.matchAll(/<([a-z][a-z0-9]*)\b[^>]*>/gi)].map(found => [found[1].toLowerCase(), found[0]]);

/** The tags with every attribute value emptied: what is left is names, blanks and quotes. */
const BARE_TAGS = tags.map(([, tag]) => tag.replace(/"[^"]*"/g, '""')).join('\n');

/** The addresses the page names, in any attribute that takes one. */
const ADDRESS_ATTRIBUTES = 'href|src|srcset|imagesrcset|action|poster|data|formaction|manifest|ping|background|lowsrc|dynsrc|codebase|cite|longdesc';
const addresses = [...MARKUP.matchAll(new RegExp(`\\b(?:${ADDRESS_ATTRIBUTES})\\s*=\\s*(?:"([^"]*)"|'([^']*)'|([^\\s>]+))`, 'gi'))]
    .map(found => found[1] ?? found[2] ?? found[3]);

/** The stylesheets the page links, as paths from the top of the site. */
const stylesheets = tags
    .filter(([name, tag]) => name === 'link' && /\brel="stylesheet"/i.test(tag))
    .map(([, tag]) => (tag.match(/\bhref="([^"]*)"/i) || [])[1]);

test('the page is read: it has its text and its way back', () => {
    assert.match(MARKUP, /<h1>Page not found<\/h1>/);
    assert.ok(tags.some(([name, tag]) => name === 'a' && /\bhref="\/"/.test(tag)), 'a link to the top of the site');
    assert.ok(addresses.length >= 8, `only ${addresses.length} addresses were found in the page`);
    assert.ok(stylesheets.length >= 1 && stylesheets.every(Boolean), 'the stylesheets of the page were not found');
});

test('it is written so that text and a browser agree where a comment and a tag end', () => {
    // A browser ends a comment at each of these; the comment remover above does not.
    for (const odd of ['<!-->', '<!--->', '--!>']) {
        assert.ok(!SOURCE.includes(odd), `${odd} in the page`);
    }
    // Every comment that opens is closed.
    assert.ok(!MARKUP.includes('<!--'), 'a comment in the page is not closed');
    // The doctype is the only declaration: a browser reads any other "<!" or
    // "<?" as a comment that ends at the next ">".
    assert.match(MARKUP, /^<!DOCTYPE html>\n/);
    assert.equal((MARKUP.match(/<[!?]/g) || []).length, 1, 'a "<!" or "<?" in the page besides the doctype');
    // A ">" inside an attribute value would end the tag early for the reader above.
    for (const [, tag] of tags) {
        assert.equal((tag.match(/"/g) || []).length % 2, 0, `${tag}: a ">" inside an attribute value, or a quote not closed`);
    }
    assert.ok(!BARE_TAGS.includes("'"), 'attribute values are written in double quotes here');
    assert.ok(!/=\s*[^\s"]/.test(BARE_TAGS), 'an attribute value without quotes');
    assert.ok(!/"[^\s>]/.test(BARE_TAGS.replace(/""/g, '"')), 'two attributes with no blank between them');
});

test('it runs no script of any kind', () => {
    const names = tags.map(([name]) => name);
    for (const banned of ['script', 'iframe', 'frame', 'object', 'embed', 'base', 'form', 'style', 'svg', 'math']) {
        assert.ok(!names.includes(banned), `the page has a <${banned}> element`);
    }
    // An attribute whose name starts with "on" is an event handler. Looked
    // for over the whole page and after anything that can stand before an
    // attribute's name, not tag by tag and after a blank only.
    assert.ok(!/[\s"'/]on[a-z]+\s*=/i.test(MARKUP), 'an event handler attribute in the page');
    assert.ok(!/[\s"'/]style\s*=/i.test(MARKUP), 'a style attribute in the page');
    for (const [name, tag] of tags) {
        if (name === 'meta') assert.ok(!/http-equiv/i.test(tag), 'a <meta http-equiv>: nothing here may redirect or set a policy');
    }
    for (const address of addresses) {
        assert.ok(!/^\s*(javascript|data|vbscript|blob):/i.test(address), `${address} is not an address of a file`);
    }
});

test('every address starts at the top of this site, and each file is there', () => {
    for (const address of addresses) {
        // One leading slash: a path from the top of the site. Two would name another host.
        assert.match(address, /^\/(?!\/)/, `${address} must start at the top of the site`);
        const path = address.split(/[?#]/)[0];
        const file = path.endsWith('/') ? `${path}index.html` : path;
        assert.ok(existsSync(onDisk(file)), `${address} names no file of the site`);
    }
});

test('its only resources are stylesheets, pictures and icons', () => {
    for (const [name, tag] of tags) {
        if (name !== 'link') continue;
        const rel = (tag.match(/\brel="([^"]*)"/i) || [])[1];
        assert.ok(['stylesheet', 'icon', 'apple-touch-icon'].includes(rel), `<link rel="${rel}"> is not one of the kinds this page may use`);
    }
    // No preconnect, preload or font link: the page tells no other site that it was opened.
    assert.ok(!/fonts\.(googleapis|gstatic)\.com/i.test(MARKUP));
});

test('the stylesheets it links load nothing from another site either', () => {
    // They belong to pages that do load another site's fonts, by a link in
    // the page. A font or a picture named in a stylesheet itself would be
    // asked for by this page too.
    const anotherSite = /^\s*(?:[a-z][a-z0-9+.-]*:|\/\/)/i; // a scheme, or a host
    for (const sheet of stylesheets) {
        const css = readFileSync(onDisk(sheet), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '');
        assert.ok(css.length > 200, `${sheet} was not read`);
        // An imported stylesheet would have to be read here as well.
        assert.ok(!/@import\b/i.test(css), `${sheet} imports another stylesheet`);
        for (const [, double, single, bare] of css.matchAll(/url\(\s*(?:"([^"]*)"|'([^']*)'|([^)]*))\)/gi)) {
            const address = double ?? single ?? bare;
            // A picture written out in the stylesheet itself asks nobody.
            if (/^\s*data:/i.test(address)) continue;
            assert.ok(!anotherSite.test(address), `${sheet} loads ${address.trim()}`);
        }
        // A quoted address outside url(), as image-set() takes one.
        for (const [, double, single] of css.matchAll(/"([^"]*)"|'([^']*)'/g)) {
            assert.ok(!/^\s*(?:https?:)?\/\//i.test(double ?? single), `${sheet} names ${(double ?? single).trim()}`);
        }
    }
});
