/*
 * The words of a refused narration request.
 *
 * When the server refuses one (429, 413, 502, ...) it says why in a JSON
 * body, {"detail": "<one sentence>"}, and that sentence is what the coach
 * should read. readRefusal() takes it out of the response. It hands back the
 * status and the sentence and nothing else of the body, so that whatever a
 * caller puts into a toast, it cannot be a response body.
 *
 * Not every `detail` is a sentence. An answer to a request that did not
 * validate (422) has a list there, a proxy in front of the server answers
 * with a page of HTML, and a server can pass on what another service told
 * it, which is JSON or markup inside a string. sentenceIn() holds the rules.
 * What does not pass them is null, and the caller says it in its own words,
 * with the status.
 *
 * Pure leaf module: no DOM, no imports, no state. Used for the token
 * (realtimeSession.js, shown by micButton.js), for /finalize
 * (narrationEngine.js) and for /lineup and /squads (rosterNarration.js).
 */

/** How long a toast with the server's sentence in it stays up. The toast's
 *  default is four seconds, too short to read twenty words more. */
const REFUSAL_TOAST_MS = 8000;

/** Longer than this and it is not a sentence for a toast. */
const MAX_SENTENCE_CHARS = 300;

/** What no sentence for a coach contains: the brackets JSON and markup are
 *  made of, and control characters. */
const NOT_IN_A_SENTENCE = /[{}<>\p{Cc}]/u;

/**
 * @param {string} body  the body of a refused response
 * @returns {string|null} its sentence, on one line, or null when it has none
 */
function sentenceIn(body) {
    let answer;
    try {
        answer = JSON.parse(body);
    } catch (_) {
        return null;   // nothing at all, a page of HTML, plain text
    }
    if (!answer || typeof answer.detail !== 'string') return null;
    const sentence = answer.detail.replace(/\s+/g, ' ').trim();
    if (!sentence || sentence.length > MAX_SENTENCE_CHARS) return null;
    return NOT_IN_A_SENTENCE.test(sentence) ? null : sentence;
}

/**
 * Read a refused response. This reads its body, so once per response. It
 * never rejects: a body that cannot be read has no sentence in it.
 *
 * @param {Response} resp  a response whose status is not OK
 * @returns {Promise<{status: number, sentence: string|null}>}
 */
async function readRefusal(resp) {
    let body = '';
    try {
        body = await resp.text();
    } catch (_) { /* the connection went before the body was in */ }
    return { status: resp.status, sentence: sentenceIn(body) };
}

export { readRefusal, REFUSAL_TOAST_MS };
