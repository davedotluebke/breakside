/*
 * Whose data this device holds, and what goes when it changes hands.
 *
 * The app keeps a copy of a coach's teams, rosters and games in this browser
 * so that it works with no network, and that copy outlives a session: a
 * coach whose sign-in runs out at a field with no signal keeps what was
 * recorded. The other side of that is a tablet passed from one coach to the
 * next. Three rules settle it.
 *
 *   1. The copy carries a stamp: the id of the account it was loaded for
 *      (OWNER_KEY). An account that signs in and finds its own stamp keeps
 *      the copy; one that finds no stamp takes the copy as its own.
 *   2. An account that finds another's stamp gets none of it. The copy is
 *      removed before anything is loaded or sent for the new account
 *      (takeOver). When the copy holds changes that never reached the
 *      server, the caller asks first (unsyncedCount, onArrival).
 *   3. Leaving on purpose (Sign Out, Switch account, deleting the account)
 *      ends the session on the device for certain (endSession), then removes
 *      the copy with what else on the device is one person's (leave), and
 *      stamps the device as nobody's. The app saves no teams on such a
 *      device while nobody is signed in (isNobodys). Whatever a page still
 *      open in another tab writes back all the same falls under rule 2 for
 *      whoever signs in next, the same account included.
 *
 * What "one person's" covers besides the copy: the cached team icons, an
 * unsent feedback draft, the note an invite page leaves for its own return,
 * and saved narration clips with the switch that keeps them. Clear Cache
 * (clearData) is not a change of hands and takes the copy only.
 *
 * Pure and storage-injected: it runs under node:test
 * (tests/unit/deviceData.test.mjs), and the landing pages, which are classic
 * scripts, load it with import() for their own sign-out buttons.
 */

/** The stamp: the id of the account the local copy belongs to. */
export const OWNER_KEY = 'breakside_local_data_owner';

/** The stamp left by leaving on purpose: no account may claim what is found under it. */
export const NOBODY = 'nobody';

/**
 * Whether the device was left on purpose, and no account has it since.
 *
 * @param {Storage} storage
 */
export function isNobodys(storage) {
    try {
        return storage.getItem(OWNER_KEY) === NOBODY;
    } catch (e) {
        // A browser that lets no page read has no stamp to go by.
        return false;
    }
}

/** Changes waiting to be sent, and the ones set aside after errors (store/sync.js). */
export const SYNC_QUEUE_KEY = 'breakside_sync_queue';
export const DEAD_LETTER_KEY = 'syncDeadLetter';

/**
 * Every localStorage key that holds a coach's teams, games or unsent work.
 * The one list of it: Sign Out, Clear Cache, the copy kept at sign-out and
 * the landing pages' sign-out buttons all go by it. The names are spelled
 * out so that this file needs nothing else loaded; the unit test holds each
 * to the module that owns it.
 */
export const LOCAL_DATA_KEYS = [
    'teamsData',
    SYNC_QUEUE_KEY,
    'breakside_local_players',
    'breakside_local_teams',
    'breakside_local_games',
    DEAD_LETTER_KEY,
    // Pins and last-opened times for the teams screen. Team ids embed team
    // names, so they leave with the rest (store/teamListPrefs.js).
    'breakside_team_list_prefs',
    // Sync conflicts this device was told about (store/syncConflicts.js).
    'breakside_sync_conflicts',
];

/**
 * The same data under the names it had before the app was renamed. The app
 * moves these onto the names above when it starts
 * (store/storageKeyMigration.js) and leaves one in place only when both
 * exist, which makes that one a stale copy. They go wherever the copy goes,
 * or the next start would move the stale copy back in.
 */
export const LEGACY_DATA_KEYS = [
    'ultistats_sync_queue',
    'ultistats_local_players',
    'ultistats_local_teams',
    'ultistats_local_games',
];

/**
 * What else is one person's and goes when the device changes hands: team
 * icons by team id (teams/teamSettings.js), a feedback message typed and not
 * sent (ui/feedbackDialog.js), and the note an invite page leaves for its
 * own return from a sign-in elsewhere (landing/inviteCode.js).
 */
export const PERSONAL_KEYS = [
    'breakside_team_icons',
    'breakside_feedback_draft',
    'pendingInviteCode',
];

/** Saved narration clips (narration/clipStore.js, narration/clipRecorder.js). */
export const CLIPS_DATABASE = 'breakside-narration-clips';
export const CLIPS_USED_KEY = 'breakside_narration_clips_used';
/** The switch that keeps them, inside the device's settings (settings/advancedSettings.js). */
export const SETTINGS_KEY = 'breakside_advanced_settings';
export const KEEP_CLIPS_SETTING = 'narration.recordClips';

/**
 * What to do with a session that has just arrived, before it is taken as
 * this page's own. Decides and touches nothing.
 *
 * @param {object} facts
 * @param {string|null} facts.pageUserId - the account this page is running for, if any
 * @param {string|null} facts.arrivingUserId - the account the session is for
 * @param {boolean} facts.turnedAway - this page already turned this very session away
 * @param {'own'|'unclaimed'|'another'} facts.state - whose the local copy is (whose())
 * @param {number} facts.unsynced - changes in the copy that never reached the server
 * @returns {'carry-on'|'restart'|'refuse'|'keep'|'adopt'|'ask'|'clear'}
 *   carry-on: the same account as before, nothing to settle
 *   restart:  another account, in a page that holds someone else's data in
 *             memory: start the page again and settle there
 *   refuse:   no account, or a session this page was asked to sign out again
 *   keep:     the copy is this account's own
 *   adopt:    the copy has no stamp: it becomes this account's
 *   ask:      the copy is another account's and holds unsent changes
 *   clear:    the copy is another account's and everything in it was sent
 */
export function onArrival({ pageUserId = null, arrivingUserId = null, turnedAway = false, state, unsynced = 0 } = {}) {
    if (!arrivingUserId) return 'refuse';
    if (pageUserId) return pageUserId === arrivingUserId ? 'carry-on' : 'restart';
    if (turnedAway) return 'refuse';
    if (state === 'own') return 'keep';
    if (state === 'unclaimed') return 'adopt';
    return unsynced > 0 ? 'ask' : 'clear';
}

/**
 * The question put to an account that signs in on a device holding unsent
 * changes that are not its own. OK erases them; Cancel signs out again.
 *
 * @param {number} unsynced - how many
 * @param {string} [email] - the account signing in
 * @param {object} [opts]
 * @param {boolean} [opts.nobodys] - the device is stamped as nobody's: the
 *        changes were written after a sign-out, by a page that was still
 *        open, and are no account's to pick up
 */
export function takeOverQuestion(unsynced, email, { nobodys = false } = {}) {
    const one = unsynced === 1;
    const changes = one ? '1 change' : `${unsynced} changes`;
    const who = email ? ` as ${email}` : '';
    const whose = nobodys
        ? `This device holds ${changes} that never synced to the cloud. `
            + `${one ? 'It was' : 'They were'} written after the last sign-out here, by a page that was still open.\n\n`
        : `This device holds ${changes} that another account never synced to the cloud.\n\n`;
    return whose
        + `If you continue${who}, ${one ? 'it is' : 'they are'} erased from this device. `
        + 'This cannot be undone.\n\n'
        + `Press OK to erase ${one ? 'it' : 'them'} and continue, or Cancel to sign out `
        + `and leave ${one ? 'it' : 'them'} ${nobodys ? 'where ' + (one ? 'it is' : 'they are') : 'for the other account'}.`;
}

/**
 * How many changes in the local copy the server does not have, as storage has
 * them: the ones waiting to be sent, and the ones set aside after errors.
 *
 * Every open page of the app has a queue of its own in memory and writes it
 * here, so this can hold changes that a page knows nothing of. A list that
 * cannot be read, by the browser or as a list, counts as one: the answer
 * decides whether anyone is asked before the copy is erased.
 *
 * @param {Storage} storage
 * @param {function} [warn]
 * @returns {{waiting: number, setAside: number}}
 */
export function storedChanges(storage, warn = () => {}) {
    return {
        waiting: storedList(storage, SYNC_QUEUE_KEY, warn).length,
        setAside: storedList(storage, DEAD_LETTER_KEY, warn).length,
    };
}

/** A stored list of changes. One that cannot be read is taken for a list of one. */
function storedList(storage, key, warn) {
    try {
        const raw = storage.getItem(key);
        if (raw === null || raw === undefined) return [];
        const parsed = JSON.parse(raw);
        return Array.isArray(parsed) ? parsed : [parsed];
    } catch (e) {
        warn(`Could not read ${key}; counting it as unsent work:`, e);
        return [null];
    }
}

/**
 * Of the changes that wait on the device, how many a page's own queue does
 * not have: another tab of the app has written them since that page read the
 * list. The page must not write its queue before somebody was asked about
 * them, because it writes the whole list.
 *
 * @param {Storage} storage
 * @param {object[]} own - the page's queue (getSyncQueueItems() of store/sync.js)
 * @param {function} [warn]
 */
export function waitingElsewhere(storage, own, warn = () => {}) {
    const sign = (entry) => JSON.stringify([entry?.type, entry?.id, entry?.timestamp]);
    const known = new Set(own.map(sign));
    return storedList(storage, SYNC_QUEUE_KEY, warn).filter((entry) => !known.has(sign(entry))).length;
}

/**
 * What a question about unsent changes says of the ones that were set aside.
 * The app does not send those again and shows them in no list, so nothing is
 * offered for them. Empty when there are none.
 */
export function aboutSetAside({ waiting, setAside }) {
    if (setAside === 0) return '';
    const one = setAside === 1;
    const which = waiting > 0 ? `${setAside} of them` : (one ? 'It' : 'They');
    return `${which} ${one ? 'was' : 'were'} set aside after repeated errors and will not be sent again.`;
}

/**
 * The question put before a sign-out on a page that cannot try to sync
 * first (the landing pages). OK signs out and erases; Cancel does neither.
 *
 * @param {{waiting: number, setAside: number}} unsynced - storedChanges()
 */
export function leaveQuestion(unsynced) {
    const { waiting, setAside } = unsynced;
    const total = waiting + setAside;
    const changes = total === 1 ? '1 change on this device has' : `${total} changes on this device have`;
    const rest = setAside > 0 ? 'the rest' : (waiting === 1 ? 'it' : 'them');
    const why = [
        aboutSetAside(unsynced),
        waiting > 0 ? `Opening the app while online first would let ${rest} sync.` : '',
    ].filter(Boolean).join(' ');
    return `${changes} not synced to the cloud yet.\n\n`
        + `${why}\n\n`
        + 'Signing out erases all local data on this device, including '
        + `${total === 1 ? 'this unsynced change' : 'these unsynced changes'}. This cannot be undone.\n\n`
        + 'Sign out anyway?';
}

/** How long a sign-out waits for the sign-in service before it goes on without it. */
const SIGN_OUT_WAIT_MS = 5000;

/**
 * End the session on this device, for certain, and no other.
 *
 * The sign-in library has a signOut() that does both halves: it tells the
 * service, and takes the session off the device. Two things about it do not
 * fit a sign-out that must end in a few seconds.
 *
 *   - A session that has run out is renewed before the service is told, and
 *     when that fails, as it does with no network, the library gives up and
 *     leaves the session where it is. The device then looks signed out until
 *     the next page that has a network renews it. It is also in no hurry: it
 *     goes on trying for close to half a minute.
 *   - The second half comes when the service has answered, however late, and
 *     takes away whatever session the device holds by then. To a page that
 *     stopped waiting and went on to its sign-in form, that is the next
 *     person's.
 *
 * So the halves are done apart here: the service is told, and waited for a
 * few seconds at most; then the session is taken off the device, the
 * library's own way, so that the other open pages hear of it. What the
 * service answers after that changes nothing. A renewal still on its way does
 * not bring the session back either, because the library drops one whose
 * session was removed or replaced meanwhile.
 *
 * `storage`, `storageKey` and `_removeSession` are the library's own and not
 * part of its documented surface. The library is a pinned copy in vendor/,
 * and tests/unit/endSession.test.mjs runs this against that copy.
 *
 * @param {object} auth - the sign-in library's auth client (supabaseClient.auth)
 * @param {object} [options]
 * @param {'global'|'local'} [options.scope] - 'local' ends this device's
 *        session and leaves the account's others alone
 * @param {number} [waitMs]
 * @returns {Promise<{ended: boolean, error: object|null}>} ended: no session
 *          is left on this device. error: what went wrong on the way, if
 *          anything did; the service may not have been told.
 */
export async function endSession(auth, { scope = 'global' } = {}, waitMs = SIGN_OUT_WAIT_MS) {
    let waiting = true;
    let timer = null;
    const outOfTime = new Promise((resolve) => {
        timer = setTimeout(() => {
            waiting = false;
            resolve({ error: new Error('The sign-in service did not answer in time') });
        }, waitMs);
    });
    const told = tellTheService(auth, scope, () => waiting).catch((e) => ({ error: e }));
    const { error } = await Promise.race([told, outOfTime]);
    clearTimeout(timer);

    try {
        if (await holdsSession(auth) && typeof auth._removeSession === 'function') await auth._removeSession();
        if (await holdsSession(auth)) await auth.storage.removeItem(auth.storageKey);
        return { ended: !(await holdsSession(auth)), error };
    } catch (e) {
        return { ended: false, error: e };
    }
}

/**
 * Tell the sign-in service that the session on this device is over, and
 * leave the device as it is.
 *
 * @param {function} stillWaiting - whether the sign-out still waits for this.
 *        The library does one thing at a time and may say only later which
 *        session the device holds. That can be the next person's by then.
 * @returns {Promise<{error: object|null}>}
 */
async function tellTheService(auth, scope, stillWaiting) {
    const { data, error } = await auth.getSession();
    const token = data?.session?.access_token;
    if (error || !token || !stillWaiting()) return { error: error || null };
    const { error: refused } = await auth.admin.signOut(token, scope);
    // A session the service does not know, or not any more, is over.
    const over = refused?.name === 'AuthSessionMissingError' || [401, 403, 404].includes(refused?.status);
    return { error: over ? null : refused || null };
}

/** Whether the sign-in library finds anything where it keeps its session. */
async function holdsSession(auth) {
    const stored = await auth.storage.getItem(auth.storageKey);
    return stored !== null && stored !== undefined;
}

/**
 * Build the controls over an injected storage.
 *
 * @param {object} deps
 * @param {Storage} deps.storage - localStorage, or any getItem/setItem/removeItem trio.
 * @param {{stash: function, discard: function}|null} [deps.backup] - the copy
 *        kept at sign-out (auth/signOutBackup.js). Without one no copy is kept.
 * @param {function|null} [deps.deleteDatabase] - (name) => Promise or IDBRequest;
 *        indexedDB.deleteDatabase in a browser. Without one clips are left alone.
 * @param {function} [deps.log] - Verbose diagnostics sink.
 * @param {function} [deps.warn] - Non-fatal error sink.
 */
export function makeDeviceData({
    storage,
    backup = null,
    deleteDatabase = null,
    log = () => {},
    warn = () => {},
} = {}) {

    function read(key) {
        try {
            return storage.getItem(key);
        } catch (e) {
            warn(`Could not read ${key}:`, e);
            return null;
        }
    }

    function removeAll(keys) {
        for (const key of keys) {
            try {
                storage.removeItem(key);
            } catch (e) {
                warn(`Could not remove ${key}:`, e);
            }
        }
    }

    /** Changes in the local copy that the server does not have, of both kinds (storedChanges). */
    function unsyncedCount() {
        const { waiting, setAside } = storedChanges(storage, warn);
        return waiting + setAside;
    }

    /** The account the local copy is stamped for, NOBODY, or null when it has no stamp. */
    function owner() {
        const stamp = read(OWNER_KEY);
        return stamp === null || stamp === undefined || stamp === '' ? null : stamp;
    }

    /**
     * Whose the local copy is, from the point of view of `userId`.
     * @returns {'own'|'unclaimed'|'another'}
     */
    function whose(userId) {
        const stamp = owner();
        if (stamp === null) return 'unclaimed';
        return userId && stamp === userId ? 'own' : 'another';
    }

    /** Stamp the local copy as `userId`'s. */
    function claim(userId) {
        try {
            storage.setItem(OWNER_KEY, String(userId));
            return true;
        } catch (e) {
            warn('Could not stamp the local data with its owner:', e);
            return false;
        }
    }

    /**
     * Turn clip keeping off and delete the saved clips. The switch is a
     * consent the next person at this device has not given; the clips hold
     * voices and a roster.
     * @returns {Promise<boolean>} true once a clip database was deleted;
     *          false when there was none, or it could not be deleted.
     */
    function forgetClips() {
        try {
            const raw = storage.getItem(SETTINGS_KEY);
            if (raw !== null && raw !== undefined) {
                const settings = JSON.parse(raw);
                if (settings && typeof settings === 'object'
                        && Object.prototype.hasOwnProperty.call(settings, KEEP_CLIPS_SETTING)) {
                    delete settings[KEEP_CLIPS_SETTING];
                    storage.setItem(SETTINGS_KEY, JSON.stringify(settings));
                }
            }
        } catch (e) {
            // Settings that cannot be read are read as the defaults by
            // their owner too, and the default is off.
            warn('Could not turn clip keeping off:', e);
        }

        // A device that never kept a clip has no clip database, and none is
        // opened or looked for here.
        if (read(CLIPS_USED_KEY) === null || typeof deleteDatabase !== 'function') {
            return Promise.resolve(false);
        }
        return new Promise((resolve) => {
            // The mark that clips were kept goes only once they are gone: it
            // is what makes the next leave try again if this one could not.
            const done = () => { removeAll([CLIPS_USED_KEY]); log('Deleted saved narration clips'); resolve(true); };
            const failed = (e) => { warn('Could not delete saved narration clips:', e); resolve(false); };
            try {
                const request = deleteDatabase(CLIPS_DATABASE);
                if (request && typeof request.then === 'function') {
                    request.then(done, failed);
                } else if (request && typeof request === 'object') {
                    request.onsuccess = done;
                    request.onerror = () => failed(request.error);
                    // Blocked by a page that still has the database open: the
                    // deletion goes through once that page lets go, and
                    // onsuccess fires then.
                } else {
                    done();
                }
            } catch (e) {
                failed(e);
            }
        });
    }

    /**
     * Remove the local copy of teams, games and unsent work. When some of it
     * never reached the server, a copy is kept for the account it belongs to
     * (auth/signOutBackup.js); otherwise any earlier copy goes too.
     *
     * @param {object} [opts]
     * @param {string|null} [opts.userId] - the account signed in right now
     * @param {boolean} [opts.unsynced] - whether unsent work is in the copy;
     *        read from storage when not given
     */
    function clearData({ userId = null, unsynced = unsyncedCount() > 0 } = {}) {
        if (backup) {
            if (unsynced) {
                // The copy is kept for the account the data is stamped for.
                // Without a stamp that is whoever is signed in; under
                // NOBODY it is no one, and the next sign-in removes it.
                const stamp = owner();
                const copyFor = stamp === null ? (userId || null) : (stamp === NOBODY ? null : stamp);
                backup.stash(LOCAL_DATA_KEYS, { userId: copyFor });
            } else {
                backup.discard('nothing was unsynced when local data was cleared');
            }
        }
        removeAll(LOCAL_DATA_KEYS);
        removeAll(LEGACY_DATA_KEYS);
        log('Local data cleared');
    }

    /**
     * Leave the device on purpose: Sign Out, Switch account, or an account
     * that was just deleted. Everything that is one person's goes, and the
     * device is stamped as nobody's.
     * @returns {Promise<boolean>} settles when the clips are dealt with (forgetClips)
     */
    function leave({ userId = null, unsynced } = {}) {
        clearData(unsynced === undefined ? { userId } : { userId, unsynced });
        removeAll(PERSONAL_KEYS);
        const clips = forgetClips();
        claim(NOBODY);
        return clips;
    }

    /**
     * Take the device over for `userId` from whoever it was stamped for:
     * everything that was theirs goes, with no copy kept, and the stamp
     * becomes the new account's. The copy kept at an earlier sign-out is not
     * touched here; signOutBackup.reconcileSignIn() decides about it.
     * @returns {Promise<boolean>} settles when the clips are dealt with (forgetClips)
     */
    function takeOver(userId) {
        removeAll(LOCAL_DATA_KEYS);
        removeAll(LEGACY_DATA_KEYS);
        removeAll(PERSONAL_KEYS);
        const clips = forgetClips();
        claim(userId);
        log('Local data left by another account was removed');
        return clips;
    }

    return { unsyncedCount, owner, whose, claim, clearData, forgetClips, leave, takeOver };
}
