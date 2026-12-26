/*
 * Which other copies of this account this copy of the app has already warned
 * about ("this account also has this game open on another device or tab").
 *
 * The ping names the account's other live copies in the game by opaque token
 * (`otherInstances`, breakside_server/storage/controller_storage.py). The
 * warning is for a copy, not for a moment: a copy that drops off for a few
 * seconds (a tab in the background, a phone in a dead zone) and comes back is
 * the same copy, and warning again each time it returned nagged. So a token is
 * announced once and remembered.
 *
 * sessionStorage, like this copy's own instance id
 * (game/controllerState.js getInstanceId): it survives a reload, dies with
 * the tab, and is never shared between tabs. The tokens are opaque hashes,
 * not user data.
 */

export const ANNOUNCED_COPIES_KEY = 'breakside:announcedCopies';
const MAX_REMEMBERED = 50;

// The fallback when sessionStorage is unavailable (private mode): remembered
// for this page load only.
let inMemory = [];

function load() {
    try {
        const list = JSON.parse(sessionStorage.getItem(ANNOUNCED_COPIES_KEY) || '[]');
        return Array.isArray(list) ? list.filter(t => typeof t === 'string') : [];
    } catch {
        return inMemory;
    }
}

function save(list) {
    inMemory = list;
    try {
        sessionStorage.setItem(ANNOUNCED_COPIES_KEY, JSON.stringify(list));
    } catch {
        // Kept in memory above.
    }
}

/**
 * The copies in `reported` that have not been announced yet. Pure.
 * @param {unknown} reported - the ping's `otherInstances`
 * @param {string[]} announced - tokens already announced
 * @returns {string[]}
 */
export function unannouncedCopies(reported, announced) {
    if (!Array.isArray(reported)) return [];
    const seen = new Set(announced || []);
    const fresh = [];
    for (const token of reported) {
        if (typeof token !== 'string' || !token || seen.has(token)) continue;
        seen.add(token);
        fresh.push(token);
    }
    return fresh;
}

/**
 * Whether the ping names a copy this one has not warned about, remembering
 * every copy it names so each is warned about once.
 * @param {unknown} reported - the ping's `otherInstances`
 * @returns {boolean}
 */
export function announceNewCopies(reported) {
    const announced = load();
    const fresh = unannouncedCopies(reported, announced);
    if (fresh.length === 0) return false;
    save([...announced, ...fresh].slice(-MAX_REMEMBERED));
    return true;
}
