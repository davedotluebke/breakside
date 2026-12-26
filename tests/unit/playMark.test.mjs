/*
 * Unit tests for store/playMark.js: this device's mark of the play a copy of
 * a game holds, which is how it knows whether it has recorded anything since
 * its base (and so whether the server's newer copy may replace it).
 *
 * The takeover itself is tests/scenarios/13-offline-team-list.spec.ts.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { playMark } from '../../store/playMark.js';

const T0 = '2026-12-22T10:00:00.000Z';
const T1 = '2026-12-22T10:02:00.000Z';

const event = (at, thrower, receiver) => ({ type: 'Throw', at, thrower, receiver });
const point = (events = [], extra = {}) => ({
    players: ['Alice', 'Bob'],
    startTimestamp: T0,
    endTimestamp: null,
    winner: '',
    totalPointTime: 0,
    lastPauseTime: null,
    possessions: [{ offensive: true, events }],
    ...extra,
});

test('equal play gives an equal mark, whatever objects hold it', () => {
    const a = [point([event(1, 'Alice', 'Bob')])];
    const b = JSON.parse(JSON.stringify(a));
    assert.equal(playMark(a), playMark(b));
});

test('a recorded event changes the mark', () => {
    const before = [point([event(1, 'Alice', 'Bob')])];
    const after = [point([event(1, 'Alice', 'Bob'), event(2, 'Bob', 'Alice')])];
    assert.notEqual(playMark(before), playMark(after));
});

test('an edited event changes the mark', () => {
    assert.notEqual(
        playMark([point([event(1, 'Alice', 'Bob')])]),
        playMark([point([event(1, 'Alice', 'Cara')])]),
    );
});

test('starting a point and ending one each change the mark', () => {
    const one = [point([event(1, 'Alice', 'Bob')])];
    const ended = [point([event(1, 'Alice', 'Bob')], { winner: 'team', endTimestamp: T1 })];
    const next = [...ended, point([], { startTimestamp: T1 })];
    assert.notEqual(playMark(one), playMark(ended));
    assert.notEqual(playMark(ended), playMark(next));
});

test('an undo returns to the earlier mark', () => {
    const before = [point([event(1, 'Alice', 'Bob')])];
    const recorded = [point([event(1, 'Alice', 'Bob'), event(2, 'Bob', 'Alice')])];
    const undone = [point([event(1, 'Alice', 'Bob')])];
    assert.notEqual(playMark(before), playMark(recorded));
    assert.equal(playMark(before), playMark(undone));
});

test('the same events in another order are different play', () => {
    const ab = [point([event(1, 'Alice', 'Bob'), event(2, 'Bob', 'Alice')])];
    const ba = [point([event(2, 'Bob', 'Alice'), event(1, 'Alice', 'Bob')])];
    assert.notEqual(playMark(ab), playMark(ba));
});

test('an event moved to another point is different play', () => {
    const inFirst = [point([event(1, 'Alice', 'Bob')]), point([])];
    const inSecond = [point([]), point([event(1, 'Alice', 'Bob')])];
    assert.notEqual(playMark(inFirst), playMark(inSecond));
});

test('a running clock and the line on the field are not recorded play', () => {
    const base = [point([event(1, 'Alice', 'Bob')])];
    const ticking = [point([event(1, 'Alice', 'Bob')], {
        totalPointTime: 73000, lastPauseTime: T1, clockStopped: 'timeout',
        players: ['Alice', 'Cara'], substitutedOutPlayers: ['Bob'],
    })];
    assert.equal(playMark(base), playMark(ticking));
});

test('no points, and anything that is not a list of points, never throw', () => {
    const empty = playMark([]);
    assert.equal(playMark(undefined), empty);
    assert.equal(playMark(null), empty);
    assert.equal(playMark('points'), empty);
    assert.equal(playMark([null, 7, 'x']), empty);
    assert.doesNotThrow(() => playMark([{ possessions: 5 }, { possessions: [null, { events: 'x' }] }]));
});

test('the mark is a short string, the item count first', () => {
    const mark = playMark([point([event(1, 'Alice', 'Bob')], { winner: 'team', endTimestamp: T1 })]);
    assert.match(mark, /^3\.[0-9a-f]{1,14}$/);   // start + event + result
});
