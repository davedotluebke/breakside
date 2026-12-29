/*
 * Game screen — lifecycle, log/score updates, role buttons & cloud/controller sync.
 * enter/exit game screen, game-log/score panel updates, role-button state, the
 * cloud game-state refresh loop, and the controller-state UI integration (a
 * 'breakside:controller-ui-updated' listener; controllerState.js dispatches it
 * at the end of updateControllerUI — replaced the old monkey-patch wrapper).
 * Split from the former monolithic gameScreen.js (refactor, no behavior change).
 */
import { Role } from '../store/models.js';
import {
    currentTeam, currentEvent, setCurrentEvent, deserializeTournamentEvent,
    saveAllTeamsData,
} from '../store/storage.js';
import { isScrimmageGame, describeSquadChange, pruneLinesToSquad } from '../store/scrimmage.js';
import { otherDeviceMessage } from '../store/syncConflicts.js';
import { currentGame, isPointInProgress } from '../utils/helpers.js';
import { normalizeStamp, stampSaysChanged } from '../utils/changeStamp.js';
import { eventRosterDiffers, describeEventRosterChange } from '../utils/gameRoster.js';
import {
    getEventFromCloud, hasPendingSync, refreshPendingLineFromCloud,
    refreshGameStateFromCloud, fetchGameStamp,
} from '../store/sync.js';
import {
    isGameScreenVisible, showGameScreen, hideGameScreen, resetAllPanelStates,
    getPanelState, setPanelState, MIN_PANEL_HEIGHT, FOLLOW_MIN_HEIGHT, updatePanelsForRole,
    resetMultiCoachDetected, isMultiCoachDetected,
} from '../ui/panelSystem.js';
import { startActiveGamePolling, stopActiveGamePolling } from '../teams/activeGamePolling.js';
import { powerManager } from '../utils/powerManager.js';
import { showSelectTeamScreen } from '../teams/teamList.js';
import {
    getControllerState, getCurrentUserId, startControllerPolling,
    stopControllerPolling, showControllerToast, dismissToast, getPingGameStamp,
    canEditPlayByPlay,
} from './controllerState.js';
import {
    summarizeGameEntries, gameLogEntryOptions, undoToLogEntry, describeUndoToEntry, redoUndoToHere,
} from './gameLogic.js';
import { mountReplayView } from '../playByPlay/replayView.js';
import { wireLongPress } from '../ui/longPress.js';
import { advancedSettings } from '../settings/advancedSettings.js';
import { currentGame as currentGameFn, getPlayerFromName } from '../utils/helpers.js';
import { renderGameLogEntriesHTML } from '../utils/gameLogRenderer.js';
import {
    initGameScreen, gameScreenInitialized, updateHeaderTeamIdentities,
} from './gameScreenPanels.js';
import {
    ensureDialogVisible, setupPlayByPlayResizeObserver, updatePlayByPlayPanelState,
} from './gameScreenEvents.js';
import {
    updateTimerDisplay, updateTimerPauseButton, startGameScreenTimerLoop,
    stopGameScreenTimerLoop,
} from './gameTimer.js';
import {
    updateSelectLinePanel, updateSelectLinePanelState, updateSelectLineTable,
    autoSelectActiveTypeForNextPoint, showGameUpdatedToast,
    setPanelStatsMode, setPanelShowingTotalStats, setCachedPanelEventStats,
} from './selectLine.js';
import { log } from '../utils/logger.js';

// =============================================================================
// UI Updates
// =============================================================================

/**
 * Update the score display in the header
 * @param {number} usScore - Our team's score
 * @param {number} themScore - Opponent's score
 */
function updateGameScreenScore(usScore, themScore) {
    const usEl = document.getElementById('gameScoreUs');
    const themEl = document.getElementById('gameScoreThem');
    
    if (usEl) usEl.textContent = usScore;
    if (themEl) themEl.textContent = themScore;

    // Also update game log score (reads current score from the game itself)
    updateGameLogTitleScore();
}

// =============================================================================
// Game Log Panel Updates
// =============================================================================

/**
 * Update the Game Log title bar with live score.
 * Format: "TeamName 5 – OppName 2"
 * If the text overflows, collapses to short names:
 *   Our team: currentTeam.teamSymbol (4-char, e.g. "BRK") — skip if null
 *   Opponent: "Opp."
 */
function updateGameLogTitleScore() {
    const titleTextEl = document.querySelector('#panel-follow-title .panel-title-text');
    if (!titleTextEl) return;

    let game;
    if (typeof currentGame === 'function') {
        game = currentGame();
    } else if (typeof currentGame !== 'undefined') {
        game = currentGame;
    }

    if (!game) {
        titleTextEl.textContent = 'Game Log';
        return;
    }

    const teamName = game.team || 'Us';
    const opponentName = game.opponent || 'Them';
    const usScore = game.scores ? game.scores[Role.TEAM] : 0;
    const themScore = game.scores ? game.scores[Role.OPPONENT] : 0;

    const fullText = `${teamName} ${usScore} – ${opponentName} ${themScore}`;
    titleTextEl.textContent = fullText;

    // Check for overflow and collapse names if needed
    if (titleTextEl.scrollWidth > titleTextEl.clientWidth) {
        // A scrimmage's "team" is a squad, so the team symbol would name the
        // wrong thing; clip both squad names instead.
        const scrimmage = isScrimmageGame(game);
        const shortTeam = scrimmage
            ? teamName.slice(0, 5)
            : ((typeof currentTeam !== 'undefined' && currentTeam && currentTeam.teamSymbol)
                ? currentTeam.teamSymbol
                : teamName);
        const shortOpp = scrimmage ? opponentName.slice(0, 5) : 'Opp.';
        titleTextEl.textContent = `${shortTeam} ${usScore} – ${shortOpp} ${themScore}`;
    }
}

// What updateGameLogEvents() last wrote into the log: the element, the
// markup, and the first and the last of the nodes that markup became. "Has
// the log changed?" is asked of those and never of the element's innerHTML.
// Markup read back is not the string that was written (a quote in a name is
// written as an entity and read back as the character), and it does not stay
// as it was either: the replay view marks the line it is at and the ones
// after it, on the lines themselves.
const NOTHING_WRITTEN = { element: null, html: null, first: null, last: null };
let lastLogWrite = NOTHING_WRITTEN;

/**
 * Update the Game Log panel event list
 * Uses summarizeGame() to get the game summary text
 */
function updateGameLogEvents() {
    const eventsEl = document.getElementById('gameLogEvents');
    if (!eventsEl) return;
    
    // Check if game screen is visible
    if (!isGameScreenVisible()) return;
    
    // Game log as entries — each rendered line carries data-entry="<index>"
    // so the replay viewer can map a tapped line back to its entry.
    const entries = summarizeGameEntries();
    const hasContent = entries.some(e => e.text && e.text.trim() !== '');

    if (!hasContent) {
        // Show placeholder when no events
        eventsEl.innerHTML = `
            <div class="game-log-placeholder">
                <i class="fas fa-list"></i>
                <span>Game events will appear here</span>
            </div>
        `;
        lastLogWrite = NOTHING_WRITTEN;
        return;
    }
    
    // Format for display — line classification + escaping live in the shared
    // renderer (utils/gameLogRenderer.js, G6 merge).
    const html = renderGameLogEntriesHTML(entries, getTeamName());
    wireLogUndoToHere(eventsEl);

    // Only update DOM and auto-scroll if content actually changed: the same
    // lines as last time, and the nodes they became still standing where
    // they were put (nothing else has rewritten the element since).
    const unchanged = lastLogWrite.element === eventsEl
        && lastLogWrite.html === html
        && lastLogWrite.first !== null
        && eventsEl.firstChild === lastLogWrite.first
        && eventsEl.lastChild === lastLogWrite.last;
    if (!unchanged) {
        eventsEl.innerHTML = html;
        lastLogWrite = { element: eventsEl, html, first: eventsEl.firstChild, last: eventsEl.lastChild };
        // Auto-scroll to bottom only when new content arrives
        eventsEl.scrollTop = eventsEl.scrollHeight;
        ensureReplayView();
        if (replayView) replayView.onLogUpdated();
    } else {
        ensureReplayView();
        // The lines stand, but the plays behind them may be new objects (a
        // sync brought the same game back) or may have moved (a place, a
        // time): the replay reads the game again and leaves the log where
        // the reader has it.
        if (replayView) replayView.onGameUpdated();
    }
}

// ---------------------------------------------------------------------------
// "Undo to here" — press and hold a Log line to undo its event and everything
// after it, across point boundaries (ARCHITECTURE.md § Undo). Wired once on
// the log container (delegated: the lines are rebuilt on every update) and
// gated at press time: play-by-play control, a game still in progress, a
// line that stands for something undoable, and the mic not recording (the
// engine holds references into the possessions the batch would remove).
// ---------------------------------------------------------------------------
function wireLogUndoToHere(eventsEl) {
    wireLongPress(eventsEl, { selector: '[data-entry]', onLongPress: onLogLineLongPress });
}

function micRecording() {
    // The mic button carries the engine's phase as a class (as
    // ui/standbyTimer.js reads it) — no import of narration/ from here.
    const btn = document.getElementById('narrationMicBtn');
    return !!btn && (btn.classList.contains('mic-recording') || btn.classList.contains('mic-connecting'));
}

/** The confirm question for an undo-to-here summary (gameLogic.describeUndoToEntry). */
function undoToHereQuestion(d) {
    const n = d.eventsUndone;
    const p = d.pointNumber;
    const last = p + d.pointsRemoved - (d.targetPointReopened ? 0 : 1);
    let s = n > 0 ? `Undo the ${n} event${n === 1 ? '' : 's'} after this line?` : 'Undo everything after this line?';
    if (d.targetPointReopened) {
        s += ` Point ${p} is reopened`;
        if (d.pointsRemoved === 1) s += ` and point ${p + 1} is removed`;
        else if (d.pointsRemoved > 1) s += ` and points ${p + 1}–${last} are removed`;
        s += '.';
    } else if (d.pointsRemoved === 1) {
        s += ` Point ${p} is removed.`;
    } else if (d.pointsRemoved > 1) {
        s += ` Points ${p}–${last} are removed.`;
    }
    return s;
}

function onLogLineLongPress(lineEl) {
    const game = currentGameFn();
    if (!game || game.gameEndTimestamp) return;
    if (typeof window.isViewer === 'function' && window.isViewer()) return;
    const entryIndex = Number(lineEl.dataset.entry);
    const d = describeUndoToEntry(entryIndex);
    if (!d) return;   // a header — not part of the game
    if (!canEditPlayByPlay()) {
        showControllerToast('You need Play-by-Play control to undo', 'warning');
        return;
    }
    if (d.nothingAfter) {
        showControllerToast('Nothing recorded after this line', 'info');
        return;
    }
    if (micRecording()) {
        showControllerToast('Stop the mic before undoing past plays', 'warning');
        return;
    }
    const go = () => {
        const r = undoToLogEntry(entryIndex);
        if (!r) return;
        const n = r.eventsUndone;
        const what = r.targetPointReopened ? `point ${d.pointNumber} reopened`
            : r.pointsRemoved ? `point ${d.pointNumber} removed` : `back to point ${d.pointNumber}`;
        // Twice the usual toast, with the way back on it: this is the one
        // undo that can take a lot in a single gesture.
        showControllerToast(`Undid ${n} event${n === 1 ? '' : 's'} — ${what}`, 'info', 8000, {
            actions: [{ label: 'Redo events', className: 'toast-action-prominent', onClick: redoFromToast }],
        });
    };
    if (advancedSettings.get('undo.confirmUndoToHere') === false) { go(); return; }
    showUndoToHereDialog(undoToHereQuestion(d), go);
}

function redoFromToast() {
    const r = redoUndoToHere();
    if (!r) {
        showControllerToast('Nothing to redo — the game has changed since the undo', 'warning');
        return;
    }
    const n = r.eventsUndone;
    showControllerToast(`Put back ${n} event${n === 1 ? '' : 's'}`, 'success');
}

/**
 * The undo-to-here confirm: the question (what goes), a "Don't ask again"
 * box that writes the undo.confirmUndoToHere setting (a toast then says
 * where it is turned back on: Advanced Settings → Undo), Undo and Cancel.
 * Created lazily, like the Game Events modal; the × and a backdrop tap
 * cancel. The dialog appears under a finger that is still down, so its text
 * is unselectable (the OS callout would otherwise land on Cancel).
 */
function showUndoToHereDialog(question, onConfirm) {
    let modal = document.getElementById('undoToHereModal');
    if (!modal) {
        modal = document.createElement('div');
        modal.id = 'undoToHereModal';
        modal.className = 'modal game-events-modal';
        modal.innerHTML = `
            <div class="modal-content game-events-modal-content undo-here-content">
                <div class="dialog-header prominent-dialog-header">
                    <span class="close" id="undoToHereModalClose">&times;</span>
                    <h2>Undo to here?</h2>
                </div>
                <p class="text-hint undo-here-question"></p>
                <label class="undo-here-skip">
                    <input type="checkbox" id="undoToHereSkipConfirm">
                    <span>Don’t ask again</span>
                </label>
                <div class="game-events-buttons undo-here-buttons">
                    <button id="undoToHereConfirmBtn" class="ge-btn ge-btn-who-us">
                        <i class="fas fa-undo"></i>
                        <span>Undo</span>
                    </button>
                    <button id="undoToHereCancelBtn" class="ge-btn ge-btn-who-neither">
                        <i class="fas fa-times"></i>
                        <span>Cancel</span>
                    </button>
                </div>
            </div>
        `;
        document.body.appendChild(modal);
        const hide = () => { modal.style.display = 'none'; modal._onConfirm = null; };
        modal.querySelector('#undoToHereModalClose').addEventListener('click', hide);
        modal.querySelector('#undoToHereCancelBtn').addEventListener('click', hide);
        modal.addEventListener('click', (e) => { if (e.target === modal) hide(); });
        modal.querySelector('#undoToHereConfirmBtn').addEventListener('click', () => {
            const skip = modal.querySelector('#undoToHereSkipConfirm').checked;
            if (skip) advancedSettings.set('undo.confirmUndoToHere', false);
            const fn = modal._onConfirm;
            hide();
            if (typeof fn === 'function') fn();
            if (skip) {
                showControllerToast('Undo confirmations are off — turn them back on in Advanced Settings → Undo', 'info', 8000);
            }
        });
    }
    modal.querySelector('.undo-here-question').textContent = question;
    modal.querySelector('#undoToHereSkipConfirm').checked = false;
    modal._onConfirm = onConfirm;
    modal.style.display = 'flex';
}

// ---------------------------------------------------------------------------
// Replay view (playByPlay/replayView.js) on the Log tab: the field diagram +
// transport bar above #gameLogEvents. Mounted lazily the first time the log
// renders for a game that has located events; torn down when the game changes
// (the view is keyed to a game id). Games without field positions mount
// nothing, so the Log tab is unchanged for them.
// ---------------------------------------------------------------------------
let replayView = null;
let replayViewGameId = null;

function ensureReplayView() {
    const game = currentGameFn();
    const host = document.getElementById('panel-follow-content');
    const eventsEl = document.getElementById('gameLogEvents');
    if (!game || !host || !eventsEl) return;
    const gameId = game.id || game.gameStartTimestamp || null;
    if (replayView && replayViewGameId !== gameId) { destroyReplayView(); }
    if (replayView) return;
    // Host = the flex column that owns the log (.game-log-content), so the
    // stage takes its height and the log keeps flex:1 of the rest; mounting
    // in the scrolling panel content would let the stage push the log off.
    replayView = mountReplayView({
        host: eventsEl.parentElement || host, logEl: eventsEl,
        getGame: () => currentGameFn(),
        getEntryOptions: () => gameLogEntryOptions(),
        getPlayerByName: name => getPlayerFromName(name),
        live: true,
        // Editing (playByPlay/replayEdit.js): any coach of the team, not
        // viewers — corrections don't need the Active Coach role (Dave,
        // 2026-09-04 field test). Checked on every write.
        canEdit: () => !(typeof window.isViewer === 'function' && window.isViewer()),
        editDeniedMessage: 'Viewers can’t edit plays',
        onEdited: () => updateGameLogEvents(),
    });
    replayViewGameId = gameId;
    if (replayView) replayView.onShown();
}

function destroyReplayView() {
    if (replayView) { try { replayView.destroy(); } catch (e) { /* already gone */ } }
    replayView = null;
    replayViewGameId = null;
}

/** Log tab became the active tab (ui/panelSystem, late-bound). */
function onLogTabShown() {
    ensureReplayView();
    if (replayView) replayView.onShown();
}
/** Log tab is no longer visible (another tab, or the game screen left). */
function onLogTabHidden() {
    if (replayView) replayView.onHidden();
}

/**
 * Get the team name for display
 * @returns {string}
 */
function getTeamName() {
    let game;
    if (typeof currentGame === 'function') {
        game = currentGame();
    } else if (typeof currentGame !== 'undefined') {
        game = currentGame;
    }
    return game?.team || 'Us';
}

/**
 * Full update of the Game Log panel
 * Call this when entering game screen or when game changes significantly
 */
function updateGameLogPanel() {
    updateGameLogTitleScore();
    updateGameLogEvents();
}

/**
 * Update role button states in the game screen
 * Called when controller state changes
 * @param {object} state - Controller state
 */
// Track the "no roles" warning toast so we can dismiss it when a role is claimed
let noRolesWarningToast = null;
// Track when we entered the game screen to delay the warning toast
let gameScreenEnteredAt = null;
const NO_ROLES_WARNING_DELAY_MS = 3000; // Wait 3 seconds before showing warning

function updateGameScreenRoleButtons(state) {
    const activeBtn = document.getElementById('gameActiveCoachBtn');
    const lineBtn = document.getElementById('gameLineCoachBtn');
    const activeHolder = document.getElementById('gameActiveCoachHolder');
    const lineHolder = document.getElementById('gameLineCoachHolder');
    
    if (!activeBtn || !lineBtn) return;
    
    const myUserId = typeof getCurrentUserId === 'function' ? getCurrentUserId() : null;
    
    // Update Active Coach button
    const iAmActiveCoach = state.activeCoach?.userId === myUserId;
    activeBtn.classList.remove('has-role', 'other-has-role', 'pending-handoff', 'role-available');
    
    if (iAmActiveCoach) {
        // I explicitly have this role
        activeBtn.classList.add('has-role');
        if (activeHolder) activeHolder.textContent = 'You';
    } else if (state.pendingHandoff?.role === 'activeCoach' && state.pendingHandoff?.requesterId === myUserId) {
        // I've requested this role
        activeBtn.classList.add('pending-handoff');
        if (activeHolder) activeHolder.textContent = 'Requesting...';
    } else if (state.activeCoach) {
        // Someone else has this role
        activeBtn.classList.add('other-has-role');
        if (activeHolder) activeHolder.textContent = state.activeCoach.displayName || 'Someone';
    } else {
        // Role is unclaimed - show as available
        activeBtn.classList.add('role-available');
        if (activeHolder) activeHolder.textContent = 'Available';
    }
    
    // Update Line Coach button
    const iAmLineCoach = state.lineCoach?.userId === myUserId;
    lineBtn.classList.remove('has-role', 'other-has-role', 'pending-handoff', 'role-available');
    
    if (iAmLineCoach) {
        // I explicitly have this role
        lineBtn.classList.add('has-role');
        if (lineHolder) lineHolder.textContent = 'You';
    } else if (state.pendingHandoff?.role === 'lineCoach' && state.pendingHandoff?.requesterId === myUserId) {
        // I've requested this role
        lineBtn.classList.add('pending-handoff');
        if (lineHolder) lineHolder.textContent = 'Requesting...';
    } else if (state.lineCoach) {
        // Someone else has this role
        lineBtn.classList.add('other-has-role');
        if (lineHolder) lineHolder.textContent = state.lineCoach.displayName || 'Someone';
    } else {
        // Role is unclaimed - show as available
        lineBtn.classList.add('role-available');
        if (lineHolder) lineHolder.textContent = 'Available';
    }
    
    // Show warning toast when both roles become unclaimed (once per transition)
    // Delay showing the warning to allow auto-assign to happen on first join
    //
    // Only while roles are in play: a second coach has been seen this game,
    // or the role buttons were turned on from the menu (the panelSystem
    // latch, which is also what shows the buttons and what the edit checks
    // enforce roles by). With one account in the game, on one device or
    // several, unclaimed roles block nothing and there is no button to tap.
    // They are unclaimed there for up to a minute whenever a role was
    // released: leaving a game and coming back, or another copy of the
    // account leaving (the server holds off re-assigning after a release).
    const bothUnclaimed = !state.activeCoach && !state.lineCoach;
    const rolesInPlay = isMultiCoachDetected() || (state.connectedCoaches?.length || 0) > 1;
    const unclaimedMatters = bothUnclaimed && rolesInPlay;
    const timeSinceEntry = gameScreenEnteredAt ? (Date.now() - gameScreenEnteredAt) : 0;
    const delayElapsed = timeSinceEntry >= NO_ROLES_WARNING_DELAY_MS;
    
    if (unclaimedMatters && !noRolesWarningToast && delayElapsed) {
        if (typeof showControllerToast === 'function') {
            noRolesWarningToast = showControllerToast('No coach has claimed a role. Tap a role to claim it.', 'warning', 0);
        }
    } else if (!unclaimedMatters && noRolesWarningToast) {
        // Dismiss the warning toast when someone claims a role
        if (typeof dismissToast === 'function') {
            dismissToast(noRolesWarningToast);
        }
        noRolesWarningToast = null;
    }
}

// =============================================================================
// Game Screen Entry Point
// =============================================================================

/**
 * The height to pin the Next Line panel at on game entry.
 *
 * Tall phones: 45% of the game screen, which leaves the game log a generous
 * share. On a short screen that same 45% shows only two or three player rows
 * (a 13 mini in Safari is 375x629, and the header plus Play-by-Play already
 * take a third of it) while the log keeps a quarter of the screen. So there
 * the panel may grow until a whole line of players is visible, giving up
 * only what the log needs to stay readable (FOLLOW_MIN_HEIGHT).
 *
 * Measured, not computed from row heights: at this point the panel still has
 * its natural height, so every row sits where it will once pinned.
 *
 * @param {HTMLElement|null} container - #gameScreenContainer
 * @param {HTMLElement} slPanel - #panel-selectLine at its natural height
 * @returns {number}
 */
function selectLineAutoHeight(container, slPanel) {
    if (!container) return 300;
    const share = Math.floor(container.clientHeight * 0.45);

    const rows = slPanel.querySelectorAll('#panelActivePlayersTable tbody tr');
    const lineSize = parseInt(document.getElementById('playersOnFieldInput')?.value || '7', 10);
    const lastRow = rows[Math.min(rows.length, lineSize) - 1];
    const tableBox = document.getElementById('panelTableContainer');
    if (!lastRow || !tableBox) return share;

    const panel = slPanel.getBoundingClientRect();
    // Everything under the table: its bottom border plus the panel padding.
    const below = panel.bottom - tableBox.getBoundingClientRect().bottom + tableBox.clientTop;
    const wholeLine = Math.ceil(lastRow.getBoundingClientRect().bottom - panel.top + below);
    const room = Math.floor(container.getBoundingClientRect().bottom - panel.top - FOLLOW_MIN_HEIGHT);
    return Math.max(share, Math.min(wholeLine, room));
}

/**
 * Enter the new game screen UI
 * Called when starting a point or entering a game
 *
 * @param {object} [options] - passed through to showGameScreen: the point
 *   transitions and the returns from a sub-screen pass { launch: false } to
 *   keep the current tab; opening a game (the default) lands on the tab a
 *   game opens on (utils/gameTabPolicy.js launchTab).
 */
function enterGameScreen(options = {}) {
    // Tell the power manager we're in a game: this gates the in-game polling
    // loops and is what makes the screen wake lock acquire.
    powerManager.setGameActive(true);

    // Reset stats mode (module-scoped state owned by game/selectLine.js —
    // written via its exported setters)
    setPanelStatsMode('game');
    setPanelShowingTotalStats(false);
    setCachedPanelEventStats(null);

    // An event game refreshes its event on every entry (refreshCurrentEvent).
    const currentGameObj = typeof currentGame === 'function' ? currentGame() : null;
    if (currentGameObj && currentGameObj.eventId) {
        refreshCurrentEvent(currentGameObj, { source: 'entry' });
    }

    // Stop active-game polling while in a game
    if (typeof stopActiveGamePolling === 'function') {
        stopActiveGamePolling();
    }

    // Reset panel layout on every game entry so stale heights/hidden
    // states from previous sessions don't persist across games.
    if (typeof resetAllPanelStates === 'function') {
        resetAllPanelStates();
    }

    // Initialize if needed
    if (!gameScreenInitialized) {
        initGameScreen();
    }
    
    // Move dialogs to body so they can be displayed above the game screen
    // These dialogs are children of simpleModeScreen which gets hidden
    ensureDialogVisible('scoreAttributionDialog');
    ensureDialogVisible('keyPlayDialog');
    
    // Show the game screen
    showGameScreen(options);

    // Reset the "no roles" warning toast reference so it can show again for this game session
    noRolesWarningToast = null;
    gameScreenEnteredAt = Date.now();
    // (The clock's stopped / armed state is the point's own, persisted —
    // store/pointClock.js — so there is nothing to reset on entry.)

    // Update displays
    let game;
    if (typeof currentGame === 'function') {
        game = currentGame();
    } else if (typeof currentGame !== 'undefined') {
        game = currentGame;
    }
    
    if (game) {
        // Update score
        const usScore = game.scores ? game.scores[Role.TEAM] : 0;
        const themScore = game.scores ? game.scores[Role.OPPONENT] : 0;
        updateGameScreenScore(usScore, themScore);
        
        // Start controller polling for this game
        if (game.id && typeof startControllerPolling === 'function') {
            startControllerPolling(game.id);
        }
    }
    
    // Update team identities in header
    updateHeaderTeamIdentities();
    
    // Update timer display and pause button
    updateTimerDisplay();
    updateTimerPauseButton();
    
    // Start timer updates
    startGameScreenTimerLoop();
    
    // Start game state refresh for syncing with other clients
    startGameStateRefresh();
    
    // Update game log panel
    updateGameLogPanel();
    
    // Update role buttons from controller state
    if (typeof getControllerState === 'function') {
        const state = getControllerState();
        updateGameScreenRoleButtons(state);
        updatePanelsForRole();
    }
    
    // Update Play-by-Play panel state (based on role only)
    updatePlayByPlayPanelState();
    
    // Update Select Next Line panel
    updateSelectLinePanel();

    // Pin selectLine at a reasonable height so it doesn't start at ~0
    // (which causes the game log to overlap it before flex layout settles).
    requestAnimationFrame(() => {
        const slPanel = document.getElementById('panel-selectLine');
        const slState = typeof getPanelState === 'function' ? getPanelState('selectLine') : null;
        if (slPanel && slState && !slState.height) {
            const container = document.getElementById('gameScreenContainer');
            const measured = slPanel.getBoundingClientRect().height;
            if (measured > MIN_PANEL_HEIGHT) {
                setPanelState('selectLine', { height: Math.min(measured, selectLineAutoHeight(container, slPanel)) });
            }
        }
    });

    // Set up ResizeObserver for Play-by-Play panel layout
    setupPlayByPlayResizeObserver();

    // The mic button's visibility used to be discovered by a 2×/sec poll;
    // enter/exit now tell it directly. Called here, after showGameScreen(),
    // because it reads the game screen's DOM class.
    window.narrationMicButton?.refreshVisibility?.();

    log('🎮 Entered game screen');
}

/**
 * Fetch the stored event of an event game and make it currentEvent, which is
 * what the Line tab offers (getActiveRoster(), store/storage.js) and what
 * getEffective* read. Called on every game entry — the backstop that keeps
 * a device from fielding a copy it held before an edit made on another
 * device, or on the Event Roster screen a moment before New Event Game was
 * tapped; before 2.13.0 such a copy was kept for the whole game, with the
 * Line tab missing the players re-checked for the day — and whenever the
 * ping reports the stored event moved (breakside:event-stamp-changed:
 * another coach edited the roster, in-game or from their team list), so the
 * other coaches' Line tabs follow without leaving the game. Same-event edits
 * made on this device are pushed into currentEvent synchronously
 * (teams/eventRoster.js persistEventRoster), and an edit still on the sync
 * queue (saved offline) is left alone, since the stored copy predates it.
 * The Line tab is redrawn only when the roster actually differs, and a
 * change that came from the server is announced (utils/gameRoster.js
 * describeEventRosterChange). Best effort: offline, the copy this device
 * holds stands. A point already on the field keeps its line either way.
 * @param {object} game - the game being entered or played
 * @param {{source?: 'entry'|'server'}} [opts]
 */
async function refreshCurrentEvent(game, { source = 'entry' } = {}) {
    if (!game || !game.eventId) return;
    const gameId = game.id;
    const eventId = game.eventId;
    let ev = null;
    try {
        ev = await getEventFromCloud(eventId);
    } catch (error) {
        log('Event refresh failed; keeping the copy this device holds', error);
        return;
    }
    const live = typeof currentGame === 'function' ? currentGame() : null;
    if (!ev || !live || live.id !== gameId) return;   // left for another game meanwhile
    if (hasPendingSync('event', eventId)) return;
    const before = currentEvent && currentEvent.id === eventId ? currentEvent.roster : null;
    setCurrentEvent(deserializeTournamentEvent(ev));
    if (!eventRosterDiffers(before, currentEvent.roster)) return;
    log('📋 Event roster refreshed from the server; redrawing the Line tab', { source });
    if (isGameScreenVisible()) updateSelectLinePanel();
    if (source === 'server' && before) {
        const text = describeEventRosterChange(before, currentEvent.roster,
            currentTeam ? currentTeam.teamRoster : []);
        if (text) showControllerToast(text, 'info', 8000);
    }
}

// The ping saw the stored event move: another coach edited the event roster.
// Refetch it so this Line tab offers the same roster they see. A stamp for
// some other game says nothing about ours.
document.addEventListener('breakside:event-stamp-changed', (e) => {
    const game = currentGameFn();
    if (!game || !isGameScreenVisible() || e.detail?.gameId !== game.id) return;
    refreshCurrentEvent(game, { source: 'server' });
});

/**
 * Exit the game screen UI
 * Returns to legacy navigation
 */
function exitGameScreen() {
    hideGameScreen();
    stopGameScreenTimerLoop();
    stopGameStateRefresh();

    // Closes out the wake lock and stops the in-game loops.
    powerManager.setGameActive(false);
    window.powerLog?.sampleBattery?.('game-exit');
    // The mic button's visibility used to be discovered by a 2×/sec poll;
    // enter/exit now tell it directly.
    window.narrationMicButton?.refreshVisibility?.();

    // Clear event context when leaving game (state owned by store/storage.js
    // and game/selectLine.js — written via their exported setters)
    setCurrentEvent(null);
    setCachedPanelEventStats(null);

    // Reset multi-coach detection for next game
    if (typeof resetMultiCoachDetected === 'function') {
        resetMultiCoachDetected();
    }

    // Resume active-game polling when leaving a game
    if (typeof startActiveGamePolling === 'function') {
        startActiveGamePolling();
    }

    log('🎮 Exited game screen');
}

// =============================================================================
// Integration with Controller State
// =============================================================================

// Track game state refresh interval
let gameStateRefreshIntervalId = null;

// =============================================================================
// Change gating
// =============================================================================
//
// This loop used to pull GET /api/games/{id} — the entire game, every point
// and every event — every 3 seconds, whether or not anything had changed.
// Twenty full payloads a minute per device, for a game state that only moves
// when a coach records something. The radio never got to idle, and the radio
// tail is where the battery actually goes.
//
// So the loop now asks a cheap question first: has the server's copy changed
// since the one we already hold? The answer is a change stamp
// (current.json's mtime), and there are two ways to get one:
//
//   - From the controller ping. It already runs every 2s and now carries
//     `gameStamp`, so for any coach in a game this costs *nothing* — the
//     3s loop makes zero requests while the game is idle.
//   - From GET /api/games/{id}/poll, ~30 bytes. Only for in-game clients
//     that never ping (viewers), and for the gap right after a resume.
//
// A null stamp anywhere in the chain means "no opinion" and falls through to
// an unconditional refresh: an old server that doesn't send the field, a
// failed request, a ping that hasn't landed yet. Stale-but-working beats
// clever-but-silent.

/**
 * The stamp of the game state we last pulled, or null for "unknown — pull".
 * Reset whenever the game screen is entered or left, because a stamp from a
 * previous session says nothing about what we hold now.
 * @type {string|null}
 */
let lastRefreshedStamp = null;

/**
 * The game the refresh loop is currently installed for, so the stamp-change
 * event knows what to refresh. Null when the loop isn't running.
 * @type {string|null}
 */
let refreshGameId = null;

/**
 * Guards against two refreshes overlapping — the 3s tick and the ping's
 * stamp-change event are independent triggers.
 * @type {boolean}
 */
let refreshInFlight = false;

/**
 * The current server stamp for a game, as cheaply as this client can get it.
 * @param {string} gameId
 * @returns {Promise<string|null>} null = unknown, treat as changed
 */
async function currentGameStamp(gameId) {
    // Free: the ping is already running for every coach in a game.
    const fromPing = getPingGameStamp(gameId);
    if (fromPing) return fromPing;

    // Viewers hold no controller session and never ping, so they pay for a
    // stamp — still ~200x smaller than the game they'd otherwise pull.
    return await fetchGameStamp(gameId);
}

/**
 * Whether the server's game state differs from the copy we last pulled.
 *
 * Reads the stamp *before* the caller fetches, never after. A write landing
 * between the two makes us record the older stamp and refetch once more next
 * tick — wasteful but correct. Recording the newer one would mean marking a
 * change as seen that we never actually pulled, which is a lost update.
 *
 * @param {string} gameId
 * @returns {Promise<{changed: boolean, stamp: string|null}>}
 */
async function gameStateChanged(gameId) {
    const stamp = normalizeStamp(await currentGameStamp(gameId));
    return { changed: stampSaysChanged(lastRefreshedStamp, stamp), stamp };
}

/**
 * Record that someone outside this loop already pulled the whole game, and
 * which stamp that payload carried.
 *
 * Exists for wake recovery. That path deliberately stops the loop, re-fetches
 * the game itself, and restarts it — and the restart clears the stamp, because
 * a stamp from before a sleep can't be trusted. The result was two full pulls
 * of an identical payload per resume: recovery's, then the first tick's. This
 * lets recovery hand over what it fetched so the tick can skip.
 *
 * Only accepts a stamp that came back with the payload it describes (the
 * `X-Game-Stamp` header). Seeding from a *later* source — the next ping, say —
 * would claim state we never actually applied, and silently skip any write
 * that landed in between.
 *
 * @param {string} gameId - Game the payload was for; ignored if we've moved on
 * @param {string|null} stamp - Stamp from the same response, or null to no-op
 */
function noteGameStateRefreshed(gameId, stamp) {
    if (!stamp || !gameId || gameId !== refreshGameId) return;
    lastRefreshedStamp = normalizeStamp(stamp);
}

/**
 * Start periodic refresh of game state from cloud.
 * - Active Coach: Only refresh pending line (they push game data, not pull)
 * - Everyone else: Refresh full game state (scores, points, events)
 *
 * Gated on a change stamp (see above), so an idle game costs no network at
 * all for a coach and one tiny poll for a viewer.
 */
function startGameStateRefresh() {
    if (gameStateRefreshIntervalId) {
        return; // Already running
    }
    
    const game = typeof currentGame === 'function' ? currentGame() : null;
    if (!game || !game.id) {
        return;
    }
    
    const gameId = game.id;
    refreshGameId = gameId;

    // Every (re)start is a fresh claim: game entry, a different game, resume
    // after the power manager stopped us, and the wake-recovery restart all
    // land here. Forgetting the stamp makes the first pull unconditional,
    // which is what "refetch on the first ping after a resume" means in
    // practice — we can't trust a stamp from before a sleep.
    lastRefreshedStamp = null;

    // Tick every 3 seconds. The tick itself is nearly free now: for a coach it
    // reads the stamp the ping already cached and usually stops there. It is
    // the safety net; the ping's stamp-change event below is the fast path.
    gameStateRefreshIntervalId = setInterval(() => {
        window.powerLog?.countWakeup?.('gameStateRefresh');
        // Stop if no longer visible
        if (!isGameScreenVisible()) {
            stopGameStateRefresh();
            return;
        }
        refreshGameStateIfChanged(gameId);
    }, 3000);

    log('🔄 Started game state refresh polling');
}

/**
 * Pull and apply the game state, but only if the server's copy has moved.
 *
 * Serialized on `refreshInFlight`: the ping's stamp event and the 3s tick both
 * call this, and a slow network could otherwise have two pulls racing to claim
 * the same stamp.
 *
 * @param {string} gameId
 */
async function refreshGameStateIfChanged(gameId) {
    if (refreshInFlight) return;
    // Claim the guard before the first await, not after: on the viewer path
    // the stamp check is itself a network round-trip, and two callers that
    // both got past an unclaimed guard would race from there.
    refreshInFlight = true;
    try {
        // Nothing changed on the server since our last pull — skip the whole
        // refresh. For a coach this costs no network at all.
        const { changed, stamp } = await gameStateChanged(gameId);
        if (!changed) return;

        // Claim the stamp before fetching, not after — see gameStateChanged.
        lastRefreshedStamp = stamp;
        await applyGameStateRefresh(gameId);
    } finally {
        refreshInFlight = false;
    }
}

/**
 * The refresh itself, once we know there is something to pull.
 * @param {string} gameId
 */
async function applyGameStateRefresh(gameId) {
    // Check if we're the Active Coach
    const state = typeof getControllerState === 'function' ? getControllerState() : {};
    const isActiveCoach = state.isActiveCoach;

    if (isActiveCoach) {
        // Active Coach: refresh the pending line continuously, including
        // during a live point. Originally gated on !isPointInProgress()
        // to protect mid-point edits from being clobbered by Line Coach
        // syncs — that risk was eliminated by the server-side per-field
        // merge + non-authoritative writer guard (commit 9fadda1), so
        // the gate can now go. With it gone, the AC sees the LC's view
        // switches and line edits live, which is what the LC-viewing
        // sub-header (rendered below) needs to stay accurate.
        if (typeof refreshPendingLineFromCloud === 'function') {
            // Snapshot lineupReadyAt before refresh so we can
            // detect a *new* "Lineup Ready" ping from the Line
            // Coach. The merge happens in-place inside the
            // refresh function; comparing pre/post tells us
            // whether to surface a toast.
            const gameForSnapshot = (typeof currentGame === 'function') ? currentGame() : null;
            const prevLineupReadyAt = (gameForSnapshot
                && gameForSnapshot.pendingNextLine
                && gameForSnapshot.pendingNextLine.lineupReadyAt) || 0;

            const result = await refreshPendingLineFromCloud(gameId);
            // `false` means the pull never reached the server. Give the
            // stamp back so the next tick retries — otherwise one
            // transient failure strands us on stale state until some
            // other coach happens to write.
            if (result === false) lastRefreshedStamp = null;
            if (result && typeof result === 'object' && result.gameJustEnded) {
                // Game ended by another session/device
                log('🏁 Game ended by another session — leaving game screen');
                if (typeof showControllerToast === 'function') {
                    showControllerToast('Game has ended', 'info', 4000);
                }
                stopControllerPolling();
                exitGameScreen();
                if (typeof showSelectTeamScreen === 'function') {
                    showSelectTeamScreen();
                }
                return;
            }
            if (result) {
                // Re-evaluate which line will be used for the
                // next point now that we have fresh data — but
                // ONLY between points. autoSelect overrides
                // activeType to whatever the Intent Rule picks,
                // which is the right behavior at point-end (snap
                // the AC's view to the line that will actually
                // start) but the wrong behavior mid-point: a
                // manual O|D toggle by the AC or LC gets reverted
                // on the next 3s poll. The refresh-gate removal
                // (this commit's parent) is for keeping line
                // *data* and the LC-viewing label fresh during a
                // point — not for forcing view auto-selection.
                const pointInProgress = typeof isPointInProgress === 'function'
                    && isPointInProgress();
                if (!pointInProgress
                    && typeof autoSelectActiveTypeForNextPoint === 'function') {
                    autoSelectActiveTypeForNextPoint();
                }
                updateSelectLinePanel();

                // Refresh PBP-side button state too. updateSelect-
                // LinePanel only touches the Line tab's table —
                // the Start Point buttons on Simple, Full, AND
                // Line tabs all read from updatePlayByPlayPanel-
                // State. Without this, the Active Coach who's
                // sitting on Full or Simple sees stale button
                // colors (and the Line tab's own button doesn't
                // refresh either, since its state is hung off
                // updatePlayByPlayPanelState via
                // updateLineTabStartPointBtn).
                if (typeof updatePlayByPlayPanelState === 'function') {
                    updatePlayByPlayPanelState();
                }

                // Surface a Lineup Ready ping if this refresh
                // brought one. Skip if the timestamp is stale
                // (>60s old) — could be a leftover from a
                // previous between-points window that we just
                // happened to refresh into now.
                const newReadyAt = (result && result.lineupReadyAt) || 0;
                if (newReadyAt > prevLineupReadyAt
                    && (Date.now() - newReadyAt) < 60000) {
                    const who = (result.lineupReadyBy || 'Line Coach');
                    if (typeof showControllerToast === 'function') {
                        showControllerToast(`${who} says lineup ready`, 'success', 4000);
                    }
                }
            }
        }
    } else {
        // Line Coach / Viewer: Refresh full game state
        if (typeof refreshGameStateFromCloud === 'function') {
            const result = await refreshGameStateFromCloud(gameId);
            // Same deal as the Active Coach branch: nothing was applied,
            // so we have no claim on the stamp we just recorded.
            if (!result.refreshed) lastRefreshedStamp = null;
            if (result.refreshed) {
                // Game ended by another coach — navigate away
                if (result.gameJustEnded) {
                    log('🏁 Game ended by another coach — leaving game screen');
                    if (typeof showControllerToast === 'function') {
                        showControllerToast('Game has ended', 'info', 4000);
                    }
                    stopControllerPolling();
                    exitGameScreen();
                    if (typeof showSelectTeamScreen === 'function') {
                        showSelectTeamScreen();
                    }
                    return;
                }

                // Update all UI elements
                updateGameScreenAfterRefresh();

                // Show conflict toast when another coach made meaningful changes
                // (skip for viewers — they expect live updates)
                const isViewerUser = typeof window.isViewer === 'function' && window.isViewer();
                if (!isViewerUser && (result.scoreChanged || result.pointCountChanged)) {
                    showGameUpdatedToast(result);
                }
            }
        }
    }
}

/**
 * Stop periodic refresh of game state
 */
function stopGameStateRefresh() {
    if (gameStateRefreshIntervalId) {
        clearInterval(gameStateRefreshIntervalId);
        gameStateRefreshIntervalId = null;
        refreshGameId = null;
        log('⏹️ Stopped game state refresh polling');
    }
}

// The fast path. controllerState.js fires this when a ping comes back with a
// game stamp different from the one the previous ping reported, so a coach
// sees another coach's write about as fast as their own ping cadence (≤2s)
// rather than waiting out the next 3s tick. That makes this change a latency
// *improvement* over the old unconditional poll, not just a battery one —
// which matters because the Active Coach's pendingNextLine merge depends on
// seeing Line Coach edits promptly (TODO.md § Multi-Coach Line Selection).
document.addEventListener('breakside:game-stamp-changed', (e) => {
    if (!refreshGameId || !isGameScreenVisible()) return;
    // A stamp for some other game says nothing about ours. Without this the
    // mid-switch case would fall through to a pointless /poll for our game —
    // harmless, but the guard is cheaper than the request.
    if (e.detail?.gameId !== refreshGameId) return;
    refreshGameStateIfChanged(refreshGameId);
});

// Power plan: this is a 3s network poll, so it's one of the two loops that
// matter most while the phone is pocketed. Both calls are idempotent.
//
// On resume this races with controllerState.js's wake-recovery handler, which
// deliberately stops the refresh, re-fetches game state, and restarts it. That
// ordering is fine — recovery's restart is the authoritative one; starting here
// covers the paths where recovery early-returns (e.g. no controller session).
document.addEventListener('breakside:power-plan', (e) => {
    if (e.detail?.plan?.gameStateRefresh) startGameStateRefresh();
    else stopGameStateRefresh();
});

/**
 * Update all game screen UI elements after a game state refresh
 */
function updateGameScreenAfterRefresh() {
    const game = typeof currentGame === 'function' ? currentGame() : null;
    if (!game) return;
    
    // Update score display
    const usScore = game.scores ? game.scores[Role.TEAM] : 0;
    const themScore = game.scores ? game.scores[Role.OPPONENT] : 0;
    updateGameScreenScore(usScore, themScore);
    
    // Update game log panel
    updateGameLogPanel();
    updateGameLogEvents();
    
    // Update Select Line panel (player stats, etc.)
    updateSelectLinePanel();
    updateSelectLineTable();

    // Update Play-by-Play panel state
    updatePlayByPlayPanelState();

    log('🔄 Updated UI after game state refresh');
}

// React to controller-state UI updates via the module-era hook (replaces
// the old window.updateControllerUI wrapper, which broke once
// controllerState.js became a module).
document.addEventListener('breakside:controller-ui-updated', (e) => {
    const { state, previousState } = e.detail;

    // Update game screen role buttons
    if (isGameScreenVisible()) {
        updateGameScreenRoleButtons(state);
        
        // Only update panels for role changes when roles ACTUALLY changed
        // This prevents the Game Log panel from being repeatedly minimized every poll
        const myUserId = window.currentUserId || (typeof getCurrentUserId === 'function' ? getCurrentUserId() : null);
        const wasActiveCoach = previousState?.activeCoach?.userId === myUserId;
        const wasLineCoach = previousState?.lineCoach?.userId === myUserId;
        const isNowActiveCoach = state?.activeCoach?.userId === myUserId;
        const isNowLineCoach = state?.lineCoach?.userId === myUserId;
        
        // Also check if the connected coach count changed (for role panel visibility)
        const coachCountChanged = (previousState?.connectedCoaches?.length || 0) !== (state?.connectedCoaches?.length || 0);

        if (wasActiveCoach !== isNowActiveCoach || wasLineCoach !== isNowLineCoach || coachCountChanged) {
            updatePanelsForRole();
        }
        
        // Update Select Line panel permissions when roles change
        updateSelectLinePanelState();

        // Always keep game state refresh running (for viewers to see updates)
        startGameStateRefresh();
    }
});

// The squad of this scrimmage half changed under us: another coach edited
// the squads and the refresh loop adopted the server's newer definition
// (store/sync.js adoptServerSquadDefinition, source 'server'), or this coach
// saved the Edit Squads dialog (teams/scrimmageDialogs.js, source 'local').
// The policy for a point already on the field is deliberately simple: it
// keeps its line — those players were on the field for this squad — and the
// new squad plays from the next point. So the planned lines are pruned of
// anyone who left (the Line tab would otherwise start a point with a player
// it no longer shows), the panels redraw from the new roster, and the toast
// says what happened. See ARCHITECTURE.md § Intrasquad Scrimmages.
document.addEventListener('breakside:squad-changed', (e) => {
    const { gameId, previous, current, source } = e.detail || {};
    const game = currentGameFn();
    if (!game || !gameId || game.id !== gameId) return;   // a half this device holds but is not in

    const pointInProgress = isPointInProgress();
    const isViewerUser = typeof window.isViewer === 'function' && window.isViewer();
    if (!isViewerUser && current?.rosterSnapshot) {
        const removed = pruneLinesToSquad(game.pendingNextLine, current.rosterSnapshot);
        if (removed.length) {
            log('📋 Planned lines pruned of players who left the squad:', removed);
            // Persists and syncs the pruned lines, so the other coach in this
            // game merges them (fresh per-line stamps win).
            saveAllTeamsData();
        }
    }

    if (isGameScreenVisible()) {
        updateHeaderTeamIdentities();
        updateGameLogPanel();
        updateSelectLinePanel();
        updatePlayByPlayPanelState();
    }

    if (source === 'server') {
        const text = describeSquadChange(previous, current, { pointInProgress });
        if (text) showControllerToast(text, 'info', 8000);
    }
});

// The play of the game on screen was replaced with the server's, outside the
// Line Coach / viewer refresh above (store/sync.js has already put it in
// place). Redraw from it, and say so when it is news:
//
//   'other-device'  play recorded on another device was taken with nothing
//                   of this device's set aside: the recorder's pull found it
//                   (takeOtherDevicePlay), a sync from a stale copy was told
//                   of it, or it arrived while this device was asleep.
//                   Announced here, whatever tab is open.
//   'conflict'      the server kept its copy over play this device sent; the
//                   conflict toast (store/sync.js afterGameSync) says so.
//   'wake'          a Line Coach or viewer woke to newer play: just redraw.
document.addEventListener('breakside:game-replaced', (e) => {
    const game = currentGameFn();
    if (!game || !e.detail || game.id !== e.detail.gameId) return;
    if (isGameScreenVisible()) {
        updateGameScreenAfterRefresh();
        updatePlayByPlayPanelState();
    }
    announceOtherDevicePlay(game, e.detail);
});

// The toast for play taken from another device, kept so a newer one replaces
// it rather than stacking under it.
let otherDeviceToast = null;

/**
 * Tell the coach that another device recorded into the game on screen. Two
 * copies of one account both record as the Active Coach, so neither is the
 * other's viewer: without this the play just changes under the coach.
 *
 * Not for every event the other device records: when its first play arrives
 * since this device last recorded (`first`), and whenever the score or the
 * number of points changes. In between, the log simply follows along, as it
 * does for a Line Coach.
 * @param {object} game - the Game on screen
 * @param {{source: string, first: boolean, scoreChanged: boolean,
 *     pointCountChanged: boolean}} detail
 */
function announceOtherDevicePlay(game, detail) {
    if (detail.source !== 'other-device') return;
    if (!detail.first && !detail.scoreChanged && !detail.pointCountChanged) return;
    if (otherDeviceToast && otherDeviceToast.parentElement) dismissToast(otherDeviceToast);
    otherDeviceToast = showControllerToast(otherDeviceMessage({
        scoreChanged: detail.scoreChanged,
        us: game.scores ? game.scores[Role.TEAM] : undefined,
        them: game.scores ? game.scores[Role.OPPONENT] : undefined,
    }), 'info', 6000);
}

// --- ES-module exports ---
export {
    enterGameScreen, exitGameScreen,
    updateGameScreenScore, updateGameLogEvents,
    startGameStateRefresh, stopGameStateRefresh, noteGameStateRefreshed,
};
// window survivor: late-bound back-edge hook (called by game/gameLogic.js,
// game/pointManagement.js, screens/navigation.js, teams/rosterManagement.js,
// teams/teamList.js — all evaluate before this file)
window.enterGameScreen = enterGameScreen;
// window survivor: late-bound back-edge hook (called by auth/loginScreen.js,
// game/controllerState.js, game/gameLogic.js — all evaluate before this file)
window.exitGameScreen = exitGameScreen;
// window survivor: late-bound back-edge hook (called by game/gameLogic.js)
window.updateGameScreenScore = updateGameScreenScore;
// window survivor: late-bound back-edge hook (called by ui/eventLogDisplay.js)
window.updateGameLogEvents = updateGameLogEvents;
// window survivor: late-bound back-edges for ui/panelSystem.js (tab switch) —
// panelSystem sits above this layer and cannot import it.
window.replayView = { onLogTabShown, onLogTabHidden, destroy: destroyReplayView };
// window survivor: late-bound back-edge hook (called window-qualified by
// game/controllerState.js, which evaluates before this file)
window.startGameStateRefresh = startGameStateRefresh;
// window survivor: late-bound back-edge hook (called window-qualified by
// game/controllerState.js)
window.stopGameStateRefresh = stopGameStateRefresh;
// window survivor: late-bound back-edge hook (called window-qualified by
// game/controllerState.js's wake handler, right after it restarts the loop)
window.noteGameStateRefreshed = noteGameStateRefreshed;
// Dropped shims (zero external references found): updateGameScreenRoleButtons,
// updateGameLogPanel, updateGameLogStatus. window.escapeHtml dropped with the
// G6 renderer merge: escapeHtml is a leaf module of its own
// (utils/escapeHtml.js), which every former window-consumer imports.
