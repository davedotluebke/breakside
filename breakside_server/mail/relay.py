"""
The relay: raw MIME in, decisions + sends + log lines out.

Used by the SQS poller (mail/inbound.py), the quarantine release endpoint,
and the dev-only inbound endpoint. Everything that decides is in policy.py
and rewrite.py; this module wires them to storage and the transport.
"""
import logging
import re
import textwrap
import threading
import time
from collections import OrderedDict, defaultdict, deque
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from email.utils import getaddresses
from urllib.parse import quote
from typing import Any, Deque, Dict, List, Optional, Sequence, Tuple

from ._shared import config, storage
from . import addresses, directory as directory_mod, limits, policy, rewrite
from .transport import TransportError, get_transport, send_batches

logger = logging.getLogger(__name__)

# Coaches get at most this many "a message was held" notices per team per
# hour. A spam wave against a published address must not become a spam wave
# against the coaches; the held messages are all still in the queue. The
# last notice of an hour says that it is the last, and the next one that is
# sent says how many messages were held in between without one.
NOTIFY_MAX_PER_HOUR = 5
_notify_times: Dict[str, Deque[float]] = defaultdict(deque)
_unannounced: Dict[str, int] = defaultdict(int)
# When a team's coaches were last told that its held mail is full: once a day.
_told_full: Dict[str, float] = {}
_notify_lock = threading.Lock()
# When each team's log took a line for a message that did not go out, by
# whose it was (config.MAIL_MAX_UNSENT_ROWS_DAILY).
_unsent_rows: Dict[Tuple[str, str], Deque[float]] = defaultdict(deque)
# What only this process knows of what it has sent, kept for a day at most
# and gone with a restart: the forwards it has made (nothing else records
# one), and the list sends whose record storage would not take. A message
# the queue hands over again finds them here.
_REMEMBER_SECONDS = 86400
_REMEMBER_MOST = 500
_forwarded: "OrderedDict[Tuple[str, str], float]" = OrderedDict()             # (message, forward) → when
_unrecorded: "OrderedDict[Tuple[str, str], Dict[str, Any]]" = OrderedDict()   # (team, message) → when, sends
_memory_lock = threading.Lock()


def _forget_old(now: float) -> None:
    """Drop what is past its day, and the oldest beyond ``_REMEMBER_MOST``.
    Called with ``_memory_lock`` held."""
    while _forwarded and (len(_forwarded) > _REMEMBER_MOST
                          or next(iter(_forwarded.values())) <= now - _REMEMBER_SECONDS):
        _forwarded.popitem(last=False)
    while _unrecorded and (len(_unrecorded) > _REMEMBER_MOST
                           or next(iter(_unrecorded.values()))["at"] <= now - _REMEMBER_SECONDS):
        _unrecorded.popitem(last=False)


class ReleaseRefused(Exception):
    """A held message that cannot be delivered as things stand. The text is
    for the coach who asked; the message stays held."""


@dataclass
class RelayResult:
    address: str
    team_id: Optional[str]
    action: str                       # relay | quarantine | drop
    reason: Optional[str] = None
    recipients: int = 0
    message_id: Optional[str] = None
    quarantine_id: Optional[str] = None
    log_id: Optional[str] = None

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _base_domain() -> str:
    return getattr(config, "MAIL_BASE_DOMAIN", "") or ""


def _resolve(local: str, domain: str, slugs, event_locals) -> Optional[addresses.Target]:
    return addresses.resolve(local, domain, list_domain=config.MAIL_DOMAIN, base_domain=_base_domain(),
                             slugs=slugs, event_locals=event_locals, forwards=config.mail_forwards())


def _is_list_address(slugs, event_locals):
    """For the loop guard: does this From address name one of our lists, in
    any spelling? A system forward (``help@``) is deliberately not one."""
    def check(addr: str) -> bool:
        local, dom = addresses.split_address(addr)
        target = _resolve(local, dom, slugs, event_locals) if dom else None
        return target is not None and target.kind != "forward"
    return check


def target_addresses(msg, envelope_recipients: Optional[Sequence[str]]) -> List[Tuple[str, str]]:
    """``(local, domain)`` pairs at our domains this message was addressed
    to: the list domain, the base domain and its subdomains.

    SES hands us the envelope recipients, which is authoritative (a Bcc to a
    list shows up there and nowhere in the headers). The header scan is the
    fallback for the dev endpoint and for releases from quarantine.
    """
    found: List[Tuple[str, str]] = []

    def add(addr: str) -> None:
        local, dom = addresses.split_address(addr)
        dom = dom.rstrip(".")
        if local and addresses.is_our_domain(dom, list_domain=config.MAIL_DOMAIN, base_domain=_base_domain()) \
                and (local, dom) not in found:
            found.append((local, dom))

    for addr in envelope_recipients or []:
        add(addr)
    if not found:
        values = []
        for header in ("To", "Cc", "Delivered-To", "X-Original-To"):
            try:
                values.extend(str(v) for v in msg.get_all(header, []) if v is not None)
            except Exception:  # noqa: BLE001 — a header the mail library cannot read names no list
                continue
        try:
            named = getaddresses(values)
        except Exception:  # noqa: BLE001 — comments in comments, deeper than can be followed
            named = []
        for _name, addr in named:
            add(addr)
    return found


def _log(team_id: str, entry: Dict[str, Any]) -> str:
    return storage.append_mail_log(team_id, entry)["id"]


def _log_unsent(team_id: str, action: str, entry: Dict[str, Any], *, standing: str) -> Optional[str]:
    """Write the log line of a message that did not go out (``quarantined``
    or ``dropped``), and answer its id; None, and a line in the journal
    only, once the team's log has had its day's share of such lines for
    senders of that ``standing`` (``config.MAIL_MAX_UNSENT_ROWS_DAILY``)."""
    most = config.MAIL_MAX_UNSENT_ROWS_DAILY
    now = time.time()
    with _notify_lock:
        rows = _unsent_rows[(team_id, standing)]
        while rows and rows[0] <= now - 86400:
            rows.popleft()
        full = bool(most) and len(rows) >= most
        if not full:
            rows.append(now)
    if full:
        logger.info("mail: %s message to %s from %s (%s); the team's log has its day's share of such lines",
                    action, entry.get("list"), addresses.mask_address(entry.get("from")), entry.get("reason"))
        return None
    return _log(team_id, {**entry, "action": action, "recipients": 0})


@dataclass
class _Inbound:
    """One received message, read once."""
    raw: bytes
    msg: Any
    author_name: str
    author_email: str
    headers: Dict[str, str]
    subject: str
    message_id: str
    envelope_from: Optional[str]
    verdicts: Optional[Dict[str, str]]
    source: str
    plain: bool                       # rewrite.plain_author found the same author
    check: Optional[str]              # policy.sender_check
    sent_by: str                      # policy.answering_domain
    key: str                          # rewrite.message_key
    headers_too_long: bool = False    # only the beginning of them was read


# Of headers without end (rewrite.headers_too_long) this much is read: enough
# to say on the team's log what it was that was dropped.
_HEADERS_LOOKED_AT = 16 * 1024


def _read(raw: bytes, *, envelope_from: Optional[str], verdicts: Optional[Dict[str, str]],
          source: str) -> _Inbound:
    too_long = rewrite.headers_too_long(raw)
    read = raw[:_HEADERS_LOOKED_AT] if too_long else raw
    msg = rewrite.parse_message(read)
    author_name, author_email = rewrite.sender_of(msg)
    if len(author_email) > addresses.ADDRESS_MAX:
        # What a message gives as its sender is kept on the team's log and
        # shown to its coaches; a From line can be as long as the message.
        author_email = ""
    plain = bool(author_email) and rewrite.plain_author(read) == author_email
    if author_email and verdicts and not plain:
        logger.info("mail: the headers of a message from %s can be read more than one way; "
                    "the checks are not taken to be about that address", addresses.mask_address(author_email))
    if envelope_from is not None:
        envelope_from = addresses.one_line(envelope_from)
    given = dict(from_address=author_email, envelope_from=envelope_from, dkim_domains=rewrite.dkim_domains(msg))
    check = policy.sender_check(verdicts, plain=plain, **given)
    return _Inbound(
        raw=raw, msg=msg,
        author_name=author_name[:200], author_email=author_email,
        headers=rewrite.header_map(msg),
        subject=rewrite.header_text(msg, "Subject")[:200],
        message_id=rewrite.header_text(msg, "Message-ID")[:200],
        envelope_from=envelope_from, verdicts=verdicts, source=source,
        plain=plain, check=check, sent_by=policy.answering_domain(verdicts, check, **given),
        key=rewrite.message_key(raw, msg, author_email), headers_too_long=too_long,
    )


@dataclass
class _Plan:
    """What is to become of a message at one list, before anything is sent,
    held or written."""
    action: str                           # relay | quarantine | drop
    reason: Optional[str]
    decision: Optional[policy.Decision]
    base_entry: Dict[str, Any]
    contacts: List[Dict[str, Any]]
    todo: int = 0                         # addresses that do not have the message yet


def _reserved(directory: Dict[str, Any]) -> int:
    """How many addresses the team may send to in a day whatever all teams
    together have sent (``limits.over``): ``config.MAIL_TEAM_RESERVED_DAILY``,
    once its lists have been set up for the days
    ``config.MAIL_TEAM_RESERVED_AFTER_DAYS`` asks for."""
    try:
        age = datetime.now(timezone.utc) - datetime.fromisoformat(directory["createdAt"])
    except (KeyError, TypeError, ValueError):
        return 0
    return config.MAIL_TEAM_RESERVED_DAILY if age >= timedelta(days=config.MAIL_TEAM_RESERVED_AFTER_DAYS) else 0


def _never_verified(inb: _Inbound, team_id: str) -> bool:
    """Whether a message that no check ties to its sender is like all of
    their mail in that: the last few messages from the address that went out
    on the team's lists were tied to nothing either
    (``config.MAIL_UNVERIFIED_IN_A_ROW``), and came the same way: the same
    domain answered for them, such as the mail service they are written with,
    or none did (``policy.answering_domain``). For most senders it is not so,
    and such a message stands out. One whose headers can be read more than
    one way is like no other."""
    most = config.MAIL_UNVERIFIED_IN_A_ROW
    if not most or not inb.plain:
        return False
    last = storage.last_mail_from(team_id, inb.author_email, most)
    return len(last) == most and all(
        policy.was_unverified(row) and (row.get("sentBy") or "") == inb.sent_by for row in last)


def _consider(inb: _Inbound, team_id: str, directory: Dict[str, Any], kind: str, alias: Optional[str],
              local: str, *, is_own, force: bool = False, planned: int = 0) -> _Plan:
    """Decide what becomes of ``inb`` at one list of ``team_id``.

    ``force`` is a coach's release of a held message: the coach has looked
    at it, so who sent it is no longer asked (the sender allow-list, the
    post policy, what the provider's checks made of the From line). What
    still applies: the loop check, a spam or virus verdict, whether the list
    is on, and the sending limits. With ``config.MAIL_RELEASE_FAILED_CHECKS``
    set to ``refuse``, a message the provider's checks speak against (the
    "possible spoof" reasons) stays held as well. ``planned`` is how many
    addresses this same message is still to be sent to in this team, so that
    the limits see the whole of it.
    """
    base_entry = {
        "list": local, "kind": kind, "alias": alias,
        "from": inb.author_email or (inb.envelope_from or "")[:addresses.ADDRESS_MAX] or None, "fromName": inb.author_name,
        "subject": inb.subject, "messageId": inb.message_id, "source": inb.source,
        "verdicts": inb.verdicts or None, "senderCheck": inb.check, "sentBy": inb.sent_by or None,
        "messageKey": inb.key,
        **({} if inb.plain else {"oddHeaders": True}),
    }
    if inb.headers_too_long:
        return _Plan("drop", "headers-too-long", None, base_entry, [])
    loop = policy.loop_reason(inb.headers, config.MAIL_DOMAIN, envelope_from=inb.envelope_from, is_own=is_own)
    if loop:
        return _Plan("drop", loop, None, base_entry, [])
    verdict = policy.verdict_reason(inb.verdicts)
    if verdict and verdict[0] == "drop":
        return _Plan("drop", verdict[1], None, base_entry, [])

    # Who gets it, and who may write, depends on who the coaches are. A
    # message is passed on once, so not while one of them may be missing.
    storage.assert_coaches_known(team_id)
    contacts = directory_mod.effective_contacts(team_id, directory)
    if kind == "player" and not force and not policy.find_player_contact(contacts, alias or ""):
        # No player here has the address. ``cudo-states@`` can also be the
        # event list of a team ``cudo`` that nobody can tell of just now, and
        # then it is not for the coaches of ``states`` to review.
        storage.assert_mail_names_known()
    decision = policy.decide(directory, kind, alias, inb.author_email, contacts, force=force)
    if force:
        if verdict and decision.action == "relay" and config.MAIL_RELEASE_FAILED_CHECKS == "refuse":
            decision.action, decision.reason = "quarantine", verdict[1]
    elif verdict and decision.action != "drop":
        # Whatever else the message would be held for, this is what the
        # coaches are to know of it: "unknown sender" alone invites adding
        # the address, and "the list is turned off" turning it on.
        decision.action, decision.reason = "quarantine", verdict[1]
    elif (decision.action == "relay" and inb.check == "unverified"
          and config.MAIL_UNVERIFIED_SENDERS != "relay" and not _never_verified(inb, team_id)):
        decision.action, decision.reason = "quarantine", "unverified-sender"
    todo = 0
    if decision.action == "relay":
        # Whoever has the message from an earlier attempt is not sent it
        # again (_send), so is not counted again either.
        have = _have(team_id, inb.key, [local])
        todo = sum(1 for c in decision.recipients if addresses.normalize_email(c["email"]) not in have)
        wait = limits.over(team_id, inb.author_email, inb.key, todo + planned,
                           reserved=_reserved(directory)) if todo else None
        if wait:
            decision.action, decision.reason = "quarantine", wait
    return _Plan(decision.action, decision.reason, decision, base_entry, contacts, todo)


def process_inbound(raw: bytes, *, envelope_recipients: Optional[Sequence[str]] = None,
                    envelope_from: Optional[str] = None,
                    verdicts: Optional[Dict[str, str]] = None,
                    source: str = "sqs") -> List[RelayResult]:
    """Relay one received message to every list address it was sent to.

    Every spelling of an address (``parents-cudo@team.…``, ``parents@cudo.…``,
    ``cudo@<base>``) resolves to the same list; from here on ``local`` is the
    canonical list-spelling local part, which is what every log row,
    quarantine record and ``X-Breakside-List`` carries, and ``address`` the
    spelling the deployment prefers, which is what goes out as From.

    Safe to run again for the same message (the queue hands a message over
    again when an attempt failed part-way, and now and then for no reason).
    A list whose log shows the message relayed is left alone: nothing is
    sent and nothing is written but a line in the journal (the result says
    ``duplicate``). Where an attempt stopped part-way, the next one sends
    only to the addresses that do not have the message yet (``_send``). And
    a message already held for a list is not held twice (``_quarantine``).

    Raises:
        RecordsUnreadable: Whom one of its addresses is for cannot be told,
            for want of a file that the server cannot read. Nobody on that
            list has it then, and the other addresses have been served. The
            message stays in the queue, and is not dropped: once the file has
            been put right, it goes to that list as well.
            (If it is the directory of one of the teams that is damaged, what
            is raised is what came of reading it. The rest is the same.)
    """
    inb = _read(raw, envelope_from=envelope_from, verdicts=verdicts, source=source)
    slugs = storage.list_mail_slugs()
    event_locals = storage.list_mail_event_locals()
    is_own = _is_list_address(slugs.keys(), event_locals)

    results: List[Optional[RelayResult]] = []
    # Player aliases of one team addressed by the same message are relayed
    # together (see _relay_player_group), so a coach behind every alias gets
    # one copy, not one per player. Their slots in ``results`` are filled in
    # afterwards so the order still follows the envelope.
    pending: Dict[str, List[_PlayerTarget]] = {}
    planned: Dict[str, int] = defaultdict(int)
    seen: set = set()
    cannot_tell: Optional[Exception] = None
    for local_in, dom in target_addresses(inb.msg, envelope_recipients):
        target = _resolve(local_in, dom, slugs.keys(), event_locals)
        if target is None:
            address = f"{local_in}@{dom}"
            try:
                storage.assert_mail_names_known()
            except storage.RecordsUnreadable as exc:
                cannot_tell = exc
                continue
            logger.info("mail: dropped message to unknown address %s from %s", address,
                        addresses.mask_address(inb.author_email))
            results.append(RelayResult(address, None, "drop", "unknown-address"))
            continue
        if target.kind == "forward" and inb.headers_too_long:
            address = f"{target.local}@{_base_domain()}"
            logger.info("mail: dropped forward to %s from %s (headers-too-long)", address,
                        addresses.mask_address(inb.author_email))
            results.append(RelayResult(address, None, "drop", "headers-too-long"))
            continue
        if target.kind == "forward":
            results.append(_forward(raw, target, inb.headers, envelope_from, verdicts,
                                    inb.author_name, inb.author_email, is_own, key=inb.key))
            continue
        kind, slug, alias = target.kind, target.slug, target.alias
        local = target.local
        if (slug, local) in seen:
            # The same list under two spellings on one envelope is one list.
            # Lists of two teams can have one name (mail_storage._index_entry_add).
            continue
        seen.add((slug, local))
        address = directory_mod.preferred_address(kind, slug, alias)
        team_id = slugs[slug]
        try:
            directory = storage.get_mail_directory(team_id)
        except Exception as exc:  # noqa: BLE001 — a damaged directory keeps no other team's mail back
            cannot_tell = exc
            continue
        if directory is None:
            results.append(RelayResult(address, team_id, "drop", "no-directory"))
            continue

        if _logged(team_id, inb.key, local):
            logger.info("mail: %s already has this message from %s; not relayed again", address,
                        addresses.mask_address(inb.author_email))
            results.append(RelayResult(address, team_id, "drop", "duplicate"))
            continue

        try:
            plan = _consider(inb, team_id, directory, kind, alias, local, is_own=is_own, planned=planned[team_id])
        except storage.RecordsUnreadable as exc:
            cannot_tell = exc
            continue
        if plan.action == "relay":
            if kind == "player":
                # Sent after the loop, with the team's other aliases: until
                # then the limits must hear of these addresses from here.
                planned[team_id] += plan.todo
                pending.setdefault(team_id, []).append(
                    _PlayerTarget(len(results), local, directory, plan.decision, plan.base_entry))
                results.append(None)
            else:
                results.append(_relay(inb, team_id, directory, plan.decision, local, plan.base_entry))
        elif plan.action == "quarantine":
            results.append(_quarantine(inb, team_id, directory, plan, local))
        else:
            contacts = plan.contacts or directory_mod.effective_contacts(team_id, directory)
            log_id = _log_unsent(
                team_id, "dropped", {**plan.base_entry, "reason": plan.reason},
                standing=policy.sender_standing(_is_known(plan.decision, contacts, inb.author_email), inb.check))
            results.append(RelayResult(address, team_id, "drop", plan.reason, log_id=log_id))
    for team_id, targets in pending.items():
        grouped = _relay_player_group(inb, team_id, targets)
        for target, result in zip(targets, grouped):
            results[target.index] = result
    if cannot_tell:
        raise cannot_tell
    return [r for r in results if r is not None]


def _forward(raw, target: addresses.Target, headers, envelope_from, verdicts,
             author_name, author_email, is_own, key: str = "") -> RelayResult:
    """Relay a system forward (``help@<base>``) to its one configured recipient.

    Open to any sender — nobody reviews a quarantine for the support address,
    so what SES's scan says to hold (a DMARC failure) is dropped instead —
    with the From rewritten like any list, Reply-To the author and the To
    header untouched, so the recipient's mail client picks its "send as"
    identity from it and a reply comes from the support address as before.
    No List-* headers (``rewrite_message(list_headers=False)``); our own
    ``X-Breakside-List`` marker still catches the mail coming back. There is
    no team, so the only record is the journal line. The send is not
    recorded (``storage.record_mail_sends``), so a bounce of the recipient,
    or a complaint from them, is journal-only as well: it marks no contact,
    in whatever team's lists that address also stands, and never suppresses
    the next forward.

    A message handed over again (``key`` is the relay's name for it) is not
    forwarded again. With no record on disk, that is known for as long as
    the server runs, a day at most (``_forwarded``).
    """
    address = f"{target.local}@{_base_domain()}"
    masked = addresses.mask_address(author_email)
    loop = policy.loop_reason(headers, _base_domain(), envelope_from=envelope_from, is_own=is_own, forward=True)
    if loop:
        logger.info("mail: dropped forward to %s from %s (%s)", address, masked, loop)
        return RelayResult(address, None, "drop", loop)
    verdict = policy.verdict_reason(verdicts)
    if verdict:
        logger.info("mail: dropped forward to %s from %s (%s)", address, masked, verdict[1])
        return RelayResult(address, None, "drop", verdict[1])
    with _memory_lock:
        _forget_old(time.time())
        made_before = bool(key) and (key, target.local) in _forwarded
    if made_before:
        logger.info("mail: %s already has this message from %s; not forwarded again", address, masked)
        return RelayResult(address, None, "drop", "duplicate")
    out = rewrite.rewrite_message(
        raw,
        list_address=address,
        list_display=f"Breakside {target.local.capitalize()}",
        subject_tag="",
        reply_to_mode="author",
        author=(author_name, author_email),
        list_key=target.local,
        list_headers=False,
    )
    try:
        provider_id = get_transport().send(from_addr=address, recipients=[target.forward_to], raw=out)
    except TransportError as exc:
        logger.error("mail: forward %s failed: %s", address, exc)
        raise
    if key:
        with _memory_lock:
            _forwarded[(key, target.local)] = time.time()
    logger.info("mail: forwarded %s from %s", address, masked)
    return RelayResult(address, None, "relay", None, 1, provider_id)


def _team_display(directory: Dict[str, Any]) -> str:
    return directory.get("displayName") or directory["slug"]


def _list_display(directory: Dict[str, Any], decision: policy.Decision) -> str:
    """The list's human name, role first: "Coaches CUDO F26", "Alice Smith (CUDO F26)".

    Gmail's threaded view abbreviates a sender to the first word of the
    display name, so the word that carries the information has to come
    first: "Coaches", "Parents", or the player's name — not the team.
    """
    name = _team_display(directory)
    kind = decision.kind
    if kind == "player" and decision.player:
        return f"{decision.player['name']} ({name})"
    if kind == "event" and decision.event:
        return f"{decision.event['name']} ({name})"
    prefix = {"parents": "Parents", "coaches": "Coaches", "staff": "Staff", "players": "Players"}.get(kind)
    return f"{prefix} {name}" if prefix else name


def _also_reply_to(author_name: str, author_email: str, recipients) -> Optional[tuple]:
    """The author as an extra Reply-To when they are not among ``recipients``.

    An author who is not on the list (a parent writing to the coaches, a
    coach writing to another player's alias) would otherwise never see a
    reply: Reply-To is the list, and they are not on it.
    """
    if not author_email:
        return None
    reachable = {addresses.normalize_email(c.get("email") or "") for c in recipients}
    if addresses.normalize_email(author_email) in reachable:
        return None
    return (author_name, author_email)


def _log_action(base_entry: Dict[str, Any]) -> str:
    # A quarantine release is logged as "released" rather than "relayed" so
    # the coach's activity view shows one row per message, not two.
    return "released" if base_entry.get("source") == "release" else "relayed"


def _earlier_sends(team_id: str, key: str, lists: Sequence[str]) -> List[Dict[str, Any]]:
    """The sends this message has had for any of ``lists``: the ones on
    record, then the ones that have none (``_send``)."""
    wanted = set(lists)
    with _memory_lock:
        _forget_old(time.time())
        kept = [{"id": b["id"], "recipients": list(b["recipients"])}
                for b in (_unrecorded.get((team_id, key)) or {}).get("sends", ())
                if wanted & set(b["lists"])]
    recorded = storage.mail_sends_of(team_id, key, lists)
    # A record that was written and then failed all the same is in both.
    on_record = {b.get("id") for b in recorded}
    return recorded + [b for b in kept if b["id"] not in on_record]


def _have(team_id: str, key: str, lists: Sequence[str]) -> set:
    """The addresses on record as sent this message for any of ``lists``."""
    return {addresses.normalize_email(a) for batch in _earlier_sends(team_id, key, lists)
            for a in batch["recipients"]}


def _logged(team_id: str, key: str, local: str) -> bool:
    """Whether the activity log already shows this message relayed to this
    list."""
    return storage.mail_log_shows(team_id, key, local, ("relayed", "released"))


def _send(inb: _Inbound, team_id: str, lists: Sequence[str], *, address: str,
          recipients: Sequence[str], raw: bytes) -> List[Dict[str, Any]]:
    """Send ``raw`` to those of ``recipients`` who do not have this message
    yet for these lists, and answer every send the message has had for them:
    the ones of an earlier attempt, then the ones made now.

    Each provider call is written down as soon as it has succeeded (who it
    went to, and for which message), before the next one is made. So when a
    later call fails and the message comes round again, nobody who has it is
    sent it a second time. Raises TransportError; what went out before the
    failure is on record and counted.

    When the record itself cannot be written (a full disk), the provider
    has the call all the same: the relay goes on, and who it went to is kept
    in memory (``_unrecorded``), which is where a second attempt then finds
    it for as long as the server runs. So is a send the provider gave no id
    for, which has no record on disk.
    """
    lists = list(lists)
    earlier = _earlier_sends(team_id, inb.key, lists)
    have = {addresses.normalize_email(a) for batch in earlier for a in batch["recipients"]}
    todo = [r for r in recipients if addresses.normalize_email(r) not in have]
    made: List[Dict[str, Any]] = []

    def on_batch(batch: Dict[str, Any]) -> None:
        made.append(batch)
        # Written before anything else: a delivery event can be in the queue
        # within a second of the send.
        try:
            written = storage.record_mail_sends(team_id, [batch], lists=lists, message=inb.key)
        except Exception:  # noqa: BLE001 — the provider has the call, whatever became of its record
            written = 0
            logger.exception("mail: a send to %d address(es) for %s could not be written down; "
                             "it is remembered until the server restarts",
                             len(batch.get("recipients") or []), team_id)
        if not written:
            now = time.time()
            with _memory_lock:
                kept = _unrecorded.setdefault((team_id, inb.key), {"at": now, "sends": []})
                kept["sends"].append({"id": batch.get("id"), "recipients": list(batch.get("recipients") or []),
                                      "lists": list(lists)})
                _forget_old(now)

    try:
        if todo:
            send_batches(get_transport(), from_addr=address, recipients=todo, raw=raw, on_batch=on_batch)
    finally:
        limits.note(team_id, inb.author_email, inb.key, sum(len(b["recipients"]) for b in made))
    return earlier + made


def _relay(inb: _Inbound, team_id, directory, decision, local, base_entry) -> RelayResult:
    """One send to everyone on a group list (parents, coaches, staff, all).

    ``local`` is the canonical list key; the From address is the preferred
    spelling, while List-Id keeps the key at the list domain so parents'
    filters survive a change of spelling."""
    address = directory_mod.preferred_address(decision.kind, directory["slug"], decision.alias)
    settings = decision.list_settings
    total = len(decision.recipients)
    emails = [c["email"] for c in decision.recipients]
    masked = addresses.mask_address(inb.author_email)
    out = rewrite.rewrite_message(
        inb.raw,
        list_address=address,
        list_display=_list_display(directory, decision),
        subject_tag=settings.get("subjectTag", ""),
        reply_to_mode=settings.get("replyTo", "list"),
        coaches_address=directory_mod.preferred_address("coaches", directory["slug"]),
        coaches_display=f"Coaches {_team_display(directory)}",
        author=(inb.author_name, inb.author_email),
        also_reply_to=_also_reply_to(inb.author_name, inb.author_email, decision.recipients),
        list_key=local,
        list_id_domain=config.MAIL_DOMAIN,
    )
    try:
        batches = _send(inb, team_id, [local], address=address, recipients=emails, raw=out)
    except TransportError as exc:
        logger.error("mail: relay to %s failed: %s", address, exc)
        _log(team_id, {**base_entry, "action": "failed", "recipients": total, "reason": str(exc)[:200]})
        raise
    # providerIds: every SES message id this relay produced (one per 50
    # recipients), so a bounce or delivery notification, which names the id
    # of the send it is about, can be tied back to this row; providerId
    # stays the first for older readers.
    provider_ids = [b["id"] for b in batches]
    provider_id = provider_ids[0] if provider_ids else None
    log_id = _log(team_id, {**base_entry, "action": _log_action(base_entry), "recipients": total,
                            "reason": None, "providerId": provider_id, "providerIds": provider_ids,
                            "senderKinds": decision.sender_kinds, "copies": None})
    logger.info("mail: relayed %s from %s to %d recipient(s)", address, masked, total)
    return RelayResult(address, team_id, "relay", None, total, provider_id, log_id=log_id)


@dataclass
class _PlayerTarget:
    """One player alias of a message, awaiting the team's grouped relay."""
    index: int                      # its slot in process_inbound's results
    local: str
    directory: Dict[str, Any]
    decision: policy.Decision
    base_entry: Dict[str, Any]


# Subject markers per recipient role on a player-alias copy. The player's own
# copy is unmarked; anything else (an unexpected kind) goes unmarked too.
COPY_MARKERS = {"guardian": rewrite.PARENT_COPY_MARKER, "coach": rewrite.COACH_COPY_MARKER}
# When one address is behind several aliases in different roles (a coach who
# is also a parent of one of the players), the copy reads as the closer role.
_ROLE_RANK = {"player": 0, "guardian": 1}


def _player_display(player: Optional[Dict[str, Any]], team_name: str) -> str:
    return f"{player['name']} ({team_name})" if player else team_name


def _players_display(players: List[Dict[str, Any]], team_name: str) -> str:
    """"Alice Smith, Bob Jones (CUDO)" for a copy that covers several
    aliases; past three players, "4 players (CUDO)"."""
    names = [p["name"] for p in players if p]
    if not names:
        return team_name
    if len(names) > 3:
        return f"{len(names)} players ({team_name})"
    return f"{', '.join(names)} ({team_name})"


def _relay_player_group(inb: _Inbound, team_id, targets: List[_PlayerTarget]) -> List[RelayResult]:
    """Relay one message to every player alias of one team it was sent to.

    Mail to a player's alias goes out as separate copies by role, each
    reading as what it is: the player's own, the guardians' (subject marked
    ``[Parent copy]``) and the coaches' (``[Coach copy]``). Across the
    aliases the message was sent to, every address receives ONE copy: a
    coach (behind every alias) or a parent of two of the players gets a
    single mail whose From names all the players it covers and whose
    Reply-To lists all their aliases, so a reply still reaches every family
    and comes back through this same path, where it is grouped again.

    Returns one result per target, in order; one activity-log row per alias.
    """
    domain = config.MAIL_DOMAIN
    author_name, author_email = inb.author_name, inb.author_email
    directory = targets[0].directory
    settings = targets[0].decision.list_settings
    team_name = _team_display(directory)
    coaches_address = directory_mod.preferred_address("coaches", directory["slug"])
    by_local = {t.local: t for t in targets}
    slug = directory["slug"]

    def alias_address(target: _PlayerTarget) -> str:
        return directory_mod.preferred_address("player", slug, target.decision.alias)

    # address → its role and the aliases it is behind, in envelope order
    reach: Dict[str, Dict[str, Any]] = {}
    for target in targets:
        for contact in target.decision.recipients:
            kind = contact.get("kind", "coach")
            entry = reach.setdefault(contact["email"], {"kind": kind, "locals": []})
            if _ROLE_RANK.get(kind, 9) < _ROLE_RANK.get(entry["kind"], 9):
                entry["kind"] = kind
            if target.local not in entry["locals"]:
                entry["locals"].append(target.local)
    # one send per (role, set of aliases)
    sends: Dict[tuple, List[str]] = {}
    for email, entry in reach.items():
        sends.setdefault((entry["kind"], tuple(entry["locals"])), []).append(email)

    copies: Dict[str, Dict[str, int]] = {t.local: {} for t in targets}
    provider_ids: List[str] = []
    for (kind, locals_), emails in sends.items():
        covered = [by_local[local] for local in locals_]
        address = alias_address(covered[0])
        players = [t.decision.player for t in covered]
        out = rewrite.rewrite_message(
            inb.raw,
            list_address=address,
            list_display=_players_display(players, team_name),
            subject_tag=settings.get("subjectTag", ""),
            reply_to_mode=settings.get("replyTo", "list"),
            coaches_address=coaches_address,
            coaches_display=f"Coaches {team_name}",
            author=(author_name, author_email),
            subject_marker=COPY_MARKERS.get(kind, ""),
            also_reply_to=_also_reply_to(author_name, author_email,
                                         [c for t in covered for c in t.decision.recipients]),
            reply_to_lists=[(_player_display(p, team_name), alias_address(t))
                            for t, p in zip(covered, players)],
            list_key=locals_[0],
            list_id_domain=domain,
        )
        try:
            # This copy belongs to the aliases it covers and to no other: each
            # alias's log row shows the delivery of its own recipients.
            batches = _send(inb, team_id, locals_, address=address, recipients=emails, raw=out)
        except TransportError as exc:
            logger.error("mail: relay to %s (%s copy) failed: %s", address, kind, exc)
            for target in targets:
                _log(team_id, {**target.base_entry, "action": "failed",
                               "recipients": len(target.decision.recipients),
                               "reason": str(exc)[:200], "copies": copies[target.local]})
            raise
        provider_ids.extend(b["id"] for b in batches if b.get("id") and b["id"] not in provider_ids)
        for local in locals_:
            copies[local][kind] = copies[local].get(kind, 0) + len(emails)

    provider_id = provider_ids[0] if provider_ids else None
    results = []
    for target in targets:
        total = len(target.decision.recipients)
        address = alias_address(target)
        others = [t.local for t in targets if t is not target]
        # Every send's id goes on every alias's row: a coach copy covering two
        # aliases can bounce, and either row should show it.
        log_id = _log(team_id, {**target.base_entry, "action": _log_action(target.base_entry),
                                "recipients": total, "reason": None, "providerId": provider_id,
                                "providerIds": provider_ids,
                                "senderKinds": target.decision.sender_kinds,
                                "copies": copies[target.local],
                                "sharedWith": others or None})
        logger.info("mail: relayed %s from %s to %d recipient(s)%s", address,
                    addresses.mask_address(author_email), total,
                    f" (one copy each with {', '.join(others)})" if others else "")
        results.append(RelayResult(address, team_id, "relay", None, total, provider_id, log_id=log_id))
    return results


def _is_known(decision: Optional[policy.Decision], contacts, email: str) -> bool:
    """Whether a sender is in the directory, or on the event list the
    message is for (its pickup players and their guardians)."""
    event_contacts = ((decision.event if decision else None) or {}).get("contacts") or []
    return bool(policy.find_contacts_by_email(list(contacts) + list(event_contacts), email))


def _quarantine(inb: _Inbound, team_id, directory, plan: _Plan, local) -> RelayResult:
    """Hold the message for the coaches of ``team_id`` and tell them.

    A message already held for this list (the same message, handed over a
    second time) is not held twice; what the first time did not get to, the
    line in the activity log and the notice, is done now. When the team's
    held mail is full, the message takes the place of others
    (``policy.gives_way``), or is not kept (``storage.MailStoreFull``):
    either way the activity log says so, and the coaches are told, once a
    day."""
    decision, base_entry = plan.decision, plan.base_entry
    address = directory_mod.preferred_address(decision.kind, directory["slug"], decision.alias)
    masked = addresses.mask_address(base_entry["from"])
    known = _is_known(decision, plan.contacts, inb.author_email)
    standing = policy.sender_standing(known, inb.check)

    def tell(item: Dict[str, Any], *, again: bool = False) -> Optional[str]:
        log_id = _log_unsent(team_id, "quarantined",
                             {**base_entry, "reason": item.get("reason"), "quarantineId": item["id"]}, standing=standing)
        logger.info("mail: held message to %s from %s (%s)", address, masked, item.get("reason"))
        if log_id or not again:            # without a line, nothing says that a repeat was not told of before
            _notify_quarantine(team_id, directory, plan.contacts, item, config.MAIL_DOMAIN,
                               excerpt=rewrite.excerpt(inb.raw), address=address)
        return log_id

    for other in storage.list_mail_quarantine(team_id):
        if other.get("messageKey") == inb.key and other.get("list") == local:
            logger.info("mail: message to %s from %s is already held; not held again", address, masked)
            on_log = storage.mail_log_shows(team_id, inb.key, local, ("quarantined",))
            return RelayResult(address, team_id, "quarantine", other.get("reason"),
                               quarantine_id=other["id"], log_id=None if on_log else tell(other, again=True))
    held = {
        "list": local, "kind": decision.kind, "alias": decision.alias,
        "from": base_entry["from"], "fromName": base_entry["fromName"],
        "subject": base_entry["subject"], "messageId": base_entry["messageId"],
        "reason": decision.reason, "verdicts": base_entry["verdicts"],
        "source": base_entry["source"],
        "senderCheck": inb.check, "sentBy": inb.sent_by or None, "messageKey": inb.key,
        "knownSender": known,
        **({} if inb.plain else {"oddHeaders": True}),
    }
    discarded: List[Dict[str, Any]] = []

    def gives_way(*args) -> Optional[List[Dict[str, Any]]]:
        going = policy.gives_way(*args)
        discarded.extend(going or [])
        return going

    try:
        item = storage.add_mail_quarantine(team_id, held, inb.raw, gives_way=gives_way)
    except storage.mail_storage.MailStoreFull:
        log_id = _log_unsent(team_id, "dropped",
                             {**base_entry, "reason": "held-mail-full", "wouldHold": decision.reason}, standing=standing)
        logger.warning("mail: message to %s from %s (%s) not kept: the team's held mail is full",
                       address, masked, decision.reason)
        _notify_full(team_id, directory, plan.contacts, held, address, excerpt=rewrite.excerpt(inb.raw))
        return RelayResult(address, team_id, "drop", "held-mail-full", log_id=log_id)
    log_id = tell(item)
    for gone in discarded:
        _log_unsent(team_id, "dropped", {
            **{k: gone.get(k) for k in ("list", "kind", "alias", "from", "fromName", "subject", "messageId", "source",
                                        "verdicts", "senderCheck", "sentBy", "messageKey")},
            "reason": "held-mail-full", "wouldHold": gone.get("reason"), "quarantineId": gone["id"]},
            standing=policy.held_standing(gone))
    if discarded:
        _notify_full(team_id, directory, plan.contacts, discarded[0], address, discarded=len(discarded))
    return RelayResult(address, team_id, "quarantine", decision.reason, quarantine_id=item["id"], log_id=log_id)


REASON_TEXT = {
    "unknown-sender": "the sender's address is not in the team directory",
    "not-allowed-to-post": "the sender is in the directory but may not post to this list",
    "not-on-event": "the sender is in the directory but not on this event's list",
    "dmarc-fail": "the sender's mail provider says the message did not come from them (possible spoof)",
    "auth-fail": "the message failed both sender checks (possible spoof)",
    "unverified-sender": "nothing ties the message to the address it gives as its sender: "
                         "the checks made when it arrived do not confirm it (it may still be genuine)",
    "list-disabled": "this list is turned off",
    "no-working-address": "every address on this list has failed, or has reported the team's mail as unwanted",
    "unknown-alias": "no player has this address",
    "too-many-recipients": "the recipient list is implausibly large",
    limits.TEAM_HOURLY: "the team's lists have sent to as many addresses as they may in one hour",
    limits.TEAM_DAILY: "the team's lists have sent to as many addresses as they may in one day",
    limits.SERVER_DAILY: "Breakside has sent as much mail as it may in one day",
    limits.SENDER_HOURLY: "this sender has had as many messages delivered as one sender may in an hour",
}

# What a coach is told when a held message cannot be delivered as things
# stand (ReleaseRefused), by the reason it would be held or dropped for.
RELEASE_REFUSALS = {
    "dmarc-fail": "The sender's mail provider says this message did not come from them, and such a message "
                  "is not delivered from here. Discard it; if it is genuine, ask the sender to send it again.",
    "auth-fail": "This message failed both sender checks, and such a message is not delivered from here. "
                 "Discard it; if it is genuine, ask the sender to send it again.",
    "list-disabled": "This list is turned off. Turn it on, then deliver the message.",
    "unknown-alias": "No player has this address any more, so there is nobody to deliver the message to. Discard it.",
    "unknown-list": "This list no longer exists. Discard the message.",
    "no-recipients": "Nobody is on this list, so there is nobody to deliver the message to.",
    "no-working-address": "Every address on this list has failed, or has reported the team's mail as unwanted. "
                          "When one works again, clear its mark under Contacts, then deliver the message.",
    "headers-too-long": "This message carries more header lines than can be passed on. Discard it.",
    "too-many-recipients": "The recipient list is implausibly large. Check the directory.",
    limits.TEAM_HOURLY: "The team's lists have sent to as many addresses as they may in one hour. "
                        "The message is still held: deliver it later.",
    limits.TEAM_DAILY: "The team's lists have sent to as many addresses as they may in one day. "
                       "The message is still held: deliver it tomorrow.",
    limits.SERVER_DAILY: "Breakside has sent as much mail as it may in one day. "
                         "The message is still held: deliver it tomorrow.",
    limits.SENDER_HOURLY: "This sender has had as many messages delivered as one sender may in an hour. "
                          "The message is still held: deliver it later.",
}


def review_url(team_id: str) -> str:
    """Where a held-mail notice sends the coach: the app, opening the team's
    Email Lists screen (utils/deepLink.js reads ``open`` and ``team``)."""
    base = config.MAIL_APP_URL
    return f"{base}{'&' if '?' in base else '?'}open=mail&team={quote(team_id, safe='')}"


def _coach_addresses(directory: Dict[str, Any], contacts) -> List[str]:
    """Where a notice to the team's coaches goes. An address the team has a
    hard bounce or a complaint on record for gets none of the team's mail,
    and a notice is the team's mail too."""
    blocked = policy.team_blocked(directory, contacts)
    return [a for c in contacts if c.get("kind") == "coach"
            for a in policy.deliverable_addresses(c) if a not in blocked]


def _lines(text: str, indent: str = "") -> str:
    # Short lines keep a notice plain text as it is sent: a link or an
    # address in it stays in one piece for whoever reads the message as it is.
    return textwrap.fill(text, 72, initial_indent=indent, subsequent_indent=indent, break_on_hyphens=False)


def _about(held: Dict[str, Any], excerpt: Optional[str]) -> str:
    """What a notice says of the one message it is about: who it says it is
    from, its subject, why it was not delivered, and how it begins (left out
    when ``excerpt`` is None), so that the coaches can tell whose question
    it is (and whether it is for them at all) from the notice alone."""
    def field(label: str, text: str) -> str:
        # A name or a subject can be as long as its sender likes.
        return textwrap.fill(f"{label:<9}{text}", 72, subsequent_indent=" " * 9, break_on_hyphens=False)

    sender = f"{held.get('fromName') or ''} <{held.get('from') or 'unknown'}>".strip()
    why = REASON_TEXT.get(held.get("reason") or "", held.get("reason") or "held for review")
    begins = (f"It begins:\n\n{_lines(excerpt, '    ')}\n\n" if excerpt else ""
              if excerpt is None else "It has no readable text (an attachment or image only, perhaps).\n\n")
    return (
        f"{field('From:', sender)}\n"
        f"{field('Subject:', held.get('subject') or '(no subject)')}\n"
        f"{field('Reason:', why)}\n\n"
        f"{begins}"
        + _lines(f"The sender's name and address{'' if begins else ' and'}{',' if begins else ''} the subject"
                 f"{' and the opening' if begins else ''} are the message's own words. "
                 "Breakside did not write them and has not checked them.") + "\n\n"
    )


def _send_notice(team_id: str, directory: Dict[str, Any], to: List[str], *, subject: str, body: str) -> bool:
    """Send the team's coaches a message of the server's own, and answer
    whether the provider took it. Whatever goes wrong with a notice, the
    message it is about is held all the same.

    Sent without a record (no storage.record_mail_sends), on purpose. It is
    the server's own message to the coaches' own addresses, which the lists
    keep as no contact, and a mark on a contact is for mail of the lists. So
    a bounce of a notice, or a complaint about it, marks nobody (inbound.py);
    an address that really fails is marked by the next list message sent to
    it."""
    coaches_address = directory_mod.preferred_address("coaches", directory["slug"])
    try:
        raw = rewrite.build_notice(
            from_address=coaches_address,
            from_display=f"Breakside ({_team_display(directory)})",
            to_address=coaches_address,
            subject=subject,
            body=body,
            list_local=f"coaches-{directory['slug']}",
        )
        get_transport().send(from_addr=coaches_address, recipients=to, raw=raw)
    except TransportError as exc:
        logger.error("mail: notice to the coaches of %s failed: %s", team_id, exc)
        return False
    except Exception:  # noqa: BLE001
        logger.exception("mail: notice to the coaches of %s could not be made", team_id)
        return False
    return True


def _notify_quarantine(team_id: str, directory: Dict[str, Any], contacts, item: Dict[str, Any], domain: str,
                       *, excerpt: str = "", address: Optional[str] = None) -> None:
    """Tell the coaches that a message is held (``NOTIFY_MAX_PER_HOUR``)."""
    to = _coach_addresses(directory, contacts)
    if not to:
        return
    now = time.time()
    with _notify_lock:
        times = _notify_times[team_id]
        while times and now - times[0] > 3600:
            times.popleft()
        if len(times) >= NOTIFY_MAX_PER_HOUR:
            _unannounced[team_id] += 1
            logger.info("mail: quarantine notice for %s suppressed (rate limit)", team_id)
            return
        times.append(now)
        last_for_now = len(times) >= NOTIFY_MAX_PER_HOUR
        unannounced = _unannounced.pop(team_id, 0)

    held_address = address or f"{item['list']}@{domain}"
    # What the notice says for itself, apart from what it quotes.
    also = ""
    if item.get("reason") == "unverified-sender" and item.get("oddHeaders"):
        also += _lines("The technical lines at the top of this message are not written the way mail programs write "
                       "them. Unless you expect it, ask the person it names before you deliver it.") + "\n\n"
    elif item.get("reason") == "unverified-sender" and config.MAIL_UNVERIFIED_IN_A_ROW:
        most = config.MAIL_UNVERIFIED_IN_A_ROW
        also += _lines("Some people's mail always looks like this. Deliver the message if you are sure that it is "
                       f"theirs. Once {f'{most} such messages in a row' if most > 1 else 'one such message'} from this "
                       f"address {'have' if most > 1 else 'has'} been delivered, the next ones go straight "
                       "through.") + "\n\n"
    if unannounced:
        also += _lines(f"{unannounced} more message{'s were' if unannounced != 1 else ' was'} held since the "
                       "last notice without a notice of its own, and waits in the same place.") + "\n\n"
    if last_for_now:
        also += _lines("This is the last notice for about an hour: messages held in that time wait in the "
                       "same place without one.") + "\n\n"
    told = _send_notice(team_id, directory, to, subject=f"[Held] {item.get('subject') or '(no subject)'}", body=(
        f"{_lines(f'A message to {held_address} was held and not delivered.')}\n\n"
        f"{_about(item, excerpt)}"
        f"{also}"
        f"Review it in Breakside (this link opens the team's Email Lists):\n{review_url(team_id)}\n\n"
        f"Held messages are discarded automatically after {storage.mail_storage.QUARANTINE_TTL_DAYS} days.\n"
    ))
    if not told:
        with _notify_lock:                 # the next notice counts this message with the others
            _unannounced[team_id] += unannounced + 1


def _notify_full(team_id: str, directory: Dict[str, Any], contacts, gone: Dict[str, Any], address: str,
                 *, excerpt: Optional[str] = None, discarded: int = 0) -> None:
    """Tell the coaches, once a day at most, that the team's held mail is
    full, and of the message that is ``gone`` for want of room: a new one to
    ``address``, or the first of so many ``discarded`` for it."""
    to = _coach_addresses(directory, contacts)
    if not to:
        return
    now = time.time()
    with _notify_lock:
        if now - _told_full.get(team_id, 0) < 86400:
            return
        _told_full[team_id] = now
    if discarded:
        what = (f"There is no room for more held messages. To hold a new one to {address}, "
                + ("this older one was discarded:" if discarded == 1 else
                   f"{discarded} older ones were discarded, this one among them:"))
    else:
        what = (f"A message to {address} was to be held for your review. There is no room for more held messages, "
                "so this one was not kept, and its sender has not been told.")
    told = _send_notice(team_id, directory, to, subject="[Held] There is no room for more held messages", body=(
        f"{_lines(what)}\n\n"
        f"{_about(gone, excerpt)}"
        + _lines("Until there is room again, each message that is held takes the place of an older one: of "
                 "whoever takes up most of the room, and of somebody in your contacts last of all. The activity "
                 "log lists what was discarded. No further notice says so for a day.") + "\n\n"
        + _lines("Make room by delivering or discarding what waits in Breakside (this link opens the team's "
                 "Email Lists):") + f"\n{review_url(team_id)}\n"
    ))
    if not told:
        with _notify_lock:                 # the next message for which there is no room tells them
            _told_full.pop(team_id, None)


def _held_target(directory: Dict[str, Any], item: Dict[str, Any]) -> Optional[Tuple[str, Optional[str]]]:
    """Which list of THIS team a held message was for, as ``(kind, alias)``;
    None when it is none of them.

    The record says which kind of list it was, and for a player's or an
    event's address which one. Only that is used: the list is looked for in
    the team that holds the message and nowhere else, so a team that has
    changed its address name since still delivers to its own list, and a
    name that now belongs to another team leads nowhere. A record from
    before the kind was kept is read from its list key, against this team's
    own name alone.
    """
    kind, alias = item.get("kind"), item.get("alias")
    if not kind:
        slug = directory["slug"]
        events = {f"{slug}-{e['slug']}": (slug, e["slug"])
                  for e in directory.get("events") or [] if e.get("slug")}
        parsed = addresses.parse_local_part(str(item.get("list") or ""), [slug], events)
        if parsed is None:
            return None
        kind, _slug, alias = parsed
    if kind == "event":
        if not any(e.get("slug") == alias for e in directory.get("events") or []):
            return None
    elif kind == "player":
        if not alias:
            return None
    elif kind not in policy.DELIVERY_KINDS:
        return None
    return kind, alias


def release_quarantine(team_id: str, item_id: str, *, add_sender: Optional[Dict[str, Any]] = None) -> List[RelayResult]:
    """Relay a held message after a coach's review, then discard the hold.

    The message goes to the list it was held for, in the team that holds it
    (``_held_target``), with the sender no longer asked about; everything
    else still applies (``_consider``). When it cannot be delivered as things
    stand, nothing is sent, nothing is held a second time and the message
    stays where it is: ReleaseRefused says why, in words for the coach.

    ``add_sender`` optionally adds the sender to the directory first, so
    their next message goes straight through. Of what the caller sends only
    the kind, the name and the linked players are used; the address is the
    held message's own From address. It is refused for a message the
    provider's checks did not tie to that address: a From line is only what
    a message says about itself, and adding the address would take its word.
    And the sender is added only when the message then goes out: where it
    is refused after all, or the provider fails the send, or anything else
    stops the delivery, the new contact is taken out again.

    One at a time for a team: a second request for the same held message (a
    button pressed twice, two coaches at once) waits for the first, and then
    finds the message gone (KeyError).
    """
    with storage.mail_release_lock(team_id):
        return _release(team_id, item_id, add_sender)


def _release(team_id: str, item_id: str, add_sender: Optional[Dict[str, Any]]) -> List[RelayResult]:
    found = storage.get_mail_quarantine(team_id, item_id)
    if found is None:
        raise KeyError(item_id)
    item, raw = found
    directory = storage.get_mail_directory(team_id)
    if directory is None:
        raise ReleaseRefused("Email lists are not set up for this team.")
    target = _held_target(directory, item)
    if target is None:
        raise ReleaseRefused("The list this message was sent to is not one of this team's lists any more. "
                             "It cannot be delivered; discard it.")
    kind, alias = target
    local = addresses.local_part(kind, directory["slug"], alias)
    inb = _read(raw, envelope_from=None, verdicts=item.get("verdicts") or None, source="release")
    # As judged when the message arrived: the envelope it came in is not
    # kept, so it cannot be judged as well a second time. A record from
    # before the judgment was kept has only what _read made of the verdicts
    # stored with it, which without the envelope errs towards "unverified".
    if "senderCheck" in item:
        inb.check, inb.sent_by = item["senderCheck"], item.get("sentBy") or ""
    slugs = storage.list_mail_slugs()
    is_own = _is_list_address(slugs.keys(), storage.list_mail_event_locals())

    def plan_now() -> _Plan:
        plan = _consider(inb, team_id, directory, kind, alias, local, is_own=is_own, force=True)
        if plan.action != "relay":
            raise ReleaseRefused(RELEASE_REFUSALS.get(
                plan.reason or "", f"This message cannot be delivered ({plan.reason or plan.action})."))
        return plan

    plan = plan_now()
    added: Optional[Dict[str, Any]] = None
    if add_sender:
        if not inb.author_email:
            raise ReleaseRefused("The sender was not added: this message gives no address as its sender. "
                                 "Deliver the message on its own.")
        if inb.check in ("fail", "unverified"):
            raise ReleaseRefused(
                "The sender was not added: nothing ties this message to the address it gives as its sender. "
                "Deliver the message on its own; if you know the address, add it under Contacts.")
        wanted = {k: add_sender[k] for k in ("kind", "name", "playerIds") if k in add_sender}
        added = storage.add_mail_contact(team_id, {**wanted, "email": inb.author_email})
        directory = storage.get_mail_directory(team_id)

    try:
        if added:
            plan = plan_now()        # the new contact is on the list it is delivered to
        if _logged(team_id, inb.key, local):
            # The list has the message already: an earlier release got as far as
            # the log and no further. For the coach that is the message delivered.
            results = [RelayResult(directory_mod.preferred_address(kind, directory["slug"], alias), team_id,
                                   "relay", None, len(plan.decision.recipients))]
        elif kind == "player":
            results = _relay_player_group(inb, team_id,
                                          [_PlayerTarget(0, local, directory, plan.decision, plan.base_entry)])
        else:
            results = [_relay(inb, team_id, directory, plan.decision, local, plan.base_entry)]
    except Exception:
        # Whatever stopped it (a refusal, the provider, the disk), the message
        # is still held, so the sender is not in the directory either: a
        # coach who asked for both has got both or neither, and asking again
        # adds the sender once.
        if added:
            try:
                storage.remove_mail_contact(team_id, added["id"])
            except Exception:  # noqa: BLE001 — the failure to report is the first one
                logger.exception("mail: the sender added for a held message of %s could not be taken out again",
                                 team_id)
        raise
    storage.remove_mail_quarantine(team_id, item_id)
    return results


def send_test_message(team_id: str, to_email: str, requester: str) -> str:
    """Send the requesting coach a message from the team address, proving
    the outbound path works. Returns the provider id."""
    directory = storage.get_mail_directory(team_id)
    if directory is None:
        raise FileNotFoundError(team_id)
    requester = addresses.one_line(requester)[:80]
    from_address = directory_mod.preferred_address("all", directory["slug"])
    coaches_address = directory_mod.preferred_address("coaches", directory["slug"])
    body = (
        f"This is a test message from your team's mailing lists.\n\n"
        f"Requested by {requester}. If you can read this, outbound mail from "
        f"{from_address} works. Reply to this message to test the inbound path: "
        f"your reply goes to the coaches list.\n"
    )
    raw = rewrite.build_notice(
        from_address=from_address,
        from_display=f"Breakside ({_team_display(directory)})",
        to_address=to_email,
        subject=f"{directory['lists'].get('all', {}).get('subjectTag', '')} Test message".strip(),
        body=body,
        list_local=directory["slug"],
    )
    # A test must be answerable: strip the auto-generated marker so a reply
    # to it is a normal human message, and point the reply at the coaches.
    raw = re.sub(rb"(?im)^Auto-Submitted:.*\r?\n", b"", raw, count=1)
    raw = raw.replace(b"\r\n\r\n", f"\r\nReply-To: {coaches_address}\r\n\r\n".encode(), 1) \
        if b"\r\n\r\n" in raw else raw.replace(b"\n\n", f"\nReply-To: {coaches_address}\n\n".encode(), 1)
    batches = send_batches(get_transport(), from_addr=from_address, recipients=[to_email], raw=raw)
    # Recorded like a relay: the row shows what became of the test, and a
    # bounce of it or a complaint about it marks the address as a list
    # message's would (it is the team's own mail, to the coach who asked).
    storage.record_mail_sends(team_id, batches)
    limits.note(team_id, None, "", 1)
    provider_id = batches[0]["id"] if batches else None
    storage.append_mail_log(team_id, {
        "action": "test", "list": directory["slug"], "from": from_address, "fromName": requester,
        "subject": "Test message", "recipients": 1, "reason": None, "providerId": provider_id,
        "source": "api",
    })
    return provider_id
