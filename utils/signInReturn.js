/**
 * What a sign-in left in the address of the page it came back to.
 *
 * A sign-in with Google comes back to a page of this site with its result in
 * the address: a session (access_token=…), or the reason there is none
 * (error=…, error_code=…, error_description=…). A link from a sign-in mail of
 * the older kind, one that goes through the sign-in service first, comes back
 * the same way, with its session tagged by the kind of mail it was
 * (type=recovery, type=signup, …). Left to itself the sign-in library takes
 * any of these when the page starts.
 *
 * An address is text that anyone can write into a link. Two rules follow, for
 * every page that looks at one:
 *
 *   1. ITS WORDS ARE NEVER SHOWN. A failure is told in a sentence of this
 *      file's own, chosen by the code the address carries.
 *   2. A SESSION IS TAKEN FROM AN ADDRESS ONLY AS THE ANSWER TO A SIGN-IN
 *      THIS BROWSER STARTED. That the sign-in service stands behind a session
 *      says whose it is, not that the person at this browser meant to be
 *      signed in as them. So each button that sends a visitor to Google makes
 *      up a value first, notes it on this device, and puts it in the address
 *      it asks the answer to come back to (noteSignInStarted). The answer
 *      brings it back; an address written by anyone else cannot. The note is
 *      good for ten minutes and for one answer. A page settles this before
 *      the sign-in library has a client (settleSignInReturn), and lets the
 *      library read the address only then. Otherwise nothing is taken:
 *      whoever was signed in stays signed in, and a visitor who is not signed
 *      in is told why.
 *
 * Taken or not, the result comes off the address (addressWithoutSignInResult)
 * as soon as the library has had its look, which it takes while its client is
 * being made. What the library does next is ask the sign-in service about the
 * session. That can take long, and can fail, and nobody should find a session
 * in the address bar meanwhile.
 *
 * A session with a mail link's tag answers nothing that was started here, so
 * it is never taken. The links in this site's own sign-in mails are of another
 * kind: they bring a one-time token to the confirm page, which asks for a
 * press of its button (ARCHITECTURE.md § Sign-in mail links).
 *
 * landing/signInReturn.js is the classic-script twin of this file, for the
 * landing page and the invite page, and must be kept in step with it:
 * tests/unit/signInReturn.test.mjs runs both through the same cases.
 */

/** The link was used already or has run out (the sign-in service's code for both). */
export const LINK_RAN_OUT = 'That link no longer works: it has run out or was used already. Ask for a new one.';

/** Every other failure. */
export const SIGN_IN_NOT_FINISHED = 'That sign-in could not be finished. Please try again.';

/** A session came back that this browser did not ask for, or not lately. */
export const SIGN_IN_NOT_ASKED_HERE = 'That sign-in took too long, or was not started in this browser. Please try again.';

/** A session from a mail link of the older kind: a mail from before, or from other templates. */
export const LINK_OF_OLDER_KIND = 'That link is of a kind this site no longer takes. Sign in, or ask for a new mail.';

/**
 * Where the note that a sign-in was started is kept, how long it is good for,
 * and what its value is called in the query of the address the answer comes
 * back to.
 */
export const SIGN_IN_STARTED_KEY = 'breakside_signin_started';
export const SIGN_IN_RETURN_WITHIN_MS = 10 * 60 * 1000;
export const SIGN_IN_MARK = 'signin';

/** What a sign-in's result is named by in an address: the names the sign-in library reads. */
const RESULT_NAMES = [
    'access_token', 'refresh_token', 'expires_in', 'expires_at', 'token_type',
    'provider_token', 'provider_refresh_token',
    'error', 'error_code', 'error_description',
];

/**
 * The address's parameters as the sign-in library reads them: the fragment
 * first, then the query over it, and of a name given twice the last one. The
 * query goes in as it is: URLSearchParams takes the one question mark off it
 * that is not part of a name, and no second one.
 */
function parametersOf(hash, search) {
    const found = new Map();
    for (const part of [String(hash || '').replace(/^#/, ''), String(search || '')]) {
        new URLSearchParams(part).forEach((value, key) => { found.set(key, value); });
    }
    return found;
}

/**
 * @param {string} hash    location.hash as the page was opened
 * @param {string} [search] location.search as the page was opened
 * @returns {{ session: boolean, ofMailLink: boolean, failed: boolean, mark: string|null, message: string|null }}
 *   session: the address carries a session
 *   ofMailLink: and that session is tagged as a mail link's
 *   failed: the address says there is none, and why
 *   mark: the value it brings back for a sign-in started here, or null
 *   message: the sentence to show for a failure, or null
 */
export function readSignInReturn(hash, search) {
    const given = parametersOf(hash, search);
    const failed = given.has('error') || given.has('error_code') || given.has('error_description');
    const session = !failed && !!given.get('access_token');
    return {
        session,
        ofMailLink: session && !!given.get('type'),
        failed,
        mark: given.get(SIGN_IN_MARK) || null,
        message: !failed ? null : (given.get('error_code') === 'otp_expired' ? LINK_RAN_OUT : SIGN_IN_NOT_FINISHED),
    };
}

/** A value nobody can guess, in characters an address carries as they are. */
function madeUpValue() {
    return Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join('');
}

/**
 * Note that this browser is leaving for a sign-in that will come back with a
 * session in the address, and get the address it is to come back to: `page`,
 * with the note's value in its query. Call it right before the visitor is
 * sent away, from the button they pressed, and give the result to the sign-in
 * library as its redirectTo. A second press replaces the note of the first.
 *
 * The page's query goes along and comes back beside the answer, and the
 * library reads the query over the answer. So the names it reads a result
 * from are taken out first, and the answer is all it finds.
 * @param {string} page      the page the answer belongs to, as a whole address
 * @param {Storage} storage  localStorage: the answer comes back as a fresh load
 * @param {number} now       milliseconds
 * @returns {string}
 */
export function noteSignInStarted(page, storage, now) {
    const mark = madeUpValue();
    try {
        storage.setItem(SIGN_IN_STARTED_KEY, JSON.stringify({ mark, at: now }));
    } catch (_) { /* storage off: the answer will not be taken, and the page says so */ }
    const back = new URL(page);
    for (const name of [...RESULT_NAMES, 'type']) back.searchParams.delete(name);
    back.searchParams.set(SIGN_IN_MARK, mark);
    back.hash = '';     // where the answer goes
    return back.href;
}

/**
 * Whether an answer with this value is to the sign-in the note is about, and
 * in time: within ten minutes of it (or the ten before it, for a clock that
 * was set back meanwhile). Its own answer uses the note up. A note that has
 * run out, or is none, is cleared away; one that still waits for its answer
 * stays.
 */
function takeSignInStarted(storage, now, mark) {
    try {
        let note = null;
        try { note = JSON.parse(storage.getItem(SIGN_IN_STARTED_KEY)); } catch (_) { /* not a note */ }
        const good = !!note && typeof note.mark === 'string' && note.mark !== ''
            && typeof note.at === 'number' && Math.abs(now - note.at) <= SIGN_IN_RETURN_WITHIN_MS;
        const answered = good && note.mark === mark;
        if (answered || !good) storage.removeItem(SIGN_IN_STARTED_KEY);
        return answered;
    } catch (_) {
        return false;   // storage off
    }
}

/**
 * Settle what becomes of the result an address carries. Once per load, before
 * the sign-in library has a client: the note is used up here.
 *
 * The answer is an address with the note's value and a session of no mail
 * link, or with that value and a failure, which ends the sign-in too. Any
 * other page of the site, loaded while the visitor is away at Google, leaves
 * the note where it is.
 *
 * @param {object} found     from readSignInReturn()
 * @param {Storage} storage  localStorage
 * @param {number} now       milliseconds
 * @returns {{ take: boolean, answered: boolean, message: string|null }}
 *   take: let the sign-in library read the address (its detectSessionInUrl)
 *   answered: the address carries a result, taken or not; the page takes it
 *       off its address, as soon as the library has read what it is given
 *   message: the sentence to show if nobody is signed in afterwards, or null
 */
export function settleSignInReturn(found, storage, now) {
    const couldAnswer = found.failed || (found.session && !found.ofMailLink);
    const asked = couldAnswer && takeSignInStarted(storage, now, found.mark);
    const take = found.session && asked;
    let message = found.message;
    if (take) message = SIGN_IN_NOT_FINISHED;
    else if (found.session) message = found.ofMailLink ? LINK_OF_OLDER_KIND : SIGN_IN_NOT_ASKED_HERE;
    return { take, answered: found.session || found.failed, message };
}

/**
 * This page's address without a sign-in's result: no fragment, and the query
 * without the names a result goes by and the value it brought back. The rest
 * of the query stays (an invite page keeps its code).
 * @param {string} pathname  location.pathname
 * @param {string} search    location.search
 * @returns {string} what to hand to history.replaceState()
 */
export function addressWithoutSignInResult(pathname, search) {
    const query = new URLSearchParams(String(search || ''));
    let carried = false;
    for (const name of RESULT_NAMES) {
        if (query.has(name)) carried = true;
        query.delete(name);
    }
    query.delete(SIGN_IN_MARK);
    // The tag belongs to the result it came with.
    if (carried) query.delete('type');
    const rest = query.toString();
    return String(pathname || '/') + (rest ? `?${rest}` : '');
}
