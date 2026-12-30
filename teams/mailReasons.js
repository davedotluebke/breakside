/**
 * Why a message to a team's lists did not simply go out, in words for the
 * coach, and whether its sender can be added to the directory from there.
 *
 * Pure: no DOM, unit-tested directly (tests/unit/mailReasons.test.mjs). The
 * server gives a reason as a key, on a held message and on a row of the
 * activity log; the Email Lists screen (teamMail.js) asks this module what
 * to say. The keys come from breakside_server/mail (policy.py, limits.py,
 * relay.py). The notice that tells the coaches of a held message says the
 * same things by email (REASON_TEXT in relay.py), so a new key needs words
 * in both places.
 */
import { toIdTable } from '../utils/idTable.js';

// Both tables are looked up with a word from a server reply, so they are
// tables without a prototype (utils/idTable.js): a word they do not hold has
// no entry, and is itself what the screen shows, as text. A label is also a
// cell of the activity log, a narrow one on a phone: a few words, and for a
// held message the rest goes into the advice below.
const REASON_LABELS = toIdTable({
    // Held for a coach.
    'unknown-sender': 'Sender not in the directory, or not active',
    'not-allowed-to-post': 'Sender may not post to this list',
    'not-on-event': 'Sender is not on this event\'s list',
    'unverified-sender': 'Could not confirm who sent it (it may still be genuine)',
    'dmarc-fail': 'Possible spoof (sender domain check failed)',
    'auth-fail': 'Possible spoof (both sender checks failed)',
    'list-disabled': 'List is turned off',
    'unknown-alias': 'No player has this address',
    'no-working-address': 'Delivery to everyone on this list is stopped',
    'too-many-recipients': 'Too many recipients',
    'team-hourly-limit': 'The team\'s sending limit for one hour was reached',
    'team-daily-limit': 'The team\'s sending limit for one day was reached',
    'server-daily-limit': 'Breakside\'s sending limit for one day was reached',
    'sender-hourly-limit': 'This sender\'s limit for one hour was reached',
    // Not kept.
    'held-mail-full': 'Discarded: no room for more held messages',
    'no-recipients': 'Nobody is on this list',
    'unknown-list': 'There is no such list',
    'headers-too-long': 'The technical lines at its top are too long to pass on',
    'spam': 'The mail service marked it as spam',
    'virus': 'The mail service found a virus in it',
    'loop-own-header': 'Already relayed by Breakside (loop)',
    'loop-precedence': 'Bulk or list mail',
    'loop-auto-submitted': 'Auto-generated mail',
    'loop-auto-reply': 'Auto-reply',
    'loop-own-address': 'Sent from a list address',
    'auto-delivery-report': 'Delivery report from a mail server (the bounce is noted on the contact)',
    'auto-report': 'Automated report from a mail server',
    'auto-mailer-daemon': 'Automated mail from a mail server',
    'auto-null-sender': 'Automated mail (no sender address)',
});

// What a coach can do about it, where the label leaves that open. Said of a
// message that is still held, and not of a row of the log, where it is over.
// A message can wait for days, so none of these says "later" or "tomorrow".
const HELD_ADVICE = toIdTable({
    'list-disabled': 'The message can be delivered once the list is turned on.',
    'no-working-address': 'Every address has failed, or has reported the team\'s mail as unwanted. '
        + 'When one works again, clear its mark, then deliver the message.',
    'team-hourly-limit': 'The message can be delivered once an hour has passed.',
    'team-daily-limit': 'The message can be delivered once a day has passed.',
    'server-daily-limit': 'The message can be delivered once a day has passed.',
    'sender-hourly-limit': 'The message can be delivered once an hour has passed.',
});

/** A reason in a few words; the server's own word where this app has none for it. */
export function reasonLabel(reason) {
    return REASON_LABELS[reason] || reason || '';
}

/**
 * How the sender of a message that was held as a stranger's stands in the
 * directory, as it is now. `contact` is whoever has the address there, null
 * for nobody. The server takes mail only from active contacts, so that of a
 * paused one is held like a stranger's; and somebody who is active now has
 * been added, or taken up again, since the message came.
 */
function senderStanding(contact) {
    if (!contact) return 'Sender not in the directory';
    if ((contact.status || 'active') !== 'active') return 'Sender is in the directory, but not active';
    return 'Sender was not active in the directory when it came';
}

/**
 * Whether it is open to doubt that a message comes from the address it gives
 * as its sender. `senderCheck` is what the checks made on its arrival came
 * to: 'pass' when they tie the message to that address, null when there were
 * none to go by, and absent on a message held before the server kept it.
 * `oddHeaders` is set where the lines that say who sent it can be read in
 * more than one way.
 */
function senderInDoubt(item) {
    return item.reason === 'unverified-sender' || Boolean(item.oddHeaders)
        || (item.senderCheck != null && item.senderCheck !== 'pass');
}

/**
 * Whether "Add & deliver" is offered for a held message: for one from an
 * address that nobody in the directory has, and only while nothing puts that
 * address in doubt. A From line is what a message says about itself, and an
 * address in the directory may post from then on, so the server refuses to
 * add one on that word alone. A coach who knows the address adds it by hand.
 */
export function mayAddSender(item, contact = null) {
    return item.reason === 'unknown-sender' && Boolean(item.from) && !contact && !senderInDoubt(item);
}

// These say themselves that it is not certain who sent the message.
const ABOUT_WHO_SENT_IT = new Set(['unverified-sender', 'dmarc-fail', 'auth-fail']);

/** What a coach can do about a message that nothing ties to its sender. */
function doubtAdvice(item, contact) {
    if (item.oddHeaders) {
        return 'The technical lines at its top are not written the way mail programs write them. '
            + 'Unless you expect it, ask the person it names before you deliver it.';
    }
    if (item.reason === 'unverified-sender') return 'If you are sure that it is from the person it names, deliver it.';
    if (item.reason === 'unknown-sender' && !contact) return 'If you know the address, add it with the form below.';
    return '';
}

/**
 * For a message's row among the held ones: `label`, why it is held, and
 * `advice`, what else a coach should know before delivering it ('' where the
 * label says enough). `contact` is who has the sender's address in the
 * directory now, as for `mayAddSender`.
 *
 * A message is held for the first reason that applies. One that waits
 * because its list is turned off can also be from somebody the team does not
 * know, or one that nothing ties to the person it names, and then the row
 * says so: Deliver takes the coach's word for it.
 */
export function heldReason(item, contact = null) {
    // Where the headers are odd, the address on the row may not be its
    // writer's (a message that names none shows the sending server's), so
    // nothing is said of how that address stands in the directory.
    const reason = item.oddHeaders && item.reason === 'unknown-sender' ? 'unverified-sender' : item.reason;
    const advice = [];
    if (item.knownSender === false && !item.oddHeaders && reason !== 'unknown-sender') advice.push(`${senderStanding(contact)}.`);
    if (senderInDoubt(item)) {
        if (!ABOUT_WHO_SENT_IT.has(reason)) advice.push('It could not be confirmed who sent it.');
        advice.push(doubtAdvice(item, contact));
    }
    advice.push(HELD_ADVICE[reason]);
    return {
        label: reason === 'unknown-sender' ? senderStanding(contact) : reasonLabel(reason),
        advice: advice.filter(Boolean).join(' '),
    };
}
