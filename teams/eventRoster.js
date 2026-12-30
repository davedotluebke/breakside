/*
 * Event Roster Management
 * Manages the roster for a TournamentEvent: select attending players and add pickups.
 * Table-based layout matching team roster UI pattern.
 */
import {
    Gender, generateShortId, eventSnapshotPlayers, mergeRosterSnapshot,
} from '../store/models.js';
import {
    currentTeam, currentEvent, setCurrentEvent, deserializeTournamentEvent,
    saveAllTeamsData,
} from '../store/storage.js';
import { pruneLinesToSquad } from '../store/scrimmage.js';
import { formatPlayerName, currentGame } from '../utils/helpers.js';
import {
    loadEventGames, filterGames, getGamesPlayerStats, getGamesRecord,
    getGamesTeamStats, formatGameLabel, sumPlayerStats, formatTeamStatsLine,
} from '../utils/eventStats.js';
import { createTableSortController } from '../utils/tableSort.js';
import { attachStatsColumnHelp } from '../utils/statsHelp.js';
import { StatsLevel } from '../utils/statsLevel.js';
import {
    activeStatsLevel, lockedStatsLevel, wireActiveStatsLevelSelect, getFunOptions,
} from '../utils/statsAudience.js';
import { renderFunStats, clearFunStats } from '../ui/funStatsView.js';
import { screenStatsColumns } from '../utils/statsColumns.js';
import { buildEventWorkbook, buildGameWorkbook } from '../utils/exportWorkbook.js';
import { openExportDialog } from '../ui/exportDialog.js';
import { gameLogText } from './gameSummary.js';
import { updateEventOnCloud, syncEventToCloud } from '../store/sync.js';
import { mountConnections } from '../ui/gameFlowChart.js';
import { showScreen, returnToGameFromRoster } from '../screens/navigation.js';
import { showControllerToast } from '../game/controllerState.js';
import { log } from '../utils/logger.js';
import { newIdTable } from '../utils/idTable.js';
import { buildRosterRow } from './rosterRowHelpers.js';
import {
    showEditPlayerDialog, closeEditPlayerDialog, validateJerseyNumber,
} from './rosterManagement.js';

// Module-level state
let currentEventRosterEvent = null;
let eventRosterPlayerIds = new Set();
let eventRosterPickups = [];
// Per-event position/line overrides for team players: { [playerId]: {position, defaultLine} }.
// Seeded from event.roster.overrides, persisted by saveEventRoster.
// Keyed by player id, as are the overrides saved with the event: tables
// without a prototype (utils/idTable.js).
let eventRosterOverrides = newIdTable();
// The event's games, loaded from cloud once per screen visit. Every filter
// (all / phase / single game) and the xlsx export are computed from this list,
// so switching filters is instant and costs no extra fetches.
let cachedEventGames = null; // { eventId, games }
let eventRosterSortController = null;
let eventRosterSortState = null; // persists sort across re-renders
// Current scope: {} = everything, {phase} = one phase, {gameId} = one game.
let eventRosterFilter = {};
// Where Back and Save go: the team list, or the live game this screen was
// opened from (the in-game menu's Event Roster + Stats, game/gameScreenEvents.js).
let eventRosterReturnTo = 'selectTeamScreen';

/**
 * The stats columns the active Stats level shows. The column set itself lives
 * in utils/statsColumns.js, shared with the Review screen (teams/gameSummary.js)
 * so the two tables always show the same stats in the same order. None at the
 * Fun level: the table is then the attendance list, under the Fun panel.
 */
function activeEventRosterColumns() {
    return screenStatsColumns(activeStatsLevel());
}

/**
 * Who the export covers: the checked team players plus every pickup. Pickups
 * are always in — they were only ever added because they showed up.
 */
function attendingEventPlayers() {
    const roster = currentTeam ? currentTeam.teamRoster : [];
    return [...roster.filter(p => eventRosterPlayerIds.has(p.id)), ...eventRosterPickups];
}

/**
 * Show the event roster UI for editing an event's roster
 * @param {object} event - The event data object from the server
 * @param {object} [options]
 * @param {string} [options.returnTo='selectTeamScreen'] - 'gameScreen' when
 *   opened from a live game's menu: Back and Save return to the game, and
 *   Save also applies the roster to that game (applyEventRosterToLiveGame).
 */
function showEventRosterUI(event, { returnTo = 'selectTeamScreen' } = {}) {
    currentEventRosterEvent = event;
    eventRosterReturnTo = returnTo;
    cachedEventGames = null; // clear cache for fresh load
    eventRosterSortState = null; // reset sort for new event
    eventRosterFilter = {}; // reset to "All games" when opening a new event
    renderEventRosterFilterRow();

    // Clone roster state into local variables
    const existingPlayerIds = event.roster?.playerIds || [];
    const roster = currentTeam ? currentTeam.teamRoster : [];

    // If no playerIds saved yet, default to all team players checked
    if (existingPlayerIds.length === 0 && roster.length > 0) {
        eventRosterPlayerIds = new Set(roster.map(p => p.id));
    } else {
        eventRosterPlayerIds = new Set(existingPlayerIds);
    }

    eventRosterPickups = (event.roster?.pickupPlayers || []).map(p => ({ ...p }));

    // Clone existing per-event overrides (shallow-clone each entry).
    const savedOverrides = event.roster?.overrides || {};
    eventRosterOverrides = newIdTable();
    Object.keys(savedOverrides).forEach(id => { eventRosterOverrides[id] = { ...savedOverrides[id] }; });

    // Set header (will be updated with record after stats load)
    const header = document.getElementById('eventRosterHeader');
    if (header) {
        const hasGameIds = (event.gameIds || []).length > 0;
        header.textContent = hasGameIds
            ? `${event.name} — Loading stats...`
            : `${event.name} — Roster + Stats`;
    }

    // The table is drawn once the event's games have loaded. Until then the
    // one from the last visit must not stand there: its boxes can show ticks
    // that were never saved, or those of another event.
    document.getElementById('eventRosterList')?.replaceChildren();

    showScreen('eventRosterScreen');
    renderEventRosterTable();
}

/**
 * Encode/decode the scope-select option values. Phases and game ids share one
 * <select>, so each value carries its own kind.
 */
function filterToValue(filter) {
    if (filter.gameId) return `game:${filter.gameId}`;
    if (filter.phase) return `phase:${filter.phase}`;
    return '';
}
function valueToFilter(value) {
    if (!value) return {};
    if (value.startsWith('game:')) return { gameId: value.slice(5) };
    if (value.startsWith('phase:')) return { phase: value.slice(6) };
    return {};
}

/**
 * Render the filter row: the scope menu ("All games", each declared phase,
 * then each individual game) plus the Stats detail menu. The scope menu is
 * hidden when there is nothing to narrow to; the Stats menu always shows.
 */
function renderEventRosterFilterRow() {
    const row = document.getElementById('eventRosterFilterRow');
    const scopeWrap = document.getElementById('eventRosterScopeWrap');
    const select = document.getElementById('eventRosterScopeFilter');
    const levelSelect = document.getElementById('eventRosterStatsLevel');
    if (!row) return;

    row.style.display = '';
    wireActiveStatsLevelSelect(levelSelect, () => renderEventRosterTable());

    if (!scopeWrap || !select) return;
    const phases = currentEventRosterEvent?.phases || [];
    const games = cachedEventGames?.games || [];
    // Only one game and no phases → nothing to narrow to.
    if (phases.length === 0 && games.length < 2) {
        scopeWrap.style.display = 'none';
        return;
    }
    scopeWrap.style.display = '';

    select.innerHTML = '';
    const allOpt = document.createElement('option');
    allOpt.value = '';
    allOpt.textContent = 'All games';
    select.appendChild(allOpt);

    if (phases.length > 0) {
        const group = document.createElement('optgroup');
        group.label = 'Phases';
        phases.forEach(p => {
            const opt = document.createElement('option');
            opt.value = `phase:${p}`;
            opt.textContent = p;
            group.appendChild(opt);
        });
        select.appendChild(group);
    }

    if (games.length > 0) {
        const group = document.createElement('optgroup');
        group.label = 'Games';
        games.forEach(g => {
            const opt = document.createElement('option');
            opt.value = `game:${g.id}`;
            opt.textContent = formatGameLabel(g);
            group.appendChild(opt);
        });
        select.appendChild(group);
    }

    select.value = filterToValue(eventRosterFilter);
    // A stale selection (e.g. the game vanished) falls back to "All games".
    if (select.selectedIndex < 0) {
        select.value = '';
        eventRosterFilter = {};
    }
    select.onchange = () => {
        eventRosterFilter = valueToFilter(select.value);
        renderEventRosterTable();
    };
}

/** The label for the current filter, appended to the screen header. */
function currentFilterLabel() {
    if (eventRosterFilter.phase) return ` — ${eventRosterFilter.phase}`;
    if (eventRosterFilter.gameId) {
        const game = (cachedEventGames?.games || []).find(g => g.id === eventRosterFilter.gameId);
        return game ? ` — ${formatGameLabel(game)}` : '';
    }
    return '';
}

/**
 * Render the event roster table rows with full event statistics.
 * Shows roster immediately, then loads stats from cloud asynchronously.
 */
async function renderEventRosterTable() {
    const tbody = document.getElementById('eventRosterList');
    if (!tbody) return;

    // Save and detach sort controller before rebuilding
    if (eventRosterSortController) {
        eventRosterSortState = eventRosterSortController.getSortState();
        eventRosterSortController.detach();
        eventRosterSortController = null;
    }

    // Load the event's games from cloud once (games aren't in local state),
    // then derive every filtered view from that list without re-fetching.
    const event = currentEventRosterEvent;
    let eventPlayerStats = newIdTable();
    let record = null;
    let teamStats = null;
    let scopedGames = [];
    const eventId = event?.id;
    const hasGameIds = (event?.gameIds || []).length > 0;

    if (hasGameIds) {
        if (!cachedEventGames || cachedEventGames.eventId !== eventId) {
            try {
                cachedEventGames = { eventId, games: await loadEventGames(event) };
                // The scope menu lists the games, so it can only be built now.
                renderEventRosterFilterRow();
            } catch (e) {
                console.error('Error loading event games:', e);
                cachedEventGames = { eventId, games: [] };
            }
        }
        const games = filterGames(cachedEventGames.games, eventRosterFilter);
        scopedGames = games;
        eventPlayerStats = getGamesPlayerStats(games);
        record = getGamesRecord(games);
        teamStats = getGamesTeamStats(games);
    }

    const hasStats = Object.keys(eventPlayerStats).length > 0;
    const statsColumns = activeEventRosterColumns();

    const exportBtn = document.getElementById('exportEventRosterBtn');
    if (exportBtn) exportBtn.style.display = hasStats ? '' : 'none';

    // Clear and rebuild after async load
    tbody.innerHTML = '';

    // Update header with record if available
    const header = document.getElementById('eventRosterHeader');
    if (header && event) {
        const recordStr = record && (record.wins + record.losses + record.ties) > 0
            ? ` (${record.wins}W-${record.losses}L${record.ties ? `-${record.ties}T` : ''})`
            : '';
        header.textContent = `${event.name}${currentFilterLabel()}${recordStr}`;
    }

    // Team-level breaks/holds line
    const teamStatsEl = document.getElementById('eventRosterTeamStats');
    if (teamStatsEl) {
        if (teamStats && teamStats.total > 0 && typeof formatTeamStatsLine === 'function') {
            teamStatsEl.textContent = formatTeamStatsLine(teamStats);
            teamStatsEl.style.display = '';
        } else {
            teamStatsEl.style.display = 'none';
            teamStatsEl.textContent = '';
        }
    }

    // Connections (ui/gameFlowChart.js): who threw to whom across the games
    // in scope. Follows the scope menu like the stats do; hidden when no
    // game in scope recorded a pass with both ends.
    const fun = activeStatsLevel() === StatsLevel.FUN;
    renderEventConnections(fun ? [] : scopedGames);

    const funHost = document.getElementById('eventRosterFunStats');
    if (fun && hasStats) {
        renderFunStats(funHost, [...(currentTeam ? currentTeam.teamRoster : []), ...eventRosterPickups], eventPlayerStats);
    } else {
        clearFunStats(funHost);
    }

    // Header row
    const headerRow = document.createElement('tr');
    const thCheckbox = document.createElement('th');
    thCheckbox.style.width = '30px';
    thCheckbox.classList.add('roster-header');
    headerRow.appendChild(thCheckbox);
    const thName = document.createElement('th');
    thName.textContent = 'Name';
    thName.style.textAlign = 'left';
    thName.classList.add('roster-header');
    headerRow.appendChild(thName);

    if (hasStats) {
        statsColumns.forEach(col => {
            const th = document.createElement('th');
            th.textContent = col.label;
            th.classList.add('roster-header');
            headerRow.appendChild(th);
        });
    }
    tbody.appendChild(headerRow);

    // Team player rows
    const rowStats = [];
    const roster = currentTeam ? currentTeam.teamRoster : [];
    roster.forEach(player => {
        const ps = eventPlayerStats[player.id] || {};
        if (hasStats) rowStats.push(ps);
        const row = createEventRosterPlayerRow(player, ps, hasStats, statsColumns, {
            isPickup: false,
            checked: eventRosterPlayerIds.has(player.id),
            onCheckChange: (checked) => {
                if (checked) eventRosterPlayerIds.add(player.id);
                else eventRosterPlayerIds.delete(player.id);
            }
        });
        tbody.appendChild(row);
    });

    // Pickup player rows
    eventRosterPickups.forEach((pickup, idx) => {
        const ps = eventPlayerStats[pickup.id] || {};
        if (hasStats) rowStats.push(ps);
        const row = createEventRosterPlayerRow(pickup, ps, hasStats, statsColumns, {
            isPickup: true,
            pickupIndex: idx
        });
        tbody.appendChild(row);
    });

    // Team aggregate row
    if (hasStats && statsColumns.length) {
        const totals = sumPlayerStats(rowStats);
        const aggRow = buildRosterRow([
            { value: '', className: 'team-total-cell' },
            { value: 'Team', className: ['roster-name-column', 'team-total-cell'] },
            ...statsColumns.map(col => ({ value: col.value(totals), className: 'team-total-cell' }))
        ]);
        aggRow.classList.add('team-aggregate-row');

        tbody.appendChild(aggRow);
    }

    // Attach sort controller
    if (typeof createTableSortController === 'function') {
        const columns = [
            { key: 'checkbox', type: 'checkbox', colIndex: 0 },
            { key: 'name', type: 'string', colIndex: 1 }
        ];
        if (hasStats) {
            // Column indices shift with the stats level, so derive them.
            statsColumns.forEach((col, i) => {
                columns.push({ key: col.key, type: col.type, colIndex: i + 2 });
            });
        }
        eventRosterSortController = createTableSortController({
            getHeaderRow: () => tbody.querySelector('tr:first-child'),
            getDataRows: () => Array.from(tbody.querySelectorAll('tr:not(:first-child):not(.team-aggregate-row)')),
            getAggregateRows: () => Array.from(tbody.querySelectorAll('.team-aggregate-row')),
            getTbody: () => tbody,
            columns
        });
        eventRosterSortController.attach();

        // Restore previous sort state if re-rendering
        if (eventRosterSortState) {
            eventRosterSortController.sort(eventRosterSortState.key, eventRosterSortState.direction);
        }
    }
    if (typeof attachStatsColumnHelp === 'function') {
        attachStatsColumnHelp(tbody.querySelector('tr:first-child'));
    }
}

let eventConnectionsView = null;
function renderEventConnections(games) {
    const section = document.getElementById('eventConnectionsSection');
    const host = document.getElementById('eventConnectionsHost');
    if (!section || !host) return;
    const view = eventConnectionsView && eventConnectionsView.view ? eventConnectionsView.view() : 'list';
    if (eventConnectionsView) { try { eventConnectionsView.destroy(); } catch (e) { /* gone */ } eventConnectionsView = null; }
    eventConnectionsView = games.length ? mountConnections(host, games, { view }) : null;
    section.style.display = eventConnectionsView ? '' : 'none';
}

/**
 * Build a player row for the event roster table.
 * @param {object} player - roster player or pickup
 * @param {object} ps - this player's stats from eventPlayerStats (or {})
 * @param {boolean} hasStats - whether the table is showing stat columns at all
 * @param {Array<object>} statsColumns - the columns the active level shows
 * @param {object} options - {isPickup, checked, onCheckChange, pickupIndex}
 */
function createEventRosterPlayerRow(player, ps, hasStats, statsColumns, options) {
    const displayName = typeof formatPlayerName === 'function' ? formatPlayerName(player) : player.name;
    const nameClasses = [];
    if (player.gender === Gender.FMP) nameClasses.push('player-fmp');
    else if (player.gender === Gender.MMP) nameClasses.push('player-mmp');

    let checkCell;
    if (options.isPickup) {
        checkCell = { value: '', style: { textAlign: 'center' } };
    } else {
        const checkbox = document.createElement('input');
        checkbox.type = 'checkbox';
        checkbox.checked = options.checked;
        checkbox.onchange = () => options.onCheckChange(checkbox.checked);
        checkCell = { element: checkbox, style: { textAlign: 'center' } };
    }

    // Mark team players that carry a per-event position/line override.
    const hasOverride = !options.isPickup
        && !!(eventRosterOverrides[player.id]
            && (eventRosterOverrides[player.id].position || eventRosterOverrides[player.id].defaultLine));

    const nameCell = {
        value: options.isPickup ? `${displayName} (pickup)` : (hasOverride ? `${displayName} ✎` : displayName),
        className: nameClasses.length ? nameClasses : undefined
    };
    if (options.isPickup) {
        nameCell.style = { cursor: 'pointer' };
        nameCell.onClick = () => {
            showEditPlayerDialog(player, {
                context: 'pickup',
                onSave: (updated) => {
                    Object.assign(player, updated);
                    renderEventRosterTable();
                },
                onDelete: () => {
                    eventRosterPickups.splice(options.pickupIndex, 1);
                    renderEventRosterTable();
                    closeEditPlayerDialog();
                }
            });
        };
    } else {
        // Team player: tap the name to set/clear a per-event position/line override.
        nameCell.style = { cursor: 'pointer' };
        nameCell.onClick = () => openEventOverrideDialog(player);
    }

    const cells = [checkCell, nameCell];
    if (hasStats) {
        statsColumns.forEach(col => cells.push({ value: col.value(ps) }));
    }

    const row = buildRosterRow(cells);
    if (options.isPickup) row.className = 'pickup-row';
    return row;
}

/**
 * Open the edit dialog in event-override mode for a team player, letting the
 * coach set (or clear) a per-event position/line override without touching the
 * base player. Writes into eventRosterOverrides; persisted by saveEventRoster.
 * @param {object} player - team roster player (live ref)
 */
function openEventOverrideDialog(player) {
    const ov = eventRosterOverrides[player.id] || {};
    const hasOverride = !!(ov.position || ov.defaultLine);
    showEditPlayerDialog(player, {
        context: 'eventOverride',
        hasOverride,
        overridePosition: ov.position || null,
        overrideDefaultLine: ov.defaultLine || null,
        // Inherited (base-player) values shown greyed while not overriding.
        inheritedPosition: player.position || null,
        inheritedDefaultLine: player.defaultLine || null,
        onSave: (result) => {
            if (result.override) {
                eventRosterOverrides[player.id] = {
                    position: result.position || null,
                    defaultLine: result.defaultLine || null
                };
            } else {
                delete eventRosterOverrides[player.id];
            }
            renderEventRosterTable();
            // Persist immediately — the dialog Confirm is a deliberate action,
            // so the override must survive leaving the screen without also
            // requiring the separate roster Save button. Surface failures.
            persistEventRoster().catch(err => {
                console.error('Failed to save event override:', err);
                alert('Failed to save override: ' + (err && err.message ? err.message : err));
            });
        }
    });
}

/**
 * Add a pickup player to the event roster
 * @param {string} gender - Gender value (Gender.FMP, Gender.MMP, or Gender.UNKNOWN)
 */
function addEventPickupPlayer(gender) {
    const nameInput = document.getElementById('eventNewPlayerInput');
    const numberInput = document.getElementById('eventNewPlayerNumberInput');
    if (!nameInput) return;

    const name = nameInput.value.trim();
    if (!name) return;

    const rawNumber = numberInput ? numberInput.value.trim() : '';
    const number = rawNumber ? validateJerseyNumber(rawNumber) : null;
    // If validation was cancelled (returned null when input was provided), don't add
    if (rawNumber && number === null) return;

    const id = 'Pickup-' + generateShortId(name);
    eventRosterPickups.push({ id, name, gender, number });

    renderEventRosterTable();

    // Clear inputs
    nameInput.value = '';
    if (numberInput) numberInput.value = '';
    nameInput.focus();
}

/**
 * Save the event roster to the cloud
 */
/**
 * Build the updated event object from the current editor state (attendance,
 * pickups, and per-event overrides). Overrides are pruned to on-roster players.
 * @returns {object|null}
 */
function buildUpdatedEventFromState() {
    if (!currentEventRosterEvent) return null;

    // Persist only overrides for players still on the roster (drop stale ones).
    const overrides = newIdTable();
    Object.keys(eventRosterOverrides).forEach(id => {
        const ov = eventRosterOverrides[id];
        if (eventRosterPlayerIds.has(id) && ov && (ov.position || ov.defaultLine)) {
            overrides[id] = ov;
        }
    });

    return {
        ...currentEventRosterEvent,
        roster: {
            playerIds: [...eventRosterPlayerIds],
            pickupPlayers: eventRosterPickups,
            overrides
        }
    };
}

/**
 * Persist the current editor state to the cloud WITHOUT navigating away. Also
 * refreshes the in-memory currentEvent (so per-event position/line overrides
 * take effect immediately in a running game's Line tab — getEffective* read
 * currentEvent) and currentEventRosterEvent (so later edits spread fresh data).
 * Throws on failure so callers can surface it.
 */
async function persistEventRoster() {
    const updatedEvent = buildUpdatedEventFromState();
    if (!updatedEvent) return;

    if (currentEvent && currentEvent.id === updatedEvent.id
        && typeof setCurrentEvent === 'function' && typeof deserializeTournamentEvent === 'function') {
        setCurrentEvent(deserializeTournamentEvent(updatedEvent));
    }
    currentEventRosterEvent = updatedEvent;

    await updateEventOnCloud(updatedEvent.id, updatedEvent);
}

async function saveEventRoster() {
    if (!currentEventRosterEvent) return;
    if (eventRosterReturnTo === 'gameScreen') {
        await saveEventRosterFromGame();
        return;
    }
    try {
        await persistEventRoster();
        // Back to a freshly drawn team list, not the one left behind: an
        // event card's buttons close over the event from the last draw, so a
        // New Event Game tapped before the next auto-refresh would seed the
        // game (currentEvent, its snapshot) from the roster just replaced.
        backToTeamList();
    } catch (error) {
        alert('Failed to save roster: ' + error.message);
    }
}

/**
 * Save from a live game (opened by the in-game menu): persist, apply the
 * roster to the game, return to it. A sideline has no reliable signal, so a
 * save the server cannot be reached for is kept on this device —
 * persistEventRoster has already put it in currentEvent, which is what the
 * Line tab reads — and queued (syncEventToCloud) to land when the signal
 * returns; the refetch on game entry leaves a queued edit alone
 * (game/gameScreenSync.js enterGameScreen).
 */
async function saveEventRosterFromGame() {
    try {
        await persistEventRoster();
    } catch (error) {
        log('Event roster save failed; kept on this device and queued', error);
        if (currentEventRosterEvent) syncEventToCloud(currentEventRosterEvent);
        showControllerToast('Roster saved on this device — it reaches the server when you are back online', 'warning', 6000);
    }
    applyEventRosterToLiveGame();
    returnToGameFromRoster();
}

/**
 * Apply the saved event roster to the game this screen was opened from. The
 * Line tab reads currentEvent through getActiveRoster(), so it offers the
 * new roster as soon as the game screen redraws on return; what the game
 * itself carries is updated here: its snapshot grows to list a late arrival
 * (mergeRosterSnapshot — Review and the per-game export list the snapshot),
 * and the planned lines drop anyone taken off the roster (pruneLinesToSquad;
 * the Line tab would otherwise start a point with a player it no longer
 * shows). A point already on the field keeps its line, as it does when a
 * scrimmage squad changes mid-point.
 */
function applyEventRosterToLiveGame() {
    const game = currentGame();
    if (!game || !currentEvent || !currentTeam || game.eventId !== currentEvent.id) return;
    const players = eventSnapshotPlayers(currentTeam, currentEvent);
    const added = mergeRosterSnapshot(game, players);
    const removed = pruneLinesToSquad(game.pendingNextLine, { players });
    if (added.length === 0 && removed.length === 0) return;
    log('📋 Event roster applied to the live game', {
        added: added.map(p => p.name), removedFromPlannedLines: removed,
    });
    // Persists, and syncs the game so the grown snapshot and the pruned
    // lines reach the server and the other coaches in this game.
    saveAllTeamsData();
}

/**
 * Navigate back from event roster without saving
 */
function backFromEventRoster() {
    if (eventRosterReturnTo === 'gameScreen') {
        returnToGameFromRoster();
        return;
    }
    backToTeamList();
}

function backToTeamList() {
    // Rebuild the list like every other "back to teams" path does.
    // late-bound back-edge (teams/teamList lives "above" this module); see
    // ARCHITECTURE.md § ES modules — the window shim at the owner is kept.
    if (typeof window.showSelectTeamScreen === 'function') {
        window.showSelectTeamScreen();
    } else {
        showScreen('selectTeamScreen');
    }
}

/**
 * Open the Export dialog for this event. The scope choices are the screen's
 * scope menu (all games, each phase, each game), starting at the one shown;
 * the players are the attending ones.
 */
function openEventRosterExport() {
    const event = currentEventRosterEvent;
    if (!event) return;
    const games = (cachedEventGames && cachedEventGames.eventId === event.id) ? cachedEventGames.games : [];
    const phases = event.phases || [];
    const scopes = [{
        value: '', label: 'All games',
        breakdown: phases.length ? 'Add a sheet per phase and per game' : 'Add a sheet per game',
    }];
    phases.forEach(p => scopes.push({ value: `phase:${p}`, label: p, group: 'Phases', breakdown: 'Add a sheet per game' }));
    games.forEach(g => scopes.push({ value: `game:${g.id}`, label: formatGameLabel(g), group: 'Games', singleGame: true }));

    const players = attendingEventPlayers();
    const gameFor = (choice) => {
        const { gameId } = valueToFilter(choice.scope);
        return gameId ? games.find(g => g.id === gameId) || null : null;
    };
    openExportDialog({
        subject: event.name,
        scopes,
        scope: filterToValue(eventRosterFilter),
        level: activeStatsLevel(),
        lockedLevel: lockedStatsLevel(),
        funOptions: getFunOptions(),
        players,
        buildWorkbook: async (choice) => {
            const filter = valueToFilter(choice.scope);
            const opts = { players, playerId: choice.playerId, level: choice.level, breakdown: choice.breakdown, fun: choice.fun };
            if (filter.gameId) {
                const game = gameFor(choice);
                return game ? buildGameWorkbook(game, { ...opts, titlePrefix: event.name }) : null;
            }
            return buildEventWorkbook(event, games, filter, opts);
        },
        gameFor,
        gameText: gameLogText,
    });
}

// Event listeners (IIFE matching rosterManagement.js pattern)
(function initializeEventRoster() {
    document.getElementById('eventAddFMPBtn')?.addEventListener('click', () => addEventPickupPlayer(Gender.FMP));
    document.getElementById('eventAddMMPBtn')?.addEventListener('click', () => addEventPickupPlayer(Gender.MMP));
    document.getElementById('saveEventRosterBtn')?.addEventListener('click', saveEventRoster);
    document.getElementById('backFromEventRosterBtn')?.addEventListener('click', backFromEventRoster);
    document.getElementById('exportEventRosterBtn')?.addEventListener('click', openEventRosterExport);

    const nameInput = document.getElementById('eventNewPlayerInput');
    if (nameInput) {
        nameInput.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') addEventPickupPlayer(Gender.UNKNOWN);
        });
    }
})();

// --- ES-module export; consumed only by teams/eventDialogs.js (converted),
// --- so no window.* shim is needed.
export { showEventRosterUI };
