/*
 * A document's field names, when an event is rebuilt from it.
 *
 * An event is rebuilt by copying the document's fields onto a new model
 * event (store/models.js assignEventFields). A name that is not a field's (a
 * method of the event, "__proto__") is left where it is, so the event keeps
 * its class whatever the document holds. Both rebuilds use the same copy:
 * hydrateEvent in store/models.js, and deserializeEvent in store/storage.js.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';

// store/storage.js expects a page around it.
globalThis.window = globalThis;
globalThis.localStorage = {
    getItem: () => null,
    setItem: () => {},
    removeItem: () => {},
};
globalThis.alert = () => {};
globalThis.document = {
    addEventListener: () => {},
    getElementById: () => null,
    querySelectorAll: () => [],
};

const { hydrateEvent, assignEventFields, Other, Event } = await import('../../store/models.js');
const { deserializeEvent, serializeEvent } = await import('../../store/storage.js');

const ODD_FIELDS = '{"type":"Other","description":"A note","at":1700000000000,'
    + '"summarize":"not a function","constructor":"not a class","toString":7,"hasOwnProperty":false,'
    + '"valueOf":null,"__proto__":{"summarize":"nor this"}}';

test('assignEventFields copies fields and nothing that is spelled like a method or like __proto__', () => {
    const event = assignEventFields(new Other({}), JSON.parse(ODD_FIELDS));
    assert.ok(event instanceof Other);
    assert.equal(Object.getPrototypeOf(event), Other.prototype);
    assert.equal(event.constructor, Other);
    assert.equal(event.description, 'A note');
    assert.equal(event.at, 1700000000000);
    assert.equal(event.type, 'Other', 'the type is the constructor\'s, not the document\'s');
    assert.equal(typeof event.summarize, 'function');
    assert.equal(typeof event.summarize(), 'string');
    assert.equal(typeof event.hasOwnProperty, 'function');
    assert.deepEqual(Object.keys(event).filter(key => ['summarize', 'constructor', 'toString', 'hasOwnProperty', 'valueOf', '__proto__'].includes(key)), []);
    assert.equal(({}).summarize, undefined, 'and no other object gained anything');
});

test('hydrateEvent keeps the class of an event whose document names such fields', () => {
    const event = hydrateEvent(JSON.parse(ODD_FIELDS));
    assert.ok(event instanceof Other);
    assert.equal(typeof event.summarize(), 'string');
    assert.equal(event.description, 'A note');
});

test('hydrateEvent gives a plain Event for a type that is no event class, whatever its spelling', () => {
    for (const type of ['Nonsense', 'constructor', 'toString', 'hasOwnProperty', '__proto__', 'valueOf']) {
        const event = hydrateEvent(JSON.parse(JSON.stringify({ type, at: 5 })));
        assert.ok(event instanceof Event, type);
        assert.equal(Object.getPrototypeOf(event), Event.prototype, type);
        assert.equal(event.type, type);
        assert.match(event.summarize(), /^Event of type: /, type);
        assert.equal(event.at, 5);
    }
});

test('a type that is not a string names no class, in either rebuild', () => {
    // A lookup by an array of one name would find that name's class.
    for (const type of [['Throw'], ['Other'], 5, true, { toString: () => 'Throw' }, null, undefined, '']) {
        const label = JSON.stringify(type) ?? String(type);
        const event = hydrateEvent({ type, at: 5 });
        assert.equal(Object.getPrototypeOf(event), Event.prototype, label);
        assert.equal(event.type, 'Unknown', label);
        assert.equal(event.at, 5, label);
        assert.throws(() => deserializeEvent({ type, at: 5 }), /Unknown event type/, label);
    }
    // A string that names one is the class it names.
    assert.ok(hydrateEvent({ type: 'Other' }) instanceof Other);
    assert.ok(deserializeEvent({ type: 'Other' }) instanceof Other);
});

test('deserializeEvent keeps the class too, and what it writes back holds only fields', () => {
    const event = deserializeEvent(JSON.parse(ODD_FIELDS));
    assert.ok(event instanceof Other);
    assert.equal(Object.getPrototypeOf(event), Other.prototype);
    assert.equal(typeof event.summarize(), 'string');
    assert.equal(event.description, 'A note');
    const written = serializeEvent(event);
    assert.equal(written.type, 'Other');
    assert.equal(written.description, 'A note');
    assert.deepEqual(Object.keys(written).filter(key => !['type', 'description', 'at'].includes(key)), []);
});
