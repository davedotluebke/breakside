/**
 * What a sign-in link left in the address of the page it came back to.
 *
 * A sign-in with Google, and a link from a sign-in mail of the older kind
 * (one that goes through the sign-in service first), come back to a page of
 * this site with their result in the address: a session (access_token=…),
 * tagged type=recovery when the link was a password reset, or the reason
 * there is none (error=…, error_code=…, error_description=…). The sign-in
 * library reads that when the page starts.
 *
 * An address is text that anyone can write into a link. Two rules follow, for
 * every page that looks at one:
 *
 *   1. ITS WORDS ARE NEVER SHOWN. A failure is told in a sentence of this
 *      file's own, chosen by the code the address carries.
 *   2. THE TAG ALONE OPENS NOTHING. A page offers the form that sets a new
 *      password without asking for the current one only when the session the
 *      sign-in library now holds is the very one the address carried with
 *      the tag (isRecoverySession). The library takes a session from an
 *      address only after the sign-in service has confirmed it; an address
 *      that merely says "recovery", next to whoever is signed in already,
 *      names no such session.
 *
 * The library also announces a reset it has taken (its PASSWORD_RECOVERY
 * event). The pages listen for that as well; this reader is what does not
 * depend on the listener being there in time.
 *
 * landing/signInReturn.js is the classic-script twin of this file, for the
 * landing page, and must be kept in step with it:
 * tests/unit/signInReturn.test.mjs runs both through the same cases.
 */

/** The link was used already or has run out (the sign-in service's code for both). */
export const LINK_RAN_OUT = 'That link no longer works: it has run out or was used already. Ask for a new one.';

/** Every other failure. */
export const SIGN_IN_NOT_FINISHED = 'That sign-in could not be finished. Please try again.';

/**
 * The address's parameters as the sign-in library reads them: the fragment
 * first, then the query over it, and of a name given twice the last one.
 */
function parametersOf(hash, search) {
    const found = new Map();
    for (const part of [String(hash || '').replace(/^#/, ''), String(search || '').replace(/^\?/, '')]) {
        new URLSearchParams(part).forEach((value, key) => { found.set(key, value); });
    }
    return found;
}

/**
 * @param {string} hash    location.hash as the page was opened
 * @param {string} [search] location.search as the page was opened
 * @returns {{ recoveryToken: string|null, failed: boolean, message: string|null }}
 *   recoveryToken: the session the address carries as a password reset, or null
 *   failed: the address says the link did not work
 *   message: the sentence to show for that, or null
 */
export function readSignInReturn(hash, search) {
    const given = parametersOf(hash, search);
    const failed = given.has('error') || given.has('error_code') || given.has('error_description');
    const token = given.get('access_token');
    return {
        recoveryToken: !failed && given.get('type') === 'recovery' && token ? token : null,
        failed,
        message: !failed ? null : (given.get('error_code') === 'otp_expired' ? LINK_RAN_OUT : SIGN_IN_NOT_FINISHED),
    };
}

/**
 * Whether `session`, the one the sign-in library holds now, is the password
 * reset the address carried.
 * @param {{recoveryToken: string|null}|null} signInReturn  from readSignInReturn()
 * @param {{access_token?: string}|null} session
 */
export function isRecoverySession(signInReturn, session) {
    const token = signInReturn ? signInReturn.recoveryToken : null;
    return typeof token === 'string' && token !== '' && !!session && session.access_token === token;
}
