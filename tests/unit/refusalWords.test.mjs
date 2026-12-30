/*
 * narration/refusalWords.js — the server's own sentence, taken out of a
 * refused narration request.
 *
 * Each rule for what counts as a sentence is tried from both sides: what it
 * lets through, and what it turns into null (the caller then shows words of
 * its own, with the status). The responses are real Response objects; the
 * sentences are this file's own.
 *
 * What the coach reads on each route is pinned in the browser, by
 * tests/scenarios/43-narration-refusal.spec.ts.
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';

import { readRefusal, REFUSAL_TOAST_MS } from '../../narration/refusalWords.js';

const WAIT = 'Please wait a moment and try again.';

const refused = (body, status = 429) => new Response(body, { status });

/** The sentence found in this body, sent as it is. */
const inBody = async (body) => (await readRefusal(refused(body))).sentence;

/** The sentence found when this is the answer's `detail`. */
const inDetail = (detail) => inBody(JSON.stringify({ detail }));

test('the sentence in `detail` is handed back with the status', async () => {
    for (const status of [403, 413, 429, 500, 502, 503]) {
        assert.deepEqual(
            await readRefusal(refused(JSON.stringify({ detail: WAIT }), status)),
            { status, sentence: WAIT });
    }
});

test('nothing else of the body is handed back, sentence or not', async () => {
    const withSentence = await readRefusal(refused(JSON.stringify({
        detail: WAIT, code: 'busy', request: { roster: ['Alice', 'Bob'] },
    })));
    assert.deepEqual(withSentence, { status: 429, sentence: WAIT });

    const without = await readRefusal(refused('<h1>Bad Gateway</h1>', 502));
    assert.deepEqual(without, { status: 502, sentence: null });
});

test('the body must be a JSON object', async () => {
    assert.equal(await inBody(`{"detail": "${WAIT}"}`), WAIT);
    assert.equal(await inBody(`\r\n  {"detail": "${WAIT}"}\n`), WAIT, 'space around it is still JSON');

    for (const body of [
        '',
        '   ',
        WAIT,                                              // plain text
        '<!DOCTYPE html><html><body><h1>502 Bad Gateway</h1></body></html>',
        `{"detail": "${WAIT}`,                             // cut off on the way
        `{'detail': '${WAIT}'}`,
        'null',
        'true',
        '429',
        `"${WAIT}"`,
        `["${WAIT}"]`,
        `[{"detail": "${WAIT}"}]`,
    ]) {
        assert.equal(await inBody(body), null, body);
    }
    assert.equal(await inBody(null), null, 'an answer with no body at all');
});

test('`detail` must be a string', async () => {
    assert.equal(await inDetail('429'), '429', 'digits in a string are a string');

    for (const detail of [429, true, null, {}, { message: WAIT }, [], [WAIT]]) {
        assert.equal(await inDetail(detail), null, JSON.stringify(detail));
    }
    assert.equal(await inBody('{}'), null, 'no detail');
    assert.equal(await inBody(JSON.stringify({ message: WAIT })), null, 'a sentence under another name');

    // How a request that did not validate is answered (422).
    assert.deepEqual(
        await readRefusal(refused(JSON.stringify({
            detail: [{ type: 'string_too_long', loc: ['body', 'transcript'], msg: 'String is too long', input: 'x' }],
        }), 422)),
        { status: 422, sentence: null });
});

test('white space is collapsed to single spaces and trimmed', async () => {
    assert.equal(await inDetail('  Please wait\n\n\ta moment\r\nand   try again. \n'), WAIT);
    assert.equal(await inDetail('Please\u00a0wait\u2028a\u2029moment and\u3000try again.'), WAIT);
});

test('there must be something left, and no more than 300 characters', async () => {
    for (const empty of ['', ' ', '\n\t\r\n', '\u00a0\u2028']) {
        assert.equal(await inDetail(empty), null, JSON.stringify(empty));
    }
    assert.equal(await inDetail('?'), '?');

    const words = (length) => 'wait '.repeat(length).slice(0, length - 1) + '.';
    assert.equal(words(300).length, 300);
    assert.equal(await inDetail(words(300)), words(300));
    assert.equal(await inDetail(words(301)), null);

    // Counted as it would be shown, not as it was sent.
    const spread = `\n\n  ${words(300).replaceAll(' ', '   ')}  \n\n`;
    assert.ok(spread.length > 300);
    assert.equal(await inDetail(spread), words(300));
});

test('no brace and no angle bracket, wherever it stands', async () => {
    for (const mark of ['{', '}', '<', '>']) {
        for (const detail of [`${mark} ${WAIT}`, `Please wait ${mark} a moment.`, `${WAIT}${mark}`]) {
            assert.equal(await inDetail(detail), null, detail);
        }
    }
    // Another service's raw answer, passed on inside the string.
    assert.equal(await inDetail('Upstream said: {"error": {"message": "no"}}'), null);
    assert.equal(await inDetail('Upstream said: <h1>Bad Gateway</h1>'), null);

    // Every other mark is a sentence's to use, and comes through untouched.
    const marks = `Wait (a "moment" & it's back) [see #7]: 50% / 1; a\\b, x=y+z*2 ~ ok? &lt;b&gt; !`;
    assert.equal(await inDetail(marks), marks);
});

test('no control character', async () => {
    const control = [];
    for (let c = 0x00; c <= 0x1f; c++) control.push(c);
    for (let c = 0x7f; c <= 0x9f; c++) control.push(c);
    let refusedOnes = 0;
    for (const c of control) {
        const char = String.fromCharCode(c);
        // Tab, line feed, vertical tab, form feed and carriage return are
        // white space, and have become a space by the time this is asked.
        const expected = /\s/.test(char) ? 'Please wait.' : null;
        if (expected === null) refusedOnes++;
        assert.equal(await inDetail(`Please${char}wait.`), expected, `U+${c.toString(16).padStart(4, '0')}`);
    }
    assert.equal(refusedOnes, control.length - 5);

    // Their neighbours are text, and so is every other script.
    for (const text of ['Please~wait.', '¡Espera un momento!', 'Un instant… réessayez — merci.', 'もう一度お試しください。', 'Back soon 🥏']) {
        assert.equal(await inDetail(text), text);
    }
});

test('the body is read once, as text, and nothing but the status is asked of the response', async () => {
    let reads = 0;
    const resp = new Proxy({}, {
        get(_, name) {
            if (name === 'status') return 413;
            if (name === 'text') return async () => { reads++; return JSON.stringify({ detail: WAIT }); };
            throw new Error(`asked for ${String(name)}`);
        },
    });
    assert.deepEqual(await readRefusal(resp), { status: 413, sentence: WAIT });
    assert.equal(reads, 1);
});

test('a body that cannot be read has no sentence, and the status is still told', async () => {
    const broken = new Response(new ReadableStream({
        start(controller) {
            controller.enqueue(new TextEncoder().encode('{"detail": "Please wait'));
            controller.error(new TypeError('network error'));
        },
    }), { status: 502 });
    assert.deepEqual(await readRefusal(broken), { status: 502, sentence: null });

    const spent = refused(JSON.stringify({ detail: WAIT }));
    await spent.text();
    assert.deepEqual(await readRefusal(spent), { status: 429, sentence: null });
});

test('a toast with a sentence in it stays for eight seconds', () => {
    assert.equal(REFUSAL_TOAST_MS, 8000);
});
