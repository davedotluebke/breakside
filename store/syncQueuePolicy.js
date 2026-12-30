/*
 * What a server's answer to a queued change means for the sync queue, and how
 * long the queue holds off after an answer that was not about the change.
 *
 * Pure: no fetch, no storage, no DOM, no clock of its own. store/sync.js owns
 * the queue and applies these rules to it (processSyncQueue, and the two
 * sends that go to the server first and to the queue when that fails).
 * Unit-tested in tests/unit/syncQueuePolicy.test.mjs.
 *
 * An answer is one of four kinds (syncAnswer):
 *
 *   stored    2xx. The change is on the server and leaves the queue.
 *   wait      429, 502, 503 or 504: a server that asks a client to slow down,
 *             or one that is restarting or overloaded, as it or the proxy in
 *             front of it says so. Nothing about the change.
 *   sign-in   401: the request came without a session the server accepts.
 *             Nothing about the change either.
 *   refused   anything else (400, 403, 404, 409, 413, 422, 500, …). This one
 *             is about the change, and counts toward the tries it has before
 *             it is set aside.
 *
 * After `wait` and `sign-in` the queue holds off (makeQueuePause): for as long
 * as the answer's Retry-After header asks, kept between 1 and 120 seconds;
 * without a header it can use, 5 seconds, doubled with each such answer in a
 * row, up to 60. A stored change starts the row again.
 *
 * The sentence the server gave with such an answer (saidByServer) goes into
 * the note the queue keeps on the waiting change, for the coach to read.
 */

/** The statuses with which a server, or the proxy in front of it, asks a client to wait. */
const WAIT_STATUSES = new Set([429, 502, 503, 504]);

// A Retry-After header is honoured between these, in seconds.
const RETRY_AFTER_MIN_S = 1;
const RETRY_AFTER_MAX_S = 120;

// Without a usable header: the first pause, and where the doubling stops.
const FIRST_PAUSE_MS = 5000;
const LONGEST_UNASKED_PAUSE_MS = 60000;

/**
 * What a response status means for the queued change it answers.
 * @param {number} status
 * @returns {'stored'|'wait'|'sign-in'|'refused'}
 */
function syncAnswer(status) {
    if (status >= 200 && status < 300) return 'stored';
    if (WAIT_STATUSES.has(status)) return 'wait';
    if (status === 401) return 'sign-in';
    return 'refused';
}

// The one date form HTTP still writes (RFC 9110 § 5.6.7), spelled out because
// Date.parse alone reads far more than dates: in some engines "1" is a year.
const HTTP_DATE = /^(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun), \d{2} (?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) \d{4} \d{2}:\d{2}:\d{2} GMT$/;

/**
 * Read a Retry-After header: a whole number of seconds, or an HTTP date (then
 * the seconds from `now` until it, none if it has passed).
 * @param {string|null|undefined} value - the header as fetch gives it
 * @param {number} [now] - ms since the epoch, for the date form
 * @returns {number|null} seconds, not yet kept within any bounds; null when
 *     there is no header or it is in neither form
 */
function parseRetryAfter(value, now = Date.now()) {
    if (typeof value !== 'string') return null;
    const text = value.trim();
    if (/^\d+$/.test(text)) return Number(text);
    if (HTTP_DATE.test(text)) {
        const at = Date.parse(text);
        if (Number.isFinite(at)) return Math.max(0, Math.ceil((at - now) / 1000));
    }
    return null;
}

/**
 * How long the queue holds off after an answer that was not about the change.
 * @param {number|null} retryAfterSeconds - from parseRetryAfter; null when the
 *     answer named no time
 * @param {number} inARow - how many such answers in a row this one makes (1
 *     for the first)
 * @returns {number} ms
 */
function pauseMs(retryAfterSeconds, inARow) {
    if (typeof retryAfterSeconds === 'number' && !Number.isNaN(retryAfterSeconds)) {
        return Math.min(Math.max(retryAfterSeconds, RETRY_AFTER_MIN_S), RETRY_AFTER_MAX_S) * 1000;
    }
    const doublings = Math.max(0, inARow - 1);
    return Math.min(FIRST_PAUSE_MS * 2 ** doublings, LONGEST_UNASKED_PAUSE_MS);
}

/**
 * The run of such answers one queue is in, and the pause each one calls for.
 * Every answer counts toward the run, whether or not it named a time, so a
 * server that stops naming one is not asked again at the first step.
 * @returns {{next: function, reset: function, inARow: number}}
 */
function makeQueuePause() {
    let inARow = 0;
    return {
        /**
         * One more such answer: the pause it calls for.
         * @param {string|null} [retryAfter] - its Retry-After header, if any
         * @param {number} [now] - ms since the epoch
         * @returns {number} ms
         */
        next(retryAfter = null, now = Date.now()) {
            inARow += 1;
            return pauseMs(parseRetryAfter(retryAfter, now), inARow);
        },
        /** A change was stored: the next such answer is the first of a new run. */
        reset() {
            inARow = 0;
        },
        /** How many such answers the run holds. */
        get inARow() {
            return inARow;
        },
    };
}

// The most of a server's sentence that is kept: with the rest of the note it
// goes on one line of the pending-sync dialog, which shows 300 characters.
const SAID_MAX_CHARS = 200;

/**
 * The sentence a server gave with an answer: the `detail` of a JSON body,
 * which is how this app's API words what it will not do. As one line, and no
 * longer than fits the note it goes into.
 * @param {string|null|undefined} bodyText - the answer's body, as text
 * @returns {string} the sentence; '' when the body has none (no body, another
 *     server's error page, a `detail` that is not text)
 */
function saidByServer(bodyText) {
    if (typeof bodyText !== 'string' || !bodyText.trim()) return '';
    let body;
    try {
        body = JSON.parse(bodyText);
    } catch {
        return '';
    }
    if (!body || typeof body !== 'object' || typeof body.detail !== 'string') return '';
    const said = body.detail.replace(/\s+/g, ' ').trim();
    return said.length > SAID_MAX_CHARS ? `${said.slice(0, SAID_MAX_CHARS - 1)}…` : said;
}

// --- ES-module exports ---
export { syncAnswer, parseRetryAfter, pauseMs, makeQueuePause, saidByServer };
