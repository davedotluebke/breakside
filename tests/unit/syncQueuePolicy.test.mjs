/*
 * Unit tests for store/syncQueuePolicy.js: what a server's answer means for
 * the queued change it answers, how a Retry-After header is read, and how
 * long the sync queue holds off after an answer that was not about the
 * change. store/sync.js applies these to the queue; the browser side is
 * tests/scenarios/42-sync-queue-waits.spec.ts.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';

import { syncAnswer, parseRetryAfter, pauseMs, makeQueuePause, saidByServer } from '../../store/syncQueuePolicy.js';

const SECOND = 1000;

// ── which answer is which ───────────────────────────────────────────────

test('2xx: the change is stored', () => {
    for (const status of [200, 201, 202, 204, 299]) {
        assert.equal(syncAnswer(status), 'stored', String(status));
    }
});

test('429, 502, 503 and 504 ask the client to wait', () => {
    for (const status of [429, 502, 503, 504]) {
        assert.equal(syncAnswer(status), 'wait', String(status));
    }
});

test('401 asks for a sign-in', () => {
    assert.equal(syncAnswer(401), 'sign-in');
});

test('every other answer is about the change and counts as a try', () => {
    // The ones the queue has always counted, 500 among them, and the rest of
    // both ranges: a new status is a refusal until this file says otherwise.
    for (const status of [400, 403, 404, 409, 410, 413, 422, 500]) {
        assert.equal(syncAnswer(status), 'refused', String(status));
    }
    for (let status = 300; status < 600; status++) {
        if ([401, 429, 502, 503, 504].includes(status)) continue;
        assert.equal(syncAnswer(status), 'refused', String(status));
    }
});

// ── Retry-After ─────────────────────────────────────────────────────────

test('Retry-After as a whole number of seconds', () => {
    assert.equal(parseRetryAfter('1'), 1);
    assert.equal(parseRetryAfter('30'), 30);
    assert.equal(parseRetryAfter('0'), 0);
    assert.equal(parseRetryAfter('3600'), 3600, 'read as written; pauseMs keeps it within bounds');
    assert.equal(parseRetryAfter(' 7 '), 7, 'surrounding space is not part of the value');
});

test('Retry-After as an HTTP date: the seconds from now until it', () => {
    const now = Date.parse('2026-10-21T07:28:00Z');
    assert.equal(parseRetryAfter('Wed, 21 Oct 2026 07:28:30 GMT', now), 30);
    assert.equal(parseRetryAfter('Wed, 21 Oct 2026 07:30:00 GMT', now), 120);
    assert.equal(parseRetryAfter('Thu, 22 Oct 2026 07:28:00 GMT', now), 24 * 3600);
    // Part of a second counts as a whole one: never early.
    assert.equal(parseRetryAfter('Wed, 21 Oct 2026 07:28:01 GMT', now + 400), 1);
});

test('an HTTP date that has passed asks for no time at all', () => {
    const now = Date.parse('2026-10-21T07:28:00Z');
    assert.equal(parseRetryAfter('Wed, 21 Oct 2026 07:28:00 GMT', now), 0);
    assert.equal(parseRetryAfter('Wed, 21 Oct 2026 07:00:00 GMT', now), 0);
    assert.equal(parseRetryAfter('Sun, 06 Nov 1994 08:49:37 GMT', now), 0);
});

test('no header, or one in neither form, is no answer', () => {
    for (const value of [null, undefined, '', '   ']) {
        assert.equal(parseRetryAfter(value), null, JSON.stringify(value));
    }
    for (const value of [
        '1.5', '-1', '+1', '1e3', '0x10', '1s', 'soon', 'never', '1, 2', '１２',
        // Dates in forms HTTP no longer writes, and ones Date.parse would take.
        '2026-10-21T07:28:30Z', 'Wednesday, 21-Oct-26 07:28:30 GMT', 'Wed Oct 21 07:28:30 2026',
        'Wed, 21 Oct 2026 07:28:30', 'Wed, 21 Oct 2026 07:28:30 +0000', '21 Oct 2026', 'Oct 2026',
    ]) {
        assert.equal(parseRetryAfter(value, 0), null, JSON.stringify(value));
    }
    // A header is text. Anything else did not come from one.
    for (const value of [5, 0, true, {}, ['5']]) {
        assert.equal(parseRetryAfter(value), null, JSON.stringify(value));
    }
});

// ── how long the queue holds off ────────────────────────────────────────

test('a Retry-After header is honoured between 1 and 120 seconds', () => {
    assert.equal(pauseMs(1, 1), 1 * SECOND);
    assert.equal(pauseMs(30, 1), 30 * SECOND);
    assert.equal(pauseMs(120, 1), 120 * SECOND);
    // Below and above.
    assert.equal(pauseMs(0, 1), 1 * SECOND);
    assert.equal(pauseMs(121, 1), 120 * SECOND);
    assert.equal(pauseMs(3600, 1), 120 * SECOND);
    assert.equal(pauseMs(86400, 1), 120 * SECOND, 'a day: asked again after two minutes');
    assert.equal(pauseMs(Number.MAX_SAFE_INTEGER, 1), 120 * SECOND);
});

test('a header wins over the doubling, wherever the run stands', () => {
    assert.equal(pauseMs(2, 1), 2 * SECOND);
    assert.equal(pauseMs(2, 5), 2 * SECOND);
    assert.equal(pauseMs(2, 50), 2 * SECOND);
});

test('without a header: 5 seconds, doubled with each answer in a row, up to 60', () => {
    const steps = [1, 2, 3, 4, 5, 6, 7, 20].map(n => pauseMs(null, n) / SECOND);
    assert.deepEqual(steps, [5, 10, 20, 40, 60, 60, 60, 60]);
    assert.equal(pauseMs(null, 1000), 60 * SECOND, 'a long run stays at the top');
});

test('a run that has not started pauses as the first answer does', () => {
    assert.equal(pauseMs(null, 0), 5 * SECOND);
    assert.equal(pauseMs(null, -3), 5 * SECOND);
    assert.equal(pauseMs(undefined, 1), 5 * SECOND);
    assert.equal(pauseMs(NaN, 1), 5 * SECOND);
});

// ── a queue's run of such answers ───────────────────────────────────────

test('answers in a row double the pause; a stored change starts again', () => {
    const pause = makeQueuePause();
    const run = () => [pause.next(), pause.next(), pause.next(), pause.next(), pause.next(), pause.next()]
        .map(ms => ms / SECOND);

    assert.deepEqual(run(), [5, 10, 20, 40, 60, 60]);
    assert.equal(pause.inARow, 6);
    assert.equal(pause.next() / SECOND, 60, 'and stays there');

    pause.reset();
    assert.equal(pause.inARow, 0);
    assert.deepEqual(run(), [5, 10, 20, 40, 60, 60]);
});

test('an answer that names a time is waited for as long as it asks', () => {
    const pause = makeQueuePause();
    assert.equal(pause.next('1'), 1 * SECOND);
    assert.equal(pause.next('1'), 1 * SECOND);
    assert.equal(pause.next('90'), 90 * SECOND);
    assert.equal(pause.next('0'), 1 * SECOND);
    assert.equal(pause.next('600'), 120 * SECOND);
});

test('an answer that names a time still counts toward the run', () => {
    const pause = makeQueuePause();
    pause.next('1');
    pause.next('1');
    pause.next('1');
    assert.equal(pause.inARow, 3);
    // The fourth in a row, and the first without a header: the fourth step.
    assert.equal(pause.next() / SECOND, 40);
    assert.equal(pause.next('2') / SECOND, 2);
    assert.equal(pause.next() / SECOND, 60);
});

test('a header in neither form is treated as none', () => {
    const pause = makeQueuePause();
    assert.equal(pause.next('soon') / SECOND, 5);
    assert.equal(pause.next('1.5') / SECOND, 10);
    assert.equal(pause.next('') / SECOND, 20);
    assert.equal(pause.next(null) / SECOND, 40);
});

test('a date header is measured from the moment it is read', () => {
    const pause = makeQueuePause();
    const now = Date.parse('2026-10-21T07:28:00Z');
    assert.equal(pause.next('Wed, 21 Oct 2026 07:28:45 GMT', now), 45 * SECOND);
    assert.equal(pause.next('Wed, 21 Oct 2026 08:28:00 GMT', now), 120 * SECOND, 'an hour ahead: the most that is waited');
    assert.equal(pause.next('Wed, 21 Oct 2026 07:00:00 GMT', now), 1 * SECOND, 'already past: the least');
});

test('each queue keeps its own run', () => {
    const one = makeQueuePause();
    const other = makeQueuePause();
    one.next();
    one.next();
    assert.equal(other.next() / SECOND, 5);
    assert.equal(one.next() / SECOND, 20);
});

test('a long run of answers that name a day is asked again every two minutes', () => {
    const pause = makeQueuePause();
    for (let n = 1; n <= 1000; n++) {
        assert.equal(pause.next('86400'), 120 * SECOND, `answer ${n}`);
    }
    assert.equal(pause.inARow, 1000);
});

test('a long run of answers that name no time stays at a minute', () => {
    const pause = makeQueuePause();
    const first = [1, 2, 3, 4, 5].map(() => pause.next(null) / SECOND);
    assert.deepEqual(first, [5, 10, 20, 40, 60]);
    for (let n = 6; n <= 1000; n++) {
        assert.equal(pause.next(null), 60 * SECOND, `answer ${n}`);
    }
});

// ── the sentence that came with an answer ───────────────────────────────

test('the sentence a server gave is the detail of its JSON body', () => {
    assert.equal(saidByServer('{"detail":"Too many requests this minute."}'), 'Too many requests this minute.');
    assert.equal(saidByServer(' {"detail": "Authentication required", "code": 7} '), 'Authentication required');
});

test('the sentence is kept to one line', () => {
    assert.equal(saidByServer(JSON.stringify({ detail: '  Too many\n\trequests   this minute. ' })), 'Too many requests this minute.');
});

test('a long sentence is cut to what fits the note', () => {
    const long = 'word '.repeat(100).trim();   // 499 characters
    const said = saidByServer(JSON.stringify({ detail: long }));
    assert.equal(said.length, 200);
    assert.ok(said.endsWith('…'));
    assert.ok(long.startsWith(said.slice(0, -1)));
    // One that just fits is left whole.
    const fits = 'x'.repeat(200);
    assert.equal(saidByServer(JSON.stringify({ detail: fits })), fits);
});

test('a body with no sentence of that kind gives none', () => {
    const none = [
        undefined, null, '', '   ', 42, {},
        'Service Unavailable',
        '<html><head><title>502 Bad Gateway</title></head><body></body></html>',
        '{"detail":',                                   // cut short
        'null', '7', '"Too many requests"', '[]', '{}',
        '{"message":"Too many requests"}',
        '{"detail":""}', '{"detail":"   "}',
        '{"detail":null}', '{"detail":429}',
        '{"detail":[{"loc":["body","name"],"msg":"field required"}]}',   // a list, as for a 422
        '{"detail":{"reason":"busy"}}',
    ];
    for (const body of none) {
        assert.equal(saidByServer(body), '', String(body));
    }
});
