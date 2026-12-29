/*
 * Game screen — panel construction & HTML templates.
 * Builds the header, role-buttons, play-by-play, select-line, game-log and
 * follow panels and assembles the game screen container; header identity.
 * Split from the former monolithic gameScreen.js (refactor, no behavior change).
 */
/*
 * Game Screen - Panel-Based In-Game UI Entry Point
 * Phase 6b: Panel Container Foundation
 * 
 * This module creates and manages the new panel-based in-game UI.
 * It replaces the screen-based navigation for in-game functionality.
 * 
 * Panel Layout (top to bottom):
 * 1. Header Panel - Team logo, score, timer
 * 2. Role Buttons Panel - Play-by-Play and Next Line role buttons
 * 3. Play-by-Play Panel - Score buttons, key play, etc.
 * 4. Select Next Line Panel - Player selection table
 * 5. Game Events Panel - End Game, Timeout, etc.
 * 6. Follow Panel - Event log (fills remaining space)
 */
import { currentTeam } from '../store/storage.js';
import { isScrimmageGame } from '../store/scrimmage.js';
import { currentGame } from '../utils/helpers.js';
import { safeIconUrl } from '../utils/escapeHtml.js';
import { createPanelTitleBar } from '../ui/panelSystem.js';
import { isLineCoach, showControllerToast } from './controllerState.js';
import { wireGameScreenEvents } from './gameScreenEvents.js';
import { refreshThemedImages } from '../utils/theme.js';
import { powerManager } from '../utils/powerManager.js';
import { standbyScreen } from '../ui/standbyScreen.js';
import { standbyTimer } from '../ui/standbyTimer.js';
import { log } from '../utils/logger.js';

// =============================================================================
// Game Screen State
// =============================================================================

let gameScreenInitialized = false;

// Line selection is always manual: the coach checks/unchecks players directly.
// Two one-shot action buttons augment that — Wholesale (clear all) and Auto
// (fill empty slots up to the field count). There is no persistent "mode".

// Blank-checkbox icon for Wholesale (clear the line) and a lightning-bolt icon
// for Auto (one-tap fill). Inline SVG so they inherit currentColor and need no
// extra asset load. See .select-line-action-btn in panelSystem.css.
const WHOLESALE_ICON_SVG = '<svg class="select-line-action-icon" viewBox="0 0 16 16" aria-hidden="true"><rect x="2.5" y="2.5" width="11" height="11" rx="2.5" fill="none" stroke="currentColor" stroke-width="1.6"/></svg>';
const AUTO_ICON_SVG = '<svg class="select-line-action-icon" viewBox="0 0 16 16" aria-hidden="true"><path d="M9.2 1.5 L4 9 H7 L6.4 14.5 L12 6.8 H8.7 Z" fill="currentColor"/></svg>';

// =============================================================================
// Header Panel Content
// =============================================================================

// Max team name length that fits in the score display
const MAX_TEAM_NAME_LENGTH = 6;

/**
 * Create the header panel content
 * @returns {HTMLElement}
 */
function createHeaderContent() {
    const content = document.createElement('div');
    content.className = 'header-content-row';
    
    content.innerHTML = `
        <div class="header-menu-container">
            <button class="header-menu-btn" id="gameMenuBtn" title="Menu">
                <i class="fas fa-bars"></i>
            </button>
            <div class="header-menu-dropdown" id="gameMenuDropdown">
                <button class="menu-item" id="menuRejoinGame" style="display: none;">
                    <i class="fas fa-plug"></i> Rejoin Game
                </button>
                <button class="menu-item" id="menuLeaveGame">
                    <i class="fas fa-sign-out-alt"></i> Leave Game
                </button>
                <button class="menu-item menu-item-danger" id="menuEndGame">
                    <i class="fas fa-stop-circle"></i> End Game
                </button>
                <div class="menu-divider"></div>
                <button class="menu-item" id="menuRoster">
                    <i class="fas fa-users"></i> Roster + Stats
                </button>
                <button class="menu-item" id="menuEventRoster" style="display: none;">
                    <i class="fas fa-user-check"></i> Event Roster + Stats
                </button>
                <button class="menu-item" id="menuEditSquads" style="display: none;">
                    <i class="fas fa-people-arrows"></i> Edit Squads
                </button>
                <button class="menu-item" id="menuGameSettings">
                    <i class="fas fa-sliders-h"></i> Game Settings
                </button>
                <button class="menu-item" id="menuTeamSettings">
                    <i class="fas fa-shield-alt"></i> Team Settings
                </button>
                <button class="menu-item" id="menuShareGame">
                    <i class="fas fa-share-alt"></i> Share Game
                </button>
                <button class="menu-item" id="menuToggleRoleButtons">
                    <i class="fas fa-user-tag"></i> Show Role Buttons
                </button>
                <div class="menu-divider" id="menuFieldFlipDivider" style="display: none;"></div>
                <button class="menu-item" id="menuSwapHomeAway" style="display: none;">
                    <i class="fas fa-exchange-alt"></i> Swap Home / Away
                </button>
                <button class="menu-item" id="menuSwapAttackDefend" style="display: none;">
                    <i class="fas fa-exchange-alt"></i> Swap Attack / Defend
                </button>
                <button class="menu-item" id="menuSwitchSides" style="display: none;">
                    <i class="fas fa-retweet"></i> Switch Sides (halftime)
                </button>
                <div class="menu-divider"></div>
                <button class="menu-item" id="menuSettings">
                    <i class="fas fa-cog"></i> Advanced Settings
                </button>
                <button class="menu-item" id="menuAbout">
                    <i class="fas fa-info-circle"></i> About / Version
                </button>
            </div>
        </div>
        
        <div class="header-logo-container">
            <img src="images/logo.wordmark.png" data-dark-src="images/logo.wordmark.dark.png"
                 alt="Breakside" class="header-logo" id="gameScreenLogo">
            <span class="header-version-overlay" id="gameVersionOverlay"></span>
        </div>
        <span class="header-staging-pill header-staging-pill--game">Staging</span>

        <div class="header-score-display">
            <div class="header-team-identity header-team-us" id="headerTeamUs">
                <span class="team-identity-text">Us</span>
            </div>
            <span class="header-score-value header-score-us" id="gameScoreUs">0</span>
            <span class="header-score-separator">–</span>
            <span class="header-score-value header-score-them" id="gameScoreThem">0</span>
            <div class="header-team-identity header-team-them" id="headerTeamThem">
                <span class="team-identity-text">Them</span>
            </div>
        </div>
        
        <button class="header-wake-lock-btn" id="gameWakeLockBtn" hidden
                title="Tap for a black standby screen; press and hold to turn the idle standby timer on or off">
            <i class="fas fa-sun"></i>
        </button>

        <div class="header-timer-container" id="gameTimerContainer" title="Toggle timer mode">
            <span class="header-timer-value" id="gameTimerValue">0:00</span>
            <span class="header-timer-label" id="gameTimerLabel">point</span>
            <button class="header-timer-pause-btn" id="gameTimerPauseBtn" title="Pause/Resume">
                <i class="fas fa-pause"></i>
            </button>
        </div>
    `;
    
    return content;
}

// Track whether to show icon or symbol for our team (tap to toggle)
let showTeamIcon = true;

// The identity slots are built as elements, never as markup: a team name, a
// symbol, an opponent or a squad name is whatever a coach typed (or a synced
// document carried), and it is shown as text.

/** A value as text: anything that is not a string (or a number) counts as absent. */
function identityText(value) {
    if (typeof value === 'string') return value;
    if (typeof value === 'number' && Number.isFinite(value)) return String(value);
    return '';
}

function identitySpan(className, text, title) {
    const span = document.createElement('span');
    span.className = className;
    span.textContent = text;
    if (title) span.title = title;
    return span;
}

/** The team's icon. `onError` runs if the picture cannot be drawn. */
function identityIcon(src, alt, onError) {
    const img = document.createElement('img');
    img.className = 'team-identity-icon-large';
    img.alt = alt;
    img.addEventListener('error', () => onError(img), { once: true });
    img.src = src;
    return img;
}

/**
 * Get the team identity display for the header
 * Shows EITHER icon OR symbol (tappable to toggle between them)
 * Fallback priority: icon > symbol > short name > "Us"
 * @param {Object} team - Team object (may have name, teamSymbol, iconUrl)
 * @param {string} fallback - Fallback text ("Us" or "Them")
 * @returns {Object} { node: HTMLElement, canToggle: boolean }
 */
function getTeamIdentityDisplay(team, fallback) {
    const fallbackNode = () => identitySpan('team-identity-text team-identity-fallback', fallback);
    if (!team) {
        return { node: fallbackNode(), canToggle: false };
    }

    const name = identityText(team.name);
    const symbol = identityText(team.teamSymbol);
    // An icon is drawn only from the inline form it is stored in.
    const iconUrl = safeIconUrl(team.iconUrl);
    const hasIcon = !!iconUrl;
    const hasSymbol = !!symbol;
    const hasShortName = !!name && name.length <= MAX_TEAM_NAME_LENGTH;

    // If we have both icon and symbol, show based on toggle state
    if (hasIcon && hasSymbol) {
        if (showTeamIcon) {
            // An icon that fails to draw gives way to the symbol.
            return {
                node: identityIcon(iconUrl, name, img => img.parentElement?.click()),
                canToggle: true
            };
        }
        return { node: identitySpan('team-identity-symbol-large', symbol), canToggle: true };
    }

    // Only icon available
    if (hasIcon) {
        return {
            node: identityIcon(iconUrl, name, img => { img.style.display = 'none'; }),
            canToggle: false
        };
    }

    // Only symbol available
    if (hasSymbol) {
        return { node: identitySpan('team-identity-symbol-large', symbol), canToggle: false };
    }

    // Short team name
    if (hasShortName) {
        return { node: identitySpan('team-identity-text', name), canToggle: false };
    }

    return { node: fallbackNode(), canToggle: false };
}

/**
 * Get opponent identity display for the header
 * Opponent doesn't have icon, so: (1) Name if ≤6 chars (large), (2) "Them" (small fallback)
 * @param {string} opponentName - Opponent name from game
 * @returns {Object} { node: HTMLElement }
 */
function getOpponentIdentityDisplay(opponentName) {
    const name = identityText(opponentName);
    if (name && name.length <= MAX_TEAM_NAME_LENGTH) {
        // Use large symbol style for short opponent names to match team symbol size
        return { node: identitySpan('team-identity-symbol-large', name) };
    }
    return { node: identitySpan('team-identity-text team-identity-fallback', 'Them') };
}

/**
 * A squad's identity in an intrasquad scrimmage (store/scrimmage.js), for
 * either side of the score: both squads are this team, so "Us" / "Them" say
 * nothing, and the squad NAME is the identity — large when it fits the
 * symbol slot, otherwise in the small text style (clipped by CSS) rather
 * than falling back to a label. Names are the coach's, up to 20 characters.
 * @param {string} squadName
 * @returns {Object} { node: HTMLElement }
 */
function getSquadIdentityDisplay(squadName) {
    const name = identityText(squadName);
    if (name && name.length <= MAX_TEAM_NAME_LENGTH) {
        return { node: identitySpan('team-identity-symbol-large', name) };
    }
    return { node: identitySpan('team-identity-text team-identity-squad', name || 'Squad', name) };
}

/**
 * Toggle between icon and symbol display for our team
 */
function toggleTeamIdentityDisplay() {
    showTeamIcon = !showTeamIcon;
    updateHeaderTeamIdentities();
}

/**
 * Create the header panel
 * @returns {HTMLElement}
 */
function createHeaderPanel() {
    const panel = document.createElement('div');
    panel.id = 'panel-header';
    panel.className = 'game-panel panel-header';

    const titleBar = document.createElement('div');
    titleBar.className = 'panel-title-bar';
    titleBar.appendChild(createHeaderContent());
    panel.appendChild(titleBar);
    // The header wordmark is two-tone: its template hardcodes the light file,
    // so point it at the dark variant if that's the active theme. Scoped to
    // `panel` because it isn't in the document yet. (Later theme changes are
    // handled by theme.js's own pass over [data-dark-src].)
    refreshThemedImages(panel);

    // Segmented tab control
    const segRow = document.createElement('div');
    segRow.className = 'header-seg-row';
    segRow.innerHTML = `
        <div class="header-seg-control" id="headerSegControl">
            <div class="header-seg-slider" id="headerSegSlider"></div>
            <button data-tab="simple">Simple</button>
            <button data-tab="full">Full</button>
            <button data-tab="field">Field</button>
            <button data-tab="line" class="active">Line</button>
            <button data-tab="log">Log</button>
            <button data-tab="all">All</button>
        </div>
    `;
    panel.appendChild(segRow);

    return panel;
}

// =============================================================================
// Role Buttons Panel Content
// =============================================================================

/**
 * Create the role buttons panel content
 * @returns {HTMLElement}
 */
function createRoleButtonsContent() {
    const content = document.createElement('div');
    content.className = 'panel-content';
    content.style.padding = '6px 8px';
    content.style.display = 'flex';
    content.style.gap = '6px';
    
    content.innerHTML = `
        <button id="gameActiveCoachBtn" class="role-claim-btn" title="Play-by-Play Control">
            <span class="role-claim-label">Play-by-Play</span>
            <span id="gameActiveCoachHolder" class="role-claim-holder">Available</span>
        </button>
        <button id="gameLineCoachBtn" class="role-claim-btn" title="Next Line Control">
            <span class="role-claim-label">Next Line</span>
            <span id="gameLineCoachHolder" class="role-claim-holder">Available</span>
        </button>
    `;
    
    return content;
}

/**
 * Create the role buttons panel
 * @returns {HTMLElement}
 */
function createRoleButtonsPanel() {
    const panel = document.createElement('div');
    panel.id = 'panel-roleButtons';
    panel.className = 'game-panel panel-role-buttons';
    
    panel.appendChild(createRoleButtonsContent());
    
    return panel;
}

// =============================================================================
// Stub Panels with Legacy Screen Links
// =============================================================================

// =============================================================================
// Play-by-Play Panel Content
// =============================================================================

/**
 * Create the Play-by-Play panel content
 * Three layout modes (based on panel height):
 * - Expanded (vertical): Large buttons stacked vertically, like legacy Simple Mode
 * - Medium: We Score | They Score | Key Play row, then Undo | Sub | Events row
 * - Compact (horizontal): Single row with "..." to expand
 * @returns {HTMLElement}
 */
function createPlayByPlayContent() {
    const content = document.createElement('div');
    content.className = 'pbp-panel-content layout-compact';
    
    // Structure: 
    // - Start Point button (shown between points, hidden during points)
    // - Main row: We Score, They Score, Key Play (Key Play hidden in compact via CSS)
    // - Action row: Undo, Sub, Events, More (hidden in expanded/medium via CSS)
    // Note: Score button labels use separate spans for wrapping in "full" layout
    content.innerHTML = `
        <button id="pbpStartPointBtn" class="pbp-start-point-btn" style="display: none;">
            Start Point
        </button>
        <div class="pbp-main-buttons">
            <button id="pbpWeScoreBtn" class="pbp-btn pbp-btn-score pbp-btn-us" title="We Score">
                <i class="fas fa-plus-circle"></i>
                <span class="pbp-btn-label"><span class="pbp-label-word">We</span> <span class="pbp-label-word">Score</span></span>
            </button>
            <button id="pbpTheyScoreBtn" class="pbp-btn pbp-btn-score pbp-btn-them" title="They Score">
                <i class="fas fa-minus-circle"></i>
                <span class="pbp-btn-label"><span class="pbp-label-word">They</span> <span class="pbp-label-word">Score</span></span>
            </button>
            <button id="pbpKeyPlayBtn" class="pbp-btn pbp-btn-keyplay" title="Key Play">
                <i class="fas fa-star"></i>
                <span class="pbp-btn-label"><span class="pbp-label-word">Key</span> <span class="pbp-label-word">Play</span></span>
            </button>
            <!-- Scrimmage variations (game/scrimmageVariations.js): "No Score"
                 ends a drill rep whose possessions are used up; "Missed" says a
                 pending conversion failed. Hidden unless the rules call for it. -->
            <button id="pbpRulesEndBtn" class="pbp-btn pbp-btn-rules-end" style="display: none;">
                <i class="fas fa-ban"></i>
                <span class="pbp-btn-label" id="pbpRulesEndLabel">No Score</span>
            </button>
            <button id="pbpRulesBankBtn" class="pbp-btn pbp-btn-rules-end" style="display: none;">
                <i class="fas fa-piggy-bank"></i>
                <span class="pbp-btn-label" id="pbpRulesBankLabel">Bank</span>
            </button>
        </div>
        <div class="pbp-action-buttons">
            <button id="pbpUndoBtn" class="pbp-btn pbp-btn-action" title="Undo">
                <i class="fas fa-undo"></i>
                <span class="pbp-btn-label">Undo</span>
            </button>
            <button id="pbpSubPlayersBtn" class="pbp-btn pbp-btn-action" title="Sub Players">
                <i class="fas fa-exchange-alt"></i>
                <span class="pbp-btn-label">Sub</span>
            </button>
            <button id="pbpGameEventsBtn" class="pbp-btn pbp-btn-action" title="Game Events">
                <i class="fas fa-flag"></i>
                <span class="pbp-btn-label">Events</span>
            </button>
            <button id="pbpMoreBtn" class="pbp-btn pbp-btn-more" title="More Options">
                <i class="fas fa-ellipsis-h"></i>
            </button>
        </div>
    `;
    
    return content;
}

/**
 * Create the Play-by-Play panel with actual content
 * Note: No drag handle - this panel's title bar is not draggable
 * @returns {HTMLElement}
 */
function createPlayByPlayPanel() {
    const panel = document.createElement('div');
    panel.id = 'panel-playByPlay';
    panel.className = 'game-panel panel-playByPlay';
    
    // Create title bar (no drag handle - panels above aren't resizable)
    const titleBar = createPanelTitleBar({
        panelId: 'playByPlay',
        title: 'Play-by-Play',
        showDragHandle: false
    });
    panel.appendChild(titleBar);
    
    // Create content area
    const contentArea = document.createElement('div');
    contentArea.className = 'panel-content';
    contentArea.id = 'panel-playByPlay-content';
    contentArea.appendChild(createPlayByPlayContent());
    panel.appendChild(contentArea);
    
    return panel;
}

// =============================================================================
// Select Next Line Panel Content
// =============================================================================

/**
 * Create the Select Next Line panel content
 * Contains: compact toolbar row with toggles, gender badge, and player selection table
 * @returns {HTMLElement}
 */
function createSelectLineContent() {
    const content = document.createElement('div');
    content.className = 'select-line-content';

    content.innerHTML = `
        <div class="line-tab-action-row">
            <button id="lineTabStartPointBtn" class="pbp-start-point-btn line-tab-start-point-btn" style="display: none;">
                Start Point
            </button>
            <button id="lineTabLineupReadyBtn" class="pbp-start-point-btn line-tab-lineup-ready-btn" style="display: none;">
                Lineup Ready
            </button>
            <button id="lineTabGameEventsBtn" class="line-tab-undo-btn line-tab-events-btn" style="display: none;" title="Timeout, injury sub, halftime, switch sides, end game">
                <i class="fas fa-cog"></i><span>Events</span>
            </button>
            <button id="lineTabUndoBtn" class="line-tab-undo-btn" style="display: none;" title="Undo last event">
                <i class="fas fa-undo"></i><span>Undo</span>
            </button>
        </div>
        <div class="select-line-toolbar">
            <button class="select-line-action-btn select-line-action-btn--auto" id="panelAutoBtn" title="Auto-fill empty slots to complete the line">
                ${AUTO_ICON_SVG}<span class="select-line-action-label">Auto</span>
            </button>
            <button class="select-line-lines-btn" id="panelLinesBtn">Lines...</button>
            <button class="select-line-mode-btn" id="panelLineModeBtn" title="Choose line-planning mode">Mode: O/D</button>
            <button class="select-line-od-toggle" id="panelODToggle" title="Toggle line type">O/D</button>
            <span class="select-line-gender-badge" id="panelGenderBadge" style="display: none;"></span>
            <span class="select-line-toolbar-spacer"></span>
        </div>
        <!-- AC-only awareness label: rendered by updateLineCoachViewingLabel
             when the LC is viewing/editing a different line type than the AC.
             Hidden in solo / dual-role / matching-view cases. -->
        <div class="select-line-lc-viewing" id="selectLineLcViewing" style="display: none;"></div>
        <div class="select-line-starting-ratio" id="panelStartingRatioSelection" style="display: none;">
            <label>Starting Ratio: </label>
            <input type="radio" id="panelStartingRatioFMP" name="panelStartingRatio" value="FMP">
            <label for="panelStartingRatioFMP">FMP</label>
            <input type="radio" id="panelStartingRatioMMP" name="panelStartingRatio" value="MMP">
            <label for="panelStartingRatioMMP">MMP</label>
        </div>
        <div class="select-line-table-container" id="panelTableContainer">
            <table class="panel-player-table" id="panelActivePlayersTable">
                <thead>
                    <tr>
                        <th></th>
                        <th></th>
                    </tr>
                </thead>
                <tbody>
                    <!-- Player rows will be dynamically added here -->
                </tbody>
            </table>
        </div>
        <div class="select-line-readonly-overlay" id="panelReadonlyOverlay" style="display: none;">
            <span class="readonly-badge">View Only</span>
        </div>
    `;

    return content;
}

/**
 * Create the Select Next Line panel with actual content
 * @returns {HTMLElement}
 */
function createSelectLinePanel() {
    const panel = document.createElement('div');
    panel.id = 'panel-selectLine';
    panel.className = 'game-panel panel-selectLine';

    // Create title bar
    const titleBar = createPanelTitleBar({
        panelId: 'selectLine',
        title: 'Next Line',
        showDragHandle: true
    });
    panel.appendChild(titleBar);
    
    // Create content area with actual content
    const contentArea = document.createElement('div');
    contentArea.className = 'panel-content';
    contentArea.id = 'panel-selectLine-content';
    contentArea.appendChild(createSelectLineContent());
    panel.appendChild(contentArea);
    
    return panel;
}

/**
 * If the current user is the Line Coach, mirror their just-set activeType
 * into the synced `lineCoachViewing` field (with timestamp) so the Active
 * Coach's panel can render a "Line Coach: viewing the X line" sub-header.
 *
 * Gated on `isLineCoach()` so the AC's own local view never leaks into the
 * synced field. No-op when the current user doesn't hold the LC role.
 *
 * Call this from every site that writes `pendingNextLine.activeType` as a
 * direct result of a user view-toggle (currently just `handleODToggle`).
 * Auto-sync writes from `autoSelectActiveTypeForNextPoint` are intentionally
 * NOT instrumented — that function fires on both AC and LC devices and
 * isn't an explicit LC viewing action.
 */
function noteLineCoachViewing() {
    if (typeof isLineCoach !== 'function' || !isLineCoach()) return;
    const game = typeof currentGame === 'function' ? currentGame() : null;
    if (!game || !game.pendingNextLine) return;
    game.pendingNextLine.lineCoachViewing = game.pendingNextLine.activeType || 'od';
    game.pendingNextLine.lineCoachViewingAt = new Date().toISOString();
}


// Game Events panel removed - will be a modal popup from Play-by-Play panel
// See TODO.md for implementation plan

/**
 * Create the Game Log panel content
 * @returns {HTMLElement}
 */
function createGameLogContent() {
    const content = document.createElement('div');
    content.className = 'game-log-content';
    
    // The footer's Undo is the Line tab's (same handler, role toast and
    // between-points guard included); the hint names the hold gesture
    // (gameScreenSync.wireLogUndoToHere). Hidden for viewers.
    content.innerHTML = `
        <div class="game-log-events" id="gameLogEvents">
            <div class="game-log-placeholder">
                <i class="fas fa-list"></i>
                <span>Game events will appear here</span>
            </div>
        </div>
        <div class="game-log-footer" id="gameLogFooter">
            <button id="logUndoBtn" class="line-tab-undo-btn" title="Undo last event">
                <i class="fas fa-undo"></i><span>Undo</span>
            </button>
            <span class="game-log-footer-hint">Press and hold a line to undo everything after it</span>
        </div>
    `;

    return content;
}

/**
 * Create the Game Log (Follow) panel with actual content
 * @returns {HTMLElement}
 */
function createFollowPanel() {
    const panel = document.createElement('div');
    panel.id = 'panel-follow';
    panel.className = 'game-panel panel-follow fills-remaining';
    
    // Create title bar
    const titleBar = createPanelTitleBar({
        panelId: 'follow',
        title: 'Game Log',
        showDragHandle: true
    });
    panel.appendChild(titleBar);
    
    // Create content area
    const contentArea = document.createElement('div');
    contentArea.className = 'panel-content';
    contentArea.id = 'panel-follow-content';
    contentArea.appendChild(createGameLogContent());
    panel.appendChild(contentArea);
    
    return panel;
}

// =============================================================================
// Game Screen Container
// =============================================================================

/**
 * Build the complete game screen container
 * @returns {HTMLElement}
 */
function buildGameScreenContainer() {
    const container = document.createElement('div');
    container.id = 'gameScreenContainer';
    container.className = 'game-screen-container';
    
    // Panel stack
    const stack = document.createElement('div');
    stack.className = 'panel-stack';
    
    // Add all panels in order
    // Note: Game Events is now a modal popup from Play-by-Play, not a panel
    stack.appendChild(createHeaderPanel());
    stack.appendChild(createRoleButtonsPanel());
    stack.appendChild(createPlayByPlayPanel());
    // Full PBP panel — sibling of the simple Play-by-Play panel. Only
    // visible when the "Full" tab is active; hidden in All / Simple / Line / Log.
    if (window.fullPbp && typeof window.fullPbp.createPlayByPlayFullPanel === 'function') {
        stack.appendChild(window.fullPbp.createPlayByPlayFullPanel());
    }
    // Field PBP panel — spatial play-by-play entry. Sibling of the simple
    // and full PBP panels; only visible when the "Field" tab is active.
    if (window.fieldPbp && typeof window.fieldPbp.createPlayByPlayFieldPanel === 'function') {
        stack.appendChild(window.fieldPbp.createPlayByPlayFieldPanel());
    }
    stack.appendChild(createSelectLinePanel());
    stack.appendChild(createFollowPanel());
    
    container.appendChild(stack);
    
    return container;
}

/**
 * Initialize the game screen
 * Creates the container and adds it to the DOM
 */
function initGameScreen() {
    if (gameScreenInitialized) {
        log('🎮 Game screen already initialized');
        return;
    }
    
    // Build and insert container
    const container = buildGameScreenContainer();
    document.body.appendChild(container);
    
    // Wire up event handlers
    wireGameScreenEvents();
    wireWakeLockIndicator();

    gameScreenInitialized = true;
    log('🎮 Game screen initialized');
}

/**
 * The ☀ in the game header: tap for standby, press and hold to turn the
 * idle standby timer on or off.
 *
 * Shown in every game, whether or not this browser has a wake lock — the
 * standby screen (ui/standbyScreen.js) needs neither. The icon still reports
 * the lock: lit while it is held, dimmed when the API is absent or the
 * setting is off. (Letting the screen sleep is the "Keep screen awake"
 * setting under Advanced Settings → Battery; it is no longer on this
 * button.)
 *
 * The hold flips `power.standbyTimer` (ui/standbyTimer.js), persisted, and a
 * toast confirms it — a coach whom the countdown has just interrupted wants
 * a one-gesture way to make it stop, and to know it worked.
 */
const WAKE_LOCK_HOLD_MS = 450;

function wireWakeLockIndicator() {
    const btn = document.getElementById('gameWakeLockBtn');
    if (!btn) return;

    function render(inGame) {
        const wl = window.wakeLockManager;
        btn.hidden = !inGame;
        const held = !!(wl && wl.isHeld());
        btn.classList.toggle('wake-lock-off', !held);
        btn.title = (held ? 'Screen is being kept awake. ' : 'Screen may sleep. ')
            + 'Tap for a black standby screen; press and hold to '
            + (held ? 'let the screen sleep.' : 'keep the screen awake.');
    }

    let holdTimer = null;
    let holdFired = false;   // the hold handled this gesture; swallow its click

    const hold = () => {
        holdTimer = null;
        holdFired = true;
        const on = !standbyTimer.isEnabled();
        standbyTimer.setEnabled(on);
        const secs = standbyTimer.idleSeconds();
        showControllerToast(on
            ? `Standby timer on: standby after ${secs} seconds idle. Hold ☀ again to turn it off.`
            : 'Standby timer off. Tap ☀ any time for standby; hold ☀ again to turn the timer back on.',
            'info', 3500);
    };
    const startHold = () => {
        holdFired = false;
        if (holdTimer) clearTimeout(holdTimer);
        holdTimer = setTimeout(hold, WAKE_LOCK_HOLD_MS);
    };
    const cancelHold = () => {
        if (holdTimer) { clearTimeout(holdTimer); holdTimer = null; }
    };

    btn.addEventListener('touchstart', startHold, { passive: true });
    btn.addEventListener('touchend', cancelHold, { passive: true });
    btn.addEventListener('touchcancel', cancelHold, { passive: true });
    btn.addEventListener('touchmove', cancelHold, { passive: true });
    btn.addEventListener('mousedown', startHold);
    btn.addEventListener('mouseup', cancelHold);
    btn.addEventListener('mouseleave', cancelHold);
    btn.addEventListener('contextmenu', (e) => { e.preventDefault(); });
    btn.addEventListener('click', (e) => {
        e.stopPropagation();
        if (holdFired) {
            holdFired = false;
            e.preventDefault();
            return;
        }
        standbyScreen.enter();
    });

    document.addEventListener('breakside:wake-lock-changed', () => render(powerManager.getContext().inGame));
    document.addEventListener('breakside:power-plan', (e) => render(!!(e.detail && e.detail.ctx && e.detail.ctx.inGame)));
    render(powerManager.getContext().inGame);
}

/**
 * Update the team identity displays in the header
 * Call this when entering game screen or when team data changes
 */
function updateHeaderTeamIdentities() {
    const usContainer = document.getElementById('headerTeamUs');
    const themContainer = document.getElementById('headerTeamThem');
    
    if (!usContainer || !themContainer) return;
    
    // Get current team and game
    let team = null;
    let game = null;
    
    if (typeof currentTeam !== 'undefined' && currentTeam) {
        team = currentTeam;
    }
    
    if (typeof currentGame === 'function') {
        game = currentGame();
    } else if (typeof currentGame !== 'undefined') {
        game = currentGame;
    }
    
    // Update our team identity. In a scrimmage both squads are this team, so
    // the team icon or symbol says nothing about which squad this is: show
    // the squad's name instead (both sides, since the other squad is not a
    // "Them" either).
    const scrimmage = isScrimmageGame(game);
    const usDisplay = scrimmage
        ? { ...getSquadIdentityDisplay(game.team), canToggle: false }
        : getTeamIdentityDisplay(team, 'Us');
    usContainer.replaceChildren(usDisplay.node);
    usContainer.classList.toggle('can-toggle', usDisplay.canToggle);

    // Add click handler for toggling if we can toggle
    if (usDisplay.canToggle) {
        usContainer.onclick = toggleTeamIdentityDisplay;
        usContainer.style.cursor = 'pointer';
    } else {
        usContainer.onclick = null;
        usContainer.style.cursor = 'default';
    }

    // Update opponent identity
    const opponentName = game ? game.opponent : null;
    const themDisplay = scrimmage
        ? getSquadIdentityDisplay(opponentName)
        : getOpponentIdentityDisplay(opponentName);
    themContainer.replaceChildren(themDisplay.node);
}

// =============================================================================
// Exports
// =============================================================================

// --- ES-module exports ---
export {
    WHOLESALE_ICON_SVG, AUTO_ICON_SVG,
    initGameScreen, updateHeaderTeamIdentities, noteLineCoachViewing,
    gameScreenInitialized,
};
// window survivor: late-bound back-edge hook (called by teams/teamSettings.js,
// which evaluates before this file)
window.updateHeaderTeamIdentities = updateHeaderTeamIdentities;
// Dropped shim (zero external references found): initGameScreen — its only
// consumer, game/gameScreenSync.js, imports it now.
