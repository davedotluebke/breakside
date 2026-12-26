/*
 * Game screen — menu, game-event handlers, sub modal & play-by-play panel state.
 * Wires the game menu / tab controls, handles PBP score/undo/sub buttons and
 * game events (timeout, half, switch sides, end game), and manages the
 * play-by-play panel/start-point button state.
 * Split from the former monolithic gameScreen.js (refactor, no behavior change).
 */
import { Role, Gender, Other, Possession, isTestGame, stampEvent } from '../store/models.js';
import {
    teams, currentTeam, currentEvent, saveAllTeamsData, getActiveRoster,
    serializeTournamentEvent, canManageCurrentTeam,
} from '../store/storage.js';
import { isScrimmageGame } from '../store/scrimmage.js';
import {
    currentGame, getLatestPoint, isPointInProgress,
    determineStartingPosition, formatPlayerName,
    buildPlayerNameResolver, buildPointMembership, buildPointPlayerLookup,
} from '../utils/helpers.js';
import { refreshPendingLineFromCloud, getEventFromCloud } from '../store/sync.js';
import { resetPendingLinesAtPointEnd } from '../store/pendingLineLogic.js';
import { logEvent } from '../ui/eventLogDisplay.js';
import {
    hideGameScreen, setPanelVisible, switchTab, getActiveTab,
    updateSegmentedSlider,
} from '../ui/panelSystem.js';
import {
    showScreen, showEditRosterScreen, showEditRosterSubscreen,
    showStartGameScreen,
} from '../screens/navigation.js';
import { showSelectTeamScreen, endOtherScrimmageHalves } from '../teams/teamList.js';
import { showEditSquadsDialog } from '../teams/scrimmageDialogs.js';
import { showEventRosterUI } from '../teams/eventRoster.js';
import { showTeamSettingsScreen } from '../teams/teamSettings.js';
import { showGameSummaryPostGame } from '../teams/gameSummary.js';
import { showShareGameDialog } from './shareGame.js';
import { showConnectionInfo } from '../teams/syncStatusUI.js';
import { moveToNextPoint, stopCountdown } from './pointManagement.js';
import { undoEvent, appVersion } from './gameLogic.js';
import {
    getControllerState, isActiveCoach, isLineCoach, releaseControllerRole,
    stopControllerPolling, getPollingGameId, showControllerToast,
    handleActiveCoachClick, handleLineCoachClick, canEditPlayByPlay,
    hasOtherCopyInGame,
} from './controllerState.js';
import { WHOLESALE_ICON_SVG, AUTO_ICON_SVG } from './gameScreenPanels.js';
import {
    handleTimerToggle, handleTimerPauseClick, updateTimerDisplay,
} from './gameTimer.js';
import { stopPointClock } from '../store/pointClock.js';
import {
    wireSelectLineEvents, handlePanelStartPoint, clearLineSelection,
    autoFillLineSelection, checkPanelGenderRatio, getEffectiveLineForNextPoint,
    getSelectedPlayersFromPanel, selectAppropriateLineAtPointEnd,
    updateSelectLinePanel, setLastConflictToastPointIndex,
} from './selectLine.js';
import {
    exitGameScreen, updateGameScreenScore, updateGameLogEvents,
    startGameStateRefresh,
} from './gameScreenSync.js';
// Cycle note: scoreAttribution/keyPlayDialog import nothing from this file
// (they pull from models/helpers/storage/gameLogic/pointManagement/
// controllerState only), and neither side calls across at module-eval time,
// so these back-edge imports are safe.
import { showScoreAttributionDialog } from '../playByPlay/scoreAttribution.js';
import { showKeyPlayDialog } from '../playByPlay/keyPlayDialog.js';
import { recordOpponentScore, handlePbpRulesControl, refreshRulesButtons } from './scrimmageVariations.js';
import { log } from '../utils/logger.js';

// =============================================================================
// Event Wiring
// =============================================================================

// Version overlay timeout
let gameVersionTimeout = null;

/**
 * Wire up all game screen event handlers
 */
function wireGameScreenEvents() {
    // Menu button - toggle dropdown
    const menuBtn = document.getElementById('gameMenuBtn');
    if (menuBtn) {
        menuBtn.addEventListener('click', handleGameMenuClick);
    }
    
    // Menu dropdown items
    const rejoinGameBtn = document.getElementById('menuRejoinGame');
    if (rejoinGameBtn) {
        rejoinGameBtn.addEventListener('click', handleRejoinGame);
    }

    const leaveGameBtn = document.getElementById('menuLeaveGame');
    if (leaveGameBtn) {
        leaveGameBtn.addEventListener('click', handleLeaveGame);
    }
    
    const endGameBtn = document.getElementById('menuEndGame');
    if (endGameBtn) {
        endGameBtn.addEventListener('click', handleEndGame);
    }
    
    const aboutBtn = document.getElementById('menuAbout');
    if (aboutBtn) {
        aboutBtn.addEventListener('click', handleMenuAbout);
    }

    const settingsBtn = document.getElementById('menuSettings');
    if (settingsBtn) {
        settingsBtn.addEventListener('click', () => {
            closeGameMenu();
            // Open the real per-device settings (Audio Narration, Sync, Field,
            // Hints). Same dialog the app-level hamburger's "Advanced Settings"
            // opens — the in-game menu previously showed a stale panel-drag
            // toggle instead.
            if (window.advancedSettings && typeof window.advancedSettings.showAdvancedSettings === 'function') {
                window.advancedSettings.showAdvancedSettings();
            }
        });
    }

    const rosterBtn = document.getElementById('menuRoster');
    if (rosterBtn) {
        rosterBtn.addEventListener('click', () => {
            closeGameMenu();
            if (typeof hideGameScreen === 'function') hideGameScreen();
            if (typeof showEditRosterScreen === 'function') {
                showEditRosterScreen('gameScreen');
            } else {
                showScreen('teamRosterScreen');
                if (typeof showEditRosterSubscreen === 'function') showEditRosterSubscreen();
            }
            // Ensure "Continue Game" button is active so user can return
            const continueBtn = document.getElementById('continueGameBtn');
            if (continueBtn) continueBtn.classList.remove('inactive');
        });
    }

    const gameSettingsBtn = document.getElementById('menuGameSettings');
    if (gameSettingsBtn) {
        gameSettingsBtn.addEventListener('click', () => {
            closeGameMenu();
            if (typeof hideGameScreen === 'function') hideGameScreen();
            if (typeof showStartGameScreen === 'function') {
                showStartGameScreen('gameScreen');
            }
        });
    }

    // Event Roster + Stats (event games only; shown by handleGameMenuClick).
    const eventRosterBtn = document.getElementById('menuEventRoster');
    if (eventRosterBtn) {
        eventRosterBtn.addEventListener('click', () => {
            closeGameMenu();
            openEventRosterFromGame();
        });
    }

    // Edit Squads (intrasquad scrimmage halves only; shown by handleGameMenuClick).
    const editSquadsBtn = document.getElementById('menuEditSquads');
    if (editSquadsBtn) {
        editSquadsBtn.addEventListener('click', () => {
            closeGameMenu();
            const game = typeof currentGame === 'function' ? currentGame() : null;
            if (!isScrimmageGame(game) || !currentTeam) return;
            showEditSquadsDialog(currentTeam, game.scrimmageId);
        });
    }

    const teamSettingsBtn = document.getElementById('menuTeamSettings');
    if (teamSettingsBtn) {
        teamSettingsBtn.addEventListener('click', () => {
            closeGameMenu();
            if (typeof hideGameScreen === 'function') hideGameScreen();
            if (typeof showTeamSettingsScreen === 'function') showTeamSettingsScreen('gameScreen');
        });
    }

    const shareGameBtn = document.getElementById('menuShareGame');
    if (shareGameBtn) {
        shareGameBtn.addEventListener('click', () => {
            closeGameMenu();
            showShareGameDialog(currentGame());
        });
    }

    const toggleRoleBtn = document.getElementById('menuToggleRoleButtons');
    if (toggleRoleBtn) {
        toggleRoleBtn.addEventListener('click', () => {
            closeGameMenu();
            const panel = document.getElementById('panel-roleButtons');
            const isVisible = panel && !panel.classList.contains('hidden');
            if (isVisible) {
                if (typeof setPanelVisible === 'function') setPanelVisible('roleButtons', false);
            } else {
                // Set the latch so auto-hide doesn't undo this
                if (typeof window.forceMultiCoachDetected === 'function') window.forceMultiCoachDetected();
                if (typeof setPanelVisible === 'function') setPanelVisible('roleButtons', true);
            }
        });
    }

    // Field tab orientation flips
    const swapHomeAwayBtn = document.getElementById('menuSwapHomeAway');
    if (swapHomeAwayBtn) {
        swapHomeAwayBtn.addEventListener('click', () => {
            closeGameMenu();
            if (window.fieldPbp && typeof window.fieldPbp.swapHomeAway === 'function') window.fieldPbp.swapHomeAway();
        });
    }
    const swapAttackDefendBtn = document.getElementById('menuSwapAttackDefend');
    if (swapAttackDefendBtn) {
        swapAttackDefendBtn.addEventListener('click', () => {
            closeGameMenu();
            if (window.fieldPbp && typeof window.fieldPbp.swapAttackDefend === 'function') window.fieldPbp.swapAttackDefend();
        });
    }
    const switchSidesBtn2 = document.getElementById('menuSwitchSides');
    if (switchSidesBtn2) {
        switchSidesBtn2.addEventListener('click', () => {
            closeGameMenu();
            // Same confirm flow as the Events modal's Swap O & D button.
            showSwapODModal();
        });
    }

    // Close menu when clicking outside
    document.addEventListener('click', (e) => {
        const dropdown = document.getElementById('gameMenuDropdown');
        const menuBtn = document.getElementById('gameMenuBtn');
        if (dropdown && dropdown.classList.contains('visible')) {
            if (!dropdown.contains(e.target) && e.target !== menuBtn) {
                closeGameMenu();
            }
        }
    });
    
    // Wire up Play-by-Play panel events
    wirePlayByPlayEvents();
    
    // Wire up Select Next Line panel events
    wireSelectLineEvents();
    
    // Logo tap - show version
    const logo = document.getElementById('gameScreenLogo');
    const versionOverlay = document.getElementById('gameVersionOverlay');
    if (logo && versionOverlay) {
        logo.addEventListener('click', (e) => {
            e.preventDefault();
            e.stopPropagation();
            
            // Clear any existing timeout
            if (gameVersionTimeout) {
                clearTimeout(gameVersionTimeout);
            }
            
            // Show version
            let versionText = typeof appVersion !== 'undefined' && appVersion
                ? `v${appVersion.version} (${appVersion.build})`
                : 'v?.?.?';
            if (window.APP_DEPLOY_LABEL) {
                versionText += ` [${window.APP_DEPLOY_LABEL}]`;
            }
            versionOverlay.textContent = versionText;
            versionOverlay.classList.add('visible');
            
            // Hide after 3 seconds
            gameVersionTimeout = setTimeout(() => {
                versionOverlay.classList.remove('visible');
            }, 3000);
        });
    }
    
    // Timer toggle (clicking on timer value/label area)
    const timerContainer = document.getElementById('gameTimerContainer');
    if (timerContainer) {
        timerContainer.addEventListener('click', (e) => {
            // Only toggle if not clicking the pause button
            if (!e.target.closest('.header-timer-pause-btn')) {
                handleTimerToggle();
            }
        });
    }
    
    // Timer pause button
    const pauseBtn = document.getElementById('gameTimerPauseBtn');
    if (pauseBtn) {
        pauseBtn.addEventListener('click', handleTimerPauseClick);
    }
    
    // Role buttons
    const activeCoachBtn = document.getElementById('gameActiveCoachBtn');
    const lineCoachBtn = document.getElementById('gameLineCoachBtn');
    
    if (activeCoachBtn) {
        activeCoachBtn.addEventListener('click', () => {
            if (typeof handleActiveCoachClick === 'function') {
                handleActiveCoachClick();
            }
        });
    }
    
    if (lineCoachBtn) {
        lineCoachBtn.addEventListener('click', () => {
            if (typeof handleLineCoachClick === 'function') {
                handleLineCoachClick();
            }
        });
    }

    // Segmented tab control
    wireTabControlEvents();
}

/**
 * Wire up segmented tab control events
 */
function wireTabControlEvents() {
    const segControl = document.getElementById('headerSegControl');
    if (!segControl) return;

    const buttons = segControl.querySelectorAll('button[data-tab]');
    buttons.forEach(btn => {
        btn.addEventListener('click', () => {
            if (btn.classList.contains('disabled')) return;
            if (typeof switchTab === 'function') {
                switchTab(btn.dataset.tab);
            }
        });
    });

    // Position slider on initial active button
    requestAnimationFrame(() => {
        if (typeof updateSegmentedSlider === 'function') {
            updateSegmentedSlider();
        }
    });

    // Reposition slider on resize / orientation change. Defer to the next
    // frame so the measurement runs after the browser has reflowed to the
    // new viewport — measuring synchronously here reads stale (pre-reflow)
    // button geometry, which left the slider mis-sized when rotating back
    // to portrait. orientationchange is included because some mobile
    // browsers fire it without a paired resize.
    const repositionSlider = () => {
        requestAnimationFrame(() => {
            if (typeof updateSegmentedSlider === 'function') {
                updateSegmentedSlider();
            }
        });
    };
    window.addEventListener('resize', repositionSlider);
    window.addEventListener('orientationchange', repositionSlider);
}

/**
 * Handle menu button click - toggle dropdown menu
 */
function handleGameMenuClick(e) {
    e.stopPropagation();
    const dropdown = document.getElementById('gameMenuDropdown');
    if (dropdown) {
        dropdown.classList.toggle('visible');

        // Show "Rejoin Game" whenever controller polling isn't active.
        // The previous version also required `currentGame()` to return a
        // game with an id, but in the PWA-reload-from-background case
        // `currentTeam` may not have been restored yet — leaving the
        // user looking at a stale game-screen DOM with no live state, and
        // hiding the very button they need. The handler itself bails
        // gracefully if there's nothing to rejoin.
        const rejoinGameBtn = document.getElementById('menuRejoinGame');
        if (rejoinGameBtn) {
            const pollingActive = (typeof window.isControllerPollingActive === 'function')
                && window.isControllerPollingActive();
            const showRejoin = !pollingActive;
            rejoinGameBtn.style.display = showRejoin ? '' : 'none';
            log('🔌 Rejoin Game visibility:',
                { pollingActive, showRejoin,
                  pollingGameId: (typeof window.getPollingGameId === 'function') ? window.getPollingGameId() : '(unavailable)',
                  hasCurrentGame: !!(typeof currentGame === 'function' && currentGame()?.id) });
        } else {
            console.warn('🔌 Rejoin Game button not found in DOM — HTML may be stale');
        }

        // Edit Squads: a scrimmage half only. Event Roster + Stats: an event
        // game only. Share Game: any game. All three are team administration
        // (a squad PATCH, an event PUT, a share link), so coaches only — not
        // a viewer, and not a stat keeper (store/roles.js).
        const editSquadsBtn = document.getElementById('menuEditSquads');
        const eventRosterBtn = document.getElementById('menuEventRoster');
        const shareGameBtn = document.getElementById('menuShareGame');
        if (editSquadsBtn || eventRosterBtn || shareGameBtn) {
            const game = typeof currentGame === 'function' ? currentGame() : null;
            const manages = canManageCurrentTeam();
            if (editSquadsBtn) {
                editSquadsBtn.style.display = (isScrimmageGame(game) && manages) ? '' : 'none';
            }
            if (eventRosterBtn) {
                const inEvent = !!(game && game.eventId) && !isScrimmageGame(game);
                eventRosterBtn.style.display = (inEvent && manages) ? '' : 'none';
            }
            if (shareGameBtn) {
                shareGameBtn.style.display = manages ? '' : 'none';
            }
        }

        // Field orientation flips only make sense on the Field tab — show them
        // there, hide elsewhere.
        const onFieldTab = (typeof window.getActiveTab === 'function') && window.getActiveTab() === 'field';
        ['menuFieldFlipDivider', 'menuSwapHomeAway', 'menuSwapAttackDefend', 'menuSwitchSides'].forEach(id => {
            const el = document.getElementById(id);
            if (el) el.style.display = onFieldTab ? '' : 'none';
        });

        // Update role buttons toggle label
        const toggleRoleBtn = document.getElementById('menuToggleRoleButtons');
        if (toggleRoleBtn) {
            const rolePanel = document.getElementById('panel-roleButtons');
            const roleVisible = rolePanel && !rolePanel.classList.contains('hidden');
            toggleRoleBtn.innerHTML = roleVisible
                ? '<i class="fas fa-user-tag"></i> Hide Role Buttons'
                : '<i class="fas fa-user-tag"></i> Show Role Buttons';
        }

        // Hide End Game for viewers, disable for non-role-holding coaches
        const endGameBtn = document.getElementById('menuEndGame');
        if (endGameBtn) {
            const viewerMode = typeof window.isViewer === 'function' && window.isViewer();
            if (viewerMode) {
                endGameBtn.style.display = 'none';
            } else {
                endGameBtn.style.display = '';
                const canEnd = canEditPlayByPlay() ||
                    (typeof isLineCoach === 'function' && isLineCoach());
                endGameBtn.disabled = !canEnd;
                endGameBtn.title = canEnd ? 'End the game' : 'Only Active or Line Coach can end the game';
            }
        }
    }
}

/**
 * Event Roster + Stats from the in-game menu: the screen an event card's
 * button opens, returning to this game (teams/eventRoster.js, returnTo
 * 'gameScreen'). It edits the server's copy of the event — another coach
 * may have changed it since this device entered the game — and falls back
 * to the copy this device holds when the server is out of reach, so the
 * roster can still be fixed from a sideline with no signal. Why this exists:
 * a late arrival re-checked on the event roster used to be reachable only by
 * leaving the game, and a game started from a stale event copy never showed
 * them on the Line tab at all (ARCHITECTURE.md § Tournament Events and
 * Phases, "Editing the event roster during an event").
 */
async function openEventRosterFromGame() {
    const game = typeof currentGame === 'function' ? currentGame() : null;
    if (!game || !game.eventId) return;
    let event = null;
    try {
        event = await getEventFromCloud(game.eventId);
    } catch (error) {
        log('Event fetch failed; editing the copy this device holds', error);
        if (currentEvent && currentEvent.id === game.eventId) {
            event = serializeTournamentEvent(currentEvent);
        }
    }
    if (!event) {
        showControllerToast('Could not load the event roster — check your connection', 'error', 5000);
        return;
    }
    hideGameScreen();
    showEventRosterUI(event, { returnTo: 'gameScreen' });
}

/**
 * Close the menu dropdown
 */
function closeGameMenu() {
    const dropdown = document.getElementById('gameMenuDropdown');
    if (dropdown) {
        dropdown.classList.remove('visible');
    }
}

/**
 * Handle "Rejoin Game" — re-establish controller polling without
 * leaving the game screen.
 *
 * Triggered when the user is still on the game screen but polling has
 * been stopped (PWA reload from background, network blip, etc.). The
 * fix is just to call startControllerPolling with the current in-memory
 * game id; that re-installs the ping interval, fetches fresh server
 * state, and the existing role-claim UI handles re-acquiring roles.
 */
function handleRejoinGame() {
    closeGameMenu();

    // Try a couple of paths to find the in-progress game id. The
    // straightforward `currentGame()` works in the common case, but if
    // the JS context restarted (PWA reloaded from background) and
    // `currentTeam` hasn't been restored yet, we may need to look in
    // localStorage. As a last resort, walk the in-memory `teams` array
    // for any non-ended game.
    let game = (typeof currentGame === 'function') ? currentGame() : null;
    let resolvedFrom = 'currentGame()';

    if (!game?.id && typeof teams !== 'undefined' && Array.isArray(teams)) {
        for (const team of teams) {
            if (!team?.games?.length) continue;
            const inProgress = team.games.find(g => g && !g.gameEndTimestamp);
            if (inProgress?.id) {
                game = inProgress;
                resolvedFrom = `teams[${team.teamName || '?'}].games`;
                break;
            }
        }
    }

    log('🔌 Rejoin Game tapped — resolved:', { game: game?.id, resolvedFrom });

    if (!game?.id) {
        if (typeof showControllerToast === 'function') {
            showControllerToast(
                'No in-progress game found — leave and rejoin from the team list',
                'warning', 4000);
        }
        return;
    }

    if (typeof window.startControllerPolling === 'function') {
        window.startControllerPolling(game.id);
    }
    // Game-state refresh may also have been stopped — restart it so the
    // viewer/Line-Coach branches see live updates again.
    if (typeof startGameStateRefresh === 'function') {
        startGameStateRefresh();
    }
    if (typeof showControllerToast === 'function') {
        showControllerToast('Reconnected — tap a role button to reclaim it', 'success', 3500);
    }
}

/**
 * Handle Leave Game - exit without ending
 */
function handleLeaveGame() {
    closeGameMenu();

    // Test games are leave/rejoined constantly during dev — skip the confirm.
    const skipConfirm = typeof isTestGame === 'function'
        && typeof currentGame === 'function' && isTestGame(currentGame());
    if (skipConfirm || confirm('Leave this game? You can rejoin later.')) {
        // Release any held roles. releaseControllerRole requires the specific
        // role ('activeCoach'/'lineCoach') — calling it with none sends
        // {role: undefined} and releases nothing, leaving a stale holder until
        // ping-timeout. Release each role this user actually holds.
        //
        // Unless this account has another copy still in the game: the roles
        // are the account's, so releasing them here would take them from
        // that copy too, and the server then holds off giving them back for
        // a minute. The copy that stays keeps them.
        if (typeof releaseControllerRole === 'function') {
            const gameId = typeof getPollingGameId === 'function' ? getPollingGameId() : null;
            if (gameId && !hasOtherCopyInGame()) {
                const heldRoles = [];
                if (typeof isActiveCoach === 'function' && isActiveCoach()) heldRoles.push('activeCoach');
                if (typeof isLineCoach === 'function' && isLineCoach()) heldRoles.push('lineCoach');
                heldRoles.forEach(role => {
                    releaseControllerRole(gameId, role).catch(err => {
                        log(`Could not release ${role} role:`, err);
                    });
                });
            }
        }
        
        // Stop polling
        if (typeof stopControllerPolling === 'function') {
            stopControllerPolling();
        }
        
        // Exit game screen and return to team selection
        exitGameScreen();
        if (typeof showSelectTeamScreen === 'function') {
            showSelectTeamScreen();
        } else if (typeof showScreen === 'function') {
            showScreen('teamSelectScreen');
        }
    }
}

/**
 * Handle End Game - end the game (requires Active or Line Coach role)
 */
function handleEndGame() {
    closeGameMenu();
    
    // Check if user has permission
    const isActive = canEditPlayByPlay();
    const isLine = typeof isLineCoach === 'function' && isLineCoach();
    
    if (!isActive && !isLine) {
        if (typeof showControllerToast === 'function') {
            showControllerToast('Only Active or Line Coach can end the game', 'warning');
        }
        return;
    }

    endGameFlow();
}

/**
 * Shared end-game flow (menu End Game + Game Events modal End Game).
 * Confirms (skipped for test games), stops timers, stamps
 * gameEndTimestamp, exits to the post-game summary, and saves.
 *
 * On a squad-game the scrimmage ends as one thing: the other squad's game
 * is ended too (teams/teamList.js endOtherScrimmageHalves — a metadata
 * PATCH, like the card's End Scrimmage), and a coach tracking it is
 * returned to the team list by their next refresh.
 */
function endGameFlow() {
    const game = typeof currentGame === 'function' ? currentGame() : null;
    const scrimmage = isScrimmageGame(game);

    // Skip the confirm for test games (throwaway dev data).
    const skipEndConfirm = typeof isTestGame === 'function' && game && isTestGame(game);
    const question = scrimmage
        ? "End the scrimmage? Both squads' games will be ended, and a coach tracking the other squad is returned to the team list."
        : 'Are you sure you want to end the game?';
    if (!skipEndConfirm && !confirm(question)) {
        return;
    }

    // Stop any running timers
    if (typeof stopCountdown === 'function') {
        stopCountdown();
    }

    // Set game end timestamp
    const at = new Date();
    if (game) {
        game.gameEndTimestamp = at;
    }

    // Exit game screen
    exitGameScreen();

    // Show game summary screen
    if (typeof showGameSummaryPostGame === 'function') {
        showGameSummaryPostGame();
    }

    // Save data
    if (typeof saveAllTeamsData === 'function') {
        saveAllTeamsData();
    }

    if (scrimmage) {
        endOtherScrimmageHalves(game, at.toISOString()).then(ended => {
            if (ended > 0 && typeof showControllerToast === 'function') {
                showControllerToast(`${game.opponent}'s game is ended too`, 'info', 3500);
            }
        }).catch(err => console.warn('Could not end the other squad:', err));
    }
}

/**
 * Handle About/Version - show connection info toast
 */
function handleMenuAbout() {
    closeGameMenu();
    
    // Use the same function as the Online status tap
    if (typeof showConnectionInfo === 'function') {
        showConnectionInfo();
    }
}

// =============================================================================
// Play-by-Play Panel Events
// =============================================================================

// Track expanded state of Play-by-Play panel
let pbpExpandedRowVisible = false;

/**
 * Wire up Play-by-Play panel event handlers
 */
function wirePlayByPlayEvents() {
    // We Score button
    const weScoreBtn = document.getElementById('pbpWeScoreBtn');
    if (weScoreBtn) {
        weScoreBtn.addEventListener('click', handlePbpWeScore);
    }
    
    // They Score button
    const theyScoreBtn = document.getElementById('pbpTheyScoreBtn');
    if (theyScoreBtn) {
        theyScoreBtn.addEventListener('click', handlePbpTheyScore);
    }
    
    // Key Play button
    const keyPlayBtn = document.getElementById('pbpKeyPlayBtn');
    if (keyPlayBtn) {
        keyPlayBtn.addEventListener('click', handlePbpKeyPlay);
    }

    // Bank / Turnover / Missed / No Score (scrimmage variations)
    ['pbpRulesBankBtn', 'pbpRulesEndBtn'].forEach(id => {
        const btn = document.getElementById(id);
        if (btn) btn.addEventListener('click', () => handlePbpRulesControl(btn));
    });

    // More button (toggle expanded row)
    const moreBtn = document.getElementById('pbpMoreBtn');
    if (moreBtn) {
        moreBtn.addEventListener('click', togglePbpExpandedRow);
    }
    
    // Undo button
    const undoBtn = document.getElementById('pbpUndoBtn');
    if (undoBtn) {
        undoBtn.addEventListener('click', handlePbpUndo);
    }

    // Line tab's Undo + Events buttons — same handlers as the PBP row's
    // (role checks included). Visibility is managed by
    // updateLineTabStartPointBtn (shown only while the Line tab is active).
    const lineTabUndoBtn = document.getElementById('lineTabUndoBtn');
    if (lineTabUndoBtn) {
        lineTabUndoBtn.addEventListener('click', handlePbpUndo);
    }
    // The Log tab's footer Undo (game/gameScreenPanels.js createGameLogContent).
    const logUndoBtn = document.getElementById('logUndoBtn');
    if (logUndoBtn) {
        logUndoBtn.addEventListener('click', handlePbpUndo);
    }
    const lineTabGameEventsBtn = document.getElementById('lineTabGameEventsBtn');
    if (lineTabGameEventsBtn) {
        lineTabGameEventsBtn.addEventListener('click', handlePbpGameEvents);
    }
    
    // Sub Players button
    const subPlayersBtn = document.getElementById('pbpSubPlayersBtn');
    if (subPlayersBtn) {
        subPlayersBtn.addEventListener('click', handlePbpSubPlayers);
    }
    
    // Game Events button
    const gameEventsBtn = document.getElementById('pbpGameEventsBtn');
    if (gameEventsBtn) {
        gameEventsBtn.addEventListener('click', handlePbpGameEvents);
    }
    
    // Start Point button (shown when Select Line panel is minimized)
    const pbpStartPointBtn = document.getElementById('pbpStartPointBtn');
    if (pbpStartPointBtn) {
        pbpStartPointBtn.addEventListener('click', handlePanelStartPoint);
    }
}

/**
 * Toggle the Play-by-Play panel to medium layout when "..." is clicked
 * This expands the panel to show all action buttons
 */
function togglePbpExpandedRow() {
    // Expand the Play-by-Play panel to medium layout height
    // This uses the panelSystem API to resize the panel
    const panel = document.querySelector('.panel-playByPlay');
    if (!panel) return;
    
    const currentHeight = panel.getBoundingClientRect().height;
    const MEDIUM_MIN_HEIGHT = 160; // Content must be ≥120px for medium layout (+ ~36px title bar)

    if (currentHeight < MEDIUM_MIN_HEIGHT) {
        // Expand to medium height
        panel.style.height = `${MEDIUM_MIN_HEIGHT}px`;
        panel.style.flex = '0 0 auto';
        
        // Try to use panelSystem API if available
        if (typeof window.setPanelState === 'function') {
            window.setPanelState('playByPlay', { height: MEDIUM_MIN_HEIGHT });
        }
        
        // Trigger layout update
        updatePlayByPlayLayout();
    }
}

/**
 * Stop the point timer: fold the elapsed time since the point started into
 * totalPointTime and clear startTimestamp. Shared by the We Score / They
 * Score handlers.
 */
function stopPointTimeAccrual() {
    const point = getLatestPoint();
    if (point && point.startTimestamp) {
        point.totalPointTime = (point.totalPointTime || 0) + (Date.now() - new Date(point.startTimestamp).getTime());
        point.startTimestamp = null;
    }
}

/**
 * Handle "We Score" button click
 * Shows score attribution dialog from existing simpleModeScreen.js
 */
function handlePbpWeScore() {
    // Check if user has Active Coach role
    if (!canEditPlayByPlay()) {
        if (typeof showControllerToast === 'function') {
            showControllerToast('You need Play-by-Play control to record scores', 'warning');
        }
        return;
    }
    
    // A stopped clock (timeout / injury sub / pause) stays stopped here:
    // updateScore clears it when the score commits, and a cancelled
    // attribution leaves the stoppage — and its toast — in place.
    stopPointTimeAccrual();

    // Ensure the dialog is visible by moving it to body if needed
    ensureDialogVisible('scoreAttributionDialog');
    
    // Use the existing score attribution dialog from scoreAttribution.js.
    // Simple mode doesn't track O/D possession, so Callahan is a valid option
    // here (unlike the offense-only Field / Full PBP score flows).
    if (typeof showScoreAttributionDialog === 'function') {
        showScoreAttributionDialog({ callahanApplicable: true });
    } else {
        console.warn('showScoreAttributionDialog not available');
    }
}

/**
 * Handle "They Score" button click
 */
function handlePbpTheyScore() {
    // Check if user has Active Coach role
    if (!canEditPlayByPlay()) {
        if (typeof showControllerToast === 'function') {
            showControllerToast('You need Play-by-Play control to record scores', 'warning');
        }
        return;
    }
    
    // A stopped clock (timeout / injury sub / pause) stays stopped here:
    // updateScore clears it when the score commits, and a cancelled
    // attribution leaves the stoppage — and its toast — in place.
    stopPointTimeAccrual();

    // Record the score under the game's rules (gameLogic.recordScore: ends
    // the point and advances, or leaves a scrimmage conversion pending).
    // With two-point plays on, a chooser asks how much the score was worth
    // first (game/scrimmageVariations.js); moveToNextPoint already runs the
    // between-points transition.
    recordOpponentScore();
}

/**
 * Handle "Key Play" button click
 * Opens the existing key play dialog
 */
function handlePbpKeyPlay() {
    // Check if user has Active Coach role
    if (!canEditPlayByPlay()) {
        if (typeof showControllerToast === 'function') {
            showControllerToast('You need Play-by-Play control to record key plays', 'warning');
        }
        return;
    }
    
    // Ensure the dialog is visible by moving it to body if needed
    ensureDialogVisible('keyPlayDialog');
    
    // Use existing key play dialog from keyPlayDialog.js
    if (typeof showKeyPlayDialog === 'function') {
        showKeyPlayDialog();
    } else {
        console.warn('showKeyPlayDialog not available');
    }
}

/**
 * Handle "Undo" button click
 */
function handlePbpUndo() {
    // Check if user has Active Coach role
    if (!canEditPlayByPlay()) {
        if (typeof showControllerToast === 'function') {
            showControllerToast('You need Play-by-Play control to undo', 'warning');
        }
        return;
    }
    
    // Use existing undo functionality from gameLogic.js
    if (typeof undoEvent === 'function') {
        undoEvent();
        // Update the game log after undo
        updateGameLogEvents();
    } else {
        console.warn('undoEvent not available');
    }
}

/**
 * Handle "Sub Players" button click
 * Opens modal for mid-point injury substitutions
 */
function handlePbpSubPlayers() {
    // Check if user has Active Coach role
    if (!canEditPlayByPlay()) {
        if (typeof showControllerToast === 'function') {
            showControllerToast('You need Play-by-Play control to sub players', 'warning');
        }
        return;
    }
    
    // Check if point is in progress
    if (typeof isPointInProgress === 'function' && !isPointInProgress()) {
        if (typeof showControllerToast === 'function') {
            showControllerToast('No point in progress - use Select Next Line instead', 'info');
        }
        return;
    }
    
    showSubPlayersModal();
}

// =============================================================================
// Sub Players Modal (for mid-point injury substitutions)
// =============================================================================

/**
 * Create the Sub Players modal if it doesn't exist
 */
function createSubPlayersModal() {
    if (document.getElementById('subPlayersModal')) {
        return document.getElementById('subPlayersModal');
    }
    
    const modal = document.createElement('div');
    modal.id = 'subPlayersModal';
    modal.className = 'modal sub-players-modal';
    
    modal.innerHTML = `
        <div class="modal-content sub-players-modal-content">
            <div class="dialog-header prominent-dialog-header">
                <h2>Substitute Players</h2>
                <span class="close" id="subPlayersModalClose">&times;</span>
            </div>
            <div class="sub-players-info">
                <span id="subPlayersCount">7 selected</span>
                <span class="sub-players-actions">
                    <button class="select-line-action-btn" id="subWholesaleBtn" title="Clear all selected players">
                        ${WHOLESALE_ICON_SVG}<span class="select-line-action-label">Wholesale</span>
                    </button>
                    <button class="select-line-action-btn" id="subAutoBtn" title="Auto-fill empty slots to complete the line">
                        ${AUTO_ICON_SVG}<span class="select-line-action-label">Auto</span>
                    </button>
                </span>
            </div>
            <div class="sub-players-table-container" id="subPlayersTableContainer">
                <table class="panel-player-table" id="subPlayersTable">
                    <tbody>
                        <!-- Player rows populated dynamically -->
                    </tbody>
                </table>
            </div>
            <div class="sub-players-buttons">
                <button id="subPlayersCancelBtn" class="ge-btn">Cancel</button>
                <button id="subPlayersConfirmBtn" class="ge-btn ge-btn-confirm">Confirm</button>
            </div>
        </div>
    `;
    
    document.body.appendChild(modal);
    
    // Wire up event handlers
    document.getElementById('subPlayersModalClose').addEventListener('click', hideSubPlayersModal);
    document.getElementById('subPlayersCancelBtn').addEventListener('click', hideSubPlayersModal);
    document.getElementById('subPlayersConfirmBtn').addEventListener('click', confirmSubstitution);
    document.getElementById('subWholesaleBtn')?.addEventListener('click', () => clearLineSelection('sub'));
    document.getElementById('subAutoBtn')?.addEventListener('click', () => autoFillLineSelection('sub'));
    
    // Close modal when clicking outside
    modal.addEventListener('click', (e) => {
        if (e.target === modal) {
            hideSubPlayersModal();
        }
    });
    
    return modal;
}

/**
 * Show the Sub Players modal and populate with current point players.
 *
 * Reaching for Injury Sub is the stoppage: the point clock stops here, as
 * the dialog opens, not when the sub is confirmed — the coach may take a
 * while over the roster, and that time is not play (store/pointClock.js
 * § Stoppages). The stopped-clock toast waits for the dialog to close
 * (game/clockStoppedToast.js) and then shows the time since this moment.
 * Cancelling the dialog leaves the clock stopped: the stoppage was real,
 * and the next recorded play or the toast restarts it. A no-op unless the
 * clock was running (armed, already stopped, or between points).
 */
function showSubPlayersModal() {
    if (stopPointClock(getLatestPoint(), 'injury')) {
        if (typeof logEvent === 'function') logEvent('Point clock stopped — injury sub');
        updateTimerDisplay();
    }
    const modal = createSubPlayersModal();
    populateSubPlayersTable();
    modal.style.display = 'block';
}

/**
 * Hide the Sub Players modal
 */
function hideSubPlayersModal() {
    const modal = document.getElementById('subPlayersModal');
    if (modal) {
        modal.style.display = 'none';
    }
    // The stopped-clock toast held off while the dialog was up; show it now
    // rather than on the next 1 s tick.
    updateTimerDisplay();
}

/**
 * The players the injury-sub and correct-lineup dialogs offer. The whole
 * team roster, as always — except in a scrimmage, where only this squad's
 * players can come on (the other squad is the opposition), plus anyone on
 * the field right now who has since been moved off the squad: squads can be
 * edited mid-point and the point keeps its line, so they must stay listed to
 * be subbed out on purpose rather than dropped because the dialog forgot them.
 */
function substitutableRoster() {
    const game = typeof currentGame === 'function' ? currentGame() : null;
    if (!isScrimmageGame(game)) return (currentTeam && currentTeam.teamRoster) || [];
    const squad = getActiveRoster();
    const point = getLatestPoint();
    if (!point || !Array.isArray(point.players)) return squad;
    const lookup = buildPointPlayerLookup(game);
    const onField = point.players.map(entry => lookup(entry).player)
        .filter(player => player && !squad.includes(player));
    return onField.length ? [...squad, ...onField] : squad;
}

/**
 * Populate the Sub Players table with current roster
 * Current point players are checked, others are unchecked
 */
function populateSubPlayersTable() {
    const tableBody = document.querySelector('#subPlayersTable tbody');
    if (!tableBody) return;
    
    tableBody.innerHTML = '';
    
    const point = getLatestPoint();
    if (!currentTeam || !currentTeam.teamRoster || !point) {
        tableBody.innerHTML = '<tr><td colspan="2">No active point</td></tr>';
        return;
    }
    
    // Get current point players
    const currentPlayers = point.players || [];

    // Id-aware matching: point.players holds names OR player ids depending
    // on data era (see buildPlayerNameResolver) — raw name comparison left
    // every box unchecked on id-era games.
    const membership = buildPointMembership(currentGame());

    // Sort roster: current players first, then alphabetical
    const sortedRoster = [...substitutableRoster()].sort((a, b) => {
        const aInPoint = membership.onList(currentPlayers, a);
        const bInPoint = membership.onList(currentPlayers, b);
        if (aInPoint && !bInPoint) return -1;
        if (!aInPoint && bInPoint) return 1;
        return a.name.localeCompare(b.name);
    });
    
    sortedRoster.forEach(player => {
        const row = document.createElement('tr');
        
        // Checkbox cell
        const checkboxCell = document.createElement('td');
        checkboxCell.style.width = '40px';
        const checkbox = document.createElement('input');
        checkbox.type = 'checkbox';
        checkbox.checked = membership.onList(currentPlayers, player);
        checkbox.dataset.playerName = player.name;
        checkbox.addEventListener('change', updateSubPlayersCount);
        checkboxCell.appendChild(checkbox);
        row.appendChild(checkboxCell);
        
        // Name cell with gender color
        const nameCell = document.createElement('td');
        nameCell.textContent = typeof formatPlayerName === 'function' 
            ? formatPlayerName(player) 
            : player.name;
        if (player.gender === Gender.FMP) nameCell.classList.add('player-fmp');
        else if (player.gender === Gender.MMP) nameCell.classList.add('player-mmp');
        nameCell.style.cursor = 'pointer';
        nameCell.addEventListener('click', () => checkbox.click());
        row.appendChild(nameCell);
        
        tableBody.appendChild(row);
    });
    
    updateSubPlayersCount();
}

/**
 * Update the selected player count display
 */
function updateSubPlayersCount() {
    const countEl = document.getElementById('subPlayersCount');
    if (!countEl) return;

    const checkboxes = document.querySelectorAll('#subPlayersTable input[type="checkbox"]');
    const checkedCount = Array.from(checkboxes).filter(cb => cb.checked).length;
    
    countEl.textContent = `${checkedCount} selected`;
    
    // Update confirm button state
    const confirmBtn = document.getElementById('subPlayersConfirmBtn');
    if (confirmBtn) {
        // Disable if no players selected
        confirmBtn.disabled = checkedCount === 0;
    }
}

/**
 * Confirm the substitution and update the current point
 */
function confirmSubstitution() {
    const point = getLatestPoint();
    if (!point) {
        hideSubPlayersModal();
        return;
    }
    
    const checkboxes = document.querySelectorAll('#subPlayersTable input[type="checkbox"]');
    const checkedNames = [];

    checkboxes.forEach(cb => {
        if (cb.checked) {
            checkedNames.push(cb.dataset.playerName);
        }
    });

    // Determine who came in and who went out. point.players entries may be
    // names OR player ids depending on data era (see buildPlayerNameResolver)
    // while the checkboxes always carry current roster names — diff on the
    // resolved stable key, never on raw strings (a raw diff on an id-era
    // point counted the whole line as "everyone out, everyone in"). Entries
    // that stay keep their original stored form (same era-preserving
    // convention as applyLineupCorrection); incoming players are recorded by
    // name, today's write format.
    const previousPlayers = point.players || [];
    const resolve = buildPlayerNameResolver(currentGame(), { quiet: true });
    const prevByKey = new Map();
    previousPlayers.forEach(entry => {
        const key = resolve(entry);
        if (!prevByKey.has(key)) prevByKey.set(key, entry);
    });
    const checkedKeys = new Set(checkedNames.map(name => resolve(name)));

    const newPlayers = checkedNames.map(name => {
        const prev = prevByKey.get(resolve(name));
        return prev !== undefined ? prev : name;
    });
    const playersOut = previousPlayers.filter(entry => !checkedKeys.has(resolve(entry)));
    const playersIn = checkedNames.filter(name => !prevByKey.has(resolve(name)));

    // Nothing changed
    if (playersOut.length === 0 && playersIn.length === 0) {
        hideSubPlayersModal();
        return;
    }

    // Snapshot the pre-sub state BEFORE applying the sub — the Other event
    // below carries these so undoEvent can restore the roster exactly.
    const playersBefore = [...previousPlayers];
    const subbedOutBefore = [...(point.substitutedOutPlayers || [])];
    const subbedInBefore = [...(point.substitutedInPlayers || [])];

    // Track substituted-out players for points-played counting
    if (!point.substitutedOutPlayers) {
        point.substitutedOutPlayers = [];
    }
    playersOut.forEach(p => {
        if (!point.substitutedOutPlayers.includes(p)) {
            point.substitutedOutPlayers.push(p);
        }
    });

    // Track substituted-in players too — they also played only part of the
    // point, so the line table italicizes them the same as subbed-out.
    if (!point.substitutedInPlayers) {
        point.substitutedInPlayers = [];
    }
    playersIn.forEach(p => {
        if (!point.substitutedInPlayers.includes(p)) {
            point.substitutedInPlayers.push(p);
        }
    });
    
    // Update current point players
    point.players = newPlayers;

    // Log substitution event(s)
    // Get the current possession to add the event to. If none exists yet
    // (a Simple-mode offense point has no possessions until a score or key
    // play), CREATE one matching the point's starting side rather than
    // silently dropping the event — an unrecorded sub is invisible to undo
    // and to the game log. (With no events yet, the current mode IS the
    // starting side, so the created possession's type is accurate.)
    let currentPossession = point.possessions.length > 0
        ? point.possessions[point.possessions.length - 1]
        : null;
    if (!currentPossession) {
        currentPossession = new Possession(point.startingPosition !== 'defense');
        point.possessions.push(currentPossession);
    }

    // Create description for the substitution. playersOut may hold id-era
    // entries — resolve to display names so the toast/log never shows raw ids.
    const lookup = buildPointPlayerLookup(currentGame());
    const firstNameOf = entry => lookup(entry).name.split(' ')[0];
    let subDescription = '';
    if (playersIn.length > 0 && playersOut.length > 0) {
        // Format: "Sub: Alice, Bob in for Charlie, Eve"
        const inNames = playersIn.map(firstNameOf).join(', ');
        const outNames = playersOut.map(firstNameOf).join(', ');
        subDescription = `Sub: ${inNames} in for ${outNames}`;
    } else if (playersIn.length > 0) {
        const inNames = playersIn.map(firstNameOf).join(', ');
        subDescription = `Sub: ${inNames} added`;
    } else if (playersOut.length > 0) {
        const outNames = playersOut.map(firstNameOf).join(', ');
        subDescription = `Sub: ${outNames} removed`;
    }
    
    // The clock stopped when the Sub dialog opened (showSubPlayersModal), so
    // this is normally a no-op; it is the safety net for a dialog opened
    // with the clock not yet running. Either way the banked play time below
    // is the play clock at the sub.
    const clockStopped = stopPointClock(point, 'injury');

    // Create an Other event with the injury flag, description, the pre-sub
    // roster snapshots undoEvent needs to reverse the sub, and the play
    // clock at the sub, which splits the point's time between the outgoing
    // and incoming players (store/pointPlayTime.js).
    const subEvent = new Other({
        injury: true,
        description: subDescription,
        playersBefore: playersBefore,
        subbedOutBefore: subbedOutBefore,
        subbedInBefore: subbedInBefore,
        playTimeAtSub: point.totalPointTime || 0,
    });

    currentPossession.events.push(stampEvent(subEvent));

    if (clockStopped) {
        if (typeof logEvent === 'function') logEvent('Point clock stopped — injury sub');
        updateTimerDisplay();
    }

    // Log to event log
    if (typeof logEvent === 'function') {
        logEvent(subDescription);
    }
    
    // Save and update UI
    if (typeof saveAllTeamsData === 'function') {
        saveAllTeamsData();
    }
    
    hideSubPlayersModal();
    
    // Update game log if it exists
    if (typeof updateGameLogEvents === 'function') {
        updateGameLogEvents();
    }
    
    // Show confirmation toast
    if (typeof showControllerToast === 'function') {
        showControllerToast(subDescription, 'success');
    }
}

/**
 * Handle "Game Events" button click
 * Opens modal with End Game, Timeout, Half Time, Switch Sides
 */
function handlePbpGameEvents() {
    // Check if user has Active Coach role
    if (!canEditPlayByPlay()) {
        if (typeof showControllerToast === 'function') {
            showControllerToast('You need Play-by-Play control to manage game events', 'warning');
        }
        return;
    }
    
    showGameEventsModal();
}

/**
 * Ensure a dialog element is visible by moving it to body if needed.
 * This fixes the issue where dialogs could be hidden by parent elements
 * when the game screen container is active (parent has display: none !important).
 * @param {string} dialogId - The ID of the dialog element
 */
function ensureDialogVisible(dialogId) {
    const dialog = document.getElementById(dialogId);
    if (!dialog) return;
    
    // If dialog's parent is not body, move it to body
    // This ensures it can be displayed above all other content
    if (dialog.parentElement !== document.body) {
        document.body.appendChild(dialog);
        log(`📦 Moved ${dialogId} to body for visibility`);
    }
}

/**
 * Transition UI to "between points" state after a score.
 * - Update the score display and game log
 * - Maximize the Select Next Line panel
 * - Minimize the Play-by-Play panel
 */
function transitionToBetweenPoints() {
    // Reset conflict tracking for new between-points phase (module-scoped
    // state owned by game/selectLine.js — written via its exported setter)
    setLastConflictToastPointIndex(-1);
    
    // Update score display
    let game;
    if (typeof currentGame === 'function') {
        game = currentGame();
    } else if (typeof currentGame !== 'undefined') {
        game = currentGame;
    }
    
    if (game) {
        const usScore = game.scores ? game.scores[Role.TEAM] : 0;
        const themScore = game.scores ? game.scores[Role.OPPONENT] : 0;
        updateGameScreenScore(usScore, themScore);
        
        // Default next-line selection to the 7 who finished the point
        // (reflects any mid-point subs) — pure logic extracted to
        // store/pendingLineLogic.js (see its doc for the point-start
        // timestamp subtleties and the empty-line fallbacks; unit-tested
        // in tests/unit/pendingLineLogic.test.mjs).
        resetPendingLinesAtPointEnd(game);

        // Refresh pending line selections from cloud (for multi-device sync)
        // This ensures Active Coach sees Line Coach's selections after point ends
        if (game.id && typeof refreshPendingLineFromCloud === 'function') {
            refreshPendingLineFromCloud(game.id).then(updated => {
                if (updated) {
                    // Re-update the panel with fresh data
                    updateSelectLinePanel();
                }
            }).catch(err => {
                console.warn('Failed to refresh pending line:', err);
            });
        }
    }
    
    // Update game log
    updateGameLogEvents();
    
    // Auto-select appropriate line type based on who scored
    selectAppropriateLineAtPointEnd();
    
    // Update Select Next Line panel with latest data
    updateSelectLinePanel();

    // Update Play-by-Play panel state (buttons now disabled since point ended)
    updatePlayByPlayPanelState();

    // Save data
    if (typeof saveAllTeamsData === 'function') {
        saveAllTeamsData();
    }
}

/**
 * Show the Game Events modal
 */
function showGameEventsModal() {
    // Check if modal already exists
    let modal = document.getElementById('gameEventsModal');
    if (!modal) {
        modal = createGameEventsModal();
        document.body.appendChild(modal);
    }
    
    // Show modal FIRST — updateGameEventsModalState early-returns while the
    // modal is display:none, so updating before showing left stale states on
    // every reopen (e.g. mid-point Injury-Sub-enabled states surviving into
    // a between-points open).
    modal.style.display = 'flex';

    // Update button states based on game state
    updateGameEventsModalState();
}

/**
 * Create the Game Events modal
 * @returns {HTMLElement}
 */
function createGameEventsModal() {
    const modal = document.createElement('div');
    modal.id = 'gameEventsModal';
    modal.className = 'modal game-events-modal';
    
    modal.innerHTML = `
        <div class="modal-content game-events-modal-content">
            <div class="dialog-header prominent-dialog-header">
                <h2>Game Events</h2>
                <span class="close" id="gameEventsModalClose">&times;</span>
            </div>
            <div class="game-events-buttons">
                <button id="geTimeoutBtn" class="ge-btn ge-btn-timeout">
                    <i class="fas fa-hand-paper"></i>
                    <span>Timeout</span>
                </button>
                <button id="geInjurySubBtn" class="ge-btn ge-btn-injurysub">
                    <i class="fas fa-exchange-alt"></i>
                    <span>Injury Sub</span>
                </button>
                <button id="geCorrectLineupBtn" class="ge-btn ge-btn-correctlineup" title="Swap a mistakenly-entered player for the right one — reassigns this point's stats">
                    <i class="fas fa-user-edit"></i>
                    <span>Correct Lineup</span>
                </button>
                <button id="geHalfTimeBtn" class="ge-btn ge-btn-halftime">
                    <i class="fas fa-pause-circle"></i>
                    <span>Half Time</span>
                </button>
                <button id="geSwitchSidesBtn" class="ge-btn ge-btn-switch" title="Force-swap which team pulls next (manual correction — not halftime)">
                    <i class="fas fa-random"></i>
                    <span>Swap O &amp; D</span>
                </button>
                <button id="geEndGameBtn" class="ge-btn ge-btn-endgame">
                    <i class="fas fa-flag-checkered"></i>
                    <span>End Game</span>
                </button>
            </div>
        </div>
    `;
    
    // Wire up modal events
    const closeBtn = modal.querySelector('#gameEventsModalClose');
    if (closeBtn) {
        closeBtn.addEventListener('click', hideGameEventsModal);
    }
    
    // Close on backdrop click
    modal.addEventListener('click', (e) => {
        if (e.target === modal) {
            hideGameEventsModal();
        }
    });
    
    // Timeout button
    const timeoutBtn = modal.querySelector('#geTimeoutBtn');
    if (timeoutBtn) {
        timeoutBtn.addEventListener('click', handleGameEventTimeout);
    }

    // Injury Sub button — same flow as the top-level Sub button on Simple
    // mode's PBP panel; available redundantly via the Events modal so
    // Full mode (which doesn't expose a top-level Sub) can still reach it.
    const injurySubBtn = modal.querySelector('#geInjurySubBtn');
    if (injurySubBtn) {
        injurySubBtn.addEventListener('click', handleGameEventInjurySub);
    }

    // Correct Lineup button — fix a wrong player entered on the line
    const correctLineupBtn = modal.querySelector('#geCorrectLineupBtn');
    if (correctLineupBtn) {
        correctLineupBtn.addEventListener('click', handleGameEventCorrectLineup);
    }

    // Half Time button
    const halfTimeBtn = modal.querySelector('#geHalfTimeBtn');
    if (halfTimeBtn) {
        halfTimeBtn.addEventListener('click', handleGameEventHalfTime);
    }
    
    // Switch Sides button
    const switchSidesBtn = modal.querySelector('#geSwitchSidesBtn');
    if (switchSidesBtn) {
        switchSidesBtn.addEventListener('click', handleGameEventSwitchSides);
    }
    
    // End Game button
    const endGameBtn = modal.querySelector('#geEndGameBtn');
    if (endGameBtn) {
        endGameBtn.addEventListener('click', handleGameEventEndGame);
    }
    
    return modal;
}

/**
 * Hide the Game Events modal
 */
function hideGameEventsModal() {
    const modal = document.getElementById('gameEventsModal');
    if (modal) {
        modal.style.display = 'none';
    }
}

/**
 * Handle Injury Sub from the Game Events modal. Routes through
 * handlePbpSubPlayers so the role check + point-in-progress guard +
 * sub-players modal all work the same as Simple mode's top-level Sub
 * button. Closes this modal first so the user sees the sub-players
 * UI cleanly.
 */
function handleGameEventInjurySub() {
    // Between points the button renders disabled (class-only, so this
    // handler still runs) — surface the same toast as the dedicated Sub
    // button rather than doing nothing, and keep the Events modal open.
    if (typeof isPointInProgress === 'function' && !isPointInProgress()) {
        if (typeof showControllerToast === 'function') {
            showControllerToast('No point in progress - use Select Next Line instead', 'info');
        }
        return;
    }
    hideGameEventsModal();
    if (typeof handlePbpSubPlayers === 'function') {
        handlePbpSubPlayers();
    }
}

// =============================================================================
// Correct Lineup (fix a wrong player entered on the current point's line)
// =============================================================================

// Selected players for the Correct Lineup dialog (Player objects or null).
let correctLineupMistaken = null;
let correctLineupCorrect = null;

/**
 * Handle Correct Lineup from the Game Events modal. Mid-point only: the
 * correction rewrites the current point's membership and events, which only
 * makes sense while that point is still the latest thing being recorded.
 * Between points the button renders disabled (class-only) — explain why.
 */
function handleGameEventCorrectLineup() {
    if (typeof isPointInProgress === 'function' && !isPointInProgress()) {
        if (typeof showControllerToast === 'function') {
            showControllerToast('No point in progress — Correct Lineup fixes the current point', 'info');
        }
        return;
    }
    if (!canEditPlayByPlay()) {
        if (typeof showControllerToast === 'function') {
            showControllerToast('You need Play-by-Play control to correct the lineup', 'warning');
        }
        return;
    }
    hideGameEventsModal();
    showCorrectLineupModal();
}

/**
 * Create the Correct Lineup modal if it doesn't exist. Two columns:
 * the mistaken player (currently on the line, comes off) and the correct
 * player (from the bench, goes on). Unlike the score dialog's cross-column
 * disabling, the same player structurally can't appear in both columns —
 * one lists only on-line players, the other only bench players.
 */
function createCorrectLineupModal() {
    if (document.getElementById('correctLineupModal')) {
        return document.getElementById('correctLineupModal');
    }

    const modal = document.createElement('div');
    modal.id = 'correctLineupModal';
    modal.className = 'modal game-events-modal';

    modal.innerHTML = `
        <div class="modal-content game-events-modal-content correct-lineup-modal-content">
            <div class="dialog-header prominent-dialog-header">
                <h2>Correct Lineup</h2>
                <span class="close" id="correctLineupModalClose">&times;</span>
            </div>
            <p class="text-hint">Put the wrong player on the line? Pick the player entered
            by mistake and the player actually on the field. Everything recorded this
            point — throws, defense, playing time — moves to the correct player.
            (For a real player change, use Injury Sub instead.)</p>
            <div class="correct-lineup-columns">
                <div class="correct-lineup-column">
                    <h3>Entered by mistake</h3>
                    <div class="player-buttons" id="clMistakenButtons"></div>
                </div>
                <div class="correct-lineup-column">
                    <h3>Actually played</h3>
                    <div class="player-buttons" id="clCorrectButtons"></div>
                </div>
            </div>
            <div class="sub-players-buttons">
                <button id="correctLineupCancelBtn" class="ge-btn">Cancel</button>
                <button id="correctLineupConfirmBtn" class="ge-btn ge-btn-confirm" disabled>Confirm</button>
            </div>
        </div>
    `;

    document.body.appendChild(modal);

    document.getElementById('correctLineupModalClose').addEventListener('click', hideCorrectLineupModal);
    document.getElementById('correctLineupCancelBtn').addEventListener('click', hideCorrectLineupModal);
    document.getElementById('correctLineupConfirmBtn').addEventListener('click', confirmCorrectLineup);
    modal.addEventListener('click', (e) => {
        if (e.target === modal) {
            hideCorrectLineupModal();
        }
    });

    return modal;
}

function showCorrectLineupModal() {
    const modal = createCorrectLineupModal();
    populateCorrectLineupColumns();
    modal.style.display = 'flex';
}

function hideCorrectLineupModal() {
    const modal = document.getElementById('correctLineupModal');
    if (modal) {
        modal.style.display = 'none';
    }
}

/**
 * Fill the two columns from the roster: on-line players (id-aware — see
 * buildPointMembership) go in the "mistaken" column, everyone else in the
 * "correct" column. Selections reset on every open.
 */
function populateCorrectLineupColumns() {
    const mistakenCol = document.getElementById('clMistakenButtons');
    const correctCol = document.getElementById('clCorrectButtons');
    if (!mistakenCol || !correctCol) return;
    mistakenCol.innerHTML = '';
    correctCol.innerHTML = '';
    correctLineupMistaken = null;
    correctLineupCorrect = null;
    updateCorrectLineupConfirmState();

    const game = (typeof currentGame === 'function') ? currentGame() : null;
    const point = getLatestPoint();
    if (!game || !point || !currentTeam || !currentTeam.teamRoster) return;

    const membership = buildPointMembership(game);
    const sortedRoster = [...substitutableRoster()].sort((a, b) => a.name.localeCompare(b.name));
    sortedRoster.forEach(player => {
        const onLine = membership.onLine(point, player);
        const btn = document.createElement('button');
        btn.classList.add('player-button');
        btn.textContent = typeof formatPlayerName === 'function'
            ? formatPlayerName(player)
            : player.name;
        if (player.gender === Gender.FMP) btn.classList.add('player-fmp');
        else if (player.gender === Gender.MMP) btn.classList.add('player-mmp');
        btn.addEventListener('click', () => handleCorrectLineupSelect(player, onLine, btn));
        (onLine ? mistakenCol : correctCol).appendChild(btn);
    });
}

/**
 * Single-select within a column; tapping the selected button deselects it.
 */
function handleCorrectLineupSelect(player, isMistakenColumn, btn) {
    const wasSelected = btn.classList.contains('selected');
    btn.parentElement.querySelectorAll('.player-button').forEach(b => b.classList.remove('selected'));
    if (!wasSelected) btn.classList.add('selected');
    const chosen = wasSelected ? null : player;
    if (isMistakenColumn) {
        correctLineupMistaken = chosen;
    } else {
        correctLineupCorrect = chosen;
    }
    updateCorrectLineupConfirmState();
}

function updateCorrectLineupConfirmState() {
    const confirmBtn = document.getElementById('correctLineupConfirmBtn');
    if (confirmBtn) {
        confirmBtn.disabled = !(correctLineupMistaken && correctLineupCorrect);
    }
}

function confirmCorrectLineup() {
    if (!correctLineupMistaken || !correctLineupCorrect) return;
    if (!canEditPlayByPlay()) {
        if (typeof showControllerToast === 'function') {
            showControllerToast('You need Play-by-Play control to correct the lineup', 'warning');
        }
        return;
    }
    hideCorrectLineupModal();
    applyLineupCorrection(correctLineupMistaken, correctLineupCorrect);
}

/**
 * Apply a lineup correction to the CURRENT point: the mistaken player was
 * never on the field, the correct player was. Rewrites the point's
 * membership lists and every event recorded this point so the accumulated
 * stats — throws, defense plays, points played, playing time — belong to
 * the correct player, then records an Other{lineupCorrection} event.
 *
 * Points played and playing time need no explicit transfer: both derive
 * from point membership (see buildPointMembership / getPlayerGameTime), so
 * replacing the names in point.players moves them. Live per-player counters
 * credited at event creation (completedPasses, and goals/assists on scores
 * — see pbpPossession.createThrow) ARE transferred alongside each rewritten
 * event.
 * @param {object} mistakenPlayer - Player entered by mistake (comes off)
 * @param {object} correctPlayer - Player who actually played (goes on)
 */
function applyLineupCorrection(mistakenPlayer, correctPlayer) {
    const game = (typeof currentGame === 'function') ? currentGame() : null;
    const point = getLatestPoint();
    if (!game || !point || !mistakenPlayer || !correctPlayer) return;

    const resolve = buildPlayerNameResolver(game, { quiet: true });
    const matchesMistaken = entry =>
        entry === mistakenPlayer.name ||
        entry === mistakenPlayer.id ||
        resolve(entry) === mistakenPlayer.id;
    // Membership lists hold name-or-id strings depending on data era —
    // keep each replaced entry in the same form it had.
    const replaceIn = list => {
        if (!list) return;
        for (let i = 0; i < list.length; i++) {
            if (matchesMistaken(list[i])) {
                list[i] = (list[i] === mistakenPlayer.id) ? correctPlayer.id : correctPlayer.name;
            }
        }
    };
    replaceIn(point.players);
    replaceIn(point.substitutedOutPlayers);
    replaceIn(point.substitutedInPlayers);

    // Reassign this point's events and mirror the live stat counters that
    // were credited when each event was created.
    const transfer = stat => {
        mistakenPlayer[stat] = Math.max(0, (mistakenPlayer[stat] || 0) - 1);
        correctPlayer[stat] = (correctPlayer[stat] || 0) + 1;
    };
    let reassigned = 0;
    (point.possessions || []).forEach(poss => {
        (poss.events || []).forEach(evt => {
            ['thrower', 'receiver', 'assist', 'hockeyAssist', 'defender', 'puller'].forEach(role => {
                const ref = evt[role];
                if (!ref || typeof ref !== 'object') return;
                if (ref !== mistakenPlayer && ref.id !== mistakenPlayer.id) return;
                evt[role] = correctPlayer;
                reassigned++;
                if (evt.type === 'Throw' && role === 'thrower') {
                    transfer('completedPasses');
                    // A score's assist defaults to the thrower when no
                    // explicit assist holder was set.
                    if (evt.score_flag && !evt.assist) transfer('assists');
                }
                if (evt.type === 'Throw' && evt.score_flag && role === 'receiver') {
                    transfer('goals');
                }
                if (evt.type === 'Throw' && evt.score_flag && role === 'assist') {
                    transfer('assists');
                }
                if (evt.type === 'Defense' && evt.Callahan_flag && role === 'defender') {
                    transfer('goals');
                }
                if (evt.type === 'Pull' && role === 'puller') {
                    evt.pullerGender = correctPlayer.gender;
                }
            });
        });
    });

    // Record the correction on the current possession (like Injury Sub —
    // skip the event, but not the correction, in the no-possession edge
    // case; injecting a new possession mid-point would corrupt the O/D
    // inference that counts possessions).
    const description = `Corrected lineup: ${correctPlayer.name} in for ${mistakenPlayer.name}` +
        (reassigned ? ` (${reassigned} event${reassigned === 1 ? '' : 's'} reassigned)` : '');
    const currentPossession = point.possessions.length > 0
        ? point.possessions[point.possessions.length - 1]
        : null;
    if (currentPossession) {
        currentPossession.events.push(stampEvent(new Other({ lineupCorrection: true, description })));
    }

    if (typeof logEvent === 'function') logEvent(description);
    if (typeof saveAllTeamsData === 'function') saveAllTeamsData();
    if (typeof updateGameLogEvents === 'function') updateGameLogEvents();
    // Re-render the PBP surfaces — player rows/chips come from point.players.
    if (window.narrationEventBus && typeof window.narrationEventBus.publish === 'function') {
        window.narrationEventBus.publish('pointChanged', {});
    }
    if (typeof showControllerToast === 'function') {
        showControllerToast(description, 'success');
    }
}

/**
 * Handle Timeout game event — ask who called it before recording anything.
 * The Other{timeout} event is only created once Us/Them/Neither is chosen
 * in the follow-up dialog; closing it (X or backdrop tap) cancels with no
 * event recorded.
 */
function handleGameEventTimeout() {

    hideGameEventsModal();

    const game = (typeof currentGame === 'function') ? currentGame() : null;
    if (!game || !game.points || !game.points.length) {
        // Nowhere to attach the event yet (game not started / no first point).
        if (typeof showControllerToast === 'function') {
            showControllerToast('No point recorded yet — timeout not saved', 'warning');
        }
        return;
    }

    showTimeoutWhoModal();
}

/**
 * Show the "Who called timeout?" modal (created lazily, like the Game
 * Events modal itself).
 */
function showTimeoutWhoModal() {
    let modal = document.getElementById('timeoutWhoModal');
    if (!modal) {
        modal = createTimeoutWhoModal();
        document.body.appendChild(modal);
    }
    modal.style.display = 'flex';
}

/**
 * Hide the "Who called timeout?" modal
 */
function hideTimeoutWhoModal() {
    const modal = document.getElementById('timeoutWhoModal');
    if (modal) {
        modal.style.display = 'none';
    }
}

/**
 * Create the "Who called timeout?" modal
 * @returns {HTMLElement}
 */
function createTimeoutWhoModal() {
    const modal = document.createElement('div');
    modal.id = 'timeoutWhoModal';
    modal.className = 'modal game-events-modal';

    modal.innerHTML = `
        <div class="modal-content game-events-modal-content">
            <div class="dialog-header prominent-dialog-header">
                <h2>Who called timeout?</h2>
                <span class="close" id="timeoutWhoModalClose">&times;</span>
            </div>
            <div class="game-events-buttons timeout-who-buttons">
                <button id="toWhoUsBtn" class="ge-btn ge-btn-who-us">
                    <i class="fas fa-users"></i>
                    <span>Us</span>
                </button>
                <button id="toWhoThemBtn" class="ge-btn ge-btn-who-them">
                    <i class="fas fa-user-friends"></i>
                    <span>Them</span>
                </button>
                <button id="toWhoNeitherBtn" class="ge-btn ge-btn-who-neither">
                    <i class="fas fa-minus-circle"></i>
                    <span>Neither</span>
                </button>
            </div>
        </div>
    `;

    // X / backdrop tap = cancel: no timeout event is created.
    const closeBtn = modal.querySelector('#timeoutWhoModalClose');
    if (closeBtn) {
        closeBtn.addEventListener('click', hideTimeoutWhoModal);
    }
    modal.addEventListener('click', (e) => {
        if (e.target === modal) {
            hideTimeoutWhoModal();
        }
    });

    modal.querySelector('#toWhoUsBtn').addEventListener('click', () => recordTimeout('us'));
    modal.querySelector('#toWhoThemBtn').addEventListener('click', () => recordTimeout('them'));
    modal.querySelector('#toWhoNeitherBtn').addEventListener('click', () => recordTimeout('neither'));

    return modal;
}

/**
 * Record a timeout as an Other{timeout} event on the latest point's last
 * possession. Works mid-point and between points — like Switch Sides, a
 * between-points timeout attaches to the just-finished point.
 * @param {'us'|'them'|'neither'} calledBy
 */
function recordTimeout(calledBy) {
    hideTimeoutWhoModal();

    const game = (typeof currentGame === 'function') ? currentGame() : null;
    if (!game || !game.points || !game.points.length) return;

    const point = game.points[game.points.length - 1];
    point.possessions = point.possessions || [];
    let poss = point.possessions[point.possessions.length - 1];
    if (!poss) { poss = new Possession(true); point.possessions.push(poss); }

    // Resolve the display name now — the log reads "Timeout called by
    // Rivals", not "by them" (summarize falls back to us/them for events
    // recorded before calledByName existed).
    const calledByName = calledBy === 'us' ? (game.team || null)
        : calledBy === 'them' ? (game.opponent || null)
        : null;
    // A timeout recorded after the point ended is flagged so the log
    // renderers print it after the "scores!" lines (real-world order).
    const timeoutEvent = new Other({
        timeout: true, calledBy, calledByName,
        betweenPoints: point.winner ? true : null,
    });
    poss.events.push(stampEvent(timeoutEvent));

    // Mid-point, a timeout — ours, theirs or neither — stops the point clock
    // until the next recorded play (store/pointClock.js § Stoppages; the
    // toast comes from game/clockStoppedToast.js via the repaint). Between
    // points nothing is running and this is a no-op.
    if (stopPointClock(point, 'timeout')) {
        if (typeof logEvent === 'function') logEvent('Point clock stopped — timeout');
        updateTimerDisplay();
    }

    const summary = timeoutEvent.summarize().trim();
    if (typeof logEvent === 'function') logEvent(summary);
    if (typeof saveAllTeamsData === 'function') saveAllTeamsData();
    if (typeof updateGameLogEvents === 'function') updateGameLogEvents();
    // Publish so subscribed PBP tabs (Full/Field logs) repaint.
    if (window.narrationEventBus && typeof window.narrationEventBus.publish === 'function') {
        window.narrationEventBus.publish('eventAdded', { event: timeoutEvent });
    }
    if (typeof showControllerToast === 'function') {
        showControllerToast(summary, 'success');
    }
}

/**
 * Handle Half Time game event: a period break. Records an Other{halftime}
 * event and applies the full side-switch semantics — at halftime teams
 * always swap ends, and the team that pulled to start the game receives
 * to start the second half (see applyPeriodBreak / determineStartingPosition).
 */
function handleGameEventHalfTime() {

    hideGameEventsModal();
    applyPeriodBreak('halftime');
}

/**
 * Apply a period break — Halftime, or a bare "Switch Sides": teams swap
 * ends, so the side that pulled from one endzone now receives from the other.
 *
 * Two effects, kept separate:
 *  1. O/D logic — record an Other{halftime} / Other{switchsides} event on the
 *     last completed point. determineStartingPosition() treats either flag as
 *     a period break: the next point opens with roles swapped from how the
 *     previous period opened (the team that pulled to start the game receives
 *     after halftime), regardless of who won the point before the break.
 *     Before any point exists, just flip the game's initial startingPosition.
 *  2. Field display — flip the attack direction so the drawn field matches the
 *     physical end swap for the rest of the game (the per-point auto-flip then
 *     continues on top of the new base).
 *
 * Period breaks happen between points; guarded to not fire mid-point.
 * @param {'halftime'|'switchsides'} kind
 */
function applyPeriodBreak(kind) {
    const inPoint = (typeof isPointInProgress === 'function') && isPointInProgress();
    if (inPoint) {
        if (typeof showControllerToast === 'function') {
            showControllerToast(kind === 'halftime'
                ? 'Halftime can only be called between points'
                : 'Switch sides between points (at halftime)', 'warning');
        }
        return;
    }

    const game = (typeof currentGame === 'function') ? currentGame() : null;
    if (!game) return;

    const isHalftime = kind === 'halftime';
    const breakEvent = new Other(isHalftime
        ? { halftime: true, betweenPoints: true }
        : { switchsides: true, betweenPoints: true });

    if (game.points && game.points.length) {
        const lastPoint = game.points[game.points.length - 1];
        lastPoint.possessions = lastPoint.possessions || [];
        let poss = lastPoint.possessions[lastPoint.possessions.length - 1];
        if (!poss) { poss = new Possession(true); lastPoint.possessions.push(poss); }
        // Period breaks always happen between points (guarded above) — flag
        // the event so log renderers print it after this point's score lines.
        poss.events.push(stampEvent(breakEvent));
    } else {
        // No points yet — switching before the first pull just flips the
        // chosen starting position (no event to record on a point).
        game.startingPosition = (game.startingPosition === 'offense') ? 'defense' : 'offense';
    }

    if (typeof logEvent === 'function') {
        logEvent(isHalftime ? 'Halftime — teams switch ends' : 'O and D switch sides');
    }
    if (typeof saveAllTeamsData === 'function') saveAllTeamsData();
    if (typeof updateGameLogEvents === 'function') updateGameLogEvents();

    // Flip the Field-tab display ends to match (persists + re-renders).
    if (window.fieldPbp && typeof window.fieldPbp.swapAttackDefend === 'function') {
        window.fieldPbp.swapAttackDefend();
    }
    // Nudge any subscribed views (Start Point label now reflects new O/D).
    if (window.narrationEventBus && typeof window.narrationEventBus.publish === 'function') {
        window.narrationEventBus.publish('pointChanged', {});
    }
    if (typeof showControllerToast === 'function') {
        showControllerToast(isHalftime ? 'Halftime — sides switched' : 'Switched sides', 'info');
    }
}

/**
 * Handle "Swap O & D" (from the Game Events modal, replacing the old Switch
 * Sides button): open a confirm dialog before force-swapping which team
 * pulls next. Offers "Call halftime instead" since a coach reaching for
 * this at the half actually wants the halftime event.
 */
function handleGameEventSwitchSides() {
    hideGameEventsModal();
    showSwapODModal();
}

/**
 * Show the "Force-swap which team pulls next?" confirm dialog (created
 * lazily, like the Game Events modal itself).
 */
function showSwapODModal() {
    let modal = document.getElementById('swapODModal');
    if (!modal) {
        modal = createSwapODModal();
        document.body.appendChild(modal);
    }
    modal.style.display = 'flex';
}

function hideSwapODModal() {
    const modal = document.getElementById('swapODModal');
    if (modal) {
        modal.style.display = 'none';
    }
}

/**
 * Create the Swap O & D confirm dialog
 * @returns {HTMLElement}
 */
function createSwapODModal() {
    const modal = document.createElement('div');
    modal.id = 'swapODModal';
    modal.className = 'modal game-events-modal';

    modal.innerHTML = `
        <div class="modal-content game-events-modal-content">
            <div class="dialog-header prominent-dialog-header">
                <h2>Force-swap which team pulls next?</h2>
                <span class="close" id="swapODModalClose">&times;</span>
            </div>
            <p class="text-hint">For corrections — e.g. stats started mid-game, or the game
            was entered starting on O when it should have been D. Flips who pulls the next
            point (and stays flipped); does not change the field display. At the half, use
            halftime instead.</p>
            <div class="game-events-buttons swap-od-buttons">
                <button id="swapODConfirmBtn" class="ge-btn ge-btn-who-us">
                    <i class="fas fa-random"></i>
                    <span>Confirm swap</span>
                </button>
                <button id="swapODHalftimeBtn" class="ge-btn ge-btn-halftime">
                    <i class="fas fa-pause-circle"></i>
                    <span>Call halftime instead</span>
                </button>
                <button id="swapODCancelBtn" class="ge-btn ge-btn-who-neither">
                    <i class="fas fa-times"></i>
                    <span>Cancel</span>
                </button>
            </div>
        </div>
    `;

    // X / backdrop tap = cancel, same as the Cancel button.
    const closeBtn = modal.querySelector('#swapODModalClose');
    if (closeBtn) {
        closeBtn.addEventListener('click', hideSwapODModal);
    }
    modal.addEventListener('click', (e) => {
        if (e.target === modal) {
            hideSwapODModal();
        }
    });
    modal.querySelector('#swapODCancelBtn').addEventListener('click', hideSwapODModal);
    modal.querySelector('#swapODConfirmBtn').addEventListener('click', () => {
        hideSwapODModal();
        applyForceSwap();
    });
    modal.querySelector('#swapODHalftimeBtn').addEventListener('click', () => {
        hideSwapODModal();
        applyPeriodBreak('halftime');
    });

    return modal;
}

/**
 * Force-swap which team pulls the next point. A manual correction, NOT a
 * period break: records an Other{forceswap} event that inverts whatever
 * determineStartingPosition would otherwise compute from here on (and keeps
 * later halftime bookkeeping consistent). Deliberately does NOT touch the
 * Field tab's rendered ends — the physical sides didn't change, the data
 * was just entered backwards.
 */
function applyForceSwap() {
    const inPoint = (typeof isPointInProgress === 'function') && isPointInProgress();
    if (inPoint) {
        if (typeof showControllerToast === 'function') {
            showControllerToast('Swap O & D between points', 'warning');
        }
        return;
    }

    const game = (typeof currentGame === 'function') ? currentGame() : null;
    if (!game) return;

    if (game.points && game.points.length) {
        const lastPoint = game.points[game.points.length - 1];
        lastPoint.possessions = lastPoint.possessions || [];
        let poss = lastPoint.possessions[lastPoint.possessions.length - 1];
        if (!poss) { poss = new Possession(true); lastPoint.possessions.push(poss); }
        poss.events.push(stampEvent(new Other({ forceswap: true, betweenPoints: true })));
    } else {
        // No points yet — just flip the chosen starting position.
        game.startingPosition = (game.startingPosition === 'offense') ? 'defense' : 'offense';
    }

    if (typeof logEvent === 'function') logEvent('Swapped O & D — pulling team corrected');
    if (typeof saveAllTeamsData === 'function') saveAllTeamsData();
    if (typeof updateGameLogEvents === 'function') updateGameLogEvents();
    // Nudge any subscribed views (Start Point label now reflects new O/D).
    if (window.narrationEventBus && typeof window.narrationEventBus.publish === 'function') {
        window.narrationEventBus.publish('pointChanged', {});
    }
    if (typeof showControllerToast === 'function') {
        showControllerToast('Pulling team swapped', 'info');
    }
}

/**
 * Handle End Game game event
 */
function handleGameEventEndGame() {
    hideGameEventsModal();
    endGameFlow();
}

/**
 * Update Play-by-Play panel state based on role and point status
 * - Score buttons (We Score, They Score): enabled only DURING a point
 * - Key Play: enabled only DURING a point
 * - Undo, Events, More: enabled anytime (if Active Coach)
 * - Start Point button: shown between points for Active Coach
 */
function updatePlayByPlayPanelState() {
    const panel = document.getElementById('panel-playByPlay');
    if (!panel) return;
    
    const hasActiveCoachRole = canEditPlayByPlay();
    const pointInProgress = typeof isPointInProgress === 'function' && isPointInProgress();
    
    // Disable panel visually if not Active Coach (but don't block pointer events on whole panel)
    panel.classList.toggle('role-disabled', !hasActiveCoachRole);
    
    // Show Start Point button when: between points and user is Active Coach
    // (Always shown when between points, regardless of Select Line panel state)
    const showStartPoint = !pointInProgress && hasActiveCoachRole;
    const pbpStartPointBtn = document.getElementById('pbpStartPointBtn');
    const mainButtons = panel.querySelector('.pbp-main-buttons');
    
    if (pbpStartPointBtn) {
        pbpStartPointBtn.style.display = showStartPoint ? 'flex' : 'none';
        if (showStartPoint) {
            // Use shared function to apply button state
            applyStartPointButtonState(pbpStartPointBtn, false);
        }
    }
    
    // Hide main score buttons when Start Point is shown
    if (mainButtons) {
        mainButtons.style.display = showStartPoint ? 'none' : 'flex';
    }
    
    // Score buttons - only enabled DURING a point
    const weScoreBtn = document.getElementById('pbpWeScoreBtn');
    const theyScoreBtn = document.getElementById('pbpTheyScoreBtn');
    const keyPlayBtn = document.getElementById('pbpKeyPlayBtn');
    
    const scoreButtonsEnabled = hasActiveCoachRole && pointInProgress;
    [weScoreBtn, theyScoreBtn, keyPlayBtn].forEach(btn => {
        if (btn) {
            btn.disabled = !scoreButtonsEnabled;
            btn.classList.toggle('disabled', !scoreButtonsEnabled);
        }
    });
    // Bank / Turnover / Missed / No Score (scrimmage variations): shown only
    // when the rules call for them, enabled on the same terms as the score buttons.
    refreshRulesButtons(scoreButtonsEnabled);
    
    // Action buttons (Undo, Events, More) - enabled anytime if Active Coach
    const undoBtn = document.getElementById('pbpUndoBtn');
    const eventsBtn = document.getElementById('pbpEventsBtn');
    const moreBtn = document.getElementById('pbpMoreBtn');
    
    [undoBtn, eventsBtn, moreBtn].forEach(btn => {
        if (btn) {
            btn.disabled = !hasActiveCoachRole;
            btn.classList.toggle('disabled', !hasActiveCoachRole);
        }
    });
    // The Log tab's footer: greyed without play-by-play control (its
    // handler still explains), gone for a viewer, who cannot undo at all.
    const logUndoBtn = document.getElementById('logUndoBtn');
    if (logUndoBtn) logUndoBtn.classList.toggle('disabled', !hasActiveCoachRole);
    const logFooter = document.getElementById('gameLogFooter');
    if (logFooter) {
        const viewer = typeof window.isViewer === 'function' && window.isViewer();
        logFooter.style.display = viewer ? 'none' : '';
    }
    
    // Update panel layout based on height
    updatePlayByPlayLayout();

    // Keep the Line-tab Start Point button (a parallel control on the Line
    // tab — same shared state machine, different home) in sync.
    updateLineTabStartPointBtn();

    // Re-render Full PBP so its role-disabled fade and start-point button
    // reflect the current role. updatePlayByPlayPanelState is the
    // canonical "role/state changed" entry point — see controllerState.js
    // calling it on role transitions.
    if (window.fullPbp && typeof window.fullPbp.render === 'function') {
        window.fullPbp.render();
    }

    // Update Game Events modal buttons if it's open
    updateGameEventsModalState();
}

/**
 * Update the Line tab's Start Point button.
 *
 * The button mirrors the PBP panel's Start Point button (label, feedback
 * color, "Point in progress" disabled state) but lives at the top of the
 * Select Line panel and is only visible when the Line tab itself is the
 * active tab. In the All view we hide it because the PBP panel's own
 * button is already on screen — showing both would be redundant.
 */
function updateLineTabStartPointBtn() {
    const btn = document.getElementById('lineTabStartPointBtn');
    if (!btn) return;

    const onLineTab = (typeof getActiveTab === 'function') && getActiveTab() === 'line';

    // Undo + Events siblings share the same visibility lifecycle: Line tab
    // only. Left clickable regardless of role — their handlers surface the
    // role toast, matching the Start Point convention below.
    const undoBtn = document.getElementById('lineTabUndoBtn');
    if (undoBtn) {
        undoBtn.style.display = onLineTab ? 'inline-flex' : 'none';
    }
    const eventsBtn = document.getElementById('lineTabGameEventsBtn');
    if (eventsBtn) {
        eventsBtn.style.display = onLineTab ? 'inline-flex' : 'none';
    }

    // Always show on the Line tab. applyStartPointButtonState handles the
    // not-Active-Coach case with grey/inactive styling and leaves the
    // button clickable so handlePanelStartPoint can surface the
    // "only the Active Coach can start a point" toast.
    if (!onLineTab) {
        btn.style.display = 'none';
        return;
    }

    btn.style.display = 'flex';
    applyStartPointButtonState(btn, true);

    // Keep the Lineup Ready sibling in sync with the same lifecycle.
    updateLineTabLineupReadyBtn();
}

/**
 * "Lineup Ready" — multi-coach coordination signal, fire-and-forget.
 *
 * The Line Coach taps to ping the Active Coach that the next lineup is
 * set. The AC's 3-second polling refresh sees `lineupReadyAt` advance and
 * shows a toast ("X says lineup ready") — that's the whole thing. No
 * persistent "sent" badge, no per-mode disambiguation, no Intent Rule
 * branch. The LC's actual view (`lineCoachViewing`) drives auto-select at
 * point-end via Priority 1 in `getEffectiveLineForNextPoint`.
 *
 * Visibility: only the pure Line Coach sees the button. Solo coaches,
 * pure Active Coach, spectators, and viewers see nothing.
 */
function computeLineupReadyState() {
    const ctrlState = (typeof getControllerState === 'function') ? getControllerState() : {};

    // Visible only to a pure Line Coach. (A user who holds BOTH roles
    // has no one else to ping, and the AC / spectators / viewers don't
    // send pings.)
    if (!ctrlState.isLineCoach || ctrlState.isActiveCoach) {
        return { state: 'hidden' };
    }
    if (!ctrlState.activeCoach) {
        return {
            state: 'disabled', label: 'Lineup Ready',
            disabledReason: 'No Active Coach connected — nobody to ping'
        };
    }
    return { state: 'active', label: 'Lineup Ready' };
}

function updateLineTabLineupReadyBtn() {
    const btn = document.getElementById('lineTabLineupReadyBtn');
    if (!btn) return;

    const onLineTab = (typeof getActiveTab === 'function') && getActiveTab() === 'line';
    const { state, label } = computeLineupReadyState();

    if (!onLineTab || state === 'hidden') {
        btn.style.display = 'none';
        return;
    }

    btn.style.display = 'flex';
    btn.classList.remove('sent', 'inactive');
    btn.disabled = false;
    btn.textContent = label;

    if (state === 'disabled') {
        // Visually disabled but kept clickable so a tap surfaces the
        // reason via toast (handleLineupReadyTap re-checks state).
        btn.classList.add('inactive');
    }
    // state === 'active' → leave default blue style from CSS.
}

/**
 * "Lineup Ready" tap handler. Fire-and-forget: write a timestamp + name,
 * show a toast. The AC's polling picks up the new timestamp and shows
 * its own toast on the receiving side.
 */
function handleLineupReadyTap() {
    const { state, disabledReason } = computeLineupReadyState();
    if (state !== 'active') {
        if (state === 'disabled' && typeof showControllerToast === 'function' && disabledReason) {
            showControllerToast(disabledReason, 'info', 2500);
        }
        return;
    }

    const ctrlState = (typeof getControllerState === 'function') ? getControllerState() : {};
    const game = (typeof currentGame === 'function') ? currentGame() : null;
    if (!game) return;
    if (!game.pendingNextLine) game.pendingNextLine = {};

    const myName = (ctrlState.lineCoach && ctrlState.lineCoach.displayName) || 'Line Coach';
    game.pendingNextLine.lineupReadyAt = Date.now();
    game.pendingNextLine.lineupReadyBy = myName;

    if (typeof saveAllTeamsData === 'function') saveAllTeamsData();
    if (typeof showControllerToast === 'function') {
        showControllerToast('Lineup ready ping sent', 'success', 1800);
    }
}

// =============================================================================
// Shared Start Point Button Logic
// =============================================================================

/**
 * Calculate the feedback state for Start Point buttons
 * Used by both the Select Line panel and Play-by-Play panel Start Point buttons
 * @returns {object} { feedbackClass, startOnLabel, pointInProgress }
 */
function getStartPointButtonState() {
    const expectedCount = parseInt(document.getElementById('playersOnFieldInput')?.value || '7', 10);
    const pointInProgress = typeof isPointInProgress === 'function' && isPointInProgress();
    const game = typeof currentGame === 'function' ? currentGame() : null;

    // Compute feedback against the line that will *actually* be played,
    // not what's currently visible in the panel. The Active Coach may be
    // browsing the OD line while the upcoming point uses the separate O
    // line — the button color should reflect the lineup that'll start.
    let effectivePlayers = [];
    let lineSource = 'od';
    if (game && typeof getEffectiveLineForNextPoint === 'function') {
        const effective = getEffectiveLineForNextPoint(game);
        effectivePlayers = effective.line || [];
        lineSource = effective.source;
    } else if (typeof getSelectedPlayersFromPanel === 'function') {
        effectivePlayers = getSelectedPlayersFromPanel();
    }

    let genderRatioWarning = false;
    let startingRatioRequired = false;

    if (game && game.alternateGenderRatio && game.alternateGenderRatio !== 'No') {
        if (game.alternateGenderRatio === 'Alternating' && !game.startingGenderRatio && game.points.length === 0) {
            startingRatioRequired = true;
        } else if (effectivePlayers.length === expectedCount) {
            genderRatioWarning = typeof checkPanelGenderRatio === 'function'
                ? !checkPanelGenderRatio(effectivePlayers, expectedCount)
                : false;
        }
    }

    // Determine feedback class
    let feedbackClass = '';
    if (effectivePlayers.length === 0) {
        feedbackClass = 'inactive';
    } else if (startingRatioRequired) {
        feedbackClass = 'inactive';
    } else if (effectivePlayers.length !== expectedCount) {
        feedbackClass = 'feedback-count-warning';  // Wrong player count (red)
    } else if (genderRatioWarning) {
        feedbackClass = 'feedback-gender-warning';  // Wrong gender ratio (orange)
    } else {
        feedbackClass = 'feedback-ok';  // All good (green)
    }

    // Determine starting position
    const startOn = typeof determineStartingPosition === 'function'
        ? determineStartingPosition()
        : 'offense';
    const startOnLabel = startOn.charAt(0).toUpperCase() + startOn.slice(1);

    return { feedbackClass, startOnLabel, pointInProgress, lineSource };
}

/**
 * Apply Start Point button state to a button element
 * Used by both Select Line and Play-by-Play panel Start Point buttons
 * @param {HTMLElement} btn - The button element
 * @param {boolean} showPointInProgress - Whether to show "Point in progress" when point is active
 */
function applyStartPointButtonState(btn, showPointInProgress = true) {
    if (!btn) return;

    const { feedbackClass, startOnLabel, pointInProgress, lineSource }
        = getStartPointButtonState();
    const hasActiveCoachRole = canEditPlayByPlay();

    // Reset all states
    btn.classList.remove('warning', 'inactive', 'point-in-progress',
        'feedback-ok', 'feedback-count-warning', 'feedback-gender-warning');
    btn.disabled = false;

    // Point in progress: grey-on-grey, hard-disabled. Any selection-color
    // hint (red/orange/green) here would be misleading — the button is
    // not actionable mid-point.
    if (pointInProgress && showPointInProgress) {
        btn.textContent = 'Point in progress';
        btn.classList.add('point-in-progress', 'inactive');
        btn.disabled = true;
        return;
    }

    // Label parenthetical:
    //   - O-line being used  → "Start Point (O-line)"  (offense implied)
    //   - D-line being used  → "Start Point (D-line)"  (defense implied)
    //   - Combined OD line   → "Start Point (Offense)" / "(Defense)"
    // The line type implies the side, so we don't double up.
    let label;
    if (lineSource === 'o')      label = 'Start Point (O-line)';
    else if (lineSource === 'd') label = 'Start Point (D-line)';
    else                         label = `Start Point (${startOnLabel})`;
    btn.textContent = label;

    // Apply the feedback class (green/orange/red) reflecting the current
    // line. Non-Active-Coach also gets the feedback class — they need to
    // see the same lineup warnings the Active Coach sees, just dimmed to
    // signal "you can't act on this." Combined `.inactive.feedback-*`
    // CSS rules render as desaturated red/orange/green rather than pure
    // grey-on-grey (which loses the warning information).
    if (feedbackClass) {
        btn.classList.add(feedbackClass);
    }

    // Not Active Coach: still clickable (handlePanelStartPoint surfaces
    // the role-warning toast), but visually marked as inactive. The
    // combined CSS rule keeps the feedback hue, dropping saturation +
    // dimming opacity.
    if (!hasActiveCoachRole) {
        btn.classList.add('inactive');
    }
}

/**
 * Update Game Events modal button states. Single source of truth — gates on
 * both the Active Coach role and point status:
 * - Timeout: enabled anytime (during or between points), Active Coach only
 * - Injury Sub: enabled only DURING a point (mid-point sub mechanism)
 * - Correct Lineup: enabled only DURING a point (rewrites the current point)
 * - Halftime, Switch Sides, End Game: enabled BETWEEN points only
 */
function updateGameEventsModalState() {
    const modal = document.getElementById('gameEventsModal');
    if (!modal || modal.style.display === 'none') return;

    const hasActiveCoachRole = canEditPlayByPlay();
    const pointInProgress = typeof isPointInProgress === 'function' && isPointInProgress();

    // Timeout - enabled anytime (can be called during or between points)
    const timeoutBtn = modal.querySelector('#geTimeoutBtn');
    if (timeoutBtn) {
        timeoutBtn.disabled = !hasActiveCoachRole;
        timeoutBtn.classList.toggle('disabled', !hasActiveCoachRole);
    }

    // Injury Sub - only DURING a point (mid-point sub mechanism).
    // Class-only disabling (no disabled attribute): the tap must still reach
    // handleGameEventInjurySub so it can explain WHY with the same
    // "No point in progress" toast the dedicated Sub button shows, instead
    // of dying silently on a disabled attribute.
    const injurySubBtn = modal.querySelector('#geInjurySubBtn');
    if (injurySubBtn) {
        const injuryEnabled = hasActiveCoachRole && pointInProgress;
        injurySubBtn.disabled = false;
        injurySubBtn.classList.toggle('disabled', !injuryEnabled);
        injurySubBtn.setAttribute('aria-disabled', String(!injuryEnabled));
    }

    // Correct Lineup - only DURING a point, same class-only disabling as
    // Injury Sub so the tap can explain itself with a toast.
    const correctLineupBtn = modal.querySelector('#geCorrectLineupBtn');
    if (correctLineupBtn) {
        const correctEnabled = hasActiveCoachRole && pointInProgress;
        correctLineupBtn.disabled = false;
        correctLineupBtn.classList.toggle('disabled', !correctEnabled);
        correctLineupBtn.setAttribute('aria-disabled', String(!correctEnabled));
    }

    // Halftime, Switch Sides, End Game - enabled BETWEEN points only
    const halfTimeBtn = modal.querySelector('#geHalfTimeBtn');
    const switchSidesBtn = modal.querySelector('#geSwitchSidesBtn');
    const endGameBtn = modal.querySelector('#geEndGameBtn');

    const betweenPointsEnabled = hasActiveCoachRole && !pointInProgress;
    [halfTimeBtn, switchSidesBtn, endGameBtn].forEach(btn => {
        if (btn) {
            btn.disabled = !betweenPointsEnabled;
            btn.classList.toggle('disabled', !betweenPointsEnabled);
        }
    });
}

/**
 * Update Play-by-Play panel layout based on available height
 * Layout modes:
 * - Full (>500px): square buttons with wrapped text, spread vertically
 * - Expanded (350-500px): vertical layout with wide horizontal buttons
 * - Medium-tall (200-350px): two rows, tall buttons with wrapped text
 * - Medium (120-200px): two rows, shorter buttons with single-line text
 * - Compact (<120px): single row
 */
function updatePlayByPlayLayout() {
    const panel = document.getElementById('panel-playByPlay');
    const content = panel?.querySelector('.pbp-panel-content');
    if (!panel || !content) return;
    
    // Get the content area height (panel height minus title bar)
    const panelRect = panel.getBoundingClientRect();
    const titleBar = panel.querySelector('.panel-title-bar');
    const titleBarHeight = titleBar ? titleBar.getBoundingClientRect().height : 36;
    const contentHeight = panelRect.height - titleBarHeight;
    
    // Thresholds for switching layouts (content height, excludes title bar)
    const FULL_THRESHOLD = 500;         // Above this: full layout with square buttons
    const EXPANDED_THRESHOLD = 350;     // Above this: expanded vertical layout
    const MEDIUM_TALL_THRESHOLD = 200;  // Above this: medium with wrapped text
    const MEDIUM_THRESHOLD = 120;       // Above this: medium with single-line text
    
    // Remove all layout classes first
    content.classList.remove('layout-full', 'layout-expanded', 'layout-medium', 'layout-medium-tall', 'layout-compact');
    
    if (contentHeight >= FULL_THRESHOLD) {
        content.classList.add('layout-full');
    } else if (contentHeight >= EXPANDED_THRESHOLD) {
        content.classList.add('layout-expanded');
    } else if (contentHeight >= MEDIUM_TALL_THRESHOLD) {
        content.classList.add('layout-medium', 'layout-medium-tall');
    } else if (contentHeight >= MEDIUM_THRESHOLD) {
        content.classList.add('layout-medium');
    } else {
        content.classList.add('layout-compact');
    }

    // In the full layout of the full-screen (Simple tab) panel, the Undo /
    // Sub / Events row runs along the bottom of the screen, where the mic FAB
    // sits; the FAB rises above it then (narration/micButton.css). Any other
    // layout leaves that corner clear.
    document.body.classList.toggle('pbp-actions-at-bottom',
        content.classList.contains('layout-full') && panel.classList.contains('tab-fullscreen'));
}

// ResizeObserver instance for Play-by-Play panel
let pbpResizeObserver = null;

/**
 * Set up ResizeObserver to update layout when panel is resized
 */
function setupPlayByPlayResizeObserver() {
    const panel = document.getElementById('panel-playByPlay');
    if (!panel) return;
    
    // Clean up existing observer
    if (pbpResizeObserver) {
        pbpResizeObserver.disconnect();
    }
    
    // Create new observer
    pbpResizeObserver = new ResizeObserver((entries) => {
        // Debounce layout updates during drag
        requestAnimationFrame(() => {
            updatePlayByPlayLayout();
        });
    });
    
    pbpResizeObserver.observe(panel);
    
    // Initial layout update
    updatePlayByPlayLayout();
}

// --- ES-module exports ---
export {
    wireGameScreenEvents,
    ensureDialogVisible,
    transitionToBetweenPoints,
    updatePlayByPlayPanelState, updatePlayByPlayLayout,
    updateLineTabStartPointBtn, setupPlayByPlayResizeObserver,
    applyStartPointButtonState,
    handlePbpTheyScore, handlePbpGameEvents,
    handleLineupReadyTap, updateSubPlayersCount,
};
// window survivor: late-bound back-edge hook (called by game/gameLogic.js,
// game/pointManagement.js, screens/navigation.js, teams/rosterManagement.js,
// teams/teamList.js — all evaluate before this file)
window.transitionToBetweenPoints = transitionToBetweenPoints;
// window survivor: late-bound back-edge hook (called window-qualified by
// game/controllerState.js, which evaluates before this file)
window.updatePlayByPlayPanelState = updatePlayByPlayPanelState;
// window survivor: late-bound back-edge hook (called by ui/panelSystem.js,
// which evaluates before this file)
window.updatePlayByPlayLayout = updatePlayByPlayLayout;
// window survivor: late-bound back-edge hook (called by ui/panelSystem.js)
window.updateLineTabStartPointBtn = updateLineTabStartPointBtn;
// Dropped shims (zero external references found): showGameEventsModal,
// hideGameEventsModal, applyPeriodBreak, wireTabControlEvents.


