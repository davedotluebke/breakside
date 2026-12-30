"""
The team's mail directory as the relay and the admin screen see it.

Stored contacts (storage/mail_storage.py) cover guardians, players, managers
and "other". **Coaches are never stored**: they are derived here from the
team's memberships every time, so the coaches list follows invites and
removals with no admin step and can never be stale.
"""
from typing import Any, Dict, List, Optional

from ._shared import config, storage
from . import addresses

LIST_ORDER = ("all", "parents", "coaches", "staff", "players")


# ---------------------------------------------------------------- spellings
# Every list has two spellings once a base domain is configured (see
# mail/addresses.py): the list spelling, parents-cudo@team.breakside.pro,
# and the subdomain spelling, parents@cudo.breakside.pro. Inbound both are
# accepted; these helpers decide what the app shows and the relay sends From.

def address_style() -> str:
    """``subdomain`` only when configured and a base domain exists; else ``list``."""
    style = getattr(config, "MAIL_ADDRESS_STYLE", "list")
    return "subdomain" if style == "subdomain" and getattr(config, "MAIL_BASE_DOMAIN", "") else "list"


def preferred_address(kind: str, slug: str, alias: Optional[str] = None, *, style: Optional[str] = None) -> str:
    return addresses.address(kind, slug, config.MAIL_DOMAIN, alias,
                             base_domain=getattr(config, "MAIL_BASE_DOMAIN", ""),
                             style=style or address_style())


def address_patterns(slug: str, *, style: Optional[str] = None) -> Dict[str, str]:
    """``playerPattern`` / ``eventPattern`` with ``<name>`` / ``<event>`` placeholders."""
    style = style or address_style()
    base = getattr(config, "MAIL_BASE_DOMAIN", "")
    if style == "subdomain" and base:
        return {"playerPattern": f"<name>@{slug}.{base}", "eventPattern": f"<event>@{slug}.{base}"}
    return {"playerPattern": f"<name>-{slug}@{config.MAIL_DOMAIN}",
            "eventPattern": f"{slug}-<event>@{config.MAIL_DOMAIN}"}


def spelling_view(slug: str) -> Dict[str, Any]:
    """What the screen needs to show and preview addresses: the list domain,
    the base domain (empty when there is none), which spelling is preferred,
    and ``altAddresses``: for each list (and pattern) the other names that
    reach it — a synonym such as ``coach@`` for the coaches list, and, when a
    base domain exists, the other spelling — so a coach can tell a parent
    "the old address still works"."""
    style = address_style()
    base = getattr(config, "MAIL_BASE_DOMAIN", "")
    out: Dict[str, Any] = {"domain": config.MAIL_DOMAIN, "baseDomain": base, "addressStyle": style}
    if not slug:
        return out
    alt: Dict[str, List[str]] = {}
    for word, kind in addresses.LIST_SYNONYMS.items():
        alt.setdefault(kind, []).append(synonym_address(word, slug))
    if base:
        other = "list" if style == "subdomain" else "subdomain"
        for kind in LIST_ORDER:
            alt.setdefault(kind, []).append(preferred_address(kind, slug, style=other))
        for key, value in address_patterns(slug, style=other).items():
            alt.setdefault(key, []).append(value)
    out["altAddresses"] = alt
    return out


def synonym_address(word: str, slug: str, *, style: Optional[str] = None) -> str:
    """``coach@cudo.<base>`` or ``coach-cudo@<domain>``, matching the preferred spelling."""
    style = style or address_style()
    base = getattr(config, "MAIL_BASE_DOMAIN", "")
    if style == "subdomain" and base:
        return f"{word}@{slug}.{base}"
    return f"{word}-{slug}@{config.MAIL_DOMAIN}"


def derived_coach_contacts(team_id: str) -> List[Dict[str, Any]]:
    coaches = []
    for membership in storage.get_team_memberships(team_id):
        if membership.get("role") != "coach":
            continue
        user = storage.get_user(membership["userId"]) or {}
        email = (user.get("email") or "").strip().lower()
        if not email:
            continue
        coaches.append({
            "id": f"coach:{membership['userId']}",
            "kind": "coach",
            "name": user.get("displayName") or email.split("@", 1)[0],
            "email": email,
            "emails": [email],
            "playerIds": [],
            "alias": None,
            "status": "active",
            "optOut": [],
            "bounces": {},
            "derived": True,
            "userId": membership["userId"],
        })
    coaches.sort(key=lambda c: c["name"].lower())
    return coaches


def effective_contacts(team_id: str, directory: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    directory = directory or storage.get_mail_directory(team_id)
    stored = list((directory or {}).get("contacts") or [])
    return derived_coach_contacts(team_id) + stored


def roster_players(team_id: str) -> List[Dict[str, str]]:
    """``[{id, name}]`` for every player on the team's roster, by name."""
    try:
        players = storage.get_team_players(team_id)
    except FileNotFoundError:
        return []
    out = [{"id": p["id"], "name": p.get("name") or p["id"]} for p in players if p.get("id")]
    out.sort(key=lambda p: p["name"].lower())
    return out


def ensure_player_aliases(team_id: str) -> List[Dict[str, Any]]:
    """Give every roster player without a contact an alias address.

    Aliases come from first names and are disambiguated in roster order
    (``alice``, then ``alice-s``, then ``alice2``). Coaches can rename them
    afterwards. Returns the contacts added.
    """
    directory = storage.get_mail_directory(team_id)
    if directory is None:
        raise FileNotFoundError(team_id)
    taken = [c.get("alias") for c in directory["contacts"] if c.get("alias")]
    taken.append(directory["slug"])
    # In the subdomain spelling an alias and an event name share a namespace.
    taken.extend(e["slug"] for e in directory.get("events") or [] if e.get("slug"))
    # And an address that is an event list's already (any team's) is nobody's
    # to be given: storage would refuse it, and with it every other player.
    ending = f"-{directory['slug']}"
    taken.extend(local[:-len(ending)] for local in storage.list_mail_event_locals() if local.endswith(ending))
    have = {c["playerIds"][0] for c in directory["contacts"]
            if c["kind"] == "player" and c.get("playerIds")}
    plan = []
    for player in roster_players(team_id):
        if player["id"] in have:
            continue
        alias = addresses.make_alias(player["name"], taken)
        taken.append(alias)
        plan.append((player["id"], player["name"], alias))
    if not plan:
        return []
    return storage.add_player_contacts(team_id, plan)


def team_addresses(directory: Dict[str, Any], domain: Optional[str] = None) -> Dict[str, str]:
    """The team's addresses in the preferred spelling, plus the ``<name>`` /
    ``<event>`` patterns and, with a base domain, ``apex``: ``cudo@<base>``,
    the shortest way to reach everyone (accepted in either style)."""
    slug = directory["slug"]
    out = {kind: preferred_address(kind, slug) for kind in LIST_ORDER}
    out.update(address_patterns(slug))
    base = getattr(config, "MAIL_BASE_DOMAIN", "")
    if base:
        out["apex"] = addresses.apex_address(slug, base)
    return out


def list_members_view(kind: str, contacts: List[Dict[str, Any]], alias: Optional[str] = None,
                      event: Optional[Dict[str, Any]] = None, blocked=None) -> List[Dict[str, Any]]:
    """Who a list currently delivers to, for the admin screen. ``blocked``
    are the addresses that get none of the team's mail (policy.team_blocked)."""
    from . import policy
    expanded = policy.recipients_for(kind, contacts, alias=alias, event=event, blocked=blocked) or []
    return [{"id": c["id"], "name": c["name"], "email": c["email"], "kind": c["kind"]} for c in expanded]


def tournament_events(team_id: str) -> List[Dict[str, Any]]:
    """The team's tournament events, newest first, as the event-list form
    offers them: id, name, status and how many players / pickups the event
    roster holds."""
    try:
        events = storage.list_team_events(team_id)
    except (FileNotFoundError, ValueError):
        return []
    out = []
    for e in events:
        roster = e.get("roster") or {}
        out.append({
            "id": e["id"], "name": e.get("name") or e["id"], "status": e.get("status") or "open",
            "playerCount": len(roster.get("playerIds") or []),
            "pickupCount": len(roster.get("pickupPlayers") or []),
        })
    return out


def event_view(directory: Dict[str, Any], event: Dict[str, Any], contacts: List[Dict[str, Any]],
               domain: Optional[str] = None) -> Dict[str, Any]:
    """One event list as the admin screen renders it: the record plus its
    address and who it reaches right now."""
    from . import policy
    marks = policy.team_marks(directory, contacts)
    return {
        **event,
        "contacts": [policy.with_marks(c, marks) for c in event.get("contacts") or []],
        "address": preferred_address("event", directory["slug"], event["slug"]),
        "recipients": list_members_view("event", contacts, event=event, blocked=set(marks)),
    }


def sync_event_roster(team_id: str, mail_event_id: str) -> Dict[str, Any]:
    """Copy the linked tournament event's roster onto the event list: the
    roster players going replace ``playerIds``; each pickup player on the
    tournament roster who is not yet on the list is added by name (no
    address yet — the coach fills those in). Returns ``{playerIds, added}``.

    Raises KeyError for an unknown list, ValueError when it has no linked
    tournament event or that event is gone.
    """
    mail_event = storage.get_mail_event(team_id, mail_event_id)
    if mail_event is None:
        raise KeyError(mail_event_id)
    if not mail_event.get("eventId"):
        raise ValueError("This list is not linked to a tournament event.")
    try:
        event = storage.get_event(mail_event["eventId"])
    except (FileNotFoundError, ValueError):
        raise ValueError("The linked tournament event no longer exists.")
    if event.get("teamId") != team_id:
        raise ValueError("The linked tournament event belongs to another team.")
    roster = event.get("roster") or {}
    on_team = {p["id"] for p in roster_players(team_id)}
    player_ids = [p for p in (roster.get("playerIds") or []) if p in on_team]
    updated = storage.update_mail_event(team_id, mail_event_id, {"playerIds": player_ids})
    have = {c["playerIds"][0] for c in updated["contacts"] if c["kind"] == "player" and c.get("playerIds")}
    added = []
    for pickup in roster.get("pickupPlayers") or []:
        pid = pickup.get("id")
        name = (pickup.get("name") or "").strip()
        if not pid or not name or pid in have:
            continue
        added.append(storage.add_mail_event_contact(team_id, mail_event_id, {
            "kind": "player", "name": name, "playerIds": [pid],
        }))
        have.add(pid)
    return {"playerIds": player_ids, "added": added}


def directory_view(team_id: str) -> Dict[str, Any]:
    """Everything the admin screen renders, in one payload."""
    domain = config.MAIL_DOMAIN
    directory = storage.get_mail_directory(team_id)
    roster = roster_players(team_id)
    members = []
    for membership in storage.get_team_memberships(team_id):
        user = storage.get_user(membership["userId"]) or {}
        members.append({
            "userId": membership["userId"],
            "role": membership.get("role"),
            "displayName": user.get("displayName"),
            "email": (user.get("email") or "").strip().lower() or None,
        })
    members.sort(key=lambda m: ((m["displayName"] or m["email"] or "").lower()))

    if directory is None:
        return {
            "configured": False,
            **spelling_view(""),
            "transport": getattr(config, "MAIL_TRANSPORT", "none"),
            "inboundEnabled": config.mail_inbound_enabled(),
            "roster": roster,
            "members": members,
            "coaches": derived_coach_contacts(team_id),
        }

    contacts = effective_contacts(team_id, directory)
    directory_emails = {e for c in contacts for e in (c.get("emails") or [])}
    for member in members:
        member["inDirectory"] = bool(member["email"] and member["email"] in directory_emails)
    alias_by_player = {c["playerIds"][0]: c for c in directory["contacts"]
                       if c["kind"] == "player" and c.get("playerIds")}
    roster_out = []
    for player in roster:
        contact = alias_by_player.get(player["id"])
        roster_out.append({
            **player,
            "contactId": contact["id"] if contact else None,
            "alias": contact["alias"] if contact else None,
            "address": preferred_address("player", directory["slug"], contact["alias"]) if contact else None,
        })

    from . import policy
    marks = policy.team_marks(directory, contacts)
    blocked = set(marks)
    lists = {}
    for kind in LIST_ORDER:
        settings = dict(directory["lists"].get(kind) or {})
        settings["address"] = preferred_address(kind, directory["slug"])
        settings["recipients"] = list_members_view(kind, contacts, blocked=blocked)
        lists[kind] = settings
    player_settings = dict(directory["lists"].get("player") or {})
    player_settings["address"] = address_patterns(directory["slug"])["playerPattern"]
    lists["player"] = player_settings
    events = [event_view(directory, e, contacts, domain) for e in directory.get("events") or []]

    return {
        "configured": True,
        **spelling_view(directory["slug"]),
        "transport": getattr(config, "MAIL_TRANSPORT", "none"),
        "inboundEnabled": config.mail_inbound_enabled(),
        "teamId": team_id,
        "slug": directory["slug"],
        "displayName": directory["displayName"],
        "addresses": team_addresses(directory, domain),
        "lists": lists,
        # A coach comes from the team's members and is no entry to clear a
        # mark on; the entry that has the mark shows it.
        "contacts": [c if c.get("derived") else policy.with_marks(c, marks) for c in contacts],
        "roster": roster_out,
        "members": members,
        "events": events,
        "tournamentEvents": tournament_events(team_id),
        "quarantineCount": len(storage.list_mail_quarantine(team_id)),
        "createdAt": directory.get("createdAt"),
        "updatedAt": directory.get("updatedAt"),
    }


# How the per-recipient list is ordered: what needs a look comes first.
_DELIVERY_ORDER = {"bounced": 0, "complaint": 0, "rejected": 0, "delayed": 1, "pending": 2, "delivered": 3}


def delivery_view(team_id: str, log_id: str) -> Optional[Dict[str, Any]]:
    """Per-recipient delivery for one activity-log row, for the admin screen.

    None when the row does not exist. ``tracked`` is False for a row that is
    not a tracked send (older than tracking or its retention, or not a relay
    at all); otherwise the row's recipients as
    ``storage.mail_delivery_status`` reports them, each with the contacts
    that carry the address today (``contacts``: name, kind, player names),
    problems first and the slowest deliveries ahead of the quick ones.
    """
    from . import policy
    entry = next((e for e in storage.read_mail_log(team_id, limit=5000) if e.get("id") == log_id), None)
    if entry is None:
        return None
    out: Dict[str, Any] = {"logId": log_id, "list": entry.get("list"), "subject": entry.get("subject") or "",
                           "at": entry.get("at"), "tracked": False}
    status = storage.mail_delivery_status(team_id, entry)
    if status is None:
        return out
    directory = storage.get_mail_directory(team_id) or {}
    event_contacts = [c for ev in directory.get("events") or [] for c in ev.get("contacts") or []]
    names = {p["id"]: p["name"] for p in roster_players(team_id)}
    names.update({c["playerIds"][0]: c["name"] for c in event_contacts
                  if c.get("kind") == "player" and c.get("playerIds")})
    carriers: Dict[str, List[Dict[str, Any]]] = {}
    for c in effective_contacts(team_id, directory) + event_contacts:
        for address in policy.contact_addresses(c):
            carriers.setdefault(address, []).append({
                "name": c["name"],
                "kind": c["kind"],
                "playerNames": [] if c.get("kind") == "player"
                else [names.get(pid, pid) for pid in (c.get("playerIds") or [])],
            })
    for row in status["recipients"]:
        row["contacts"] = carriers.get(row["email"], [])
    status["recipients"].sort(key=lambda r: (
        _DELIVERY_ORDER.get(r["status"], 9), -(r["seconds"] or 0),
        (r["contacts"][0]["name"] if r["contacts"] else r["email"]).lower()))
    out.update(status, tracked=True)
    return out


def lookup_address(team_id: str, email: str) -> Dict[str, Any]:
    """Why one address can (or cannot) post to and receive from each list.

    The answer the admin screen gives when a coach types an address into
    the directory search: which contacts carry it (and whether it is their
    first address or a later one, which is how a parent entered as a second
    address on their partner's card stays invisible in a long list), what
    the relay would do with mail from it, and which lists deliver to it.
    Computed with the relay's own rules (policy.find_contacts_by_email,
    may_post, recipients_for) so the screen can never disagree with what
    the relay actually does.
    """
    from . import policy
    email = addresses.normalize_email(email)
    directory = storage.get_mail_directory(team_id)
    if directory is None:
        return {"email": email, "configured": False}
    domain = config.MAIL_DOMAIN
    contacts = effective_contacts(team_id, directory)
    names = {p["id"]: p["name"] for p in roster_players(team_id)}

    carriers = [c for c in contacts if email in policy.contact_addresses(c)]
    # An address with a hard bounce or a complaint on record gets none of the
    # team's mail, whichever of its entries the mark is kept on.
    blocked = policy.team_blocked(directory, contacts)
    active = policy.find_contacts_by_email(contacts, email)
    sender_kinds = sorted({c["kind"] for c in active})
    out_contacts = []
    for c in carriers:
        held = policy.contact_addresses(c)
        out_contacts.append({
            "id": c["id"],
            "name": c["name"],
            "kind": c["kind"],
            "status": c.get("status", "active"),
            "derived": bool(c.get("derived")),
            "addressIndex": held.index(email) + 1,
            "addressCount": len(held),
            "playerNames": [names.get(pid, pid) for pid in (c.get("playerIds") or [])],
            "alias": c.get("alias"),
            "deliverable": email in policy.deliverable_addresses(c) and email not in blocked,
        })

    lists = directory.get("lists") or {}
    may_post: List[str] = []
    receives: List[str] = []
    for kind in LIST_ORDER:
        settings = lists.get(kind) or {}
        if not settings.get("enabled", kind != "players"):
            continue
        if active and policy.may_post(settings, sender_kinds):
            may_post.append(kind)
        expanded = policy.recipients_for(kind, contacts, blocked=blocked) or []
        if any(e["email"] == email for e in expanded):
            receives.append(kind)

    player_settings = lists.get("player") or {}
    player_addresses = []
    if player_settings.get("enabled", True):
        for c in contacts:
            if c.get("kind") != "player" or not c.get("alias"):
                continue
            expanded = policy.recipients_for("player", contacts, alias=c["alias"], blocked=blocked) or []
            if any(e["email"] == email for e in expanded):
                player_id = (c.get("playerIds") or [None])[0]
                player_addresses.append({
                    "alias": c["alias"],
                    "address": preferred_address("player", directory["slug"], c["alias"]),
                    "playerName": names.get(player_id, player_id),
                })
    may_post_players = bool(active) and player_settings.get("enabled", True) \
        and policy.may_post(player_settings, sender_kinds)

    # Event lists. A pickup player or their parent exists only on an event
    # list, so without this the answer would be "not in the directory" for
    # an address the relay accepts (for that list). Same rules as decide():
    # known senders are the directory plus the event's own contacts, and a
    # poster must also be someone the list reaches.
    events_out = []
    for ev in directory.get("events") or []:
        ev_contacts = list(ev.get("contacts") or [])
        ev_names = dict(names)
        ev_names.update({c["playerIds"][0]: c["name"] for c in ev_contacts
                         if c.get("kind") == "player" and c.get("playerIds")})
        ev_carriers = [c for c in ev_contacts if email in policy.contact_addresses(c)]
        members = policy.event_members(ev, contacts)
        member_addresses = {a for c in members for a in policy.contact_addresses(c)}
        expanded = policy.recipients_for("event", contacts, event=ev, blocked=blocked) or []
        ev_receives = any(e["email"] == email for e in expanded)
        ev_active = policy.find_contacts_by_email(contacts + ev_contacts, email)
        ev_kinds = sorted({c["kind"] for c in ev_active})
        enabled = ev.get("enabled", True)
        ev_may_post = bool(enabled and ev_active and policy.may_post(ev, ev_kinds) and email in member_addresses)
        if not (ev_carriers or ev_receives or ev_may_post):
            continue
        events_out.append({
            "id": ev["id"],
            "name": ev.get("name") or ev.get("slug"),
            "slug": ev.get("slug"),
            "address": preferred_address("event", directory["slug"], ev.get("slug")),
            "enabled": enabled,
            "mayPost": ev_may_post,
            "receives": ev_receives,
            "contacts": [{
                "id": c["id"],
                "name": c["name"],
                "kind": c["kind"],
                "status": c.get("status", "active"),
                "addressIndex": policy.contact_addresses(c).index(email) + 1,
                "addressCount": len(policy.contact_addresses(c)),
                "playerNames": [ev_names.get(pid, pid) for pid in (c.get("playerIds") or [])],
                "deliverable": email in policy.deliverable_addresses(c) and email not in blocked,
            } for c in ev_carriers],
        })

    member = None
    for membership in storage.get_team_memberships(team_id):
        user = storage.get_user(membership["userId"]) or {}
        if (user.get("email") or "").strip().lower() == email:
            member = {"userId": membership["userId"], "role": membership.get("role"),
                      "displayName": user.get("displayName")}
            break

    return {
        "email": email,
        "configured": True,
        "contacts": out_contacts,
        "senderKinds": sender_kinds,
        "mayPost": may_post,
        "mayPostToPlayerAddresses": may_post_players,
        "receives": receives,
        "playerAddresses": player_addresses,
        "events": events_out,
        "member": member,
    }
