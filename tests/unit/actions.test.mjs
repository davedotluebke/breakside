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

test('a click elsewhere, an unknown name and a disabled control do nothing', () => {
    const calls = [];
    registerAction('test-quiet', () => calls.push('ran'));
    assert.equal(dispatchAction({ target: element({}) }), false);
    assert.equal(dispatchAction({ target: element({ 'data-app-action': 'nobody-registered-this' }) }), false);
    assert.equal(dispatchAction({ target: element({ 'data-app-action': 'test-quiet' }, null, { disabled: true }) }), false);
    assert.equal(dispatchAction({ target: null }), false);
    assert.equal(dispatchAction({ target: {} }), false);
    assert.deepEqual(calls, []);
});

test('another screen\'s own data-action attribute is not an app action', () => {
    const calls = [];
    registerAction('test-shared-name', () => calls.push('ran'));
    assert.equal(dispatchAction({ target: element({ 'data-action': 'test-shared-name' }) }), false);
    assert.deepEqual(calls, []);
});

test('names that exist on every object are not actions', () => {
    for (const name of ['constructor', 'toString', '__proto__', 'hasOwnProperty']) {
        assert.equal(dispatchAction({ target: element({ 'data-app-action': name }) }), false);
    }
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
