"""
Who receives a list message, who may post, and what must never be relayed.

Pure functions over plain dicts so the rules can be unit-tested with fixtures
and never touch disk. A "contact" is the record shape stored by
storage/mail_storage.py, or a derived coach record from mail/directory.py:

    {id, kind, name, email, playerIds, alias, status, optOut, bounce}

The rules, in the order relay.py applies them:

1. Loops. Anything carrying our own list header, a list/bulk precedence, or
   an auto-submitted marker is dropped — that is how two lists (or a
   vacation responder) would otherwise ping-pong forever.
2. Provider verdicts. SES already scanned the message: spam or virus FAIL is
   dropped; a DMARC FAIL (the sender's own domain says "reject this") is
   quarantined even when the address is known, because that is exactly what
   a spoof of a parent's address looks like.
3. Sender. Unknown address → quarantine. Known but the list's post policy
   excludes their kind → quarantine (different reason, so the coach can see
   "Alice's dad tried to post to the coaches list"). Known and allowed, but
   nothing the provider checked ties the message to the address in its From
   line (``sender_check``, asked last) → quarantine too: the From line is
   only what the message says about itself.
4. Recipients. Expanded from the directory, the author included, minus
   opt-outs, minus paused / alumni contacts, minus every address with a hard
   bounce or a complaint on record anywhere in the team, deduplicated by
   address. A list with nobody on it → dropped; one where a mark has taken
   the last address off → quarantine, since a coach can clear the mark.
"""
import re
from collections import defaultdict
from dataclasses import dataclass, field
from email.utils import parseaddr
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Tuple

from .addresses import normalize_email

# Which contact kinds each list delivers to. The per-player alias list is
# computed separately (the player, their guardians, every coach).
DELIVERY_KINDS: Dict[str, frozenset] = {
    "all": frozenset({"coach", "manager", "guardian", "player", "other"}),
    "parents": frozenset({"coach", "manager", "guardian"}),
    "coaches": frozenset({"coach"}),
    "staff": frozenset({"coach", "manager"}),
    "players": frozenset({"coach", "player"}),
}

# A relay to more than this many addresses is almost certainly a directory
# mistake, not a youth team. SESv2 caps a single call at 50 anyway; the
# transport chunks, this just bounds the blast radius.
MAX_RECIPIENTS = 400

BLOCKING_BOUNCES = frozenset({"hard", "complaint"})


@dataclass
class Decision:
    action: str                      # "relay" | "quarantine" | "drop"
    reason: Optional[str] = None     # machine-readable, e.g. "unknown-sender"
    kind: Optional[str] = None       # list kind ("parents", "player", …)
    slug: Optional[str] = None
    alias: Optional[str] = None
    sender: Optional[Dict[str, Any]] = None       # first matching contact
    sender_kinds: List[str] = field(default_factory=list)
    recipients: List[Dict[str, Any]] = field(default_factory=list)
    list_settings: Dict[str, Any] = field(default_factory=dict)
    player: Optional[Dict[str, Any]] = None       # the alias's player contact
    event: Optional[Dict[str, Any]] = None        # the event list record


# ==========================================================================
# 1. Loops
# ==========================================================================

def _is_null_sender(value: Optional[str]) -> bool:
    """True for the SMTP null sender (``<>`` or empty); False when unknown."""
    return value is not None and value.strip().strip("<>").strip() == ""


def _address_in(line: str) -> str:
    """The address in a From line, lowercased; "" when there is none to be
    read (comments in comments, deeper than can be followed)."""
    try:
        return parseaddr(line)[1].strip().lower()
    except Exception:  # noqa: BLE001 — a line that cannot be read must not stop the relay
        return ""


def loop_reason(headers: Mapping[str, str], own_domain: str,
                envelope_from: Optional[str] = None, *,
                is_own: Optional[Callable[[str], bool]] = None,
                forward: bool = False) -> Optional[str]:
    """Return why this message must not be relayed, or None if it may be.

    ``headers`` is a case-insensitive-ish mapping (relay.py passes a dict of
    lowercased header names to their first value). ``envelope_from`` is the
    SMTP MAIL FROM when the caller knows it.

    ``is_own`` decides whether the From address is one of our list
    addresses (the relay passes the resolver, so every spelling counts and a
    system forward such as ``help@`` does not: a coach writing to a list
    from the support identity is a person, not a loop). Without it, the
    check falls back to "any address at ``own_domain``". ``forward`` is the
    system-forward path, which skips the Precedence check: DMARC aggregate
    reports and the like are addressed to ``help@`` and some carry
    ``Precedence: bulk``; our own header and the auto-submitted markers
    still apply, so a vacation responder answering a forward is dropped.

    Two families: our own mail coming back (``loop-*``) and mail no human
    wrote (``auto-*``). The important case of the second is a delivery
    report: a mail server's Delivery Status Notification for a bounce is
    addressed to the message's From, which for relayed mail is the list
    address, so it arrives here looking like a stranger's post. It must be
    dropped, not held: the bounce itself reaches inbound.py as an SES
    notification and is recorded on the contact there.
    """
    lower = {str(k).lower(): (v or "") for k, v in headers.items()}
    if lower.get("x-breakside-list"):
        return "loop-own-header"
    precedence = lower.get("precedence", "").strip().lower()
    if precedence in ("list", "bulk", "junk") and not forward:
        return "loop-precedence"
    auto = lower.get("auto-submitted", "").strip().lower()
    if auto and not auto.startswith("no"):
        return "loop-auto-submitted"
    if lower.get("x-auto-response-suppress") or lower.get("x-autoreply"):
        return "loop-auto-reply"
    content_type = lower.get("content-type", "").lower().replace(" ", "").replace('"', "")
    if content_type.startswith("multipart/report"):
        return "auto-delivery-report" if "report-type=delivery-status" in content_type else "auto-report"
    sender_from = lower.get("from", "")
    sender_addr = _address_in(sender_from)
    if sender_addr.split("@", 1)[0].strip() in ("mailer-daemon", "postmaster"):
        return "auto-mailer-daemon"
    if _is_null_sender(envelope_from) or _is_null_sender(lower.get("return-path")):
        return "auto-null-sender"
    if is_own is not None:
        if sender_addr and is_own(sender_addr):
            return "loop-own-address"
    elif own_domain and f"@{own_domain.lower()}" in sender_from.lower():
        return "loop-own-address"
    return None


# ==========================================================================
# 2. Provider verdicts
# ==========================================================================

def verdict_reason(verdicts: Optional[Mapping[str, str]]) -> Optional[tuple]:
    """``(action, reason)`` when SES's scan says stop, else None.

    Keys are ``spam``, ``virus``, ``spf``, ``dkim``, ``dmarc``; values the
    SES status words (PASS / FAIL / GRAY / PROCESSING_FAILED). GRAY means
    "no policy published", which is most school districts, and is fine.
    """
    if not verdicts:
        return None
    upper = {k.lower(): str(v or "").upper() for k, v in verdicts.items()}
    if upper.get("virus") == "FAIL":
        return ("drop", "virus")
    if upper.get("spam") == "FAIL":
        return ("drop", "spam")
    if upper.get("dmarc") == "FAIL":
        return ("quarantine", "dmarc-fail")
    if upper.get("spf") == "FAIL" and upper.get("dkim") == "FAIL":
        return ("quarantine", "auth-fail")
    return None


def domain_of(address: Optional[str]) -> str:
    """The domain of an address (``<a@B.example.>`` → ``b.example``), or ""."""
    return (address or "").strip().strip("<>").rpartition("@")[2].strip().rstrip(".").lower()


def domains_align(a: str, b: str) -> bool:
    """Whether two mail domains count as one sender: the same domain, or one
    a subdomain of the other (``mail.school.example`` and
    ``school.example``), the shorter having at least two labels.

    This is DMARC's relaxed alignment without the public-suffix list, which
    this server does not carry: it is the same answer except for a domain
    whose subdomains belong to different owners.
    """
    a, b = (a or "").strip(".").lower(), (b or "").strip(".").lower()
    if not a or not b:
        return False
    if a == b:
        return True
    short, long_ = (a, b) if len(a) < len(b) else (b, a)
    return "." in short and long_.endswith("." + short)


def sender_check(verdicts: Optional[Mapping[str, str]], *, from_address: Optional[str],
                 envelope_from: Optional[str] = None, dkim_domains: Iterable[str] = (),
                 plain: bool = True) -> Optional[str]:
    """Whether the provider's checks tie a message to the address in its From
    line: ``pass``, ``fail``, ``unverified``, or None when there are no
    checks to go by (a message fed in by hand, a deployment that does not
    scan).

    The From line is what a message says about itself, and it is what decides
    who may post. So a list post is relayed in its sender's name only on a
    ``pass``:

    - DMARC PASS: the sender's own domain publishes a policy and the message
      meets it.
    - or SPF PASS and the envelope sender's domain is the From domain
      (``domains_align``): the sending server may send for that domain.
    - or DKIM PASS, with exactly one signature on the message, made by the
      From domain. The provider says only that *a* signature verified; with
      one signature there is no doubt which. A signature whose domain cannot
      be read here is a signature all the same, and counts.

    ``fail`` is what ``verdict_reason`` already holds: a DMARC FAIL, or SPF
    and DKIM both FAIL. Everything else is ``unverified``: a domain that
    publishes nothing and a message nothing vouches for, a check the
    provider could not run, and a message whose headers are not ``plain``.
    The checks are about the message as the provider read it, and only plain
    headers, with one address in the From line, are read alike by everyone
    (``rewrite.plain_author``; the caller says whether that reading gave
    ``from_address``).
    """
    if not verdicts:
        return None
    status = {str(k).lower(): str(v or "").upper() for k, v in verdicts.items()}
    if not any(key in status for key in ("spf", "dkim", "dmarc")):
        return None
    spf, dkim, dmarc = status.get("spf", ""), status.get("dkim", ""), status.get("dmarc", "")
    if dmarc == "FAIL" or (spf == "FAIL" and dkim == "FAIL"):
        return "fail"
    from_domain = domain_of(from_address)
    if not from_domain or not plain:
        return "unverified"
    if dmarc == "PASS":
        return "pass"
    if spf == "PASS" and domains_align(domain_of(envelope_from), from_domain):
        return "pass"
    signed_by = list(dkim_domains)
    if dkim == "PASS" and len(signed_by) == 1 and domains_align(signed_by[0], from_domain):
        return "pass"
    return "unverified"


# Endings under a country's domain that many share and nobody has: each of the
# schools under co.uk, on.ca or k12.ma.us is a holder of its own. The two
# letters under us and ca are states and provinces.
_SHARED_ENDING_RE = re.compile(
    r"(?:ac|ad|co|com|ed|edu|go|gob|gov|gv|k12|lg|mil|ne|net|nhs|or|org|sch)\.[a-z]{2}|(?:k12\.)?[a-z]{2}\.(?:us|ca)")


def _holder(domain: str) -> str:
    """The part of a domain name that belongs to one holder: the last two
    labels, and one more for as long as they are an ending that many share
    (``_SHARED_ENDING_RE``)."""
    labels = domain.split(".")
    keep = 2
    while keep < len(labels) and _SHARED_ENDING_RE.fullmatch(".".join(labels[-keep:])):
        keep += 1
    return ".".join(labels[-keep:])


def answering_domain(verdicts: Optional[Mapping[str, str]], check: Optional[str], *,
                     from_address: Optional[str], envelope_from: Optional[str] = None,
                     dkim_domains: Iterable[str] = ()) -> str:
    """The domain that answers for a message, without the names of its
    hosts (``_holder``); "" when the provider's checks name none.

    That is not who wrote the message (``sender_check``) but who let it be
    sent: the domain in the From line when the check ties the message to it,
    else the one whose servers sent it (SPF) or that signed it (DKIM, with
    one signature on the message). Mail that somebody sends under many names
    has one such domain, or none (``gives_way``); and mail that one person
    writes with one mail service has the same one every time
    (``relay._never_verified``).
    """
    status = {str(k).lower(): str(v or "").upper() for k, v in (verdicts or {}).items()}
    signed_by = list(dkim_domains)
    if check == "pass":
        domain = domain_of(from_address)
    elif status.get("spf") == "PASS" and domain_of(envelope_from):
        domain = domain_of(envelope_from)
    elif status.get("dkim") == "PASS" and len(signed_by) == 1:
        domain = signed_by[0]
    else:
        domain = ""
    return _holder(domain)


def was_unverified(row: Mapping[str, Any]) -> bool:
    """Whether a message on the activity log is one that nothing the
    provider checked tied to its sender, and nothing spoke against. One whose
    headers could be read more than one way (``oddHeaders``) is not: what the
    checks tied it to is not known. A row from before that judgment was kept
    has the verdicts alone, and counts only when none of them is a PASS:
    whom it was for cannot be seen."""
    if "senderCheck" in row:
        return row["senderCheck"] == "unverified" and not row.get("oddHeaders")
    verdicts = {str(k).lower(): str(v or "").upper() for k, v in (row.get("verdicts") or {}).items()}
    return (sender_check(verdicts, from_address=row.get("from")) == "unverified"
            and "PASS" not in (verdicts.get("spf"), verdicts.get("dkim")))


# ==========================================================================
# 3. Senders and posting
# ==========================================================================

def contact_addresses(contact: Mapping[str, Any]) -> List[str]:
    """Every address on a contact, tolerating the pre-2026-09-12 single-``email`` shape."""
    emails = contact.get("emails")
    if isinstance(emails, list):
        return [normalize_email(e) for e in emails if e]
    single = normalize_email(contact.get("email") or "")
    return [single] if single else []


def find_contacts_by_email(contacts: Iterable[Dict[str, Any]], email: str) -> List[Dict[str, Any]]:
    """Every ACTIVE contact carrying this address (a parent-coach matches twice)."""
    email = normalize_email(email)
    if not email:
        return []
    return [
        c for c in contacts
        if email in contact_addresses(c) and c.get("status", "active") == "active"
    ]


def may_post(list_settings: Mapping[str, Any], sender_kinds: Iterable[str]) -> bool:
    policy = list(list_settings.get("postPolicy") or [])
    if "anyone" in policy:
        return True
    return any(kind in policy for kind in sender_kinds)


# ==========================================================================
# 4. Recipients
# ==========================================================================

def _bounce_of(contact: Mapping[str, Any], address: str) -> Optional[Mapping[str, Any]]:
    bounces = contact.get("bounces") if isinstance(contact.get("bounces"), dict) else {}
    legacy = contact.get("bounce") or None
    first = normalize_email(contact.get("email") or "")
    return bounces.get(address) or (legacy if legacy and address == first else None)


def deliverable_addresses(contact: Mapping[str, Any]) -> List[str]:
    """The addresses on a contact that may be sent to right now: the contact
    is active, and the address has no hard bounce or complaint on record."""
    if contact.get("status", "active") != "active":
        return []
    out = []
    for address in contact_addresses(contact):
        record = _bounce_of(contact, address)
        if record and record.get("kind") in BLOCKING_BOUNCES:
            continue
        out.append(address)
    return out


def blocking_marks(contacts: Iterable[Mapping[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """``{address: mark}`` for every address with a hard bounce or a
    complaint on record on any of ``contacts``, whatever that contact's
    status."""
    marks: Dict[str, Dict[str, Any]] = {}
    for contact in contacts:
        for address in contact_addresses(contact):
            record = _bounce_of(contact, address)
            if record and record.get("kind") in BLOCKING_BOUNCES:
                marks.setdefault(address, record)
    return marks


def blocked_addresses(contacts: Iterable[Mapping[str, Any]]) -> set:
    """The addresses of ``blocking_marks``."""
    return set(blocking_marks(contacts))


def team_marks(directory: Mapping[str, Any], contacts: Iterable[Mapping[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """``{address: mark}`` for every address a team's mail is not sent to
    because of a hard bounce or a complaint: one marked on any of
    ``contacts`` or on a contact of any of the directory's event lists. It
    is the address that failed or complained, so it gets none of the team's
    mail, whichever entry it also stands on (a coach's own address, a second
    contact, another event)."""
    everyone = list(contacts) + [c for e in directory.get("events") or [] for c in e.get("contacts") or []]
    return blocking_marks(everyone)


def team_blocked(directory: Mapping[str, Any], contacts: Iterable[Mapping[str, Any]]) -> set:
    """The addresses of ``team_marks``."""
    return set(team_marks(directory, contacts))


def with_marks(contact: Mapping[str, Any], marks: Mapping[str, Dict[str, Any]]) -> Dict[str, Any]:
    """The contact as a coach is shown it: with the mark of each of its
    addresses that gets no mail (``team_marks``), also where the mark is
    kept on another entry that has the same address."""
    own = dict(contact.get("bounces") or {})
    for address in contact_addresses(contact):
        if address in marks and (_bounce_of(contact, address) or {}).get("kind") not in BLOCKING_BOUNCES:
            own[address] = marks[address]
    return {**contact, "bounces": own}


def deliverable(contact: Mapping[str, Any]) -> bool:
    return bool(deliverable_addresses(contact))


def _expand(contacts: Iterable[Dict[str, Any]], blocked: Iterable[str] = ()) -> List[Dict[str, Any]]:
    """One delivery entry per deliverable address: the contact's fields with
    ``email`` set to that one address, deduplicated across contacts.

    ``blocked`` are addresses that get no mail whichever contact carries
    them. A mark is kept on the stored contact, and the same address can
    stand on a second entry that has none (a coach, taken from the team's
    members, who is also a parent in the directory): it is the address that
    failed, so it is left out of every entry.
    """
    seen = set(blocked)
    out = []
    for c in contacts:
        for address in deliverable_addresses(c):
            if address in seen:
                continue
            seen.add(address)
            out.append({**c, "email": address})
    return out


def find_player_contact(contacts: Iterable[Dict[str, Any]], alias: str) -> Optional[Dict[str, Any]]:
    for c in contacts:
        if c.get("kind") == "player" and c.get("alias") == alias:
            return c
    return None


def event_members(event: Mapping[str, Any], contacts: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Everyone an event list reaches, before opt-outs and deliverability:
    every coach and manager, the roster players going (their own contact
    and their guardians), and the event's own contacts — pickup players
    and their guardians, who exist only on this list."""
    contacts = list(contacts)
    going = set(event.get("playerIds") or [])
    chosen = [c for c in contacts if c.get("kind") in ("coach", "manager")]
    chosen += [c for c in contacts if c.get("kind") == "player"
               and (c.get("playerIds") or [None])[0] in going]
    chosen += [c for c in contacts if c.get("kind") == "guardian"
               and any(p in going for p in (c.get("playerIds") or []))]
    chosen += list(event.get("contacts") or [])
    return chosen


def members_of(kind: str, contacts: Iterable[Dict[str, Any]], *, alias: Optional[str] = None,
               event: Optional[Mapping[str, Any]] = None) -> Optional[List[Dict[str, Any]]]:
    """The contacts a list is for, opt-outs taken off, whatever their status
    and whether or not their addresses can be sent to. None when there is no
    such list (a player alias nobody has)."""
    contacts = list(contacts)
    if kind == "event":
        return None if event is None else event_members(event, contacts)
    if kind == "player":
        player = find_player_contact(contacts, alias or "")
        if player is None:
            return None
        player_id = (player.get("playerIds") or [None])[0]
        chosen = [player]
        chosen += [c for c in contacts if c.get("kind") == "guardian" and player_id in (c.get("playerIds") or [])]
        chosen += [c for c in contacts if c.get("kind") == "coach"]
        opt_key = "player"
    else:
        kinds = DELIVERY_KINDS.get(kind)
        if kinds is None:
            return None
        chosen = [c for c in contacts if c.get("kind") in kinds]
        opt_key = kind
    return [c for c in chosen if opt_key not in (c.get("optOut") or [])]


def recipients_for(kind: str, contacts: Iterable[Dict[str, Any]], *,
                   alias: Optional[str] = None,
                   event: Optional[Mapping[str, Any]] = None,
                   blocked: Optional[Iterable[str]] = None) -> Optional[List[Dict[str, Any]]]:
    """Expand a list into deliverable, deduplicated contacts.

    Returns None when a player alias does not exist (the caller quarantines
    or drops). Each entry is a contact with ``email`` set to ONE of its
    addresses (a contact with two addresses yields two entries). The same
    expansion serves the "who's on this list" view in the admin screen.
    ``event`` is the event list record for ``kind == "event"``. ``blocked``
    are the addresses that get none of the team's mail (``team_blocked``);
    left out, they are worked out from the contacts given.
    """
    contacts = list(contacts)
    chosen = members_of(kind, contacts, alias=alias, event=event)
    if chosen is None:
        return None
    if blocked is None:
        blocked = blocked_addresses(contacts + list((event or {}).get("contacts") or []))
    return _expand(chosen, blocked)


# ==========================================================================
# The decision
# ==========================================================================

def decide(directory: Mapping[str, Any], kind: str, alias: Optional[str],
           sender_email: str, contacts: Iterable[Dict[str, Any]], *,
           force: bool = False) -> Decision:
    """Apply rules 3–4 for one list address. Rules 1–2 need the raw headers
    and verdicts, which relay.py checks before calling this.

    ``force`` is the quarantine-release path: the coach has looked at the
    message, so the sender allow-list and the post policy are skipped. List
    enablement and recipient expansion still apply.
    """
    contacts = list(contacts)
    lists = directory.get("lists") or {}
    event = None
    if kind == "event":
        event = next((e for e in directory.get("events") or [] if e.get("slug") == alias), None)
        settings = event or {}
    else:
        settings = lists.get(kind) or {}
    decision = Decision(action="drop", kind=kind, slug=directory.get("slug"),
                        alias=alias, list_settings=settings, event=event)

    if kind == "event" and event is None:
        decision.reason = "unknown-list"
        return decision

    if not settings.get("enabled", kind != "players"):
        decision.action = "quarantine"
        decision.reason = "list-disabled"
        return decision

    # Pickup players and their guardians can write to their event's list
    # (and nothing else): the sender lookup covers them for that list only.
    known = contacts + list(event.get("contacts") or []) if event else contacts
    matches = find_contacts_by_email(known, sender_email)
    decision.sender = matches[0] if matches else None
    decision.sender_kinds = sorted({m["kind"] for m in matches})

    if not force:
        if not matches:
            decision.action = "quarantine"
            decision.reason = "unknown-sender"
            return decision
        if event is not None:
            # On the list, or not: a parent whose player is not going does
            # not post to the trip's logistics, however well they mean it.
            member_addresses = {a for c in event_members(event, contacts) for a in contact_addresses(c)}
            if normalize_email(sender_email) not in member_addresses:
                decision.action = "quarantine"
                decision.reason = "not-on-event"
                return decision
        if not may_post(settings, decision.sender_kinds):
            decision.action = "quarantine"
            decision.reason = "not-allowed-to-post"
            return decision

    expanded = recipients_for(kind, contacts, alias=alias, event=event,
                              blocked=team_blocked(directory, contacts))
    if expanded is None:
        decision.action = "quarantine" if kind == "player" else "drop"
        decision.reason = "unknown-alias" if kind == "player" else "unknown-list"
        return decision
    if kind == "player":
        decision.player = find_player_contact(contacts, alias or "")

    # Everyone on the list gets the relay, the author included — the same as
    # any mailing list. The author's own copy is what confirms delivery and
    # keeps the thread whole for someone reading forwarded mail elsewhere;
    # Gmail folds it into the Sent copy by Message-ID, so Gmail users never
    # see it twice. (2.1.1 dropped the author's copy at every address they
    # held, which meant a parent who is also a coach never saw their own
    # posts at all.)
    recipients = list(expanded)
    if len(recipients) > MAX_RECIPIENTS:
        decision.action = "quarantine"
        decision.reason = "too-many-recipients"
        return decision

    decision.recipients = recipients
    if recipients:
        decision.action, decision.reason = "relay", None
    elif any(contact_addresses(c) for c in members_of(kind, contacts, alias=alias, event=event) or []
             if c.get("status", "active") == "active"):
        # There are people on the list, and every address they have failed or
        # complained. The message waits for a coach, who sees it in the app
        # whatever becomes of mail, and can clear a mark and deliver it.
        decision.action, decision.reason = "quarantine", "no-working-address"
    else:
        decision.action, decision.reason = "drop", "no-recipients"
    return decision


# ==========================================================================
# Held mail when there is no room for more
# ==========================================================================

def sender_standing(known: Any, check: Optional[str]) -> str:
    """How a team stands to the sender of a message that does not go out:
    ``member`` when they are in its directory and nothing puts in doubt that
    the message is theirs, ``named`` when the message only says that it is
    theirs, ``stranger`` otherwise."""
    if not known:
        return "stranger"
    return "member" if check in (None, "pass") else "named"


def held_standing(held: Mapping[str, Any]) -> str:
    """``sender_standing`` of a held message."""
    known = held.get("knownSender")
    if known is None:                      # held before this was kept with it
        known = held.get("reason") not in ("unknown-sender", "dmarc-fail", "auth-fail")
    return sender_standing(known, held.get("senderCheck"))


def gives_way(there: Iterable[Dict[str, Any]], new: Dict[str, Any],
              full: Callable[[List[Dict[str, Any]]], str]) -> Optional[List[Dict[str, Any]]]:
    """Which held messages are discarded so that ``new`` can be held; None
    when it is the new one that is not to be kept. ``full`` says what there
    is no room for with the given ones gone: one more message ("number"),
    this many bytes ("size"), or "" when the new one fits.

    Whoever fills the room makes the room. A member's message
    (``sender_standing``) stays while there is another to go. Of the others,
    those with one origin are weighed together: the domain that answers for
    them (``answering_domain``, kept with a held message as ``sentBy``), else
    the address they give if it is one in the directory, else none, which is
    an origin like the others. From the origin with the most messages, or the
    most bytes where it is those that are too many, the address with the most
    loses its oldest message, and so on until there is room. So however much
    one sender, or nobody in particular, sends a team, the message of
    somebody else is still there for its coaches to see, a large one too as
    long as there is room for its size.
    """
    left = []
    for held in sorted(there, key=lambda held: held.get("at") or "") + [new]:
        standing, address = held_standing(held), held.get("from") or ""
        origin = address if standing != "stranger" else ""
        if standing != "member":
            origin = held.get("sentBy") or origin
        left.append((held, standing == "member", origin, address))
    going: List[Dict[str, Any]] = []
    while (of_what := full(going)):
        others = [entry for entry in left if not entry[1]] or left
        takes: Dict[Any, int] = defaultdict(int)
        for held, _, origin, address in others:
            much = 1 if of_what == "number" else int(held.get("size") or 0)
            takes[origin] += much
            takes[origin, address] += much
        first = max(others, key=lambda entry: (takes[entry[2]], takes[entry[2], entry[3]]))
        if first[0] is new:
            return None
        going.append(first[0])
        left = [entry for entry in left if entry is not first]
    return going
