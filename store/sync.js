/*
 * Client-Side Synchronization Module
 * Handles syncing Players, Teams, and Games to the JSON backend server
 * 
 * Phase 3 update: Full offline support with entity-typed sync queue
 * - Players, Teams, and Games are all synced as separate entities
 * - Sync queue processes in dependency order: players → teams → games
 * - Entities created offline are marked with _localOnly: true
 */

import { BREAKSIDE_AUTH } from '../auth/config.js';
import { Role, Gender, Team, generatePlayerId, generateTeamId } from './models.js';
import {
    teams, serializeGame, saveAllTeamsData, deserializePlayer,
    deserializePointsFromServer, deserializeGame, serializeTournamentEvent,
    currentTeam, currentEvent,
} from './storage.js';
import { currentGame } from '../utils/helpers.js';
// Import cycle with controllerState.js (it imports authFetch/API_BASE_URL from
// here) — safe: both sides export hoisted function declarations used only at
// call time, and neither top level calls into the other at eval time.
import { showControllerToast } from '../game/controllerState.js';
import { mergePendingNextLine } from './pendingLineLogic.js';
import { newerSquadDefinition, applySquadDefinition, squadDefinition } from './scrimmage.js';
import { makeAuthFetch } from './authFetchLogic.js';
import { syncAnswer, makeQueuePause, saidByServer } from './syncQueuePolicy.js';
import {
    noteChange, mergeTeam, mergeLines, samePersonHere, replaceIdOnTeam, replaceIdOnEvent, replaceIdInGame,
} from './teamMerge.js';
import { log } from '../utils/logger.js';
import { resolveApiOverride } from '../utils/apiOrigin.js';
import { newIdTable, toIdTable } from '../utils/idTable.js';
import { normalizeStamp, stampSaysChanged } from '../utils/changeStamp.js';
import {
    purgePlayerFromQueue, purgeTeamFromQueue, dropFromEntityMap, purgeDeadLetter,
} from './erasureCleanup.js';
import { recordSyncConflict, conflictMessage } from './syncConflicts.js';
import { playMark } from './playMark.js';

// =============================================================================
// Configuration
// =============================================================================

// The API base can be overridden for development with ?api=<url>, which is
// saved (localStorage `breakside_api_url`) until ?api=reset. This base is
// where authFetch sends every request, token attached, so the override is
// never used as typed: utils/apiOrigin.js decides whether a value is honoured
// on this page and reduces it to an origin. The saved value goes through the
// same rules on every load, so one saved by an older version is reduced to
// its origin, or dropped, here.
const API_OVERRIDE_KEY = 'breakside_api_url';

function getApiBaseUrl() {
    const params = new URLSearchParams(window.location.search);
    const apiParam = params.get('api');
    const saved = localStorage.getItem(API_OVERRIDE_KEY);

    const override = resolveApiOverride({
        param: apiParam,
        saved,
        pageHostname: window.location.hostname,
    });

    if (override.save !== saved) {
        if (override.save) localStorage.setItem(API_OVERRIDE_KEY, override.save);
        else localStorage.removeItem(API_OVERRIDE_KEY);
    }
    // console.warn rather than log(), so it shows without the ?debug=1 opt-in.
    override.refused.forEach((value) => {
        console.warn(`[sync] API override not honoured on this page: ${value}`);
    });

    if (apiParam) {
        log(override.origin ? `API override in force: ${override.origin}` : 'No API override in force');
        // Take the parameter out of the address bar.
        params.delete('api');
        const clean = params.toString();
        const newUrl = window.location.pathname + (clean ? '?' + clean : '') + window.location.hash;
        window.history.replaceState({}, '', newUrl);
    }

    if (override.origin) return override.origin;

    // Check if config is available (auth/config.js)
    if (BREAKSIDE_AUTH?.API_BASE_URL) {
        // In production, use the configured API URL
        if (window.location.hostname !== 'localhost' &&
            window.location.hostname !== '127.0.0.1') {
            return BREAKSIDE_AUTH.API_BASE_URL;
        }
    }
    
    // Production: use api.breakside.pro (primary domain)
    if (window.location.hostname === 'luebke.us' || 
        window.location.hostname === 'breakside.us' ||
        window.location.hostname === 'breakside.pro' ||
        window.location.hostname.endsWith('.breakside.us') ||
        window.location.hostname.endsWith('.breakside.pro')) {
        return 'https://api.breakside.pro';
    }
    
    // Default for local development
    return 'http://localhost:8000';
}

const API_BASE_URL = getApiBaseUrl();
log(`📡 Sync API URL: ${API_BASE_URL}`);

// The fetch/auth/retry mechanics live in store/authFetchLogic.js (pure,
// unit-tested). The deps below are all late-bound: window.breakside.auth is
// the documented upward-call surface into the auth layer, read at request
// time, so eval order doesn't matter. In test mode getAccessToken() yields
// null (no supabaseClient) and forceRefreshSession() refuses to run, so
// test-mode requests go out exactly as before — no bearer, no retry.
const authFetchCore = makeAuthFetch({
    fetchFn: (url, init) => fetch(url, init),
    getToken: async () => {
        try {
            return (await window.breakside?.auth?.getAccessToken?.()) ?? null;
        } catch (e) {
            // Auth not available, continue without
            log('Auth not available for request');
            return null;
        }
    },
    forceRefreshToken: async () => {
        const session = await window.breakside?.auth?.forceRefreshSession?.();
        return session?.access_token || null;
    },
    // Test-mode identity: getAuthHeaders() returns {X-Test-User-Id} when a
    // fake session is active (localhost only; prod servers reject the header
    // when auth is on). Without forwarding it, every test-mode request is
    // anonymous and an auth-disabled dev backend attributes it to its DEFAULT
    // test user — so ?testUserId=<other> pages silently acted as the wrong
    // user in multi-coach testing (G11.1 follow-up). Bearer auth is handled
    // by getToken above; only the test header passes through here.
    getExtraHeaders: async () => {
        try {
            const h = (await window.breakside?.auth?.getAuthHeaders?.()) || {};
            return h['X-Test-User-Id'] ? { 'X-Test-User-Id': h['X-Test-User-Id'] } : {};
        } catch (e) {
            return {};
        }
    },
    warn: (...args) => console.warn(...args),
});

/**
 * Bucket a request URL for the power log. Coarse on purpose — per-endpoint
 * counts make the report unreadable, and the question it answers is "which
 * subsystem is doing the chattering", not "which route".
 * @param {string} url
 * @returns {string}
 */
function classifyRequest(url) {
    const path = String(url || '');
    // The role keepalive lives under /api/games/{id}/ping but is controller
    // traffic, not game traffic. Classifying it as 'games' hid the in-game
    // full-game poll inside a bucket three times its size, which is exactly
    // the number this log exists to make visible.
    if (path.includes('/controller') || path.endsWith('/ping')) return 'controller';
    // Change-stamp polls are ~30 bytes against a game payload's ~6 KB, so
    // lumping them in with 'games' would read as "we still poll constantly"
    // when the expensive part is what went away.
    if (path.endsWith('/poll')) return 'gamePoll';
    // Pushing our own writes is not polling, and counting it as 'games' makes
    // the one number this log exists for unreadable: a coach recording a point
    // generates syncs either way, so a healthy idle game and a broken change
    // gate look identical. Separate, so 'games' means "we pulled the whole
    // game" and nothing else.
    if (path.endsWith('/sync')) return 'gameSync';
    if (path.includes('/games')) return 'games';
    if (path.includes('/teams')) return 'teams';
    if (path.includes('/players') || path.includes('/memberships')) return 'roster';
    if (path.includes('/narration')) return 'narration';
    return 'other';
}

/**
 * Make an authenticated fetch request if auth is available.
 * Falls back to regular fetch if not authenticated.
 * On a 401 with a bearer attached, forces one session refresh and retries the
 * request once (concurrent 401s share a single refresh) — the pre-C8 401-retry
 * variant's semantics, restored here by G4; see store/authFetchLogic.js.
 * @param {string} url - Request URL
 * @param {object} options - Fetch options
 * @returns {Promise<Response>}
 */
async function authFetch(url, options = {}) {
    // Single chokepoint for authenticated API traffic, so it's the honest
    // place to count requests for the power log.
    window.powerLog?.countRequest?.(classifyRequest(url));

    const response = await authFetchCore(url, options);

    // Self-heal a stale offline flag. isOnline can be set false by a single
    // transient fetch failure in the sync queue (or a missed browser 'online'
    // event, e.g. a frozen mobile PWA), and the 'online' event is the only
    // other thing that resets it — if the browser never saw the network drop,
    // the app stays stuck "Offline" (pill, pending queue, empty game lists)
    // even while non-gated calls like controller pings succeed. Any completed
    // round-trip here proves connectivity, whatever the HTTP status.
    if (!isOnline) {
        isOnline = true;
        log('🌐 Connectivity restored (successful request cleared stale offline flag)');
        processSyncQueue();
    }

    return response;
}

// Storage keys
const SYNC_QUEUE_KEY = 'breakside_sync_queue';
const LOCAL_PLAYERS_KEY = 'breakside_local_players';
const LOCAL_TEAMS_KEY = 'breakside_local_teams';
const LOCAL_GAMES_KEY = 'breakside_local_games';
// Quarantined queue items — see quarantineSyncItem(). Each entry is a whole
// team/player/game payload, so this is user data and is cleared alongside the
// rest of it on sign-out (auth/auth.js LOCAL_DATA_KEYS).
const DEAD_LETTER_KEY = 'syncDeadLetter';

// =============================================================================
// State
// =============================================================================

let isOnline = navigator.onLine;
let isSyncing = false;
let syncQueue = loadSyncQueue();
// When this device last learned that a change to an entity was stored, by type
// and id, on the performance.now() clock (answerMayPredateChange).
const lastStoredAt = new Map();
// Players taken off a team on this device, as `{teamId}:{playerId}`
// (notePlayerTakenOff).
const takenOffHere = new Set();
// Teams erased on this device, by id. An answer that lists one is from before.
const teamsErasedHere = new Set();
// The change stamp each stored team had when this device last looked at it
// during a game, by team id (followStoredTeam).
const teamStampsSeen = new Map();

// An upload that waits outlives the page, and so does the note of what it is
// to bring (store/teamMerge.js). One that an older version of the app has
// queued has no such note: anything may have been changed.
for (const item of syncQueue) {
    if (item?.type !== 'team' || !item.data) continue;
    item.changes = noteChange(item.changes ?? { fields: Object.keys(item.data) });
    item.changes.removed.playerIds.forEach(playerId => notePlayerTakenOff(item.id, playerId));
}

// The queue sends nothing before this moment, on the performance.now() clock.
// Set when a server asks for a wait (holdSyncQueueAsAsked); 0, or in the
// past, the rest of the time.
let syncNotBefore = 0;
// The one timer for the queue's next pass (scheduleSyncPass).
let syncPassTimer = null;
// The run of answers that asked for a wait, and how long each one holds the
// queue off (store/syncQueuePolicy.js).
const queuePause = makeQueuePause();

// Local entity caches (for offline-created entities)
let localPlayers = loadLocalPlayers();
let localTeams = loadLocalTeams();
let localGames = loadLocalGames();

// =============================================================================
// Connectivity Listeners
// =============================================================================

window.addEventListener('online', () => {
    isOnline = true;
    log('🌐 App is online, processing sync queue...');
    processSyncQueue();
});

window.addEventListener('offline', () => {
    isOnline = false;
    log('📴 App is offline, queuing changes...');
});

// =============================================================================
// Sync Queue Management
// =============================================================================

/**
 * Load sync queue from local storage
 * Queue items have structure: { type, action, id, data, timestamp, retryCount },
 * and a team's has `changes` (store/teamMerge.js).
 */
function loadSyncQueue() {
    try {
        const stored = JSON.parse(localStorage.getItem(SYNC_QUEUE_KEY));
        return Array.isArray(stored) ? stored : [];
    } catch (e) {
        console.error('Failed to load sync queue:', e);
        return [];
    }
}

/**
 * Save sync queue to local storage
 */
function saveSyncQueue() {
    localStorage.setItem(SYNC_QUEUE_KEY, JSON.stringify(syncQueue));
}

/**
 * Add an item to the sync queue
 * @param {string} type - Entity type: 'player', 'team', or 'game'
 * @param {string} action - Action: 'create', 'update', or 'delete'
 * @param {string} id - Entity ID
 * @param {object} data - Entity data
 * @param {object} [changes] - for a team: what was changed on it (store/teamMerge.js)
 */
function addToSyncQueue(type, action, id, data, changes) {
    // Remove any existing pending sync for this entity
    syncQueue = syncQueue.filter(item => !(item.type === type && item.id === id));
    
    // Add new item
    syncQueue.push({
        type: type,
        action: action,
        id: id,
        data: data,
        timestamp: Date.now(),
        retryCount: 0,
        ...(changes ? { changes } : {})
    });
    
    saveSyncQueue();
    log(`📝 Queued ${action} for ${type} ${id}`);
}

/**
 * Get pending sync count by type
 */
function getPendingSyncCount() {
    const counts = { player: 0, team: 0, event: 0, game: 0, squad: 0 };
    syncQueue.forEach(item => {
        if (counts[item.type] !== undefined) {
            counts[item.type]++;
        }
    });
    return counts;
}

/**
 * Check if an entity has pending sync
 */
function hasPendingSync(type, id) {
    return syncQueue.some(item => item.type === type && item.id === id);
}

/** Note that a change to an entity made on this device is stored by now. */
function noteStored(type, id) {
    lastStoredAt.set(`${type}:${id}`, performance.now());
}

/** Whether that was noted at `time` (performance.now()) or later. */
function wasStoredSince(type, id, time) {
    return (lastStoredAt.get(`${type}:${id}`) ?? -Infinity) >= time;
}

/**
 * Whether the server's answer to a question asked at `askedAt`
 * (performance.now()) can be from before a change to the entity made on this
 * device. It can, unless this device knew by then that the change was stored:
 * the change may be waiting still, or its upload and the question crossed. The
 * `updatedAt` in the answer does not tell. Adding a player to a team or taking
 * one off leaves the one on this device at its old value, and so does every
 * upload (syncTeamToCloud). And the server writes its times without a time
 * zone, which are read as local ones here: to a device west of the server,
 * they look hours newer than they are.
 */
function answerMayPredateChange(type, id, askedAt) {
    return hasPendingSync(type, id) || wasStoredSince(type, id, askedAt);
}

/**
 * See to it that the next check for updates finds some. A check notes the
 * server's state as seen before the refresh has asked for it (checkForUpdates):
 * what the refresh then leaves out, or does not get, would not be asked for
 * again until something else changed.
 */
function askAgain() {
    lastSyncCheck.latestUpdate = null;
}

/**
 * Leave out a part of an answer that can be from before a change made here.
 * What another coach changed can be in it, too.
 */
function passOver(what) {
    log(`⏭️ Passing over ${what}: the answer can be from before a change made here`);
    askAgain();
}

/**
 * Note that a player was taken off a team on this device. An answer from
 * before that still lists them, and without this note neither a refresh
 * (syncUserTeams) nor an upload of the team (withStoredTeam) could tell them
 * from a player another coach has just added.
 */
function notePlayerTakenOff(teamId, playerId) {
    takenOffHere.add(`${teamId}:${playerId}`);
}

function wasTakenOffHere(teamId, playerId) {
    return takenOffHere.has(`${teamId}:${playerId}`);
}

// After this many failed attempts a queue item is assumed to be permanently
// broken (e.g. a server 4xx from a malformed payload) and is quarantined so it
// can't loop forever every 5s.
const MAX_SYNC_RETRIES = 5;

// Poison-pill guard: an "offline"-classified failure that happens while
// connectivity is demonstrably fine (isOnline was just true — other requests
// are succeeding) isn't really connectivity. One real-world cause: an
// unhandled server 500 comes back without CORS headers, so the browser blocks
// it and fetch rejects with a TypeError, indistinguishable from a network
// drop. Such failures retry forever without this cap. Genuine sideline
// dead-zones are safe from it: there nothing succeeds, isOnline stays false,
// the queue is gated, and this counter can't accumulate.
const MAX_ONLINE_TYPEERROR_RETRIES = 10;

/**
 * Decide whether a sync failure is a connectivity problem (pause and retry)
 * versus a hard server error (count against the retry cap).
 *
 * fetch() rejects with a TypeError on every kind of network failure, but the
 * message differs per browser ("Failed to fetch" Chrome, "Load failed" Safari,
 * "NetworkError when attempting to fetch resource" Firefox), so match on the
 * error type and the onLine flag rather than one Chrome-specific string.
 * HTTP 4xx/5xx don't reject fetch — syncQueueItem throws a plain Error for
 * those — so they correctly fall through as hard errors.
 */
function isOfflineError(error) {
    return !navigator.onLine || error instanceof TypeError;
}

/**
 * Remove a permanently-failing item from the live queue, stash it in a bounded
 * dead-letter list for inspection, and surface it to the user.
 */
function quarantineSyncItem(item) {
    try {
        const deadLetter = JSON.parse(localStorage.getItem(DEAD_LETTER_KEY) || '[]');
        deadLetter.push({ ...item, quarantinedAt: new Date().toISOString() });
        // Bound the dead-letter list so it can't grow without limit.
        while (deadLetter.length > 50) deadLetter.shift();
        localStorage.setItem(DEAD_LETTER_KEY, JSON.stringify(deadLetter));
    } catch (e) {
        console.error('Failed to persist quarantined sync item:', e);
    }

    console.error(
        `🚫 Quarantined sync item after ${item.retryCount} failed attempts:`,
        item.type, item.id, '-', item.lastError
    );

    if (typeof showControllerToast === 'function') {
        showControllerToast(
            `Couldn't sync a ${item.type} change after several tries — it's been set aside. Your other data is unaffected.`,
            'error',
            6000
        );
    }
}

/**
 * Set the queue's next pass. There is one timer: setting it again moves it.
 * @param {number} ms - from now
 */
function scheduleSyncPass(ms) {
    clearTimeout(syncPassTimer);
    syncPassTimer = setTimeout(() => {
        syncPassTimer = null;
        processSyncQueue();
    }, Math.max(0, ms));
}

/**
 * What an answer asked of the queue, for holdSyncQueueAsAsked: its status,
 * its Retry-After header as the page can read it (null from another origin
 * unless the answer exposes the header), and the sentence that came with it.
 * @param {Response} response
 * @returns {Promise<{status: number, retryAfter: string|null, said: string}>}
 */
async function whatWasAsked(response) {
    let said = '';
    try {
        said = saidByServer(await response.text());
    } catch {
        // The sentence is for the coach to read. The wait does not depend on it.
    }
    return { status: response.status, retryAfter: response.headers.get('Retry-After'), said };
}

/**
 * A server answered a change with something that is not about the change
 * (store/syncQueuePolicy.js): a request to wait (429, 502, 503 or 504), or a
 * request for a sign-in (401). Hold the queue off for as long as the answer
 * asks: its Retry-After header, or without one a pause that doubles with each
 * such answer in a row. A wait already in force is not cut short.
 *
 * The change's queued item keeps its place and its tries. What happened is
 * noted on it for the pending-sync dialog (teams/syncStatusUI.js), which
 * shows `lastError` and counts only `retryCount` as failed attempts: the
 * status, what the queue takes it to ask, how long until the next pass, and
 * the server's own sentence if it gave one. Nothing else is shown to the
 * coach, however long the run of such answers.
 *
 * @param {{status: number, retryAfter?: string|null, said?: string}} asked -
 *     the answer (whatWasAsked, or the error syncQueueItem throws for it)
 * @param {string} type - the queued item's entity type
 * @param {string} id - the queued item's entity id
 */
function holdSyncQueueAsAsked(asked, type, id) {
    const pause = queuePause.next(asked.retryAfter);
    syncNotBefore = Math.max(syncNotBefore, performance.now() + pause);
    // Until the next pass: this answer's pause, or what is left of a longer
    // one that was already in force.
    const seconds = Math.round((syncNotBefore - performance.now()) / 1000);

    const asks = syncAnswer(asked.status) === 'sign-in' ? 'asks for a sign-in' : 'asks to wait';
    const queueItem = syncQueue.find(q => q.type === type && q.id === id);
    if (queueItem) {
        queueItem.lastError = `Server returned ${asked.status} and ${asks}; next try in ${seconds} s`
            + (asked.said ? `. The server said: ${asked.said}` : '');
        queueItem.lastAttemptAt = Date.now();
        saveSyncQueue();
    }
    log(`⏳ Server returned ${asked.status} and ${asks}: the sync queue holds off for ${seconds} s`);
}

/**
 * Whether this page sends what the queue holds. It does for someone who is
 * signed in on it. With no session there is no one to send the changes as, so
 * they stay where they are, untried, until there is; and a share link's guest
 * view (teams/shareGuest.js marks the body) never sends them: the queue is
 * the device's, and that page is a spectator's.
 *
 * The session is asked for the way the rest of this module asks: the auth
 * module is a layer up, reached through window.breakside.auth at call time.
 * @returns {boolean}
 */
function queueMaySend() {
    if (document.body?.classList.contains('share-guest')) return false;
    return !!window.breakside?.auth?.isAuthenticated?.();
}

// What the auth module reports when a session is in place that was not a
// moment ago: a sign-in (by password, or by a reset link), or a token renewed
// for a session that had run out, as one does on a device that was off line.
const SESSION_IS_BACK = new Set(['SIGNED_IN', 'TOKEN_REFRESHED', 'PASSWORD_RECOVERY']);
let watchingForSession = false;

/**
 * Give the queue a pass whenever a session comes back, so that what it held
 * for lack of one goes by itself. The pass looks again at everything that
 * can hold the queue, a wait a server asked for included.
 *
 * Subscribes once, to the auth module's own hook. That module is evaluated
 * after this one (it imports from here), so the subscription cannot be made
 * as this file runs: it is made when the page's modules have all run, or at
 * the first pass asked for, whichever finds the hook first.
 */
function watchForSession() {
    if (watchingForSession) return;
    const auth = window.breakside?.auth;
    if (typeof auth?.onAuthStateChange !== 'function') return;
    watchingForSession = true;
    auth.onAuthStateChange((event) => {
        if (SESSION_IS_BACK.has(event)) processSyncQueue();
    });
}

// Module scripts run before DOMContentLoaded, the auth module among them.
document.addEventListener('DOMContentLoaded', watchForSession, { once: true });

/**
 * Process the sync queue in dependency order: players → teams → games
 *
 * Anything may call this at any time (a new item, the `online` event, a
 * refresh, a session coming back, the queue's own timer). A call while a pass
 * is running, with no one signed in, or before a wait a server asked for is
 * over, returns without sending anything.
 */
async function processSyncQueue() {
    watchForSession();
    if (isSyncing || syncQueue.length === 0 || !isOnline) return;

    // No one is signed in on this page, or it is a share link's guest view:
    // the queue is not this page's to send.
    if (!queueMaySend()) return;

    // A server asked for a wait and it is not over. Whoever is asking, nothing
    // is sent (a new item waits with the rest); the pass comes when it is.
    const stillToWait = syncNotBefore - performance.now();
    if (stillToWait > 0) {
        scheduleSyncPass(stillToWait);
        return;
    }

    isSyncing = true;
    // This is the pass a pending timer was set for.
    clearTimeout(syncPassTimer);
    syncPassTimer = null;
    log(`🔄 Processing ${syncQueue.length} items in sync queue...`);
    
    // Sort queue by type (players first, then teams, then events, then games)
    const typeOrder = { player: 0, team: 1, event: 2, game: 3 };
    const sortedQueue = [...syncQueue].sort((a, b) => {
        return (typeOrder[a.type] || 3) - (typeOrder[b.type] || 3);
    });
    
    // Whether an item was left in the queue by a failure (it waits before the
    // retry), as opposed to items queued while this pass ran (they go at once).
    let failed = false;

    for (const item of sortedQueue) {
        // Replaced while an earlier item was in flight (a newer save of the
        // same entity): the newer snapshot is in the queue and goes on the
        // next pass. Sending this stale one would only be overwritten.
        if (!syncQueue.includes(item)) continue;

        try {
            let toSend = item;
            if (item.type === 'team' && item.action === 'update') {
                toSend = await withStoredTeam(item);
                if (!toSend) continue;
            }
            await syncQueueItem(toSend);

            // The server is storing changes: the next answer that asks for a
            // wait is the first of its run.
            queuePause.reset();

            // Remove THIS item on success, not every item for the entity. A
            // save made while it was in flight replaced it in the queue with
            // a newer snapshot (addToSyncQueue), and removing by type and id
            // dropped that one unsent: on a slow uplink the last thing
            // recorded could sit on the phone until something else was saved.
            const superseded = syncQueue.some(qItem =>
                qItem !== item && qItem.type === item.type && qItem.id === item.id);
            syncQueue = syncQueue.filter(qItem => qItem !== item);
            noteStored(item.type, item.id);
            saveSyncQueue();

            // Clear _localOnly flag from local storage (and the pending
            // cache), unless a newer snapshot of the entity is still waiting.
            if (!superseded) clearLocalOnlyFlag(item.type, item.id);

        } catch (error) {
            // The server, or the proxy in front of it, answered with a request
            // to wait: a server that asks a client to slow down, or one that
            // is restarting. Or it asked for a sign-in: the session this page
            // has is not one it accepts, as when it ran out while the device
            // was off line and has not been renewed yet. Neither is the
            // item's fault, or the network's: the item keeps its tries and
            // the app stays online. Stop here (the next item would meet the
            // same answer) and hold the queue off for as long as the answer
            // asks. After a request for a sign-in the next pass sends only if
            // someone is still signed in, and a session that comes back asks
            // for a pass itself (watchForSession).
            const answer = typeof error.status === 'number' ? syncAnswer(error.status) : null;
            if (answer === 'wait' || answer === 'sign-in') {
                holdSyncQueueAsAsked(error, item.type, item.id);
                break;
            }

            console.error(`❌ Failed to sync ${item.type} ${item.id}:`, error);

            // The stored team could not be read in time (askAboutTeam). The
            // change waits for the next pass and keeps its tries: sent
            // without that answer, it could take off whoever another coach
            // has added. What is behind it goes on, above all the game.
            if (error.noAnswer) {
                item.lastError = error.message;
                item.lastAttemptAt = Date.now();
                saveSyncQueue();
                failed = true;
                continue;
            }

            // A connectivity failure isn't the item's fault — stop processing
            // and let the online listener / retry timer pick it back up. Don't
            // count it against the normal retry cap, but DO record what
            // happened so the pending-sync dialog can show why an item is
            // stuck, and DO count it against the poison-pill cap: this attempt
            // started with isOnline true (processSyncQueue is gated on it), so
            // if connectivity keeps healing and this one item keeps failing,
            // the item — not the network — is the problem (see
            // MAX_ONLINE_TYPEERROR_RETRIES).
            if (isOfflineError(error)) {
                const queueItem = syncQueue.find(q => q.type === item.type && q.id === item.id);
                if (queueItem) {
                    queueItem.lastError = `${error.message} (classified offline; navigator.onLine=${navigator.onLine})`;
                    queueItem.lastAttemptAt = Date.now();
                    queueItem.onlineTypeErrorCount = (queueItem.onlineTypeErrorCount || 0) + 1;

                    if (queueItem.onlineTypeErrorCount >= MAX_ONLINE_TYPEERROR_RETRIES) {
                        syncQueue = syncQueue.filter(q =>
                            !(q.type === item.type && q.id === item.id)
                        );
                        quarantineSyncItem(queueItem);
                        saveSyncQueue();
                        // The item was the problem; don't flip the app offline
                        // for it. Move on to the next queue item.
                        continue;
                    }

                    saveSyncQueue();
                }
                isOnline = false;
                break;
            }

            // Hard error (e.g. server 4xx from a malformed payload). Count the
            // retry; once it hits the cap, quarantine the item so it can't
            // block the queue and loop forever.
            const queueItem = syncQueue.find(q => q.type === item.type && q.id === item.id);
            if (queueItem) {
                queueItem.retryCount = (queueItem.retryCount || 0) + 1;
                queueItem.lastError = error.message;

                if (queueItem.retryCount >= MAX_SYNC_RETRIES) {
                    syncQueue = syncQueue.filter(q =>
                        !(q.type === item.type && q.id === item.id)
                    );
                    quarantineSyncItem(queueItem);
                } else {
                    failed = true;
                }
                saveSyncQueue();
            }
        }
    }
    
    isSyncing = false;

    // What is left: an item that failed is retried after a delay; anything
    // queued while this pass was running has not been tried yet and goes now.
    // Neither comes before a wait a server asked for is over.
    if (syncQueue.length > 0 && isOnline) {
        scheduleSyncPass(Math.max(failed ? 5000 : 0, syncNotBefore - performance.now()));
    }
}

/**
 * The error for an answer that is a refusal, with what processSyncQueue has
 * to know of it: not every answer is about the item (store/syncQueuePolicy.js).
 * @param {Response} response
 * @returns {Promise<Error>}
 */
async function refusal(response) {
    const errorText = await response.text();
    const error = new Error(`Server returned ${response.status}: ${errorText}`);
    error.status = response.status;
    error.retryAfter = response.headers.get('Retry-After');
    error.said = saidByServer(errorText);
    return error;
}

/**
 * Sync a single queue item to the server
 */
async function syncQueueItem(item) {
    const { type, action, id, data } = item;
    
    // Strip _localOnly flag before sending to server (it's client-side only),
    // and a game's basePlay, which travels as a header (see below).
    let cleanData = data;
    let basePlay = null;
    if (data && typeof data === 'object') {
        cleanData = { ...data };
        delete cleanData._localOnly;
        basePlay = cleanData.basePlay || null;
        delete cleanData.basePlay;
    }
    
    let url, method, body, headers;
    
    switch (type) {
        case 'player':
            if (action === 'create' || action === 'update') {
                url = `${API_BASE_URL}/api/players`;
                method = 'POST';  // POST handles both create and update via ID
                body = JSON.stringify(cleanData);
            } else if (action === 'delete') {
                url = `${API_BASE_URL}/api/players/${id}`;
                method = 'DELETE';
            }
            break;
            
        case 'team':
            if (action === 'create' || action === 'update') {
                url = `${API_BASE_URL}/api/teams`;
                method = 'POST';  // POST handles both create and update via ID
                body = JSON.stringify(cleanData);
            } else if (action === 'delete') {
                url = `${API_BASE_URL}/api/teams/${id}`;
                method = 'DELETE';
            }
            break;
            
        case 'event':
            if (action === 'create') {
                url = `${API_BASE_URL}/api/events`;
                method = 'POST';
                body = JSON.stringify(cleanData);
            } else if (action === 'update') {
                url = `${API_BASE_URL}/api/events/${id}`;
                method = 'PUT';
                body = JSON.stringify(cleanData);
            } else if (action === 'delete') {
                url = `${API_BASE_URL}/api/events/${id}`;
                method = 'DELETE';
            }
            break;

        case 'game':
            if (action === 'create' || action === 'update' || action === 'sync') {
                url = `${API_BASE_URL}/api/games/${id}/sync`;
                method = 'POST';
                body = JSON.stringify(cleanData);
                // The server state this copy grew from: lets the server tell
                // a continuation from a diverged copy (ARCHITECTURE.md
                // § Diverged game copies). None: last write wins, as before.
                if (basePlay) headers = { 'X-Base-Play': basePlay };
            } else if (action === 'delete') {
                url = `${API_BASE_URL}/api/games/${id}`;
                method = 'DELETE';
            }
            break;

        case 'squad':
            // A squad edit on one half of an intrasquad scrimmage: a metadata
            // PATCH, never a full sync (see patchScrimmageGame). Its own type
            // so it never displaces a queued full sync of the same game.
            url = `${API_BASE_URL}/api/games/${id}/scrimmage`;
            method = 'PATCH';
            body = JSON.stringify(cleanData);
            break;

        case 'end':
            // A game ended from the team card (End Scrimmage): the same
            // metadata-PATCH shape as 'squad', for the same reason (see
            // endGameOnCloud).
            url = `${API_BASE_URL}/api/games/${id}/end`;
            method = 'PATCH';
            body = JSON.stringify(cleanData);
            break;

        default:
            throw new Error(`Unknown entity type: ${type}`);
    }
    
    log(`📤 Syncing ${type} ${id} (${action})...`);
    
    const response = await authFetch(url, {
        method: method,
        body: body,
        ...(headers ? { headers } : {}),
    });
    
    if (!response.ok) throw await refusal(response);

    const result = await response.json();
    log(`✅ Synced ${type} ${id}:`, result);

    if (type === 'game' && method === 'POST' && result) {
        await afterGameSync(id, cleanData, result);
    }
    
    return result;
}

// =============================================================================
// Play this device holds, and play recorded elsewhere
// (ARCHITECTURE.md § Diverged game copies)
// =============================================================================

/**
 * Moves whenever a copy's base does: a sync of this device's play was stored,
 * or the server's play was taken. A pull that was in flight across such a
 * move may show the server as it was before it, so it is never used to
 * replace a recorder's play (takeOtherDevicePlay, refreshGameStateFromCloud).
 */
let baseEpoch = 0;

/**
 * The play last taken from the server: {gameId, mark}. While a copy's base
 * mark still equals it, this device has recorded nothing since, so the next
 * play taken continues the same run from the other device (not `first`).
 */
let lastTakenPlay = null;

/** The mark of the play a Game holds now (store/playMark.js); null if unreadable. */
function markOfGame(game) {
    try {
        return playMark(serializeGame(game).points);
    } catch (error) {
        console.warn('Could not mark the play of a game:', error);
        return null;
    }
}

/**
 * Whether this device holds play of this game that the server has not
 * stored: a sync of the game waiting or in flight, or play that differs from
 * what its base was set from. A copy with no mark (saved by an older build,
 * or still waiting for its first sync) counts as holding some: "unknown"
 * must never read as "safe to replace".
 */
function holdsUnsyncedPlay(game) {
    if (!game) return false;
    if (hasPendingSync('game', game.id)) return true;
    if (!game.baseMark) return true;
    return markOfGame(game) !== game.baseMark;
}

/**
 * Replace the play of the game on screen with the server's: points, scores,
 * the last line used, and the base they now are (token and mark).
 * @param {object} game - the Game on screen
 * @param {object} gameData - the server's document for it
 * @param {string|null} serverPlay - its play token (X-Game-Play)
 * @returns {{scoreChanged: boolean, pointCountChanged: boolean,
 *     playChanged: boolean, first: boolean}} `playChanged`: the server held
 *     play this device had not seen. `first`: and it is the first taken since
 *     this device last recorded its own, which is when the game screen
 *     announces it; it stays quiet while the other device keeps recording.
 */
function applyServerPlay(game, gameData, serverPlay) {
    const oldScores = game.scores ? { ...game.scores } : {};
    const oldPointCount = game.points ? game.points.length : 0;
    const previousBase = game.basePlay || null;
    const continues = !!lastTakenPlay && lastTakenPlay.gameId === game.id
        && !!game.baseMark && lastTakenPlay.mark === game.baseMark;

    if (gameData.scores) {
        game.scores = gameData.scores;
    }

    // The points array (the main game data), rebuilt as class instances via
    // the shared helper from storage.js.
    let replaced = false;
    if (gameData.points && Array.isArray(gameData.points)) {
        game.points = deserializePointsFromServer(gameData.points);
        // This device's play is now the server's: so is its base.
        game.basePlay = serverPlay || null;
        game.baseMark = serverPlay ? markOfGame(game) : null;
        baseEpoch += 1;
        replaced = true;
    }
    if (gameData.lastLineUsed) {
        game.lastLineUsed = gameData.lastLineUsed;
    }

    const newScores = game.scores || {};
    const scoreChanged = newScores[Role.TEAM] !== oldScores[Role.TEAM]
        || newScores[Role.OPPONENT] !== oldScores[Role.OPPONENT];
    const pointCountChanged = (game.points ? game.points.length : 0) !== oldPointCount;
    // Without tokens to compare (an older server), what can be seen stands in.
    const playChanged = replaced && (previousBase && serverPlay
        ? serverPlay !== previousBase
        : (scoreChanged || pointCountChanged));
    const first = playChanged && !continues;
    if (playChanged) lastTakenPlay = { gameId: game.id, mark: game.baseMark };
    return { scoreChanged, pointCountChanged, playChanged, first };
}

/**
 * Tell the game screen that the play of the game on screen was replaced with
 * the server's (game/gameScreenSync.js redraws, and announces play taken
 * from another device).
 * @param {string} gameId
 * @param {'other-device'|'conflict'} source - 'other-device': play recorded
 *     elsewhere was taken and nothing of this device's was set aside;
 *     'conflict': the server kept its copy over play this device sent, and
 *     the conflict toast already says so.
 * @param {object} change - from applyServerPlay
 */
function announceGameReplaced(gameId, source, change = {}) {
    document.dispatchEvent(new CustomEvent('breakside:game-replaced', {
        detail: {
            gameId, source,
            scoreChanged: !!change.scoreChanged,
            pointCountChanged: !!change.pointCountChanged,
            first: !!change.first,
        },
    }));
}

/**
 * The recorder's pull found play on the server that this device has not
 * seen: take it, when that loses nothing.
 *
 * The Active Coach pushes play and otherwise never pulls it, which is right
 * between two coaches but leaves two copies of ONE account blind to each
 * other (both hold the role: it is keyed by user). Each then showed the
 * other's play only when it next recorded something itself, by which time
 * the two had diverged and one side's play was set aside. Taking the other
 * copy's play as it lands means the next thing recorded here builds on it.
 *
 * Only when the server's play is not this copy's base (someone else stored
 * it), this device holds nothing unsynced, and the base did not move while
 * the pull was in flight. Otherwise nothing happens here: a device with play
 * of its own sends it, and the server's rule decides.
 *
 * @param {object} game - the Game on screen
 * @param {object} gameData - the server's document, just pulled
 * @param {string|null} serverPlay - its play token (X-Game-Play)
 * @param {number} epochAtRequest - baseEpoch when the pull was sent
 * @returns {boolean} whether the play was taken
 */
function takeOtherDevicePlay(game, gameData, serverPlay, epochAtRequest) {
    if (!serverPlay || !game.basePlay || serverPlay === game.basePlay) return false;
    if (baseEpoch !== epochAtRequest || holdsUnsyncedPlay(game)) return false;
    const change = applyServerPlay(game, gameData, serverPlay);
    saveAllTeamsData({ syncCurrentGame: false });   // the copy and its base, together
    log(`📥 Took play recorded on another device for ${game.id}`);
    announceGameReplaced(game.id, 'other-device', change);
    return true;
}

/**
 * Act on what a game sync's response says about divergence
 * (breakside_server/storage/game_conflict.py):
 *
 *   play      this device's play was stored: it is the new base.
 *   kept      'server': another device's copy recorded more recently and was
 *             kept, so this device takes it over (adoptServerCopyOfGame)
 *             before anything else of this game is synced from the old copy.
 *   conflict  the losing copy held play of its own and was backed up on the
 *             server: tell the coach, and remember it.
 *
 * Never throws: the sync itself succeeded, and a failure here must not put
 * the item back in the queue.
 */
async function afterGameSync(gameId, sent, result) {
    try {
        // What was sent, not what the device holds now: the coach may have
        // recorded more while the request was in flight.
        const sentMark = sent && Array.isArray(sent.points) ? playMark(sent.points) : null;
        if (result.play) setBaseOnDevice(gameId, result.play, sentMark);
        if (result.kept === 'server') {
            await adoptServerCopyOfGame(gameId, { sentMark, conflict: !!result.conflict });
        }
        if (result.conflict) {
            const detail = {
                gameId, kept: result.conflict.kept, backup: result.conflict.backup || null,
                team: sent && sent.team, opponent: sent && sent.opponent,
            };
            recordSyncConflict(detail);
            log(`⚠️ Sync conflict on ${gameId}: kept the ${detail.kept === 'incoming' ? "device's" : "server's"} copy; backup ${detail.backup}`);
            showControllerToast(conflictMessage(detail), 'warning', 12000);
            document.dispatchEvent(new CustomEvent('breakside:sync-conflict', { detail }));
        }
    } catch (error) {
        console.error(`Handling the sync result for ${gameId} failed:`, error);
    }
}

/**
 * Replace this device's copy of a game with the server's, after the server
 * kept its own copy over one this device sent. The game on screen is
 * refreshed in place (and the screen told: `breakside:game-replaced`); a
 * saved copy elsewhere is swapped. Only then does the base move to the
 * server's play: until it has, a sync from the old copy still reads as
 * diverged, so nothing the coach records in the meantime is lost. For the
 * same reason the game on screen is left alone if the coach has recorded
 * since the copy the server judged was sent (`sentMark`): that play goes up
 * with the next sync, from the old base, and is judged in its turn.
 * @param {string} gameId
 * @param {{sentMark?: string|null, conflict?: boolean}} [options] - the mark
 *     of the play that was sent; whether the server reported a conflict
 *     (its toast then says what happened, so the screen adds nothing)
 * @returns {Promise<boolean>} whether a copy was replaced
 */
async function adoptServerCopyOfGame(gameId, { sentMark = null, conflict = false } = {}) {
    const onScreen = typeof currentGame === 'function' ? currentGame() : null;
    if (onScreen && onScreen.id === gameId) {
        const result = await refreshGameStateFromCloud(gameId, { onlyIfPlayMark: sentMark });   // sets the base
        if (!result.refreshed || result.heldBack) return false;
        saveAllTeamsData({ syncCurrentGame: false });
        announceGameReplaced(gameId, conflict ? 'conflict' : 'other-device', result);
        return true;
    }

    const isThis = g => g && (g.id === gameId || g.game_id === gameId);   // as savedGameOnDevice
    const holders = teams.filter(team => (team.games || []).some(isThis));
    if (holders.length === 0) return false;   // nothing saved here to replace
    const response = await authFetch(`${API_BASE_URL}/api/games/${gameId}`);
    if (!response.ok) return false;
    const play = response.headers.get('X-Game-Play');
    const fresh = deserializeGame(await response.json());
    fresh.id = gameId;
    fresh.basePlay = play || null;
    fresh.baseMark = play ? markOfGame(fresh) : null;
    holders.forEach(team => {
        team.games = team.games.map(g => (isThis(g) ? fresh : g));
    });
    saveAllTeamsData({ syncCurrentGame: false });   // the copy and its base, together
    log(`📥 Took over the server's copy of ${gameId}`);
    return true;
}

/**
 * This device's play of `gameId` was stored on the server as `play`: every
 * copy of the game held in memory grew from it. `mark` is the mark of the
 * play that was sent, so play recorded since reads as unsynced
 * (holdsUnsyncedPlay). Saved with the copy at the next save; until then the
 * saved copy keeps its older base, which errs toward the server checking for
 * divergence, never away from it.
 */
function setBaseOnDevice(gameId, play, mark = null) {
    teams.forEach(team => (team.games || []).forEach(g => {
        if (g && (g.id === gameId || g.game_id === gameId)) {
            g.basePlay = play;
            g.baseMark = mark;
        }
    }));
    // A newer snapshot of this game still waiting to go (saved while the one
    // just stored was in flight) was taken from the same copy afterwards: it
    // continues from what was stored, not from the base it was queued with.
    // Left on the old base it would read as diverged, and an undo made in
    // between would be judged against the play it undid.
    let requeued = false;
    syncQueue.forEach(item => {
        if (item.type === 'game' && item.id === gameId && item.data && typeof item.data === 'object') {
            item.data.basePlay = play;
            requeued = true;
        }
    });
    if (requeued) saveSyncQueue();
    if (localGames[gameId]) {
        localGames[gameId].basePlay = play;
        saveLocalGames();
    }
    baseEpoch += 1;
}

/**
 * Clear the _localOnly flag for an entity
 */
function clearLocalOnlyFlag(type, id) {
    switch (type) {
        case 'player':
            delete localPlayers[id];
            saveLocalPlayers();
            break;
        case 'team':
            delete localTeams[id];
            saveLocalTeams();
            break;
        case 'game':
            delete localGames[id];
            saveLocalGames();
            break;
    }
}

// =============================================================================
// Post-erasure cleanup
// =============================================================================
//
// Called by teams/erasure.js ONLY after the server has confirmed an erasure.
// Nothing here runs on a failed erase: a half-cleaned device whose server copy
// is intact is worse than an untouched one.
//
// The transforms live in store/erasureCleanup.js (pure, unit-tested); this is
// the part that owns the state they run against. It has to be here rather than
// in the caller because `syncQueue` and the entity caches are module-private
// in-memory values — rewriting their localStorage keys from outside would be
// undone by the next saveSyncQueue().

/**
 * Purge an erased player from this device's pending sync state.
 *
 * @param {string} playerId
 * @param {string|string[]} [playerNames] - Display names (name and nickname),
 *   matched in lines[].players alongside the ID.
 * @returns {{dropped: number, scrubbed: number, queuedGames: number,
 *            localPlayers: number, deadLetter: number, deadLetterScrubbed: number}}
 *   `deadLetter`: set-aside uploads of the player, dropped.
 *   `deadLetterScrubbed`: set-aside teams and events that listed them, cleaned.
 */
function purgeErasedPlayerFromSync(playerId, playerNames) {
    // The erase took the player off every team, and that is stored by now.
    for (const team of teams) {
        notePlayerTakenOff(team.id, playerId);
        noteStored('team', team.id);
    }

    const result = purgePlayerFromQueue(syncQueue, playerId, playerNames);
    syncQueue = result.queue;
    saveSyncQueue();

    const localRemoved = dropFromEntityMap(localPlayers, id => id === playerId);
    if (localRemoved) saveLocalPlayers();

    const deadLetter = purgeDeadLetterFor({ playerId, playerNames });

    log(`🧹 Post-erasure cleanup for player ${playerId}: ` +
        `${result.dropped} queued write(s) dropped, ${result.scrubbed} payload(s) scrubbed, ` +
        `${localRemoved} offline record(s), ${deadLetter.dropped} quarantined item(s) dropped, ` +
        `${deadLetter.scrubbed} scrubbed`);

    return {
        dropped: result.dropped,
        scrubbed: result.scrubbed,
        queuedGames: result.queuedGames,
        localPlayers: localRemoved,
        deadLetter: deadLetter.dropped,
        deadLetterScrubbed: deadLetter.scrubbed,
    };
}

/**
 * Purge an erased team and its games from this device's pending sync state.
 *
 * @param {string} teamId
 * @param {string[]} [gameIds] - Game IDs known to belong to the team.
 * @returns {{dropped: number, localTeams: number, localGames: number, deadLetter: number}}
 */
function purgeErasedTeamFromSync(teamId, gameIds = []) {
    teamsErasedHere.add(teamId);

    // Anything this device queued for the team's games counts too, even if the
    // caller could not name it — the payloads carry teamId.
    const known = new Set(gameIds || []);
    for (const [id, game] of Object.entries(localGames)) {
        if (game && game.teamId === teamId) known.add(id);
    }

    const result = purgeTeamFromQueue(syncQueue, teamId, [...known]);
    syncQueue = result.queue;
    saveSyncQueue();

    const teamsRemoved = dropFromEntityMap(localTeams, id => id === teamId);
    if (teamsRemoved) saveLocalTeams();

    const gamesRemoved = dropFromEntityMap(
        localGames, (id, game) => known.has(id) || (game && game.teamId === teamId));
    if (gamesRemoved) saveLocalGames();

    const deadLetter = purgeDeadLetterFor({ teamId, gameIds: [...known] }).dropped;

    log(`🧹 Post-erasure cleanup for team ${teamId}: ` +
        `${result.dropped} queued write(s) dropped, ${teamsRemoved} offline team(s), ` +
        `${gamesRemoved} offline game(s), ${deadLetter} quarantined item(s)`);

    return {
        dropped: result.dropped,
        localTeams: teamsRemoved,
        localGames: gamesRemoved,
        deadLetter,
    };
}

/**
 * Rewrite the dead-letter list without the erased entity: its own uploads
 * dropped, and an erased player taken out of the teams and events that stay.
 * Never throws.
 * @returns {{dropped: number, scrubbed: number}}
 */
function purgeDeadLetterFor(target) {
    try {
        const stored = JSON.parse(localStorage.getItem(DEAD_LETTER_KEY) || '[]');
        const { entries, dropped, scrubbed } = purgeDeadLetter(stored, target);
        if (dropped || scrubbed) localStorage.setItem(DEAD_LETTER_KEY, JSON.stringify(entries));
        return { dropped, scrubbed };
    } catch (e) {
        console.warn('Failed to purge quarantined items after erasure:', e);
        return { dropped: 0, scrubbed: 0 };
    }
}

// =============================================================================
// Local Storage for Offline Entities
// =============================================================================

// The three offline tables are keyed by a player, team or game id, and an id
// is whatever a document says it is. Each is a table without a prototype
// (utils/idTable.js), so `localGames[id]` finds only what was stored under
// that id, and a write through it changes only that entry.
/**
 * A team icon address for a log line: its first characters, or how it is
 * wrong. The value is whatever a team document holds, so nothing here
 * assumes a string.
 */
function iconForLog(iconUrl) {
    if (!iconUrl) return null;
    if (typeof iconUrl !== 'string') return `(not a string: ${typeof iconUrl})`;
    return `${iconUrl.substring(0, 50)}... (${iconUrl.length} chars)`;
}

function loadEntityTable(storageKey) {
    try {
        const stored = localStorage.getItem(storageKey);
        return toIdTable(stored ? JSON.parse(stored) : null);
    } catch (e) {
        return newIdTable();
    }
}

function loadLocalPlayers() {
    return loadEntityTable(LOCAL_PLAYERS_KEY);
}

function saveLocalPlayers() {
    localStorage.setItem(LOCAL_PLAYERS_KEY, JSON.stringify(localPlayers));
}

function loadLocalTeams() {
    return loadEntityTable(LOCAL_TEAMS_KEY);
}

function saveLocalTeams() {
    localStorage.setItem(LOCAL_TEAMS_KEY, JSON.stringify(localTeams));
}

function loadLocalGames() {
    return loadEntityTable(LOCAL_GAMES_KEY);
}

function saveLocalGames() {
    localStorage.setItem(LOCAL_GAMES_KEY, JSON.stringify(localGames));
}

// =============================================================================
// Player Sync Functions
// =============================================================================

/**
 * Create a player offline (works without server connection)
 * @param {object} playerData - Player data (name required, id optional)
 * @returns {object} The created player with ID
 */
function createPlayerOffline(playerData) {
    // Generate ID if not provided
    const id = playerData.id || generatePlayerId(playerData.name);
    
    const now = new Date().toISOString();
    const player = {
        id: id,
        name: playerData.name,
        nickname: playerData.nickname || '',
        gender: playerData.gender || Gender.UNKNOWN,
        number: playerData.number || null,
        position: playerData.position || null,
        defaultLine: playerData.defaultLine || null,
        createdAt: playerData.createdAt || now,
        updatedAt: now,
        _localOnly: true  // Mark as offline-created
    };

    // Save to local cache
    localPlayers[id] = player;
    saveLocalPlayers();

    // Queue for sync. teamId is a create-time hint for the SERVER — which
    // team this player is being added to — so it can authorize against that
    // team and link the player immediately, closing the window where the
    // record exists with no team (which authorization reads as an orphan)
    // until the separate team sync lands. It rides on the queued payload
    // only, deliberately NOT on the cached player: persisting it locally
    // would resend a stale team on every later update and re-link a player
    // to a roster they had moved off.
    const syncPayload = playerData.teamId
        ? { ...player, teamId: playerData.teamId }
        : player;
    addToSyncQueue('player', 'create', id, syncPayload);
    
    // Try to sync immediately if online
    if (isOnline) {
        processSyncQueue();
    }
    
    log(`👤 Created player offline: ${player.name} (${id})`);
    return player;
}

/**
 * Sync a player to the cloud (create or update)
 * @param {object} player - Player object
 */
async function syncPlayerToCloud(player) {
    if (!player || !player.id) {
        throw new Error('Player must have an ID');
    }
    
    // Bump the timestamp only on the serialized copy we queue — NOT on the
    // caller's live object. If this sync later fails or we're offline, mutating
    // the source would leave it with a future updatedAt that beats a genuinely
    // newer server record in syncUserTeams' serverUpdated > localUpdated check,
    // suppressing a real incoming update.
    const updatedAt = new Date().toISOString();

    // Prepare data for sync
    const playerData = {
        id: player.id,
        name: player.name,
        nickname: player.nickname || '',
        gender: player.gender || Gender.UNKNOWN,
        number: player.number || null,
        position: player.position || null,
        defaultLine: player.defaultLine || null,
        createdAt: player.createdAt,
        updatedAt: updatedAt
    };
    
    // Queue for sync
    addToSyncQueue('player', 'update', player.id, playerData);
    
    // Try to process immediately if online
    if (isOnline) {
        processSyncQueue();
    }
}

/**
 * Load a player from the cloud
 * @param {string} playerId - Player ID
 * @returns {Promise<object>} Player data
 */
async function loadPlayerFromCloud(playerId) {
    if (!isOnline) {
        // Check local cache
        if (localPlayers[playerId]) {
            return localPlayers[playerId];
        }
        throw new Error('Cannot load player: Offline');
    }
    
    const response = await authFetch(`${API_BASE_URL}/api/players/${playerId}`);
    if (!response.ok) {
        throw new Error(`Failed to load player: ${response.statusText}`);
    }
    
    return await response.json();
}

/**
 * List all players from the cloud
 * @returns {Promise<Array>} List of players
 */
async function listCloudPlayers() {
    if (!isOnline) {
        // Return local players only
        return Object.values(localPlayers);
    }
    
    try {
        const response = await authFetch(`${API_BASE_URL}/api/players`);
        if (!response.ok) {
            throw new Error(`Failed to list players: ${response.statusText}`);
        }
        
        const data = await response.json();
        const cloudPlayers = data.players || [];
        
        // Merge with local-only players
        const localOnlyPlayers = Object.values(localPlayers).filter(p => p._localOnly);
        
        return [...cloudPlayers, ...localOnlyPlayers];
    } catch (error) {
        console.error('Error listing players:', error);
        // Return local players on error
        return Object.values(localPlayers);
    }
}

/**
 * Delete a player
 * @param {string} playerId - Player ID
 */
async function deletePlayerFromCloud(playerId) {
    addToSyncQueue('player', 'delete', playerId, null);
    
    // Remove from local cache
    delete localPlayers[playerId];
    saveLocalPlayers();
    
    if (isOnline) {
        processSyncQueue();
    }
}

// =============================================================================
// Team Sync Functions
// =============================================================================

/**
 * Create a team offline (works without server connection)
 * @param {object} teamData - Team data (name required, id optional)
 * @returns {object} The created team with ID
 */
function createTeamOffline(teamData) {
    // Generate ID if not provided
    const id = teamData.id || generateTeamId(teamData.name);
    
    const now = new Date().toISOString();
    const team = {
        id: id,
        name: teamData.name,
        playerIds: teamData.playerIds || [],
        lines: teamData.lines || [],
        createdAt: teamData.createdAt || now,
        updatedAt: now,
        _localOnly: true  // Mark as offline-created
    };
    
    // Save to local cache
    localTeams[id] = team;
    saveLocalTeams();
    
    // Queue for sync
    addToSyncQueue('team', 'create', id, team);
    
    // Try to sync immediately if online
    if (isOnline) {
        processSyncQueue();
    }
    
    log(`👥 Created team offline: ${team.name} (${id})`);
    return team;
}

/**
 * Sync a team to the cloud (create or update).
 *
 * The upload is of the whole team as this device has it, and stores what was
 * changed here next to what other coaches have stored (withStoredTeam). A
 * setting that is not named in `change` stays as it is stored.
 *
 * @param {object} team - Team object
 * @param {object} [change] - what was changed (store/teamMerge.js TeamChanges);
 *     nothing for a player or a line that was added
 * @param {string[]} [change.fields] - the settings
 * @param {{playerIds?: string[], lines?: object[]}} [change.removed] - who was
 *     taken off, and the lines that were deleted
 */
async function syncTeamToCloud(team, change = {}) {
    if (!team || !team.id) {
        throw new Error('Team must have an ID');
    }
    
    // Bump the timestamp only on the serialized copy we queue — NOT on the
    // caller's live object (see syncPlayerToCloud for why mutating the source
    // on a failed/offline sync suppresses real incoming server updates).
    const updatedAt = new Date().toISOString();

    // Prepare data for sync (exclude legacy embedded data)
    const teamData = {
        id: team.id,
        name: team.name,
        playerIds: team.playerIds || [],
        lines: team.lines || [],
        createdAt: team.createdAt,
        updatedAt: updatedAt,
        // Phase 6b: Team identity fields (synced when team settings change)
        teamSymbol: team.teamSymbol || null,
        iconUrl: team.iconUrl || null,
        // Set tagging opt-in + label lists (see Team constructor)
        setsEnabled: !!team.setsEnabled,
        sets: team.sets || { offensive: [], defensive: [] },
        // Viewer stats restriction (utils/statsAudience.js)
        viewerStatsLevel: team.viewerStatsLevel || null,
        // Scrimmage squad names (store/scrimmage.js teamSquadNames)
        squadNames: team.squadNames || null
    };
    
    log('📤 Queueing team sync:', {
        id: teamData.id,
        name: teamData.name,
        teamSymbol: teamData.teamSymbol,
        iconUrl: iconForLog(teamData.iconUrl)
    });
    
    change.removed?.playerIds?.forEach(playerId => notePlayerTakenOff(team.id, playerId));

    // Queue for sync. It takes the place of an upload that still waits, and a
    // team that is waiting to be created still is.
    const waiting = syncQueue.find(item => item.type === 'team' && item.id === team.id);
    const action = waiting?.action === 'create' ? 'create' : 'update';
    addToSyncQueue('team', action, team.id, teamData, noteChange(waiting?.changes, change));
    
    // Try to process immediately if online
    if (isOnline) {
        processSyncQueue();
    }
}

// How long an upload of a team waits for the answer about the stored one to
// begin. All of it may take longer: it holds the team's icon.
const STORED_TEAM_LIMIT_MS = 10000;

/**
 * Ask for a stored team, or for a part of it.
 * @param {string} teamId
 * @param {string} [part] - '/players': the records of everyone on it
 * @returns {Promise<object|null>} null: this account has no such team stored,
 *     and the upload may be the one that makes it
 * @throws what a failed upload throws, or an error with `noAnswer`
 */
async function askAboutTeam(teamId, part = '') {
    const limit = new AbortController();
    const timer = setTimeout(() => limit.abort(), STORED_TEAM_LIMIT_MS);
    let response;
    try {
        response = await authFetch(`${API_BASE_URL}/api/teams/${teamId}${part}`, { signal: limit.signal });
    } catch (error) {
        if (!limit.signal.aborted) throw error;
        const seconds = STORED_TEAM_LIMIT_MS / 1000;
        throw Object.assign(new Error(`The stored team could not be read within ${seconds} s`), { noAnswer: true });
    } finally {
        clearTimeout(timer);
    }
    if (response.status === 403 || response.status === 404) return null;
    if (!response.ok) throw await refusal(response);
    return response.json();
}

/**
 * Ask for a stored team, and for the records of those on it who are new to
 * this device.
 * @param {string} teamId
 * @returns {Promise<{stored: object|null, players: object[]}>}
 * @throws what askAboutTeam throws
 */
async function readStoredTeam(teamId) {
    const stored = await askAboutTeam(teamId);
    const here = new Set(teams.find(t => t.id === teamId)?.teamRoster.map(p => p.id));
    const isNew = id => !here.has(id) && !wasTakenOffHere(teamId, id);
    const answer = [...new Set(stored?.playerIds)].some(isNew) ? await askAboutTeam(teamId, '/players') : null;
    return { stored, players: answer?.players ?? [] };
}

/**
 * The upload of a team, made to fit the team as it is stored by now
 * (store/teamMerge.js mergeTeam). What another coach has added is put on the
 * team here as well.
 * @param {object} item - the queued item; it stays as it is
 * @returns {Promise<object|null>} the item to send; null if it is not to be
 *     sent any more
 */
async function withStoredTeam(item) {
    const askedAt = performance.now();
    const { stored, players } = await readStoredTeam(item.id);

    // Replaced by a newer one while the server was asked, or the team was
    // erased, or somebody has signed out.
    if (!syncQueue.includes(item)) return null;
    // A player was erased meanwhile. What was read can be from before that,
    // with their name in a line.
    if (wasStoredSince('team', item.id, askedAt)) return withStoredTeam(item);
    if (!stored) return item;

    // First this: a player here can get another id by it.
    addFromStoredTeam(item.id, stored, players, item.changes);
    const data = mergeTeam(item.data, stored, item.changes, id => wasTakenOffHere(item.id, id));
    return { ...item, data };
}

/**
 * Put on the team here what another coach has added to the stored one, and
 * show it: this coach sees the new players on the roster, and can pick them,
 * or a new line, for the next point.
 * @param {string} teamId
 * @param {object} stored - the stored team
 * @param {object[]} players - the records of those on it who are new here
 * @param {object} [changes] - what was changed here and is not stored yet
 *     (store/teamMerge.js TeamChanges)
 */
function addFromStoredTeam(teamId, stored, players, changes = noteChange()) {
    const team = teams.find(t => t.id === teamId);
    if (!team) return;
    const storedIds = new Set(stored.playerIds);
    let added = false;

    for (const player of players) {
        const isNew = storedIds.has(player.id) && !wasTakenOffHere(teamId, player.id)
            && !team.teamRoster.some(p => p.id === player.id);
        if (!isNew) continue;
        added = true;
        const same = samePersonHere(team.teamRoster, player, storedIds);
        if (same) {
            adoptStoredId(team, same, player.id);
        } else {
            log(`👥 ${player.name} was added to ${team.name} by another coach`);
            team.teamRoster.push(deserializePlayer(player));
            team.playerIds = [...(team.playerIds || []), player.id];
        }
    }
    const lines = mergeLines(team.lines, stored.lines, changes.removed.lines);
    if (lines.some(line => !team.lines.includes(line))) {
        team.lines = lines;
        added = true;
    }
    if (!added) return;

    // Without an upload of the game: every phone in it gets here.
    saveAllTeamsData({ syncCurrentGame: false });
    if (team !== currentTeam) return;

    // Data→UI notifications, late-bound as in autoSyncOnce.
    if (document.getElementById('teamRosterScreen')?.style.display !== 'none') {
        window.updateTeamRosterDisplay?.({ keepTicks: true });
    }
    if (currentGame()) window.updateSelectLinePanel?.();
}

/**
 * Give a player here the id under which another coach has stored them
 * (samePersonHere), wherever this device lists them by id: on the team, on
 * the event and in the game that are on, and in what is queued of the team
 * and its events. Where the old id stayed, they would be on the team twice, or
 * could not be picked for the next point. The caller saves the team.
 */
function adoptStoredId(team, player, storedId) {
    const from = player.id;
    log(`🪪 Adopting server id for ${player.name}: ${from} → ${storedId}`);
    player.id = storedId;
    replaceIdOnTeam(team, from, storedId);
    const isInGame = team === currentTeam && replaceIdInGame(currentGame(), from, storedId);
    const event = currentEvent?.teamId === team.id ? currentEvent : null;
    const isOnEvent = replaceIdOnEvent(event, from, storedId);

    for (const { type, id, data } of syncQueue) {
        if (type === 'team' && id === team.id) replaceIdOnTeam(data, from, storedId);
        if (type === 'event' && data?.teamId === team.id) replaceIdOnEvent(data, from, storedId);
    }
    saveSyncQueue();
    if (isOnEvent) syncEventToCloud(event);
    if (isInGame) syncGameToCloud(currentGame());
}

/**
 * While a game is on: take over what another coach has added to the team,
 * once the stored one has another change stamp than when this device last
 * looked at it.
 *
 * The teams are not refreshed during a game (autoSyncOnce, pollRosterOnce),
 * because a refresh takes over everything, and lines and points name their
 * players: one who is gone by then, or has another name, would be missing
 * from the point that is on. What was added takes nobody away. All the rest
 * comes with the first refresh after the game.
 *
 * @param {string} teamId
 * @param {*} stamp - from the controller ping (game/controllerState.js) or
 *     from lookAtStoredTeam. A server that is older than the app sends none,
 *     and then this does nothing.
 */
async function followStoredTeam(teamId, stamp) {
    const current = normalizeStamp(stamp);
    if (current === null || !stampSaysChanged(teamStampsSeen.get(teamId), current)) return;
    // Noted before asking: what is stored from now on has another stamp.
    teamStampsSeen.set(teamId, current);
    const taken = await takeOverAdditions(teamId).catch(error => {
        log(`👥 The stored team could not be read: ${error.message}`);
        return false;
    });
    // Not yet: the next stamp asks again, even if it is the same.
    if (!taken) teamStampsSeen.delete(teamId);
}

/** @returns {Promise<boolean>} whether the team has now what was added */
async function takeOverAdditions(teamId) {
    // An upload of the team that waits asks for the stored one itself.
    if (hasPendingSync('team', teamId)) return false;
    const askedAt = performance.now();
    const { stored, players } = await readStoredTeam(teamId);
    // What was read can have a line that was deleted here meanwhile.
    if (answerMayPredateChange('team', teamId, askedAt)) return false;
    if (stored) addFromStoredTeam(teamId, stored, players);
    return true;
}

/**
 * The same on a screen where the ping rests: the roster, opened from the game.
 * @param {string} teamId
 * @param {string} gameId - the game that is on
 */
async function lookAtStoredTeam(teamId, gameId) {
    const response = await authFetch(`${API_BASE_URL}/api/games/${gameId}/poll`);
    if (response.ok) await followStoredTeam(teamId, (await response.json()).teamStamp);
}

/**
 * Load a team from the cloud
 * @param {string} teamId - Team ID
 * @returns {Promise<object>} Team data
 */
async function loadTeamFromCloud(teamId) {
    if (!isOnline) {
        // Check local cache
        if (localTeams[teamId]) {
            return localTeams[teamId];
        }
        throw new Error('Cannot load team: Offline');
    }
    
    const response = await authFetch(`${API_BASE_URL}/api/teams/${teamId}`);
    if (!response.ok) {
        throw new Error(`Failed to load team: ${response.statusText}`);
    }
    
    return await response.json();
}

/**
 * List all teams from the cloud
 * @returns {Promise<Array>} List of teams
 */
async function listCloudTeams() {
    if (!isOnline) {
        // Return local teams only
        return Object.values(localTeams);
    }
    
    try {
        const response = await authFetch(`${API_BASE_URL}/api/teams`);
        if (!response.ok) {
            throw new Error(`Failed to list teams: ${response.statusText}`);
        }
        
        const data = await response.json();
        const cloudTeams = data.teams || [];
        
        // Merge with local-only teams
        const localOnlyTeams = Object.values(localTeams).filter(t => t._localOnly);
        
        return [...cloudTeams, ...localOnlyTeams];
    } catch (error) {
        console.error('Error listing teams:', error);
        // Return local teams on error
        return Object.values(localTeams);
    }
}

/**
 * Delete a team
 * @param {string} teamId - Team ID
 */
async function deleteTeamFromCloud(teamId) {
    addToSyncQueue('team', 'delete', teamId, null);
    
    // Remove from local cache
    delete localTeams[teamId];
    saveLocalTeams();
    
    if (isOnline) {
        processSyncQueue();
    }
}

// =============================================================================
// Event Sync Functions
// =============================================================================

/**
 * Sync an event to the cloud (create or update)
 * @param {object} event - TournamentEvent object or plain data
 */
async function syncEventToCloud(event) {
    if (!event || !event.id) return;

    const eventData = typeof serializeTournamentEvent === 'function'
        ? serializeTournamentEvent(event)
        : event;

    addToSyncQueue('event', 'update', event.id, eventData);

    if (isOnline) {
        processSyncQueue();
    }
}

/**
 * Create an event via the API
 * @param {object} eventData - Event data with name, teamId, etc.
 * @returns {Promise<object>} Created event data
 */
async function createEventOnCloud(eventData) {
    const response = await authFetch(`${API_BASE_URL}/api/events`, {
        method: 'POST',
        body: JSON.stringify(eventData)
    });

    if (!response.ok) {
        const errorText = await response.text();
        throw new Error(`Failed to create event: ${errorText}`);
    }

    const result = await response.json();
    return result.event || result;
}

/**
 * Update an event via the API
 * @param {string} eventId - Event ID
 * @param {object} eventData - Updated event data
 * @returns {Promise<object>} Updated event data
 */
async function updateEventOnCloud(eventId, eventData) {
    const response = await authFetch(`${API_BASE_URL}/api/events/${eventId}`, {
        method: 'PUT',
        body: JSON.stringify(eventData)
    });

    if (!response.ok) {
        const errorText = await response.text();
        throw new Error(`Failed to update event: ${errorText}`);
    }

    const result = await response.json();
    return result.event || result;
}

/**
 * Delete an event
 * @param {string} eventId - Event ID
 */
async function deleteEventFromCloud(eventId) {
    const response = await authFetch(`${API_BASE_URL}/api/events/${eventId}`, {
        method: 'DELETE'
    });

    if (!response.ok) {
        const errorText = await response.text();
        throw new Error(`Failed to delete event: ${errorText}`);
    }
}

/**
 * List events for a team
 * @param {string} teamId - Team ID
 * @returns {Promise<Array>} List of events
 */
async function listTeamEvents(teamId) {
    const response = await authFetch(`${API_BASE_URL}/api/teams/${teamId}/events`);

    if (!response.ok) {
        console.error('Failed to fetch team events:', response.statusText);
        return [];
    }

    const result = await response.json();
    return result.events || [];
}

/**
 * One event as the server holds it now. Anything that writes a whole event
 * back (the Event Settings dialog, the event roster save) or hands a game its
 * roster (New Event Game, game entry) starts from this, not from the team
 * list's copy: the list gives its buttons the event from its last draw,
 * which can be a refresh interval behind an edit made on the Event Roster
 * screen or on another device (ARCHITECTURE.md § Tournament Events and
 * Phases, "Editing the event roster during an event").
 * @param {string} eventId
 * @returns {Promise<object>} the stored event
 * @throws when the server cannot be reached or refuses: callers fall back to
 *   the copy they hold
 */
async function getEventFromCloud(eventId) {
    const response = await authFetch(`${API_BASE_URL}/api/events/${eventId}`);
    if (!response.ok) {
        throw new Error(`Failed to load event: ${response.status} ${response.statusText}`);
    }
    return await response.json();
}


/**
 * Update only a game's phase label (retroactive labeling).
 * @param {string} gameId
 * @param {string|null} phase - Phase label, or null to clear
 */
async function updateGamePhase(gameId, phase) {
    const response = await authFetch(`${API_BASE_URL}/api/games/${gameId}/phase`, {
        method: 'PATCH',
        body: JSON.stringify({ phase: phase })
    });
    if (!response.ok) {
        const errorText = await response.text();
        throw new Error(`Failed to update game phase: ${errorText}`);
    }
    // Mirror change into local cache so subsequent loads see the new phase
    if (localGames[gameId]) {
        localGames[gameId].phase = phase;
        saveLocalGames();
    }
    return response.json();
}

// =============================================================================
// Game Sync Functions
// =============================================================================

/**
 * Generate a unique ID for a game if it doesn't have one
 * Format: YYYY-MM-DD_Team_vs_Opponent_Timestamp
 */
function generateGameId(game) {
    if (game.id) return game.id;
    
    const dateStr = game.gameStartTimestamp.toISOString().split('T')[0];
    const safeTeam = (game.team || 'Team').replace(/[^a-zA-Z0-9]/g, '-');
    const safeOpponent = (game.opponent || 'Opponent').replace(/[^a-zA-Z0-9]/g, '-');
    const timestamp = Date.now();
    
    return `${dateStr}_${safeTeam}_vs_${safeOpponent}_${timestamp}`;
}

/**
 * Create a game offline (works without server connection)
 * @param {object} gameData - Game data
 * @returns {object} The created game with ID
 */
function createGameOffline(gameData) {
    // Ensure game has an ID
    const id = gameData.id || generateGameId(gameData);
    gameData.id = id;
    
    // Mark as offline-created
    gameData._localOnly = true;
    
    // Save to local cache
    localGames[id] = gameData;
    saveLocalGames();
    
    log(`🎮 Created game offline: ${id}`);
    return gameData;
}

/**
 * Serialize game for API
 * Returns a plain object, not a JSON string
 */
function prepareGameForSync(game) {
    // serializeGame comes from storage.js, which always loads before this file
    const serialized = serializeGame(game);
    serialized.id = serialized.id || generateGameId(game);
    return serialized;
}

/**
 * Sync a game to the server
 * @param {Object} game - The Game object to sync
 */
async function syncGameToCloud(game) {
    if (!game) return;
    
    // Ensure game has an ID
    if (!game.id) {
        game.id = generateGameId(game);
    }
    
    const gameData = prepareGameForSync(game);
    // The server state this snapshot grew from. Rides on the queued data (and
    // the localGames copy, so a pending game reopened offline keeps it), and
    // leaves as the X-Base-Play header, never in the body (syncQueueItem).
    gameData.basePlay = game.basePlay || null;
    
    // Queue for sync
    addToSyncQueue('game', 'sync', game.id, gameData);
    
    // Update local cache
    localGames[game.id] = gameData;
    saveLocalGames();
    
    // Try to process queue immediately if online
    if (isOnline) {
        processSyncQueue();
    }
}

/**
 * List all games from the server
 * @returns {Promise<Array>} List of games metadata
 */
async function listServerGames() {
    if (!isOnline) {
        // Return local games only
        return Object.values(localGames).map(localGameSummary);
    }

    try {
        const response = await authFetch(`${API_BASE_URL}/api/games`);
        if (!response.ok) {
            throw new Error(`Failed to list games: ${response.statusText}`);
        }
        const data = await response.json();
        const cloudGames = data.games || [];

        // Merge with local-only games
        const localOnlyGames = Object.values(localGames)
            .filter(g => g._localOnly)
            .map(localGameSummary);

        return [...cloudGames, ...localOnlyGames];
    } catch (error) {
        console.error('Error listing server games:', error);
        return Object.values(localGames).map(localGameSummary);
    }
}

/**
 * A cached (not yet synced) game in the shape the server's list gives, so the
 * team list renders it the same way. Mirror any field the list reads here as
 * well as in store/localTeamView.js — the two are the offline half of
 * list_all_games (breakside_server/storage/game_storage.py).
 */
function localGameSummary(g) {
    return {
        game_id: g.id,
        team: g.team,
        teamId: g.teamId,
        opponent: g.opponent,
        scores: g.scores,
        game_start_timestamp: g.gameStartTimestamp,
        game_end_timestamp: g.gameEndTimestamp,
        points_count: g.points ? g.points.length : 0,
        eventId: g.eventId || null,
        phase: g.phase || null,
        scrimmageId: g.scrimmageId || null,
        scrimmageSquad: g.scrimmageSquad || null,
        scrimmageName: g.scrimmageName || null,
        _localOnly: !!g._localOnly
    };
}

/**
 * This device's saved copy of a game: the one in its stored teams
 * (store/storage.js), which holds every game this device recorded plus any it
 * opened from the server, as of its last save.
 * Returned as a fresh object built the way a server download is
 * (serialize → deserialize), so callers can't tell the two apart.
 * @param {string} gameId
 * @returns {Object|null}
 */
function savedGameOnDevice(gameId) {
    for (const team of teams) {
        const game = (team.games || []).find(g => g && (g.id === gameId || g.game_id === gameId));
        if (game) {
            const copy = deserializeGame(serializeGame(game));
            copy.basePlay = game.basePlay || null;
            copy.baseMark = game.baseMark || null;
            copy.id = gameId;
            return copy;
        }
    }
    return null;
}

/**
 * Load a game: a copy waiting to sync, else the server's, else (only when the
 * server can't be reached) this device's saved copy.
 *
 * The last step is what makes a game open offline. Pending copies leave
 * localGames once they sync, so without it the offline team list (drawn from
 * the saved teams, teams/teamList.js) listed games that all failed with
 * "Cannot load game: Offline" when tapped. Online the server's copy still
 * wins: another coach may have recorded since this device last saved. Offline,
 * this device's copy is the only one there is, as it already is for a game
 * left open when the signal drops; if the game moves on elsewhere meanwhile,
 * the copies have diverged, and the sync on reconnect keeps the one with the
 * most recent play (ARCHITECTURE.md § Diverged game copies).
 *
 * A copy from the server carries the play token it matches (`basePlay`): if
 * the caller keeps it (Resume, Review), that is what its next sync grew from.
 * @param {string} gameId
 * @returns {Promise<Object>} The deserialized Game object
 */
async function loadGameFromCloud(gameId) {
    // Check local cache first
    if (localGames[gameId]) {
        return deserializeGame(localGames[gameId]);
    }

    if (!isOnline) {
        const saved = savedGameOnDevice(gameId);
        if (saved) {
            log(`📴 Offline: opening the copy of ${gameId} saved on this device`);
            return saved;
        }
        throw new Error("This game isn't saved on this device, and it can't be downloaded while offline");
    }

    try {
        const response = await authFetch(`${API_BASE_URL}/api/games/${gameId}`);
        if (!response.ok) {
            throw new Error(`Failed to load game: ${response.statusText}`);
        }

        const play = response.headers.get('X-Game-Play');
        const gameData = await response.json();

        // deserializeGame comes from storage.js, which always loads before
        // this file (it also rebuilds points via deserializePointsFromServer)
        const game = deserializeGame(gameData);
        game.id = gameId;
        game.basePlay = play || null;
        game.baseMark = play ? markOfGame(game) : null;
        return game;

    } catch (error) {
        // The browser still thought it was online but the request never got
        // an answer (a dead-zone signal, a captive portal): same as offline.
        // An HTTP error status is an answer, and isOfflineError leaves it alone.
        if (isOfflineError(error)) {
            const saved = savedGameOnDevice(gameId);
            if (saved) {
                log(`📴 Server unreachable: opening the copy of ${gameId} saved on this device`);
                return saved;
            }
        }
        console.error(`Error loading game ${gameId}:`, error);
        throw error;
    }
}

/**
 * Fetch the server's change stamp for a game without downloading the game.
 *
 * The authenticated twin of the share viewer's poll. Coaches don't need it —
 * their 2s controller ping already carries the same stamp as `gameStamp`, so
 * they detect change without spending a request at all. This is for in-game
 * clients that hold no controller session and therefore never ping (viewers),
 * and as the fallback for the window between suspend and resume.
 *
 * @param {string} gameId
 * @returns {Promise<string|null>} the stamp, or null if it couldn't be read
 *     (offline, request failed, old server without the route) — null means
 *     "don't know", and callers must treat that as "assume it changed".
 */
async function fetchGameStamp(gameId) {
    if (!isOnline || !gameId) return null;

    try {
        const response = await authFetch(`${API_BASE_URL}/api/games/${gameId}/poll`);
        if (!response.ok) return null;
        const data = await response.json();
        return data && data.version ? String(data.version) : null;
    } catch (error) {
        // Not worth a console line: this runs every few seconds and a failure
        // is self-correcting (the caller falls back to a full refresh).
        return null;
    }
}

/**
 * Refresh pending line selections from the cloud for the current game.
 * Used during active games to sync line selections between coaches.
 * Updates pendingNextLine and the squad, not points or other game data: the
 * caller is the Active Coach, whose play is the authority. The one exception
 * is play another copy of the same account recorded, which is taken when
 * this device holds nothing the server lacks (takeOtherDevicePlay); the game
 * screen hears of it through `breakside:game-replaced`, not the return value.
 *
 * Three-valued on purpose, because the in-game refresh loop has to tell
 * "nothing to apply" apart from "we never reached the server" — it records a
 * change stamp as seen after each refresh, and recording one for a pull that
 * failed would strand the client until the next server-side write:
 *
 *   object  the merged pendingNextLine (or { gameJustEnded: true, ... })
 *   null    fetched fine, nothing to apply (no pending line on the server)
 *   false   the fetch did not happen or did not succeed
 *
 * Both falsy values keep every existing `if (result)` caller behaving as
 * before; only a caller that checks `=== false` sees the difference.
 *
 * @param {string} gameId - Game ID to refresh
 * @returns {Promise<object|null|false>}
 */
// mergePendingNextLine (and its toMs helper) moved to ./pendingLineLogic.js
// (pure, unit-tested) in the F3 sweep — imported at the top of this file.
async function refreshPendingLineFromCloud(gameId) {
    if (!isOnline || !gameId) {
        return false;
    }

    try {
        const epoch = baseEpoch;   // before the request: see takeOtherDevicePlay
        const response = await authFetch(`${API_BASE_URL}/api/games/${gameId}`);
        if (!response.ok) {
            console.warn('Failed to refresh pending line from cloud');
            return false;
        }

        const serverPlay = response.headers.get('X-Game-Play');
        const gameData = await response.json();

        // Get the current game
        const game = typeof currentGame === 'function' ? currentGame() : null;
        if (!game || game.id !== gameId) {
            return null;
        }

        // Before the pending-line check: a squad edit can land on a game
        // with no planned line at all.
        adoptServerSquadDefinition(game, gameData);

        // Play recorded on another copy of this account, if taking it loses
        // nothing here. Before the end check below, which must still see
        // this device's own gameEndTimestamp.
        takeOtherDevicePlay(game, gameData, serverPlay, epoch);

        // Merge pendingNextLine - use server data if it's newer. A game with
        // no planned line yet (nobody has touched the Line tab) merges an
        // empty one, so the end check below still runs for it: an End
        // Scrimmage from the team card can land on exactly such a game.
        const localPending = gameData.pendingNextLine
            ? mergePendingNextLine(gameData.pendingNextLine, game.pendingNextLine || {})
            : null;
        if (localPending) game.pendingNextLine = localPending;

        // Detect if game was ended by another session/device
        if (gameData.gameEndTimestamp && !game.gameEndTimestamp) {
            game.gameEndTimestamp = new Date(gameData.gameEndTimestamp);
            log('📥 Refreshed pending line — game ended by another session');
            return { gameJustEnded: true, pendingLine: localPending || game.pendingNextLine || {} };
        }

        if (!localPending) {
            return null;
        }

        log('📥 Refreshed pending line from cloud');
        return localPending;

    } catch (error) {
        console.error('Error refreshing pending line:', error);
        return false;
    }
}

/**
 * Refresh full game state from the cloud (points, scores, events).
 * Used by non-Active-Coach users to see game updates in real-time. The
 * Active Coach is the authority on play and does not run this in the refresh
 * loop; the two callers that do run it for a recorder say when the play must
 * be left alone:
 *
 *   keepUnsyncedPlay  wake recovery, for a device that held the Active Coach
 *                     role: play it holds that the server has not stored
 *                     (holdsUnsyncedPlay) is kept. Without this, a phone
 *                     woken with its offline play still queued could pull
 *                     the server's older copy over it; the queued snapshot
 *                     then synced, but the screen went on from the old copy
 *                     and the next save wrote it back over the offline play.
 *   onlyIfPlayMark    adoptServerCopyOfGame: replace only if the device
 *                     still holds exactly the play it sent.
 *
 * Everything else in the document (end of game, pending line, squad) is
 * applied either way.
 *
 * @param {string} gameId - Game ID to refresh
 * @param {{keepUnsyncedPlay?: boolean, onlyIfPlayMark?: string|null}} [options]
 * @returns {Promise<{refreshed: boolean, scoreChanged: boolean,
 *     pointCountChanged: boolean, gameJustEnded: boolean, playChanged: boolean,
 *     first: boolean, heldBack: boolean}>}
 *     refreshed=false means nothing was applied. heldBack: the document was
 *     applied but this device's play was left alone. playChanged / first:
 *     see applyServerPlay.
 */
async function refreshGameStateFromCloud(gameId, { keepUnsyncedPlay = false, onlyIfPlayMark = null } = {}) {
    // Uniform return shape: refreshed=false means nothing was applied
    // (offline, fetch failed, or the current game doesn't match gameId).
    const notRefreshed = {
        refreshed: false, scoreChanged: false, pointCountChanged: false, gameJustEnded: false,
        playChanged: false, first: false, heldBack: false,
        // No payload was applied, so we hold no stamp to claim.
        stamp: null,
    };
    if (!isOnline || !gameId) {
        return notRefreshed;
    }

    try {
        const epoch = baseEpoch;   // before the request: see takeOtherDevicePlay
        const response = await authFetch(`${API_BASE_URL}/api/games/${gameId}`);
        if (!response.ok) {
            console.warn('Failed to refresh game state from cloud');
            return notRefreshed;
        }

        // The stamp this payload corresponds to. Returned to the caller so a
        // wake-recovery pull can tell the refresh loop what it now holds,
        // instead of the loop pulling the identical game a tick later. Null on
        // an old server, which reads as "no claim" — the loop then behaves
        // exactly as it did before.
        const stamp = response.headers.get('X-Game-Stamp');

        const gameData = await response.json();

        // Get the current game
        const game = typeof currentGame === 'function' ? currentGame() : null;
        if (!game || game.id !== gameId) {
            return notRefreshed;
        }

        const oldGameEnded = !!game.gameEndTimestamp;

        // The play (scores, points, last line used), unless the caller says
        // this device's own must be kept: decided here, after the response
        // and with nothing awaited before it is applied.
        let heldBack = false;
        if (keepUnsyncedPlay) heldBack = baseEpoch !== epoch || holdsUnsyncedPlay(game);
        if (onlyIfPlayMark) heldBack = heldBack || markOfGame(game) !== onlyIfPlayMark;
        const change = heldBack
            ? { scoreChanged: false, pointCountChanged: false, playChanged: false, first: false }
            : applyServerPlay(game, gameData, response.headers.get('X-Game-Play'));
        if (heldBack) log(`📥 Kept this device's unsynced play of ${gameId} over the server's copy`);
        const { scoreChanged, pointCountChanged } = change;

        // Update other game metadata
        if (gameData.gameEndTimestamp) {
            game.gameEndTimestamp = new Date(gameData.gameEndTimestamp);
        }

        // Also update pendingNextLine (line selections) using same logic
        if (gameData.pendingNextLine) {
            game.pendingNextLine = mergePendingNextLine(
                gameData.pendingNextLine, game.pendingNextLine || {});
        }

        // A squad edit by another coach (intrasquad scrimmages).
        const squadChanged = adoptServerSquadDefinition(game, gameData);

        // Detect what changed
        const gameJustEnded = !oldGameEnded && !!game.gameEndTimestamp;

        if (scoreChanged || pointCountChanged || gameJustEnded) {
            log('📥 Refreshed game state from cloud — changes detected',
                { scoreChanged, pointCountChanged, gameJustEnded });
        }

        // Return change details so callers can react (e.g. show a toast)
        return {
            refreshed: true, scoreChanged, pointCountChanged, gameJustEnded, squadChanged, stamp,
            playChanged: change.playChanged, first: change.first, heldBack,
        };

    } catch (error) {
        console.error('Error refreshing game state:', error);
        return notRefreshed;
    }
}

// =============================================================================
// Intrasquad scrimmage squads (store/scrimmage.js)
// =============================================================================

/**
 * Adopt the server's squad definition (rosterSnapshot, squad names, label)
 * when it is newer than the one this device holds — another coach edited the
 * squads — and tell the game screen (`breakside:squad-changed`). Called on
 * every in-game pull, the Active Coach's included: the AC's own syncs carry
 * the squad their phone holds, the server merge keeps the newer one, and an
 * AC who never pulled it would keep fielding the old squad from a Line tab
 * that no longer matches the server.
 * @param {object} game - the Game this device holds
 * @param {object} gameData - the server's document for it
 * @returns {boolean} whether anything was adopted
 */
function adoptServerSquadDefinition(game, gameData) {
    const newer = newerSquadDefinition(game, gameData);
    if (!newer) return false;
    const previous = squadDefinition(game);
    applySquadDefinition(game, newer);
    log('📥 Squad definition updated from the server', {
        gameId: game.id, capturedAt: newer.rosterSnapshot?.capturedAt,
    });
    document.dispatchEvent(new CustomEvent('breakside:squad-changed', {
        detail: { gameId: game.id, previous, current: newer, source: 'server' },
    }));
    return true;
}

/**
 * Send one half's new squad definition to the server. A metadata PATCH
 * (/api/games/{id}/scrimmage), never a full sync: the editing coach is
 * usually not in this game, so their copy of its play data is stale, and a
 * full sync would either roll the game back or be ignored (see
 * breakside_server/routers/games.py). Tried directly first so the caller
 * gets the stored definition back (the server may re-stamp the snapshot);
 * when the request cannot reach the server it goes on the sync queue under
 * its own type, so an edit made at a field with no signal lands when the
 * signal returns. The same when the server asks to wait (a 429 among the
 * 4xx; store/syncQueuePolicy.js) or is unwell: queued, and the queue holds
 * off for as long as the answer asks. The local game cache is updated either
 * way, so a half loaded before its first sync landed shows the new squad too.
 * @param {string} gameId
 * @param {{rosterSnapshot: object, team: string, opponent: string, scrimmageName: string|null}} definition
 * @returns {Promise<object|null>} the stored definition, or null when queued
 * @throws when the server rejects the edit (any other 4xx): the caller reports it
 */
async function patchScrimmageGame(gameId, definition) {
    if (!gameId || !definition) return null;

    if (localGames[gameId]) {
        Object.assign(localGames[gameId], definition);
        saveLocalGames();
    }

    // What the answer asked, when it was a request to wait.
    let askedToWait = null;

    if (isOnline) {
        try {
            const response = await authFetch(`${API_BASE_URL}/api/games/${gameId}/scrimmage`, {
                method: 'PATCH',
                body: JSON.stringify(definition),
            });
            if (response.ok) {
                log(`📤 Squads updated on the server for ${gameId}`);
                return await response.json();
            }
            if (syncAnswer(response.status) === 'wait') {
                askedToWait = await whatWasAsked(response);
            } else if (response.status >= 400 && response.status < 500) {
                throw new Error(`Server returned ${response.status}: ${await response.text()}`);
            }
            // Asked to wait, or another 5xx (the server is there but unwell):
            // queue and retry below.
        } catch (error) {
            if (!isOfflineError(error)) throw error;
        }
    }

    addToSyncQueue('squad', 'patch', gameId, definition);
    if (askedToWait) holdSyncQueueAsAsked(askedToWait, 'squad', gameId);
    if (isOnline) processSyncQueue();
    return null;
}

/**
 * End a game from outside it — the team card's End Scrimmage, which ends
 * both squads' games at once. A metadata PATCH (`PATCH /api/games/{id}/end`)
 * rather than a full sync, for the reason patchScrimmageGame gives: the
 * coach pressing End holds a stale copy of a game someone else is tracking.
 * The server keeps the first end it is given, and its merge keeps the stamp
 * through the tracking coach's next full sync; that coach's phone leaves the
 * game screen on its next refresh, as when another coach ends the game from
 * inside. Online: sent now (a 4xx is thrown for the caller to report, but
 * for a 404 and a 429). Offline, the server unwell, or the server asking to
 * wait (a 429 among the 4xx; store/syncQueuePolicy.js): queued as an 'end'
 * item and retried, after as long as the answer asks.
 * @param {string} gameId
 * @param {string} gameEndTimestamp - ISO
 * @returns {Promise<string|null>} the stamp the server stored, or null when queued
 */
async function endGameOnCloud(gameId, gameEndTimestamp) {
    if (!gameId || !gameEndTimestamp) return null;
    const body = { gameEndTimestamp };

    if (localGames[gameId] && !localGames[gameId].gameEndTimestamp) {
        localGames[gameId].gameEndTimestamp = gameEndTimestamp;
        saveLocalGames();
    }

    // What the answer asked, when it was a request to wait.
    let askedToWait = null;

    if (isOnline) {
        try {
            const response = await authFetch(`${API_BASE_URL}/api/games/${gameId}/end`, {
                method: 'PATCH',
                body: JSON.stringify(body),
            });
            if (response.ok) {
                const data = await response.json();
                log(`📤 Game ${gameId} ended on the server (${data.gameEndTimestamp})`);
                return data.gameEndTimestamp || gameEndTimestamp;
            }
            if (response.status === 404) {
                // Not on the server yet: the other half of a scrimmage
                // created moments ago is still in this queue behind its
                // first sync (the in-game End Game ends both halves). Queue
                // the end; it lands right after the create does.
                log(`📤 Game ${gameId} is not on the server yet — queueing its end`);
            } else if (syncAnswer(response.status) === 'wait') {
                askedToWait = await whatWasAsked(response);
            } else if (response.status >= 400 && response.status < 500) {
                throw new Error(`Server returned ${response.status}: ${await response.text()}`);
            }
            // 404, asked to wait, or another 5xx: queue and retry below.
        } catch (error) {
            if (!isOfflineError(error)) throw error;
        }
    }

    addToSyncQueue('end', 'patch', gameId, body);
    if (askedToWait) holdSyncQueueAsAsked(askedToWait, 'end', gameId);
    if (isOnline) processSyncQueue();
    return null;
}

/**
 * Delete a game from the cloud
 * @param {string} gameId - Game ID
 */
async function deleteGameFromCloud(gameId) {
    addToSyncQueue('game', 'delete', gameId, null);
    
    // Remove from local cache
    delete localGames[gameId];
    saveLocalGames();
    
    if (isOnline) {
        processSyncQueue();
    }
}

// =============================================================================
// User Team Sync Functions
// =============================================================================

/**
 * Sync teams the user has access to from the server.
 * Called after login to pull down any teams the user is a member of.
 * Also syncs players for each team. A change made on this device is not undone
 * by an answer from before it (answerMayPredateChange).
 * @returns {Promise<object>} Result with synced teams count
 */
async function syncUserTeams() {
    if (!isOnline) {
        log('📴 Cannot sync user teams: Offline');
        return { success: false, error: 'Offline' };
    }
    
    // Check if user is authenticated
    if (!window.breakside?.auth?.isAuthenticated?.()) {
        log('👤 Cannot sync user teams: Not authenticated');
        return { success: false, error: 'Not authenticated' };
    }
    
    log('🔄 Syncing user teams from server...');
    
    try {
        // Fetch teams the user has access to
        const askedAt = performance.now();
        const response = await authFetch(`${API_BASE_URL}/api/auth/teams`);
        
        if (!response.ok) {
            if (response.status === 401) {
                log('👤 Auth expired, skipping team sync');
                askAgain();
                return { success: false, error: 'Auth expired' };
            }
            throw new Error(`Failed to fetch user teams: ${response.statusText}`);
        }
        
        const data = await response.json();
        const serverTeams = data.teams || [];
        
        log(`📥 Found ${serverTeams.length} teams on server`);
        
        let syncedCount = 0;
        let updatedCount = 0;
        let playersCount = 0;
        
        for (const { team: serverTeam, role } of serverTeams) {
            if (!serverTeam || !serverTeam.id || teamsErasedHere.has(serverTeam.id)) continue;
            
            // Check if we have this team locally (by ID)
            const localTeamIndex = teams.findIndex(t => t.id === serverTeam.id);
            let localTeam;
            
            if (localTeamIndex === -1) {
                // Team doesn't exist locally - create it
                log(`📥 Downloading team: ${serverTeam.name} (${serverTeam.id})`, {
                    teamSymbol: serverTeam.teamSymbol,
                    iconUrl: iconForLog(serverTeam.iconUrl)
                });
                
                // Create a new Team object
                localTeam = new Team(serverTeam.name, [], serverTeam.id);
                localTeam.createdAt = serverTeam.createdAt || new Date().toISOString();
                localTeam.updatedAt = serverTeam.updatedAt || localTeam.createdAt;
                localTeam.playerIds = serverTeam.playerIds || [];
                localTeam.lines = serverTeam.lines || [];
                
                // Phase 6b: Restore team identity fields
                localTeam.teamSymbol = serverTeam.teamSymbol || null;
                localTeam.iconUrl = serverTeam.iconUrl || null;

                // Set tagging fields (default off/empty when server predates them)
                localTeam.setsEnabled = !!serverTeam.setsEnabled;
                localTeam.sets = {
                    offensive: serverTeam.sets?.offensive || [],
                    defensive: serverTeam.sets?.defensive || [],
                };
                localTeam.viewerStatsLevel = serverTeam.viewerStatsLevel || null;
                localTeam.squadNames = serverTeam.squadNames || null;

                // If server has embedded roster data, deserialize it
                if (serverTeam.teamRoster && serverTeam.teamRoster.length > 0) {
                    localTeam.teamRoster = serverTeam.teamRoster.map(p => deserializePlayer(p));
                }

                // Add to local teams array
                teams.push(localTeam);
                syncedCount++;
                
            } else {
                // Team exists locally - check if server version is newer
                localTeam = teams[localTeamIndex];
                const serverUpdated = new Date(serverTeam.updatedAt || 0);
                const localUpdated = new Date(localTeam.updatedAt || 0);
                
                // Debug: Log what we received from server
                log(`📥 Server team data for ${serverTeam.name}:`, {
                    teamSymbol: serverTeam.teamSymbol,
                    iconUrl: iconForLog(serverTeam.iconUrl),
                    serverUpdated: serverTeam.updatedAt,
                    localUpdated: localTeam.updatedAt
                });
                
                // Check if server has identity fields that local is missing
                const localMissingIdentity = (
                    (!localTeam.teamSymbol && serverTeam.teamSymbol) ||
                    (!localTeam.iconUrl && serverTeam.iconUrl)
                );
                
                if (answerMayPredateChange('team', serverTeam.id, askedAt)) {
                    // Taking this over would undo the change on this device,
                    // and the next upload would carry the loss to the server:
                    // a player just added was gone from the stored team.
                    passOver(`team ${serverTeam.name}`);
                } else if (serverUpdated > localUpdated) {
                    log(`🔄 Updating team: ${serverTeam.name} (server is newer)`);
                    
                    // Update local team with server data
                    localTeam.name = serverTeam.name;
                    localTeam.updatedAt = serverTeam.updatedAt;
                    localTeam.playerIds = serverTeam.playerIds || localTeam.playerIds;
                    localTeam.lines = serverTeam.lines || localTeam.lines;
                    
                    // Phase 6b: Update team identity fields
                    localTeam.teamSymbol = serverTeam.teamSymbol || null;
                    localTeam.iconUrl = serverTeam.iconUrl || null;

                    // Set tagging fields follow the same server-newer rule
                    localTeam.viewerStatsLevel = serverTeam.viewerStatsLevel || null;
                    localTeam.squadNames = serverTeam.squadNames || null;
                    localTeam.setsEnabled = !!serverTeam.setsEnabled;
                    localTeam.sets = {
                        offensive: serverTeam.sets?.offensive || [],
                        defensive: serverTeam.sets?.defensive || [],
                    };
                    
                    // Update roster if provided
                    if (serverTeam.teamRoster && serverTeam.teamRoster.length > 0) {
                        localTeam.teamRoster = serverTeam.teamRoster.map(p => deserializePlayer(p));
                    }
                    
                    updatedCount++;
                } else if (localMissingIdentity) {
                    // Timestamps equal/local newer, but server has identity fields we're missing
                    log(`🔄 Updating team: ${serverTeam.name} (filling missing identity fields)`);
                    
                    if (!localTeam.teamSymbol && serverTeam.teamSymbol) {
                        localTeam.teamSymbol = serverTeam.teamSymbol;
                    }
                    if (!localTeam.iconUrl && serverTeam.iconUrl) {
                        localTeam.iconUrl = serverTeam.iconUrl;
                    }
                    
                    updatedCount++;
                } else {
                    log(`⏭️ Skipping team ${serverTeam.name}: local is same or newer`);
                }
            }
            
            // Always fetch players for this team to check for updates
            if (localTeam) {
                try {
                    const playersAskedAt = performance.now();
                    const playersResponse = await authFetch(`${API_BASE_URL}/api/teams/${serverTeam.id}/players`);
                    if (playersResponse.ok) {
                        const playersData = await playersResponse.json();
                        const serverPlayers = playersData.players || [];
                        
                        if (serverPlayers.length > 0) {
                            let teamPlayersUpdated = 0;
                            const serverIds = new Set(serverPlayers.map(p => p.id));

                            // Merge players - add new ones, update existing ones
                            for (const serverPlayer of serverPlayers) {
                                let existingIndex = localTeam.teamRoster.findIndex(p => p.id === serverPlayer.id);

                                if (existingIndex === -1
                                        && wasTakenOffHere(serverTeam.id, serverPlayer.id)
                                        && answerMayPredateChange('team', serverTeam.id, playersAskedAt)) {
                                    // Taken off here, and the answer can be
                                    // from before that: not somebody another
                                    // coach has added.
                                    passOver(`player ${serverPlayer.name}`);
                                    continue;
                                }

                                if (existingIndex === -1) {
                                    // Matching strictly by id would append a
                                    // duplicate of somebody who is here under
                                    // another one.
                                    const same = samePersonHere(localTeam.teamRoster, serverPlayer, serverIds);
                                    if (same) {
                                        existingIndex = localTeam.teamRoster.indexOf(same);
                                        adoptStoredId(localTeam, same, serverPlayer.id);
                                        teamPlayersUpdated++;
                                    }
                                }

                                if (existingIndex === -1) {
                                    // New player - add to roster
                                    const player = deserializePlayer(serverPlayer);
                                    localTeam.teamRoster.push(player);
                                    teamPlayersUpdated++;
                                } else {
                                    // Existing player - update if server is newer
                                    const existingPlayer = localTeam.teamRoster[existingIndex];
                                    const serverPlayerUpdated = new Date(serverPlayer.updatedAt || 0);
                                    const localPlayerUpdated = new Date(existingPlayer.updatedAt || 0);
                                    
                                    if (serverPlayerUpdated > localPlayerUpdated) {
                                        if (answerMayPredateChange('player', serverPlayer.id, playersAskedAt)) {
                                            passOver(`player ${serverPlayer.name}`);
                                            continue;
                                        }

                                        // Preserve local stats that aren't synced
                                        const localStats = {
                                            totalPointsPlayed: existingPlayer.totalPointsPlayed,
                                            consecutivePointsPlayed: existingPlayer.consecutivePointsPlayed,
                                            pointsPlayedPreviousGames: existingPlayer.pointsPlayedPreviousGames,
                                            totalTimePlayed: existingPlayer.totalTimePlayed,
                                            completedPasses: existingPlayer.completedPasses,
                                            turnovers: existingPlayer.turnovers,
                                            goals: existingPlayer.goals,
                                            assists: existingPlayer.assists,
                                            pointsWon: existingPlayer.pointsWon,
                                            pointsLost: existingPlayer.pointsLost
                                        };
                                        
                                        const updatedPlayer = deserializePlayer(serverPlayer);
                                        // Restore local stats
                                        Object.assign(updatedPlayer, localStats);
                                        
                                        localTeam.teamRoster[existingIndex] = updatedPlayer;
                                        teamPlayersUpdated++;
                                    }
                                }
                            }
                            
                            if (teamPlayersUpdated > 0) {
                                log(`👥 Updated ${teamPlayersUpdated} players for team ${serverTeam.name}`);
                                playersCount += teamPlayersUpdated;
                            }
                            
                            // Update playerIds to match
                            localTeam.playerIds = localTeam.teamRoster.map(p => p.id);
                        }
                    } else {
                        askAgain();
                    }
                } catch (playerError) {
                    console.warn(`Failed to sync players for team ${serverTeam.name}:`, playerError);
                    askAgain();
                }
            }
        }
        
        // Save to local storage if we made changes
        if (syncedCount > 0 || updatedCount > 0 || playersCount > 0) {
            if (typeof saveAllTeamsData === 'function') {
                saveAllTeamsData();
            }
            log(`✅ Synced ${syncedCount} new teams, updated ${updatedCount} teams, ${playersCount} players`);
        } else {
            log('✅ All teams and players already in sync');
        }
        
        return { 
            success: true, 
            synced: syncedCount, 
            updated: updatedCount,
            players: playersCount,
            total: serverTeams.length 
        };
        
    } catch (error) {
        console.error('❌ Failed to sync user teams:', error);
        askAgain();
        return { success: false, error: error.message };
    }
}

// =============================================================================
// Auto-Sync Polling Functions
// =============================================================================

// Last known sync state from server
let lastSyncCheck = {
    teamCount: 0,
    playerCount: 0,
    latestUpdate: null,
    latestPlayerUpdate: null
};

// Auto-sync interval ID
// "Subscribed to the shared tick", not an interval handle — the cadence lives
// in utils/powerPolicy.js's schedule now.
let autoSyncRunning = false;

/**
 * Check if there are updates on the server that need to be synced.
 * This is a lightweight check that only fetches counts/timestamps.
 * @returns {Promise<boolean>} True if updates are available
 */
async function checkForUpdates() {
    if (!isOnline) {
        return false;
    }
    
    // Check if user is authenticated
    if (!window.breakside?.auth?.isAuthenticated?.()) {
        return false;
    }
    
    try {
        const response = await authFetch(`${API_BASE_URL}/api/auth/sync-check`);
        
        if (!response.ok) {
            return false;
        }
        
        const serverState = await response.json();
        
        // Compare with last known state
        const hasUpdates = (
            serverState.teamCount !== lastSyncCheck.teamCount ||
            serverState.playerCount !== lastSyncCheck.playerCount ||
            serverState.latestUpdate !== lastSyncCheck.latestUpdate ||
            serverState.latestPlayerUpdate !== lastSyncCheck.latestPlayerUpdate
        );
        
        if (hasUpdates) {
            log('🔔 Updates detected on server:', {
                teams: `${lastSyncCheck.teamCount} → ${serverState.teamCount}`,
                players: `${lastSyncCheck.playerCount} → ${serverState.playerCount}`,
                lastUpdate: serverState.latestUpdate,
                lastPlayerUpdate: serverState.latestPlayerUpdate
            });
            
            // Update last known state
            lastSyncCheck = {
                teamCount: serverState.teamCount,
                playerCount: serverState.playerCount,
                latestUpdate: serverState.latestUpdate,
                latestPlayerUpdate: serverState.latestPlayerUpdate
            };
            
            return true;
        }
        
        return false;
        
    } catch (error) {
        console.warn('Failed to check for updates:', error);
        return false;
    }
}

/**
 * Subscribe to automatic sync polling.
 *
 * Doesn't own a timer: the pass below runs on the power manager's shared base
 * tick, at the Cloud refresh interval (default 10s) as before.
 */
function startAutoSync() {
    if (autoSyncRunning) {
        return; // Already running
    }

    log('🔄 Starting auto-sync polling...');

    // Initialize last known state from local data
    lastSyncCheck.teamCount = teams.length;
    lastSyncCheck.playerCount = teams.reduce((sum, t) => sum + (t.teamRoster?.length || 0), 0);

    autoSyncRunning = true;
}

/**
 * One auto-sync pass — the body of the old interval, unchanged.
 */
async function autoSyncOnce() {
    // Only check if we're online and authenticated
    if (!isOnline || !window.breakside?.auth?.isAuthenticated?.()) {
        return;
    }
    
    // Don't poll during active game (to avoid interference). What another
    // coach adds to the team arrives all the same (followStoredTeam).
    if (typeof currentGame === 'function') {
        try {
            const game = currentGame();
            if (game && !game.gameEndTimestamp) {
                return; // Game in progress, skip auto-sync
            }
        } catch (e) {
            // No current game, continue
        }
    }
    
    try {
        const hasUpdates = await checkForUpdates();
        
        if (hasUpdates) {
            log('📥 Auto-syncing due to detected updates...');
            const result = await syncUserTeams();
            
            if (result.success) {
                // Data→UI notifications: late-bound back-edges (teams/* UI
                // lives "above" this layer); see ARCHITECTURE.md § ES
                // modules — the window shims at the owners are kept.
                // Refresh the team selection screen if visible
                if (document.getElementById('selectTeamScreen')?.style.display !== 'none') {
                    if (typeof window.showSelectTeamScreen === 'function') {
                        window.showSelectTeamScreen();
                    }
                }

                // Refresh the roster screen if visible
                if (document.getElementById('teamRosterScreen')?.style.display !== 'none') {
                    if (typeof window.updateTeamRosterDisplay === 'function') {
                        window.updateTeamRosterDisplay({ keepTicks: true });
                    }
                }

                // Update sync status display
                if (typeof window.updateSyncStatusDisplay === 'function') {
                    window.updateSyncStatusDisplay();
                }
            }
        }
    } catch (error) {
        console.warn('Auto-sync check failed:', error);
    }
}

// Driven by the power manager's shared base tick, so this lands on the same
// moment as the other out-of-game polls and shares one radio wake rather than
// poking it at whatever offset this module happened to start at. The cadence
// is still the Cloud refresh interval — it just lives in the schedule now
// (utils/powerPolicy.js § loopPeriods).
document.addEventListener('breakside:power-tick', (e) => {
    if (!autoSyncRunning) return;
    if (!e.detail?.due?.includes('autoSync')) return;
    window.powerLog?.countWakeup?.('autoSync');
    autoSyncOnce();
});

/**
 * Stop automatic sync polling.
 */
function stopAutoSync() {
    if (autoSyncRunning) {
        autoSyncRunning = false;
        log('⏹️ Stopped auto-sync polling');
    }
}

// Power plan: pause background sync while the page is hidden. Deliberately NOT
// gated on being in a game — the loop already skips its own body while a game
// is live, and that in-callback guard is what correctly keeps syncing in the
// window after a game ends but before the coach leaves the game screen.
//
// Resume restores only what the power manager itself suspended. Sign-out
// (auth/auth.js) also calls stopAutoSync(), and a plain "plan says true ->
// start" would quietly resurrect the loop for a signed-out user on their next
// app switch.
//
// A DOM event rather than an import: this file is the data layer and cannot
// import upward into utils/ (ARCHITECTURE.md § Module Loading).
let autoSyncSuspendedByPower = false;

document.addEventListener('breakside:power-plan', (e) => {
    const plan = e.detail?.plan;
    if (!plan) return;

    if (plan.autoSync) {
        if (autoSyncSuspendedByPower) {
            autoSyncSuspendedByPower = false;
            startAutoSync();
        }
    } else if (autoSyncRunning) {
        autoSyncSuspendedByPower = true;
        stopAutoSync();
    }
});

// =============================================================================
// Full Sync Functions
// =============================================================================

/**
 * Sync all local data to the cloud
 * Processes in dependency order: players → teams → games
 */
async function syncAllData() {
    if (!isOnline) {
        log('📴 Cannot sync: Offline');
        return { success: false, error: 'Offline' };
    }
    
    log('🔄 Starting full sync...');
    
    try {
        // Process sync queue (already ordered by type)
        await processSyncQueue();
        
        const pendingCounts = getPendingSyncCount();
        const totalPending = pendingCounts.player + pendingCounts.team + pendingCounts.event + pendingCounts.game;
        
        if (totalPending === 0) {
            log('✅ Full sync complete');
            return { success: true, synced: syncQueue.length };
        } else {
            log(`⚠️ Sync incomplete: ${totalPending} items pending`);
            return { success: false, pending: pendingCounts };
        }
    } catch (error) {
        console.error('❌ Sync failed:', error);
        return { success: false, error: error.message };
    }
}

/**
 * Pull latest data from cloud and merge with local
 * @returns {Promise<object>} Pull result with counts
 */
async function pullFromCloud() {
    if (!isOnline) {
        log('📴 Cannot pull: Offline');
        return { success: false, error: 'Offline' };
    }
    
    log('📥 Pulling from cloud...');
    
    try {
        const [players, teams, games] = await Promise.all([
            listCloudPlayers(),
            listCloudTeams(),
            listServerGames()
        ]);
        
        log(`📥 Pulled ${players.length} players, ${teams.length} teams, ${games.length} games`);
        
        return {
            success: true,
            players: players,
            teams: teams,
            games: games
        };
    } catch (error) {
        console.error('❌ Pull failed:', error);
        return { success: false, error: error.message };
    }
}

/**
 * Get sync status information
 * @returns {object} Sync status
 */
function getSyncStatus() {
    const pendingCounts = getPendingSyncCount();
    return {
        isOnline: isOnline,
        isSyncing: isSyncing,
        pendingCount: syncQueue.length,
        pendingByType: pendingCounts,
        localPlayersCount: Object.keys(localPlayers).length,
        localTeamsCount: Object.keys(localTeams).length,
        localGamesCount: Object.keys(localGames).length
    };
}

/**
 * Check if we're currently online
 * @returns {boolean}
 */
function checkIsOnline() {
    return isOnline;
}

/**
 * How many sync items are currently quarantined (see quarantineSyncItem).
 *
 * Deliberately not folded into getSyncStatus(): that runs on every sync-status
 * render, and this parses up to 50 whole entity payloads out of localStorage.
 * The callers are the sign-out / clear-cache paths, which ask once.
 *
 * @returns {number} 0 when the list is absent, empty, or unreadable.
 */
function getDeadLetterCount() {
    try {
        const parsed = JSON.parse(localStorage.getItem(DEAD_LETTER_KEY) || '[]');
        return Array.isArray(parsed) ? parsed.length : 0;
    } catch (e) {
        console.warn('Failed to read the quarantined sync list:', e);
        return 0;
    }
}

// =============================================================================
// Clear Local Sync Data (for sign out)
// =============================================================================

/**
 * Clear all local sync data from memory and storage.
 * Called on sign out to prevent data leaking between accounts.
 */
function clearSyncData() {
    log('Clearing sync data...');
    
    // Clear in-memory caches
    syncQueue = [];
    localPlayers = newIdTable();
    localTeams = newIdTable();
    localGames = newIdTable();
    lastStoredAt.clear();
    takenOffHere.clear();
    teamsErasedHere.clear();
    teamStampsSeen.clear();
    
    // Clear from localStorage. The dead-letter list is part of this: each
    // quarantined entry is a full team/player/game payload — precisely the
    // data a coach believed never reached the cloud — and leaving it behind
    // made "sign out" a lie on a shared device.
    localStorage.removeItem(SYNC_QUEUE_KEY);
    localStorage.removeItem(LOCAL_PLAYERS_KEY);
    localStorage.removeItem(LOCAL_TEAMS_KEY);
    localStorage.removeItem(LOCAL_GAMES_KEY);
    localStorage.removeItem(DEAD_LETTER_KEY);

    log('Sync data cleared');
}

// =============================================================================
// Exports
// =============================================================================

// Sync queue access (for the pending-sync dialog in teams/syncStatusUI.js)
function getSyncQueueItems() { return syncQueue.slice(); }
function clearSyncQueue() {
    syncQueue = [];
    saveSyncQueue();
}

// window survivor: late-bound back-edge hook (called by store/storage.js
// saveAllTeamsData — storage evaluates before this file; importing from here
// would create a storage↔sync eval-time cycle)
window.syncGameToCloud = syncGameToCloud;
// window survivor: late-bound back-edge hook (called window-qualified by
// game/gameLogic.js)
window.generateGameId = generateGameId;

// window survivors: late-bound back-edge hooks called by auth/auth.js
// (sign-in/sign-out flows) — auth evaluates before this file and cannot
// import from it without reordering evaluation.
window.syncUserTeams = syncUserTeams;
// window survivor: late-bound back-edge hook (called by auth/auth.js)
window.startAutoSync = startAutoSync;
// window survivor: late-bound back-edge hook (called by auth/auth.js)
window.stopAutoSync = stopAutoSync;
// window survivor: late-bound back-edge hook (called by auth/auth.js on sign-out)
window.clearSyncData = clearSyncData;

// --- ES-module exports ---
export {
    getApiBaseUrl, API_BASE_URL, authFetch,
    loadSyncQueue, saveSyncQueue, addToSyncQueue, getPendingSyncCount,
    hasPendingSync, isOfflineError, quarantineSyncItem, processSyncQueue,
    clearLocalOnlyFlag,
    createPlayerOffline, syncPlayerToCloud, loadPlayerFromCloud,
    listCloudPlayers, deletePlayerFromCloud,
    createTeamOffline, syncTeamToCloud, loadTeamFromCloud,
    followStoredTeam, lookAtStoredTeam,
    listCloudTeams, deleteTeamFromCloud,
    syncEventToCloud, createEventOnCloud, updateEventOnCloud,
    deleteEventFromCloud, listTeamEvents, getEventFromCloud, updateGamePhase,
    generateGameId, createGameOffline, prepareGameForSync, syncGameToCloud,
    listServerGames, loadGameFromCloud,
    fetchGameStamp,
    refreshPendingLineFromCloud, refreshGameStateFromCloud, deleteGameFromCloud,
    patchScrimmageGame, endGameOnCloud,
    syncUserTeams, checkForUpdates, startAutoSync, stopAutoSync,
    syncAllData, pullFromCloud, getSyncStatus, checkIsOnline, clearSyncData,
    getSyncQueueItems, clearSyncQueue, getDeadLetterCount, DEAD_LETTER_KEY,
    purgeErasedPlayerFromSync, purgeErasedTeamFromSync,
};
