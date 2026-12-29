/*
 * utils/actions.js — click actions for controls in generated markup
 * (data-app-action="<name>").
 *
 * The module adds one click listener to `document` when there is one; here
 * a stand-in document records it, so a test can deliver a click the way the
 * browser would.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { pageCode, scriptCode, statementLines, stylesheetCode } from './sourceText.mjs';

const repoRoot = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
const read = path => readFileSync(join(repoRoot, path), 'utf8');

const listeners = [];
globalThis.document = {
    addEventListener: (type, listener) => listeners.push({ type, listener }),
};

const { registerAction, dispatchAction } = await import('../../utils/actions.js');

/** A stand-in element: its own attributes, and closest() up a parent chain. */
function element(attributes = {}, parent = null, extra = {}) {
    return {
        parent,
        getAttribute: name => (name in attributes ? attributes[name] : null),
        closest(selector) {
            const name = /^\[([\w-]+)\]$/.exec(selector)[1];
            for (let el = this; el; el = el.parent) {
                if (el.getAttribute(name) !== null) return el;
            }
            return null;
        },
        ...extra,
    };
}

test('the module listens for clicks on the document, once', () => {
    assert.deepEqual(listeners.map(l => l.type), ['click']);
    assert.equal(listeners[0].listener, dispatchAction);
});

test('a click on a control runs the function registered under its name', () => {
    const calls = [];
    registerAction('test-open', (event, el) => calls.push([event, el]));
    const button = element({ 'data-app-action': 'test-open' });
    const event = { target: button };
    assert.equal(listeners[0].listener(event), true);
    assert.deepEqual(calls, [[event, button]]);
});

test('a click inside a control finds it, and the nearest control wins', () => {
    const calls = [];
    registerAction('test-outer', () => calls.push('outer'));
    registerAction('test-inner', () => calls.push('inner'));
    const outer = element({ 'data-app-action': 'test-outer' });
    const inner = element({ 'data-app-action': 'test-inner' }, outer);
    const icon = element({}, inner);
    assert.equal(dispatchAction({ target: icon }), true);
    assert.deepEqual(calls, ['inner']);
    assert.equal(dispatchAction({ target: element({}, outer) }), true);
    assert.deepEqual(calls, ['inner', 'outer']);
});

/** Run `body` and hand back what it sent to console.warn. */
function warnings(body) {
    const original = console.warn;
    const seen = [];
    console.warn = (...args) => seen.push(args.join(' '));
    try {
        body();
    } finally {
        console.warn = original;
    }
    return seen;
}

test('a click elsewhere and a disabled control do nothing, silently', () => {
    const calls = [];
    registerAction('test-quiet', () => calls.push('ran'));
    const warned = warnings(() => {
        assert.equal(dispatchAction({ target: element({}) }), false);
        assert.equal(dispatchAction({ target: element({ 'data-app-action': 'test-quiet' }, null, { disabled: true }) }), false);
        assert.equal(dispatchAction({ target: null }), false);
        assert.equal(dispatchAction({ target: {} }), false);
    });
    assert.deepEqual(calls, []);
    assert.deepEqual(warned, []);
});

test('a control whose name nobody registered does nothing, and says so in the console', () => {
    const warned = warnings(() => {
        assert.equal(dispatchAction({ target: element({ 'data-app-action': 'nobody-registered-this' }) }), false);
    });
    assert.equal(warned.length, 1);
    assert.match(warned[0], /data-app-action="nobody-registered-this"/);
});

test('another screen\'s own data-action attribute is not an app action', () => {
    const calls = [];
    registerAction('test-shared-name', () => calls.push('ran'));
    assert.equal(dispatchAction({ target: element({ 'data-action': 'test-shared-name' }) }), false);
    assert.deepEqual(calls, []);
});

test('names that exist on every object are not actions', () => {
    warnings(() => {
        for (const name of ['constructor', 'toString', '__proto__', 'hasOwnProperty']) {
            assert.equal(dispatchAction({ target: element({ 'data-app-action': name }) }), false);
        }
    });
});

test('a name takes one function: registering it again is fine, another function throws', () => {
    const handler = () => {};
    registerAction('test-once', handler);
    registerAction('test-once', handler);
    assert.throws(() => registerAction('test-once', () => {}), /already registered/);
});

test('registerAction needs a name and a function', () => {
    assert.throws(() => registerAction('', () => {}), TypeError);
    assert.throws(() => registerAction(null, () => {}), TypeError);
    assert.throws(() => registerAction('test-no-handler'), TypeError);
    assert.throws(() => registerAction('test-not-a-function', 'showSomething()'), TypeError);
});

// ── The app's own controls ──────────────────────────────────────────────
//
// A name in markup with no registration is a dead control, and nothing else
// would notice: the click does nothing. So the two lists are held to each
// other here, read from the source.
//
// This is a guard against a slip. It reads the source as written and does
// not run the app, so two things are beyond it: a mark put together at run
// time from pieces that do not spell the attribute; and whether a
// registration is reached, which is counted wherever it stands at the top
// level of a module that main.js imports.

/**
 * Every script and page of the app's that the site serves. The folders
 * left out are those at the top of the tree; one of the same name further
 * down is read. The design mockups are served as well and are left out:
 * they are pages of their own, and no part of the app.
 */
function shippedSources() {
    const notOurs = new Set(['node_modules', 'tests', 'mockups', 'scripts', 'breakside_server', 'breakside_vision', 'data', 'vendor', 'docs']);
    const files = [];
    (function walk(dir) {
        for (const name of readdirSync(join(repoRoot, dir))) {
            const rel = dir ? `${dir}/${name}` : name;
            if (name.startsWith('.') || notOurs.has(rel)) continue;
            if (statSync(join(repoRoot, rel)).isDirectory()) walk(rel);
            else if (/\.(js|html)$/.test(name)) files.push(rel);
        }
    })('');
    return files.sort();
}

/** Source without its comments, so an example in a comment is not counted (./sourceText.mjs). */
function withoutComments(path) {
    const text = read(path);
    return path.endsWith('.html') ? pageCode(text) : scriptCode(text);
}

/** The lines of a source that can hold a statement (./sourceText.mjs), as one text; a page has none. */
function statementsOf(path) {
    return path.endsWith('.html') ? '' : statementLines(read(path)).join('\n');
}

function namesIn(pattern, textOf = withoutComments) {
    const found = new Map();   // name -> the files it appears in
    for (const path of shippedSources()) {
        for (const match of textOf(path).matchAll(pattern)) {
            if (!found.has(match[1])) found.set(match[1], []);
            found.get(match[1]).push(path);
        }
    }
    return found;
}

/** A control as markup carries it: the attribute, and a name that is fixed text. */
const MARK = /data-app-action="([a-z][a-z0-9-]*)"/g;
const REGISTRATION = /^[ \t]*registerAction\(\s*'([^']*)'/gm;
/** The dispatcher's own file names the attribute to look for it, and marks nothing. */
const DISPATCHER = 'utils/actions.js';

const MARKED = namesIn(MARK);
// A registration has to be there, so it counts only where it begins a line
// that can hold a statement: a comment after code on a line is kept by the
// reader (./sourceText.mjs), and one that named a registration would
// otherwise stand in for it, as would a line of a template that read like
// one.
const REGISTERED = namesIn(REGISTRATION, statementsOf);

test('the scan finds the app\'s controls and their registrations', () => {
    // Guards the two patterns: a change in how either is written must not
    // turn the tests below into ones that pass on nothing.
    assert.ok(MARKED.size >= 8, `only ${MARKED.size} names found in markup`);
    assert.ok(REGISTERED.size >= 8, `only ${REGISTERED.size} registrations found`);
    assert.ok(MARKED.has('show-connection-info') && REGISTERED.has('show-connection-info'));
});

test('a registration named only in a comment or in a template is not one', () => {
    const names = text => [...statementLines(text).join('\n').matchAll(REGISTRATION)].map(m => m[1]);
    assert.deepEqual(names("registerAction('a', () => a());\n    registerAction('b', b);"), ['a', 'b']);
    assert.deepEqual(names("const later = 1; /* registerAction('c', c) */"), []);
    assert.deepEqual(names("const later = 1; // registerAction('d', d);"), []);
    assert.deepEqual(names("// registerAction('e', e);\n/*\n registerAction('f', f);\n*/"), []);
    assert.deepEqual(names("const help = `\nregisterAction('g', () => g());\n`;\nregisterAction('h', h);"), ['h']);
});

test('a control in a page is counted where a browser would show it', () => {
    const marked = text => [...pageCode(text).matchAll(MARK)].map(m => m[1]);
    assert.deepEqual(marked('<!-- <b data-app-action="a"></b> --><i data-app-action="b"></i>'), ['b']);
    // An empty comment opens nothing: what follows it is on the page.
    assert.deepEqual(marked('<!--> <b data-app-action="a"></b> <!-- the end -->'), ['a']);
});

test('every control marked in markup has a registered action', () => {
    const dead = [...MARKED.keys()].filter(name => !REGISTERED.has(name));
    assert.deepEqual(dead, [], `marked in ${dead.map(n => MARKED.get(n)).flat().join(', ')} but never registered`);
});

test('every registered action has a control', () => {
    const unused = [...REGISTERED.keys()].filter(name => !MARKED.has(name));
    assert.deepEqual(unused, [], `registered in ${unused.map(n => REGISTERED.get(n)).flat().join(', ')} but no markup carries the name`);
});

/**
 * What a source says of the attribute that the scan cannot read as a
 * control: every place it names the attribute, in any case, other than the
 * mark itself with a fixed name and the bare selector; and the name the
 * attribute has on an element's dataset.
 */
function unreadMarks(text) {
    const rest = String(text).replace(MARK, '').replace(/\[data-app-action\]/g, '');
    return [...rest.matchAll(/data-app-action|(?<![\w$])appAction(?![\w$])/gi)].map(m => m[0]);
}

test('a control is marked in markup, with a name that is fixed text, and in no other way', () => {
    // The two lists above can be held to each other only if every control
    // is in the first. So a served script or page names the attribute
    // nowhere but in such a mark: not with a name written from a value, not
    // in other quotes or another case, not kept in a constant, not given by
    // setAttribute, and not through dataset.
    for (const path of shippedSources()) {
        if (path === DISPATCHER) continue;
        assert.deepEqual(unreadMarks(withoutComments(path)), [],
            `${path} names data-app-action where it is not data-app-action="a-fixed-name"`);
    }
    assert.ok(shippedSources().includes(DISPATCHER), `${DISPATCHER} is still a served script`);
    assert.deepEqual(unreadMarks('<button class="x" data-app-action="open-thing">Open</button>'), []);
    assert.deepEqual(unreadMarks("document.querySelector('[data-app-action]')"), []);
    for (const unread of [
        '<button data-app-action="${name}">',
        '<button data-app-action="open-${kind}">',
        "<button data-app-action='open-thing'>",
        '<button data-app-action=open-thing>',
        '<button data-app-action = "open-thing">',
        '<button DATA-APP-ACTION="open-thing">',
        '<button data-app-action="Open Thing">',
        "const ATTR = 'data-app-action';",
        "button.setAttribute('data-app-action', 'open-thing');",
        "button.dataset.appAction = 'open-thing';",
        "button.dataset['appAction'] = 'open-thing';",
        "Object.assign(button.dataset, { appAction: 'open-thing' });",
    ]) {
        assert.equal(unreadMarks(unread).length, 1, unread);
    }
});

test('each registration is at the top level of a module that main.js imports', () => {
    // An import counts as a statement on a line of its own; one that is
    // commented out loads nothing.
    const main = scriptCode(read('main.js'));
    const imports = path => new RegExp(`^import\\s[^;\\n]*'\\./${path.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}';`, 'm');
    assert.match("import './teams/teamList.js';", imports('teams/teamList.js'));
    assert.match("import { a } from './teams/teamList.js';", imports('teams/teamList.js'));
    assert.doesNotMatch(scriptCode("// import './teams/teamList.js';"), imports('teams/teamList.js'));
    assert.doesNotMatch("const later = \"import './teams/teamList.js';\";", imports('teams/teamList.js'));
    for (const [name, paths] of REGISTERED) {
        for (const path of paths) {
            assert.match(main, imports(path), `${path} registers "${name}" but main.js does not import it`);
            // Top level: the call starts a line, with no indentation.
            assert.ok(new RegExp(`^registerAction\\(\\s*'${name}'`, 'm').test(statementsOf(path)),
                `${path} registers "${name}" inside a function, which may never run`);
        }
    }
});

test('the stylesheet makes a marked control tappable where it is not a button', () => {
    // iOS Safari sends a tap on a <span> or <div> up to the document, where
    // the one listener is, only if the element has cursor: pointer.
    // The selector is the attribute alone: it reaches every element, and it
    // weighs less than any rule that names a class as well, so a button the
    // app marks as inactive keeps the cursor that rule gives it.
    const css = stylesheetCode(read('css/base.css'));
    assert.match(css, /(?:^|\})\s*\[data-app-action\]\s*\{[^}]*cursor:\s*pointer/);
    assert.ok(read('index.html').includes('href="css/base.css"'), 'the app page loads css/base.css');
});
