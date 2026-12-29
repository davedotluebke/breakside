/*
 * Unit tests for the sign-in check (auth/captcha.js) and its classic-script
 * twin for the landing pages (landing/captcha.js).
 *
 * The check asks a Cloudflare Turnstile widget for a token right before a
 * sign-in, sign-up or reset request. Two properties matter most and are
 * pinned first:
 *
 *   - with no site key configured it does nothing at all: no script, no
 *     element, no timer, and the answer is undefined at once;
 *   - it is never in the way: whatever goes wrong, the answer is undefined
 *     and the caller's request still goes out.
 *
 * Both copies run through the same cases against a stand-in window and
 * document, so they cannot drift. The page side (the forms, the requests) is
 * tests/scenarios/34-sign-in-check.spec.ts.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { pageCode, scriptLines, stylesheetLines } from './sourceText.mjs';

import { createCaptcha, describeCaptchaError } from '../../auth/captcha.js';

const repoRoot = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
const read = (path) => readFileSync(join(repoRoot, path), 'utf8');

const SCRIPT_URL = 'https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit';
const KEY = '1x00000000000000000000AA';

// ── a stand-in page ─────────────────────────────────────────────────────

function makeElement(tag, page) {
    const listeners = {};
    return {
        tagName: String(tag).toUpperCase(),
        ownerDocument: page,
        disabled: false,
        children: [],
        parentNode: null,
        attributes: {},
        textContent: '',
        style: {
            props: {},
            setProperty(name, value) { this.props[name] = value; },
        },
        setAttribute(name, value) { this.attributes[name] = String(value); },
        addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
        dispatch(type) { (listeners[type] || []).forEach(fn => fn({ type })); },
        appendChild(child) { child.parentNode = this; this.children.push(child); return child; },
        removeChild(child) {
            child.parentNode = null;
            this.children = this.children.filter(c => c !== child);
            return child;
        },
        /** Is `other` this element or inside it? */
        contains(other) {
            return other === this || this.children.some(child => child.contains(other));
        },
        focused: 0,
        blurred: 0,
        /** As a browser does it: only what can take the focus gets it. */
        focus() {
            const byNature = ['INPUT', 'BUTTON', 'TEXTAREA', 'SELECT'].includes(this.tagName);
            const byAttribute = 'tabindex' in this.attributes && !page.ignoresTabindex;
            if (this.disabled || !(byNature || byAttribute)) return;
            this.focused += 1;
            page.activeElement = this;
        },
        blur() {
            this.blurred += 1;
            if (page.activeElement === this) page.activeElement = page.body;
        },
    };
}

/** A widget API that records what it is asked and answers only when told to. */
function makeTurnstile({ renderThrows = false, renderReturns, renderReports, executeThrows = false } = {}) {
    const calls = [];
    const widgets = [];
    return {
        calls,
        widgets,
        render(element, params) {
            calls.push('render');
            if (renderThrows) throw new Error('render failed');
            const id = renderReturns === undefined ? `widget-${widgets.length + 1}` : renderReturns;
            // The widget draws into the element it was given: an element of
            // its own, with its frame inside where the page cannot reach it.
            // While the person is in that frame, the page sees the focus on
            // this element.
            const host = element.appendChild(element.ownerDocument.createElement('div'));
            widgets.push({ id, element, params, host });
            // An error reported while it is still being drawn.
            if (renderReports !== undefined) params['error-callback'](renderReports);
            return id;
        },
        resetThrows: false,
        reset(id) {
            calls.push(`reset ${id}`);
            if (this.resetThrows) throw new Error('reset failed');
        },
        execute(id) {
            calls.push(`execute ${id}`);
            if (executeThrows) throw new Error('execute failed');
        },
    };
}

function makeEnv({ turnstile = null, ignoresTabindex = false } = {}) {
    const timers = [];
    const warnings = [];
    const doc = { ignoresTabindex, createElement: tag => makeElement(tag, doc) };
    const head = doc.head = doc.createElement('head');
    const body = doc.body = doc.createElement('body');
    doc.activeElement = body;
    const win = {
        console: { warn: (...args) => warnings.push(args.join(' ')) },
        setTimeout(fn, ms) { timers.push({ fn, ms, cleared: false }); return timers.length; },
        clearTimeout(id) { if (timers[id - 1]) timers[id - 1].cleared = true; },
    };
    if (turnstile) win.turnstile = turnstile;
    return {
        win, doc, head, body, timers, warnings,
        scripts: () => head.children.filter(el => el.tagName === 'SCRIPT'),
        liveTimers: () => timers.filter(t => !t.cleared),
        /** Fire the live timer that waits `ms`. */
        fire(ms) {
            const timer = timers.find(t => !t.cleared && t.ms === ms);
            assert.ok(timer, `no live ${ms} ms timer`);
            timer.cleared = true;
            timer.fn();
        },
        /** The script has arrived and defined its API. */
        arrive(turnstileApi) {
            win.turnstile = turnstileApi;
            head.children.filter(el => el.tagName === 'SCRIPT').slice(-1)[0].dispatch('load');
        },
    };
}

/** Let every promise callback that is due run. */
const settle = async () => { for (let i = 0; i < 12; i++) await Promise.resolve(); };

/**
 * What a request has answered by now, or 'still waiting'. For a check that a
 * request has ended: a bare `await` on one that never ends would hang the
 * run instead of failing the test.
 */
const answerOf = async (request) => {
    let answer = 'still waiting';
    request.then((value) => { answer = value; });
    await settle();
    await settle();
    return answer;
};

/*
 * Where the sign-in check's strip stands among everything else the app
 * places on a page: read from the served stylesheets, scripts and pages.
 *
 * A stacking order can be weighed only where it is written out as a whole
 * number, at the place where its name is written. So every place a served
 * file spells the name (z-index in any case, zIndex) is read, passed over
 * as one of a short list of harmless forms, or refused:
 *
 *   read      z-index: 5 in a stylesheet, a style attribute or a string of
 *             style text; zIndex = 5, zIndex: 5, 'z-index': '5',
 *             ['z-index'] = 5 and setProperty('z-index', '5') in a script.
 *             The number has to be the whole of what is given: after it,
 *             and after its own closing quote, comes the end of the
 *             statement, the declaration or the list (or !important);
 *             after the quote that closes the style text it stands in,
 *             also the end of the tag or the next attribute. A number that
 *             ends its line counts only if the next line does not go on
 *             with an operator.
 *   harmless  where something is given: auto and the keywords that hand
 *             the choice back (inherit, initial, unset, revert), bare in
 *             style text and quoted in a script; an empty string (an order
 *             taken off). Where nothing is given: a comparison; the
 *             property read (after a dot, or in brackets) and not written
 *             in the same breath; the name handed alone to
 *             getPropertyValue, removeProperty or getPropertyPriority; and
 *             the name in style text with no colon after it ("transition:
 *             z-index 0.2s", a sentence), unless something is joined on
 *             right after the name.
 *   refused   everything else. After a colon, a comma or an assignment: a
 *             custom property, a variable (one called auto or initial
 *             too), a number written as 1e12 or 0x7fffffff, a compound
 *             assignment, a number that something follows (10000 + depth,
 *             5 > depth ? a : b, 'z-index:21' + rest), a number in an
 *             attribute without quotes. With nothing given: the quoted
 *             name kept in a constant or a list, or handed to any other
 *             call; a name of the app's own called zIndex (a variable, a
 *             parameter, a shorthand property); a property stepped with
 *             ++ or --, or given its values by a loop (for (el.style.zIndex
 *             of list)); and style text that stops at the name and is
 *             joined to more ('z-index' + rest, a ${ } right after it, or
 *             in markup a character reference such as &#58;). In a
 *             stylesheet, any backslash outside a string or an address,
 *             since a name can be written with an escape.
 *
 * A mention is read a line at a time; where the line ends at the name, or
 * at the colon, comma or assignment after it, the next line with anything
 * on it is read on with it. A comment between the name and what follows
 * is skipped.
 *
 * A script is read without its comment lines, and a stylesheet and a page
 * without their comments, as ./sourceText.mjs does each. The design
 * mockups are left out: they are pages of their own, with no sign-in on
 * them.
 *
 * The browser's top layer lies above every stacking order and cannot be
 * weighed at all, so each way into it is refused by name, in any case and
 * wherever the name stands: showModal, showPopover, togglePopover and the
 * calls for full screen (requestFullscreen with its prefixes,
 * webkitEnterFullscreen, webkitSetPresentationMode), whether called,
 * called through ?.(), reached through brackets or only handed on;
 * show-modal, show-popover and toggle-popover, the commands a button can
 * be given in markup; popovertarget, by which a button opens one with no
 * script; allowfullscreen, which lets a framed page take the screen; and
 * the words popover and fullscreen wherever either stands alone, as an
 * attribute, a property, a key, a quoted name or what an allow attribute
 * lists. A view
 * transition is refused with them (startViewTransition, and anything a
 * stylesheet names view-transition): while one runs, pictures of the page
 * are painted above even the top layer. The home page's demo video goes
 * full screen; that one place is named below, and nobody signs in under
 * it.
 *
 * The scan is built to be wrong only towards refusing: what is not one of
 * the harmless forms above is refused, and a line it refuses has to be
 * written another way or named below. So it refuses a comment at the end
 * of a line of a script that spells an order or one of these names, a
 * function of the app's own that happened to be called showModal, a class
 * called show-modal or popover, a read of the popover property, the
 * :fullscreen selector, a list of properties such as "will-change:
 * z-index, top", and words on a page that read like an order or are one of
 * the two.
 *
 * It is a guard against a slip, and not against someone set on getting
 * past it. What it cannot see: a name or an order put together from pieces
 * that do not spell it ('z-' + 'index', an escape in a string of a script,
 * a character reference inside the name in markup). It follows no value: a
 * line that gives the order from a variable is refused, and once such a
 * line is named below as known, nothing tells the scan what number reaches
 * it. And it weighs numbers only: what a browser paints above the strip
 * for another reason (an element later in the page with the same order, a
 * stacking context of its own) is for the browser test of the strip to
 * show.
 */
const TOP_LAYER_NAME = new RegExp([
    // What a script calls, and what a tag is given.
    '(?<![\\w$])(?:showModal|showPopover|togglePopover|(?:webkit|moz|ms)?requestFullscreen|webkitEnterFullscreen|webkitSetPresentationMode|popoverTarget\\w*|(?:webkit|moz)?allowFullscreen)(?![\\w$])',
    // The commands a button is given in markup.
    '(?<![\\w-])(?:show-modal|show-popover|toggle-popover|(?:request|toggle)-fullscreen)(?![\\w-])',
    // The two words themselves, alone.
    '(?<![\\w$-])(?:popover|fullscreen)(?![\\w$-])',
    // A view transition, as a script starts one and as a stylesheet names it.
    '(?<![\\w$])startViewTransition(?![\\w$])|(?<![\\w-])view-transition',
].join('|'), 'gi');
const TOP_LAYER_KNOWN = {
    // The Field Mode demo video on the home page: asked whether it can, and told to.
    'landing/landing.js': ['fieldDemoVideo.requestFullscreen', 'fieldDemoVideo.webkitEnterFullscreen'],
};
/** An order the scan would refuse, where it is known not to be one on a page. */
const ORDER_KNOWN = {
    // The spreadsheet library writes this into a spreadsheet file, as part
    // of a drawing in it; what follows the number is a second declaration.
    'vendor/xlsx.mini.min.js': ['z-index:10"+(e[1].hidden?";visibility:hidden":"")'],
};

const ORDER_NAME = /z-index|zIndex(?![\w$])/gi;
/** What stands between the name and what follows it: space, and a comment. */
const ORDER_GAP = /^(?:\s|\/\*.*?\*\/)+/;
/** A comparison or an assignment after the name; the compound ones first, so that >>= is not read as >. */
const ORDER_FOLLOWED_BY = /^((?:>>>?|<<|\*\*|\?\?|\|\||&&|[-+*/%&|^])=|===?|!==?|[<>]=?|[:,=])/;
const ORDER_KEYWORD = /^(?:auto|inherit|initial|unset|revert|revert-layer)(?![\w-])/i;
/** What may follow a whole number, or its own closing quote, for it to be the whole of what is given. */
const ORDER_ENDS = /^(?:$|[;,)}\]])/;
/** After the quote that closes the style text a number stands in: the end of the tag as well. */
const ORDER_ENDS_AFTER_TEXT = /^(?:$|[;,)}\]>]|\/>)/;
/** How a line begins that carries a calculation on from the line before. */
const ORDER_GOES_ON = /^\s*[-+*/%?|&^<>=!.]/;
const ORDER_READ_BY = /(?:getPropertyValue|removeProperty|getPropertyPriority)\s*\(\s*$/;
/** After a property that looks only read: a step, or the word by which a loop gives it its values. */
const ORDER_STEPPED_AFTER = /^(?:\+\+|--|(?:of|in)(?![\w$]))/;
/** Before it: a step in front of the names that lead to the property. */
const ORDER_STEPPED_BEFORE = /(?:\+\+|--)\s*[\w$.?()[\]'"`]*$/;

/**
 * Every stacking order `text` gives, and every mention the scan refuses.
 * `path` says what kind of file it is and is named in what is refused.
 */
function stackingOrdersIn(path, text) {
    const orders = [];
    const refused = [];
    const isSheet = path.endsWith('.css');
    const raw = path.endsWith('.js') ? scriptLines(text)
        : isSheet ? stylesheetLines(text)
        : pageCode(text).split('\n');
    const lines = raw.map(line => (ORDER_KNOWN[path] || []).reduce((s, place) => s.split(place).join(''), line));
    const refuse = (i) => {
        const entry = `${path}:${i + 1}: ${raw[i].trim().slice(0, 200)}`;
        if (!refused.includes(entry)) refused.push(entry);
    };
    const gapOff = s => s.replace(ORDER_GAP, '');
    /** The next line with anything on it, without the space it begins with, and its number. */
    const lineAfter = (i) => {
        for (let j = i + 1; j < lines.length; j++) if (lines[j].trim()) return [gapOff(lines[j]), j];
        return ['', lines.length];
    };
    lines.forEach((line, i) => {
        // A property's name can be written with an escape (z-inde\78), which
        // nothing here would read; a stylesheet has no other use for a
        // backslash outside a string.
        if (isSheet && line.replace(/(["'])(?:\\.|(?!\1)[^\\])*\1/g, '').replace(/url\([^)]*\)/gi, '').includes('\\')) refuse(i);
        for (const m of line.matchAll(ORDER_NAME)) {
            const front = line.slice(0, m.index);
            const behind = line.slice(m.index + m[0].length);
            // 'z-index' as a string of its own, or the name in style text.
            const quote = /['"`]$/.test(front) && behind.startsWith(front.slice(-1)) ? front.slice(-1) : '';
            const inStyleText = m[0].includes('-') && !quote;
            let at = i;
            let after = gapOff(quote ? behind.slice(1) : behind);
            const closesCall = after.startsWith(')');
            // Past the brackets that close around the name: ['z-index'], ('z-index').
            after = gapOff(after.replace(/^[\s)\]]+/, ''));
            if (!after) [after, at] = lineAfter(at);
            const follows = after.match(ORDER_FOLLOWED_BY);
            if (!follows) {
                // Nothing is given here: harmless in the forms named above, and in no other.
                const before = quote ? front.slice(0, -1) : front;
                // 'z-index' + rest, z-index${rest}, and z-index&#58; in markup, where a character reference stands for the colon.
                const joinedOn = /^(?:['"`]\s*\+|\$\{|&)/.test(after);
                // A property that is read and written at once: stepped (zIndex++,
                // ++el.style.zIndex), or given by a loop (for (el.style.zIndex of list)).
                const written = !inStyleText && (ORDER_STEPPED_AFTER.test(after) || ORDER_STEPPED_BEFORE.test(before));
                const harmless = quote
                    ? (closesCall && ORDER_READ_BY.test(before)) || /(?:[\w$)\]]|\?\.)\[\s*$/.test(before)
                    : (inStyleText && !joinedOn) || /\.\s*$/.test(before);
                if (!harmless || written) refuse(i);
                continue;
            }
            const op = follows[1];
            if (/^(?:===?|!==?|[<>]=?)$/.test(op)) continue;      // a comparison
            if (op.length > 1) { refuse(i); continue; }           // += and its kind
            let given = gapOff(after.slice(op.length));
            if (!given) [given, at] = lineAfter(at);
            // The value's own quote, where it has one.
            const own = /^['"`]/.test(given) ? given[0] : '';
            const value = own ? given.slice(1) : given;
            if (own && value.startsWith(own) && ORDER_ENDS.test(gapOff(value.slice(1)))) continue;    // '' : an order taken off
            const keyword = value.match(ORDER_KEYWORD);
            if (keyword && (own ? value.slice(keyword[0].length).startsWith(own) : inStyleText)) continue;
            const number = value.match(/^-?\d+(?![\w.])/);
            if (!number) { refuse(i); continue; }
            let rest = value.slice(number[0].length);
            let isWhole;
            if (own) {
                // '5': its own quote closes it, and the statement or the list ends.
                isWhole = rest.trimStart().startsWith(own);
                rest = gapOff(rest.trimStart().slice(1));
                isWhole = isWhole && ORDER_ENDS.test(rest);
            } else if (/^\s*['"`]/.test(rest)) {
                // z-index:5" : the quote closes the style text the number stands in.
                const afterQuote = rest.replace(/^\s*['"`]/, '');
                rest = gapOff(afterQuote);
                isWhole = ORDER_ENDS_AFTER_TEXT.test(rest) || /^\s+[A-Za-z_]/.test(afterQuote);
            } else {
                rest = gapOff(rest);
                isWhole = ORDER_ENDS.test(rest) || /^!important(?![\w-])/i.test(rest);
            }
            // A number that ends its line, and a next line that goes on with it.
            if (isWhole && !rest && ORDER_GOES_ON.test(lineAfter(at)[0])) isWhole = false;
            if (isWhole) orders.push(Number(number[0]));
            else refuse(i);
        }
    });
    // The top layer is looked for in the whole text, since a tag may run
    // over lines; a known place is blanked out first, and only where it is
    // the whole of a name.
    let all = raw.join('\n');
    for (const place of TOP_LAYER_KNOWN[path] || []) {
        const exact = new RegExp(`(?<![\\w$.])${place.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}(?![\\w$])`, 'g');
        all = all.replace(exact, found => ' '.repeat(found.length));
    }
    for (const m of all.matchAll(TOP_LAYER_NAME)) {
        // Named by the line the match ends on: for a tag, the line of the attribute.
        refuse(all.slice(0, m.index + m[0].length).split('\n').length - 1);
    }
    return { orders, refused };
}

/**
 * The highest stacking order any served stylesheet, script or page gives an
 * element, the sign-in check's own two files left out.
 */
function highestStackingOrderElsewhere() {
    // Folders at the top of the tree that are not the app. The mockups are
    // served, and are pages of their own with no sign-in on them.
    const skip = new Set(['node_modules', 'tests', 'docs', 'data', 'scripts', 'breakside_server', 'breakside_vision', 'mockups']);
    const own = new Set(['auth/captcha.js', 'landing/captcha.js']);
    let highest = 0;
    let filesRead = 0;
    const refused = [];
    const walk = (dir) => {
        for (const entry of readdirSync(join(repoRoot, dir), { withFileTypes: true })) {
            const path = dir ? `${dir}/${entry.name}` : entry.name;
            if (entry.name.startsWith('.') || skip.has(path)) continue;
            if (entry.isDirectory()) { walk(path); continue; }
            if (!/\.(css|js|html)$/.test(entry.name) || own.has(path)) continue;
            filesRead += 1;
            const found = stackingOrdersIn(path, read(path));
            highest = Math.max(highest, ...found.orders);
            refused.push(...found.refused);
        }
    };
    walk('');
    assert.deepEqual(refused, [], 'a stacking order the scan cannot weigh, or a name that is a way into the top layer (the comment above stackingOrdersIn says what is read, and what to do about a line it refuses)');
    assert.ok(filesRead > 100, 'the scan sees the app');
    assert.ok(highest >= 10000, 'and its dialogs and toasts');
    for (const [path, places] of [...Object.entries(TOP_LAYER_KNOWN), ...Object.entries(ORDER_KNOWN)]) {
        for (const place of places) assert.ok(read(path).includes(place), `${path} still has: ${place}`);
    }
    return highest;
}

test('the stacking-order scan reads each spelling of an order, or refuses it', () => {
    const scan = (text, path = 'x.js') => stackingOrdersIn(path, text);
    // Read, whichever way it is written.
    for (const [text, order, path] of [
        ['.x { z-index: 2147483647; }', 2147483647, 'x.css'],
        ['.x { position: fixed; z-index:12 !important }', 12, 'x.css'],
        ['.x { z-index: 14 }', 14, 'x.css'],
        ['.x { position: fixed; Z-INDEX: 2147483641; }', 2147483641, 'x.css'],
        ['.x { z-index: 23\n}', 23, 'x.css'],
        ['<div style="position:fixed;z-index:9;top:0">', 9, 'x.html'],
        ['<div style="z-index:15" class="x">', 15, 'x.html'],
        ['<div style="z-index:16">', 16, 'x.html'],
        ['<div STYLE="Z-Index:24"/>', 24, 'x.html'],
        ['el.style.zIndex = 7;', 7],
        ['el.style.zIndex = 17', 17],
        ["el.style.zIndex = '8';", 8],
        ["Object.assign(el.style, { zIndex: 10 });", 10],
        ["Object.assign(el.style, { zIndex: 18, top: 0 });", 18],
        ["Object.assign(el.style, { 'z-index': '11' });", 11],
        ["el.style['z-index'] = 2147483647;", 2147483647],
        ["el.style[('z-index')] = 2147483642;", 2147483642],
        ["el.style.setProperty('z-index', '13');", 13],
        ["el.setAttribute('style', 'position:fixed;z-index:19');", 19],
        ['.x { z-index: -1; }', -1, 'x.css'],
        // A comment between the name and what follows it.
        ["el.style.cssText = 'position:fixed;z-index/**/:2147483640';", 2147483640],
        ['el.style.zIndex /* above the rest */ = 22;', 22],
        // Broken over lines, at the name or after it; a comment line between.
        ['el.style.zIndex =\n    2147483647;', 2147483647],
        ['el.style.zIndex\n    = 2147483646;', 2147483646],
        ['el.style.zIndex\n    // above every dialog\n    = 2147483639;', 2147483639],
        ['.x { z-index:\n  2147483645; }', 2147483645, 'x.css'],
        ["el.style.setProperty('z-index'\n    , '2147483644');", 2147483644],
        ["el.style.setProperty('z-index',\n    '2147483643');", 2147483643],
        ['Object.assign(el.style, {\n    zIndex: 21\n    , top: 0 });', 21],
    ]) {
        assert.deepEqual(scan(text, path), { orders: [order], refused: [] }, text);
    }
    // A stylesheet has no line comments: the browser reads on from a line
    // that begins with //, and so does the scan.
    assert.deepEqual(scan('.x { position: fixed;\n// note; z-index: 2147483647; }', 'x.css'), { orders: [2147483647], refused: [] });
    // Nor does a slash-star open a comment inside an address or after a backslash.
    assert.deepEqual(
        scan('.a { background: url(          //example.com/*.png); }\n.x { z-index: 2147483638; }\n/* end */', 'x.css'),
        { orders: [2147483638], refused: [] });
    // Refused: an order that is not a whole number written out.
    for (const [text, path] of [
        ['.x { z-index: var(--top); }', 'x.css'],
        ['.x { z-index: calc(1 + 2); }', 'x.css'],
        ["el.style.setProperty('z-index', order);"],
        ["Object.assign(el.style, { 'z-index': order });"],
        ['el.style.zIndex = order;'],
        ['el.style.zIndex++;'],
        ['<div style="position:fixed;z-index&#58;2147483647">', 'x.html'],
        ['host.innerHTML = `<div style="z-index&colon;2147483647">`;'],
        ['++el.style.zIndex;'],
        ['--panel.el.style.zIndex;'],
        ["el.style['z-index']++;"],
        ['for (el.style.zIndex of [1, 2147483647]) {}'],
        ["for (el.style['z-index'] in orders) {}"],
        ['el.style.zIndex = 1e12;'],
        ['el.style.zIndex = 0x7fffffff;'],
        ['el.style.zIndex = 2147483647n;'],
        ["el.style.zIndex = '' + order;"],
        ['el.style.zIndex += 5;'],
        ['el.style.zIndex ??= 99999;'],
        ['el.style.zIndex >>= 1;'],
        ['el.style.zIndex = `${order}`;'],
        // A variable is one whatever it is called.
        ['el.style.zIndex = initial;'],
        ['Object.assign(el.style, { zIndex: auto });'],
        ["el.style.setProperty('z-index', unset);"],
        // A number that something follows is not the order the page gets.
        ['el.style.zIndex = 10000 + depth;'],
        ['el.style.zIndex = 10000 + depth * 1e9;'],
        ['Object.assign(el.style, { zIndex: 1000 * layer });'],
        ["el.style.cssText = 'position:fixed;z-index:21' + '47483647';"],
        ['el.style.cssText = `z-index:2${rest}`;'],
        ["el.style.zIndex = '21'.padEnd(10, '4');"],
        ['el.style.zIndex = 5 // and why'],
        ['el.style.zIndex = 5 > depth ? 2147483647 : 0;'],
        ["el.style.zIndex = '5' > depth ? 2147483647 : 0;"],
        ['el.style.zIndex = 5 ? 2147483647 : 0;'],
        ['<div style=z-index:5>', 'x.html'],
        // Given on the next line, or carried on there.
        ['el.style.zIndex =\n    order;'],
        ['el.style.zIndex\n    = 10000 + depth;'],
        ['el.style.zIndex = 2147483\n    * 1000 + depth;'],
        ["el.style.zIndex = '21'\n    + rest;"],
        ["el.style.cssText = 'z-index:21'\n    + rest;"],
        ['el.style.zIndex = 5\n    ? 2147483647 : 0;'],
        ['.x { z-index:\n  var(--top); }', 'x.css'],
        ["Object.assign(el.style, {\n    zIndex:\n        topOf(el),\n});"],
        // The name with nothing given to it, kept or handed on.
        ["const ORDER = 'z-index';\nel.style.setProperty(ORDER, '2147483647');"],
        ["for (const name of ['top', 'z-index']) el.style.setProperty(name, values[name]);"],
        ["for (const name of ['z-index']) el.style.setProperty(name, value);"],
        ["setStyle(el, 'z-index');"],
        ["const place = (el, top, zIndex) => Object.assign(el.style, { position: 'fixed', top, zIndex });"],
        ['Object.assign(el.style, { zIndex });'],
        ['function raise(el, zIndex) { apply(el, zIndex); }'],
        // Style text that stops at the name and is joined to the rest.
        ["el.style.cssText = 'position:fixed;z-index' + ':2147483647';"],
        ['el.style.cssText = `position:fixed;z-index${colon}2147483647`;'],
        // A name written with an escape, in a stylesheet.
        ['.x { position: fixed; z-inde\\78: 2147483647; }', 'x.css'],
        ['.x { --note: \\/*; position: fixed; }', 'x.css'],
    ]) {
        const found = scan(text, path);
        assert.deepEqual(found.orders, [], text);
        assert.equal(found.refused.length, 1, text);
    }
    // Refused: the ways into the top layer, however the name is reached.
    for (const text of [
        'dialog.showModal();',
        'dialog.showModal?.();',
        "dialog['showModal']();",
        'const open = dialog.showModal.bind(dialog);',
        'const { showModal } = dialog;',
        'el.showPopover();',
        'el.showPopover?.();',
        "el.popover = 'manual'; el.togglePopover(true);",
        "el.popover ??= 'auto';",
        "el.setAttribute('popover', 'auto');",
        "el.toggleAttribute('popover');",
        "el['popover'] = 'auto';",
        "Object.assign(el, { popover: 'auto' });",
        "Object.assign(el, { 'id': 'menu', 'popover': 'auto' });",
        'Object.assign(el, { id, popover });',
        "const ATTRIBUTE = 'popover';",
        "button.setAttribute('popovertarget', 'menu');",
        'button.popoverTargetElement = menu;',
        'video.requestFullscreen();',
        'video.requestFullscreen?.();',
        'video.webkitRequestFullscreen();',
        'video.webkitRequestFullScreen();',
        'video.mozRequestFullScreen();',
        'video.msRequestFullscreen();',
        'video.webkitEnterFullscreen();',
        "video.webkitSetPresentationMode('fullscreen');",
        'if (video.requestFullscreen) start(video);',
        'frame.allowFullscreen = true;',
        'const html = `<div class="menu" popover>`;',
        'const html = `<div id="sort" aria-label="Sort A -> Z" popover>by name</div>`;',
        'const html = `<button popovertarget="sort">Sort</button>`;',
        'const html = `<iframe src="${src}" allowfullscreen></iframe>`;',
        'const html = `<iframe src="${src}" allow="autoplay; fullscreen"></iframe>`;',
        "frame.allow = 'fullscreen';",
        "frame.setAttribute('allow', 'fullscreen');",
        "button.command = 'request-fullscreen';",
        "button.command = 'show-modal';",
        "button.command = 'toggle-popover';",
        'document.startViewTransition(() => update());',
        'document.startViewTransition?.(update);',
        'const html = `<button commandfor="d" command="show-modal">Open</button>`;',
    ]) {
        assert.equal(scan(text).refused.length, 1, text);
    }
    for (const text of [
        '<div popover id="menu">',
        '<div id="menu" POPOVER>menu</div>',
        '<div id="sort" aria-label="Sort A -> Z" popover>by name</div>',
        '<button popovertarget="menu">Menu</button>',
        '<button commandfor="d" command="show-modal">Open</button>',
        '<button commandfor="d" command="SHOW-POPOVER">Open</button>',
        '<iframe src="x.html" allowfullscreen></iframe>',
    ]) {
        assert.equal(scan(text, 'x.html').refused.length, 1, text);
    }
    for (const text of [
        '@view-transition { navigation: auto; }',
        '.card { view-transition-name: card; }',
        '::view-transition-old(root) { animation-duration: 30s; }',
    ]) {
        assert.equal(scan(text, 'x.css').refused.length, 1, text);
    }
    // A tag may run over lines; the line of the attribute is the one named.
    assert.deepEqual(scan('<p>one</p>\n<div id="menu"\n     popover>menu</div>', 'x.html').refused, ['x.html:3: popover>menu</div>']);
    assert.equal(scan('<div id="menu"\n     class="x"\n     popover="auto"></div>', 'x.html').refused.length, 1);
    // Harmless, and passed over.
    for (const [text, path] of [
        ['.x { z-index: auto; }', 'x.css'],
        ['.x { z-index: inherit }', 'x.css'],
        ['.x { z-index: AUTO; }', 'x.css'],
        ['.x { transition: z-index 0.2s; will-change: z-index; }', 'x.css'],
        ['.x { --z-index-toast: 10000; }', 'x.css'],
        ['.x::after { content: "\\201C"; background: url(a\\ b.png); }', 'x.css'],
        ['/* z-index: above the toast */', 'x.css'],
        ['/*\n * the strip has the highest z-index: see captcha.js\n */', 'x.css'],
        ['.x { color: red; } /* z-index: above the toast */', 'x.css'],
        ['.x { color: red; } /* above what showModal opens */', 'x.css'],
        ['<div style="z-index:auto">', 'x.html'],
        ["el.style.zIndex = '';"],
        ["el.style.zIndex = 'auto';"],
        ["Object.assign(el.style, { zIndex: 'auto' });"],
        ["el.style.setProperty('z-index', 'initial');"],
        ["el.style.cssText = 'position:fixed;z-index:auto';"],
        ["el.style.transition = 'z-index 0.2s';"],
        ["if (el.style.zIndex === '5') {}"],
        ["if (Number(el.style.zIndex) >= 5) {}"],
        ["if (el.style.zIndex\n    === '5') {}"],
        ['const order = el.style.zIndex;\nconst next = order + 1;'],
        ['count++; const order = el.style.zIndex;'],
        ['const next = Number(el.style.zIndex) + 1;'],
        ['const next = el.style.zIndex || 0; index++;'],
        ['.x { transition: z-index 0.2s ease-in; }', 'x.css'],
        ['<p>the toast has a z-index of its own, and the strip is above it</p>', 'x.html'],
        ['const order = getComputedStyle(el)?.zIndex;'],
        ["const order = el.style['z-index'];"],
        ["const order = getComputedStyle(el).getPropertyValue('z-index');"],
        ["el.style.removeProperty('z-index');"],
        ['// the toast has a z-index of its own', 'x.js'],
        ['// opened with showModal() once, and no longer', 'x.js'],
        ['// the popover closes on its own', 'x.js'],
        ['const zIndexes = [];'],
        ['.menu-popover { color: red; } .menu:popover-open { color: red; }', 'x.css'],
        ['<div class="set-picker-popover popover-anchor">', 'x.html'],
        ['showModalDialogFor(game); const requestFullscreenLater = 1;'],
        ["el.classList.add('show-modal-open', 'do-not-show-modal', 'tab-fullscreen');"],
        ['.panel.tab-fullscreen { top: 0; }', 'x.css'],
        ['.review-transition { transition: opacity 0.2s; }', 'x.css'],
        ['<!-- z-index: above the toast; a popover; fullscreen -->\n<p>text</p>', 'x.html'],
        ["document.addEventListener('fullscreenchange', onChange); if (document.fullscreenElement) leave();"],
        ['const startViewTransitionLater = 1; preview-transition();'],
    ]) {
        assert.deepEqual(scan(text, path || 'x.js'), { orders: [], refused: [] }, text);
    }
    // What the scan is known to get wrong, it gets wrong towards refusing: a comment
    // at the end of a line of a script that spells an order or a top-layer
    // name, a function of the app's own with such a name, a class or a
    // variable called popover, a read of that property, a variable of the
    // app's own called zIndex, a list of properties, and words in a page
    // that read like an order or hold the word.
    for (const [text, path] of [
        ['run(); // z-index: above the toast'],
        ['run(); // no showModal() here'],
        ['run(); // the popover closes on its own'],
        ['panel.showModal(game);'],
        ['.show-modal { display: block; }', 'x.css'],
        ['.popover { color: red; }', 'x.css'],
        ["if (el.popover === 'auto') {}"],
        ['const popover = document.getElementById("menu");'],
        ['const zIndex = Number(getComputedStyle(el).zIndex);'],
        ['.x { will-change: z-index, top; }', 'x.css'],
        ['<p>Give it a z-index: above the toast.</p>', 'x.html'],
        ['<p>pick from a popover, or drag</p>', 'x.html'],
        ['<p>Turn your phone for fullscreen.</p>', 'x.html'],
        ['video:fullscreen { object-fit: contain; }', 'x.css'],
    ]) {
        assert.equal(scan(text, path || 'x.js').refused.length, 1, text);
    }
    // The home page's video is the one way into the top layer there is, and
    // only under its own name.
    assert.deepEqual(scan('if (fieldDemoVideo.requestFullscreen) {\n    fieldDemoVideo.requestFullscreen().catch(() => {});\n}', 'landing/landing.js').refused, []);
    assert.deepEqual(scan('try { fieldDemoVideo.webkitEnterFullscreen(); } catch (_) {}', 'landing/landing.js').refused, []);
    assert.equal(scan('otherVideo.requestFullscreen();', 'landing/landing.js').refused.length, 1);
    assert.equal(scan('secondfieldDemoVideo.requestFullscreen();', 'landing/landing.js').refused.length, 1);
    assert.equal(scan('page.fieldDemoVideo.requestFullscreen();', 'landing/landing.js').refused.length, 1);
    assert.equal(scan('fieldDemoVideo.requestFullscreen();', 'landing/other.js').refused.length, 1);
    // The one order named as known is passed over in its own file only.
    const known = 'style:"height:64pt;z-index:10"+(e[1].hidden?";visibility:hidden":"")';
    assert.deepEqual(scan(known, 'vendor/xlsx.mini.min.js'), { orders: [], refused: [] });
    assert.equal(scan(known, 'vendor/other.js').refused.length, 1);
});

// ── the two copies ──────────────────────────────────────────────────────

const twinSource = read('landing/captcha.js');

const COPIES = {
    'auth/captcha.js': {
        make: (env, siteKey) => createCaptcha({ siteKey, win: env.win, doc: env.doc }),
        // As auth/auth.js calls it: with whether its check is switched on.
        describe: (error, siteKey = KEY) => {
            const env = makeEnv();
            return describeCaptchaError(error, createCaptcha({ siteKey, win: env.win, doc: env.doc }).enabled);
        },
    },
    'landing/captcha.js': {
        // The twin reads the page's globals; give it the stand-ins.
        make: (env, siteKey) => {
            new Function('window', 'document', 'TURNSTILE_SITE_KEY', twinSource)(env.win, env.doc, siteKey);
            return env.win.BREAKSIDE_CAPTCHA;
        },
        describe: (error, siteKey = KEY) => {
            const env = makeEnv();
            new Function('window', 'document', 'TURNSTILE_SITE_KEY', twinSource)(env.win, env.doc, siteKey);
            return env.win.BREAKSIDE_CAPTCHA.describeError(error);
        },
    },
};

for (const [name, copy] of Object.entries(COPIES)) {
    const t = (title, fn) => test(`${name}: ${title}`, fn);

    // ── inert without a key ─────────────────────────────────────────────

    t('with no site key it does nothing at all', async () => {
        for (const noKey of ['', '   ', undefined, null, 42, {}]) {
            const env = makeEnv();
            const check = copy.make(env, noKey);
            assert.equal(check.enabled, false);
            assert.equal(await check.getToken(), undefined);
            assert.equal(await check.prepare(), false);
            assert.deepEqual(env.head.children, []);
            assert.deepEqual(env.body.children, []);
            assert.deepEqual(env.timers, []);
        }
    });

    // ── the usual path ──────────────────────────────────────────────────

    t('the first token loads the script once and runs the widget', async () => {
        const env = makeEnv();
        const api = makeTurnstile();
        const check = copy.make(env, KEY);
        assert.equal(check.enabled, true);

        const asked = check.getToken();
        await settle();
        assert.deepEqual(env.scripts().map(s => s.src), [SCRIPT_URL]);
        assert.equal(env.scripts()[0].async, true);
        assert.deepEqual(api.calls, [], 'nothing can run before the script arrives');

        env.arrive(api);
        await settle();
        assert.deepEqual(api.calls, ['render', 'execute widget-1']);
        const { params, element } = api.widgets[0];
        assert.equal(params.sitekey, KEY);
        assert.equal(params.execution, 'execute');
        assert.equal(params.appearance, 'interaction-only');
        assert.equal(params.retry, 'never');
        assert.equal(params['refresh-expired'], 'never');
        assert.equal(params['refresh-timeout'], 'never');
        assert.equal(typeof params['timeout-callback'], 'function');
        assert.equal(params['response-field'], false);
        // The widget sits in an element of the check's own, added to the page.
        assert.equal(env.body.children.length, 1);
        assert.ok(env.body.children[0].children[0].children.includes(element));

        params.callback('token-1');
        assert.equal(await asked, 'token-1');

        // Put away a moment later, not from inside the widget's own callback:
        // reset is what takes a ticked box off the page again.
        assert.deepEqual(api.calls, ['render', 'execute widget-1']);
        env.fire(0);
        assert.deepEqual(api.calls, ['render', 'execute widget-1', 'reset widget-1']);
        assert.deepEqual(env.liveTimers(), [], 'no timer is left running');
    });

    t('every later token is a fresh run of the same widget', async () => {
        const env = makeEnv();
        const api = makeTurnstile();
        const check = copy.make(env, KEY);

        const first = check.getToken();
        await settle();
        env.arrive(api);
        await settle();
        api.widgets[0].params.callback('token-1');
        assert.equal(await first, 'token-1');
        env.fire(0);

        const second = check.getToken();
        await settle();
        // One script, one widget; the reset after the first run is what lets
        // it run again, and it is not done twice.
        assert.equal(env.scripts().length, 1);
        assert.deepEqual(api.calls, ['render', 'execute widget-1', 'reset widget-1', 'execute widget-1']);
        api.widgets[0].params.callback('token-2');
        assert.equal(await second, 'token-2');
        env.fire(0);
        assert.deepEqual(api.calls, [
            'render', 'execute widget-1', 'reset widget-1', 'execute widget-1', 'reset widget-1',
        ]);
        assert.deepEqual(env.liveTimers(), []);
    });

    t('requests wait their turn', async () => {
        const env = makeEnv({ turnstile: makeTurnstile() });
        const api = env.win.turnstile;
        const check = copy.make(env, KEY);

        const first = check.getToken();
        const second = check.getToken();
        await settle();
        assert.deepEqual(api.calls, ['render', 'execute widget-1'], 'the second has not started');

        api.widgets[0].params.callback('token-1');
        assert.equal(await first, 'token-1');
        await settle();
        // The second took the widget before the first was put away, so it
        // reset the widget itself.
        const secondRun = ['render', 'execute widget-1', 'reset widget-1', 'execute widget-1'];
        assert.deepEqual(api.calls, secondRun);
        // The first run's putting-away comes due now, and must leave the
        // second run alone: a reset here would stop it.
        env.fire(0);
        assert.deepEqual(api.calls, secondRun);

        api.widgets[0].params.callback('token-2');
        assert.equal(await second, 'token-2');
        env.fire(0);
        assert.deepEqual(api.calls, [...secondRun, 'reset widget-1']);
        assert.deepEqual(env.liveTimers(), []);
    });

    t('a request waiting behind a failed one still gets its run', async () => {
        const env = makeEnv({ turnstile: makeTurnstile() });
        const api = env.win.turnstile;
        const check = copy.make(env, KEY);

        const first = check.getToken();
        const second = check.getToken();
        await settle();
        api.widgets[0].params['error-callback']('300030');
        assert.equal(await first, undefined);
        await settle();
        env.fire(0);
        assert.deepEqual(api.calls, ['render', 'execute widget-1', 'reset widget-1', 'execute widget-1']);

        api.widgets[0].params.callback('token-2');
        assert.equal(await second, 'token-2');
    });

    t('a script that is already on the page is used as it is', async () => {
        const env = makeEnv({ turnstile: makeTurnstile() });
        const check = copy.make(env, KEY);
        const asked = check.getToken();
        await settle();
        assert.deepEqual(env.scripts(), []);
        env.win.turnstile.widgets[0].params.callback('token-1');
        assert.equal(await asked, 'token-1');
    });

    t('prepare() gets the widget ready without running it', async () => {
        const env = makeEnv();
        const api = makeTurnstile();
        const check = copy.make(env, KEY);

        const ready = check.prepare();
        await settle();
        env.arrive(api);
        assert.equal(await ready, true);
        assert.deepEqual(api.calls, ['render']);

        const asked = check.getToken();
        await settle();
        assert.equal(env.scripts().length, 1);
        assert.deepEqual(api.calls, ['render', 'execute widget-1']);
        api.widgets[0].params.callback('token-1');
        assert.equal(await asked, 'token-1');
    });

    // ── never in the way ────────────────────────────────────────────────

    t('a widget error answers undefined, is marked as handled, and the widget is put away', async () => {
        const env = makeEnv({ turnstile: makeTurnstile() });
        const api = env.win.turnstile;
        const check = copy.make(env, KEY);
        const asked = check.getToken();
        await settle();
        const handled = api.widgets[0].params['error-callback']('110200');
        assert.equal(handled, true);
        assert.equal(await asked, undefined);
        assert.match(env.warnings.join('\n'), /110200/);

        // Put away a moment later, not from inside the widget's own callback.
        assert.deepEqual(api.calls, ['render', 'execute widget-1']);
        env.fire(0);
        assert.deepEqual(api.calls, ['render', 'execute widget-1', 'reset widget-1']);
        assert.deepEqual(env.liveTimers(), []);
    });

    t('an error while nobody is waiting only means the next run starts afresh', async () => {
        const env = makeEnv({ turnstile: makeTurnstile() });
        const api = env.win.turnstile;
        const check = copy.make(env, KEY);
        assert.equal(await check.prepare(), true);

        // Reported as the widget comes up: a site key the page's host is not
        // listed for, say.
        api.widgets[0].params['error-callback']('110200');
        assert.deepEqual(env.liveTimers(), []);
        assert.deepEqual(api.calls, ['render']);

        const asked = check.getToken();
        await settle();
        assert.deepEqual(api.calls, ['render', 'reset widget-1', 'execute widget-1']);
        api.widgets[0].params.callback('token-1');
        assert.equal(await asked, 'token-1');
    });

    t('a browser the widget does not support answers undefined', async () => {
        const env = makeEnv({ turnstile: makeTurnstile() });
        const check = copy.make(env, KEY);
        const asked = check.getToken();
        await settle();
        env.win.turnstile.widgets[0].params['unsupported-callback']();
        assert.equal(await asked, undefined);
    });

    t('an empty or odd token answers undefined', async () => {
        for (const odd of ['', undefined, null, 7, {}]) {
            const env = makeEnv({ turnstile: makeTurnstile() });
            const check = copy.make(env, KEY);
            const asked = check.getToken();
            await settle();
            env.win.turnstile.widgets[0].params.callback(odd);
            assert.equal(await asked, undefined);
        }
    });

    t('a widget that neither answers nor asks is given up on after twenty seconds', async () => {
        const env = makeEnv({ turnstile: makeTurnstile() });
        const api = env.win.turnstile;
        const check = copy.make(env, KEY);
        const asked = check.getToken();
        await settle();
        assert.deepEqual(env.liveTimers().map(timer => timer.ms), [20000]);

        env.fire(20000);
        assert.equal(await asked, undefined);
        env.fire(0);
        assert.deepEqual(api.calls, ['render', 'execute widget-1', 'reset widget-1']);
        assert.deepEqual(env.liveTimers(), []);

        // An answer that arrives afterwards belongs to nobody.
        api.widgets[0].params.callback('late-token');
        await settle();
        assert.deepEqual(env.liveTimers(), []);

        const next = check.getToken();
        await settle();
        api.widgets[0].params.callback('token-2');
        assert.equal(await next, 'token-2');
    });

    t('once the widget asks for a tick, the person has two minutes', async () => {
        const env = makeEnv({ turnstile: makeTurnstile() });
        const api = env.win.turnstile;
        const check = copy.make(env, KEY);
        const asked = check.getToken();
        await settle();

        const { params } = api.widgets[0];
        const waits = () => env.liveTimers().map(timer => timer.ms).filter(ms => ms > 1000);
        params['before-interactive-callback']();
        assert.deepEqual(waits(), [120000], 'the short wait is over');
        params['after-interactive-callback']();
        assert.deepEqual(waits(), [120000]);

        env.fire(120000);
        assert.equal(await asked, undefined);
        assert.equal(env.body.children[0].children[0].children[0].textContent, '', 'the caption is taken away');
        env.fire(0);
        assert.deepEqual(api.calls, ['render', 'execute widget-1', 'reset widget-1']);
        assert.equal(env.doc.activeElement, env.body, 'and the panel does not keep the focus');
        assert.deepEqual(env.liveTimers(), []);
    });

    t('a widget that asks again does not win the person more time', async () => {
        const env = makeEnv({ turnstile: makeTurnstile() });
        const api = env.win.turnstile;
        const check = copy.make(env, KEY);
        const asked = check.getToken();
        await settle();

        const { params } = api.widgets[0];
        params['before-interactive-callback']();
        params['after-interactive-callback']();
        params['before-interactive-callback']();
        params['before-interactive-callback']();
        const long = env.timers.filter(timer => timer.ms === 120000);
        assert.equal(long.length, 1, 'the two minutes are started once');
        assert.equal(long[0].cleared, false);
        assert.equal(env.body.children[0].children[0].focused, 1, 'and the focus is moved once');

        env.fire(120000);
        assert.equal(await asked, undefined);
    });

    t('a box nobody ticks in time ends the request, and the next one starts the widget afresh', async () => {
        const env = makeEnv({ turnstile: makeTurnstile() });
        const api = env.win.turnstile;
        const check = copy.make(env, KEY);
        const asked = check.getToken();
        await settle();

        const { params } = api.widgets[0];
        params['before-interactive-callback']();
        params['timeout-callback']();
        assert.equal(await answerOf(asked), undefined);
        assert.match(env.warnings.join('\n'), /not answered in time/);
        assert.equal(env.body.children[0].children[0].children[0].textContent, '');
        env.fire(0);
        assert.deepEqual(api.calls, ['render', 'execute widget-1', 'reset widget-1']);

        const next = check.getToken();
        await settle();
        assert.deepEqual(api.calls, ['render', 'execute widget-1', 'reset widget-1', 'execute widget-1']);
        params.callback('token-2');
        assert.equal(await next, 'token-2');
    });

    t('a timeout reported while nobody is waiting only means the next run starts afresh', async () => {
        const env = makeEnv({ turnstile: makeTurnstile() });
        const api = env.win.turnstile;
        const check = copy.make(env, KEY);
        assert.equal(await check.prepare(), true);
        api.widgets[0].params['timeout-callback']();
        assert.deepEqual(env.liveTimers(), []);

        const asked = check.getToken();
        await settle();
        assert.deepEqual(api.calls, ['render', 'reset widget-1', 'execute widget-1']);
        api.widgets[0].params.callback('token-1');
        assert.equal(await asked, 'token-1');
    });

    t('an error reported while the widget is being drawn means the first run starts with a reset', async () => {
        const env = makeEnv({ turnstile: makeTurnstile({ renderReports: '110200' }) });
        const api = env.win.turnstile;
        const check = copy.make(env, KEY);
        const asked = check.getToken();
        await settle();
        assert.deepEqual(api.calls, ['render', 'reset widget-1', 'execute widget-1']);
        api.widgets[0].params.callback('token-1');
        assert.equal(await asked, 'token-1');
    });

    t('a tick asked for while nobody is waiting starts no timer and shows no caption', async () => {
        const env = makeEnv({ turnstile: makeTurnstile() });
        const check = copy.make(env, KEY);
        assert.equal(await check.prepare(), true);
        env.win.turnstile.widgets[0].params['before-interactive-callback']();
        assert.deepEqual(env.liveTimers(), []);
        const panel = env.body.children[0].children[0];
        assert.equal(panel.children[0].textContent, '');
        assert.equal(panel.style.props.background, undefined, 'the panel was never dressed');
        assert.equal(panel.focused, 0);
    });

    t('a widget that could not be put away and asks again gets no caption, and one more try', async () => {
        const env = makeEnv({ turnstile: makeTurnstile() });
        const api = env.win.turnstile;
        const check = copy.make(env, KEY);
        const asked = check.getToken();
        await settle();
        const { params } = api.widgets[0];
        const panel = env.body.children[0].children[0];
        const caption = panel.children[0];

        // It asks, nobody ticks, it gives up: the run is over.
        params['before-interactive-callback']();
        assert.notEqual(caption.textContent, '');
        params['timeout-callback']();
        assert.equal(await answerOf(asked), undefined);
        assert.equal(caption.textContent, '');
        // Putting it away fails this once.
        api.resetThrows = true;
        env.fire(0);
        api.resetThrows = false;
        assert.deepEqual(api.calls, ['render', 'execute widget-1', 'reset widget-1']);
        assert.deepEqual(env.liveTimers(), []);

        // Still on the page, it asks again. Nobody is waiting for it.
        params['before-interactive-callback']();
        assert.equal(caption.textContent, '', 'no caption for a box that answers nothing');
        assert.equal(panel.style.props.background, 'transparent');
        assert.equal(panel.style.props.padding, '0');
        assert.equal(panel.focused, 1, 'and the focus is not moved a second time');
        assert.deepEqual(env.liveTimers().map(timer => timer.ms), [0], 'it is put away once more');
        env.fire(0);
        assert.deepEqual(api.calls, ['render', 'execute widget-1', 'reset widget-1', 'reset widget-1']);

        // Put away now: asking yet again changes nothing, and the next
        // request runs it without another reset.
        params['before-interactive-callback']();
        assert.deepEqual(env.liveTimers(), []);
        assert.equal(caption.textContent, '');
        const next = check.getToken();
        await settle();
        assert.deepEqual(api.calls.slice(4), ['execute widget-1']);
        params.callback('token-2');
        assert.equal(await next, 'token-2');
    });

    t('a script that cannot be loaded answers undefined, and the next request tries again', async () => {
        const env = makeEnv();
        const check = copy.make(env, KEY);

        const asked = check.getToken();
        await settle();
        env.scripts()[0].dispatch('error');
        assert.equal(await asked, undefined);
        assert.deepEqual(env.scripts(), [], 'the failed tag is taken out again');
        assert.deepEqual(env.liveTimers(), []);

        const api = makeTurnstile();
        const again = check.getToken();
        await settle();
        assert.equal(env.scripts().length, 1);
        env.arrive(api);
        await settle();
        api.widgets[0].params.callback('token-1');
        assert.equal(await again, 'token-1');
    });

    t('a script that takes more than ten seconds answers undefined', async () => {
        const env = makeEnv();
        const check = copy.make(env, KEY);
        const asked = check.getToken();
        await settle();
        env.fire(10000);
        assert.equal(await asked, undefined);
    });

    t('while a slow script is still loading, no second tag is added and no request waits again', async () => {
        const env = makeEnv();
        const check = copy.make(env, KEY);
        const first = check.getToken();
        await settle();
        env.fire(10000);
        assert.equal(await first, undefined);
        // Taking the tag out would not stop the download, and the script
        // would still run when it arrived: it stays, and is the only one.
        assert.equal(env.scripts().length, 1);
        assert.deepEqual(env.liveTimers().map(timer => timer.ms), [30000],
            'the one timer left is how long this tag still counts as on its way');

        // The next request goes without a token at once.
        assert.equal(await answerOf(check.getToken()), undefined);
        assert.equal(await answerOf(check.prepare()), false);
        assert.equal(env.scripts().length, 1, 'no second copy of the script');
        assert.deepEqual(env.liveTimers().map(timer => timer.ms), [30000], 'and no second ten-second wait');

        // The script arrives late: it is there for the request after.
        const api = makeTurnstile();
        env.arrive(api);
        assert.deepEqual(env.liveTimers(), [], 'and nothing is left counting');
        const later = check.getToken();
        await settle();
        assert.equal(env.scripts().length, 1);
        assert.deepEqual(api.calls, ['render', 'execute widget-1']);
        api.widgets[0].params.callback('token-1');
        assert.equal(await later, 'token-1');
    });

    t('a slow script that fails in the end is taken out, and the next request starts a new load', async () => {
        const env = makeEnv();
        const check = copy.make(env, KEY);
        const first = check.getToken();
        await settle();
        env.fire(10000);
        assert.equal(await first, undefined);
        const slow = env.scripts()[0];

        slow.dispatch('error');
        assert.deepEqual(env.scripts(), []);
        assert.deepEqual(env.liveTimers(), []);

        const api = makeTurnstile();
        const again = check.getToken();
        await settle();
        assert.equal(env.scripts().length, 1);
        assert.notEqual(env.scripts()[0], slow);
        env.arrive(api);
        await settle();
        api.widgets[0].params.callback('token-1');
        assert.equal(await again, 'token-1');
    });

    t('a slow script that arrives late without its API is taken out as well', async () => {
        const env = makeEnv();
        const check = copy.make(env, KEY);
        const first = check.getToken();
        await settle();
        env.fire(10000);
        assert.equal(await first, undefined);
        env.arrive(undefined);
        assert.deepEqual(env.scripts(), []);
        assert.deepEqual(env.liveTimers(), []);

        const again = check.getToken();
        await settle();
        assert.equal(env.scripts().length, 1, 'the next request loads it anew');
        env.scripts()[0].dispatch('error');
        assert.equal(await again, undefined);
    });

    t('a script still not there half a minute later is no longer waited for', async () => {
        const env = makeEnv();
        const check = copy.make(env, KEY);
        const first = check.getToken();
        await settle();
        env.fire(10000);
        assert.equal(await first, undefined);
        const hanging = env.scripts()[0];

        // A download can hang for as long as the browser lets it. Half a
        // minute on, the page stops counting on this one.
        env.fire(30000);
        assert.deepEqual(env.scripts(), [hanging], 'the tag itself stays: taking it out would not stop it');
        assert.deepEqual(env.liveTimers(), []);

        // The next request loads the script anew, beside it, and waits.
        const api = makeTurnstile();
        const again = check.getToken();
        await settle();
        assert.equal(env.scripts().length, 2);
        assert.equal(env.scripts()[1].src, SCRIPT_URL);
        assert.deepEqual(env.liveTimers().map(timer => timer.ms), [10000]);
        env.arrive(api);
        await settle();
        assert.deepEqual(api.calls, ['render', 'execute widget-1']);
        api.widgets[0].params.callback('token-1');
        assert.equal(await again, 'token-1');
        env.fire(0);

        // The first download ends after all, either way: nothing changes.
        hanging.dispatch('load');
        assert.equal(env.scripts().length, 2);
        assert.equal(env.body.children.length, 1, 'still the one widget');
        const next = check.getToken();
        await settle();
        assert.deepEqual(api.calls.slice(2), ['reset widget-1', 'execute widget-1']);
        api.widgets[0].params.callback('token-2');
        assert.equal(await next, 'token-2');
        hanging.dispatch('error');
        assert.deepEqual(env.liveTimers().map(timer => timer.ms), [0], 'only the putting away of the last run');
    });

    t('when the script no longer waited for arrives first, the request waiting on the new one is served by it', async () => {
        const env = makeEnv();
        const check = copy.make(env, KEY);
        const first = check.getToken();
        await settle();
        env.fire(10000);
        assert.equal(await first, undefined);
        const hanging = env.scripts()[0];
        env.fire(30000);

        const again = check.getToken();
        await settle();
        assert.equal(env.scripts().length, 2);

        // The first download comes through; the second hangs in its turn.
        const api = makeTurnstile();
        env.win.turnstile = api;
        hanging.dispatch('load');
        await settle();
        assert.equal(await answerOf(again), 'still waiting');
        env.fire(10000);
        await settle();
        assert.deepEqual(api.calls, ['render', 'execute widget-1'], 'the API is there, whichever tag brought it');
        assert.deepEqual(env.liveTimers().map(timer => timer.ms), [20000], 'the second tag is not counted as late');
        api.widgets[0].params.callback('token-1');
        assert.equal(await again, 'token-1');

        // And no third tag afterwards.
        env.fire(0);
        const next = check.getToken();
        await settle();
        assert.equal(env.scripts().length, 2);
        api.widgets[0].params.callback('token-2');
        assert.equal(await next, 'token-2');
    });

    t('a widget drawn by an API object the page no longer has is drawn again', async () => {
        // Should a second copy of the script ever replace the first one's
        // API object, the widget the first drew means nothing to it.
        const first = makeTurnstile();
        const env = makeEnv({ turnstile: first });
        const check = copy.make(env, KEY);
        const asked = check.getToken();
        await settle();
        first.widgets[0].params.callback('token-1');
        assert.equal(await asked, 'token-1');
        env.fire(0);
        const oldBox = env.body.children[0];

        const second = makeTurnstile();
        env.win.turnstile = second;
        const next = check.getToken();
        await settle();
        assert.deepEqual(second.calls, ['render', 'execute widget-1']);
        assert.equal(env.body.children.length, 1, 'one widget on the page');
        assert.notEqual(env.body.children[0], oldBox, 'and it is the new one');
        assert.equal(env.body.children[0].attributes.id, 'signInCheck');
        assert.deepEqual(first.calls, ['render', 'execute widget-1', 'reset widget-1'], 'the old API is not asked again');
        second.widgets[0].params.callback('token-2');
        assert.equal(await next, 'token-2');
    });

    t('a request waiting on the old widget keeps it until it has its answer', async () => {
        const first = makeTurnstile();
        const env = makeEnv({ turnstile: first });
        const check = copy.make(env, KEY);
        const asked = check.getToken();
        await settle();
        const oldBox = env.body.children[0];

        env.win.turnstile = makeTurnstile();
        assert.equal(await check.prepare(), true);
        assert.deepEqual(env.body.children, [oldBox], 'not swapped under a run in flight');
        assert.deepEqual(env.win.turnstile.calls, []);
        first.widgets[0].params.callback('token-1');
        assert.equal(await asked, 'token-1');

        const next = check.getToken();
        await settle();
        assert.notEqual(env.body.children[0], oldBox);
        assert.equal(env.body.children.length, 1);
        env.win.turnstile.widgets[0].params.callback('token-2');
        assert.equal(await next, 'token-2');
    });

    t('a script that arrives without its API answers undefined', async () => {
        const env = makeEnv();
        const check = copy.make(env, KEY);
        const asked = check.getToken();
        await settle();
        env.arrive(undefined);
        assert.equal(await asked, undefined);
    });

    t('a widget that cannot be drawn answers undefined and leaves nothing on the page', async () => {
        for (const broken of [{ renderThrows: true }, { renderReturns: null }, { renderReturns: '' }, { renderReturns: 7 }]) {
            const env = makeEnv({ turnstile: makeTurnstile(broken) });
            const check = copy.make(env, KEY);
            assert.equal(await check.getToken(), undefined);
            assert.deepEqual(env.body.children, []);

            // A working widget is drawn the next time.
            env.win.turnstile = makeTurnstile();
            const again = check.getToken();
            await settle();
            env.win.turnstile.widgets[0].params.callback('token-1');
            assert.equal(await again, 'token-1');
        }
    });

    t('a challenge that cannot be started answers undefined', async () => {
        const env = makeEnv({ turnstile: makeTurnstile({ executeThrows: true }) });
        const check = copy.make(env, KEY);
        assert.equal(await check.getToken(), undefined);
        env.fire(0);
        assert.deepEqual(env.liveTimers(), []);
    });

    // ── when a person has to act ────────────────────────────────────────

    t('the caption shows only while the widget needs the person', async () => {
        const env = makeEnv({ turnstile: makeTurnstile() });
        const check = copy.make(env, KEY);
        const asked = check.getToken();
        await settle();

        // A strip across the foot of the page that lets clicks through, and
        // in it the panel that holds the caption and the widget.
        const box = env.body.children[0];
        const panel = box.children[0];
        const caption = panel.children[0];
        assert.equal(box.attributes.id, 'signInCheck');
        assert.equal(box.style.props.position, 'fixed');
        assert.equal(box.style.props['pointer-events'], 'none');
        assert.equal(panel.style.props['pointer-events'], 'auto');
        // The caption is a live region that is always in the page and empty
        // at rest: a screen reader announces the text when it is put in.
        assert.equal(caption.attributes.role, 'status');
        assert.equal(caption.attributes['aria-live'], 'polite');
        assert.equal(caption.style.props.display, undefined, 'never hidden');
        assert.equal(caption.textContent, '');
        assert.equal(caption.style.props.margin, '0');

        const { params } = env.win.turnstile.widgets[0];
        params['before-interactive-callback']();
        assert.match(caption.textContent, /tick the box/);
        assert.equal(caption.style.props.margin, '0 0 8px');
        assert.equal(panel.style.props.padding, '10px');
        params['after-interactive-callback']();
        assert.equal(caption.textContent, '');
        assert.equal(caption.style.props.margin, '0');
        assert.equal(panel.style.props.padding, '0');

        params['before-interactive-callback']();
        assert.match(caption.textContent, /tick the box/);
        params.callback('token-1');
        assert.equal(await asked, 'token-1');
        assert.equal(caption.textContent, '', 'an answer takes the caption away');
    });

    /** A page with a password field in use, a request under way, and the panel. */
    async function askedWhileTyping(envOptions = {}) {
        const env = makeEnv({ turnstile: makeTurnstile(), ...envOptions });
        const api = env.win.turnstile;
        const check = copy.make(env, KEY);
        // The person has just typed a password: on a phone the keyboard is
        // up, over the foot of the page where the widget is.
        const field = env.body.appendChild(env.doc.createElement('input'));
        field.focus();
        const asked = check.getToken();
        await settle();
        const widget = api.widgets[0];
        const panel = env.body.children.find(el => el.attributes.id === 'signInCheck').children[0];
        return { env, field, asked, widget, panel, ask: widget.params['before-interactive-callback'] };
    }

    t('when the widget asks, the focus goes from the field in use to the panel, and back when the run is over', async () => {
        const { env, field, asked, widget, panel, ask } = await askedWhileTyping();
        assert.equal(env.doc.activeElement, field, 'nothing happens to the focus unless the widget asks');

        ask();
        assert.equal(env.doc.activeElement, panel, 'the panel has it: the keyboard closes, and the next Tab is the box');
        // The panel can be given the focus, is no Tab stop of its own, and
        // says what it is.
        assert.equal(panel.attributes.tabindex, '-1');
        assert.equal(panel.attributes.role, 'group');
        assert.match(panel.attributes['aria-label'], /security check/i);

        // The person goes on into the widget and ticks. The widget asking
        // again meanwhile moves nothing.
        env.doc.activeElement = widget.host;
        ask();
        assert.equal(env.doc.activeElement, widget.host);
        assert.equal(panel.focused, 1);

        widget.params.callback('token-1');
        assert.equal(await asked, 'token-1');
        assert.equal(env.doc.activeElement, field, 'and the focus is back in the field it came from');
    });

    t('the focus goes back when the run ends without a tick, too', async () => {
        const { env, field, asked, panel, ask } = await askedWhileTyping();
        ask();
        assert.equal(env.doc.activeElement, panel);
        env.fire(120000);
        assert.equal(await asked, undefined);
        assert.equal(env.doc.activeElement, field);
    });

    t('focus the person has moved somewhere else stays there', async () => {
        const { env, asked, widget, ask } = await askedWhileTyping();
        const elsewhere = env.body.appendChild(env.doc.createElement('button'));
        ask();
        elsewhere.focus();
        widget.params.callback('token-1');
        assert.equal(await asked, 'token-1');
        assert.equal(env.doc.activeElement, elsewhere);
    });

    t('a field that can no longer take the focus leaves it with nothing, not with the empty panel', async () => {
        const { env, field, asked, widget, panel, ask } = await askedWhileTyping();
        ask();
        assert.equal(env.doc.activeElement, panel);
        field.disabled = true;
        widget.params.callback('token-1');
        assert.equal(await asked, 'token-1');
        assert.equal(env.doc.activeElement, env.body);
    });

    t('with no field in use, the panel takes the focus and lets it go', async () => {
        const env = makeEnv({ turnstile: makeTurnstile() });
        const api = env.win.turnstile;
        const check = copy.make(env, KEY);
        const asked = check.getToken();
        await settle();
        const panel = env.body.children[0].children[0];
        api.widgets[0].params['before-interactive-callback']();
        assert.equal(env.doc.activeElement, panel);
        api.widgets[0].params.callback('token-1');
        assert.equal(await asked, 'token-1');
        assert.equal(env.doc.activeElement, env.body);
    });

    t('focus that is already in the widget when it asks is left there', async () => {
        const { env, asked, widget, panel, ask } = await askedWhileTyping();
        env.doc.activeElement = widget.host;
        ask();
        assert.equal(env.doc.activeElement, widget.host);
        assert.equal(panel.focused, 0);
        widget.params.callback('token-1');
        assert.equal(await asked, 'token-1');
    });

    t('a panel that will not take the focus: the field gives it up all the same', async () => {
        // An engine that does not focus an element for its tabindex. The
        // keyboard over the widget still has to go.
        const { env, field, asked, widget, panel, ask } = await askedWhileTyping({ ignoresTabindex: true });
        ask();
        assert.equal(panel.focused, 0);
        assert.equal(field.blurred, 1);
        assert.equal(env.doc.activeElement, env.body);
        widget.params.callback('token-1');
        assert.equal(await asked, 'token-1');
        assert.equal(env.doc.activeElement, env.body, 'and nothing is moved afterwards');
    });

    t('the focus is not touched by a run that never asks', async () => {
        const { env, field, asked, widget, panel } = await askedWhileTyping();
        widget.params.callback('token-1');
        assert.equal(await asked, 'token-1');
        assert.equal(env.doc.activeElement, field);
        assert.equal(field.blurred, 0);
        assert.equal(panel.focused, 0);
    });

    t('the strip sits above everything else the app places on a page', async () => {
        // When the widget asks for a tick it must be reachable, whatever
        // dialog, toast or splash is up.
        const env = makeEnv({ turnstile: makeTurnstile() });
        const check = copy.make(env, KEY);
        assert.equal(await check.prepare(), true);
        const strip = env.body.children[0];
        assert.equal(strip.style.props.position, 'fixed');
        const order = Number(strip.style.props['z-index']);
        assert.ok(Number.isInteger(order), 'a whole number');
        assert.ok(order > highestStackingOrderElsewhere(), `${order} is not above the rest`);
        assert.ok(order <= 2147483647, 'and one a browser keeps as written');
    });

    // ── the refusal, in words ───────────────────────────────────────────

    t('a refusal over the check is put in plain words', () => {
        const sentence = copy.describe({ code: 'captcha_failed', message: 'captcha protection: request disallowed (no captcha response (captcha_token) found in request)' });
        assert.match(sentence, /security check/i);
        assert.match(sentence, /connection/);
        // Trying again on the same page is not always enough (a script that
        // hangs is not asked for twice at once): the last resort is named.
        assert.match(sentence, /try again\. If it keeps failing, reload the page\.$/);
        assert.doesNotMatch(sentence, /captcha/i);
        assert.equal(copy.describe({ error_code: 'captcha_failed' }), sentence);
        assert.equal(copy.describe({ status: 400, message: 'captcha verification process failed' }), sentence);
        assert.equal(copy.describe({ msg: 'Captcha check failed' }), sentence);
    });

    t('on a page without a site key the advice is to reload, since nothing else helps', () => {
        // The service asks for a token and this copy of the page cannot get
        // one: it was loaded before the key was configured.
        const refusal = { code: 'captcha_failed', message: 'captcha protection: request disallowed' };
        const withKey = copy.describe(refusal);
        const withoutKey = copy.describe(refusal, '');
        assert.notEqual(withoutKey, withKey);
        assert.match(withoutKey, /out of date/);
        assert.match(withoutKey, /reload/i);
        assert.doesNotMatch(withoutKey, /captcha|content blocker/i);
        assert.equal(copy.describe({ msg: 'Captcha check failed' }, ''), withoutKey);
        // Any other error is still left to its own words.
        assert.equal(copy.describe({ code: 'invalid_credentials', message: 'Invalid login credentials' }, ''), null);
    });

    t('a sentence that was already put in plain words is kept as it is', () => {
        const refusal = { code: 'captcha_failed', message: 'captcha protection: request disallowed' };
        const withKey = copy.describe(refusal);
        const withoutKey = copy.describe(refusal, '');
        // auth/auth.js hands on {code: 'captcha_failed', message: <sentence>};
        // a later caller that does not know the page's state must not swap
        // one sentence for the other.
        assert.equal(copy.describe({ code: 'captcha_failed', message: withoutKey }), withoutKey);
        assert.equal(copy.describe({ code: 'captcha_failed', message: withKey }, ''), withKey);
        assert.equal(describeCaptchaError({ code: 'captcha_failed', message: withoutKey }), withoutKey);
    });

    t('any other answer is left to its own words', () => {
        assert.equal(copy.describe({ code: 'invalid_credentials', message: 'Invalid login credentials' }), null);
        assert.equal(copy.describe({ code: 400, message: 'Bad request' }), null);
        assert.equal(copy.describe({}), null);
        assert.equal(copy.describe(null), null);
        assert.equal(copy.describe(undefined), null);
    });
}

// ── the two copies are one text ─────────────────────────────────────────

/** The source of one top-level function, without its indentation. */
function functionSource(source, name) {
    const start = source.search(new RegExp(`^( *)(?:export )?function ${name}\\(`, 'm'));
    assert.notEqual(start, -1, `function ${name} not found`);
    const indent = source.slice(start).match(/^ */)[0];
    const end = source.indexOf(`\n${indent}}\n`, start);
    assert.notEqual(end, -1, `end of function ${name} not found`);
    return source.slice(start, end + indent.length + 2)
        .split('\n')
        .map(line => line.slice(indent.length))
        .join('\n')
        .replace(/^export /, '');
}

test('the landing twin has the same two functions, word for word', () => {
    const moduleSource = read('auth/captcha.js');
    for (const name of ['createCaptcha', 'describeCaptchaError']) {
        assert.equal(functionSource(twinSource, name), functionSource(moduleSource, name), name);
    }
});

// ── configuration ───────────────────────────────────────────────────────

const appKey = (read('auth/config.js').match(/^const BREAKSIDE_TURNSTILE_SITE_KEY = '([^']*)';$/m) || [])[1];
const landingKey = (read('landing/supabaseInit.js').match(/^const TURNSTILE_SITE_KEY = '([^']*)';$/m) || [])[1];

test('the app and the landing pages are configured with the same site key', () => {
    assert.notEqual(appKey, undefined, 'auth/config.js no longer declares BREAKSIDE_TURNSTILE_SITE_KEY');
    assert.notEqual(landingKey, undefined, 'landing/supabaseInit.js no longer declares TURNSTILE_SITE_KEY');
    assert.equal(landingKey, appKey);
    assert.match(read('auth/config.js'), /TURNSTILE_SITE_KEY: BREAKSIDE_TURNSTILE_SITE_KEY,/);
});

test('the site key is empty or looks like one', () => {
    // A site key is public. The widget's secret key is not, and never belongs
    // in this repository: it goes into the Supabase dashboard. The two are
    // written in the same alphabet and start the same way; what tells them
    // apart is the length (a site key has 24 characters, a secret key 35),
    // so the length is what this holds.
    const SITE_KEY = /^(|[0-9]x[0-9A-Za-z_-]{16,24})$/;
    assert.match(appKey, SITE_KEY);
    // The pattern itself, on the keys Cloudflare publishes for testing.
    assert.match('1x00000000000000000000AA', SITE_KEY, 'a site key');
    assert.match('3x00000000000000000000FF', SITE_KEY, 'a site key');
    // Built here and not written out: a string of a secret key's shape in a
    // file sets off the scanners that look for committed secrets.
    for (const start of ['1x', '2x']) {
        const secretShaped = start + '0'.repeat(31) + 'AA';
        assert.equal(secretShaped.length, 35);
        assert.doesNotMatch(secretShaped, SITE_KEY, 'a secret key is refused');
    }
});

test('with a site key set, the privacy page says who runs the check', () => {
    if (appKey === '') return;
    assert.match(read('privacy.html'), /Turnstile/, 'privacy.html must name the check once a site key is configured');
});

test('the landing pages load the check before the scripts that use it', () => {
    for (const [page, user] of [['landing/index.html', 'landing.js'], ['landing/join.html', 'join.js'], ['landing/confirm.html', 'confirm.js']]) {
        const scripts = [...read(page).matchAll(/<script src="([^"]+)"><\/script>/g)].map(m => m[1].replace(/^\/landing\//, ''));
        const at = (file) => scripts.indexOf(file);
        assert.notEqual(at('captcha.js'), -1, `${page} does not load captcha.js`);
        assert.ok(at('supabaseInit.js') < at('captcha.js'), `${page}: captcha.js needs supabaseInit.js first`);
        assert.ok(at('captcha.js') < at(user), `${page}: ${user} needs captcha.js first`);
    }
});
