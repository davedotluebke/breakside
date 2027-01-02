/**
 * Team Settings Screen
 * Manages team members, invites, and joining teams
 */
import { currentTeam, saveAllTeamsData, isViewer, canManageCurrentTeam } from '../store/storage.js';
import { roleLabel } from '../store/roles.js';
import { StatsLevel } from '../utils/statsLevel.js';
import { DEFAULT_SQUAD_NAMES, teamSquadNames, normalizeSquadNames } from '../store/scrimmage.js';
import { authFetch, syncTeamToCloud, syncUserTeams, API_BASE_URL } from '../store/sync.js';
import { showScreen } from '../screens/navigation.js';
import { showGameScreen } from '../ui/panelSystem.js';
import { updateTeamRosterDisplay } from './rosterManagement.js';
import { showSelectTeamScreen } from './teamList.js';
import { log } from '../utils/logger.js';
import { encodeQr, qrSvg } from '../utils/qrCode.js';
import { escapeHtml, escapeAttr, safeIconUrl } from '../utils/escapeHtml.js';
import { newIdTable, toIdTable } from '../utils/idTable.js';

// =============================================================================
// State
// =============================================================================

let currentInvite = null;
let pendingJoinInfo = null;

// =============================================================================
// API Helpers
// =============================================================================

// Authenticated requests go through the shared global `authFetch` (auth.js),
// which attaches the bearer token and Content-Type and centralizes any
// retry/refresh behavior. Unauthenticated endpoints (invite info, image proxy)
// use plain `fetch`.

// Local wrapper kept deliberately (this file's documented API-base accessor);
// API_BASE_URL is imported from store/sync.js.
function getApiBaseUrl() {
    return API_BASE_URL;
}

// =============================================================================
// Screen Navigation
// =============================================================================

// Track where we came from so Back returns to the right screen
let _settingsReturnScreen = 'teamRosterScreen';

// Member / invite row icons per role (store/roles.js has the labels).
const ROLE_ICONS = { coach: '🎯', statkeeper: '📊', viewer: '👁️' };

// A member's or an invite's role comes from the server. Only one of the
// known roles picks an icon or a class; anything else shows as a viewer.
function knownRole(role) {
    return Object.prototype.hasOwnProperty.call(ROLE_ICONS, role) ? role : 'viewer';
}
function roleIconFor(role) {
    return ROLE_ICONS[knownRole(role)];
}
function roleClassFor(role) {
    return `role-${knownRole(role)}`;
}

function showTeamSettingsScreen(returnScreen) {
    if (!currentTeam) {
        alert('No team selected');
        return;
    }

    // Guard against being passed an Event object when used as an event handler directly
    _settingsReturnScreen = (typeof returnScreen === 'string') ? returnScreen : 'teamRosterScreen';

    // Update team name
    const teamNameElement = document.getElementById('settingsTeamName');
    if (teamNameElement) {
        teamNameElement.textContent = currentTeam.name;
    }

    // Load team identity fields
    loadTeamIdentity();

    // Load set-tracking fields
    loadTeamSets();

    // Viewer stats restriction
    loadViewerStatsSetting();

    // Coach-only sections (invites, email lists). The server refuses these
    // to a viewer or a stat keeper anyway; hiding them says so up front
    // instead of showing "Failed to load" and dead buttons.
    const manages = canManageCurrentTeam();
    document.querySelectorAll('#teamSettingsScreen [data-coach-only]').forEach(el => {
        el.style.display = manages ? '' : 'none';
    });
    // Scrimmage squad names
    loadSquadNames();

    // Load data
    loadTeamMembers();
    if (manages) loadTeamInvites();

    showScreen('teamSettingsScreen');
}

// Sub-screens of Team Settings (Email Lists) re-show it on Back without
// losing where Settings itself should return to.
function getTeamSettingsReturnScreen() {
    return _settingsReturnScreen;
}

function initializeTeamSettings() {
    // Team Settings button
    const teamSettingsBtn = document.getElementById('teamSettingsBtn');
    if (teamSettingsBtn) {
        teamSettingsBtn.addEventListener('click', showTeamSettingsScreen);
    }
    
    // Back button
    const backFromSettingsBtn = document.getElementById('backFromSettingsBtn');
    if (backFromSettingsBtn) {
        backFromSettingsBtn.addEventListener('click', () => {
            if (_settingsReturnScreen === 'gameScreen') {
                if (typeof showGameScreen === 'function') {
                    // A return, not a launch: back to the tab the game was left on.
                    showGameScreen({ launch: false });
                }
            } else if (_settingsReturnScreen === 'selectTeamScreen') {
                if (typeof showSelectTeamScreen === 'function') {
                    showSelectTeamScreen();
                } else {
                    showScreen('selectTeamScreen');
                }
            } else {
                // Re-populate roster before showing (content may be stale)
                if (_settingsReturnScreen === 'teamRosterScreen' && typeof updateTeamRosterDisplay === 'function') {
                    updateTeamRosterDisplay();
                }
                showScreen(_settingsReturnScreen);
            }
        });
    }
    
    // Invite buttons
    const createCoachInviteBtn = document.getElementById('createCoachInviteBtn');
    if (createCoachInviteBtn) {
        createCoachInviteBtn.addEventListener('click', () => createInvite('coach'));
    }
    
    const createStatKeeperInviteBtn = document.getElementById('createStatKeeperInviteBtn');
    if (createStatKeeperInviteBtn) {
        createStatKeeperInviteBtn.addEventListener('click', () => createInvite('statkeeper'));
    }

    const createViewerInviteBtn = document.getElementById('createViewerInviteBtn');
    if (createViewerInviteBtn) {
        createViewerInviteBtn.addEventListener('click', () => createInvite('viewer'));
    }
    
    // Invite modal buttons
    const closeInviteModalBtn = document.getElementById('closeInviteModalBtn');
    if (closeInviteModalBtn) {
        closeInviteModalBtn.addEventListener('click', hideInviteModal);
    }
    
    const copyCodeBtn = document.getElementById('copyCodeBtn');
    if (copyCodeBtn) {
        copyCodeBtn.addEventListener('click', copyInviteCode);
    }
    
    const copyLinkBtn = document.getElementById('copyLinkBtn');
    if (copyLinkBtn) {
        copyLinkBtn.addEventListener('click', copyInviteLink);
    }
    
    // Join team buttons
    const joinTeamBtn = document.getElementById('joinTeamBtn');
    if (joinTeamBtn) {
        joinTeamBtn.addEventListener('click', handleJoinCodeEntry);
    }
    
    const joinCodeInput = document.getElementById('joinCodeInput');
    if (joinCodeInput) {
        // Auto-uppercase and submit on enter
        joinCodeInput.addEventListener('input', (e) => {
            e.target.value = e.target.value.toUpperCase();
        });
        joinCodeInput.addEventListener('keypress', (e) => {
            if (e.key === 'Enter') {
                handleJoinCodeEntry();
            }
        });
    }
    
    // Join modal buttons
    const cancelJoinBtn = document.getElementById('cancelJoinBtn');
    if (cancelJoinBtn) {
        cancelJoinBtn.addEventListener('click', hideJoinModal);
    }
    
    const confirmJoinBtn = document.getElementById('confirmJoinBtn');
    if (confirmJoinBtn) {
        confirmJoinBtn.addEventListener('click', confirmJoinTeam);
    }
    
    // Close modals on backdrop click
    const inviteModal = document.getElementById('inviteCreatedModal');
    if (inviteModal) {
        inviteModal.addEventListener('click', (e) => {
            if (e.target === inviteModal) hideInviteModal();
        });
    }
    
    const joinModal = document.getElementById('joinTeamModal');
    if (joinModal) {
        joinModal.addEventListener('click', (e) => {
            if (e.target === joinModal) hideJoinModal();
        });
    }
    
    // Initialize team identity handlers
    initializeTeamIdentityHandlers();
}

// =============================================================================
// Load Team Members
// =============================================================================

async function loadTeamMembers() {
    const membersList = document.getElementById('membersList');
    const memberCount = document.getElementById('memberCount');
    
    if (!membersList) return;
    
    // Check if authenticated (distinguish "signed out" from "offline/degraded")
    const auth = window.breakside?.auth;
    if (!auth?.isAuthenticated?.()) {
        membersList.innerHTML = (auth?.canActOffline?.() ?? !navigator.onLine)
            ? '<p class="info-message">You\'re offline. Members will load when you\'re back online.</p>'
            : '<p class="info-message">Sign in to view team members</p>';
        if (memberCount) memberCount.textContent = '0';
        return;
    }
    
    if (!currentTeam?.id) {
        membersList.innerHTML = '<p class="error-message">No team selected</p>';
        if (memberCount) memberCount.textContent = '0';
        return;
    }
    
    membersList.innerHTML = '<p class="loading-message">Loading members...</p>';
    
    try {
        const response = await authFetch(`${getApiBaseUrl()}/api/teams/${currentTeam.id}/members`);

        if (response.status === 403) {
            membersList.innerHTML = '<p class="info-message">You don\'t have access to view members</p>';
            if (memberCount) memberCount.textContent = '?';
            return;
        }
        
        if (!response.ok) {
            throw new Error('Failed to load members');
        }
        
        const data = await response.json();
        const members = data.members || [];
        
        if (memberCount) {
            memberCount.textContent = members.length.toString();
        }
        
        if (members.length === 0) {
            membersList.innerHTML = '<p class="info-message">No members yet</p>';
            return;
        }
        
        membersList.innerHTML = members.map(member => renderMemberItem(member)).join('');
        
        // Add remove button handlers
        membersList.querySelectorAll('.remove-member-btn').forEach(btn => {
            btn.addEventListener('click', () => {
                const userId = btn.dataset.userId;
                const name = btn.dataset.name;
                removeMember(userId, name);
            });
        });
        
    } catch (error) {
        console.error('Error loading members:', error);
        membersList.innerHTML = '<p class="error-message">Failed to load members</p>';
    }
}

function renderMemberItem(member) {
    const displayName = member.displayName || member.email?.split('@')[0] || 'Unknown';
    const roleIcon = roleIconFor(member.role);
    const roleClass = roleClassFor(member.role);
    
    // Get current user ID to prevent self-removal UI issues
    const currentUserId = window.breakside?.auth?.getCurrentUser?.()?.id;
    const isSelf = member.userId === currentUserId;
    
    return `
        <div class="member-item">
            <div class="member-info">
                <span class="member-icon">${roleIcon}</span>
                <div class="member-details">
                    <span class="member-name">${escapeHtml(displayName)}${isSelf ? ' (you)' : ''}</span>
                    <span class="member-email">${escapeHtml(member.email || '')}</span>
                </div>
                <span class="member-role ${roleClass}">${escapeHtml(roleLabel(member.role))}</span>
            </div>
            <button class="remove-member-btn icon-button"
                    data-user-id="${escapeAttr(member.userId || '')}"
                    data-name="${escapeAttr(displayName)}"
                    title="Remove member">
                <i class="fas fa-times"></i>
            </button>
        </div>
    `;
}

async function removeMember(userId, name) {
    if (!confirm(`Remove ${name} from the team? They will lose access to all team data.`)) {
        return;
    }
    
    try {
        const response = await authFetch(`${getApiBaseUrl()}/api/teams/${currentTeam.id}/members/${userId}`, {
            method: 'DELETE'
        });

        if (response.status === 400) {
            const data = await response.json();
            alert(data.detail || 'Cannot remove this member');
            return;
        }
        
        if (!response.ok) {
            throw new Error('Failed to remove member');
        }
        
        // Reload members list
        loadTeamMembers();
        
    } catch (error) {
        console.error('Error removing member:', error);
        alert('Failed to remove member: ' + error.message);
    }
}

// =============================================================================
// Load Team Invites
// =============================================================================

async function loadTeamInvites() {
    const invitesList = document.getElementById('invitesList');
    
    if (!invitesList) return;
    
    // Check if authenticated (distinguish "signed out" from "offline/degraded")
    const auth = window.breakside?.auth;
    if (!auth?.isAuthenticated?.()) {
        invitesList.innerHTML = (auth?.canActOffline?.() ?? !navigator.onLine)
            ? '<p class="info-message">You\'re offline. Invites will load when you\'re back online.</p>'
            : '<p class="info-message">Sign in to view invites</p>';
        return;
    }
    
    if (!currentTeam?.id) {
        invitesList.innerHTML = '<p class="error-message">No team selected</p>';
        return;
    }
    
    invitesList.innerHTML = '<p class="loading-message">Loading invites...</p>';
    
    try {
        const response = await authFetch(`${getApiBaseUrl()}/api/teams/${currentTeam.id}/invites`);

        if (response.status === 403) {
            invitesList.innerHTML = '<p class="info-message">You don\'t have access to manage invites</p>';
            return;
        }
        
        if (!response.ok) {
            throw new Error('Failed to load invites');
        }
        
        const data = await response.json();
        const invites = (data.invites || []).filter(inv => inv.isValid);
        
        if (invites.length === 0) {
            invitesList.innerHTML = '<p class="info-message">No active invites</p>';
            return;
        }
        
        invitesList.innerHTML = invites.map(invite => renderInviteItem(invite)).join('');
        
        // Add revoke button handlers
        invitesList.querySelectorAll('.revoke-invite-btn').forEach(btn => {
            btn.addEventListener('click', () => {
                const inviteId = btn.dataset.inviteId;
                revokeInvite(inviteId);
            });
        });
        
        // Add copy code handlers
        invitesList.querySelectorAll('.copy-invite-code-btn').forEach(btn => {
            btn.addEventListener('click', () => {
                const code = btn.dataset.code;
                copyToClipboard(code);
                btn.innerHTML = '<i class="fas fa-check"></i>';
                setTimeout(() => {
                    btn.innerHTML = '<i class="fas fa-copy"></i>';
                }, 1500);
            });
        });
        
    } catch (error) {
        console.error('Error loading invites:', error);
        invitesList.innerHTML = '<p class="error-message">Failed to load invites</p>';
    }
}

function renderInviteItem(invite) {
    const roleIcon = roleIconFor(invite.role);
    const roleClass = roleClassFor(invite.role);
    const expiresDate = invite.expiresAt ? formatDate(invite.expiresAt) : 'Never';
    
    return `
        <div class="invite-item">
            <div class="invite-info">
                <span class="invite-role-icon">${roleIcon}</span>
                <div class="invite-details">
                    <span class="invite-code">${escapeHtml(invite.code || '')}</span>
                    <span class="invite-meta">${escapeHtml(roleLabel(invite.role))} • expires ${escapeHtml(expiresDate)}</span>
                </div>
            </div>
            <div class="invite-actions">
                <button class="copy-invite-code-btn icon-button"
                        data-code="${escapeAttr(invite.code || '')}"
                        title="Copy code">
                    <i class="fas fa-copy"></i>
                </button>
                <button class="revoke-invite-btn icon-button"
                        data-invite-id="${escapeAttr(invite.id || '')}"
                        title="Revoke invite">
                    <i class="fas fa-times"></i>
                </button>
            </div>
        </div>
    `;
}

async function revokeInvite(inviteId) {
    if (!confirm('Revoke this invite? It will no longer be usable.')) {
        return;
    }
    
    try {
        const response = await authFetch(`${getApiBaseUrl()}/api/invites/${inviteId}`, {
            method: 'DELETE'
        });

        if (!response.ok) {
            throw new Error('Failed to revoke invite');
        }
        
        // Reload invites list
        loadTeamInvites();
        
    } catch (error) {
        console.error('Error revoking invite:', error);
        alert('Failed to revoke invite: ' + error.message);
    }
}

// =============================================================================
// Create Invite
// =============================================================================

async function createInvite(role) {
    // Minting an invite code requires a live server round-trip, so this can't
    // happen offline — but tell an offline user that rather than "sign in".
    const auth = window.breakside?.auth;
    if (!auth?.isAuthenticated?.()) {
        alert((auth?.canActOffline?.() ?? !navigator.onLine)
            ? 'You\'re offline. Reconnect to create invites.'
            : 'Please sign in to create invites');
        return;
    }
    
    if (!currentTeam?.id) {
        alert('No team selected');
        return;
    }
    
    try {
        const response = await authFetch(`${getApiBaseUrl()}/api/teams/${currentTeam.id}/invites`, {
            method: 'POST',
            body: JSON.stringify({ role })
        });
        
        if (!response.ok) {
            const data = await response.json();
            throw new Error(data.detail || 'Failed to create invite');
        }
        
        const data = await response.json();
        currentInvite = data;
        
        showInviteModal(data, role);
        
        // Reload invites list
        loadTeamInvites();
        
    } catch (error) {
        console.error('Error creating invite:', error);
        alert('Failed to create invite: ' + error.message);
    }
}

function showInviteModal(data, role) {
    const modal = document.getElementById('inviteCreatedModal');
    const roleText = document.getElementById('inviteRoleText');
    const codeText = document.getElementById('inviteCodeText');
    const linkInput = document.getElementById('inviteLinkText');
    const expiryText = document.getElementById('inviteExpiry');
    
    if (!modal) return;
    
    if (roleText) {
        roleText.textContent = `Share this code with your new ${roleLabel(role).toLowerCase()}:`;
    }
    
    if (codeText) {
        codeText.textContent = data.code;
    }
    
    const inviteUrl = data.url || `https://www.breakside.pro/join/${data.code}`;
    if (linkInput) {
        linkInput.value = inviteUrl;
    }

    // The same link as a QR code, so the new coach can scan it off this
    // screen instead of typing a code or waiting for a message.
    const qrBox = document.getElementById('inviteQrCode');
    if (qrBox) {
        try {
            qrBox.innerHTML = `${qrSvg(encodeQr(inviteUrl), { label: `QR code for ${inviteUrl}` })}` +
                '<span class="invite-qr-caption">Or scan this with the phone that\'s joining</span>';
            qrBox.hidden = false;
        } catch (err) {
            console.warn('Invite QR render failed:', err);
            qrBox.innerHTML = '';
            qrBox.hidden = true;
        }
    }
    
    if (expiryText && data.invite?.expiresAt) {
        expiryText.textContent = `Expires: ${formatDate(data.invite.expiresAt)}`;
    }
    
    modal.style.display = 'flex';
}

function hideInviteModal() {
    const modal = document.getElementById('inviteCreatedModal');
    if (modal) {
        modal.style.display = 'none';
    }
    currentInvite = null;
}

function copyInviteCode() {
    const codeText = document.getElementById('inviteCodeText');
    if (codeText) {
        copyToClipboard(codeText.textContent);
        showCopyFeedback('copyCodeBtn');
    }
}

function copyInviteLink() {
    const linkInput = document.getElementById('inviteLinkText');
    if (linkInput) {
        copyToClipboard(linkInput.value);
        showCopyFeedback('copyLinkBtn');
    }
}

function showCopyFeedback(btnId) {
    const btn = document.getElementById(btnId);
    if (btn) {
        const originalHtml = btn.innerHTML;
        btn.innerHTML = '<i class="fas fa-check"></i>';
        setTimeout(() => {
            btn.innerHTML = originalHtml;
        }, 1500);
    }
}

// =============================================================================
// Join Team
// =============================================================================

async function handleJoinCodeEntry() {
    const input = document.getElementById('joinCodeInput');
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
        // Fetch invite info first. Deliberately a raw anonymous fetch, not
        // authFetch: with a bearer attached the server answers 409 for
        // already-members at info time (routers/invites.py), which this flow
        // handles at redeem time instead (confirmJoinTeam below).
        const response = await fetch(`${getApiBaseUrl()}/api/invites/${code}/info`);
        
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
        pendingJoinInfo = { code, ...info };
        
        showJoinModal(info);
        
    } catch (error) {
        console.error('Error checking invite:', error);
        alert('Failed to check invite: ' + error.message);
    }
}

function showJoinModal(info) {
    const modal = document.getElementById('joinTeamModal');
    const teamNameEl = document.getElementById('joinTeamName');
    const roleEl = document.getElementById('joinTeamRole');
    const inviterEl = document.getElementById('joinTeamInviter');
    
    if (!modal) return;
    
    if (teamNameEl) teamNameEl.textContent = info.teamName;
    if (roleEl) roleEl.textContent = roleLabel(info.role);
    if (inviterEl) inviterEl.textContent = info.invitedBy || 'A coach';
    
    modal.style.display = 'flex';
}

function hideJoinModal() {
    const modal = document.getElementById('joinTeamModal');
    if (modal) {
        modal.style.display = 'none';
    }
    pendingJoinInfo = null;
}

async function confirmJoinTeam() {
    if (!pendingJoinInfo?.code) {
        hideJoinModal();
        return;
    }
    
    const confirmBtn = document.getElementById('confirmJoinBtn');
    if (confirmBtn) {
        confirmBtn.disabled = true;
        confirmBtn.textContent = 'Joining...';
    }
    
    try {
        const response = await authFetch(`${getApiBaseUrl()}/api/invites/${pendingJoinInfo.code}/redeem`, {
            method: 'POST'
        });

        if (response.status === 409) {
            alert("You're already on this team!");
            hideJoinModal();
            return;
        }
        
        if (!response.ok) {
            const data = await response.json();
            throw new Error(data.detail || 'Failed to join team');
        }
        
        const result = await response.json();
        
        hideJoinModal();
        
        // Clear the input
        const input = document.getElementById('joinCodeInput');
        if (input) input.value = '';
        
        alert(`You've joined ${result.team?.name || 'the team'} as a ${roleLabel(result.membership?.role)}!`);
        
        // Trigger a sync to pull the new team
        if (typeof syncUserTeams === 'function') {
            await syncUserTeams();
        }
        
        // Refresh the team list or go back
        if (typeof showSelectTeamScreen === 'function') {
            showSelectTeamScreen();
        }
        
    } catch (error) {
        console.error('Error joining team:', error);
        alert('Failed to join team: ' + error.message);
    } finally {
        if (confirmBtn) {
            confirmBtn.disabled = false;
            confirmBtn.textContent = 'Join Team';
        }
    }
}

// =============================================================================
// Team Identity Management
// =============================================================================

const ICON_CACHE_KEY = 'breakside_team_icons';
const MAX_ICON_SIZE = 128;            // Maximum dimension for cached icons
const MAX_CACHED_ICONS = 50;          // Cap on icon-cache entries (evict oldest)
const MAX_ICON_BYTES = 256 * 1024;    // Per-image byte cap (~256KB decoded)

/**
 * Approximate decoded byte size of a data URL (from its base64 payload).
 */
function dataUrlByteSize(dataUrl) {
    if (typeof dataUrl !== 'string') return 0;
    const comma = dataUrl.indexOf(',');
    const b64 = comma >= 0 ? dataUrl.slice(comma + 1) : dataUrl;
    const padding = b64.endsWith('==') ? 2 : b64.endsWith('=') ? 1 : 0;
    return Math.max(0, Math.floor(b64.length * 3 / 4) - padding);
}

/**
 * The icon cache as stored: one entry per team id. A table without a
 * prototype (utils/idTable.js), because a team id is whatever the server
 * says it is.
 */
function readIconCache() {
    try {
        return toIdTable(JSON.parse(localStorage.getItem(ICON_CACHE_KEY) || '{}'));
    } catch (e) {
        return newIdTable();
    }
}

/**
 * Persist the icon cache. Returns true on success, false if the write failed
 * (e.g. localStorage quota exceeded) — callers decide how to surface that.
 */
function persistIconCache(cache) {
    try {
        localStorage.setItem(ICON_CACHE_KEY, JSON.stringify(cache));
        return true;
    } catch (e) {
        return false;
    }
}

/**
 * Trim the cache down to at most `maxEntries`, evicting the oldest entries
 * first (by `cachedAt`; entries without a timestamp count as oldest). Never
 * evicts `protectTeamId`. Mutates `cache` in place.
 */
function evictOldestIcons(cache, maxEntries, protectTeamId) {
    const ids = Object.keys(cache);
    if (ids.length <= maxEntries) return;
    const candidates = ids
        .filter(id => id !== protectTeamId)
        .sort((a, b) => (cache[a]?.cachedAt || 0) - (cache[b]?.cachedAt || 0));
    let toRemove = ids.length - maxEntries;
    for (const id of candidates) {
        if (toRemove <= 0) break;
        delete cache[id];
        toRemove--;
    }
}

/**
 * Load team identity fields into the form
 */
/**
 * Populate the Set Tracking section from the current team.
 */
function loadTeamSets() {
    const toggle = document.getElementById('setsEnabledToggle');
    const container = document.getElementById('setsListsContainer');
    const defensiveInput = document.getElementById('defensiveSetsInput');
    const offensiveInput = document.getElementById('offensiveSetsInput');
    if (!toggle || !currentTeam) return;

    toggle.checked = !!currentTeam.setsEnabled;
    if (container) container.style.display = toggle.checked ? '' : 'none';
    if (defensiveInput) defensiveInput.value = (currentTeam.sets?.defensive || []).join(', ');
    if (offensiveInput) offensiveInput.value = (currentTeam.sets?.offensive || []).join(', ');
}

/**
 * Parse a comma-separated set-label list: trim, drop empties, dedupe
 * (case-insensitive, first spelling wins), cap label length.
 */
function parseSetList(raw) {
    const seen = new Set();
    const labels = [];
    for (const part of String(raw || '').split(',')) {
        const label = part.trim().slice(0, 20);
        if (!label) continue;
        const key = label.toLowerCase();
        if (seen.has(key)) continue;
        seen.add(key);
        labels.push(label);
    }
    return labels;
}

/**
 * Save Set Tracking settings (opt-in toggle + label lists) and sync.
 */
function saveTeamSets() {
    const toggle = document.getElementById('setsEnabledToggle');
    const defensiveInput = document.getElementById('defensiveSetsInput');
    const offensiveInput = document.getElementById('offensiveSetsInput');
    const saveBtn = document.getElementById('saveSetsBtn');
    if (!currentTeam || !toggle) return;

    currentTeam.setsEnabled = toggle.checked;
    currentTeam.sets = {
        defensive: parseSetList(defensiveInput?.value),
        offensive: parseSetList(offensiveInput?.value),
    };
    // Normalize the inputs to what was actually saved
    if (defensiveInput) defensiveInput.value = currentTeam.sets.defensive.join(', ');
    if (offensiveInput) offensiveInput.value = currentTeam.sets.offensive.join(', ');

    currentTeam.updatedAt = new Date().toISOString();
    if (typeof saveAllTeamsData === 'function') saveAllTeamsData();
    if (typeof syncTeamToCloud === 'function' && currentTeam.id) {
        syncTeamToCloud(currentTeam, { fields: ['setsEnabled', 'sets'] });
    }

    if (saveBtn) {
        const originalHtml = saveBtn.innerHTML;
        saveBtn.innerHTML = '<i class="fas fa-check"></i> Saved!';
        saveBtn.disabled = true;
        setTimeout(() => {
            saveBtn.innerHTML = originalHtml;
            saveBtn.disabled = false;
        }, 1500);
    }
}

/**
 * Viewer Stats: whether the team holds its viewers and share-link guests to
 * Fun stats (Team.viewerStatsLevel; utils/statsAudience.js). Saved on change.
 * Only a coach may change it (the server's team PUT is coach-only).
 */
function loadViewerStatsSetting() {
    const toggle = document.getElementById('viewerFunStatsToggle');
    if (!toggle || !currentTeam) return;
    toggle.checked = currentTeam.viewerStatsLevel === StatsLevel.FUN;
    toggle.disabled = isViewer();
}

function saveViewerStatsSetting() {
    const toggle = document.getElementById('viewerFunStatsToggle');
    if (!toggle || !currentTeam || isViewer()) return;
    currentTeam.viewerStatsLevel = toggle.checked ? StatsLevel.FUN : null;
    currentTeam.updatedAt = new Date().toISOString();
    if (typeof saveAllTeamsData === 'function') saveAllTeamsData();
    if (typeof syncTeamToCloud === 'function' && currentTeam.id) {
        syncTeamToCloud(currentTeam, { fields: ['viewerStatsLevel'] });
    }
}

/**
 * Scrimmage squad names (Team.squadNames; store/scrimmage.js teamSquadNames):
 * what New Scrimmage starts from and what squad narration listens for.
 * Shown as stored, defaults as placeholders.
 */
function loadSquadNames() {
    const xInput = document.getElementById('squadNameXInput');
    const yInput = document.getElementById('squadNameYInput');
    if (!xInput || !yInput || !currentTeam) return;
    const names = currentTeam.squadNames || {};
    xInput.value = names.X || '';
    yInput.value = names.Y || '';
    xInput.placeholder = DEFAULT_SQUAD_NAMES.X;
    yInput.placeholder = DEFAULT_SQUAD_NAMES.Y;
    // A team setting: coaches only (the server refuses a stat keeper's
    // team write, as it does a viewer's).
    const readOnly = !canManageCurrentTeam();
    xInput.disabled = yInput.disabled = readOnly;
    const saveBtn = document.getElementById('saveSquadNamesBtn');
    if (saveBtn) saveBtn.disabled = readOnly;
}

function saveSquadNames() {
    const xInput = document.getElementById('squadNameXInput');
    const yInput = document.getElementById('squadNameYInput');
    const saveBtn = document.getElementById('saveSquadNamesBtn');
    if (!xInput || !yInput || !currentTeam || !canManageCurrentTeam()) return;

    const typed = { X: xInput.value, Y: yInput.value };
    const names = normalizeSquadNames(typed);
    const isDefault = names.X === DEFAULT_SQUAD_NAMES.X && names.Y === DEFAULT_SQUAD_NAMES.Y;
    // Blank both to go back to the defaults; stored as null, as legacy teams are.
    currentTeam.squadNames = isDefault && !typed.X.trim() && !typed.Y.trim() ? null : names;
    // Show what was actually saved (trimmed, de-duplicated).
    xInput.value = currentTeam.squadNames ? names.X : '';
    yInput.value = currentTeam.squadNames ? names.Y : '';

    currentTeam.updatedAt = new Date().toISOString();
    if (typeof saveAllTeamsData === 'function') saveAllTeamsData();
    if (typeof syncTeamToCloud === 'function' && currentTeam.id) {
        syncTeamToCloud(currentTeam, { fields: ['squadNames'] });
    }
    log(`🥏 Squad names saved: ${teamSquadNames(currentTeam).X} vs ${teamSquadNames(currentTeam).Y}`);

    if (saveBtn) {
        const originalHtml = saveBtn.innerHTML;
        saveBtn.innerHTML = '<i class="fas fa-check"></i> Saved!';
        saveBtn.disabled = true;
        setTimeout(() => {
            saveBtn.innerHTML = originalHtml;
            saveBtn.disabled = false;
        }, 1500);
    }
}

/**
 * Icons that were loaded or removed here and not saved yet: team id → data
 * URL, null for "removed". They are on their team as well, but a refresh can
 * put the stored one back there before Save is pressed.
 */
const unsavedIcons = new Map();

function loadTeamIdentity() {
    // One from an earlier visit is shown again, and still to be saved, unless
    // the team has the stored one back.
    if (unsavedIcons.get(currentTeam.id) !== currentTeam.iconUrl) unsavedIcons.delete(currentTeam.id);

    const symbolInput = document.getElementById('teamSymbolInput');
    const iconUrlInput = document.getElementById('teamIconUrlInput');
    const iconPreviewContainer = document.getElementById('iconPreviewContainer');
    const iconPreview = document.getElementById('iconPreview');
    const iconStatus = document.getElementById('iconStatus');
    
    if (symbolInput) {
        symbolInput.value = currentTeam.teamSymbol || '';
    }
    
    if (iconUrlInput) {
        // Show the original URL, not the cached data URL
        const originalUrl = getOriginalIconUrl(currentTeam.id);
        iconUrlInput.value = originalUrl || '';
    }
    
    // Show icon preview if we have a cached icon
    const storedIcon = safeIconUrl(currentTeam.iconUrl);
    if (storedIcon && iconPreviewContainer && iconPreview) {
        iconPreview.src = storedIcon;
        iconPreviewContainer.style.display = 'flex';
        if (iconStatus) {
            iconStatus.textContent = 'Icon cached locally';
            iconStatus.className = 'icon-status success';
        }
    } else if (iconPreviewContainer) {
        iconPreviewContainer.style.display = 'none';
        if (iconStatus) {
            iconStatus.textContent = '';
            iconStatus.className = 'icon-status';
        }
    }
}

/**
 * Get the original URL for a cached icon
 */
function getOriginalIconUrl(teamId) {
    return readIconCache()[teamId]?.originalUrl || null;
}

/**
 * Save the original URL when caching an icon
 */
function saveOriginalIconUrl(teamId, url) {
    const cache = readIconCache();
    if (!cache[teamId] || typeof cache[teamId] !== 'object') cache[teamId] = {};
    cache[teamId].originalUrl = url;
    cache[teamId].cachedAt = Date.now();

    // Keep the cache bounded, evicting the oldest entries first.
    evictOldestIcons(cache, MAX_CACHED_ICONS, teamId);

    if (persistIconCache(cache)) return true;

    // Write failed (most likely quota). Evict aggressively and retry once.
    evictOldestIcons(cache, Math.floor(MAX_CACHED_ICONS / 2), teamId);
    if (persistIconCache(cache)) return true;

    // Still failing — surface it rather than swallowing the quota error.
    console.error('Team icon cache: localStorage quota exceeded; icon URL not saved for', teamId);
    return false;
}

/**
 * Fetch, resize, and cache team icon from URL
 * Uses server-side proxy to bypass CORS restrictions
 */
async function fetchAndCacheIcon() {
    const urlInput = document.getElementById('teamIconUrlInput');
    const fetchBtn = document.getElementById('fetchIconBtn');
    const iconStatus = document.getElementById('iconStatus');
    const iconPreviewContainer = document.getElementById('iconPreviewContainer');
    const iconPreview = document.getElementById('iconPreview');
    
    if (!urlInput || !urlInput.value.trim()) {
        if (iconStatus) {
            iconStatus.textContent = 'Please enter a URL';
            iconStatus.className = 'icon-status error';
        }
        return;
    }
    
    const url = urlInput.value.trim();
    const teamId = currentTeam.id;
    
    // Validate URL format
    try {
        new URL(url);
    } catch (e) {
        if (iconStatus) {
            iconStatus.textContent = 'Invalid URL format';
            iconStatus.className = 'icon-status error';
        }
        return;
    }
    
    // Update UI for loading state
    if (fetchBtn) {
        fetchBtn.disabled = true;
        fetchBtn.innerHTML = '<i class="fas fa-spinner fa-spin"></i>';
    }
    if (iconStatus) {
        iconStatus.textContent = 'Fetching image via server...';
        iconStatus.className = 'icon-status';
    }
    
    try {
        // Use server-side proxy to fetch and resize image. Must go through
        // authFetch: the endpoint requires auth (see routers/misc.py), and a
        // raw fetch here sent no bearer at all — G4 unified it.
        const response = await authFetch(`${getApiBaseUrl()}/api/proxy-image`, {
            method: 'POST',
            body: JSON.stringify({ url })
        });
        
        if (!response.ok) {
            const errorData = await response.json().catch(() => ({}));
            throw new Error(errorData.detail || `Server error: ${response.status}`);
        }
        
        const data = await response.json();
        // The coach may have gone on to another team while it loaded.
        if (currentTeam?.id !== teamId) return;

        // The server hands the picture back inline; that is the only form an
        // icon is kept or drawn in (utils/escapeHtml.js safeIconUrl).
        const dataUrl = safeIconUrl(data.dataUrl);
        if (dataUrl) {
            // Enforce a per-image byte cap so one oversized icon can't blow the
            // localStorage quota for the whole teams blob.
            const bytes = dataUrlByteSize(dataUrl);
            if (bytes > MAX_ICON_BYTES) {
                throw new Error(`Image too large to cache (${Math.round(bytes / 1024)}KB; max ${Math.round(MAX_ICON_BYTES / 1024)}KB)`);
            }

            // Save to team and update preview
            currentTeam.iconUrl = dataUrl;
            unsavedIcons.set(currentTeam.id, dataUrl);
            const saved = saveOriginalIconUrl(currentTeam.id, url);

            if (iconPreview) {
                iconPreview.src = dataUrl;
            }
            if (iconPreviewContainer) {
                iconPreviewContainer.style.display = 'flex';
            }
            if (iconStatus) {
                iconStatus.textContent = saved
                    ? 'Icon loaded and cached!'
                    : 'Icon loaded (cache full — original URL not saved)';
                iconStatus.className = saved ? 'icon-status success' : 'icon-status';
            }
        } else {
            throw new Error('No image data returned');
        }
    } catch (error) {
        console.error('Error fetching icon:', error);
        if (iconStatus) {
            iconStatus.textContent = error.message || 'Failed to load image';
            iconStatus.className = 'icon-status error';
        }
    } finally {
        if (fetchBtn) {
            fetchBtn.disabled = false;
            fetchBtn.innerHTML = '<i class="fas fa-download"></i>';
        }
    }
}

/**
 * Clear the team icon
 */
function clearTeamIcon() {
    const iconPreviewContainer = document.getElementById('iconPreviewContainer');
    const iconUrlInput = document.getElementById('teamIconUrlInput');
    const iconStatus = document.getElementById('iconStatus');
    
    currentTeam.iconUrl = null;
    unsavedIcons.set(currentTeam.id, null);
    
    // Clear the cached original URL
    const cache = readIconCache();
    if (cache[currentTeam.id]) {
        delete cache[currentTeam.id];
        persistIconCache(cache);
    }
    
    if (iconPreviewContainer) {
        iconPreviewContainer.style.display = 'none';
    }
    if (iconUrlInput) {
        iconUrlInput.value = '';
    }
    if (iconStatus) {
        iconStatus.textContent = 'Icon removed';
        iconStatus.className = 'icon-status';
    }
}

/**
 * Save team identity (symbol and icon)
 */
function saveTeamIdentity() {
    const symbolInput = document.getElementById('teamSymbolInput');
    const saveBtn = document.getElementById('saveIdentityBtn');
    
    if (!currentTeam) {
        alert('No team selected');
        return;
    }
    
    // Update symbol (uppercase, max 4 chars)
    if (symbolInput) {
        const symbol = symbolInput.value.trim().toUpperCase().substring(0, 4);
        currentTeam.teamSymbol = symbol || null;
        symbolInput.value = symbol;
    }
    
    if (unsavedIcons.has(currentTeam.id)) {
        currentTeam.iconUrl = unsavedIcons.get(currentTeam.id);
        unsavedIcons.delete(currentTeam.id);
    }
    currentTeam.updatedAt = new Date().toISOString();
    
    // Save to local storage
    if (typeof saveAllTeamsData === 'function') {
        saveAllTeamsData();
    }
    
    // Sync team to cloud (includes teamSymbol and iconUrl)
    if (typeof syncTeamToCloud === 'function' && currentTeam.id) {
        log('🔄 Syncing team identity to cloud:', {
            id: currentTeam.id,
            teamSymbol: currentTeam.teamSymbol,
            iconUrl: typeof currentTeam.iconUrl === 'string' && currentTeam.iconUrl
                ? `${currentTeam.iconUrl.substring(0, 50)}...` : null
        });
        syncTeamToCloud(currentTeam, { fields: ['teamSymbol', 'iconUrl'] });
    } else {
        console.warn('⚠️ Cannot sync team: syncTeamToCloud=', typeof syncTeamToCloud, 'teamId=', currentTeam?.id);
    }
    
    // Update header if visible
    // late-bound back-edge (game/gameScreenPanels lives "above" this layer);
    // see ARCHITECTURE.md § ES modules — the window shim at the owner is kept.
    if (typeof window.updateHeaderTeamIdentities === 'function') {
        window.updateHeaderTeamIdentities();
    }
    
    // Visual feedback
    if (saveBtn) {
        const originalHtml = saveBtn.innerHTML;
        saveBtn.innerHTML = '<i class="fas fa-check"></i> Saved!';
        saveBtn.disabled = true;
        setTimeout(() => {
            saveBtn.innerHTML = originalHtml;
            saveBtn.disabled = false;
        }, 1500);
    }
}

/**
 * Initialize team identity event handlers
 */
function initializeTeamIdentityHandlers() {
    const fetchIconBtn = document.getElementById('fetchIconBtn');
    if (fetchIconBtn) {
        fetchIconBtn.addEventListener('click', fetchAndCacheIcon);
    }
    
    const clearIconBtn = document.getElementById('clearIconBtn');
    if (clearIconBtn) {
        clearIconBtn.addEventListener('click', clearTeamIcon);
    }
    
    const saveIdentityBtn = document.getElementById('saveIdentityBtn');
    if (saveIdentityBtn) {
        saveIdentityBtn.addEventListener('click', saveTeamIdentity);
    }

    // Set Tracking: toggle reveals the label lists; Save persists both
    const setsToggle = document.getElementById('setsEnabledToggle');
    if (setsToggle) {
        setsToggle.addEventListener('change', () => {
            const container = document.getElementById('setsListsContainer');
            if (container) container.style.display = setsToggle.checked ? '' : 'none';
        });
    }
    const saveSetsBtn = document.getElementById('saveSetsBtn');
    if (saveSetsBtn) {
        saveSetsBtn.addEventListener('click', saveTeamSets);
    }

    document.getElementById('viewerFunStatsToggle')?.addEventListener('change', saveViewerStatsSetting);
    document.getElementById('saveSquadNamesBtn')?.addEventListener('click', saveSquadNames);

    // Auto-uppercase symbol input
    const symbolInput = document.getElementById('teamSymbolInput');
    if (symbolInput) {
        symbolInput.addEventListener('input', (e) => {
            e.target.value = e.target.value.toUpperCase();
        });
    }
    
    // Allow Enter to fetch icon
    const iconUrlInput = document.getElementById('teamIconUrlInput');
    if (iconUrlInput) {
        iconUrlInput.addEventListener('keypress', (e) => {
            if (e.key === 'Enter') {
                fetchAndCacheIcon();
            }
        });
    }
}

// =============================================================================
// Utility Functions
// =============================================================================

function formatDate(isoString) {
    if (!isoString) return 'Never';
    try {
        const date = new Date(isoString);
        return date.toLocaleDateString('en-US', {
            month: 'short',
            day: 'numeric',
            year: 'numeric'
        });
    } catch (e) {
        return 'Unknown';
    }
}

function copyToClipboard(text) {
    if (navigator.clipboard) {
        navigator.clipboard.writeText(text).catch(err => {
            console.error('Clipboard write failed:', err);
            fallbackCopyToClipboard(text);
        });
    } else {
        fallbackCopyToClipboard(text);
    }
}

function fallbackCopyToClipboard(text) {
    const textarea = document.createElement('textarea');
    textarea.value = text;
    textarea.style.position = 'fixed';
    textarea.style.opacity = '0';
    document.body.appendChild(textarea);
    textarea.select();
    try {
        document.execCommand('copy');
    } catch (err) {
        console.error('Fallback copy failed:', err);
    }
    document.body.removeChild(textarea);
}

// =============================================================================
// Initialize on DOM ready
// =============================================================================

if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initializeTeamSettings);
} else {
    initializeTeamSettings();
}

// --- ES-module exports ---
export { showTeamSettingsScreen, getTeamSettingsReturnScreen };

