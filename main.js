/********************************************************************
 * Breakside PWA - Main Application Entry Point                     *
 ********************************************************************
 *
 *   File Structure Map
 *
 *   breakside/
 *   ├── store/                   # Data layer
 *   │   ├── models.js           # Data structure definitions (Player, Game, Team, Point, Possession, Event classes)
 *   │   ├── scrimmage.js        # Intrasquad scrimmages: dealing squads, grouping the two squad-games (pure)
 *   │   ├── storage.js          # Serialization/deserialization, local storage, shared app state
 *   │   └── sync.js             # Server sync + offline queue
 *   │
 *   ├── utils/                   # Utility functions
 *   │   ├── appAddress.js       # The app runs only at the root of its site (the first import)
 *   │   ├── landingHop.js       # Leaving for the landing page, and noticing a hop that came straight back
 *   │   ├── signInReturn.js     # What a sign-in left in the address: a session to take or not, or a failure to tell
 *   │   ├── helpers.js          # Pure utility functions and current state accessors
 *   │   ├── eventStats.js       # Player/team stats from game events (id-keyed)
 *   │   ├── gameFlow.js         # Score margin by point, runs, leads, halves (pure)
 *   │   └── connections.js      # Thrower→receiver pair counts (pure)
 *   │
 *   ├── screens/                 # Screen management
 *   │   └── navigation.js       # Screen navigation and state management
 *   │
 *   ├── teams/                   # Team management
 *   │   ├── teamList.js         # Team/game/event list rendering, team CRUD, join/create dialogs
 *   │   ├── eventDialogs.js     # Event creation/settings dialogs, event-game start flow
 *   │   ├── scrimmageDialogs.js # New Scrimmage dialog; creates the two linked squad-games
 *   │   ├── scrimmageStats.js   # Scrimmage Stats screen (stats over a team's scrimmages)
 *   │   ├── syncStatusUI.js     # Sync status indicator, full-refresh, pending-sync dialog
 *   │   ├── activeGamePolling.js # Active-game polling and teams-screen auto-refresh
 *   │   ├── accountDeletion.js  # Account section + delete-account preview/confirm dialog
 *   │   ├── accountPassword.js  # Change-password dialog; also where the reset-link lands
 *   │   ├── erasure.js          # Permanent erasure of a player or team: preview/confirm dialog
 *   │   ├── erasureNotes.js     # What the receipt of a team erase says about players it left (pure)
 *   │   └── rosterManagement.js # Roster display, player management, and line management
 *   │
 *   ├── game/                    # Game core logic
 *   │   ├── gameLogic.js        # Game initialization, scoring, and undo functionality
 *   │   ├── pointManagement.js  # Point creation, timing, and transitions
 *   │   └── gameScreen.js       # Panel-based in-game UI
 *   │
 *   ├── playByPlay/              # Play-by-play dialogs
 *   │   ├── scoreAttribution.js # Score attribution dialog (thrower/receiver)
 *   │   ├── keyPlayDialog.js    # Key play dialog for recording important events
 *   │   └── pullDialog.js       # Pull dialog for defensive points
 *   │
 *   ├── ui/                      # UI update functions
 *   │   ├── activePlayersDisplay.js # Line-tab helpers (running scores); table itself lives in game/selectLine.js
 *   │   ├── eventLogDisplay.js   # Event log management and display
 *   │   ├── gameFlowChart.js     # Game Flow chart + Connections block on the Review screen
 *   │   ├── summarySections.js   # Collapsible Review-screen sections, remembered per device
 *   │   ├── exportDialog.js      # The Export dialog behind every Export button
 *   │   ├── feedbackDialog.js    # Give Feedback dialog (app menu); emails the support inbox via the API
 *   │   └── buttonLayout.js      # UI consistency functions (button width matching)
 *   │
 *   ├── main.js                  # Application bootstrap (~200 lines)
 *   │                            # - Service worker registration
 *   │                            # - App initialization
 *   │                            # - Simple mode toggle coordination
 *   │                            # - Module coordination
 *   │
 *   ├── index.html              # Main HTML with module script tags
 *   ├── css/*.css              # Application styles (tokens + per-concern files)
 *   ├── manifest.json           # PWA manifest
 *   └── service-worker.js       # Service worker for offline functionality
 *
 ************************************************************************/

// The full app module graph, imported in the pre-ESM <script>-tag order so
// top-level side effects (state init, DOM wiring) keep their historical
// relative ordering. Add new files here at their layer's position — see
// ARCHITECTURE.md § Module Loading. Names imported here are the ones main.js
// itself calls; bare `import './x.js'` lines are order-keeping side-effect
// imports.
//
// FIRST, before every other module: the app runs only at the root of its
// site. At any other path this module sends the page there and throws, and a
// module that throws stops all the ones below it from being evaluated. Keep
// it the first import (tests/unit/appAddress.test.mjs does).
import './utils/appAddress.js';
import { log } from './utils/logger.js';
// First: renames legacy `ultistats_` localStorage keys onto `breakside_`.
// Must precede every module that reads them (auth.js, sync.js).
import './store/storageKeyMigration.js';
import './auth/config.js';
import './auth/signOutBackup.js';
import './auth/deviceData.js';
import './auth/captcha.js';
import './auth/auth.js';
import './auth/loginScreen.js';
import './store/models.js';
import './store/pendingLineLogic.js';
import './store/authFetchLogic.js';
import './store/syncQueuePolicy.js';
import './store/teamMerge.js';
import './store/pointTimerNormalizer.js';
import './store/gameInfo.js';
import './store/localTeamView.js';
import './store/teamListPrefs.js';
import './store/syncConflicts.js';
import './store/playMark.js';
import './store/roles.js';
// Two leaves for every module that builds markup: the one escaper, and the
// click registry for controls in generated markup (ARCHITECTURE.md § Markup
// and text).
import './utils/escapeHtml.js';
import './utils/actions.js';
// And one for every table keyed by an id that came from a document.
import './utils/idTable.js';
import './utils/helpers.js';
import './utils/changeStamp.js';
import './utils/otherCopies.js';
import './utils/qrCode.js';
import './utils/diagnosticSurface.js';
import './utils/apiOrigin.js';
import { currentTeam } from './store/storage.js';
import './store/sync.js';
import './settings/advancedSettings.js';
// After advancedSettings (it reads the same store) and before any UI module,
// so the resolved theme is in place before anything measures or paints.
import './utils/theme.js';
import './utils/powerPolicy.js';
import './utils/gameTabPolicy.js';
import './utils/powerManager.js';
import './utils/powerLog.js';
import './utils/wakeLockManager.js';
import './utils/statAccumulator.js';
import './utils/eventStats.js';
import './utils/gameRoster.js';
import './utils/gameFlow.js';
import './utils/connections.js';
import './utils/gameLogRenderer.js';
import './utils/possessionSets.js';
import './utils/tableSort.js';
import './utils/lineRosterSort.js';
import './utils/statsHelp.js';
import './utils/statsLevel.js';
import './utils/statsColumns.js';
import './utils/funStats.js';
import './utils/statsAudience.js';
import './utils/eventShare.js';
import './utils/exportWorkbook.js';
import './utils/xlsxExport.js';
import './utils/sheetsExport.js';
// Evaluated before anything can show a screen, so its breakside:screen-shown
// listener never misses the first navigation.
import { dismissSplash } from './ui/splashScreen.js';
import './ui/activePlayersDisplay.js';
import './ui/eventLogDisplay.js';
import './ui/setPicker.js';
import './ui/longPress.js';
import './ui/gameFlowChart.js';
import './ui/summarySections.js';
import './ui/exportDialog.js';
import { showFeedbackDialog } from './ui/feedbackDialog.js';
import './ui/funStatsView.js';
import { matchButtonWidths } from './ui/buttonLayout.js';
import { isGameScreenVisible } from './ui/panelSystem.js';
import { showScreen, showEditRosterScreen, showEditRosterSubscreen } from './screens/navigation.js';
import './teams/rosterRowHelpers.js';
import { updateTeamRosterDisplay } from './teams/rosterManagement.js';
import { showChangePasswordDialog } from './teams/accountPassword.js';
import './teams/accountDeletion.js';
import './teams/erasureNotes.js';
import './teams/erasure.js';
import { showSelectTeamScreen, findCloudTeam, selectCloudTeam } from './teams/teamList.js';
import './teams/eventDialogs.js';
import './teams/scrimmageDialogs.js';
import './teams/scrimmageStats.js';
import { showConnectionInfo } from './teams/syncStatusUI.js';
import './teams/activeGamePolling.js';
import { showTeamSettingsScreen } from './teams/teamSettings.js';
import './teams/mailAddressInput.js';
import './teams/mailSearch.js';
import './teams/mailDelivery.js';
import './teams/mailReasons.js';
import { showTeamMailScreen } from './teams/teamMail.js';
import './teams/eventRoster.js';
import { getGameSummaryBackTarget } from './teams/gameSummary.js';
// Share-link guest sessions (/view/<hash>): checked first in initializeApp.
import './teams/shareEventScreen.js';
import { matchShareRoute, startShareGuest } from './teams/shareGuest.js';
// Deep links into the signed-in app (/?open=mail&team=<id>, from the held-mail notice).
import { parseDeepLink, stripDeepLink } from './utils/deepLink.js';
import { leaveForLanding, cameBackFromLanding, addressWithoutHopMark } from './utils/landingHop.js';
import { readSignInReturn, settleSignInReturn, addressWithoutSignInResult } from './utils/signInReturn.js';
import './game/genderRatioDropdown.js';
import './game/pointStats.js';
import './game/undoLogic.js';
import './game/pointManagement.js';
import { appVersion } from './game/gameLogic.js';
import './game/controllerState.js';
import './game/scrimmageVariations.js';
import './game/shareGame.js';
import './ui/hints.js';
import './ui/standbyScreen.js';
import './ui/standbyTimer.js';
import './game/gameScreenPanels.js';
import './game/gameScreenEvents.js';
import './game/clockStoppedToast.js';
import './game/gameTimer.js';
import './game/selectLine.js';
import './game/gameScreenSync.js';
import { initializeScoreAttributionDialog } from './playByPlay/scoreAttribution.js';
import { initializeKeyPlayDialog } from './playByPlay/keyPlayDialog.js';
import { initializePullDialog } from './playByPlay/pullDialog.js';
import './playByPlay/eventAmend.js';
import './playByPlay/pbpPossession.js';
import './playByPlay/fullPbp.js';
import './playByPlay/fieldPbp.js';
import './playByPlay/replayEdit.js';
import './playByPlay/replayNarrator.js';
import './playByPlay/replayView.js';
// narration/eventBus.js converted with C7 (the playByPlay layer imports it);
// evaluating it here — earlier than its old tag position after the pbp files —
// is harmless: its top level only builds the namespace object.
import './narration/eventBus.js';
// Pure leaf (no imports, no DOM) — the engine imports it for the toast text
// that explains why an event wasn't recorded.
import './narration/dropReasons.js';
// Pure leaf as well: the per-utterance transcript the session keeps, and
// what its stop() waits on.
import './narration/transcriptItems.js';
import './narration/refusalWords.js';
import './narration/realtimeSession.js';
import { narrationEngine } from './narration/narrationEngine.js';
import './narration/transcriptDisplay.js';
// lineupNarration before micButton: the FAB imports it to route Line-tab
// presses, so it evaluates first either way — list it in the real order.
import './narration/rosterNarration.js';
import './narration/lineupNarration.js';
import './narration/squadNarration.js';
import './narration/micButton.js';
// Opt-in, device-local clip capture; a leaf consumer of the session, the
// bus and both narration surfaces, so it goes last in the narration block.
import './narration/clipRecorder.js';

// Skip the service worker during local development (localhost / 127.0.0.1).
// Its offline precache otherwise serves stale JS/CSS across edits, so source
// changes appear to have no effect until a manual cache purge. On localhost we
// also proactively unregister any SW + clear its caches left over from a prior
// session. Production and staging register it normally for offline support.
const SW_DISABLED_HOSTS = ['localhost', '127.0.0.1'];
const swDisabledForDev = SW_DISABLED_HOSTS.includes(location.hostname);

if ('serviceWorker' in navigator && swDisabledForDev) {
    navigator.serviceWorker.getRegistrations()
        .then(regs => regs.forEach(r => r.unregister()))
        .catch(() => {});
    if (window.caches && caches.keys) {
        caches.keys().then(keys => keys.forEach(k => caches.delete(k))).catch(() => {});
    }
    log('Service Worker: disabled on localhost (dev)');
}

/**
 * Whether it's unsafe to auto-reload the page right now — i.e. a game is on
 * screen or narration is recording/connecting, where a reload would drop
 * unsaved in-memory state and the live narration socket. Used to gate the
 * service-worker update reload below.
 */
function isReloadUnsafe() {
    try {
        if (narrationEngine && typeof narrationEngine.getPhase === 'function'
            && narrationEngine.getPhase() !== 'idle') {
            return true;
        }
        if (typeof isGameScreenVisible === 'function' && isGameScreenVisible()) {
            return true;
        }
    } catch (_) {
        // Be conservative but never throw from inside a SW lifecycle callback.
    }
    return false;
}

if ('serviceWorker' in navigator && !swDisabledForDev) {
    // Whether this page is already controlled by a SW at load time. A
    // controllerchange while we started uncontrolled is the first-visit
    // activation (clients.claim() on initial install), NOT an update — reloading
    // for that would be a spurious refresh, so we ignore that case below.
    const hadControllerAtLoad = !!navigator.serviceWorker.controller;
    let reloadingForUpdate = false;

    // A new service worker has taken control (an update activated). controllerchange
    // is the correct signal for "new version is now live" — more reliable than the
    // installing worker's statechange. Reload so the page runs the new assets, but
    // never mid-game/mid-recording where the reload would lose data.
    navigator.serviceWorker.addEventListener('controllerchange', () => {
        if (reloadingForUpdate) return;
        if (!hadControllerAtLoad) return;  // first-visit claim, not an update
        if (isReloadUnsafe()) {
            log('Service Worker: update ready, deferring reload (game/recording active)');
            // window survivor: main.js bootstrap global (read by teams/syncStatusUI.js)
            window.__breaksideUpdatePending = true;
            return;
        }
        reloadingForUpdate = true;
        log('Service Worker: new version activated, reloading');
        window.location.reload();
    });

    window.addEventListener('load', () => {
        navigator.serviceWorker
            .register('./service-worker.js')
            .then(reg => {
                log('Service Worker: Registered');

                // Store registration globally for manual update checks
                // window survivor: main.js bootstrap global (read by teams/syncStatusUI.js)
                window.swRegistration = reg;

                // Check for updates immediately
                reg.update().catch(err => log('SW update check failed:', err));

                // Check for updates periodically (every 5 minutes while app is open)
                setInterval(() => {
                    reg.update().catch(err => log('SW update check failed:', err));
                }, 5 * 60 * 1000);

                // Log when a new worker is found; the actual reload is handled by
                // the controllerchange listener above (gated on isReloadUnsafe()).
                reg.addEventListener('updatefound', () => {
                    log('Service Worker: Update found, installing...');
                });
            })
            .catch(err => log(`Service Worker Error: ${err}`));
    });
}

/**
 * Check for app updates by fetching the latest version.json from server
 * @returns {Promise<{hasUpdate: boolean, currentBuild: string, latestBuild: string}>}
 */
async function checkForAppUpdate() {
    try {
        // Fetch with cache-busting to get the latest version
        const response = await fetch('./version.json?t=' + Date.now());
        if (!response.ok) {
            return { hasUpdate: false, error: 'Failed to fetch version' };
        }
        const serverVersion = await response.json();

        const currentBuild = window.APP_BUILD || 'unknown';
        const latestBuild = serverVersion.build || 'unknown';

        // Check build number change (production commits)
        const buildChanged = currentBuild !== latestBuild && latestBuild !== 'unknown';

        // Check deploy stamp change (staging deploys without a commit)
        const currentStamp = window.APP_DEPLOY_STAMP || null;
        const latestStamp = serverVersion.deployStamp || null;
        const stampChanged = latestStamp && currentStamp !== latestStamp;

        return {
            hasUpdate: buildChanged || stampChanged,
            currentBuild,
            latestBuild: stampChanged && !buildChanged ? `${latestBuild} (redeployed)` : latestBuild,
            version: serverVersion.version
        };
    } catch (error) {
        console.error('Error checking for updates:', error);
        return { hasUpdate: false, error: error.message };
    }
}

/**
 * Force an app update by triggering service worker update and reload
 */
async function forceAppUpdate() {
    if (!window.swRegistration) {
        alert('Service worker not available. Try refreshing the page.');
        return;
    }

    // The *automatic* service-worker reload defers while a game is on screen or
    // narration is recording (see the controllerchange handler above). This
    // manual path had no such guard and would reload mid-point. Recorded events
    // are already on disk (saveAllTeamsData runs on every change), but the
    // reload still drops uncommitted in-memory state and the narration socket —
    // so ask rather than act.
    //
    // Note the wording: nothing re-tries the reload when the game ends
    // (__breaksideUpdatePending is set but never read), so the honest promise is
    // "next time you open the app", not "automatically later".
    if (isReloadUnsafe()) {
        const proceed = confirm(
            'A game is in progress (or narration is recording).\n\n' +
            'Updating reloads the app. Recorded events are saved, but anything ' +
            'not yet committed in the current point will be lost, and you\'ll ' +
            'need to rejoin the game from the Teams screen.\n\n' +
            'The update will be applied next time you open the app.\n\n' +
            'Update now anyway?'
        );
        if (!proceed) return;
    }

    try {
        // Force the service worker to check for updates
        await window.swRegistration.update();
        
        // Clear all caches
        const cacheNames = await caches.keys();
        await Promise.all(cacheNames.map(name => caches.delete(name)));
        
        // Reload the page to get the new version. (The legacy reload(true)
        // forced-reload argument is a no-op in modern browsers; the cache clear
        // above is what actually refreshes assets.)
        window.location.reload();
    } catch (error) {
        console.error('Error forcing update:', error);
        alert('Update failed: ' + error.message);
    }
}

// window survivor: main.js bootstrap globals — consumed by teams/syncStatusUI.js
// via window (main.js is the module entry; nothing may import from it).
window.checkForAppUpdate = checkForAppUpdate;
// window survivor: main.js bootstrap global (see above)
window.forceAppUpdate = forceAppUpdate;

/******************************************************************************/
/********************************** Auth Initialization ***********************/
/******************************************************************************/

// Test mode (?testMode=true) exists only for local dev / agent debug servers.
// It must be a NO-OP against production and staging, where it would otherwise
// be an auth bypass. Allow it only on localhost / 127.0.0.1.
function isTestModeAllowed() {
    return ['localhost', '127.0.0.1'].includes(location.hostname);
}

/******************************************************************************/
/********************************** Deep links ********************************/
/******************************************************************************/

// A /?open=<screen>&team=<id> link (utils/deepLink.js) is read once at boot
// and kept here and in sessionStorage: a signed-out coach bounces through
// /landing/ and comes back to a bare /, and sessionStorage is what carries
// the link across that round trip (per tab, so it never leaks to another).
const DEEP_LINK_KEY = 'breakside_deep_link';
let pendingDeepLink = null;

function stashDeepLink() {
    const link = parseDeepLink(window.location.search);
    if (!link) return;
    pendingDeepLink = link;
    try { sessionStorage.setItem(DEEP_LINK_KEY, JSON.stringify(link)); } catch (_) { /* storage off: this load only */ }
    // Out of the address bar (a reload must not re-open it), other keys kept.
    history.replaceState(null, '', window.location.pathname + stripDeepLink(window.location.search) + window.location.hash);
}

/**
 * Open the stashed link, if any, now that the team list is up: load the
 * team and land on its screen. Each link is consumed once.
 */
async function openPendingDeepLink() {
    let link = pendingDeepLink;
    pendingDeepLink = null;
    try {
        const stored = sessionStorage.getItem(DEEP_LINK_KEY);
        if (stored) {
            sessionStorage.removeItem(DEEP_LINK_KEY);
            link = link || JSON.parse(stored);
        }
    } catch (_) { /* storage off */ }
    if (!link?.teamId) return;
    log('[DeepLink] opening', link);
    const team = await findCloudTeam(link.teamId);
    if (team === undefined) return;           // could not fetch: the Teams screen is already up
    if (team === null) {
        alert('That team is not on your account.');
        return;
    }
    await selectCloudTeam(team, { landOn: 'none' });
    if (link.screen === 'mail') {
        // Email Lists sits under Team Settings; set the back chain up the
        // same way (Email Lists → Team Settings → Teams).
        showTeamSettingsScreen('selectTeamScreen');
        showTeamMailScreen();
    }
}

// Shown on the app's own sign-in screen when the landing page, where a
// visitor normally signs in, could not be loaded a moment ago.
const LANDING_UNREACHABLE_MESSAGE =
    "The home page couldn't be loaded. If you're offline, you can sign in here once you're connected again.";

// Initialize authentication
async function initializeApp() {
    // Share link (/view/<hash>): a read-only guest session for one shared
    // game — no account, no Supabase init, no team load. Decided before
    // anything else so a spectator never meets the sign-in gate.
    const shareHash = matchShareRoute();
    if (shareHash) {
        log('[Share] Guest session for share', shareHash);
        startShareGuest(shareHash);
        return;
    }

    stashDeepLink();

    // Test mode: skip Supabase auth and inject a fake session.
    // Activated via ?testMode=true URL parameter (localhost only).
    // Optional ?testUserId=<id> sets the user identity (for multi-coach tests).
    if (isTestModeAllowed() && new URLSearchParams(window.location.search).get('testMode') === 'true') {
        const params = new URLSearchParams(window.location.search);
        const testUserId = params.get('testUserId') || 'test-user';
        log('[Test] Test mode: injecting fake auth session for', testUserId);
        if (window.breakside?.auth?.enableTestMode) {
            window.breakside.auth.enableTestMode(testUserId);
        }
        showSelectTeamScreen(true);
        openPendingDeepLink().catch(e => console.warn('[DeepLink]', e));
        return;
    }

    // What a sign-in left in this page's address, and whether a session it
    // carries is taken: only as the answer to a sign-in this browser started,
    // which the Google button noted before the visitor left, and whose value
    // the answer brings back (utils/signInReturn.js). Settled once, here,
    // before the sign-in library has a client; the note is used up by it.
    let noteStorage = null;
    try { noteStorage = window.localStorage; } catch (_) { /* storage off: no note, nothing taken */ }
    const fromAddress = settleSignInReturn(
        readSignInReturn(window.location.hash, window.location.search), noteStorage, Date.now());
    // The mark of a hop to the landing page that did not arrive there
    // (utils/landingHop.js). Read once and taken off the address at once, so
    // that it describes this load only: the next one may try again.
    const backFromLanding = cameBackFromLanding(window.location);
    if (backFromLanding) {
        history.replaceState(history.state, '', addressWithoutHopMark(window.location));
    }

    // Initialize auth module
    if (window.breakside?.auth?.initializeAuth) {
        try {
            const authStarting = window.breakside.auth.initializeAuth({ sessionFromAddress: fromAddress.take });

            // The sign-in library has its client by now, and has read the
            // address, where it was given it (auth/auth.js). So what a
            // sign-in left there comes off it at once, taken or not, and not
            // after the wait: the library is asking the sign-in service about
            // the session, which can take long and can fail. The rest of the
            // query stays.
            if (fromAddress.answered) {
                history.replaceState(history.state, '', addressWithoutSignInResult(window.location.pathname, window.location.search));
            }

            // Wait for auth to initialize (async function)
            await authStarting;
            
            // Listen for auth state changes
            window.breakside.auth.onAuthStateChange(handleAuthStateChange);
            
            // Check if user is already logged in
            const loggedIn = window.breakside.auth.isAuthenticated();
            
            if (loggedIn) {
                // User is logged in, show the app
                log('User is authenticated, showing app');
                hideAuthScreenAndShowApp();
                
                // Show PWA install prompt for newly authenticated users: just
                // back from Google, or from the page that finishes a link
                // from a sign-in mail. A session in the address that was not
                // taken is no sign-in, and changes nothing here.
                if (fromAddress.take || sessionStorage.getItem('breakside_just_signed_in')) {
                    sessionStorage.removeItem('breakside_just_signed_in');
                    showPwaInstallPrompt();
                }
            } else {
                // User is not logged in
                // The landing page is where a visitor signs in, so go
                // there: unless this page is a sign-in coming back, or is
                // what came back from that very hop because the landing
                // page could not be had (utils/landingHop.js). Leaving again
                // then would only come back here again, without end.
                if (!fromAddress.answered && !backFromLanding) {
                    log('User not authenticated, redirecting to landing page');
                    leaveForLanding(window.location);
                    return;
                }
                // Either way the app's own sign-in screen is the place to
                // stay and try again.
                log(backFromLanding
                    ? 'The landing page could not be loaded, showing login'
                    : 'Auth callback but not authenticated, showing login');
                if (window.breakside?.loginScreen?.showAuthScreen) {
                    window.breakside.loginScreen.showAuthScreen();
                }
                // Say why, when a sign-in came back and signed nobody in: it
                // failed, or it was not one this browser had started. In a
                // sentence of the app's own; the address's own words are
                // never shown. A visitor who was asked about the data on
                // this device, and chose to sign out again, knows why.
                const why = backFromLanding
                    ? LANDING_UNREACHABLE_MESSAGE
                    : (window.breakside.auth.signedOutAgain() ? null : fromAddress.message);
                const authError = document.getElementById('authError');
                if (why && authError) {
                    authError.textContent = why;
                    authError.style.display = 'block';
                }
                // showAuthScreen() bypasses showScreen(), so no
                // breakside:screen-shown fires — retract the splash by hand.
                dismissSplash();
            }
        } catch (error) {
            // Auth failed to initialize, allow offline mode
            console.warn('Auth initialization failed, running in offline mode:', error);
            showSelectTeamScreen(true);
        }
    } else {
        // Auth module not loaded, allow offline mode
        console.warn('Auth module not loaded, running in offline mode');
        showSelectTeamScreen(true);
    }
}

/**
 * Handle auth state changes
 */
function handleAuthStateChange(event, user) {
    log('Auth state change:', event);
    
    switch (event) {
        case 'SIGNED_IN':
            // supabase-js re-announces SIGNED_IN for the session it already
            // has every time the page becomes visible again (_recoverAndRefresh
            // on visibilitychange). Only a sign-in by someone other than the
            // account the app is already showing is news; acting on the echo
            // yanked the coach back to the Teams screen on every app switch
            // and rebuilt the team list each time.
            if (appShownForUserId && user?.id === appShownForUserId) break;
            hideAuthScreenAndShowApp();
            // Mark that user just signed in (for PWA prompt)
            sessionStorage.setItem('breakside_just_signed_in', 'true');
            break;
        case 'SIGNED_OUT':
            // Redirect to landing page on sign out
            leaveForLanding(window.location);
            break;
        case 'TOKEN_REFRESHED':
            // Token was refreshed, no action needed
            break;
        case 'PASSWORD_RECOVERY':
            // supabase-js announces this, to every open tab, when a reset
            // link has been finished on the confirm page. Nothing an address
            // says opens this dialog: in this mode it does not ask for the
            // current password (teams/accountPassword.js).
            showChangePasswordDialog({ recovery: true });
            break;
    }
}

/**
 * Hide auth screen and show the main app
 */
// The signed-in user the app was last opened for (see handleAuthStateChange).
let appShownForUserId = null;

function hideAuthScreenAndShowApp() {
    if (window.breakside?.loginScreen?.hideAuthScreen) {
        window.breakside.loginScreen.hideAuthScreen();
    }
    appShownForUserId = window.breakside?.auth?.getCurrentUser?.()?.id || null;
    showSelectTeamScreen(true);
    openPendingDeepLink().catch(e => console.warn('[DeepLink]', e));
}

/**
 * Show PWA installation prompt
 * Different messaging for desktop vs mobile
 */
function showPwaInstallPrompt() {
    // Dev test mode (?testMode=true, localhost only): never nag about installing.
    if (isTestModeAllowed() && new URLSearchParams(window.location.search).get('testMode') === 'true') {
        return;
    }
    // Don't show if already dismissed or if running as installed PWA
    if (localStorage.getItem('breakside_pwa_prompt_dismissed')) {
        return;
    }
    if (window.matchMedia('(display-mode: standalone)').matches || window.navigator.standalone) {
        return; // Already running as PWA
    }
    
    const modal = document.getElementById('pwaInstallModal');
    if (!modal) return;
    
    const isMobile = /iPhone|iPad|iPod|Android/i.test(navigator.userAgent);
    const isIOS = /iPhone|iPad|iPod/i.test(navigator.userAgent);
    const messageEl = document.getElementById('pwaInstallMessage');
    const instructionsLink = document.getElementById('pwaInstructionsLink');
    const installBtn = document.getElementById('pwaInstallBtn');
    
    if (isMobile) {
        // Mobile: Direct install prompt
        if (isIOS) {
            messageEl.innerHTML = `
                <p>To install: tap <strong>Share</strong> <span style="font-size: 1.2em;">⬆️</span> then <strong>"Add to Home Screen"</strong>.</p>
                <p>Open from your home screen and sign in again.</p>
            `;
            installBtn.style.display = 'none';
            instructionsLink.style.display = 'none';
        } else {
            // Android - can use beforeinstallprompt if available
            messageEl.innerHTML = `
                <p>Add Breakside to your home screen for the best experience.</p>
                <p>After installing, open it and sign in again.</p>
            `;
            if (window.deferredInstallPrompt) {
                installBtn.style.display = 'inline-block';
                installBtn.onclick = async () => {
                    window.deferredInstallPrompt.prompt();
                    const { outcome } = await window.deferredInstallPrompt.userChoice;
                    if (outcome === 'accepted') {
                        closePwaInstallModal(true);
                    }
                };
            } else {
                installBtn.style.display = 'none';
                messageEl.innerHTML += `
                    <p class="text-hint">Tap your browser's menu (⋮) and select "Add to Home Screen" or "Install App".</p>
                `;
            }
            instructionsLink.style.display = 'none';
        }
    } else {
        // Desktop: Point them to mobile
        messageEl.innerHTML = `
            <p>Install Breakside on your phone for the best sideline experience.</p>
            <p>Visit <strong>breakside.pro</strong> on your mobile device and sign in.</p>
        `;
        installBtn.style.display = 'none';
        instructionsLink.style.display = 'inline-block';
        instructionsLink.href = '/landing/#install';
    }
    
    modal.style.display = 'flex';
}

/**
 * Close PWA install modal
 */
function closePwaInstallModal(installed = false) {
    const modal = document.getElementById('pwaInstallModal');
    if (modal) {
        modal.style.display = 'none';
    }
    if (!installed) {
        // Remember they dismissed it (but allow showing again next session)
        localStorage.setItem('breakside_pwa_prompt_dismissed', 'true');
    }
}

// Capture the beforeinstallprompt event for Android
window.addEventListener('beforeinstallprompt', (e) => {
    e.preventDefault();
    // window survivor: main.js bootstrap global (read locally at prompt time)
    window.deferredInstallPrompt = e;
});

// Initialize the app once the DOM is ready and the auth module has loaded.
//
// Classic <script> tags execute in source order before DOMContentLoaded, so by
// then window.breakside.auth is normally defined. A fixed 100ms timer used to
// race this: on a slow/cold load the auth module might not be ready yet and a
// logged-in user was silently dropped into offline mode. Instead we wait for an
// explicit readiness signal — the auth symbol — polling briefly as a fallback.
function startAppInitialization() {
    const authReady = () => !!(window.breakside && window.breakside.auth
        && typeof window.breakside.auth.initializeAuth === 'function');

    if (authReady()) {
        initializeApp();
        return;
    }

    const POLL_MS = 50;
    const MAX_WAIT_MS = 10000;
    let waited = 0;
    const timer = setInterval(() => {
        waited += POLL_MS;
        if (authReady() || waited >= MAX_WAIT_MS) {
            clearInterval(timer);
            // Run init even on timeout — initializeApp() handles a missing auth
            // module by falling back to offline mode.
            initializeApp();
        }
    }, POLL_MS);
}

if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', startAppInitialization);
} else {
    startAppInitialization();
}

// Re-render the team-selection screen when the initial team sync completes.
// auth.js dispatches this instead of relying on a fixed 500ms delay, so the
// list populates deterministically once server teams have been pulled.
window.addEventListener('breakside:teams-synced', () => {
    if (typeof showSelectTeamScreen === 'function' &&
        document.getElementById('selectTeamScreen')?.style.display !== 'none') {
        showSelectTeamScreen();
    }
});

// =============================================================================
// App Hamburger Menu
// =============================================================================

let appVersionTimeout = null;

function showAppVersionOverlay() {
    const versionOverlay = document.getElementById('versionOverlay');
    if (!versionOverlay) return;

    if (appVersionTimeout) clearTimeout(appVersionTimeout);

    let versionText = appVersion
        ? `v${appVersion.version} (${appVersion.build})`
        : 'v?.?.?';
    if (window.APP_DEPLOY_LABEL) {
        versionText += ` [${window.APP_DEPLOY_LABEL}]`;
    }
    versionOverlay.textContent = versionText;
    versionOverlay.style.display = 'flex';

    appVersionTimeout = setTimeout(() => {
        versionOverlay.style.display = 'none';
    }, 3000);
}

function closeAppMenu() {
    const dropdown = document.getElementById('appMenuDropdown');
    if (dropdown) dropdown.classList.remove('visible');
}

function updateAppMenuState() {
    const hasTeam = typeof currentTeam !== 'undefined' && currentTeam;
    const rosterBtn = document.getElementById('menuAppRoster');
    const settingsBtn = document.getElementById('menuAppTeamSettings');
    const switchBtn = document.getElementById('menuSwitchTeam');

    const onSelectScreen = document.getElementById('selectTeamScreen')?.style.display !== 'none';

    // Roster and Team Settings are team-scoped — they only make sense once
    // you're inside a particular team. Hide them entirely on the team-selection
    // screen (each team/event row has its own roster & settings controls there).
    if (rosterBtn) {
        rosterBtn.style.display = onSelectScreen ? 'none' : '';
        rosterBtn.disabled = !hasTeam;
    }
    if (settingsBtn) {
        settingsBtn.style.display = onSelectScreen ? 'none' : '';
        settingsBtn.disabled = !hasTeam;
    }

    // Hide Switch Team when already on Select Team screen
    if (switchBtn) {
        switchBtn.style.display = onSelectScreen ? 'none' : '';
    }
}

function initializeAppMenu() {
    const menuBtn = document.getElementById('appMenuBtn');
    if (menuBtn) {
        menuBtn.addEventListener('click', (e) => {
            e.stopPropagation();
            const dropdown = document.getElementById('appMenuDropdown');
            if (dropdown) {
                dropdown.classList.toggle('visible');
                if (dropdown.classList.contains('visible')) {
                    updateAppMenuState();
                }
            }
        });
    }

    // Close menu when clicking outside
    document.addEventListener('click', (e) => {
        const dropdown = document.getElementById('appMenuDropdown');
        const btn = document.getElementById('appMenuBtn');
        if (dropdown && dropdown.classList.contains('visible')) {
            if (!dropdown.contains(e.target) && e.target !== btn) {
                closeAppMenu();
            }
        }
    });

    // Menu item handlers
    document.getElementById('menuSwitchTeam')?.addEventListener('click', () => {
        closeAppMenu();
        if (typeof showSelectTeamScreen === 'function') showSelectTeamScreen();
    });

    document.getElementById('menuAppRoster')?.addEventListener('click', () => {
        closeAppMenu();
        if (typeof showEditRosterScreen === 'function') {
            showEditRosterScreen('selectTeamScreen');
        } else {
            showScreen('teamRosterScreen');
            if (typeof showEditRosterSubscreen === 'function') showEditRosterSubscreen();
        }
    });

    document.getElementById('menuAppTeamSettings')?.addEventListener('click', () => {
        closeAppMenu();
        if (typeof showTeamSettingsScreen === 'function') showTeamSettingsScreen();
    });

    document.getElementById('menuAppAdvancedSettings')?.addEventListener('click', () => {
        closeAppMenu();
        if (window.advancedSettings && typeof window.advancedSettings.showAdvancedSettings === 'function') {
            window.advancedSettings.showAdvancedSettings();
        }
    });

    document.getElementById('menuAppFeedback')?.addEventListener('click', () => {
        closeAppMenu();
        showFeedbackDialog();
    });

    document.getElementById('menuAppAbout')?.addEventListener('click', () => {
        closeAppMenu();
        if (typeof showConnectionInfo === 'function') {
            showConnectionInfo();
        } else {
            showAppVersionOverlay();
        }
    });

    // Logo tap also shows version
    const headerLogo = document.getElementById('headerLogo');
    if (headerLogo) {
        headerLogo.addEventListener('click', (e) => {
            e.preventDefault();
            e.stopPropagation();
            showAppVersionOverlay();
        });
    }
}

/******************************************************************************/
/********************************** App Initialization ************************/
/******************************************************************************/

// Initialize header state on page load
document.addEventListener('DOMContentLoaded', function() {
    // Initialize login screen
    if (window.breakside?.loginScreen?.initializeLoginScreen) {
        window.breakside.loginScreen.initializeLoginScreen();
    }
    
    // Load current app version and deploy stamp
    fetch('./version.json')
        .then(r => r.json())
        .then(v => {
            // window survivor: main.js bootstrap globals (read by
            // teams/syncStatusUI.js and checkForAppUpdate via window)
            window.APP_VERSION = v.version || 'unknown';
            // window survivor: main.js bootstrap global (see above)
            window.APP_BUILD = v.build || 'unknown';
            // window survivor: main.js bootstrap global (see above)
            window.APP_DEPLOY_STAMP = v.deployStamp || null;
            // window survivor: main.js bootstrap global (see above)
            window.APP_DEPLOY_LABEL = v.deployLabel || null;
            log(`App version: ${window.APP_VERSION} (Build ${window.APP_BUILD})${window.APP_DEPLOY_STAMP ? ' deploy:' + window.APP_DEPLOY_STAMP : ''}${window.APP_DEPLOY_LABEL ? ' [' + window.APP_DEPLOY_LABEL + ']' : ''}`);
        })
        .catch(err => log('Could not load version.json:', err));
    
    // Initialize app hamburger menu
    initializeAppMenu();

    // PWA install modal "Continue in Browser" (was an inline onclick pre-ESM)
    document.getElementById('pwaContinueBrowserBtn')
        ?.addEventListener('click', () => closePwaInstallModal());

    // Game summary back button — navigate based on where we came from
    const backFromSummaryBtn = document.getElementById('backFromSummaryBtn');
    if (backFromSummaryBtn) {
        backFromSummaryBtn.addEventListener('click', () => {
            const target = typeof getGameSummaryBackTarget === 'function'
                ? getGameSummaryBackTarget() : 'teamRosterScreen';
            if (target === 'selectTeamScreen' && typeof showSelectTeamScreen === 'function') {
                showSelectTeamScreen();
                return;
            }
            if (target === 'teamRosterScreen' && typeof updateTeamRosterDisplay === 'function') {
                updateTeamRosterDisplay();
            }
            showScreen(target);
        });
    }
    
    // Initial display of countdown timer (null-guard like the rest of this block;
    // a missing element must not abort the remaining DOMContentLoaded setup).
    const countdownTimerEl = document.getElementById('countdownTimer');
    if (countdownTimerEl) countdownTimerEl.style.display = 'none';
    
    // Initialize play-by-play modules
    if (typeof initializeScoreAttributionDialog === 'function') {
        initializeScoreAttributionDialog();
    }
    if (typeof initializeKeyPlayDialog === 'function') {
        initializeKeyPlayDialog();
    }
    
    if (typeof initializePullDialog === 'function') {
        initializePullDialog();
    }
    
    // Match button widths
    matchButtonWidths();
    setTimeout(matchButtonWidths, 100);
});



