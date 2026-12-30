"""
Game controller state management.

Manages Active Coach and Line Coach roles for live games.
State is in-memory only (intentionally not persisted).

If the server restarts, coaches must reclaim their roles.
This is by design—ensures stale claims don't persist.
"""
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Literal, TypedDict
import hashlib
import re
import threading
import os

# =============================================================================
# Type Definitions
# =============================================================================

RoleType = Literal["activeCoach", "lineCoach"]


class RoleHolder(TypedDict):
    userId: str
    displayName: str
    claimedAt: str
    lastPing: str


class PendingHandoff(TypedDict):
    role: RoleType
    requesterId: str
    requesterName: str
    currentHolderId: str
    requestedAt: str
    expiresAt: str


class ControllerState(TypedDict):
    activeCoach: Optional[RoleHolder]
    lineCoach: Optional[RoleHolder]
    pendingHandoff: Optional[PendingHandoff]


# =============================================================================
# Constants
# =============================================================================

# Role expires if no ping received within this time.
#
# Was 30s, but mobile browsers aggressively throttle/freeze setInterval
# when the page is hidden, so a coach pocketing their phone for ~half a
# minute would lose their roles. Bumped to 120s to give a more forgiving
# pocket-time grace window. Genuine disconnects still free the role
# eventually; the longer window mostly affects the time before another
# coach can claim an abandoned role, which is rarely time-critical
# (manual handoff is the normal release path).
STALE_TIMEOUT_SECONDS = int(os.getenv("BREAKSIDE_STALE_TIMEOUT", "120"))

# Handoff auto-approves after this time. The client no longer hardcodes a
# matching value: the ping response carries `handoffTimeoutSeconds`, and each
# pending handoff carries its own `expiresInSeconds`, because a handoff aimed at
# a backed-off solo holder gets a WIDER window than this (see
# _handoff_expiry_for_holder).
HANDOFF_EXPIRY_SECONDS = int(os.getenv("BREAKSIDE_HANDOFF_EXPIRY", "10"))

# Recommended client ping cadence, returned as `pingInterval` on every ping.
#
# A coach alone in a game is pinging 30x/minute to keep a role nobody is
# contesting and to detect changes nobody is making — since the game change
# stamp rides on the ping, cadence *is* change-detection latency, and a solo
# coach has no remote writer to detect. So solo backs off hard; the moment a
# second coach appears everyone snaps back to the fast cadence.
#
# The floor on SOLO is STALE_TIMEOUT_SECONDS (120s): miss enough pings and the
# server frees your role out from under you. 10s leaves 12x margin, which also
# absorbs a couple of dropped requests on a bad sideline connection.
PING_INTERVAL_MULTI_MS = int(os.getenv("BREAKSIDE_PING_INTERVAL_MULTI", "2000"))
PING_INTERVAL_SOLO_MS = int(os.getenv("BREAKSIDE_PING_INTERVAL_SOLO", "10000"))

# One user running the app in two places at once is NOT supported (see TODO.md).
# It matters here because connected coaches are keyed by user id, so two
# instances of one user collapse to a single entry: each would be told it was
# solo, both would back off, and each would then be a remote writer the other
# was slow to notice — the one case where the solo backoff is actively wrong.
#
# So instances are counted separately, purely to detect that case, warn, and
# hold both on the fast cadence. An instance id is per browser-tab-session and
# is deliberately NOT an identity: it is never persisted, never keys connected
# coaches, and an absent one just means "can't tell", never "duplicate".
#
# Liveness is a multiple of the instance's own cadence rather than a fixed
# window, so detection stays proportional at either rate. 2.5x tolerates one
# dropped ping without letting an instance that has genuinely gone away linger.
INSTANCE_LIVENESS_FACTOR = 2.5

# The ping also names the *other* live copies (`otherInstances`), so a client
# can warn once per copy instead of once per transition into the duplicate
# state: a copy that drops off for a few seconds (a tab in the background, a
# phone in a dead zone) and returns is the same copy, and re-warning for it
# nagged. Named by a short hash, never the id itself: an instance id is
# whatever a client put in a header, and a hash is a fixed size in a fixed
# alphabet. Capped, for the same reason.
MAX_REPORTED_INSTANCES = 8

# An instance id arrives in a request header, so its form is checked before it
# is kept: short, and from the alphabet the app generates its ids in (see
# getInstanceId in game/controllerState.js). Anything else is treated as no id
# at all, which already means "can't tell". The number kept per account and
# game is bounded too; past it, the copy seen least recently is dropped. Real
# use is two or three: a phone, a tablet, a stray tab.
MAX_INSTANCE_ID_LENGTH = 64
MAX_TRACKED_INSTANCES = 16
_INSTANCE_ID_RE = re.compile(r"[A-Za-z0-9_-]+")


def _usable_instance_id(instance_id: Optional[str]) -> Optional[str]:
    """The id as sent, or None when it is not of the form this server keeps."""
    if (
        isinstance(instance_id, str)
        and 0 < len(instance_id) <= MAX_INSTANCE_ID_LENGTH
        and _INSTANCE_ID_RE.fullmatch(instance_id)
    ):
        return instance_id
    return None


def _instance_token(instance_id: str) -> str:
    """A fixed-size stand-in for an instance id, safe to hand to another copy."""
    return hashlib.sha256(instance_id.encode("utf-8", "replace")).hexdigest()[:12]

# Window for reporting a coach as "active" on game lists (see
# get_recent_activity). Distinct from STALE_TIMEOUT_SECONDS, which governs
# when a role claim expires. Previously duplicated as a literal 5 minutes in
# main.py's game-activity enrichment.
ACTIVITY_WINDOW_SECONDS = 5 * 60


# =============================================================================
# In-Memory State
# =============================================================================
#
# SINGLE-WORKER REQUIREMENT
# -------------------------
# All controller state below (role holders, pending handoffs, connected
# coaches) lives in module globals guarded by a threading.Lock. This is only
# correct within ONE process. If the server is ever run with multiple uvicorn
# workers, each worker gets its own copy of these dicts, so two coaches hitting
# different workers would see divergent "Active Coach" state and the
# `authoritative` ownership check in sync_game could roll back play data.
#
# Production runs single-worker by construction: main.py calls
# `uvicorn.run(app, ...)` with the app *object* (uvicorn can't spawn workers
# from an instance) and the EC2 `breakside` systemd unit has no `--workers`
# flag. DO NOT add `--workers N` (or `gunicorn -w N`) without first moving this
# state into a shared store (e.g. Redis); otherwise multi-coach control silently
# breaks. See the June 2026 code review report, decision 4 (archived in breakside-ops).
_controller_states: Dict[str, ControllerState] = {}
_lock = threading.Lock()

# Track recent explicit releases to prevent immediate auto-reassignment
# Key: (game_id, user_id), Value: datetime of release
_recent_releases: Dict[tuple, datetime] = {}

# Cooldown period after explicit release before auto-assign can happen
RELEASE_COOLDOWN_SECONDS = 60

# Track all coaches polling each game: {game_id: {user_id: last_ping_datetime}}
_connected_coaches: Dict[str, Dict[str, datetime]] = {}

# The three tables above get an entry for every game anyone looks at, and
# each is otherwise tidied only when that same game is looked at again. So
# that a game nobody returns to does not stay in memory until the next
# restart, all of them are swept now and then (see _sweep_locked): at most
# once in this many seconds, on the way through a ping or a status read.
SWEEP_INTERVAL_SECONDS = 60
_last_sweep: Optional[datetime] = None


# =============================================================================
# Helper Functions
# =============================================================================

def _get_empty_state() -> ControllerState:
    """Return a new empty controller state."""
    return {
        "activeCoach": None,
        "lineCoach": None,
        "pendingHandoff": None
    }


def _is_stale(role_holder: Optional[RoleHolder]) -> bool:
    """Check if a role holder's claim is stale (no recent ping)."""
    if not role_holder:
        return True
    
    try:
        last_ping = datetime.fromisoformat(role_holder["lastPing"])
        return (datetime.now() - last_ping).total_seconds() > STALE_TIMEOUT_SECONDS
    except (ValueError, KeyError):
        return True


def _is_handoff_expired(handoff: Optional[PendingHandoff]) -> bool:
    """Check if a pending handoff has expired."""
    if not handoff:
        return False
    
    try:
        expires_at = datetime.fromisoformat(handoff["expiresAt"])
        return datetime.now() > expires_at
    except (ValueError, KeyError):
        return False


def _auto_approve_handoff(state: ControllerState) -> None:
    """
    Auto-approve an expired handoff by transferring the role.
    
    Called within lock context.
    """
    handoff = state.get("pendingHandoff")
    if not handoff:
        return
    
    role = handoff["role"]
    now = datetime.now().isoformat()
    
    state[role] = {
        "userId": handoff["requesterId"],
        "displayName": handoff["requesterName"],
        "claimedAt": now,
        "lastPing": now
    }
    state["pendingHandoff"] = None


def _sweep_locked(now: datetime) -> None:
    """Forget what has run out, for every game at once. Caller holds _lock.

    None of it is missed. A coach who has not pinged within the stale
    timeout is already left out of every count and list; a game whose roles
    have all lapsed and which has no handoff pending reads the same as a
    game with no entry; a release older than its cooldown is ignored. One
    thing can come sooner than it would: a handoff whose time is up is
    approved here (``_clean``), where it otherwise waits for the next look
    at its game.
    """
    global _last_sweep
    if _last_sweep is not None and (now - _last_sweep).total_seconds() < SWEEP_INTERVAL_SECONDS:
        return
    _last_sweep = now

    cutoff = now - timedelta(seconds=STALE_TIMEOUT_SECONDS)
    for game_id in list(_connected_coaches):
        coaches = _connected_coaches[game_id]
        live = {uid: info for uid, info in coaches.items() if info["lastPing"] > cutoff}
        if live:
            _connected_coaches[game_id] = live
        else:
            del _connected_coaches[game_id]

    for game_id in list(_controller_states):
        state = _controller_states[game_id]
        _clean(state)
        if not (state.get("activeCoach") or state.get("lineCoach") or state.get("pendingHandoff")):
            del _controller_states[game_id]

    for key in list(_recent_releases):
        if (now - _recent_releases[key]).total_seconds() >= RELEASE_COOLDOWN_SECONDS:
            del _recent_releases[key]


def _clean(state: ControllerState) -> None:
    """
    Drop stale role claims and auto-approve an expired handoff.

    Called at the top of every read/mutate path that must observe a fresh
    view of the roles (get/auto-assign/claim/handoff-request). Must be called
    within lock context.
    """
    # Clean up stale claims
    for role in ["activeCoach", "lineCoach"]:
        if _is_stale(state.get(role)):
            state[role] = None

    # Handle expired handoffs (auto-approve)
    if _is_handoff_expired(state.get("pendingHandoff")):
        _auto_approve_handoff(state)


# =============================================================================
# Public API
# =============================================================================

def get_controller_state(game_id: str) -> ControllerState:
    """
    Get current controller state for a game.
    
    Automatically cleans up:
    - Stale role claims (no ping in 30 seconds)
    - Expired handoff requests (auto-approves after 5 seconds)
    
    Args:
        game_id: The game identifier
        
    Returns:
        Current controller state (copy, safe to modify)
    """
    with _lock:
        _sweep_locked(datetime.now())
        state = _controller_states.get(game_id, _get_empty_state())

        _clean(state)

        _controller_states[game_id] = state
        return dict(state)  # Return a copy


def auto_assign_roles_if_unclaimed(
    game_id: str,
    user_id: str,
    display_name: str
) -> ControllerState:
    """
    Auto-assign both roles to a user if they are currently unclaimed.
    
    Called when a coach first enters a game - the first coach to enter
    automatically gets both roles. Subsequent coaches see those roles
    as occupied and must request a handoff.
    
    Skips auto-assignment if the user recently released roles (cooldown period).
    
    Args:
        game_id: The game identifier
        user_id: The user to assign roles to
        display_name: The user's display name
        
    Returns:
        Current controller state after any assignments
    """
    with _lock:
        state = _controller_states.get(game_id, _get_empty_state())

        _clean(state)

        # Check if this user recently released roles (cooldown to prevent immediate re-assignment)
        release_key = (game_id, user_id)
        if release_key in _recent_releases:
            release_time = _recent_releases[release_key]
            elapsed = (datetime.now() - release_time).total_seconds()
            if elapsed < RELEASE_COOLDOWN_SECONDS:
                # User recently released roles - skip auto-assignment
                _controller_states[game_id] = state
                return dict(state)
            else:
                # Cooldown expired - clean up the entry
                del _recent_releases[release_key]
        
        # If BOTH roles are unclaimed, assign both to this user
        # This makes the first coach to enter the game the default holder
        if state.get("activeCoach") is None and state.get("lineCoach") is None:
            now = datetime.now().isoformat()
            role_holder: RoleHolder = {
                "userId": user_id,
                "displayName": display_name,
                "claimedAt": now,
                "lastPing": now
            }
            state["activeCoach"] = dict(role_holder)
            state["lineCoach"] = dict(role_holder)
        
        _controller_states[game_id] = state
        return dict(state)


def claim_role(
    game_id: str, 
    role: RoleType, 
    user_id: str, 
    display_name: str
) -> Dict:
    """
    Attempt to claim a controller role.
    
    Args:
        game_id: The game identifier
        role: "activeCoach" or "lineCoach"
        user_id: The requesting user's ID
        display_name: The user's display name
        
    Returns:
        {
            "success": True,
            "state": ControllerState
        }
        or
        {
            "success": False,
            "reason": "occupied",
            "currentHolder": RoleHolder,
            "state": ControllerState
        }
    """
    with _lock:
        state = _controller_states.get(game_id, _get_empty_state())

        _clean(state)

        current_holder = state.get(role)
        now = datetime.now().isoformat()
        
        # Already held by this user - just refresh ping
        if current_holder and current_holder["userId"] == user_id:
            current_holder["lastPing"] = now
            _controller_states[game_id] = state
            return {"success": True, "state": dict(state)}
        
        # Role is vacant (or stale) - claim it
        if current_holder is None:
            state[role] = {
                "userId": user_id,
                "displayName": display_name,
                "claimedAt": now,
                "lastPing": now
            }
            _controller_states[game_id] = state
            return {"success": True, "state": dict(state)}
        
        # Role is occupied - cannot claim directly
        _controller_states[game_id] = state
        return {
            "success": False,
            "reason": "occupied",
            "currentHolder": dict(current_holder),
            "state": dict(state)
        }


def request_handoff(
    game_id: str, 
    role: RoleType, 
    requester_id: str, 
    requester_name: str
) -> Dict:
    """
    Request a handoff for an occupied role.
    
    Creates a pending handoff that expires after at least HANDOFF_EXPIRY_SECONDS
    — longer if the current holder is on a backed-off ping cadence, so the
    window always covers their time-to-notice (see _handoff_expiry_for_holder).
    The current holder can accept/deny, or it auto-approves on expiry.
    
    Args:
        game_id: The game identifier
        role: "activeCoach" or "lineCoach"
        requester_id: The requesting user's ID
        requester_name: The requester's display name
        
    Returns:
        {
            "success": True,
            "handoff": PendingHandoff,
            "state": ControllerState
        }
        or
        {
            "success": False,
            "reason": "role_vacant" | "already_holder" | "handoff_pending"
        }
    """
    with _lock:
        state = _controller_states.get(game_id, _get_empty_state())

        _clean(state)

        current_holder = state.get(role)

        # Can't request handoff for vacant role
        if not current_holder:
            _controller_states[game_id] = state
            return {"success": False, "reason": "role_vacant"}
        
        # Can't request handoff from yourself
        if current_holder["userId"] == requester_id:
            return {"success": False, "reason": "already_holder"}
        
        # Check for existing pending handoff
        if state.get("pendingHandoff"):
            return {"success": False, "reason": "handoff_pending"}
        
        # Create handoff request. The window is sized to the *holder's* cadence,
        # not a fixed constant — a backed-off solo holder needs longer to notice.
        now = datetime.now()
        expiry_s = _handoff_expiry_for_holder(game_id, current_holder["userId"])
        handoff: PendingHandoff = {
            "role": role,
            "requesterId": requester_id,
            "requesterName": requester_name,
            "currentHolderId": current_holder["userId"],
            "requestedAt": now.isoformat(),
            "expiresAt": (now + timedelta(seconds=expiry_s)).isoformat()
        }
        
        state["pendingHandoff"] = handoff
        _controller_states[game_id] = state
        
        return {
            "success": True,
            "handoff": dict(handoff),
            "state": dict(state)
        }


def respond_to_handoff(
    game_id: str, 
    user_id: str, 
    accept: bool
) -> Dict:
    """
    Respond to a pending handoff request.
    
    Only the current holder can respond.
    
    Args:
        game_id: The game identifier
        user_id: The responding user's ID (must be current holder)
        accept: True to transfer role, False to deny
        
    Returns:
        {
            "success": True,
            "accepted": bool,
            "state": ControllerState
        }
        or
        {
            "success": False,
            "reason": "no_pending_handoff" | "not_holder"
        }
    """
    with _lock:
        state = _controller_states.get(game_id, _get_empty_state())
        
        handoff = state.get("pendingHandoff")
        if not handoff:
            return {"success": False, "reason": "no_pending_handoff"}
        
        if handoff["currentHolderId"] != user_id:
            return {"success": False, "reason": "not_holder"}
        
        role = handoff["role"]
        now = datetime.now().isoformat()
        
        # Clear the handoff request
        state["pendingHandoff"] = None
        
        if accept:
            # Transfer the role
            state[role] = {
                "userId": handoff["requesterId"],
                "displayName": handoff["requesterName"],
                "claimedAt": now,
                "lastPing": now
            }
            _controller_states[game_id] = state
            return {"success": True, "accepted": True, "state": dict(state)}
        else:
            # Denied - role stays with current holder
            _controller_states[game_id] = state
            return {"success": True, "accepted": False, "state": dict(state)}


def release_role(
    game_id: str, 
    role: RoleType, 
    user_id: str
) -> Dict:
    """
    Release a controller role.
    
    Args:
        game_id: The game identifier
        role: "activeCoach" or "lineCoach"
        user_id: The user releasing the role (must be current holder)
        
    Returns:
        {
            "success": True,
            "state": ControllerState
        }
        or
        {
            "success": False,
            "reason": "not_holder"
        }
    """
    with _lock:
        state = _controller_states.get(game_id, _get_empty_state())
        
        current_holder = state.get(role)
        if not current_holder or current_holder["userId"] != user_id:
            return {"success": False, "reason": "not_holder"}
        
        state[role] = None
        
        # Also clear any pending handoff for this role
        handoff = state.get("pendingHandoff")
        if handoff and handoff["role"] == role:
            state["pendingHandoff"] = None
        
        # Track the explicit release to prevent immediate auto-reassignment
        # This cooldown prevents the next ping from auto-assigning roles back
        _recent_releases[(game_id, user_id)] = datetime.now()
        
        _controller_states[game_id] = state
        return {"success": True, "state": dict(state)}


def ping_role(
    game_id: str, 
    role: RoleType, 
    user_id: str
) -> Dict:
    """
    Update lastPing for a role to keep the claim alive.
    
    Args:
        game_id: The game identifier
        role: "activeCoach" or "lineCoach"
        user_id: The user pinging (must be current holder)
        
    Returns:
        {
            "success": True,
            "state": ControllerState
        }
        or
        {
            "success": False,
            "reason": "not_holder"
        }
    """
    with _lock:
        state = _controller_states.get(game_id, _get_empty_state())
        
        current_holder = state.get(role)
        if not current_holder or current_holder["userId"] != user_id:
            return {"success": False, "reason": "not_holder"}
        
        current_holder["lastPing"] = datetime.now().isoformat()
        _controller_states[game_id] = state
        return {"success": True, "state": dict(state)}


def get_recent_activity(game_id: str, window_seconds: int = ACTIVITY_WINDOW_SECONDS):
    """
    Summarize recent coach activity for a game from role-holder pings.

    Returns:
        (last_activity, active_coaches) — the most recent lastPing ISO string
        (or None if no role holder has pinged) and the display names of role
        holders who pinged within ``window_seconds``.
    """
    cutoff = datetime.now().timestamp() - window_seconds
    state = get_controller_state(game_id)

    last_pings = []
    active_coaches = []

    for role in ("activeCoach", "lineCoach"):
        holder = state.get(role)
        if holder and holder.get("lastPing"):
            ping_time = holder["lastPing"]
            last_pings.append(ping_time)
            try:
                ping_ts = datetime.fromisoformat(ping_time).timestamp()
                if ping_ts > cutoff:
                    name = holder.get("displayName", "Unknown")
                    if name not in active_coaches:
                        active_coaches.append(name)
            except (ValueError, TypeError):
                pass

    return (max(last_pings) if last_pings else None), active_coaches


def record_coach_ping(
    game_id: str,
    user_id: str,
    display_name: str,
    instance_id: Optional[str] = None,
) -> Dict:
    """Record that a coach is actively polling this game; decide their cadence.

    Recording presence and choosing the cadence are one atomic step on purpose.
    Split them and the second coach's *first* ping computes its answer from a
    coach list it isn't in yet — so the coach who just turned this game
    multi-coach gets told to poll slowly, which is exactly backwards.

    The chosen cadence is stored alongside the ping so a later handoff can size
    its expiry against how slowly this coach is checking in
    (see _handoff_expiry_for_holder).

    Returns:
        {"pingIntervalMs": int, "duplicateInstance": bool,
         "otherInstances": [token, ...]}

        ``otherInstances`` names this user's other live copies in this game
        (see _instance_token), sorted; empty when the caller sent no instance
        id, which means "can't tell" here as everywhere else. An id that is
        not of the expected form counts as none (see _usable_instance_id).
    """
    instance_id = _usable_instance_id(instance_id)
    with _lock:
        now = datetime.now()
        _sweep_locked(now)
        if game_id not in _connected_coaches:
            _connected_coaches[game_id] = {}

        coaches = _connected_coaches[game_id]
        previous = coaches.get(user_id) or {}

        # Age out instances that have stopped checking in, relative to the
        # cadence they were last told to use.
        previous_interval = previous.get("pingIntervalMs", PING_INTERVAL_MULTI_MS)
        liveness = timedelta(
            seconds=(previous_interval / 1000) * INSTANCE_LIVENESS_FACTOR
        )
        instances = {
            iid: seen
            for iid, seen in (previous.get("instances") or {}).items()
            if now - seen <= liveness
        }
        if instance_id:
            instances[instance_id] = now
            while len(instances) > MAX_TRACKED_INSTANCES:
                del instances[min(
                    (iid for iid in instances if iid != instance_id),
                    key=instances.get,
                )]
        duplicate = len(instances) > 1
        others: List[str] = sorted(
            _instance_token(iid) for iid in instances if iid != instance_id
        )[:MAX_REPORTED_INSTANCES] if instance_id else []

        coaches[user_id] = {
            "displayName": display_name,
            "lastPing": now,
            "instances": instances,
            # Overwritten below; present so the count sees a complete record.
            "pingIntervalMs": PING_INTERVAL_MULTI_MS,
        }

        cutoff = now - timedelta(seconds=STALE_TIMEOUT_SECONDS)
        live = sum(1 for info in coaches.values() if info["lastPing"] > cutoff)

        # A duplicate instance counts as contention: both copies are writing,
        # so neither may back off, even though they share one user id.
        solo = live <= 1 and not duplicate
        interval = PING_INTERVAL_SOLO_MS if solo else PING_INTERVAL_MULTI_MS
        coaches[user_id]["pingIntervalMs"] = interval

        return {
            "pingIntervalMs": interval,
            "duplicateInstance": duplicate,
            "otherInstances": others,
        }


def _coach_ping_interval_locked(game_id: str, user_id: str) -> int:
    """Caller must hold _lock. See get_coach_ping_interval."""
    coach = _connected_coaches.get(game_id, {}).get(user_id)
    if not coach:
        return PING_INTERVAL_MULTI_MS
    return coach.get("pingIntervalMs", PING_INTERVAL_MULTI_MS)


def get_coach_ping_interval(game_id: str, user_id: str) -> int:
    """The cadence last assigned to this coach, or the fast default if unknown.

    Unknown means either "never pinged" or "pinged before this field existed";
    both should assume the fast cadence, since assuming *slow* would inflate
    handoff windows for coaches who are in fact checking in every 2 seconds.
    """
    with _lock:
        return _coach_ping_interval_locked(game_id, user_id)


def _handoff_expiry_for_holder(game_id: str, holder_id: str) -> int:
    """Seconds a handoff aimed at `holder_id` should stay open. Caller holds _lock.

    A handoff that auto-approves before the holder has even *fetched* it takes
    the role away from a coach who was never given a chance to decline. With a
    solo backoff in play that is a live risk: the holder can be up to one full
    (slow) interval from their next ping when the request lands, and the second
    coach who triggered this only became visible to them on that same ping.

    So the window has to cover one interval to notice plus one to respond, and
    never drops below the configured default.
    """
    interval_s = _coach_ping_interval_locked(game_id, holder_id) / 1000
    return max(HANDOFF_EXPIRY_SECONDS, int(2 * interval_s) + 2)




def get_connected_coaches(game_id: str) -> list:
    """Return list of coaches who have pinged within the stale timeout."""
    with _lock:
        coaches = _connected_coaches.get(game_id, {})
        cutoff = datetime.now() - timedelta(seconds=STALE_TIMEOUT_SECONDS)
        active = {uid: info for uid, info in coaches.items() if info["lastPing"] > cutoff}
        _connected_coaches[game_id] = active
        return [{"userId": uid, "displayName": info["displayName"]} for uid, info in active.items()]


def clear_game_state(game_id: str) -> None:
    """
    Clear controller state for a game.
    
    Call this when a game ends to free memory.
    
    Args:
        game_id: The game identifier
    """
    with _lock:
        if game_id in _controller_states:
            del _controller_states[game_id]


def get_active_games() -> Dict[str, ControllerState]:
    """
    Get all games with active controller state.
    
    Useful for debugging and monitoring.
    
    Returns:
        Dictionary of game_id -> ControllerState
    """
    with _lock:
        return {
            game_id: dict(state) 
            for game_id, state in _controller_states.items()
        }

