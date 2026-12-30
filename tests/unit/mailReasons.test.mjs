/*
 * teams/mailReasons.js: why a message to a team's lists was held or not
 * kept, in words, and whether the screen offers to add its sender.
 *
 * The reasons are the server's, given as keys. The first test reads them out
 * of the server's own source, so that a reason added there without words here
 * fails, instead of showing a coach the key.
 *
 * How the screen uses them (the rows, the buttons, the activity log) is
 * tests/scenarios/47-held-mail.spec.ts.
 *
 * Run: node --test 'tests/unit/*.test.mjs'
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import { reasonLabel, heldReason, mayAddSender } from '../../teams/mailReasons.js';

const repoRoot = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
const server = name => readFileSync(join(repoRoot, 'breakside_server', 'mail', name), 'utf8');

/**
 * Every reason the server can put on a held message or on a row of the
 * activity log, or refuse a delivery for, by the way its code gives them.
 * A reason that is only the result of a run (`RelayResult(…, "duplicate")`)
 * reaches no screen and is not one of them.
 */
function serverReasons() {
    const policy = server('policy.py');
    const relay = server('relay.py');
    const limits = Object.fromEntries(
        [...server('limits.py').matchAll(/^([A-Z_]+) = "([^"]+)"/gm)].map(m => [m[1], m[2]]));
    const loopReason = policy.match(/^def loop_reason\(.*?(?=^def )/ms)?.[0] || '';
    const words = code => (code.replace(/ if .* else /, ' ').match(/"[^"]+"/g) || []).map(word => word.slice(1, -1));
    const ways = {
        // decision.reason = "a" if kind == "player" else "b"
        // decision.action, decision.reason = "quarantine", "c"
        assigned: [...`${policy}\n${relay}`.matchAll(/\bdecision\.reason = (.*)$/gm)]
            .flatMap(m => words(m[1].replace(/^"(?:relay|quarantine|drop)", /, ''))),
        // return "loop-own-header"; return "a" if … else "b"
        loops: [...loopReason.matchAll(/^\s+return (".*)$/gm)].flatMap(m => words(m[1])),
        // return ("drop", "spam")
        returned: [...policy.matchAll(/^\s+return \("(?:drop|quarantine)", "([^"]+)"\)/gm)].map(m => m[1]),
        planned: [...relay.matchAll(/_Plan\("drop", "([^"]+)"/g)].map(m => m[1]),
        written: [...relay.matchAll(/"reason": "([^"]+)"/g)].map(m => m[1]),
        limits: Object.values(limits),
        // The server's own words for them: in the coaches' notice, and in the
        // answer to a delivery that cannot be made.
        tables: ['REASON_TEXT', 'RELEASE_REFUSALS'].flatMap(name => {
            const start = relay.indexOf(`\n${name} = {\n`);
            const table = relay.slice(start, relay.indexOf('\n}\n', start));
            return [...table.matchAll(/^ {4}(?:"([^"]+)"|limits\.([A-Z_]+)):/gm)].map(m => m[1] || limits[m[2]]);
        }),
    };
    for (const [way, found] of Object.entries(ways)) {
        assert.ok(found.length && found.every(Boolean), `the server's source is still read right: ${way}`);
    }
    return [...new Set(Object.values(ways).flat())].sort();
}

test('every reason the server gives has words', () => {
    const reasons = serverReasons();
    for (const known of ['unknown-sender', 'unknown-alias', 'unverified-sender', 'no-recipients', 'auto-report',
        'loop-own-address', 'virus', 'headers-too-long', 'held-mail-full', 'team-daily-limit']) {
        assert.ok(reasons.includes(known), `found in the server's source: ${known}`);
    }
    assert.deepEqual(reasons.filter(reason => reasonLabel(reason) === reason), [], 'reasons that show as their key');
});

test('a word the app has no words for is shown as it is, whatever it is spelled like', () => {
    for (const word of ['something-new', 'constructor', 'toString', '__proto__', 'hasOwnProperty']) {
        assert.equal(reasonLabel(word), word);
        assert.deepEqual(heldReason({ reason: word }), { label: word, advice: '' });
    }
    for (const none of [null, undefined, '']) {
        assert.equal(reasonLabel(none), '');
        assert.deepEqual(heldReason({ reason: none }), { label: '', advice: '' });
    }
});

test('a held message says why, and what a coach can do about it where that is open', () => {
    const rows = [
        // [the message, why it is held, what a coach can do about it]
        [{ reason: 'unknown-sender' }, 'Sender not in the directory', ''],
        [{ reason: 'not-allowed-to-post' }, 'Sender may not post to this list', ''],
        [{ reason: 'list-disabled' },
            'List is turned off',
            'The message can be delivered once the list is turned on.'],
        [{ reason: 'dmarc-fail', senderCheck: 'fail' }, 'Possible spoof (sender domain check failed)', ''],
        [{ reason: 'unverified-sender', senderCheck: 'unverified' },
            'Could not confirm who sent it (it may still be genuine)',
            'If you are sure that it is from the person it names, deliver it.'],
        [{ reason: 'unverified-sender', senderCheck: 'unverified', oddHeaders: true },
            'Could not confirm who sent it (it may still be genuine)',
            'The technical lines at its top are not written the way mail programs write them. '
            + 'Unless you expect it, ask the person it names before you deliver it.'],
        [{ reason: 'unverified-sender' },
            'Could not confirm who sent it (it may still be genuine)',
            'If you are sure that it is from the person it names, deliver it.'],
        [{ reason: 'no-working-address' },
            'Delivery to everyone on this list is stopped',
            'Every address has failed, or has reported the team\'s mail as unwanted. '
            + 'When one works again, clear its mark, then deliver the message.'],
        [{ reason: 'team-hourly-limit' },
            'The team\'s sending limit for one hour was reached',
            'The message can be delivered once an hour has passed.'],
        [{ reason: 'team-daily-limit' },
            'The team\'s sending limit for one day was reached',
            'The message can be delivered once a day has passed.'],
        [{ reason: 'server-daily-limit' },
            'Breakside\'s sending limit for one day was reached',
            'The message can be delivered once a day has passed.'],
        [{ reason: 'sender-hourly-limit' },
            'This sender\'s limit for one hour was reached',
            'The message can be delivered once an hour has passed.'],
    ];
    for (const [item, label, advice] of rows) assert.deepEqual(heldReason(item), { label, advice });
});

test('a message held for something else says so when it could not be confirmed who sent it', () => {
    const doubt = 'It could not be confirmed who sent it.';
    for (const senderCheck of ['unverified', 'fail', 'a-word-from-later']) {
        const advice = reason => heldReason({ reason, from: 'morgan@example.com', senderCheck }).advice;
        assert.equal(advice('unknown-sender'), `${doubt} If you know the address, add it with the form below.`);
        assert.equal(advice('not-allowed-to-post'), doubt);
        assert.equal(advice('list-disabled'), `${doubt} The message can be delivered once the list is turned on.`);
        assert.equal(advice('team-hourly-limit'), `${doubt} The message can be delivered once an hour has passed.`);
    }
    // Whatever it is held for: the row says it, and says it once.
    const said = item => Object.values(heldReason(item)).join(' ')
        .match(/could not be confirmed who sent it|Could not confirm who sent it|Possible spoof/g) || [];
    for (const reason of [...serverReasons(), 'something-new']) {
        assert.equal(said({ reason, senderCheck: 'unverified' }).length, 1, reason);
        assert.equal(said({ reason, senderCheck: 'unverified', oddHeaders: true }).length, 1, `${reason}, odd headers`);
        if (['unverified-sender', 'dmarc-fail', 'auth-fail'].includes(reason)) continue;
        for (const senderCheck of ['pass', null, undefined]) {
            assert.equal(said({ reason, senderCheck }).length, 0, `${reason}, ${senderCheck}`);
        }
    }
});

test('a stranger\'s message says how its sender stands in the directory now', () => {
    const held = { reason: 'unknown-sender', from: 'morgan@example.com', senderCheck: 'pass', knownSender: false };
    const listOff = 'The message can be delivered once the list is turned on.';
    const standings = [
        // [who has the address there now, what the row says]
        [null, 'Sender not in the directory'],
        [{ status: 'paused' }, 'Sender is in the directory, but not active'],
        [{ status: 'alumni' }, 'Sender is in the directory, but not active'],
        [{ status: 'active' }, 'Sender was not active in the directory when it came'],
        [{}, 'Sender was not active in the directory when it came'],
    ];
    for (const [contact, words] of standings) {
        assert.deepEqual(heldReason(held, contact), { label: words, advice: '' });
        assert.equal(mayAddSender(held, contact), contact === null, `added once, and not beside somebody who is there: ${words}`);
        // In doubt: somebody who is there already is not to be added by hand.
        assert.deepEqual(heldReason({ ...held, senderCheck: 'unverified' }, contact), {
            label: words,
            advice: `It could not be confirmed who sent it.${contact ? '' : ' If you know the address, add it with the form below.'}`,
        });
        // Held for something else: that is the label, and this the line below.
        assert.deepEqual(heldReason({ ...held, reason: 'list-disabled' }, contact), { label: 'List is turned off', advice: `${words}. ${listOff}` });
        assert.equal(heldReason({ ...held, reason: 'list-disabled', senderCheck: 'unverified' }, contact).advice,
            `${words}. It could not be confirmed who sent it. ${listOff}`);
    }
    // Not of a sender the server knew, nor where it did not say.
    for (const knownSender of [true, null, undefined]) {
        assert.equal(heldReason({ ...held, reason: 'list-disabled', knownSender }).advice, listOff, String(knownSender));
    }
});

test('where the headers are odd, nothing is said of the address on the row', () => {
    // It may not be the writer's: a message that names no address shows the
    // sending server's, and that can be somebody's in the directory.
    const odd = 'The technical lines at its top are not written the way mail programs write them. '
        + 'Unless you expect it, ask the person it names before you deliver it.';
    const held = { from: 'morgan@example.com', senderCheck: 'unverified', knownSender: false, oddHeaders: true };
    for (const contact of [null, { status: 'active' }, { status: 'paused' }]) {
        const row = reason => heldReason({ ...held, reason }, contact);
        for (const reason of ['unknown-sender', 'unverified-sender']) {
            assert.deepEqual(row(reason), { label: 'Could not confirm who sent it (it may still be genuine)', advice: odd });
        }
        assert.deepEqual(row('list-disabled'), {
            label: 'List is turned off',
            advice: `It could not be confirmed who sent it. ${odd} The message can be delivered once the list is turned on.`,
        });
        assert.deepEqual(heldReason({ ...held, reason: 'dmarc-fail', senderCheck: 'fail' }, contact),
            { label: 'Possible spoof (sender domain check failed)', advice: odd });
        for (const senderCheck of ['unverified', null, undefined]) {
            assert.equal(mayAddSender({ ...held, reason: 'unknown-sender', senderCheck }, contact), false);
        }
    }
});

test('the sender can be added only where nothing puts the address in doubt', () => {
    const stranger = { reason: 'unknown-sender', from: 'morgan@example.com' };
    assert.equal(mayAddSender({ ...stranger, senderCheck: 'pass' }), true);
    assert.equal(mayAddSender({ ...stranger, senderCheck: null }), true, 'no checks to go by');
    assert.equal(mayAddSender(stranger), true, 'held before the server kept the result');
    for (const senderCheck of ['fail', 'unverified', 'a-word-from-later', '', false]) {
        assert.equal(mayAddSender({ ...stranger, senderCheck }), false, String(senderCheck));
    }
});

test('the sender can be added only for a stranger\'s message that gives an address', () => {
    for (const from of [null, undefined, '']) {
        assert.equal(mayAddSender({ reason: 'unknown-sender', from, senderCheck: 'pass' }), false);
    }
    for (const reason of ['unverified-sender', 'not-allowed-to-post', 'not-on-event', 'dmarc-fail', 'team-hourly-limit', null]) {
        assert.equal(mayAddSender({ reason, from: 'morgan@example.com', senderCheck: 'pass' }), false, String(reason));
    }
});
