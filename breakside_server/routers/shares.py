"""
Share link endpoints (public no-auth game and event viewing).

The public share URL is https://www.breakside.pro/view/{hash} — see
ARCHITECTURE.md § Share Links for how that path resolves on each origin
(the PWA's head shim boots a guest session from /?share={hash} on
www/staging; routers/app_redirects.py 302s to the canonical URL on the API
host).

A hash opens either one game or one event (storage/share_storage.py
``share_kind``). The URL shape is the same for both; GET /api/share/{hash}
answers with a ``game`` or an ``event`` and the guest renders whichever it
got. An event share reaches each of the event's games through
GET /api/share/{hash}/games/{game_id}, which serves the same public
projection a game share does.
"""
import hashlib
import logging
from collections import OrderedDict
from datetime import datetime, timezone
from typing import List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query

from ._shared import (
    MAX_EVENT_GAMES,
    auth_required,
    config,
    create_event_share_link,
    create_share_link,
    event_exists,
    game_exists,
    get_current_user,
    get_event,
    get_event_mtime_ns,
    get_game_current,
    get_game_current_mtime_ns,
    get_share,
    get_share_by_hash,
    get_team,
    get_user_team_role,
    import_server_module,
    is_admin,
    is_share_valid,
    list_all_shares,
    list_event_shares,
    list_game_shares,
    public_listing_enabled,
    require_event_team_coach,
    require_game_team_coach,
    revoke_share,
    share_kind,
    validate_id,
)

router = APIRouter()

logger = logging.getLogger(__name__)

# How much an account or a team may make or use (quotas.py).
quotas = import_server_module("quotas")

# What a share link may show, and in which form (public_view.py).
public_view = import_server_module("public_view")


def share_url(hash: str) -> str:
    """Canonical public URL for a share hash."""
    return f"{config.APP_ORIGIN}/view/{hash}"


def _get_valid_share_or_raise(hash: str) -> dict:
    """Resolve a share hash to a valid share, raising 404/410 like the
    public game endpoint does (shared by /api/share/{hash} and its poll)."""
    validate_id(hash, "share hash")
    share = get_share_by_hash(hash)

    if not share:
        raise HTTPException(status_code=404, detail="Share link not found")

    if not is_share_valid(share):
        raise HTTPException(status_code=410, detail="Share link has expired or been revoked")

    return share


@router.post("/api/games/{game_id}/share")
async def create_game_share(
    game_id: str,
    expires_days: int = Query(default=7, ge=1, le=365),
    listed: bool = Query(default=False),
    user: dict = Depends(require_game_team_coach)
):
    """
    Create a share link for a game.

    Share links allow public (no-auth) access to view the game.

    Args:
        expires_days: Days until the link expires (1-365, default 7)
        listed: Also list the game publicly on the landing page
                (default False — a share link alone stays unlisted).
                Ignored while public listing is disabled (the default;
                see ``config.public_listing_enabled``): the link is still
                created, just never listed.

    Requires: Coach access to the game's team.
    """
    if not game_exists(game_id):
        raise HTTPException(status_code=404, detail=f"Game {game_id} not found")

    # Coerce rather than reject: a PWA still running a cached build with the
    # "List publicly" checkbox should get a working (unlisted) link, not an
    # error, and nothing an anonymous visitor can reach ever reads the flag.
    if listed and not public_listing_enabled():
        listed = False

    game = get_game_current(game_id)
    team_id = game.get("teamId")

    if not team_id:
        raise HTTPException(status_code=400, detail="Game has no teamId")

    quotas.may_create_share_link(user.get("id"), lambda: sum(
        1 for share in list_game_shares(game_id) if is_share_valid(share)))

    share = create_share_link(
        game_id=game_id,
        team_id=team_id,
        created_by=user["id"],
        expires_days=expires_days,
        listed=listed
    )

    return {
        "share": share,
        "url": share_url(share["hash"])
    }


@router.get("/api/games/{game_id}/shares")
async def list_game_shares_endpoint(
    game_id: str,
    user: dict = Depends(require_game_team_coach)
):
    """
    List all share links for a game.

    Includes both active and revoked links.

    Requires: Coach access to the game's team.
    """
    if not game_exists(game_id):
        raise HTTPException(status_code=404, detail=f"Game {game_id} not found")

    shares = list_game_shares(game_id)

    listing_on = public_listing_enabled()
    shares_with_status = [_share_with_status(s, listing_on) for s in shares]
    return {"shares": shares_with_status, "count": len(shares_with_status)}


def _share_with_status(share: dict, listing_on: bool) -> dict:
    """A share as the coach's dialog lists it: validity and canonical URL added."""
    share_copy = dict(share)
    share_copy["isValid"] = is_share_valid(share)
    share_copy["url"] = share_url(share["hash"])
    # Report the *effective* state: a share minted while listing was on
    # keeps listed=true on disk, but it is not on any public list now.
    share_copy["listed"] = bool(share.get("listed")) and listing_on
    return share_copy


@router.post("/api/events/{event_id}/share")
async def create_event_share(
    event_id: str,
    expires_days: int = Query(default=31, ge=1, le=365),
    user: dict = Depends(require_event_team_coach)
):
    """
    Create a share link for an event: the event's stats, and every game the
    event lists — including games added after the link was made.

    Args:
        expires_days: Days until the link expires (1-365, default 31: an
            event is reviewed in the weeks after it, not the days)

    Requires: Coach access to the event's team.
    """
    if not event_exists(event_id):
        raise HTTPException(status_code=404, detail=f"Event {event_id} not found")

    event = get_event(event_id)
    team_id = event.get("teamId")
    if not team_id:
        raise HTTPException(status_code=400, detail="Event has no teamId")

    quotas.may_create_share_link(user.get("id"), lambda: sum(
        1 for share in list_event_shares(event_id) if is_share_valid(share)))

    share = create_event_share_link(
        event_id=event_id,
        team_id=team_id,
        created_by=user["id"],
        expires_days=expires_days,
    )
    return {"share": share, "url": share_url(share["hash"])}


@router.get("/api/events/{event_id}/shares")
async def list_event_shares_endpoint(
    event_id: str,
    user: dict = Depends(require_event_team_coach)
):
    """
    List all share links for an event, active and revoked.

    Requires: Coach access to the event's team.
    """
    if not event_exists(event_id):
        raise HTTPException(status_code=404, detail=f"Event {event_id} not found")

    listing_on = public_listing_enabled()
    shares = [_share_with_status(s, listing_on) for s in list_event_shares(event_id)]
    return {"shares": shares, "count": len(shares)}


@router.delete("/api/shares/{share_id}")
async def revoke_share_endpoint(
    share_id: str,
    user: dict = Depends(get_current_user)
):
    """
    Revoke a share link.

    Requires: Admin or Coach access to the share's team.
    """
    share = get_share(share_id)
    if not share:
        raise HTTPException(status_code=404, detail="Share link not found")

    # Must be admin or coach of the team. Skipped when auth is disabled,
    # matching the require_* dependencies (local dev backends run with
    # BREAKSIDE_AUTH_REQUIRED=false and no memberships for the test user).
    if auth_required() and not is_admin(user["id"]):
        role = get_user_team_role(user["id"], share["teamId"])
        if role != "coach":
            raise HTTPException(status_code=403, detail="Coach access required")

    revoke_share(share_id, user["id"])
    return {"status": "revoked", "share_id": share_id}


# =============================================================================
# Public game projection
# =============================================================================
#
# GET /api/share/{hash} takes no sign-in: anyone holding a forwarded link gets
# this payload. What it may hold, field by field and form by form, is decided
# in public_view.py (pure code, so the rules can be tested and tried on their
# own); the names below are that module's, kept under the names this file
# always used.

_public_event = public_view.public_event
_public_game_view = public_view.public_game_view
_public_tournament_view = public_view.public_tournament_view


# Stats levels a team may hold its viewers to (Team Settings → Viewer Stats).
# A share guest is a viewer too, so the level travels with the share payload
# and the PWA applies it (utils/statsAudience.js). Team policy, not game data:
# it sits beside ``game`` rather than inside the allowlisted projection.
_RESTRICTABLE_STATS_LEVELS = ("fun",)


def _viewer_stats_level(team_id):
    """The team's viewer stats restriction, or None (no team, no setting)."""
    if not isinstance(team_id, str) or not team_id:
        return None
    try:
        team = get_team(team_id)
    except (OSError, ValueError):
        return None
    level = team.get("viewerStatsLevel") if isinstance(team, dict) else None
    return level if isinstance(level, str) and level in _RESTRICTABLE_STATS_LEVELS else None


# =============================================================================
# Public event projection
# =============================================================================
#
# An event share publishes the event's name and phase list, and one card per
# game: the two team names, the score and the timing — what a tournament's
# public schedule board shows. The card carries the game's id because it is
# the key the guest fetches the game by (GET /api/share/{hash}/games/{id});
# an id is "{date}_{team}_vs_{opponent}_{hash}", nothing the card doesn't
# already say. Per-player data comes only through the per-game endpoint,
# which applies the same allowlist as a game share.

# Which games an event share shows: the ones on the event's list that are
# stored and that belong to the event's team. The list is kept by the server
# (sync adds a game of that team, delete removes it), and the team is checked
# again here on every read, so that a game which got onto a list some other
# way, or changed teams after it did, is not published by a link its own team
# never made.

def _listed_game_ids(event: dict) -> List[str]:
    """The game IDs on an event's list, at most ``MAX_EVENT_GAMES`` of them.
    A list from before there was a limit can be longer: the newest are kept,
    since a game joins at the end."""
    listed = event.get("gameIds")
    if not isinstance(listed, list):
        return []
    return [g for g in listed[-MAX_EVENT_GAMES:] if isinstance(g, str) and g]


def _game_stamp(game_id: str) -> Optional[int]:
    """A stored game's change stamp, or None when there is no such game."""
    try:
        return get_game_current_mtime_ns(game_id)
    except (OSError, ValueError):
        return None


# A game's card, remembered with the stamp of the game it was built from and
# the team that game belongs to. A card changes only when its game does, so
# a game is opened again only after a sync moved its stamp; without this
# every guest's refresh parsed every game of the event. Bounded, oldest out
# first; lost on restart, when the first look at each event rebuilds it.
_CARD_CACHE_MAX = 2048
_card_cache: "OrderedDict[str, Tuple[int, Optional[str], Optional[dict]]]" = OrderedDict()


def _card_of(game_id: str, game: dict, stamp: int) -> dict:
    """The public card of a stored game. A stored game is whatever a client
    sent, so every field is taken only in the form a card has
    (public_view.py). The two times are text or nothing: the cards are put
    in order by them."""
    text = public_view.text
    return {
        "id": game_id,
        "phase": text(game.get("phase"), config.MAX_PHASE_CHARS),
        "team": text(game.get("team"), config.MAX_NAME_CHARS, "Unknown"),
        "opponent": text(game.get("opponent"), config.MAX_NAME_CHARS, "Unknown"),
        "scores": public_view.public_scores(game.get("scores")),
        "gameStartTimestamp": text(game.get("gameStartTimestamp"), public_view.TIME_CHARS),
        "gameEndTimestamp": text(game.get("gameEndTimestamp"), public_view.TIME_CHARS),
        # Per-game change stamp (= that game's poll version), so a guest
        # refetches only the games that moved when the event stamp does.
        "version": str(stamp),
        "updatedAt": datetime.fromtimestamp(
            stamp / 1e9, tz=timezone.utc
        ).isoformat().replace("+00:00", "Z"),
    }


def _game_card(game_id: str, stamp: int) -> Optional[Tuple[Optional[str], Optional[dict]]]:
    """``(team id, public card)`` of a stored game, or None when it is gone.
    The card is None for a game no card could be made of."""
    cached = _card_cache.get(game_id)
    if cached is not None and cached[0] == stamp:
        _card_cache.move_to_end(game_id)
        return cached[1], cached[2]

    try:
        game = get_game_current(game_id)
    except (OSError, ValueError):
        _card_cache.pop(game_id, None)
        return None

    team_id = game.get("teamId") if isinstance(game, dict) else None
    team_id = team_id if isinstance(team_id, str) and team_id else None
    try:
        card = _card_of(game_id, game, stamp)
    except Exception:
        # One game in a shape nobody foresaw must not take the whole event's
        # link down with it.
        logger.warning("No public card could be made of game %s", game_id, exc_info=True)
        card = None

    _card_cache[game_id] = (stamp, team_id, card)
    _card_cache.move_to_end(game_id)
    while len(_card_cache) > _CARD_CACHE_MAX:
        _card_cache.popitem(last=False)
    return team_id, card


def _is_events_team(team_id: Optional[str], event: dict) -> bool:
    """Whether a game of ``team_id`` belongs to ``event``. A game or an event
    that names no team belongs to nothing."""
    event_team = event.get("teamId")
    return isinstance(event_team, str) and bool(event_team) and team_id == event_team


def _event_games(event: dict) -> List[Tuple[str, int, dict]]:
    """``(game id, change stamp, public card)`` for each game a share link
    to the event shows, in list order: on the list, stored, the event's
    team's, and with a card.

    Both the poll and the full view are made from this, so they agree, and a
    game that is not shown does not move the event's version either. It
    costs one ``stat`` per listed game; a game is opened only if it changed
    since it was last looked at (a guest's page polls every few seconds).

    A game that no longer exists is skipped rather than failing the whole
    payload: the event's gameIds are kept by the server on game delete, but
    a half-finished delete or a restore can leave a dangling id.
    """
    shown = []
    for game_id in _listed_game_ids(event):
        stamp = _game_stamp(game_id)
        known = _game_card(game_id, stamp) if stamp is not None else None
        if known is None or known[1] is None or not _is_events_team(known[0], event):
            continue
        shown.append((game_id, stamp, known[1]))
    return shown


def _event_game_stamps(event: dict) -> List[Tuple[str, int]]:
    """``(game id, change stamp)`` for each game the event's link shows."""
    return [(game_id, stamp) for game_id, stamp, _card in _event_games(event)]


def _event_game_cards(event: dict) -> Tuple[list, List[Tuple[str, int]]]:
    """One public card per game of the event, chronological, and the stamps
    they were made from (for the version)."""
    shown = _event_games(event)
    cards = [dict(card, scores=dict(card["scores"])) for _id, _stamp, card in shown]
    cards.sort(key=lambda c: (c["gameStartTimestamp"] is None, c["gameStartTimestamp"] or "", c["id"]))
    return cards, [(game_id, stamp) for game_id, stamp, _card in shown]


def _event_version(event_id: str, stamps: List[Tuple[str, int]]) -> str:
    """Change stamp for a shared event: moves when the event document or one
    of the games its link shows changes, or a game joins or leaves the event.

    Built from the stamps alone, so the poll computes it without opening a
    game and the full view arrives at the same value.
    """
    parts = [str(get_event_mtime_ns(event_id))]
    parts.extend(f"{game_id}:{stamp}" for game_id, stamp in stamps)
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:16]


def _shared_event_or_raise(share: dict) -> dict:
    """The event an event share opens, or 404 when it has been deleted."""
    event_id = share.get("eventId")
    if not event_id or not event_exists(event_id):
        raise HTTPException(status_code=404, detail="Event not found")
    return get_event(event_id)


def _event_listing_game_or_raise(share: dict, game_id: str) -> dict:
    """The event behind an event share, provided it lists ``game_id`` *now*
    (so a game removed from the event drops off the link)."""
    validate_id(game_id, "game_id")
    event = _shared_event_or_raise(share)
    if game_id not in _listed_game_ids(event):
        raise HTTPException(status_code=404, detail="Game not found")
    return event


# A game is reachable through an event share when the event lists it, it is
# still stored, and it belongs to the event's team. Every other case is the
# same 404: a guest cannot tell them apart, and so cannot use a link to learn
# which game ids exist.

def _shared_event_game_or_raise(share: dict, game_id: str) -> dict:
    """A game reachable through an event share, as stored."""
    event = _event_listing_game_or_raise(share, game_id)
    try:
        game = get_game_current(game_id)
    except (OSError, ValueError):
        game = None
    if not isinstance(game, dict) or not _is_events_team(game.get("teamId"), event):
        raise HTTPException(status_code=404, detail="Game not found")
    return game


def _shared_event_game_stamp_or_raise(share: dict, game_id: str) -> int:
    """The change stamp of a game reachable through an event share. For the
    per-game poll: the game is opened only when it changed since last seen."""
    event = _event_listing_game_or_raise(share, game_id)
    stamp = _game_stamp(game_id)
    known = _game_card(game_id, stamp) if stamp is not None else None
    if known is None or not _is_events_team(known[0], event):
        raise HTTPException(status_code=404, detail="Game not found")
    return stamp


def _share_info(share: dict) -> dict:
    return {"expiresAt": share["expiresAt"], "createdAt": share["createdAt"]}


def _public_game_payload(share: dict, game_id: str, game: dict) -> dict:
    stamp = get_game_current_mtime_ns(game_id)
    return {
        "game": _public_game_view(game),
        # Change stamp matching the poll endpoint, so a viewer can seed its
        # poll loop from the initial fetch without an extra request.
        "version": str(stamp) if stamp is not None else None,
        "viewerStatsLevel": _viewer_stats_level(game.get("teamId")),
        "shareInfo": _share_info(share),
    }


@router.get("/api/share/{hash}")
async def get_game_by_share(hash: str):
    """
    Get what a share link opens: one game, or one event.

    This is a public endpoint - no authentication required, so the game is
    projected through ``_public_game_view`` rather than returned as stored,
    and an event through ``_public_tournament_view`` plus a card per game.
    """
    share = _get_valid_share_or_raise(hash)

    if share_kind(share) == "event":
        event = _shared_event_or_raise(share)
        cards, stamps = _event_game_cards(event)
        return {
            "event": _public_tournament_view(event),
            "games": cards,
            "version": _event_version(share["eventId"], stamps),
            "viewerStatsLevel": _viewer_stats_level(event.get("teamId")),
            "shareInfo": _share_info(share),
        }

    if not game_exists(share["gameId"]):
        raise HTTPException(status_code=404, detail="Game not found")

    try:
        game = get_game_current(share["gameId"])
    except (OSError, ValueError):
        game = None
    if not isinstance(game, dict):
        # A stored file that does not read as a game has nothing to show.
        raise HTTPException(status_code=404, detail="Game not found")
    return _public_game_payload(share, share["gameId"], game)


@router.get("/api/share/{hash}/poll")
async def poll_game_by_share(hash: str):
    """
    Lightweight change poll for a shared game or event (public, no auth).

    Returns only a change stamp — the viewer refetches the full payload via
    GET /api/share/{hash} when the stamp differs from the one it holds.
    Keeps the every-few-seconds live-viewer poll from shipping the whole
    game JSON each time. 410 once the share expires or is revoked, so
    pollers can stop.
    """
    share = _get_valid_share_or_raise(hash)

    if share_kind(share) == "event":
        event = _shared_event_or_raise(share)
        return {"version": _event_version(share["eventId"], _event_game_stamps(event))}

    stamp = get_game_current_mtime_ns(share["gameId"])
    if stamp is None:
        raise HTTPException(status_code=404, detail="Game not found")

    return {"version": str(stamp)}


@router.get("/api/share/{hash}/games/{game_id}")
async def get_event_share_game(hash: str, game_id: str):
    """
    One of a shared event's games (public, no auth): the same projection a
    game share serves. 404 for a hash that opens a single game, for a game
    the event does not list, and for a deleted game.
    """
    share = _get_valid_share_or_raise(hash)
    if share_kind(share) != "event":
        raise HTTPException(status_code=404, detail="Game not found")
    game = _shared_event_game_or_raise(share, game_id)
    return _public_game_payload(share, game_id, game)


@router.get("/api/share/{hash}/games/{game_id}/poll")
async def poll_event_share_game(hash: str, game_id: str):
    """Change stamp for one of a shared event's games (public, no auth)."""
    share = _get_valid_share_or_raise(hash)
    if share_kind(share) != "event":
        raise HTTPException(status_code=404, detail="Game not found")
    stamp = _shared_event_game_stamp_or_raise(share, game_id)
    return {"version": str(stamp)}


@router.get("/api/public/games")
async def list_public_games(limit: int = Query(default=20, ge=1, le=100)):
    """
    Games opted into public listing (public, no auth) — the landing page's
    "recent public games" section.

    Only games with a currently-valid share link created with listed=true
    appear. Returns lightweight cards (names, score, status) sorted by most
    recent game activity, plus the share hash to build the viewer URL.

    404 while public listing is disabled (the default — see
    ``config.public_listing_enabled`` for why). The landing page's consumer
    treats any non-2xx as "no games" and stays hidden.
    """
    if not public_listing_enabled():
        raise HTTPException(status_code=404, detail="Public game listing is disabled")

    listed_shares = [
        s for s in list_all_shares()
        if s.get("listed") and is_share_valid(s)
    ]

    # One card per game. list_all_shares is newest-first, so the hash people
    # get from the landing page is the newest listed share for that game.
    cards = {}
    for share in listed_shares:
        game_id = share["gameId"]
        if game_id in cards:
            continue

        mtime_ns = get_game_current_mtime_ns(game_id)
        if mtime_ns is None:
            continue  # game deleted out from under the share

        try:
            game = get_game_current(game_id)
        except (OSError, ValueError):
            continue
        if not isinstance(game, dict):
            continue  # a stored file that is not a game has no card

        cards[game_id] = {
            "hash": share["hash"],
            "url": share_url(share["hash"]),
            "team": public_view.text(game.get("team"), config.MAX_NAME_CHARS, "Unknown"),
            "opponent": public_view.text(game.get("opponent"), config.MAX_NAME_CHARS, "Unknown"),
            "scores": public_view.public_scores(game.get("scores")),
            "gameStartTimestamp": public_view.text(
                game.get("gameStartTimestamp"), public_view.TIME_CHARS),
            "inProgress": not game.get("gameEndTimestamp"),
            "updatedAt": datetime.fromtimestamp(
                mtime_ns / 1e9, tz=timezone.utc
            ).isoformat().replace("+00:00", "Z"),
        }

    games = sorted(cards.values(), key=lambda c: c["updatedAt"], reverse=True)[:limit]
    return {"games": games, "count": len(games)}
