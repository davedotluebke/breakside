/*
 * Team & game list rendering
 * Handles team/game/event list building, team selection, join/create-team
 * dialogs, and the legacy resume/delete/select-team helpers.
 *
 * Split out of teamSelection.js (D2 refactor) — see teamSelection.js for
 * sync-status UI, syncStatusUI.js; event dialogs, eventDialogs.js; and
 * active-game polling, activeGamePolling.js.
 */
import { Team, isTestTeam } from '../store/models.js';
import { buildLocalTeamData } from '../store/localTeamView.js';
import { roleLabel, canRecordGames, canManageTeam } from '../store/roles.js';
import {
    readTeamListPrefs, writeTeamListPrefs, isTeamPinned, pinTeam, unpinTeam,
    markTeamViewed, arrangeTeams,
} from '../store/teamListPrefs.js';
import {
    teams, currentTeam, setCurrentTeam, setCurrentEvent, setCurrentTeamRole,
    saveAllTeamsData, serializeTeam, deserializeTeams, deserializePlayer,
    deserializeTournamentEvent,
} from '../store/storage.js';
import {
    authFetch, API_BASE_URL, listServerGames, listTeamEvents, updateGamePhase,
    deleteGameFromCloud, loadGameFromCloud, syncUserTeams,
    createTeamOffline, getSyncStatus, endGameOnCloud,
} from '../store/sync.js';
import { seedGroupStates, isGroupOpen, setGroupOpen } from '../store/teamListGroups.js';
import { getPlayerFromName, isPointInProgress } from '../utils/helpers.js';
import { showScreen, showEditRosterScreen, showStartGameScreen } from '../screens/navigation.js';
import { buildSyncStatusHTML } from './syncStatusUI.js';
import { buildAccountSectionHTML } from './accountDeletion.js';
import { showEraseTeamDialog } from './erasure.js';
import {
    showCreateEventDialog, showEventSettingsDialog, startNewEventGame,
    showEventRosterScreen,
} from './eventDialogs.js';
import {
    groupScrimmages, withoutScrimmages, scrimmageSquadNames, scrimmageScores,
    scrimmageLabel, formatShortDate, isScrimmageOver, SQUADS,
} from '../store/scrimmage.js';
import { showNewScrimmageDialog, showEditSquadsDialog } from './scrimmageDialogs.js';
import { showScrimmageStatsScreen } from './scrimmageStats.js';
import { updateTeamRosterDisplay } from './rosterManagement.js';
import { showTeamSettingsScreen } from './teamSettings.js';
import { showGameSummaryFromList } from './gameSummary.js';
import { downloadJSON } from '../game/gameLogic.js';
import { showShareEventDialog } from '../game/shareGame.js';
import { log } from '../utils/logger.js';
import { escapeHtml, escapeAttr, safeIconUrl } from '../utils/escapeHtml.js';
import { registerAction } from '../utils/actions.js';
import { newIdTable, toIdTable, groupById } from '../utils/idTable.js';

function showSelectTeamScreen(firsttime = false) {
    log('showSelectTeamScreen called (cloud-only mode)');
    const teamListElement = document.getElementById('teamList');
    const teamListWarning = document.getElementById('teamListWarning');
    if (!teamListElement || !teamListWarning) {
        console.warn('Team selection elements not found in DOM.');
        return;
    }

    // A re-render (boot fires two: the first draw, then again once the team
    // sync lands) keeps showing the teams already drawn until the refetch
    // replaces them, rather than blanking to "Loading..." and back each time.
    const previousList = document.getElementById('cloudTeamsList');
    const keepPrevious = !!previousList?.querySelector('.teams-list-container');

    teamListElement.innerHTML = '';

    // Check if user is authenticated
    const isAuthenticated = window.breakside?.auth?.isAuthenticated?.() || false;

    if (!isAuthenticated) {
        // Show login prompt instead of team list
        teamListWarning.style.display = 'block';
        teamListWarning.innerHTML = '<p>Please sign in to access your teams and games.</p>';
        showScreen('selectTeamScreen');
        return;
    }

    teamListWarning.style.display = 'none';

    // Add sync status indicator at the top
    const syncStatusContainer = document.createElement('div');
    syncStatusContainer.id = 'syncStatusContainer';
    syncStatusContainer.className = 'sync-status-bar';
    syncStatusContainer.innerHTML = buildSyncStatusHTML();
    teamListElement.appendChild(syncStatusContainer);

    // Teams & Games Section (cloud-only)
    const teamsContainer = document.createElement('div');
    teamsContainer.id = 'cloudTeamsContainer';

    // Build header
    const header = document.createElement('div');
    header.style.display = 'flex';
    header.style.justifyContent = 'center';
    header.style.alignItems = 'center';
    header.style.gap = '10px';
    header.style.marginBottom = '10px';

    const title = document.createElement('h3');
    title.textContent = 'Teams, Events, and Games';
    title.style.margin = '0';
    header.appendChild(title);

    teamsContainer.appendChild(header);

    // Compact actions row: join an existing team, or create a new one.
    // The invite-code entry lives in the Join-a-Team modal (with QR scanning to come).
    const joinSection = document.createElement('div');
    joinSection.className = 'teams-actions';
    joinSection.innerHTML = `
        <button class="teams-action-btn teams-action-join" data-app-action="open-join-team">
            <i class="fas fa-sign-in-alt"></i> Join a team
        </button>
        <button class="teams-action-btn teams-action-create" data-app-action="open-create-team">
            <i class="fas fa-plus"></i> Create new team
        </button>
    `;
    teamsContainer.appendChild(joinSection);

    const teamsList = document.createElement('div');
    teamsList.id = 'cloudTeamsList';
    if (keepPrevious) {
        teamsList.replaceChildren(...previousList.childNodes);
    } else {
        teamsList.textContent = 'Loading...';
    }
    teamsContainer.appendChild(teamsList);

    teamListElement.appendChild(teamsContainer);

    // Account actions last, below the teams. Deliberately not up in the sync
    // bar next to Sign Out — see teams/accountDeletion.js.
    const accountSection = document.createElement('div');
    accountSection.id = 'accountSectionContainer';
    accountSection.innerHTML = buildAccountSectionHTML();
    teamListElement.appendChild(accountSection);

    // A kept list is redrawn from the last fetch before the refetch starts:
    // the order depends on this device's prefs, not on the server, so the
    // team the coach just opened is already at the top when the screen
    // appears instead of hopping there when the fresh data lands.
    if (keepPrevious) renderCloudTeamsList();

    // Populate teams and games asynchronously
    populateCloudTeamsAndGames();

    showScreen('selectTeamScreen');
}

/**
 * Check if a game has active coaches (activity within last 5 minutes)
 * @param {Object} game - Game object with activeCoaches array
 * @returns {boolean}
 */
function isGameActive(game) {
    return game.activeCoaches && game.activeCoaches.length > 0;
}

/**
 * Get the most recent game timestamp for a team
 * @param {Array} games - Array of games
 * @returns {number} - Timestamp in ms (0 if no games)
 */
function getMostRecentGameTimestamp(games) {
    if (!games || games.length === 0) return 0;
    return Math.max(...games.map(g => new Date(g.game_start_timestamp || 0).getTime()));
}

/**
 * Check if a team has any active games
 * @param {Array} games - Array of games for the team
 * @returns {boolean}
 */
function teamHasActiveGames(games) {
    if (!games || games.length === 0) return false;
    return games.some(g => isGameActive(g));
}

/**
 * Populate the cloud-only teams and games list
 * This is the primary UI for selecting teams and games (Phase 6b)
 *
 * Features:
 * - Collapsible team sections (click to expand/collapse)
 * - Pinned teams first, then teams most recently opened on this device
 *   (rules in store/teamListPrefs.js)
 * - Games sorted by most recent within each team
 * - Active game indicator showing coaching names
 * - Teams with active games are auto-expanded
 */
// Track which teams the user has manually expanded/collapsed (survives re-renders)
const _expandedTeams = new Set();
let _expandStateInitialized = false;

// The collapsible groups inside a team card — events, the Scrimmages group,
// each scrimmage — keyed `${teamId}|event:<id>` and the like (see
// groupKey). Seeded on first sight by the rule in store/teamListGroups.js
// (the newest group and any with a live game start open); a coach's toggle
// holds for the rest of the session, like _expandedTeams.
let _groupStates = new Map();

// Cached team objects from last populateCloudTeamsAndGames() (read by activeGamePolling.js)
let _cloudTeamsCache = [];

// Everything the last fetch returned, so a pin toggle can redraw the list
// without a round trip (renderCloudTeamsList).
let _lastListData = null;

/** Flip a team's pin and redraw from the last fetch. */
function toggleTeamPinned(teamId) {
    const prefs = readTeamListPrefs(localStorage);
    const next = isTeamPinned(prefs, teamId) ? unpinTeam(prefs, teamId) : pinTeam(prefs, teamId);
    writeTeamListPrefs(localStorage, next);
    renderCloudTeamsList();
}

/**
 * Note that the coach opened this team, for the most-recently-opened order.
 * Called from every path that leaves the teams screen for a team (roster,
 * settings, starting, joining or reviewing a game: all via selectCloudTeam)
 * and when a team is created or joined. Never for expanding a card in place,
 * which would reorder the list under the coach's finger on the next redraw.
 */
function recordTeamViewed(teamId) {
    if (!teamId) return;
    writeTeamListPrefs(localStorage, markTeamViewed(readTeamListPrefs(localStorage), teamId));
}

/**
 * One team from the account's cloud list, by id, for a deep link
 * (main.js openPendingDeepLink). The team object as /api/auth/teams
 * returns it; null when the account has no such team; undefined when the
 * list could not be fetched (offline, expired session).
 */
async function findCloudTeam(teamId) {
    try {
        const response = await authFetch(`${API_BASE_URL}/api/auth/teams`);
        if (!response.ok) return undefined;
        const data = await response.json();
        return (data.teams || []).find(({ team }) => team.id === teamId)?.team || null;
    } catch (error) {
        log('findCloudTeam failed:', error);
        return undefined;
    }
}

async function populateCloudTeamsAndGames() {
    const listElement = document.getElementById('cloudTeamsList');
    if (!listElement) return;

    // Check if user is authenticated. Fetching cloud teams needs a live
    // session + connectivity, so we still can't proceed here — but tell an
    // offline / Supabase-down user that rather than wrongly nagging them to
    // sign in (they may already be signed in, just offline).
    const auth = window.breakside?.auth;
    if (!auth?.isAuthenticated?.()) {
        listElement.innerHTML = (auth?.canActOffline?.() ?? !navigator.onLine)
            ? '<p>You\'re offline. Your teams will load when you\'re back online.</p>'
            : '<p>Please sign in to view your teams.</p>';
        return;
    }

    try {
        let userTeams;
        let allGames = [];
        // Keyed by team id, which is whatever the server says it is: a table
        // without a prototype (utils/idTable.js), like the ones below.
        let eventsByTeamId = newIdTable();
        let servedFromLocal = false;

        try {
            // Fetch teams the user has access to
            const response = await authFetch(`${API_BASE_URL}/api/auth/teams`);
            if (!response.ok) {
                if (response.status === 401) {
                    listElement.innerHTML = '<p>Session expired. Please sign in again.</p>';
                    return;
                }
                throw new Error(`Failed to fetch teams: ${response.statusText}`);
            }

            const data = await response.json();
            userTeams = data.teams || [];
            _cloudTeamsCache = userTeams;

            // Also fetch games and events
            if (typeof listServerGames === 'function') {
                allGames = await listServerGames();
            }

            // Fetch events for all teams
            await Promise.all(userTeams.map(async ({ team }) => {
                try {
                    if (typeof listTeamEvents === 'function') {
                        eventsByTeamId[team.id] = await listTeamEvents(team.id);
                    }
                } catch (e) {
                    console.warn(`Failed to fetch events for team ${team.id}:`, e);
                    eventsByTeamId[team.id] = [];
                }
            }));
        } catch (networkError) {
            // The server is unreachable (offline, DNS, 5xx). Everything the
            // coach recorded is still in localStorage, so draw THAT rather than
            // an error — this list being cloud-only is what made a whole
            // tournament's work look lost the moment the signal dropped.
            // (docs/offline-no-account-audit.md § 2.)
            const local = buildLocalTeamData(teams);
            if (!local.userTeams.length) {
                // Nothing cached either: the original error is the honest answer.
                throw networkError;
            }
            ({ userTeams, allGames } = local);
            eventsByTeamId = toIdTable(local.eventsByTeamId);
            servedFromLocal = true;
            log(`📴 Team list served from local storage (${userTeams.length} teams)`);
        }

        if (userTeams.length === 0) {
            _lastListData = null;
            listElement.innerHTML = `
                <p>No teams yet. Create your first team to get started!</p>
                <p class="text-hint">
                    Teams and games are stored in the cloud for multi-device access and coach collaboration.
                </p>
            `;
            return;
        }

        _lastListData = { userTeams, allGames, eventsByTeamId, servedFromLocal };
        renderCloudTeamsList(_lastListData);

    } catch (error) {
        console.error('Error populating cloud teams:', error);
        listElement.innerHTML = '<p>Error loading teams. Check connection and try again.</p>';
    }
}

/**
 * Draw the team list from already-fetched data. Split from the fetch so a
 * pin toggle can redraw at once from the last fetch instead of waiting on
 * the network; the periodic refresh still comes in through
 * populateCloudTeamsAndGames().
 *
 * @param {{userTeams: Array, allGames: Array, eventsByTeamId: Object,
 *          servedFromLocal: boolean}} [data] - defaults to the last fetch
 */
function renderCloudTeamsList(data = _lastListData) {
    const listElement = document.getElementById('cloudTeamsList');
    if (!listElement || !data) return;
    const { userTeams, allGames, eventsByTeamId, servedFromLocal } = data;

    // Group games by teamId
    const gamesByTeamId = groupById(allGames, game => game.teamId || null);

    // Sort games within each team by date (newest first)
    for (const teamId in gamesByTeamId) {
        gamesByTeamId[teamId].sort((a, b) => {
            const dateA = new Date(a.game_start_timestamp || 0);
            const dateB = new Date(b.game_start_timestamp || 0);
            return dateB - dateA;
        });
    }

    // Pinned teams first, then most recently opened on this device; teams
    // never opened here keep the old order, most recent game first. The
    // rules live in store/teamListPrefs.js.
    const prefs = readTeamListPrefs(localStorage);
    const { pinned, others } = arrangeTeams(userTeams, prefs,
        (teamId) => getMostRecentGameTimestamp(gamesByTeamId[teamId] || []));

    // Build the collapsible team list
    const container = document.createElement('div');
    container.className = 'teams-list-container';

    // Say so, rather than letting a local list pass for a synced one. The
    // difference matters: another coach's games won't be here, and neither
    // will anything this device hasn't recorded itself.
    if (servedFromLocal) {
        const notice = document.createElement('p');
        notice.className = 'text-hint offline-list-notice';
        notice.textContent =
            "Offline — showing games saved on this device. They'll sync when you're back online.";
        container.appendChild(notice);
    }

    const appendGroup = (entries, label) => {
        if (label) {
            const groupLabel = document.createElement('div');
            groupLabel.className = 'team-group-label';
            groupLabel.textContent = label;
            container.appendChild(groupLabel);
        }
        entries.forEach(({ team, role }) => {
            container.appendChild(buildTeamSection(team, role, {
                teamGames: gamesByTeamId[team.id] || [],
                teamEvents: eventsByTeamId[team.id] || [],
                pinned: isTeamPinned(prefs, team.id),
            }));
        });
    };

    // Group labels appear only once something is pinned; with nothing
    // pinned the list reads as the one plain list it always was.
    if (pinned.length > 0) {
        appendGroup(pinned, 'Pinned');
        if (others.length > 0) appendGroup(others, 'Other teams');
    } else {
        appendGroup(others, null);
    }

    // Preserve scroll position across the rebuild. The teams screen
    // auto-refreshes every ~10s; without this, emptying then refilling the
    // list collapses page height and the browser resets scroll, yanking the
    // user back up while they're reading older teams near the bottom.
    const scroller = document.scrollingElement || document.documentElement;
    const prevScrollTop = scroller.scrollTop;

    listElement.innerHTML = '';
    listElement.appendChild(container);
    _expandStateInitialized = true;

    // Restore after the new content is in place (clamped to the new max).
    scroller.scrollTop = prevScrollTop;
}

/**
 * One team's card: the two-row header, then the collapsible games/events
 * list with the coach action buttons.
 *
 * @param {object} team - team as the API returns it
 * @param {string} role - 'coach' | 'statkeeper' | 'viewer' (store/roles.js)
 * @param {{teamGames: Array, teamEvents: Array, pinned: boolean}} ctx
 * @returns {HTMLElement}
 */
function buildTeamSection(team, role, { teamGames, teamEvents, pinned }) {
    const hasActiveGames = teamHasActiveGames(teamGames);

    // Intrasquad scrimmages are pairs of squad-games sharing a scrimmageId
    // (store/scrimmage.js). They get their own cards and their own count, and
    // stay out of the games/events grouping below.
    const scrimmages = groupScrimmages(teamGames);
    const realGames = withoutScrimmages(teamGames);

    // Team section container
    const teamSection = document.createElement('div');
    teamSection.className = 'team-section';
    if (hasActiveGames) {
        teamSection.classList.add('has-active-games');
    }

    // Team header (collapsible, two-line layout)
    const teamHeader = document.createElement('div');
    teamHeader.className = 'team-header';

    // --- Top row ---
    const topRow = document.createElement('div');
    topRow.className = 'team-header-top';

    // Left side of top row
    const topLeft = document.createElement('div');
    topLeft.className = 'team-header-top-left';

    if (hasActiveGames) {
        const activeIndicator = document.createElement('span');
        activeIndicator.className = 'team-active-indicator';
        activeIndicator.textContent = '🟢';
        activeIndicator.title = 'Has active games';
        topLeft.appendChild(activeIndicator);
    }

    // An icon is drawn only from the inline form it is stored in.
    const iconUrl = safeIconUrl(team.iconUrl);
    if (iconUrl) {
        const teamIcon = document.createElement('img');
        teamIcon.src = iconUrl;
        teamIcon.className = 'team-header-icon';
        teamIcon.alt = team.name;
        topLeft.appendChild(teamIcon);
    }

    const teamNameSpan = document.createElement('span');
    teamNameSpan.className = 'team-header-name';
    teamNameSpan.textContent = team.name;
    topLeft.appendChild(teamNameSpan);

    topRow.appendChild(topLeft);

    // Right side: [pin] for everyone, then [gear] [trash] for coaches
    // (a stat keeper administers nothing: store/roles.js).
    const topRight = document.createElement('div');
    topRight.className = 'team-header-actions';

    // Pinning is a per-device view preference, not a team permission, so a
    // viewer gets it too. A newly pinned team lands at the top of the pinned
    // group (store/teamListPrefs.js pinTeam); tapping a pinned team unpins it.
    const pinBtn = document.createElement('button');
    pinBtn.innerHTML = '<i class="fas fa-thumbtack"></i>';
    pinBtn.classList.add('icon-button', 'team-pin-btn');
    if (pinned) pinBtn.classList.add('pinned');
    pinBtn.title = pinned ? 'Unpin team' : 'Pin team to the top';
    pinBtn.setAttribute('aria-label', pinBtn.title);
    pinBtn.setAttribute('aria-pressed', String(pinned));
    pinBtn.onclick = (e) => {
        e.stopPropagation();
        toggleTeamPinned(team.id);
    };
    topRight.appendChild(pinBtn);

    if (canManageTeam(role)) {
        const settingsBtn = document.createElement('button');
        settingsBtn.innerHTML = '<i class="fas fa-cog"></i><span class="icon-button-label">Team settings</span>';
        settingsBtn.classList.add('icon-button', 'team-settings-btn');
        settingsBtn.title = 'Team Settings';
        settingsBtn.onclick = (e) => {
            e.stopPropagation();
            selectCloudTeam(team).then(() => {
                if (typeof showTeamSettingsScreen === 'function') {
                    showTeamSettingsScreen('selectTeamScreen');
                }
            });
        };
        topRight.appendChild(settingsBtn);

        const deleteTeamBtn = document.createElement('button');
        deleteTeamBtn.innerHTML = '<i class="fas fa-trash icon-danger"></i>';
        deleteTeamBtn.classList.add('icon-button');
        deleteTeamBtn.title = 'Erase team permanently';
        deleteTeamBtn.onclick = (e) => {
            e.stopPropagation();
            deleteCloudTeam(team);
        };
        topRight.appendChild(deleteTeamBtn);
    }

    topRow.appendChild(topRight);

    teamHeader.appendChild(topRow);

    // --- Bottom row ---
    const bottomRow = document.createElement('div');
    bottomRow.className = 'team-header-bottom';

    if (role === 'coach') {
        const roleBadge = document.createElement('span');
        roleBadge.className = 'role-badge coach-badge';
        roleBadge.innerHTML = '<i class="fas fa-clipboard"></i> <span class="role-badge-text">Coach</span>';
        roleBadge.title = 'Coach';
        bottomRow.appendChild(roleBadge);
    } else if (role === 'statkeeper') {
        const roleBadge = document.createElement('span');
        roleBadge.className = 'role-badge statkeeper-badge';
        roleBadge.innerHTML = '<i class="fas fa-chart-bar"></i> <span class="role-badge-text">Stat Keeper</span>';
        roleBadge.title = 'Stat Keeper: records games, no team administration';
        bottomRow.appendChild(roleBadge);
    } else if (role === 'viewer') {
        const roleBadge = document.createElement('span');
        roleBadge.className = 'role-badge viewer-badge';
        roleBadge.innerHTML = '<i class="fas fa-eye"></i> <span class="role-badge-text">Viewer</span>';
        roleBadge.title = 'Viewer';
        bottomRow.appendChild(roleBadge);
    }

    const gameCount = document.createElement('span');
    gameCount.className = 'game-count';
    gameCount.textContent = `${realGames.length} game${realGames.length !== 1 ? 's' : ''}`
        + (scrimmages.length ? ` · ${scrimmages.length} scrimmage${scrimmages.length !== 1 ? 's' : ''}` : '');
    bottomRow.appendChild(gameCount);

    const rosterBtn = document.createElement('button');
    rosterBtn.innerHTML = '<i class="fas fa-users"></i> Roster';
    rosterBtn.classList.add('icon-button', 'text-icon-button');
    rosterBtn.title = 'View Roster';
    rosterBtn.onclick = (e) => {
        e.stopPropagation();
        setCurrentTeamRole(role);
        selectCloudTeam(team, { landOn: 'roster' });
    };
    bottomRow.appendChild(rosterBtn);

    // A shortcut to the Scrimmages group inside the card, once the team has
    // any: opens the card and the group and scrolls there. The stats live
    // on the group's own header, one tap further.
    if (scrimmages.length > 0) {
        const scrimBtn = document.createElement('button');
        scrimBtn.innerHTML = '<i class="fas fa-people-arrows"></i> Scrimmages';
        scrimBtn.classList.add('icon-button', 'text-icon-button', 'team-scrimmages-btn');
        scrimBtn.title = 'Show the scrimmages';
        scrimBtn.onclick = (e) => {
            e.stopPropagation();
            revealScrimmagesGroup(team.id);
        };
        bottomRow.appendChild(scrimBtn);
    }

    teamHeader.appendChild(bottomRow);
    teamSection.appendChild(teamHeader);

    // Games list (collapsible content)
    const gamesContainer = document.createElement('div');
    gamesContainer.className = 'team-games-container';

    // On first render, expand teams with active games; after that, preserve user's choice
    if (!_expandStateInitialized) {
        if (hasActiveGames) _expandedTeams.add(team.id);
    }
    gamesContainer.style.display = _expandedTeams.has(team.id) ? 'block' : 'none';

    // Index this team's events by id, and group its games by the event each
    // names. A game that names an event the team does not have is listed
    // with the standalone games.
    const eventMap = newIdTable();
    teamEvents.forEach(ev => { eventMap[ev.id] = ev; });

    const eventGameIds = new Set();
    const gamesByEventId = groupById(
        realGames.filter(game => game.eventId && eventMap[game.eventId]),
        game => game.eventId);
    for (const eid in gamesByEventId) {
        gamesByEventId[eid].forEach(game => eventGameIds.add(game.game_id));
    }
    const standaloneGames = realGames.filter(g => !eventGameIds.has(g.game_id));

    // Build the list: the Scrimmages group first, then events and standalone
    // games interleaved, newest first by most recent activity. Events and the
    // Scrimmages group are collapsible; which start open is
    // store/teamListGroups.js's call (the newest, and any with a coach in a
    // game right now; the Scrimmages group only when nothing listed is newer).
    const renderItems = [];

    if (scrimmages.length > 0) {
        renderItems.push({
            type: 'scrimmages', scrimmages,
            key: groupKey(team.id, 'scrimmages'),
            sortTs: Math.max(...scrimmages.map(s => s.startTs || 0)),
            active: scrimmages.some(s => s.games.some(isGameActive)),
            yieldsToNewer: true,
        });
    }

    // Add events with their latest game timestamp
    teamEvents.forEach(ev => {
        const evGames = gamesByEventId[ev.id] || [];
        const latestTs = getMostRecentGameTimestamp(evGames);
        renderItems.push({
            type: 'event', event: ev, games: evGames,
            key: groupKey(team.id, 'event', ev.id),
            sortTs: latestTs || new Date(ev.createdAt || 0).getTime(),
            active: evGames.some(isGameActive),
        });
    });

    // Add standalone games
    standaloneGames.forEach(game => {
        const ts = game.game_start_timestamp ? new Date(game.game_start_timestamp).getTime() : 0;
        renderItems.push({ type: 'game', game: game, sortTs: ts });
    });

    // Newest first, with the Scrimmages group always leading.
    const leads = item => (item.type === 'scrimmages' ? 1 : 0);
    renderItems.sort((a, b) => (leads(b) - leads(a)) || (b.sortTs - a.sortTs));

    // Every item, loose games included: a newer game is what keeps the
    // Scrimmages group from starting open.
    _groupStates = seedGroupStates(_groupStates, renderItems);

    if (renderItems.length === 0 && teamEvents.length === 0) {
        const noGamesMsg = document.createElement('div');
        noGamesMsg.className = 'no-games-message';
        noGamesMsg.textContent = 'No games yet';
        gamesContainer.appendChild(noGamesMsg);
    } else {
        renderItems.forEach(item => {
            if (item.type === 'event') {
                gamesContainer.appendChild(renderEventContainer(item.event, item.games, team, role, item));
            } else if (item.type === 'scrimmages') {
                gamesContainer.appendChild(renderScrimmagesGroup(item.scrimmages, team, role, teamGames, item));
            } else {
                const gamesList = document.createElement('ul');
                gamesList.className = 'games-list';
                gamesList.appendChild(renderGameItem(item.game, team, role));
                gamesContainer.appendChild(gamesList);
            }
        });
    }

    // Buttons row for anyone who records games. A game or a scrimmage is
    // two game syncs, which a stat keeper may make; an event is a team
    // document (POST /api/events), which only a coach may create.
    if (canRecordGames(role)) {
        const btnRow = document.createElement('div');
        btnRow.className = 'team-action-buttons';

        const newGameBtn = document.createElement('button');
        newGameBtn.className = 'new-game-btn';
        newGameBtn.innerHTML = '<i class="fas fa-plus"></i> New Game';
        newGameBtn.onclick = (e) => {
            e.stopPropagation();
            setCurrentTeamRole(role);
            selectCloudTeam(team, { landOn: 'startGame' });
        };
        btnRow.appendChild(newGameBtn);

        if (canManageTeam(role)) {
            const newEventBtn = document.createElement('button');
            newEventBtn.className = 'new-game-btn new-event-btn';
            newEventBtn.innerHTML = '<i class="fas fa-trophy"></i> New Event';
            newEventBtn.onclick = (e) => {
                e.stopPropagation();
                showCreateEventDialog(team);
            };
            btnRow.appendChild(newEventBtn);
        }

        const newScrimmageBtn = document.createElement('button');
        newScrimmageBtn.className = 'new-game-btn new-scrimmage-btn';
        newScrimmageBtn.innerHTML = '<i class="fas fa-people-arrows"></i> New Scrimmage';
        newScrimmageBtn.title = 'Split the roster into two squads and track both';
        newScrimmageBtn.onclick = (e) => {
            e.stopPropagation();
            setCurrentTeamRole(role);
            showNewScrimmageDialog(team);
        };
        btnRow.appendChild(newScrimmageBtn);

        gamesContainer.appendChild(btnRow);
    }

    teamSection.appendChild(gamesContainer);

    // Toggle expand/collapse on header click
    teamHeader.onclick = () => {
        const isExpanded = gamesContainer.style.display !== 'none';
        gamesContainer.style.display = isExpanded ? 'none' : 'block';
        if (isExpanded) {
            _expandedTeams.delete(team.id);
        } else {
            _expandedTeams.add(team.id);
        }
    };

    return teamSection;
}

/**
 * Drop deleted games from local state, so nothing can sync them back.
 *
 * A game opened from this list is pushed to the tail of team.games, and every
 * saveAllTeamsData() pushes that tail to the cloud — so deleting the game you
 * just reviewed, then saving anything, would POST it straight back into
 * existence (the sync endpoint creates what it doesn't find). Persisted
 * without the cloud push for the same reason.
 * @param {string[]} gameIds
 */
function forgetLocalGames(gameIds) {
    const ids = new Set(gameIds || []);
    let changed = false;
    teams.forEach(team => {
        if (!team || !Array.isArray(team.games)) return;
        const kept = team.games.filter(g => !(g && (ids.has(g.id) || ids.has(g.game_id))));
        if (kept.length !== team.games.length) {
            team.games = kept;
            changed = true;
        }
    });
    if (changed) saveAllTeamsData({ syncCurrentGame: false });

    // Redraw the list without them now, rather than after the refetch: the
    // deletes are queued, so a refetch that races them still lists the games.
    if (_lastListData && Array.isArray(_lastListData.allGames)) {
        _lastListData.allGames = _lastListData.allGames.filter(g => !(g && ids.has(g.game_id)));
        renderCloudTeamsList();
    }
}

/**
 * Delete a cloud game with confirmation (used by new UI)
 */
async function deleteCloudGameWithConfirm(gameId, team = null) {
    // Skip the confirm for test teams (throwaway dev data).
    const skipConfirm = typeof isTestTeam === 'function' && isTestTeam(team);
    if (!skipConfirm && !confirm('Are you sure you want to delete this game? This cannot be undone.')) return;

    try {
        await deleteGameFromCloud(gameId);
        forgetLocalGames([gameId]);
        populateCloudTeamsAndGames(); // Refresh list
    } catch (error) {
        alert('Failed to delete game: ' + error.message);
    }
}

/**
 * Select a cloud team and navigate to roster screen
 * Ensures the team is loaded into local state for the app to work with
 */
async function selectCloudTeam(cloudTeam, options = {}) {
    log('📥 Selecting cloud team:', cloudTeam.name);
    // landOn: 'roster' opens the Edit Roster screen directly; 'none' loads the
    // team into local state and stays on the current screen (a dialog over
    // the team list needs the roster, not a navigation); anything else
    // (default) opens the Start/Continue Game screen.
    const landOn = options.landOn || 'startGame';

    try {
        // Check if we already have this team in local state
        let localTeam = teams.find(t => t.id === cloudTeam.id);

        if (!localTeam) {
            // Team not in local state - sync it
            log('📥 Team not in local state, syncing...');
            if (typeof syncUserTeams === 'function') {
                await syncUserTeams();
                localTeam = teams.find(t => t.id === cloudTeam.id);
            }
        }

        if (!localTeam) {
            // Still not found - create it from cloud data
            log('📥 Creating local team from cloud data...');
            localTeam = new Team(cloudTeam.name, [], cloudTeam.id);
            localTeam.createdAt = cloudTeam.createdAt || new Date().toISOString();
            localTeam.updatedAt = cloudTeam.updatedAt || localTeam.createdAt;
            localTeam.playerIds = cloudTeam.playerIds || [];
            localTeam.lines = cloudTeam.lines || [];
            localTeam.teamSymbol = cloudTeam.teamSymbol || null;
            localTeam.iconUrl = cloudTeam.iconUrl || null;
            // A viewer's team is usually born here: carry the stats restriction.
            localTeam.viewerStatsLevel = cloudTeam.viewerStatsLevel || null;

            // Fetch players for the team
            try {
                const playersResponse = await authFetch(`${API_BASE_URL}/api/teams/${cloudTeam.id}/players`);
                if (playersResponse.ok) {
                    const playersData = await playersResponse.json();
                    localTeam.teamRoster = (playersData.players || []).map(p => {
                        if (typeof deserializePlayer === 'function') {
                            return deserializePlayer(p);
                        }
                        return p;
                    });
                }
            } catch (e) {
                console.warn('Failed to fetch team players:', e);
            }

            teams.push(localTeam);
            if (typeof saveAllTeamsData === 'function') {
                saveAllTeamsData();
            }
        }

        setCurrentTeam(localTeam);
        recordTeamViewed(localTeam.id);

        if (typeof updateTeamRosterDisplay === 'function') {
            updateTeamRosterDisplay();
        }
        if (landOn === 'none') {
            // Caller keeps its screen (e.g. the New Scrimmage dialog).
        } else if (landOn === 'roster' && typeof showEditRosterScreen === 'function') {
            showEditRosterScreen('selectTeamScreen');
        } else if (typeof showStartGameScreen === 'function') {
            showStartGameScreen('selectTeamScreen');
        } else {
            showScreen('teamRosterScreen');
        }

    } catch (error) {
        console.error('Error selecting cloud team:', error);
        alert('Failed to load team: ' + error.message);
    }
}

/**
 * Erase a team and everything that only existed because of it.
 *
 * This used to be a `confirm()` in front of `DELETE /api/teams/{id}` whose text
 * promised to "permanently delete the team and all its games". It did not: the
 * DELETE removes one JSON file and leaves the games, their version backups, the
 * shares pointing at them, the invites and the memberships behind — unreachable
 * through the UI but complete on disk, roster snapshots and player names
 * included. The promise is now kept by the erase endpoint, and the dialog shows
 * the coach exactly what it counted before anything happens.
 */
function deleteCloudTeam(team) {
    showEraseTeamDialog(team, {
        // Local state is cleaned inside the dialog, only after the server
        // confirms; this just redraws the list it left behind.
        onErased: () => populateCloudTeamsAndGames(),
    });
}

/**
 * Resume a game from the cloud
 * Loads the game data and enters the appropriate screen
 */
/**
 * Whether a game record matches the given canonical game id. The local Game
 * `.id` is canonical and the server mirrors it as `game_id`; call sites pass
 * the server `game_id`. Normalize so dedupe works whether a record carries
 * `.id`, `.game_id`, or both — otherwise a divergence pushes the same game
 * twice into `currentTeam.games`.
 */
function gameMatchesId(g, gameId) {
    return !!g && (g.id === gameId || g.game_id === gameId);
}

async function resumeCloudGame(cloudTeam, gameId, role) {
    log('📥 Resuming cloud game:', gameId, role ? `(${role})` : '');

    try {
        // Set the team role before entering the game screen
        setCurrentTeamRole(role || 'coach');

        // First ensure the team is loaded
        await selectCloudTeam(cloudTeam);

        // Load the game from cloud
        if (typeof loadGameFromCloud !== 'function') {
            throw new Error('Game loading not available');
        }

        const game = await loadGameFromCloud(gameId);
        if (!game) {
            throw new Error('Failed to load game data');
        }

        // Check if this game already exists in the local team
        const existingIndex = currentTeam.games.findIndex(g => gameMatchesId(g, gameId));
        if (existingIndex !== -1) {
            // Remove existing game from its current position
            currentTeam.games.splice(existingIndex, 1);
        }
        // Add game to end of array so currentGame() returns it
        currentTeam.games.push(game);

        // If game is part of an event, set currentEvent
        if (game.eventId && typeof listTeamEvents === 'function') {
            try {
                const events = await listTeamEvents(cloudTeam.id);
                const ev = events.find(e => e.id === game.eventId);
                if (ev) {
                    setCurrentEvent(deserializeTournamentEvent(ev));
                }
            } catch (e) {
                console.warn('Could not load event for game:', e);
            }
        }

        // Save local state
        if (typeof saveAllTeamsData === 'function') {
            saveAllTeamsData();
        }

        // Navigate to panel-based game screen
        // late-bound back-edge (gameScreenSync/gameScreenEvents live "above"
        // this layer); see ARCHITECTURE.md § ES modules — the window shims at
        // the owners are kept deliberately.
        if (typeof window.enterGameScreen === 'function') {
            window.enterGameScreen();
            const pointInProgress = typeof isPointInProgress === 'function' && isPointInProgress();
            if (!pointInProgress && typeof window.transitionToBetweenPoints === 'function') {
                window.transitionToBetweenPoints();
            }
        }

    } catch (error) {
        console.error('Error resuming cloud game:', error);
        alert('Failed to resume game: ' + error.message);
    }
}

/**
 * Open a completed game's summary from the team list.
 * Loads the game from cloud, adds to local state, then shows the summary screen.
 */
async function openCompletedGameSummary(cloudTeam, gameId) {
    try {
        await selectCloudTeam(cloudTeam);

        if (typeof loadGameFromCloud !== 'function') {
            throw new Error('Game loading not available');
        }

        const game = await loadGameFromCloud(gameId);
        if (!game) {
            throw new Error('Failed to load game data');
        }

        // Ensure game is in local state
        const existingIndex = currentTeam.games.findIndex(g => gameMatchesId(g, gameId));
        if (existingIndex !== -1) {
            currentTeam.games.splice(existingIndex, 1);
        }
        currentTeam.games.push(game);

        if (typeof showGameSummaryFromList === 'function') {
            showGameSummaryFromList(game);
        }
    } catch (error) {
        console.error('Error opening game summary:', error);
        alert('Failed to load game: ' + error.message);
    }
}

function initializeTeamSelection() {
    const loadTeamBtn = document.getElementById('loadTeamBtn');
    const fileInput = document.getElementById('fileInput');
    if (loadTeamBtn && fileInput) {
        loadTeamBtn.onclick = () => fileInput.click();
        fileInput.addEventListener('change', (event) => {
            const file = event.target.files ? event.target.files[0] : null;
            if (!file) return;

            const reader = new FileReader();
            reader.onload = function(e) {
                try {
                    const jsonData = JSON.parse(e.target.result);
                    const newTeams = deserializeTeams(JSON.stringify([jsonData]));
                    if (newTeams && newTeams[0]) {
                        teams.push(newTeams[0]);
                        setCurrentTeam(newTeams[0]);
                        if (typeof updateTeamRosterDisplay === 'function') {
                            updateTeamRosterDisplay();
                        }
                        showSelectTeamScreen();
                    }
                } catch (error) {
                    console.error('Error parsing JSON:', error);
                }
            };
            reader.readAsText(file);
        });
    }

    const switchTeamsBtn = document.getElementById('switchTeamsBtn');
    if (switchTeamsBtn) {
        switchTeamsBtn.addEventListener('click', () => {
            // Save current team data before switching
            if (typeof saveAllTeamsData === 'function') {
                saveAllTeamsData();
            }
            showSelectTeamScreen();
        });
    }

    const downloadTeamBtn = document.getElementById('downloadTeamBtn');
    if (downloadTeamBtn) {
        downloadTeamBtn.addEventListener('click', () => {
            if (currentTeam) {
                const teamData = serializeTeam(currentTeam);
                const filename = `${currentTeam.name}_${new Date().toISOString().split('T')[0]}.json`;
                downloadJSON(teamData, filename);
            } else {
                alert('No team selected.');
            }
        });
    }

    // Create-team modal close button (scoped to that modal).
    const createTeamModal = document.getElementById('createTeamModal');
    const createTeamClose = createTeamModal?.querySelector('.close');
    if (createTeamClose) {
        createTeamClose.addEventListener('click', () => {
            createTeamModal.style.display = 'none';
        });
    }

    // Join-a-Team (invite code) modal wiring.
    const joinInput = document.getElementById('teamsJoinCodeInput');
    const joinBtn = document.getElementById('teamsJoinBtn');
    const joinModalClose = document.getElementById('closeJoinTeamCodeModal');
    if (joinInput) {
        joinInput.addEventListener('input', (e) => { e.target.value = e.target.value.toUpperCase(); });
        joinInput.addEventListener('keypress', (e) => {
            if (e.key === 'Enter' && typeof handleJoinCodeFromTeamsScreen === 'function') {
                handleJoinCodeFromTeamsScreen();
            }
        });
    }
    if (joinBtn) {
        joinBtn.addEventListener('click', () => {
            if (typeof handleJoinCodeFromTeamsScreen === 'function') {
                handleJoinCodeFromTeamsScreen();
            }
        });
    }
    if (joinModalClose) {
        joinModalClose.addEventListener('click', closeJoinTeamModal);
    }

    const saveNewTeamBtn = document.getElementById('saveNewTeamBtn');
    if (saveNewTeamBtn) {
        saveNewTeamBtn.addEventListener('click', async () => {
            const input = document.getElementById('newTeamNameInput');
            const newTeamName = input ? input.value.trim() : '';

            if (!newTeamName) {
                alert('Please enter a team name.');
                return;
            }

            // Offline-first: only hard-block when the user is genuinely signed
            // out *and* online (i.e. we can reach Supabase and confirmed there's
            // no session). Offline / Supabase-down falls through to the local
            // create + queue-for-sync path below.
            const auth = window.breakside?.auth;
            const isAuthed = auth?.isAuthenticated?.() === true;
            const canOffline = auth?.canActOffline?.() ?? !navigator.onLine;
            if (!isAuthed && !canOffline) {
                alert('Please sign in to create a team.');
                return;
            }

            // Disable button while creating
            saveNewTeamBtn.disabled = true;
            saveNewTeamBtn.textContent = 'Creating...';

            // Shared offline fallback: create the team locally and queue for sync.
            const createTeamLocally = () => {
                log('📴 Offline - creating team locally and queueing for sync');
                const newTeam = new Team(newTeamName);
                teams.push(newTeam);
                setCurrentTeam(newTeam);
                recordTeamViewed(newTeam.id);

                if (typeof createTeamOffline === 'function') {
                    createTeamOffline({
                        id: newTeam.id,
                        name: newTeam.name,
                        playerIds: newTeam.playerIds || [],
                        lines: newTeam.lines || []
                    });
                }

                if (typeof saveAllTeamsData === 'function') {
                    saveAllTeamsData();
                }
                if (typeof updateTeamRosterDisplay === 'function') {
                    updateTeamRosterDisplay();
                }

                const modal = document.getElementById('createTeamModal');
                if (modal) {
                    modal.style.display = 'none';
                }
                if (input) {
                    input.value = '';
                }

                showScreen('teamRosterScreen');
                alert('Team created locally. It will sync to the cloud when you\'re back online.');
            };

            try {
                // Not authenticated but allowed to act offline (offline or
                // Supabase unreachable): skip the server round-trip entirely.
                if (!isAuthed) {
                    createTeamLocally();
                    return;
                }

                // Phase 6b: Create team on cloud first
                const newTeam = new Team(newTeamName);

                // Create on server
                const response = await authFetch(`${API_BASE_URL}/api/teams`, {
                    method: 'POST',
                    body: JSON.stringify({
                        id: newTeam.id,
                        name: newTeam.name,
                        playerIds: newTeam.playerIds || [],
                        lines: newTeam.lines || []
                    })
                });

                if (!response.ok) {
                    const errorData = await response.json().catch(() => ({}));
                    throw new Error(errorData.detail || `Server error: ${response.status}`);
                }

                const result = await response.json();
                log('✅ Team created on server:', result);

                // Add to local state
                teams.push(newTeam);
                setCurrentTeam(newTeam);
                recordTeamViewed(newTeam.id);

                if (typeof saveAllTeamsData === 'function') {
                    saveAllTeamsData();
                }

                if (typeof updateTeamRosterDisplay === 'function') {
                    updateTeamRosterDisplay();
                }

                // Close modal and navigate
                const modal = document.getElementById('createTeamModal');
                if (modal) {
                    modal.style.display = 'none';
                }
                if (input) {
                    input.value = '';
                }

                showScreen('teamRosterScreen');

            } catch (error) {
                console.error('Failed to create team:', error);

                // If offline or network error, queue for later sync
                if (!navigator.onLine || error.message.includes('Failed to fetch')) {
                    createTeamLocally();
                } else {
                    alert('Failed to create team: ' + error.message);
                }
            } finally {
                saveNewTeamBtn.disabled = false;
                saveNewTeamBtn.textContent = 'Create Team';
            }
        });
    }

    window.addEventListener('click', (event) => {
        const modal = document.getElementById('createTeamModal');
        if (modal && event.target === modal) {
            modal.style.display = 'none';
        }
    });

    const restoreGamesBtn = document.getElementById('restoreGamesBtn');
    if (restoreGamesBtn) {
        restoreGamesBtn.addEventListener('click', async () => {
            // In cloud-only mode, "restore" means re-sync from cloud
            if (!confirm('Re-sync all data from the cloud? This will refresh your local cache with the latest cloud data.')) {
                return;
            }

            restoreGamesBtn.disabled = true;
            restoreGamesBtn.innerHTML = '<i class="fas fa-sync fa-spin"></i> Syncing...';

            try {
                if (typeof syncUserTeams === 'function') {
                    await syncUserTeams();
                }

                // Set currentTeam to the first team if teams were loaded
                if (teams.length > 0) {
                    setCurrentTeam(teams[0]);
                }
                if (currentTeam && typeof updateTeamRosterDisplay === 'function') {
                    updateTeamRosterDisplay();
                }
                showSelectTeamScreen();

            } catch (error) {
                console.error('Sync failed:', error);
                alert('Failed to sync from cloud: ' + error.message);
            } finally {
                restoreGamesBtn.disabled = false;
                restoreGamesBtn.innerHTML = '<i class="fas fa-cloud-download-alt"></i> Re-sync from Cloud';
            }
        });

        // Update button text to reflect cloud-only model
        restoreGamesBtn.innerHTML = '<i class="fas fa-cloud-download-alt"></i> Re-sync';
        restoreGamesBtn.title = 'Re-sync all data from the cloud';
    }

    const clearGamesBtn = document.getElementById('clearGamesBtn');
    if (clearGamesBtn) {
        clearGamesBtn.addEventListener('click', () => {
            // One wipe, shared with sign-out: auth/auth.js clearLocalData()
            // owns the list of keys that hold a coach's data. This button used
            // to keep its own — `clearSyncData()` plus
            // `localStorage.removeItem('breakside_teams')`, a key nothing has
            // ever written — so it destroyed the sync queue while leaving
            // 'teamsData' (every roster, every game log) fully intact, exactly
            // opposite to what the dialog promised. Reached window-qualified
            // because auth is upstream of this module in the import graph.
            const clearLocalData = window.breakside?.auth?.clearLocalData;
            if (typeof clearLocalData !== 'function') {
                alert('Clear Cache is unavailable right now. Please reload the page and try again.');
                return;
            }

            // Now that this genuinely erases local data, say so when some of
            // it has nowhere else to live. clearLocalData() takes a recovery
            // snapshot in that case, but there is no restore UI for it.
            const pending = getSyncStatus().pendingCount || 0;
            const warning = pending > 0
                ? `${pending} change${pending === 1 ? '' : 's'} on this device ` +
                  `${pending === 1 ? 'has' : 'have'} not synced to the cloud yet and will be erased.\n\n`
                : '';

            if (!confirm(
                `${warning}Clear local cache? This will remove all locally cached data on ` +
                'this device, including teams, rosters and game history. Your data on ' +
                'the cloud will NOT be affected.\n\n' +
                'You will need to re-sync from the cloud after clearing.'
            )) {
                return;
            }

            // Wipes localStorage and the in-memory teams/sync caches, so the
            // `teams` and `currentTeam` live bindings are reset for us.
            clearLocalData();

            // Refresh the display
            showSelectTeamScreen();

            alert('Local cache cleared. Use "Re-sync" or refresh the page to reload data from the cloud.');
        });

        // Update button text to reflect cloud-only model
        clearGamesBtn.innerHTML = '<i class="fas fa-eraser"></i> Clear Cache';
        clearGamesBtn.title = 'Clear local cache (cloud data is not affected)';
    }
}

initializeTeamSelection();

/**
 * Handle invite code entry from the teams screen.
 * Reuses the join logic from teamSettings.js but reads from the teams-screen input.
 */
async function handleJoinCodeFromTeamsScreen() {
    const input = document.getElementById('teamsJoinCodeInput');
    if (!input) return;

    const code = input.value.trim().toUpperCase();
    // Codes are 8 characters; 5-character codes minted before 2026-08 are
    // still redeemable until they expire, so accept the whole range.
    if (code.length < 5 || code.length > 8) {
        alert('Please enter your invite code (8 characters)');
        return;
    }

    if (!window.breakside?.auth?.isAuthenticated?.()) {
        alert('Please sign in to join a team');
        return;
    }

    try {
        const response = await authFetch(`${API_BASE_URL}/api/invites/${code}/info`);

        if (response.status === 404) {
            alert('Invite not found. Please check the code and try again.');
            return;
        }
        if (response.status === 410) {
            const data = await response.json();
            alert(data.detail || 'This invite has expired or been revoked.');
            return;
        }
        if (!response.ok) {
            throw new Error('Failed to load invite info');
        }

        const info = await response.json();

        if (!confirm(`Join "${info.teamName}" as ${roleLabel(info.role)}?\nInvited by ${info.invitedBy || 'a coach'}`)) {
            return;
        }

        const headers = {};
        const redeemResponse = await authFetch(`${API_BASE_URL}/api/invites/${code}/redeem`, {
            method: 'POST',
            headers
        });

        if (redeemResponse.status === 409) {
            alert("You're already on this team!");
            return;
        }
        if (!redeemResponse.ok) {
            const data = await redeemResponse.json();
            throw new Error(data.detail || 'Failed to join team');
        }

        const result = await redeemResponse.json();
        recordTeamViewed(result.team?.id);
        input.value = '';
        closeJoinTeamModal();
        alert(`Joined ${result.team?.name || 'the team'} as ${roleLabel(result.membership?.role)}!`);

        if (typeof syncUserTeams === 'function') {
            await syncUserTeams();
        }
        showSelectTeamScreen();

    } catch (error) {
        console.error('Error joining team:', error);
        alert('Failed to join team: ' + error.message);
    }
}

/**
 * Open/close the Join-a-Team (invite code) modal, and open the Create-Team modal.
 * Invoked from the compact actions row on the teams screen.
 */
function openJoinTeamModal() {
    const modal = document.getElementById('joinTeamCodeModal');
    if (!modal) return;
    const input = document.getElementById('teamsJoinCodeInput');
    if (input) input.value = '';
    modal.style.display = 'block';
    if (input) input.focus();
}

function closeJoinTeamModal() {
    const modal = document.getElementById('joinTeamCodeModal');
    if (modal) modal.style.display = 'none';
}

function openCreateTeamModal() {
    const modal = document.getElementById('createTeamModal');
    if (!modal) return;
    const input = document.getElementById('newTeamNameInput');
    if (input) input.value = '';
    modal.style.display = 'block';
    if (input) input.focus();
}

/**
 * Render a single game list item
 * @param {object} game - Game metadata from the server
 * @param {object} team - Parent team
 * @param {string} role - 'coach' | 'statkeeper' | 'viewer' (store/roles.js)
 * @param {object} [parentEvent] - If set and event has phases, render a phase picker
 */
function renderGameItem(game, team, role, parentEvent) {
    const gameItem = document.createElement('li');
    gameItem.className = 'game-item';
    if (isGameActive(game)) {
        gameItem.classList.add('game-active');
    }

    // --- Line 1: date vs opponent score ---
    const line1 = document.createElement('div');
    line1.className = 'game-line1';

    const d = game.game_start_timestamp ? new Date(game.game_start_timestamp) : null;
    const dateStr = d
        ? `${String(d.getMonth()+1).padStart(2,'0')}/${String(d.getDate()).padStart(2,'0')}/${String(d.getFullYear()).slice(-2)}`
        : '??/??/??';
    const scoreText = `${game.scores?.team || 0}-${game.scores?.opponent || 0}`;
    line1.textContent = `${dateStr}  vs ${game.opponent || '???'}  ${scoreText}`;
    gameItem.appendChild(line1);

    // --- Line 2: Join button + delete ---
    const line2 = document.createElement('div');
    line2.className = 'game-line2';

    if (!game.game_end_timestamp && canRecordGames(role)) {
        const joinBtn = document.createElement('button');
        joinBtn.textContent = 'Join';
        joinBtn.className = 'game-join-btn';
        joinBtn.title = 'Join Game';
        joinBtn.onclick = (e) => {
            e.stopPropagation();
            resumeCloudGame(team, game.game_id, role);
        };
        line2.appendChild(joinBtn);
    }
    if (game.game_end_timestamp && canRecordGames(role)) {
        const reviewBtn = document.createElement('button');
        reviewBtn.textContent = 'Review';
        reviewBtn.className = 'game-join-btn game-watch-btn';
        reviewBtn.title = 'Review Game';
        reviewBtn.onclick = (e) => {
            e.stopPropagation();
            openCompletedGameSummary(team, game.game_id);
        };
        line2.appendChild(reviewBtn);
    }
    if (role === 'viewer') {
        const watchBtn = document.createElement('button');
        watchBtn.textContent = game.game_end_timestamp ? 'Review' : 'Watch';
        watchBtn.className = 'game-join-btn game-watch-btn';
        watchBtn.title = game.game_end_timestamp ? 'Review Game' : 'Watch Live';
        watchBtn.onclick = (e) => {
            e.stopPropagation();
            if (game.game_end_timestamp) {
                openCompletedGameSummary(team, game.game_id);
            } else {
                resumeCloudGame(team, game.game_id, role);
            }
        };
        line2.appendChild(watchBtn);
    }

    // --- Inline phase picker (event games with phases configured, coach only) ---
    // Sits between the Review/Join button and the trash icon so each game item
    // stays one row tall.
    if (canManageTeam(role) && parentEvent && (parentEvent.phases || []).length > 0) {
        const select = document.createElement('select');
        select.className = 'game-phase-select';
        const noneOpt = document.createElement('option');
        noneOpt.value = '';
        noneOpt.textContent = 'Select phase';
        select.appendChild(noneOpt);
        parentEvent.phases.forEach(p => {
            const opt = document.createElement('option');
            opt.value = p;
            opt.textContent = p;
            select.appendChild(opt);
        });
        select.value = game.phase || '';
        select.onclick = (e) => e.stopPropagation();
        select.onchange = async (e) => {
            e.stopPropagation();
            const newPhase = select.value || null;
            select.disabled = true;
            try {
                await updateGamePhase(game.game_id, newPhase);
                game.phase = newPhase;
            } catch (err) {
                alert('Failed to update phase: ' + err.message);
                select.value = game.phase || '';
            } finally {
                select.disabled = false;
            }
        };
        line2.appendChild(select);
    }

    const spacer = document.createElement('span');
    spacer.style.flex = '1';
    line2.appendChild(spacer);

    if (canManageTeam(role)) {
        const deleteBtn = document.createElement('button');
        deleteBtn.innerHTML = '<i class="fas fa-trash icon-danger"></i>';
        deleteBtn.classList.add('icon-button');
        deleteBtn.title = 'Delete Game';
        deleteBtn.onclick = (e) => {
            e.stopPropagation();
            deleteCloudGameWithConfirm(game.game_id, team);
        };
        line2.appendChild(deleteBtn);
    }
    gameItem.appendChild(line2);

    // --- Line 3 (if active): coaches badge ---
    if (isGameActive(game)) {
        const line3 = document.createElement('div');
        line3.className = 'game-line3';
        const activeBadge = document.createElement('span');
        activeBadge.className = 'game-active-badge';
        const coachNames = game.activeCoaches.join(', ');
        activeBadge.textContent = `🟢 ${coachNames} coaching`;
        activeBadge.title = 'Active coaches in this game';
        line3.appendChild(activeBadge);
        gameItem.appendChild(line3);
    }

    return gameItem;
}

// =============================================================================
// Collapsible groups: events, the Scrimmages group, each scrimmage
// =============================================================================

/** The key a group's open/closed state is kept under (store/teamListGroups.js). */
function groupKey(teamId, kind, id = '') {
    return `${teamId}|${kind}${id ? `:${id}` : ''}`;
}

/**
 * The frame every group in a team card shares: a header whose top row
 * (name, record, chevron) toggles the group, a row of header buttons and a
 * body that hide while it is collapsed. Events, the Scrimmages group and
 * each scrimmage sub-card are all this frame with different contents, so
 * the collapsing, the keyboard handling and the "which start open" rule are
 * written once. The toggle flips classes in place rather than redrawing the
 * list; the state map remembers the choice for the next redraw.
 *
 * @param {{key: string, cssClass?: string, icon?: string, active?: boolean,
 *          closed?: boolean, title: string, titleTitle?: string,
 *          record?: HTMLElement|null, buttons?: HTMLElement[]}} spec
 * @returns {{container: HTMLElement, body: HTMLElement}}
 */
function buildGroupCard({ key, cssClass = '', icon = '', active = false, closed = false, title, titleTitle = '', record = null, buttons = [] }) {
    const container = document.createElement('div');
    container.className = `event-container ${cssClass}`.trim();
    container.dataset.groupKey = key;
    if (closed) container.classList.add('event-closed');
    if (active) container.classList.add('group-active');

    const header = document.createElement('div');
    header.className = 'event-header';

    const headerTop = document.createElement('div');
    headerTop.className = 'event-header-top';
    headerTop.setAttribute('role', 'button');
    headerTop.setAttribute('tabindex', '0');

    if (active) {
        const dot = document.createElement('span');
        dot.className = 'team-active-indicator';
        dot.textContent = '🟢';
        dot.title = 'A coach is in a game here right now';
        headerTop.appendChild(dot);
    }

    const nameSpan = document.createElement('span');
    nameSpan.className = 'event-name';
    if (icon) {
        const iconEl = document.createElement('i');
        iconEl.className = `fas ${icon} group-icon`;
        iconEl.setAttribute('aria-hidden', 'true');
        nameSpan.appendChild(iconEl);
    }
    nameSpan.appendChild(document.createTextNode(title));
    if (titleTitle) nameSpan.title = titleTitle;
    headerTop.appendChild(nameSpan);

    if (record) headerTop.appendChild(record);

    const chevron = document.createElement('i');
    chevron.className = 'fas fa-chevron-down group-chevron';
    chevron.setAttribute('aria-hidden', 'true');
    headerTop.appendChild(chevron);
    header.appendChild(headerTop);

    if (buttons.length) {
        const headerBtns = document.createElement('div');
        headerBtns.className = 'event-header-btns';
        buttons.forEach(btn => headerBtns.appendChild(btn));
        header.appendChild(headerBtns);
    }
    container.appendChild(header);

    const body = document.createElement('div');
    body.className = 'group-body';
    container.appendChild(body);

    const apply = (open) => {
        container.classList.toggle('collapsed', !open);
        headerTop.setAttribute('aria-expanded', open ? 'true' : 'false');
    };
    apply(isGroupOpen(_groupStates, key));

    const flip = () => {
        const open = container.classList.contains('collapsed');
        _groupStates = setGroupOpen(_groupStates, key, open);
        apply(open);
    };
    headerTop.onclick = (e) => {
        e.stopPropagation();
        flip();
    };
    headerTop.onkeydown = (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            e.stopPropagation();
            flip();
        }
    };

    return { container, body };
}

/** A header button for a group card: an icon and a label that CSS may hide. */
function groupHeaderButton({ icon, label, labelClass = 'ev-btn-label', title, cssClass = '', onClick }) {
    const btn = document.createElement('button');
    btn.innerHTML = `<i class="fas ${escapeAttr(icon)}"></i>` + (label ? `<span class="${escapeAttr(labelClass)}">${escapeHtml(label)}</span>` : '');
    btn.classList.add('icon-button', 'event-header-btn');
    if (cssClass) cssClass.split(' ').forEach(c => c && btn.classList.add(c));
    btn.title = title;
    btn.onclick = (e) => {
        e.stopPropagation();
        onClick();
    };
    return btn;
}

/**
 * Render an event container with its games
 * @param {object} event
 * @param {Array} games - the event's game summaries
 * @param {object} team
 * @param {string} role - 'coach' | 'statkeeper' | 'viewer' (store/roles.js)
 * @param {{key: string, active: boolean}} item - from buildTeamSection
 */
function renderEventContainer(event, games, team, role, item) {
    const buttons = [];
    if (canManageTeam(role)) {
        // Roster label collapses "Event roster + stats" → "Roster + stats" →
        // icon-only; the settings label drops out first. See @container rules
        // in css/teams.css.
        const rosterBtn = document.createElement('button');
        rosterBtn.innerHTML = '<i class="fas fa-users"></i>' +
            '<span class="ev-btn-label ev-roster-full">Event roster + stats</span>' +
            '<span class="ev-btn-label ev-roster-short">Roster + stats</span>';
        rosterBtn.classList.add('icon-button', 'event-header-btn');
        rosterBtn.title = 'Event Roster + Stats';
        rosterBtn.onclick = (e) => {
            e.stopPropagation();
            showEventRosterScreen(event, team);
        };
        buttons.push(rosterBtn);

        buttons.push(groupHeaderButton({
            icon: 'fa-cog', label: 'Event settings', labelClass: 'ev-btn-label ev-settings-label',
            title: 'Event Settings',
            onClick: () => showEventSettingsDialog(event, team),
        }));

        // One public link for the whole event: its games and its stats
        // (game/shareGame.js). Its label drops with the settings label.
        buttons.push(groupHeaderButton({
            icon: 'fa-share-alt', label: 'Share', labelClass: 'ev-btn-label ev-settings-label',
            title: 'Share event — a public link to its games and stats',
            onClick: () => showShareEventDialog(event),
        }));
    }

    // W-L record
    let record = null;
    if (games.length > 0) {
        const wins = games.filter(g => (g.scores?.team || 0) > (g.scores?.opponent || 0)).length;
        const losses = games.filter(g => (g.scores?.opponent || 0) > (g.scores?.team || 0)).length;
        record = document.createElement('span');
        record.className = 'event-record';
        record.textContent = `${wins}W-${losses}L`;
    }

    const { container, body } = buildGroupCard({
        key: item.key,
        active: item.active,
        closed: event.status === 'closed',
        title: event.status === 'closed' ? `${event.name} (closed)` : event.name,
        record,
        buttons,
    });

    // Event games — bucket by phase if phases configured
    if (games.length > 0) {
        const phases = event.phases || [];
        if (phases.length === 0) {
            const gamesList = document.createElement('ul');
            gamesList.className = 'games-list event-games-list';
            games.forEach(game => {
                gamesList.appendChild(renderGameItem(game, team, role, event));
            });
            body.appendChild(gamesList);
        } else {
            // Group into ordered phase buckets, then an "Unassigned" bucket
            const buckets = new Map();
            phases.forEach(p => buckets.set(p, []));
            const unassigned = [];
            games.forEach(g => {
                if (g.phase && buckets.has(g.phase)) {
                    buckets.get(g.phase).push(g);
                } else {
                    unassigned.push(g);
                }
            });
            const appendBucket = (label, bucketGames, extraClass = '') => {
                if (bucketGames.length === 0) return;
                const phaseHeader = document.createElement('div');
                phaseHeader.className = `event-phase-header ${extraClass}`.trim();
                phaseHeader.textContent = label;
                body.appendChild(phaseHeader);
                const gamesList = document.createElement('ul');
                gamesList.className = 'games-list event-games-list';
                bucketGames.forEach(game => {
                    gamesList.appendChild(renderGameItem(game, team, role, event));
                });
                body.appendChild(gamesList);
            };
            buckets.forEach((bucketGames, phaseLabel) => appendBucket(phaseLabel, bucketGames));
            appendBucket('Unassigned', unassigned, 'event-phase-unassigned');
        }
    }

    // "New Event Game" button for anyone who records games (only open events)
    if (canRecordGames(role) && event.status !== 'closed') {
        const newGameBtn = document.createElement('button');
        newGameBtn.className = 'new-game-btn event-new-game-btn';
        newGameBtn.innerHTML = '<i class="fas fa-plus"></i> New Event Game';
        newGameBtn.onclick = (e) => {
            e.stopPropagation();
            startNewEventGame(event, team);
        };
        body.appendChild(newGameBtn);
    }

    return container;
}

// =============================================================================
// Intrasquad scrimmages (store/scrimmage.js)
// =============================================================================

/**
 * Open the scrimmage stats screen for a team, from this team's listed games.
 * @param {object} team - team as the API returns it
 * @param {Array} teamGames - the team's game summaries (both squad halves included)
 * @param {string|null} [scrimmageId] - start narrowed to one scrimmage
 */
function openScrimmageStats(team, teamGames, scrimmageId = null) {
    const scrimmageGames = (teamGames || []).filter(g => g && g.scrimmageId);
    selectCloudTeam(team, { landOn: 'none' }).then(() => {
        showScrimmageStatsScreen(team, scrimmageGames, { scrimmageId });
    });
}

/**
 * Delete both halves of a scrimmage (each is a game of its own on the
 * server), after one confirmation.
 */
async function deleteScrimmageWithConfirm(scrimmage, team) {
    const skipConfirm = typeof isTestTeam === 'function' && isTestTeam(team);
    const label = scrimmageLabel(scrimmage);
    if (!skipConfirm && !confirm(`Delete ${label}? Both squads' games and their stats will be deleted. This cannot be undone.`)) return;
    try {
        const ids = scrimmage.games.map(g => g.game_id);
        for (const id of ids) {
            await deleteGameFromCloud(id);
        }
        forgetLocalGames(ids);
        populateCloudTeamsAndGames();
    } catch (error) {
        alert('Failed to delete scrimmage: ' + error.message);
    }
}

/**
 * End both halves of a scrimmage from the card, after one confirmation.
 * Each half is stamped on this device's copies first (so the card, and an
 * offline list, show Review at once and a later sync of that copy carries
 * the end) and then on the server by a metadata PATCH (store/sync.js
 * endGameOnCloud) — never a full sync, since the coach pressing End tracks
 * at most one half and holds a stale copy of the other. A coach still
 * tracking a squad is returned to the team list by their next refresh.
 */
async function endScrimmageWithConfirm(scrimmage, team) {
    const live = (scrimmage.games || []).filter(g => !g.game_end_timestamp);
    if (!live.length) return;
    const skipConfirm = typeof isTestTeam === 'function' && isTestTeam(team);
    const label = scrimmageLabel(scrimmage);
    if (!skipConfirm && !confirm(`End ${label}? Both squads' games will be ended, and a coach still tracking a squad is returned to the team list.`)) return;

    const at = new Date().toISOString();
    const failures = [];
    for (const game of live) {
        markLocalGameEnded(game.game_id, at);
        try {
            await endGameOnCloud(game.game_id, at);
        } catch (err) {
            console.error(`Could not end ${game.game_id}:`, err);
            failures.push(err.message);
        }
    }
    saveAllTeamsData({ syncCurrentGame: false });

    // Redraw from the last fetch with the halves ended, rather than after
    // the refetch: a queued PATCH may land after the refetch does.
    if (_lastListData && Array.isArray(_lastListData.allGames)) {
        const ids = new Set(live.map(g => g.game_id));
        _lastListData.allGames.forEach(g => {
            if (g && ids.has(g.game_id) && !g.game_end_timestamp) g.game_end_timestamp = at;
        });
        renderCloudTeamsList();
    }
    log(`🏁 Scrimmage ended: ${label} (${scrimmage.id})`);
    if (failures.length) {
        alert(`${label} is ended on this phone, but the server refused: ${failures.join('; ')}`);
    }
    populateCloudTeamsAndGames();
}

/** Stamp every local copy of a game as ended (the first end stands). */
function markLocalGameEnded(gameId, at) {
    teams.forEach(t => (t?.games || []).forEach(g => {
        if (g && gameMatchesId(g, gameId) && !g.gameEndTimestamp) g.gameEndTimestamp = new Date(at);
    }));
}

/**
 * End the other half of the scrimmage `game` belongs to — what the in-game
 * End Game on a squad-game does after ending its own half, so a scrimmage
 * ends as one thing from wherever it is ended. The sibling is found on this
 * device first (the coach who created the scrimmage holds both halves),
 * else in the server's game list; its local copies are stamped and the
 * server is PATCHed (endGameOnCloud), exactly as the card's End Scrimmage
 * does. Offline with no local copy of the sibling, nothing can be reached:
 * this half ends alone and the card's End Scrimmage finishes the job later.
 * Never throws — the caller has already ended its own game.
 * @param {object} game - the squad-game just ended on this device
 * @param {string} at - the ISO end stamp it was given
 * @returns {Promise<number>} how many other halves were ended
 */
async function endOtherScrimmageHalves(game, at) {
    if (!game || !game.scrimmageId) return 0;
    const ids = new Set();
    teams.forEach(t => (t?.games || []).forEach(g => {
        if (g && g.scrimmageId === game.scrimmageId && g.id && !gameMatchesId(g, game.id)) ids.add(g.id);
    }));
    if (ids.size === 0) {
        try {
            (await listServerGames()).forEach(g => {
                if (g && g.scrimmageId === game.scrimmageId && g.game_id && g.game_id !== game.id) ids.add(g.game_id);
            });
        } catch (err) {
            log(`Could not list the scrimmage's other half: ${err.message}`);
        }
    }
    let ended = 0;
    for (const id of ids) {
        markLocalGameEnded(id, at);
        try {
            await endGameOnCloud(id, at);
            ended++;
        } catch (err) {
            console.error(`Could not end the other squad's game ${id}:`, err);
        }
        if (_lastListData && Array.isArray(_lastListData.allGames)) {
            _lastListData.allGames.forEach(g => {
                if (g && g.game_id === id && !g.game_end_timestamp) g.game_end_timestamp = at;
            });
        }
    }
    if (ids.size) saveAllTeamsData({ syncCurrentGame: false });
    if (ended) log(`🏁 Scrimmage ${game.scrimmageId}: the other half ended too`);
    return ended;
}

/**
 * Open a team's Scrimmages group in place: expand the card and the group,
 * and scroll it into view. The team header's Scrimmages button.
 */
function revealScrimmagesGroup(teamId) {
    const key = groupKey(teamId, 'scrimmages');
    _expandedTeams.add(teamId);
    _groupStates = setGroupOpen(_groupStates, key, true);
    renderCloudTeamsList();
    const el = document.querySelector(`.event-container[data-group-key="${CSS.escape(key)}"]`);
    if (el && typeof el.scrollIntoView === 'function') {
        el.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    }
}

/**
 * The Scrimmages group: one collapsible card per team holding every
 * scrimmage as a sub-card, with the all-scrimmages stats on its header —
 * a special kind of event, in the list's terms. Its own sub-cards follow
 * the same open-by-default rule among themselves (the newest, and any
 * being tracked right now).
 * @param {Array} scrimmages - from groupScrimmages, newest first
 * @param {object} team - team as the API returns it
 * @param {string} role - 'coach' | 'statkeeper' | 'viewer' (store/roles.js)
 * @param {Array} teamGames - the team's game summaries, for the stats screen
 * @param {{key: string, active: boolean}} item - from buildTeamSection
 */
function renderScrimmagesGroup(scrimmages, team, role, teamGames, item) {
    // Viewers get the stats too: the screen only reads.
    const statsBtn = groupHeaderButton({
        icon: 'fa-chart-bar', label: 'Scrimmage stats', cssClass: 'scrimmages-stats-btn',
        title: 'Stats across every scrimmage',
        onClick: () => {
            setCurrentTeamRole(role);
            openScrimmageStats(team, teamGames);
        },
    });

    const { container, body } = buildGroupCard({
        key: item.key,
        cssClass: 'scrimmages-group',
        icon: 'fa-people-arrows',
        active: item.active,
        title: `Scrimmages (${scrimmages.length})`,
        titleTitle: 'Intrasquad scrimmages: practice games between two squads of this team',
        buttons: [statsBtn],
    });

    const subs = scrimmages.map(scrimmage => ({
        scrimmage,
        key: groupKey(team.id, 'scrimmage', scrimmage.id),
        sortTs: scrimmage.startTs || 0,
        active: scrimmage.games.some(isGameActive),
    }));
    _groupStates = seedGroupStates(_groupStates, subs);
    subs.forEach(sub => body.appendChild(renderScrimmageContainer(sub.scrimmage, team, role, teamGames, sub)));

    return container;
}

/**
 * One scrimmage's sub-card: the label and date with the score as the two
 * halves report it on the toggling row; Stats, Squads, End Scrimmage and
 * delete on the button row; then a row per squad with its Track / Review
 * button.
 * @param {object} scrimmage - from groupScrimmages
 * @param {object} team - team as the API returns it
 * @param {string} role - 'coach' | 'statkeeper' | 'viewer' (store/roles.js)
 * @param {Array} teamGames - the team's game summaries, for the Stats button
 * @param {{key: string, active: boolean}} item - from renderScrimmagesGroup
 */
function renderScrimmageContainer(scrimmage, team, role, teamGames, item) {
    const names = scrimmageSquadNames(scrimmage);
    const scores = scrimmageScores(scrimmage);
    const over = isScrimmageOver(scrimmage);

    // Inside the Scrimmages group the word is redundant, so an unlabelled
    // scrimmage is just its date; the full label is kept for the dialogs.
    const dateStr = scrimmage.startTs ? formatShortDate(scrimmage.startTs) : '';
    const title = scrimmage.name
        ? `${scrimmage.name}${dateStr ? ` · ${dateStr}` : ''}`
        : (dateStr || scrimmageLabel(scrimmage));

    // The score as best known (a half nobody has tracked yet is left out);
    // when both halves are being recorded and disagree, show each squad's
    // own reading, flagged, rather than pick one (a coach missed a point
    // somewhere) — the hint in the body says what that means.
    const record = document.createElement('span');
    record.className = 'event-record scrimmage-score';
    if (!scores.agree) {
        record.classList.add('scrimmage-score-mismatch');
        record.innerHTML = '<i class="fas fa-exclamation-triangle" aria-hidden="true"></i> ';
        record.appendChild(document.createTextNode(
            `${names.X} ${scores.X.us}–${scores.X.them} · ${names.Y} ${scores.Y.us}–${scores.Y.them}`));
        record.title = "The two squads' games disagree on the score: each coach records their own";
    } else {
        record.textContent = `${names.X} ${scores.score.us} – ${scores.score.them} ${names.Y}`;
    }

    const buttons = [groupHeaderButton({
        icon: 'fa-chart-bar', label: 'Stats', title: 'Stats for this scrimmage',
        onClick: () => {
            setCurrentTeamRole(role);
            openScrimmageStats(team, teamGames, scrimmage.id);
        },
    })];

    if (canManageTeam(role)) {
        // Squads, their names and the label can change after creation — a
        // late arrival, a lopsided first half. Both halves are updated at
        // once, and coaches tracking either squad see it on their phones.
        buttons.push(groupHeaderButton({
            icon: 'fa-user-edit', label: 'Squads', cssClass: 'scrimmage-edit-btn',
            title: 'Edit the squads, their names or the label',
            onClick: () => {
                setCurrentTeamRole(role);
                showEditSquadsDialog(team, scrimmage.id, { summaries: scrimmage.squads });
            },
        }));

        // End both halves at once. The label shortens to "End" on a narrow
        // card (@container rule in css/teams.css). Gone once both have ended.
        if (!over) {
            const endBtn = document.createElement('button');
            endBtn.innerHTML = '<i class="fas fa-flag-checkered"></i>' +
                '<span class="ev-btn-label ev-end-full">End Scrimmage</span>' +
                '<span class="ev-btn-label ev-end-short">End</span>';
            endBtn.classList.add('icon-button', 'event-header-btn', 'scrimmage-end-btn');
            endBtn.title = "End the scrimmage (both squads' games)";
            endBtn.onclick = (e) => {
                e.stopPropagation();
                endScrimmageWithConfirm(scrimmage, team);
            };
            buttons.push(endBtn);
        }

        buttons.push(groupHeaderButton({
            icon: 'fa-trash icon-danger', label: '', cssClass: 'scrimmage-delete-btn',
            title: "Delete scrimmage (both squads' games)",
            onClick: () => deleteScrimmageWithConfirm(scrimmage, team),
        }));
    }

    const { container, body } = buildGroupCard({
        key: item.key,
        cssClass: `scrimmage-container${over ? ' scrimmage-over' : ''}`,
        active: item.active,
        title,
        titleTitle: 'Intrasquad scrimmage',
        record,
        buttons,
    });
    container.querySelector('.event-name').classList.add('scrimmage-name');

    const list = document.createElement('ul');
    list.className = 'games-list event-games-list';
    SQUADS.forEach(squad => {
        const game = scrimmage.squads[squad];
        if (game) list.appendChild(renderSquadGameItem(game, names[squad], team, role));
    });
    body.appendChild(list);

    if (!scores.agree) {
        const hint = document.createElement('p');
        hint.className = 'text-hint scrimmage-score-hint';
        hint.textContent = 'Each coach records their own squad\'s game, and the two disagree on the score: '
            + `${names.X}'s game has it ${scores.X.us}–${scores.X.them}, ${names.Y}'s ${scores.Y.us}–${scores.Y.them}.`;
        body.appendChild(hint);
    }

    return container;
}

/**
 * One squad's row on a scrimmage card: the squad's name and its own score,
 * then Track (a live half) or Review (an ended one) — Watch / Review for a
 * viewer — and the live-coaches badge.
 */
function renderSquadGameItem(game, squadName, team, role) {
    const item = document.createElement('li');
    item.className = 'game-item scrimmage-squad-item';
    if (isGameActive(game)) item.classList.add('game-active');

    const line = document.createElement('div');
    line.className = 'game-line2 scrimmage-squad-line';

    const name = document.createElement('span');
    name.className = 'scrimmage-squad-name';
    name.textContent = squadName;
    line.appendChild(name);

    const score = document.createElement('span');
    score.className = 'scrimmage-squad-score';
    score.textContent = `${game.scores?.team || 0}–${game.scores?.opponent || 0}`;
    score.title = `${squadName}'s score, as its coach recorded it`;
    line.appendChild(score);

    const ended = !!game.game_end_timestamp;
    const btn = document.createElement('button');
    btn.className = 'game-join-btn' + (ended || !canRecordGames(role) ? ' game-watch-btn' : '');
    if (canRecordGames(role)) {
        btn.textContent = ended ? 'Review' : 'Track';
        btn.title = ended ? `Review ${squadName}'s game` : `Keep stats for ${squadName}`;
    } else {
        btn.textContent = ended ? 'Review' : 'Watch';
        btn.title = ended ? `Review ${squadName}'s game` : `Watch ${squadName} live`;
    }
    btn.onclick = (e) => {
        e.stopPropagation();
        if (ended) openCompletedGameSummary(team, game.game_id);
        else resumeCloudGame(team, game.game_id, role);
    };
    line.appendChild(btn);

    if (isGameActive(game)) {
        const badge = document.createElement('span');
        badge.className = 'game-active-badge';
        badge.textContent = `🟢 ${(game.activeCoaches || []).join(', ')} coaching`;
        badge.title = 'Active coaches on this squad';
        line.appendChild(badge);
    }

    item.appendChild(line);
    return item;
}

// --- ES-module exports ---
// _cloudTeamsCache is a live binding read by teams/activeGamePolling.js.
export {
    showSelectTeamScreen, isGameActive, populateCloudTeamsAndGames, findCloudTeam,
    selectCloudTeam, resumeCloudGame, endOtherScrimmageHalves, _cloudTeamsCache,
};
// window survivor: late-bound back-edge hook (called by auth/loginScreen.js,
// store/sync.js, screens/navigation.js — all evaluate before this file and
// cannot import from it without a cycle/reorder)
window.showSelectTeamScreen = showSelectTeamScreen;

// The two buttons of the actions row above the team list (data-app-action).
registerAction('open-join-team', () => openJoinTeamModal());
registerAction('open-create-team', () => openCreateTeamModal());
