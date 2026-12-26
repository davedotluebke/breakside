/*
 * Telling the coach about a sync conflict: two devices recorded into the
 * same game without seeing each other's play, and the server kept one copy
 * and backed up the other (breakside_server/storage/game_conflict.py).
 *
 * How a device says which server state its copy grew from is in
 * ARCHITECTURE.md § Diverged game copies: the play token rides on the Game
 * (`basePlay`), saved with it in teamsData and sent as X-Base-Play.
 *
 * The toast is easy to miss when a queued sync lands in the background, so
 * each report is also kept here, newest first. User data (game ids embed
 * team names): auth/auth.js clears the key on sign-out with the rest.
 */

export const SYNC_CONFLICTS_KEY = 'breakside_sync_conflicts';
const MAX_CONFLICTS = 20;

/** The conflicts this device was told about, newest first. */
export function listSyncConflicts() {
    try {
        const list = JSON.parse(localStorage.getItem(SYNC_CONFLICTS_KEY) || '[]');
        return Array.isArray(list) ? list : [];
    } catch (e) {
        return [];
    }
}

/** Remember a conflict the server reported. Never throws. */
export function recordSyncConflict(entry) {
    const next = [{ ...entry, reportedAt: Date.now() }, ...listSyncConflicts()].slice(0, MAX_CONFLICTS);
    try {
        localStorage.setItem(SYNC_CONFLICTS_KEY, JSON.stringify(next));
    } catch (e) {
        console.warn('Could not save the sync conflict record:', e);
    }
}

/**
 * What to tell the coach. `kept` is the server's word: 'incoming' means this
 * device's copy was kept.
 *
 * Plain text, and it carries the team and opponent names as typed. The toast
 * helper shows it as text; escape it before handing it to anything that
 * writes HTML. The same goes for the names kept by recordSyncConflict.
 * @param {{kept: string, team?: string, opponent?: string}} detail
 * @returns {string}
 */
export function conflictMessage({ kept, team, opponent } = {}) {
    // Not otherDeviceMessage below: that one is for play taken with nothing
    // set aside; this one is for a copy that lost and was backed up.
    const which = team && opponent ? `${team} vs ${opponent}` : 'This game';
    if (kept === 'incoming') {
        return `${which} was also recorded on another device. This device's version has the `
            + 'most recent play, so it was kept; the other was saved as a backup.';
    }
    return `${which} was recorded more recently on another device, so that version was kept `
        + "and is shown here now. This device's version was saved as a backup.";
}

/**
 * What to tell a coach whose screen just took play recorded on another
 * device, with nothing of this device's set aside (no conflict): the game
 * moved under them, and this is why. Shown whatever tab is open.
 * @param {{scoreChanged?: boolean, us?: number, them?: number}} detail - the
 *     score is named only when it changed and both sides are numbers
 * @returns {string}
 */
export function otherDeviceMessage({ scoreChanged, us, them } = {}) {
    const lead = 'This game was updated on another device.';
    if (scoreChanged && Number.isFinite(us) && Number.isFinite(them)) {
        return `${lead} The score is now ${us}\u2013${them}.`;
    }
    return `${lead} This screen now shows the latest play.`;
}
