"""
Persistence for team mailing lists (Comms Phase 0). See TODO.Comms.md.

Layout under ``data/mail/``:

    _slugs.json                     slug ↔ teamId, plus every event address (global; routes inbound mail)
    {teamId}/directory.json         slug, display name, per-list settings, contacts, event lists
    {teamId}/log/{YYYY-MM}.jsonl    one line per relayed / quarantined / bounced message
    {teamId}/delivery/{YYYY-MM}.jsonl  per-recipient delivery facts for each send (kept ~3 months)
    {teamId}/quarantine/{id}.json   held message metadata …
    {teamId}/quarantine/{id}.eml    … and its raw MIME

Everything here is coach-only data (parent and player email addresses), which
is why it lives beside the other private entity stores rather than on the
public team document that every viewer syncs. Coaches themselves are never
stored as contacts: they are derived live from team memberships by
mail/directory.py, so the coaches list can never go stale.

**Event lists** (``<slug>-<event>@``) live on the directory as ``events``:
each carries its own settings, the roster players going (``playerIds``) and
its own ``contacts`` — pickup players and their guardians, who exist only
for that event and never receive the team's other mail. Their address
local parts are registered in the slug index so inbound routing can match
them exactly without opening every directory.

The slug index is worked out from the directories, and made anew from them
when it is damaged (json_index).

Address rules (what a slug or alias may look like) live in mail/addresses.py;
this module only enforces uniqueness and shape.
"""
import json
import logging
import os
import re
import secrets
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Collection, Dict, Iterable, List, Optional, Tuple

from . import tombstones
from ._config import config
from .file_utils import atomic_write_json, entity_lock
from .index_storage import is_valid_id
from .json_index import DAMAGED, JsonIndex, RecordsUnreadable

logger = logging.getLogger(__name__)

try:
    from mail import addresses as _addresses
except ImportError:  # package mode
    from breakside_server.mail import addresses as _addresses

MAIL_DIR = config.MAIL_DIR

CONTACT_KINDS = ("guardian", "player", "manager", "other")
CONTACT_STATUSES = ("active", "paused", "alumni")
LIST_KINDS = ("all", "parents", "coaches", "staff", "players", "player")
POSTER_KINDS = ("coach", "manager", "guardian", "player", "other")
REPLY_TO_MODES = ("author", "list", "coaches")

# Editable per-contact fields. ``emails`` accepts a list or a string of
# comma/semicolon/space-separated addresses; ``email`` (single) is accepted
# as an alias for it and is always stored as the first address, so anything
# reading the old shape keeps working. ``bounces`` (per address) may only be
# cleared (set to None) through the API; the inbound path is what sets it.
CONTACT_FIELDS = ("kind", "name", "email", "emails", "playerIds", "alias", "status", "optOut", "notes")
LIST_FIELDS = ("enabled", "postPolicy", "subjectTag", "replyTo")
EVENT_FIELDS = ("slug", "name", "eventId", "playerIds") + LIST_FIELDS
EVENT_CONTACT_KINDS = ("player", "guardian")

QUARANTINE_TTL_DAYS = 14

# A team's display name is the "via <name>" of every From line and the start
# of every default subject tag.
DISPLAY_NAME_MAX = 60


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _team_dir(team_id: str) -> Path:
    return Path(MAIL_DIR) / team_id


def _directory_file(team_id: str) -> Path:
    return _team_dir(team_id) / "directory.json"


def _log_dir(team_id: str) -> Path:
    return _team_dir(team_id) / "log"


def _quarantine_dir(team_id: str) -> Path:
    return _team_dir(team_id) / "quarantine"


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(5)}"


def _whole(value: Any) -> Any:
    """A record with every text in it whole (``addresses.whole_text``)."""
    if isinstance(value, str):
        return _addresses.whole_text(value)
    if isinstance(value, list):
        return [_whole(v) for v in value]
    if isinstance(value, dict):
        return {_whole(k): _whole(v) for k, v in value.items()}
    return value


def _read_record(line) -> Any:
    """What a stored line or file of JSON holds, as it can be answered to
    the app. Half a character is written down as an escape like any other
    character, and only on the way out does it turn out to be no text: so a
    record that has one is mended here, whenever it was written."""
    record = json.loads(line)
    return _whole(record) if (b"\\ud" if isinstance(line, bytes) else "\\ud") in line else record


def _append_record(path: Path, record: Dict[str, Any]) -> None:
    """Add one record to a file of them, a line for each. It begins on a
    line of its own whatever was written last: a line that stopped part-way
    (a full disk) is one that no reader can use, and must not take this one
    with it."""
    with open(path, "ab+") as f:
        size = f.seek(0, os.SEEK_END)
        if size:
            f.seek(size - 1)
        line = json.dumps(_whole(record)) + "\n"
        f.write((line if not size or f.read(1) == b"\n" else "\n" + line).encode("utf-8"))


# ==========================================================================
# Slug index
# ==========================================================================

def _team_folders() -> List[str]:
    """The teams that have a folder here, by their IDs."""
    try:
        return sorted(path.name for path in Path(MAIL_DIR).iterdir() if path.is_dir())
    except FileNotFoundError:
        return []


def _is_directory(team_id: str, record: Dict[str, Any]) -> bool:
    """Whether what a file holds is this team's directory: it says under
    which name the team's mail comes in."""
    slug = record.get("slug")
    return record.get("teamId") == team_id and isinstance(slug, str) and bool(slug)


def _index_entry_add(index: Dict[str, Any], directory: Dict[str, Any]) -> None:
    """Record a stored directory in the index: its slug and the addresses of
    its event lists. Each was free when the team took it (``_claim_slug``,
    ``_check_event_local``), and is not weighed against the others again.

    All the same two teams can have one: a team takes it while the directory
    that has it is torn, and then somebody puts that right. The older of the
    two directories keeps it, if both can be read (what a damaged one has is
    in the index already). The other team is not told, so the log says it.
    """
    team_id, slug = directory["teamId"], directory["slug"]
    by_slug, by_event, lost = index["bySlug"], index["events"], []
    if slug in by_slug or slug in by_event:
        lost.append(slug)
    if slug not in by_slug:
        by_slug[slug], index["byTeam"][team_id] = team_id, slug
        events = directory.get("events")
        for event in events if isinstance(events, list) else ():
            name = event.get("slug") if isinstance(event, dict) else None
            if not isinstance(name, str) or not name:
                continue
            local, entry = f"{slug}-{name}", {"team": team_id, "slug": slug, "event": name}
            if (local in by_slug and not _is_older_than_the_name(index, local, team_id)
                    or by_event.setdefault(local, entry)["team"] != team_id):
                lost.append(local)
    if lost and _slugs.is_news(_directory_file(team_id)):
        logger.error("mail: two teams have the same address name (%s). If both teams' email lists "
                     "can be read, the older ones keep it. What is sent there does not reach the "
                     "other team: its coach has to choose another name.", ", ".join(lost))


def _is_older_than_the_name(index: Dict[str, Any], local: str, team_id: str) -> bool:
    """Whether this team's event list has the address ``local`` although it is
    another team's name. The directories are entered by age, so of two that can
    be read it is not. A damaged one does not say how old it is. But if both
    had the address in the index before this one, the event list was entered
    first, unless it was only kept there for a directory that was damaged."""
    other = index["bySlug"][local]
    return other in index.get(DAMAGED, ()) and any(
        before["bySlug"].get(local) == other
        and before["events"].get(local, {}).get("team") == team_id
        and team_id not in before.get(DAMAGED, ())
        for before in _slugs.before(whole=True))


def _teams_in_entry(bucket: str, key: str, value: Any) -> List[str]:
    """The team that an entry of the index is about."""
    if bucket == "byTeam":
        return [key]
    team = value.get("team") if bucket == "events" else value
    return [team] if isinstance(team, str) else []


_slugs = JsonIndex(
    what="email directory",
    path_getter=lambda: Path(MAIL_DIR) / "_slugs.json",
    maps={"bySlug": str, "byTeam": str, "events": dict},
    stored_ids=_team_folders,
    file_of=_directory_file,
    is_record=_is_directory,
    add_entry=_index_entry_add,
    ids_of=_teams_in_entry,
)


def list_mail_slugs() -> Dict[str, str]:
    """``{slug: teamId}`` for every team with mail configured."""
    return dict(_slugs.load()["bySlug"])


def resolve_mail_slug(slug: str) -> Optional[str]:
    return _slugs.load()["bySlug"].get(slug)


def get_mail_slug_for_team(team_id: str) -> Optional[str]:
    return _slugs.load()["byTeam"].get(team_id)


def _has_name(team_id: str, slug: str) -> bool:
    """Whether mail to ``slug`` comes to this team."""
    index = _slugs.load()
    return index["bySlug"].get(slug) == team_id and slug not in index["events"]


def _assert_every_name_known(index: Dict[str, Any]) -> None:
    """Before a team takes a name, for itself, an event list or a player. A
    directory that nothing places has names as well, and as long as its file
    is unreadable nobody can tell which: this one could be among them, and
    that team's mail would come to this team. Raises RecordsUnreadable then."""
    if _slugs.unknown(index):
        raise RecordsUnreadable()


def assert_mail_names_known() -> None:
    """Before a message is dropped because no team has the address, or held
    for a team that has no such player: the team that has it may be one whose
    directory the server cannot read, and that nothing else names. Raises
    RecordsUnreadable then."""
    _assert_every_name_known(_slugs.load())


def _claim_slug(index: Dict[str, Any], slug: str, team_id: str) -> None:
    """Point ``slug`` at ``team_id`` inside an open index update, releasing
    whatever slug the team held before. Raises ValueError if taken."""
    _assert_every_name_known(index)
    owner = index["bySlug"].get(slug)
    if owner and owner != team_id:
        raise ValueError(f"The address name \"{slug}\" is already in use by another team.")
    # No two teams' names where one ends the other (``alice-teama`` beside
    # ``teama``): the longer would be read as an address of the shorter.
    # The team's own present name does not count; it is given up below.
    for other, other_team in index["bySlug"].items():
        if other_team != team_id and _addresses.slugs_clash(slug, other):
            raise ValueError(
                f"The address name \"{slug}\" is too close to another team's address name "
                "(one would end with the other); pick another name."
            )
    event_owner = (index.get("events") or {}).get(slug)
    if event_owner and event_owner.get("team") != team_id:
        raise ValueError(f"The address name \"{slug}\" is already in use by another team's event list.")
    previous = index["byTeam"].get(team_id)
    if previous and previous != slug:
        index["bySlug"].pop(previous, None)
    index["bySlug"][slug] = team_id
    index["byTeam"][team_id] = slug


def list_mail_event_locals() -> Dict[str, Tuple[str, str]]:
    """``{local: (team slug, event name)}`` for every event list, every team.

    What ``mail.addresses.parse_local_part`` matches first; the team is
    ``list_mail_slugs()[slug]``.
    """
    index = _slugs.load()
    return {local: (entry["slug"], entry["event"])
            for local, entry in index["events"].items()
            if entry.get("slug") and entry.get("event")}


def _sync_event_locals(index: Dict[str, Any], team_id: str, slug: str,
                       event_slugs: Iterable[str], new: Collection[str] = ()) -> None:
    """Make the index's event entries for ``team_id`` exactly ``event_slugs``
    under ``slug``, inside an open index update. Raises ValueError when one
    of the ``new`` ones would shadow another team's address.

    An older one that does has lost its address to that team
    (``_index_entry_add``). It has no entry, and does not keep the rest from
    being changed. If the team has lost its own ``slug`` like that, none has
    one. Here it gets back what the other team has given up since."""
    events = index.setdefault("events", {})
    # A local already registered to this team keeps its place: an event
    # address matches before the slug rules, so a team that later claimed a
    # slug the address could also be read under does not unseat it.
    held = {l for l, e in events.items() if e.get("team") == team_id}
    for local in held:
        del events[local]
    if index["bySlug"].get(slug) != team_id:
        try:
            _claim_slug(index, slug, team_id)
        except (ValueError, RecordsUnreadable):
            if new:
                raise
            return
    for event in event_slugs:
        local = f"{slug}-{event}"
        if local not in held:
            try:
                _check_event_local(index, local, team_id)
            except (ValueError, RecordsUnreadable):
                if event in new:
                    raise
                continue
        events[local] = {"team": team_id, "slug": slug, "event": event}


def _check_event_local(index: Dict[str, Any], local: str, team_id: str) -> None:
    """Refuse an event address that already means something to another team:
    its whole slug, one of its lists, or a player alias of its (see
    mail/addresses.py on why the two address shapes can meet)."""
    _assert_every_name_known(index)
    other = (index.get("events") or {}).get(local)
    if other and other.get("team") != team_id:
        raise ValueError(f"The address \"{local}\" is already used by another team's event list.")
    parsed = _addresses.parse_local_part(local, index.get("bySlug", {}).keys())
    if parsed and index["bySlug"].get(parsed[1]) != team_id:
        raise ValueError(f"The address \"{local}\" would clash with another team's addresses; pick another name.")


# ==========================================================================
# Directory
# ==========================================================================

def clean_display_name(value: Any, *, cut: bool = False) -> str:
    """A display name as it is stored: one line, at most DISPLAY_NAME_MAX
    characters. A longer one is refused, or with ``cut`` shortened: that is
    for the default taken from the team's own name, which nobody typed here.
    """
    name = _addresses.one_line(value)
    if len(name) > DISPLAY_NAME_MAX:
        if not cut:
            raise ValueError(f"Display name is too long ({DISPLAY_NAME_MAX} characters max).")
        name = name[:DISPLAY_NAME_MAX].rstrip()
    return name


def default_lists(display_name: str) -> Dict[str, Dict[str, Any]]:
    """Per-list defaults for a new directory. See TODO.Comms.md § Phase 0.

    ``postPolicy`` is a list of contact kinds allowed to post, or ``["anyone"]``
    for everyone in the directory. ``replyTo`` is where a plain Reply goes:
    the original author, the list itself, or the coaches list. The team-wide
    list replies to the coaches on purpose — reply-all storms are the top
    complaint about team lists, and a parent's reply to an announcement is
    almost always a question for the coaches.
    """
    tag = display_name.strip() or "Team"
    return {
        "all":     {"enabled": True,  "postPolicy": ["coach", "manager", "guardian"], "subjectTag": f"[{tag}]",         "replyTo": "coaches"},
        "parents": {"enabled": True,  "postPolicy": ["coach", "manager", "guardian"], "subjectTag": f"[{tag} Parents]", "replyTo": "list"},
        "coaches": {"enabled": True,  "postPolicy": ["anyone"],                       "subjectTag": f"[{tag} Coaches]", "replyTo": "list"},
        "staff":   {"enabled": True,  "postPolicy": ["anyone"],                       "subjectTag": f"[{tag} Staff]",   "replyTo": "list"},
        "players": {"enabled": False, "postPolicy": ["coach", "player"],              "subjectTag": f"[{tag} Players]", "replyTo": "list"},
        "player":  {"enabled": True,  "postPolicy": ["anyone"],                       "subjectTag": f"[{tag}]",         "replyTo": "list"},
    }


def normalize_contact(contact: Dict[str, Any]) -> Dict[str, Any]:
    """Bring a stored contact up to the current shape, in place.

    Contacts written before 2026-09-12 carry a single ``email`` and a single
    ``bounce``; the current shape is ``emails`` (list) plus ``bounces`` (a map
    keyed by address). Normalizing on read means a directory never needs a
    migration: old records read correctly and are rewritten in the new shape
    the next time anything saves the directory. ``email`` is kept as the
    first address for the old readers (and the admin screen's sort/filter).
    """
    emails = contact.get("emails")
    if not isinstance(emails, list):
        single = contact.get("email")
        emails = [single] if single else []
    cleaned: List[str] = []
    for value in emails:
        if isinstance(value, str) and value.strip():
            address = value.strip().lower()
            if address not in cleaned:
                cleaned.append(address)
    contact["emails"] = cleaned
    contact["email"] = cleaned[0] if cleaned else None
    bounces = contact.get("bounces")
    if not isinstance(bounces, dict):
        legacy = contact.pop("bounce", None)
        bounces = {contact["email"]: legacy} if (legacy and contact["email"]) else {}
    else:
        contact.pop("bounce", None)
    contact["bounces"] = {k: v for k, v in bounces.items() if k in cleaned and v}
    return contact


def get_mail_directory(team_id: str) -> Optional[Dict[str, Any]]:
    """The team's directory, or None if it has none.

    Raises if the file is damaged, and also if it holds another team's: this
    team's mail would go to their people, and what a coach here changes would
    be stored there.
    """
    path = _directory_file(team_id)
    if not path.exists():
        return None
    with open(path, "r") as f:
        directory = _read_record(f.read())
    if not isinstance(directory, dict) or not _is_directory(team_id, directory):
        raise ValueError("The file with this team's email lists is damaged.")
    _normalize_directory(directory)
    return directory


def count_mail_contacts(team_id: str) -> Optional[int]:
    """How many contacts the team's directory has, or None if its file is
    damaged and nobody can tell. (Raises if the folder it is in cannot be
    entered. Then it cannot be deleted either.)"""
    if not _directory_file(team_id).exists():
        return 0
    found, damaged = _directories_of([team_id])
    return None if damaged else sum(len(directory.get("contacts") or []) for directory in found)


def _normalize_directory(directory: Dict[str, Any]) -> None:
    for contact in directory.get("contacts") or []:
        normalize_contact(contact)
    directory.setdefault("events", [])
    for event in directory["events"]:
        event.setdefault("contacts", [])
        event.setdefault("playerIds", [])
        for contact in event["contacts"]:
            normalize_contact(contact)


class DirectoryFull(ValueError):
    """There is as much of something in a team's directory as there may be.
    The text names the limit and what to do."""


def _check_size(directory: Dict[str, Any]) -> None:
    """Refuse what a coach has entered when the directory as a whole is
    larger with it than ``config.MAIL_MAX_DIRECTORY_KB``, and larger than it
    was. Asked before anything is written, the index of addresses included;
    not asked of a mark, a setting or anything that removes."""
    most = config.MAIL_MAX_DIRECTORY_KB
    size = len(json.dumps(directory, separators=(",", ":"))) if most else 0
    if size > most * 1024 and size > _directory_file(directory["teamId"]).stat().st_size:
        raise DirectoryFull(f"The team's directory is full: it can hold {most} KB of text. "
                            "Remove what is no longer needed first.")


@contextmanager
def _changing_names(team_id: str):
    """Held while an address name of a team changes, until its directory is
    stored: an index made anew in between would be made without the change."""
    with entity_lock(f"mail:{team_id}"), _slugs.lock():
        yield


def _save_directory(directory: Dict[str, Any]) -> None:
    directory["updatedAt"] = _now()
    atomic_write_json(_directory_file(directory["teamId"]), directory)


def create_mail_directory(team_id: str, slug: str, display_name: str) -> Dict[str, Any]:
    """Create the directory for a team and claim its slug.

    Raises:
        ValueError: slug already taken by another team, or directory exists.
    """
    display_name = clean_display_name(display_name)
    with _changing_names(team_id):
        if _directory_file(team_id).exists():
            raise ValueError("Mail is already configured for this team.")
        with _slugs.update() as index:
            # What a delete that was stopped has left. It would also speak for
            # the age of the new directory (_is_older_than_the_name).
            _slugs.drop(index, [team_id])
            _claim_slug(index, slug, team_id)
        directory = {
            "teamId": team_id,
            "slug": slug,
            "displayName": display_name or slug,
            "createdAt": _now(),
            "updatedAt": _now(),
            "lists": default_lists(display_name),
            "contacts": [],
        }
        _save_directory(directory)
        return directory


def update_mail_settings(team_id: str, *, slug: Optional[str] = None,
                         display_name: Optional[str] = None) -> Dict[str, Any]:
    """Change the slug and/or display name. Slug changes re-point the index.

    Raises:
        FileNotFoundError: no directory for the team.
        ValueError: the new slug is taken.
    """
    if display_name is not None:
        display_name = clean_display_name(display_name)
    with _changing_names(team_id):
        directory = get_mail_directory(team_id)
        if directory is None:
            raise FileNotFoundError(team_id)
        # The name in the directory counts as a new one if mail to it does not
        # come to the team: a change was not stored, or another team has that
        # address (_index_entry_add). So the coach gets it back, or is told.
        if slug and (slug != directory["slug"] or not _has_name(team_id, slug)):
            for contact in directory["contacts"]:
                if contact.get("alias") == slug:
                    raise ValueError(f"The address name \"{slug}\" is already {contact['name']}'s player address name.")
            for event in directory.get("events") or []:
                if event.get("slug") == slug:
                    raise ValueError(f"The address name \"{slug}\" is already the {event['name']} event list's address name.")
            with _slugs.update() as index:
                _claim_slug(index, slug, team_id)
                # Event addresses carry the slug: cudo-states → cudo-mixed-states.
                events = [e["slug"] for e in directory.get("events", [])]
                _sync_event_locals(index, team_id, slug, events, new=events)
                # So do the players': alice-cudo → alice-cudo-mixed. None of
                # them may come out as an event list's address, another
                # team's or this one's: an event address is matched first.
                # (Raising here leaves the index as it was.)
                for contact in directory["contacts"]:
                    alias = contact.get("alias")
                    owner = (index.get("events") or {}).get(f"{alias}-{slug}") if alias else None
                    if owner:
                        mine = owner.get("team") == team_id and find_mail_event_by_slug(directory, owner.get("event"))
                        whose = f"this team's {mine['name']} event list" if mine else "another team's event list"
                        raise ValueError(
                            f"With the address name \"{slug}\", {contact['name']}'s address would be the "
                            f"address of {whose}; pick another name.")
            directory["slug"] = slug
        if display_name is not None:
            directory["displayName"] = display_name or directory["slug"]
        _save_directory(directory)
        return directory


def team_has_mail(team_id: str) -> bool:
    """Whether anything mail-related is stored for the team: its folder
    (directory, held mail, logs) or an address name claimed in its name. Looks
    for both in any case: ``delete_mail_directory`` needs the index as well,
    and whoever is about to delete a team hears from here, with nothing gone
    yet, if it cannot be had (RecordsUnreadable)."""
    named = team_id in _slugs.load()["byTeam"]
    return named or _team_dir(team_id).exists()


def delete_mail_directory(team_id: str) -> bool:
    """Remove everything mail-related for a team (team erasure). Returns
    whether anything existed.

    A team's folder is made by ``create_mail_directory`` and by nothing
    else. The log, the delivery records and the held mail are written only
    while it is there, each under a lock this takes too, so a message being
    relayed at this moment, or a delivery report that comes in days later,
    is written before the folder goes (and goes with it) or not at all.
    """
    with entity_lock(f"mail:{team_id}"), entity_lock(f"mail-log:{team_id}"), \
            entity_lock(f"mail-delivery:{team_id}"), entity_lock(f"mail-held:{team_id}"):
        # The folder first, and then the team's addresses. Stopped in
        # between, that leaves addresses that lead nowhere. The other way
        # round, an index made anew would give the team its addresses back.
        existed = _team_dir(team_id).exists()
        if existed:
            _rmtree(_team_dir(team_id))
        with _slugs.update() as index:
            _slugs.drop(index, [team_id])
        for provider_id in [p for p, team in _send_teams.items() if team == team_id]:
            _send_teams.pop(provider_id, None)
        return existed


def _rmtree(path: Path) -> None:
    for child in sorted(path.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        if child.is_dir():
            child.rmdir()
        else:
            child.unlink(missing_ok=True)
    path.rmdir()


def list_mail_directories() -> List[Dict[str, Any]]:
    """Every team directory on disk (bounce intake scans these). One that is
    damaged is left out."""
    return _directories_of(None)[0]


# ==========================================================================
# Lists
# ==========================================================================

def update_mail_list(team_id: str, kind: str, updates: Dict[str, Any]) -> Dict[str, Any]:
    """Change one list's settings. Unknown fields are ignored; bad values raise
    ValueError with a user-facing message."""
    if kind not in LIST_KINDS:
        raise ValueError(f"Unknown list: {kind}")
    with entity_lock(f"mail:{team_id}"):
        directory = get_mail_directory(team_id)
        if directory is None:
            raise FileNotFoundError(team_id)
        current = directory["lists"].setdefault(kind, default_lists(directory["displayName"])[kind])
        for field in LIST_FIELDS:
            if field not in updates:
                continue
            value = updates[field]
            if field == "enabled":
                current["enabled"] = bool(value)
            elif field == "postPolicy":
                if not isinstance(value, list) or not value:
                    raise ValueError("postPolicy must be a non-empty list.")
                kinds = list(dict.fromkeys(str(v) for v in value))
                if "anyone" in kinds:
                    current["postPolicy"] = ["anyone"]
                else:
                    bad = [k for k in kinds if k not in POSTER_KINDS]
                    if bad:
                        raise ValueError(f"Unknown poster kind(s): {', '.join(bad)}")
                    current["postPolicy"] = kinds
            elif field == "subjectTag":
                tag = _addresses.one_line(value)
                if len(tag) > 40:
                    raise ValueError("Subject tag is too long (40 characters max).")
                current["subjectTag"] = tag
            elif field == "replyTo":
                if value not in REPLY_TO_MODES:
                    raise ValueError(f"replyTo must be one of {', '.join(REPLY_TO_MODES)}.")
                current["replyTo"] = value
        _save_directory(directory)
        return current


# ==========================================================================
# Contacts
# ==========================================================================

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _clean_emails(value: Any) -> List[str]:
    """Parse one address, a separated string, or a list into a clean list.

    Accepts ``"a@x.test"``, ``"a@x.test, b@y.test"`` (commas, semicolons or
    whitespace) or ``["a@x.test", "b@y.test"]``; lowercases, dedupes, keeps
    order, and rejects anything that is not shaped like an address.
    """
    if value is None:
        return []
    if isinstance(value, str):
        parts = re.split(r"[,;\s]+", value)
    elif isinstance(value, list):
        parts = [str(v) for v in value]
    else:
        raise ValueError("emails must be an address, a comma-separated string, or a list.")
    cleaned: List[str] = []
    for part in parts:
        address = part.strip().lower()
        if not address:
            continue
        if len(address) > _addresses.ADDRESS_MAX or not _EMAIL_RE.match(address):
            raise ValueError(f"\"{part.strip()[:80]}\" is not a valid email address.")
        if address not in cleaned:
            cleaned.append(address)
    most = config.MAIL_MAX_ADDRESSES_PER_CONTACT
    if most and len(cleaned) > most:
        raise ValueError(f"A contact can have {most} email addresses at most.")
    return cleaned


def _clean_player_ids(value: Any) -> List[str]:
    """The players a contact or an event list names, each once."""
    ids = value or []
    if not isinstance(ids, list) or not all(is_valid_id(i) for i in ids):
        raise ValueError("playerIds must be a list of player ids.")
    return list(dict.fromkeys(ids))


def _clean_contact_updates(updates: Dict[str, Any]) -> Dict[str, Any]:
    clean: Dict[str, Any] = {}
    if "kind" in updates:
        if updates["kind"] not in CONTACT_KINDS:
            raise ValueError(f"kind must be one of {', '.join(CONTACT_KINDS)}.")
        clean["kind"] = updates["kind"]
    if "name" in updates:
        name = _addresses.one_line(updates["name"])
        if not name:
            raise ValueError("Name is required.")
        if len(name) > 80:
            raise ValueError("Name is too long (80 characters max).")
        clean["name"] = name
    if "emails" in updates or "email" in updates:
        raw = updates["emails"] if "emails" in updates else updates["email"]
        clean["emails"] = _clean_emails(raw)
        clean["email"] = clean["emails"][0] if clean["emails"] else None
    if "playerIds" in updates:
        clean["playerIds"] = _clean_player_ids(updates["playerIds"])
    if "alias" in updates:
        alias = updates["alias"]
        clean["alias"] = str(alias).strip().lower() if alias else None
    if "status" in updates:
        if updates["status"] not in CONTACT_STATUSES:
            raise ValueError(f"status must be one of {', '.join(CONTACT_STATUSES)}.")
        clean["status"] = updates["status"]
    if "optOut" in updates:
        opt = updates["optOut"] or []
        if not isinstance(opt, list):
            raise ValueError("optOut must be a list of list kinds.")
        bad = [k for k in opt if k not in LIST_KINDS]
        if bad:
            raise ValueError(f"Unknown list kind(s) in optOut: {', '.join(map(str, bad))}")
        clean["optOut"] = list(dict.fromkeys(opt))
    if "notes" in updates:
        notes = _addresses.whole_text(updates["notes"]).strip()
        if len(notes) > 500:
            raise ValueError("Notes are too long (500 characters max).")
        clean["notes"] = notes
    return clean


ERASED_PLAYER_MESSAGE = "That player was permanently erased and cannot be added again."


def _erased_among(team_id: str, player_ids: Iterable[Any]) -> set:
    """Which of ``player_ids`` were permanently erased, as far as this team
    is concerned (storage/tombstones.py)."""
    ids = [i for i in player_ids if isinstance(i, str)]
    if not ids or not tombstones.any_erased_players():
        return set()
    erased, _ = tombstones.lookup_for_team(team_id, ids)
    return set(erased)


def _drop_erased_players(team_id: str, clean: Dict[str, Any]) -> set:
    """Take permanently erased players out of an inbound ``playerIds``.

    The admin screen sends what it has loaded, so one that was opened before
    an erasure still lists the player. The rest of the edit is kept. Returns
    the IDs that were dropped; what the record then needs (a parent has to be
    linked to somebody) is for the validators that follow.
    """
    ids = clean.get("playerIds")
    if not ids:
        return set()
    erased = _erased_among(team_id, ids)
    if erased:
        clean["playerIds"] = [i for i in ids if i not in erased]
    return erased


def _validate_contact(directory: Dict[str, Any], contact: Dict[str, Any],
                      *, exclude_id: Optional[str] = None) -> None:
    """Cross-record rules: alias unique within the team; a player contact
    needs exactly one playerId and an alias; non-players carry no alias."""
    kind = contact["kind"]
    alias = contact.get("alias")
    player_ids = contact.get("playerIds") or []
    if kind == "player":
        if len(player_ids) != 1:
            raise ValueError("A player contact must be linked to exactly one player.")
        if not alias:
            raise ValueError("A player contact needs an address name.")
    else:
        if alias:
            raise ValueError("Only player contacts have an address name.")
        if kind == "guardian" and not player_ids:
            raise ValueError("A guardian must be linked to at least one player.")
    emails = contact.get("emails") or []
    if not emails and kind != "player":
        raise ValueError("An email address is required.")
    if alias:
        index = _slugs.load()
        if not any(c["id"] == exclude_id and c.get("alias") == alias for c in directory["contacts"]):
            _assert_every_name_known(index)  # It is a new one
        local = f"{alias}-{directory['slug']}"
        event_owner = (index.get("events") or {}).get(local)
        if event_owner:
            raise ValueError(f"The address name \"{alias}\" would clash with an event list's address.")
        # In the subdomain spelling (alice@cudo.<base>) an alias shares its
        # namespace with the team's own name and its event names.
        if alias == directory["slug"]:
            raise ValueError(f"The address name \"{alias}\" is the team's own address name.")
        for event in directory.get("events") or []:
            if event.get("slug") == alias:
                raise ValueError(f"The address name \"{alias}\" is already the {event['name']} event list's address name.")
    for other in directory["contacts"]:
        if other["id"] == exclude_id:
            continue
        if alias and other.get("alias") == alias:
            raise ValueError(f"The address name \"{alias}\" is already used by {other['name']}.")
        if kind == "player" and other["kind"] == "player" and other.get("playerIds") == player_ids:
            raise ValueError(f"{other['name']} already has an address on this team.")
        if other["kind"] == kind:
            shared = [e for e in emails if e in (other.get("emails") or [])]
            if shared:
                raise ValueError(f"{shared[0]} is already in the directory as {other['name']}.")


def _check_room(held: List[Any], most: int, what: str, of: str) -> None:
    """Refuse one more entry when ``held`` is already at ``most`` (0: no limit)."""
    if most and len(held) >= most:
        raise DirectoryFull(f"{what} is full: it can hold {most} {of}. Remove one that is no longer needed first.")


def add_mail_contact(team_id: str, contact: Dict[str, Any]) -> Dict[str, Any]:
    """Add a contact. ``contact`` carries any of CONTACT_FIELDS; ``kind`` and
    ``name`` are required. Returns the stored record (with id/timestamps)."""
    clean = _clean_contact_updates(contact)
    if "kind" not in clean or "name" not in clean:
        raise ValueError("kind and name are required.")
    if _drop_erased_players(team_id, clean) and clean["kind"] == "player":
        raise ValueError(ERASED_PLAYER_MESSAGE)
    emails = clean.get("emails", [])
    record = {
        "id": _new_id("mc"),
        "kind": clean["kind"],
        "name": clean["name"],
        "emails": emails,
        "email": emails[0] if emails else None,
        "playerIds": clean.get("playerIds", []),
        "alias": clean.get("alias"),
        "status": clean.get("status", "active"),
        "optOut": clean.get("optOut", []),
        "notes": clean.get("notes", ""),
        "bounces": {},
        "createdAt": _now(),
        "updatedAt": _now(),
    }
    with entity_lock(f"mail:{team_id}"):
        directory = get_mail_directory(team_id)
        if directory is None:
            raise FileNotFoundError(team_id)
        _check_room(directory["contacts"], config.MAIL_MAX_CONTACTS, "The team's directory", "contacts")
        _validate_contact(directory, record)
        directory["contacts"].append(record)
        _check_size(directory)
        _save_directory(directory)
    return record


def get_mail_contact(team_id: str, contact_id: str) -> Optional[Dict[str, Any]]:
    directory = get_mail_directory(team_id)
    if directory is None:
        return None
    for contact in directory["contacts"]:
        if contact["id"] == contact_id:
            return contact
    return None


def update_mail_contact(team_id: str, contact_id: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Edit a contact. ``{"bounces": None}`` (or the old ``{"bounce": None}``)
    clears every recorded bounce so the addresses are delivered to again
    (``_clear_marks``: also where another entry has the same address);
    nothing else may write bounce state."""
    clean = _clean_contact_updates(updates)
    _drop_erased_players(team_id, clean)
    clear_bounce = any(k in updates and updates[k] is None for k in ("bounce", "bounces"))
    with entity_lock(f"mail:{team_id}"):
        directory = get_mail_directory(team_id)
        if directory is None:
            raise FileNotFoundError(team_id)
        for contact in directory["contacts"]:
            if contact["id"] != contact_id:
                continue
            candidate = dict(contact)
            candidate.update(clean)
            if clear_bounce:
                candidate["bounces"] = {}
            elif "emails" in clean:
                # An address that was removed takes its bounce record with it.
                candidate["bounces"] = {k: v for k, v in (candidate.get("bounces") or {}).items()
                                        if k in candidate["emails"]}
            _validate_contact(directory, candidate, exclude_id=contact_id)
            candidate["updatedAt"] = _now()
            contact.clear()
            contact.update(candidate)
            if clear_bounce:
                _clear_marks(directory, contact["emails"])
            _check_size(directory)
            _save_directory(directory)
            return contact
    return None


def remove_mail_contact(team_id: str, contact_id: str) -> bool:
    with entity_lock(f"mail:{team_id}"):
        directory = get_mail_directory(team_id)
        if directory is None:
            return False
        before = len(directory["contacts"])
        directory["contacts"] = [c for c in directory["contacts"] if c["id"] != contact_id]
        if len(directory["contacts"]) == before:
            return False
        _save_directory(directory)
        return True


def add_player_contacts(team_id: str, players: Iterable[Tuple[str, str, str]]) -> List[Dict[str, Any]]:
    """Bulk-add player contacts ``(playerId, name, alias)`` skipping players
    that already have one. Used by the alias sync; aliases are pre-computed
    by the caller (mail/directory.py) against the current directory."""
    added = []
    players = list(players)
    erased = _erased_among(team_id, [player_id for player_id, _, _ in players])
    with entity_lock(f"mail:{team_id}"):
        directory = get_mail_directory(team_id)
        if directory is None:
            raise FileNotFoundError(team_id)
        have = {c["playerIds"][0] for c in directory["contacts"]
                if c["kind"] == "player" and c.get("playerIds")}
        most = config.MAIL_MAX_CONTACTS
        for player_id, name, alias in players:
            if player_id in have or player_id in erased:
                continue
            if most and len(directory["contacts"]) >= most:
                logger.warning("mail: the directory of %s is full (%d contacts); the players left get no address",
                               team_id, most)
                break
            record = {
                "id": _new_id("mc"),
                "kind": "player",
                "name": name,
                "emails": [],
                "email": None,
                "playerIds": [player_id],
                "alias": alias,
                "status": "active",
                "optOut": [],
                "notes": "",
                "bounces": {},
                "createdAt": _now(),
                "updatedAt": _now(),
            }
            _validate_contact(directory, record)
            directory["contacts"].append(record)
            have.add(player_id)
            added.append(record)
        if added:
            _save_directory(directory)
    return added


# ==========================================================================
# Event lists
# ==========================================================================

def default_event_settings(display_name: str, event_name: str) -> Dict[str, Any]:
    """Settings for a new event list: on, anyone on the list may post (the
    parents of the players going coordinate carpools and rooms among
    themselves), replies to the list, subject tagged with the team and the
    event ("[CUDO States]")."""
    tag = " ".join(p for p in ((display_name or "").strip(), (event_name or "").strip()) if p) or "Event"
    return {"enabled": True, "postPolicy": ["anyone"], "subjectTag": f"[{tag}]"[:40], "replyTo": "list"}


def _clean_event_updates(updates: Dict[str, Any]) -> Dict[str, Any]:
    clean: Dict[str, Any] = {}
    if "slug" in updates:
        clean["slug"] = _addresses.validate_event_slug(str(updates["slug"] or ""))
    if "name" in updates:
        name = _addresses.one_line(updates["name"])
        if not name:
            raise ValueError("Event name is required.")
        if len(name) > 60:
            raise ValueError("Event name is too long (60 characters max).")
        clean["name"] = name
    if "eventId" in updates:
        value = updates["eventId"]
        value = value.strip() if isinstance(value, str) else value
        if value is not None and not is_valid_id(value):
            raise ValueError("eventId must be an event id or null.")
        clean["eventId"] = value
    if "playerIds" in updates:
        clean["playerIds"] = _clean_player_ids(updates["playerIds"])
    for field in LIST_FIELDS:
        if field not in updates:
            continue
        value = updates[field]
        if field == "enabled":
            clean["enabled"] = bool(value)
        elif field == "postPolicy":
            if not isinstance(value, list) or not value:
                raise ValueError("postPolicy must be a non-empty list.")
            kinds = list(dict.fromkeys(str(v) for v in value))
            if "anyone" in kinds:
                clean["postPolicy"] = ["anyone"]
            else:
                bad = [k for k in kinds if k not in POSTER_KINDS]
                if bad:
                    raise ValueError(f"Unknown poster kind(s): {', '.join(bad)}")
                clean["postPolicy"] = kinds
        elif field == "subjectTag":
            tag = _addresses.one_line(value)
            if len(tag) > 40:
                raise ValueError("Subject tag is too long (40 characters max).")
            clean["subjectTag"] = tag
        elif field == "replyTo":
            if value not in REPLY_TO_MODES:
                raise ValueError(f"replyTo must be one of {', '.join(REPLY_TO_MODES)}.")
            clean["replyTo"] = value
    return clean


def _find_event(directory: Dict[str, Any], event_id: str) -> Optional[Dict[str, Any]]:
    for event in directory.get("events") or []:
        if event["id"] == event_id:
            return event
    return None


def find_mail_event_by_slug(directory: Dict[str, Any], slug: str) -> Optional[Dict[str, Any]]:
    for event in directory.get("events") or []:
        if event.get("slug") == slug:
            return event
    return None


def _validate_event(directory: Dict[str, Any], event: Dict[str, Any], *,
                    exclude_id: Optional[str] = None) -> None:
    for other in directory.get("events") or []:
        if other["id"] == exclude_id:
            continue
        if other.get("slug") == event["slug"]:
            raise ValueError(f"The event address name \"{event['slug']}\" is already used by {other['name']}.")
    if event["slug"] == directory["slug"]:
        raise ValueError(f"The event address name \"{event['slug']}\" is the team's own address name.")
    local = f"{directory['slug']}-{event['slug']}"
    # Within the team, the event address must not be a player's alias address
    # read the other way round (slug ``s``, event ``x-s``, alias ``s-x``), and
    # in the subdomain spelling (states@cudo.<base>) not an alias at all.
    parsed = _addresses.parse_local_part(local, [directory["slug"]])
    reversed_alias = parsed[2] if parsed and parsed[0] == "player" else None
    for contact in directory["contacts"]:
        if contact.get("alias") == event["slug"]:
            raise ValueError(f"The event address name \"{event['slug']}\" is already {contact['name']}'s player address name.")
        if reversed_alias and contact.get("alias") == reversed_alias:
            raise ValueError(f"The address \"{local}\" is already {contact['name']}'s player address.")


def add_mail_event(team_id: str, event: Dict[str, Any]) -> Dict[str, Any]:
    """Create an event list. ``event`` carries ``slug`` and ``name`` (required),
    optionally ``eventId`` (a tournament event to sync the roster from) and
    ``playerIds``. Raises ValueError on a bad or clashing name."""
    clean = _clean_event_updates(event)
    if "slug" not in clean or "name" not in clean:
        raise ValueError("slug and name are required.")
    _drop_erased_players(team_id, clean)
    with _changing_names(team_id):
        directory = get_mail_directory(team_id)
        if directory is None:
            raise FileNotFoundError(team_id)
        record = {
            "id": _new_id("me"),
            "slug": clean["slug"],
            "name": clean["name"],
            "eventId": clean.get("eventId"),
            **default_event_settings(directory["displayName"], clean["name"]),
            "playerIds": clean.get("playerIds", []),
            "contacts": [],
            "createdAt": _now(),
            "updatedAt": _now(),
        }
        for field in LIST_FIELDS:
            if field in clean:
                record[field] = clean[field]
        _check_room(directory["events"], config.MAIL_MAX_EVENTS, "The team's set of event lists", "event lists")
        _validate_event(directory, record)
        directory["events"].append(record)
        _check_size(directory)
        with _slugs.update() as index:
            _sync_event_locals(index, team_id, directory["slug"],
                               [e["slug"] for e in directory["events"]], new=[record["slug"]])
        _save_directory(directory)
    return record


def get_mail_event(team_id: str, event_id: str) -> Optional[Dict[str, Any]]:
    directory = get_mail_directory(team_id)
    return _find_event(directory, event_id) if directory else None


def update_mail_event(team_id: str, event_id: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Edit an event list's name, address name, settings, linked tournament
    event or the roster players on it. None when the list does not exist."""
    clean = _clean_event_updates(updates)
    _drop_erased_players(team_id, clean)
    with _changing_names(team_id):
        directory = get_mail_directory(team_id)
        if directory is None:
            raise FileNotFoundError(team_id)
        event = _find_event(directory, event_id)
        if event is None:
            return None
        candidate = {**event, **clean}
        _validate_event(directory, candidate, exclude_id=event_id)
        renamed = candidate["slug"] != event["slug"]
        candidate["updatedAt"] = _now()
        event.clear()
        event.update(candidate)
        _check_size(directory)
        if renamed:
            with _slugs.update() as index:
                _sync_event_locals(index, team_id, directory["slug"],
                                   [e["slug"] for e in directory["events"]], new=[event["slug"]])
        _save_directory(directory)
        return event


def remove_mail_event(team_id: str, event_id: str) -> bool:
    with _changing_names(team_id):
        directory = get_mail_directory(team_id)
        if directory is None:
            return False
        before = len(directory["events"])
        directory["events"] = [e for e in directory["events"] if e["id"] != event_id]
        if len(directory["events"]) == before:
            return False
        with _slugs.update() as index:
            _sync_event_locals(index, team_id, directory["slug"], [e["slug"] for e in directory["events"]])
        _save_directory(directory)
        return True


def _validate_event_contact(event: Dict[str, Any], contact: Dict[str, Any], *,
                            exclude_id: Optional[str] = None) -> None:
    """Pickup players and their guardians: a player carries exactly one id
    (its own pickup id, which its guardians point at), a guardian at least
    one; nobody has an alias; an address appears once per kind."""
    kind = contact["kind"]
    if kind not in EVENT_CONTACT_KINDS:
        raise ValueError("An event list holds pickup players and their parents / guardians only.")
    if contact.get("alias"):
        raise ValueError("Pickup players do not get their own address.")
    player_ids = contact.get("playerIds") or []
    if kind == "player" and len(player_ids) != 1:
        raise ValueError("A pickup player carries exactly one id.")
    if kind == "guardian":
        pickups = {c["playerIds"][0] for c in event["contacts"] if c["kind"] == "player" and c.get("playerIds")}
        if not player_ids or not all(p in pickups for p in player_ids):
            raise ValueError("A guardian must be linked to a pickup player on this event.")
    emails = contact.get("emails") or []
    if not emails and kind != "player":
        raise ValueError("An email address is required.")
    for other in event["contacts"]:
        if other["id"] == exclude_id:
            continue
        if kind == "player" and other["kind"] == "player" and other.get("playerIds") == player_ids:
            raise ValueError(f"{other['name']} is already on this event list.")
        if other["kind"] == kind:
            shared = [e for e in emails if e in (other.get("emails") or [])]
            if shared:
                raise ValueError(f"{shared[0]} is already on this event list as {other['name']}.")


def add_mail_event_contact(team_id: str, event_id: str, contact: Dict[str, Any]) -> Dict[str, Any]:
    """Add a pickup player (``kind: player``; an id is generated unless
    ``playerIds`` names one, e.g. the tournament event's pickup id) or a
    guardian of one (``playerIds`` naming the pickup ids). Raises KeyError
    for an unknown event list, ValueError for a bad contact."""
    clean = _clean_contact_updates(contact)
    if "kind" not in clean or "name" not in clean:
        raise ValueError("kind and name are required.")
    # An erased pickup player is not let back in under a fresh id either.
    if _drop_erased_players(team_id, clean) and clean["kind"] == "player":
        raise ValueError(ERASED_PLAYER_MESSAGE)
    emails = clean.get("emails", [])
    with entity_lock(f"mail:{team_id}"):
        directory = get_mail_directory(team_id)
        if directory is None:
            raise FileNotFoundError(team_id)
        event = _find_event(directory, event_id)
        if event is None:
            raise KeyError(event_id)
        player_ids = clean.get("playerIds", [])
        if clean["kind"] == "player" and not player_ids:
            player_ids = [_new_id("pickup")]
        record = {
            "id": _new_id("mc"),
            "kind": clean["kind"],
            "name": clean["name"],
            "emails": emails,
            "email": emails[0] if emails else None,
            "playerIds": player_ids,
            "alias": None,
            "status": clean.get("status", "active"),
            "optOut": [],
            "notes": clean.get("notes", ""),
            "bounces": {},
            "createdAt": _now(),
            "updatedAt": _now(),
        }
        _check_room(event["contacts"], config.MAIL_MAX_EVENT_CONTACTS, "This event list", "contacts of its own")
        _validate_event_contact(event, record)
        event["contacts"].append(record)
        event["updatedAt"] = _now()
        _check_size(directory)
        _save_directory(directory)
    return record


def update_mail_event_contact(team_id: str, event_id: str, contact_id: str,
                              updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    clean = _clean_contact_updates(updates)
    clean.pop("kind", None)        # a pickup stays a pickup, a guardian a guardian
    clean.pop("alias", None)       # and nobody on an event list has an address of their own
    _drop_erased_players(team_id, clean)
    clear_bounce = any(k in updates and updates[k] is None for k in ("bounce", "bounces"))
    with entity_lock(f"mail:{team_id}"):
        directory = get_mail_directory(team_id)
        if directory is None:
            raise FileNotFoundError(team_id)
        event = _find_event(directory, event_id)
        if event is None:
            raise KeyError(event_id)
        for contact in event["contacts"]:
            if contact["id"] != contact_id:
                continue
            candidate = dict(contact)
            candidate.update(clean)
            if clear_bounce:
                candidate["bounces"] = {}
            elif "emails" in clean:
                candidate["bounces"] = {k: v for k, v in (candidate.get("bounces") or {}).items()
                                        if k in candidate["emails"]}
            _validate_event_contact(event, candidate, exclude_id=contact_id)
            candidate["updatedAt"] = _now()
            contact.clear()
            contact.update(candidate)
            if clear_bounce:
                _clear_marks(directory, contact["emails"])
            event["updatedAt"] = _now()
            _check_size(directory)
            _save_directory(directory)
            return contact
    return None


def remove_mail_event_contact(team_id: str, event_id: str, contact_id: str) -> bool:
    """Remove a pickup player (and the guardians linked only to them) or a
    guardian from an event list."""
    with entity_lock(f"mail:{team_id}"):
        directory = get_mail_directory(team_id)
        if directory is None:
            return False
        event = _find_event(directory, event_id)
        if event is None:
            return False
        target = next((c for c in event["contacts"] if c["id"] == contact_id), None)
        if target is None:
            return False
        kept = []
        gone = set(target.get("playerIds") or []) if target["kind"] == "player" else set()
        for contact in event["contacts"]:
            if contact["id"] == contact_id:
                continue
            if gone and contact["kind"] == "guardian":
                remaining = [p for p in (contact.get("playerIds") or []) if p not in gone]
                if not remaining:
                    continue
                contact["playerIds"] = remaining
            kept.append(contact)
        event["contacts"] = kept
        event["updatedAt"] = _now()
        _save_directory(directory)
        return True


# ==========================================================================
# Bounces and complaints
# ==========================================================================

def _clear_marks(directory: Dict[str, Any], emails: Iterable[str]) -> None:
    """Take the marks of ``emails`` off every entry of the team's directory
    and its event lists. A mark is about the address and stops the team's
    mail to it whichever entry it is kept on (policy.team_blocked), so an
    address a coach clears is clear on all of them."""
    cleared = set(emails)
    everyone = list(directory["contacts"]) + [c for e in directory.get("events", []) for c in e["contacts"]]
    for contact in everyone:
        marks = contact.get("bounces") or {}
        if cleared & set(marks):
            contact["bounces"] = {k: v for k, v in marks.items() if k not in cleared}
            contact["updatedAt"] = _now()


# A mark gives way only to one that weighs as much or more: a temporary
# failure reported late does not lift a permanent one, and nothing but a
# coach lifts a complaint.
_BOUNCE_WEIGHT = {"soft": 1, "hard": 2, "complaint": 3}


def record_mail_bounce(email: str, kind: str, detail: str = "",
                       provider_id: Optional[str] = None) -> Optional[int]:
    """Record a failure or complaint notice for one address of one send.

    ``provider_id`` is the SES message id the notice names: the send it is
    about. The notices are the sending identity's, so they arrive for any
    mail that left from it, whoever sent it. Only a send this server has on
    record as having gone to ``email`` counts (``find_mail_send_to``, the
    test ``record_mail_delivery`` applies): a relayed or released list
    message, or a team's test message. For any other notice nothing is
    written and the answer is None.

    For a send that counts, the team whose send it was marks every contact
    of its own that has this address (its event lists' contacts included),
    and its log gets a line. No other team is touched: what one team's mail
    met at an address says nothing about another team's. Returns how many
    of the team's contacts have the address; 0 when none does (a coach's own
    address, taken from the team's members).

    ``kind`` is ``hard`` (permanent bounce), ``soft`` (transient) or
    ``complaint``. Hard bounces and complaints stop the team's mail to the
    address until a coach clears them (policy.py); soft ones are
    informational. A mark already standing is replaced only by one that
    weighs as much or more (``_BOUNCE_WEIGHT``); the log line is written
    either way.

    When a relayed log row carries ``provider_id``, the bounce row is tied
    to that row (``relayedId``, and the row's list and subject), which is
    what lets the activity view show "8 recipients, 1 bounced" on the
    message itself.
    """
    email = _addresses.normalize_email(email or "")
    team_id = find_mail_send_to(provider_id, email)
    if not team_id:
        return None
    found = 0
    with entity_lock(f"mail:{team_id}"):
        directory = get_mail_directory(team_id)
        if directory is None:
            return 0
        relayed = find_mail_log_by_provider(team_id, provider_id)
        record = {"at": _now(), "kind": kind, "detail": detail[:200]}
        if relayed:
            record["subject"] = relayed.get("subject") or ""
            record["relayedId"] = relayed.get("id")
        changed = False
        everyone = list(directory["contacts"]) + [c for e in directory.get("events", []) for c in e["contacts"]]
        for contact in everyone:
            if email not in (contact.get("emails") or []):
                continue
            found += 1
            standing = (contact.get("bounces") or {}).get(email) or {}
            if _BOUNCE_WEIGHT.get(standing.get("kind"), 0) > _BOUNCE_WEIGHT.get(kind, 0):
                continue
            contact.setdefault("bounces", {})[email] = dict(record)
            contact["updatedAt"] = _now()
            changed = True
        if changed:
            _save_directory(directory)
        if found:
            append_mail_log(team_id, {
                "action": "bounce" if kind != "complaint" else "complaint",
                "list": relayed.get("list") if relayed else None,
                "from": email,
                "fromName": None,
                "subject": (relayed.get("subject") or "") if relayed else detail[:120],
                "detail": detail[:200],
                "recipients": 0,
                "reason": kind,
                "providerId": provider_id,
                "relayedId": relayed.get("id") if relayed else None,
            })
    return found


def find_mail_log_by_provider(team_id: str, provider_id: str, limit: int = 5000) -> Optional[Dict[str, Any]]:
    """The relayed (or released) row one of whose sends carried this SES
    message id, searching the newest ``limit`` rows; None when unknown.
    A bounce arrives minutes to days after the send, so recent is enough."""
    if not provider_id:
        return None
    for entry in read_mail_log(team_id, limit=limit):
        if entry.get("action") not in ("relayed", "released"):
            continue
        if entry.get("providerId") == provider_id or provider_id in (entry.get("providerIds") or []):
            return entry
    return None


def attach_bounces(entries: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Give every relayed/released row in ``entries`` the bounce and
    complaint rows that point at it, as ``bounces``: ``[{at, email, kind,
    detail}, …]``. Joins within the given rows only: a bounce row is always
    newer than the row it points at, so a newest-first page that holds the
    relayed row holds its bounces too."""
    by_relayed: Dict[str, List[Dict[str, Any]]] = {}
    by_provider: Dict[str, List[Dict[str, Any]]] = {}
    for e in entries:
        if e.get("action") in ("bounce", "complaint") and (e.get("relayedId") or e.get("providerId")):
            item = {"id": e.get("id"), "at": e.get("at"), "email": e.get("from"), "kind": e.get("reason"),
                    "detail": e.get("detail") or e.get("subject") or ""}
            if e.get("relayedId"):
                by_relayed.setdefault(e["relayedId"], []).append(item)
            if e.get("providerId"):
                by_provider.setdefault(e["providerId"], []).append(item)
    for e in entries:
        if e.get("action") not in ("relayed", "released"):
            continue
        # By row id, and by send id too: a grouped relay logs one row per
        # player alias, all carrying the same send ids, and a bounce of the
        # shared coach copy belongs on every one of those rows.
        found: Dict[str, Dict[str, Any]] = {}
        for item in by_relayed.get(e.get("id") or "", []):
            found[item["id"]] = item
        for pid in e.get("providerIds") or ([e["providerId"]] if e.get("providerId") else []):
            for item in by_provider.get(pid, []):
                found[item["id"]] = item
        e["bounces"] = [{k: v for k, v in item.items() if k != "id"} for item in found.values()]
    return entries


# ==========================================================================
# Log
# ==========================================================================

def append_mail_log(team_id: str, entry: Dict[str, Any]) -> Dict[str, Any]:
    """Append one line to this month's log. Adds ``id`` and ``at``.

    A team with no mail folder (it has no email lists, or was erased while
    the message was on its way) keeps no log: the entry is returned and
    nothing is written (``delete_mail_directory``).
    """
    record = {"id": _new_id("ml"), "at": _now()}
    record.update(entry)
    log_dir = _log_dir(team_id)
    path = log_dir / f"{record['at'][:7]}.jsonl"
    with entity_lock(f"mail-log:{team_id}"):
        if not _team_dir(team_id).is_dir():
            return record
        log_dir.mkdir(exist_ok=True)
        _append_record(path, record)
    return record


def _lines_from_the_end(path: Path, block: int = 1 << 16) -> Iterable[bytes]:
    """The lines of a file, last first, read a block at a time from its end,
    so that the newest lines of a long file cost what they weigh and no more."""
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        position = f.tell()
        rest = b""
        while position > 0:
            step = min(block, position)
            position -= step
            f.seek(position)
            lines = (f.read(step) + rest).split(b"\n")
            rest = lines[0]                 # may be the end of a line that starts further up
            for line in reversed(lines[1:]):
                yield line
        yield rest


def read_mail_log(team_id: str, limit: int = 100) -> List[Dict[str, Any]]:
    """Newest ``limit`` entries, newest first."""
    log_dir = _log_dir(team_id)
    if not log_dir.exists():
        return []
    entries: List[Dict[str, Any]] = []
    for path in sorted(log_dir.glob("*.jsonl"), reverse=True):
        for line in _lines_from_the_end(path):
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(_read_record(line))
            except (ValueError, UnicodeDecodeError):
                continue
            if len(entries) >= limit:
                return entries
    return entries


# A stored message is handed over again, or released, within the days the
# queue or a hold keeps it, so what became of it before is in the newest
# monthly files.
_REPEAT_MONTHS = 2


def mail_log_shows(team_id: str, message: str, list_key: str, actions: Iterable[str]) -> bool:
    """Whether the activity log has a row for this stored message (the
    relay's key for it) at this list, with one of ``actions``. Asked for
    every message that arrives, so only a line that holds the key is read
    as a row."""
    log_dir = _log_dir(team_id)
    if not message or not log_dir.exists():
        return False
    wanted, needle = set(actions), message.encode("utf-8")
    for path in sorted(log_dir.glob("*.jsonl"), reverse=True)[:_REPEAT_MONTHS]:
        for line in _lines_from_the_end(path):
            if needle not in line:
                continue
            try:
                entry = json.loads(line)
            except (ValueError, UnicodeDecodeError):
                continue
            if (entry.get("messageKey") == message and entry.get("list") == list_key
                    and entry.get("action") in wanted):
                return True
    return False


# How far back the last messages of one sender are looked for.
_SENDER_MONTHS = 12


def last_mail_from(team_id: str, email: str, count: int) -> List[Dict[str, Any]]:
    """The last ``count`` messages from an address that went out on the
    team's lists, newest first: one row of the activity log for each,
    however many lists it was sent to."""
    log_dir = _log_dir(team_id)
    if not email or count < 1 or not log_dir.exists():
        return []
    found: List[Dict[str, Any]] = []
    seen, needle = set(), json.dumps(email).encode("utf-8")
    for path in sorted(log_dir.glob("*.jsonl"), reverse=True)[:_SENDER_MONTHS]:
        for line in _lines_from_the_end(path):
            if needle not in line:
                continue
            try:
                entry = json.loads(line)
            except (ValueError, UnicodeDecodeError):
                continue
            message = entry.get("messageKey") or entry.get("messageId") or entry.get("id")
            if entry.get("from") != email or entry.get("action") not in ("relayed", "released") or message in seen:
                continue
            seen.add(message)
            found.append(entry)
            if len(found) == count:
                return found
    return found


def _rewrite_log(team_id: str, keep, edit=None, *, dry_run: bool = False) -> Tuple[int, int]:
    """Drop log lines for which ``keep(entry)`` is false, and change the ones
    for which ``edit(entry)`` (which edits the entry in place) answers true.
    Returns ``(dropped, edited)``. With ``dry_run`` nothing is written.

    A line that cannot be parsed is kept as it is.
    """
    log_dir = _log_dir(team_id)
    if not log_dir.exists():
        return 0, 0
    dropped = edited = 0
    with entity_lock(f"mail-log:{team_id}"):
        for path in sorted(log_dir.glob("*.jsonl")):
            with open(path, "r") as f:
                lines = f.readlines()
            kept = []
            touched = False
            for line in lines:
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    kept.append(line)
                    continue
                if not isinstance(entry, dict):
                    kept.append(line)
                elif not keep(entry):
                    dropped += 1
                    touched = True
                elif edit is not None and edit(entry):
                    kept.append(json.dumps(entry) + "\n")
                    edited += 1
                    touched = True
                else:
                    kept.append(line)
            if touched and not dry_run:
                tmp = path.with_suffix(".jsonl.tmp")
                with open(tmp, "w") as f:
                    f.writelines(kept)
                tmp.replace(path)
    return dropped, edited


# ==========================================================================
# Delivery tracking
# ==========================================================================
#
# {teamId}/delivery/{YYYY-MM}.jsonl holds one line per fact about one
# outbound send: who it went to (``sent``), and what the provider reported
# for one recipient afterwards (``delivered``, ``delayed``, ``bounced``,
# ``complaint``, ``rejected``). It is kept apart from the activity log
# because it is per recipient (a list of 53 is 54 lines or more per message,
# and the log view reads the newest N lines) and because it is the one place
# that holds every recipient's address for every message: it has a shorter
# retention than the log and its own erasure pass.
#
# "Delivered" is the receiving mail server accepting the message. What that
# server does next (inbox, spam folder, a quarantine digest) is invisible
# from here.

DELIVERY_RETENTION_MONTHS = 3
DELIVERY_EVENTS = ("delivered", "delayed", "bounced", "complaint", "rejected")
# One recipient, several facts on record: the worst news wins, and
# "delivered" replaces an earlier "delayed".
_DELIVERY_RANK = {"complaint": 5, "bounced": 4, "rejected": 3, "delivered": 2, "delayed": 1}
# Ids that name no particular send (the null transport, an SES call that
# returned no id): nothing can ever be reported against them.
_UNTRACKED_IDS = frozenset({"", "none", "ses"})
_TRACKED_ACTIONS = ("relayed", "released", "test")
_send_teams: Dict[str, str] = {}      # provider id → team, for sends this process recorded


def _delivery_dir(team_id: str) -> Path:
    return _team_dir(team_id) / "delivery"


def _remember_send(provider_id: str, team_id: str) -> None:
    if len(_send_teams) > 5000:
        _send_teams.clear()
    _send_teams[provider_id] = team_id


def _append_delivery(team_id: str, record: Dict[str, Any], *,
                     only_if=None) -> Optional[Dict[str, Any]]:
    """Add one line to this month's delivery file. Returns the line, or None
    when nothing was written: the team has no mail folder (as for the log,
    ``append_mail_log``), or ``only_if``, asked under the lock a scrub of
    these files holds, said no."""
    record = {"at": _now(), **record}
    directory = _delivery_dir(team_id)
    path = directory / f"{record['at'][:7]}.jsonl"
    with entity_lock(f"mail-delivery:{team_id}"):
        if not _team_dir(team_id).is_dir():
            return None
        if only_if is not None and not only_if():
            return None
        directory.mkdir(exist_ok=True)
        _append_record(path, record)
    return record


def _sent_to(team_id: str, provider_id: str, email: str) -> bool:
    """Whether this send is on record as having gone to this address. An
    address erased since is no longer among its recipients
    (``scrub_mail_delivery``)."""
    return any(
        record.get("event") == "sent" and record.get("providerId") == provider_id
        and email in (record.get("to") or [])
        for record in _read_delivery(team_id))


def _read_delivery(team_id: str) -> List[Dict[str, Any]]:
    """Every retained delivery record, oldest first."""
    directory = _delivery_dir(team_id)
    if not directory.exists():
        return []
    records: List[Dict[str, Any]] = []
    for path in sorted(directory.glob("*.jsonl")):
        with open(path, "r") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    records.append(_read_record(line))
                except json.JSONDecodeError:
                    continue
    return records


def record_mail_sends(team_id: str, batches: Iterable[Dict[str, Any]], *,
                      lists: Optional[Iterable[str]] = None,
                      message: Optional[str] = None) -> int:
    """Remember who each provider call went to, so delivery events (which
    name a call's message id) can be laid against the recipients expected.

    ``batches`` is what ``transport.send_batches`` returns. ``lists`` is the
    list keys the send belongs to: a grouped player-alias relay makes one
    send per audience, and each alias's log row shows only its own.
    ``message`` names the stored message that was relayed (the relay's key
    for it), which is how a second attempt at the same message finds who
    already has it (``mail_sends_of``). Returns how many sends were
    recorded.
    """
    lists = list(lists or [])
    recorded = 0
    for batch in batches:
        provider_id = str(batch.get("id") or "")
        to = [_addresses.normalize_email(a) for a in (batch.get("recipients") or []) if a]
        if provider_id in _UNTRACKED_IDS or not to:
            continue
        record = {"event": "sent", "providerId": provider_id, "to": to, "lists": lists}
        if message:
            record["message"] = message
        if _append_delivery(team_id, record) is None:
            continue
        _remember_send(provider_id, team_id)
        recorded += 1
    if recorded:
        purge_mail_delivery(team_id)
    return recorded


def mail_sends_of(team_id: str, message: str, lists: Iterable[str]) -> List[Dict[str, Any]]:
    """The sends on record for one message and any of ``lists`` in this team,
    oldest first, each ``{"id": provider id, "recipients": [...]}`` as
    ``transport.send_batches`` gives them. Empty for a message never relayed
    here, and for one relayed under a transport whose sends are not recorded
    (``_UNTRACKED_IDS``)."""
    wanted = set(lists)
    directory = _delivery_dir(team_id)
    if not message or not directory.exists():
        return []
    found: List[Dict[str, Any]] = []
    for path in sorted(directory.glob("*.jsonl"))[-_REPEAT_MONTHS:]:
        with open(path, "r") as f:
            for line in f:
                # Asked for every message that arrives, so only a line that
                # holds the key is read as a record.
                if message not in line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if (record.get("event") == "sent" and record.get("message") == message
                        and wanted & set(record.get("lists") or [])):
                    found.append({"id": record.get("providerId"), "recipients": list(record.get("to") or [])})
    return found


def mail_sends_since(cutoff: datetime) -> List[Tuple[str, datetime, int]]:
    """``(team, when, how many addresses)`` for every send on record since
    ``cutoff``, every team. What the sending limits start from after a
    restart (mail/limits.py). Only the months that can hold such a send are
    opened."""
    base = Path(MAIL_DIR)
    if not base.exists():
        return []
    first_month = cutoff.strftime("%Y-%m")
    out: List[Tuple[str, datetime, int]] = []
    for team_dir in sorted(p for p in base.iterdir() if p.is_dir() and not p.name.startswith("_")):
        directory = team_dir / "delivery"
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.jsonl")):
            if path.stem < first_month:
                continue
            with open(path, "r") as f:
                for line in f:
                    if '"sent"' not in line:
                        continue
                    try:
                        record = json.loads(line)
                        when = datetime.fromisoformat(record["at"])
                    except (ValueError, KeyError, TypeError):
                        continue
                    if record.get("event") == "sent" and when >= cutoff:
                        out.append((team_dir.name, when, len(record.get("to") or [])))
    return out


def find_mail_send_team(provider_id: Optional[str]) -> Optional[str]:
    """The team whose relay made this send, or None when it is not one we
    recorded (a system forward, a coach notice, a send older than the
    retention). Sends made by this process are remembered; after a restart
    the delivery files are searched once per id."""
    provider_id = str(provider_id or "")
    if provider_id in _UNTRACKED_IDS:
        return None
    team_id = _send_teams.get(provider_id)
    if team_id:
        return team_id
    base = Path(MAIL_DIR)
    if not base.exists():
        return None
    for team_dir in sorted(p for p in base.iterdir() if p.is_dir()):
        for record in _read_delivery(team_dir.name):
            if record.get("event") == "sent" and record.get("providerId") == provider_id:
                _remember_send(provider_id, team_dir.name)
                return team_dir.name
    return None


def find_mail_send_to(provider_id: Optional[str], email: str) -> Optional[str]:
    """The team whose recorded send went to this address, or None.

    This is how a notice from the provider is told from one about somebody
    else's mail: the provider's message id was handed to this server when
    it made the send, and the send's recipients were written down then
    (``record_mail_sends``). None when the id is not a recorded send's (a
    notice of a held message, a system forward, Give Feedback, mail this
    server did not send at all, a send older than the retention), and when
    the address is not among that send's recipients as they stand on
    record: it never was, or it was erased since (``scrub_mail_delivery``).

    Which team made a send is remembered for the sends of this process and
    looked up in the delivery files otherwise; who the send went to is read
    from those files every time. So the answer is the same before and after
    a restart, days after the send, for as long as the record is kept
    (``DELIVERY_RETENTION_MONTHS``).
    """
    email = _addresses.normalize_email(email or "")
    team_id = find_mail_send_team(provider_id)
    if not team_id or not email:
        return None
    return team_id if _sent_to(team_id, str(provider_id), email) else None


def record_mail_delivery(provider_id: Optional[str], email: str, event: str, *,
                         when: Optional[str] = None, detail: str = "",
                         seconds: Optional[float] = None) -> Optional[str]:
    """Record what the provider reported for one recipient of one send.

    ``event`` is one of ``DELIVERY_EVENTS``; ``when`` is the provider's own
    timestamp, ``seconds`` how long the delivery took from the send. Returns
    the team it was recorded under, or None when nothing was written: the
    send is not a tracked one, its team's mail is gone, or the address is
    not (or, erased since, no longer) one of the send's recipients. Reports
    come in for days after a send, and one must not write back an address
    that was erased in between.
    """
    if event not in DELIVERY_EVENTS:
        raise ValueError(f"Unknown delivery event: {event}")
    email = _addresses.normalize_email(email or "")
    team_id = find_mail_send_team(provider_id)
    if not team_id or not email:
        return None
    record: Dict[str, Any] = {"event": event, "providerId": str(provider_id), "email": email}
    if when:
        record["when"] = str(when)
    if detail:
        record["detail"] = str(detail)[:300]
    if seconds is not None:
        record["seconds"] = round(float(seconds), 1)
    written = _append_delivery(
        team_id, record,
        only_if=lambda: _sent_to(team_id, record["providerId"], email))
    return team_id if written is not None else None


def _delivery_index(records: Iterable[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    """Delivery records by the send they are about, each list oldest first."""
    index: Dict[str, List[Dict[str, Any]]] = {}
    for record in records:
        index.setdefault(record.get("providerId") or "", []).append(record)
    return index


def mail_delivery_status(team_id: str, entry: Dict[str, Any],
                         index: Optional[Dict[str, List[Dict[str, Any]]]] = None) -> Optional[Dict[str, Any]]:
    """Per-recipient delivery state for one activity-log row.

    None when the row is not a tracked send (it is not a relay, or it
    predates tracking or the retention). Otherwise::

        {"sentAt": iso, "recipients": [{"email", "status", "at", "seconds",
         "detail", "delay"}, …], "counts": {"sent": n, "delivered": n, …,
         "pending": n}, "slowestSeconds": n | None}

    ``status`` is ``pending`` until the provider reports something for that
    address. ``delay`` is the receiving server's last "try again later"
    answer, kept when the message was delivered afterwards so a slow
    delivery says why. ``index`` lets a caller that already read the
    delivery files pass them in (``_delivery_index``).
    """
    if entry.get("action") not in _TRACKED_ACTIONS:
        return None
    ids = {i for i in (entry.get("providerIds") or [entry.get("providerId")]) if i and i not in _UNTRACKED_IDS}
    if not ids:
        return None
    if index is None:
        index = _delivery_index(_read_delivery(team_id))
    # Only this row's sends are looked at, in the order the relay made them.
    ordered = [i for i in (entry.get("providerIds") or [entry.get("providerId")]) if i in ids]
    recipients: Dict[str, Dict[str, Any]] = {}
    mine: List[str] = []
    sent_at = None
    for provider_id in dict.fromkeys(ordered):
        for record in index.get(provider_id, []):
            if record.get("event") != "sent":
                continue
            lists = record.get("lists") or []
            if lists and entry.get("list") and entry["list"] not in lists:
                continue
            if provider_id not in mine:
                mine.append(provider_id)
            sent_at = sent_at or record.get("at")
            for address in record.get("to") or []:
                recipients.setdefault(address, {"email": address, "status": "pending", "at": None,
                                                "seconds": None, "detail": "", "delay": ""})
    if not recipients:
        return None
    for record in (r for provider_id in mine for r in index.get(provider_id, [])):
        event = record.get("event")
        if event not in _DELIVERY_RANK:
            continue
        row = recipients.get(record.get("email"))
        if row is None:
            continue
        if event == "delayed":
            row["delay"] = record.get("detail") or ""
        if _DELIVERY_RANK[event] >= _DELIVERY_RANK.get(row["status"], 0):
            row.update(status=event, at=record.get("when") or record.get("at"),
                       seconds=record.get("seconds"), detail=record.get("detail") or "")
    counts = {"sent": len(recipients), "pending": 0}
    counts.update({event: 0 for event in DELIVERY_EVENTS})
    for row in recipients.values():
        counts[row["status"]] += 1
    times = [row["seconds"] for row in recipients.values() if row["status"] == "delivered" and row["seconds"] is not None]
    return {"sentAt": sent_at, "recipients": list(recipients.values()), "counts": counts,
            "slowestSeconds": max(times) if times else None}


def attach_delivery(team_id: str, entries: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Give every tracked send in ``entries`` its delivery counts as
    ``delivery`` (``{"sent", "delivered", "delayed", "bounced", "complaint",
    "rejected", "pending", "slowestSeconds"}``); None on every other row.
    The per-recipient detail is ``mail_delivery_status``."""
    tracked = any(e.get("action") in _TRACKED_ACTIONS for e in entries)
    index = _delivery_index(_read_delivery(team_id)) if tracked else {}
    for entry in entries:
        status = mail_delivery_status(team_id, entry, index) if index else None
        entry["delivery"] = {**status["counts"], "slowestSeconds": status["slowestSeconds"]} if status else None
    return entries


def purge_mail_delivery(team_id: str, months: int = DELIVERY_RETENTION_MONTHS,
                        today: Optional[datetime] = None) -> int:
    """Delete delivery files older than ``months`` whole months before this
    one. Called on every recorded send, so the store bounds itself."""
    directory = _delivery_dir(team_id)
    if not directory.exists():
        return 0
    today = today or datetime.now(timezone.utc)
    index = today.year * 12 + (today.month - 1) - months
    cutoff = f"{index // 12:04d}-{index % 12 + 1:02d}"
    removed = 0
    with entity_lock(f"mail-delivery:{team_id}"):
        for path in directory.glob("*.jsonl"):
            if path.stem < cutoff:
                path.unlink()
                removed += 1
    return removed


def scrub_mail_delivery(team_id: str, emails: Iterable[str], *,
                        lists: Iterable[str] = (), dry_run: bool = False) -> int:
    """Erase addresses, and the lists of ``lists`` (a player's own address
    names the player), from the delivery records. An address's own event
    lines go, and it is taken out of every send's recipients. A list is
    taken out of every send made for it; a send made for no other list goes
    whole, with what was reported for it. Returns the number of lines removed
    or changed."""
    emails = {_addresses.normalize_email(e) for e in emails if e}
    gone_lists = {key for key in lists if key}
    directory = _delivery_dir(team_id)
    if not (emails or gone_lists) or not directory.exists():
        return 0
    touched = 0
    with entity_lock(f"mail-delivery:{team_id}"):
        parsed = []
        for path in sorted(directory.glob("*.jsonl")):
            with open(path, "r") as f:
                lines = f.readlines()
            records = []
            for line in lines:
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    record = None
                records.append((line, record if isinstance(record, dict) else None))
            parsed.append((path, records))

        # A report can be in a later month's file than its send.
        gone_sends = {
            record.get("providerId")
            for _, records in parsed for _, record in records
            if record and record.get("event") == "sent"
            and isinstance(record.get("lists"), list) and record["lists"]
            and not [key for key in record["lists"] if key not in gone_lists]
        } if gone_lists else set()

        for path, records in parsed:
            kept = []
            changed = 0
            for line, record in records:
                if record is None:
                    kept.append(line)
                    continue
                if record.get("providerId") in gone_sends or record.get("email") in emails:
                    changed += 1
                    continue
                edited = False
                to = record.get("to")
                if isinstance(to, list) and emails & set(to):
                    record["to"] = [a for a in to if a not in emails]
                    edited = True
                    if not record["to"]:
                        changed += 1
                        continue
                made_for = record.get("lists")
                if isinstance(made_for, list) and gone_lists & set(made_for):
                    record["lists"] = [key for key in made_for if key not in gone_lists]
                    edited = True
                if edited:
                    changed += 1
                    kept.append(json.dumps(record) + "\n")
                else:
                    kept.append(line)
            touched += changed
            if changed and not dry_run:
                tmp = path.with_suffix(".jsonl.tmp")
                with open(tmp, "w") as f:
                    f.writelines(kept)
                tmp.replace(path)
    return touched


# ==========================================================================
# Quarantine
# ==========================================================================

class MailStoreFull(Exception):
    """Held mail is at its limit, for the team or for the whole server; the
    message was not kept."""


_MB = 1024 * 1024


def _held(team_id: str) -> Tuple[int, int]:
    """How many messages a team has held, and how many bytes they take."""
    count = size = 0
    try:
        with os.scandir(_quarantine_dir(team_id)) as entries:
            for entry in entries:
                if entry.name.startswith("mq_") and entry.name.endswith(".eml"):
                    count += 1
                    size += entry.stat().st_size
    except FileNotFoundError:
        pass
    return count, size


def _held_elsewhere(team_id: str) -> int:
    """The bytes of every other team's held mail together."""
    if not MAIL_DIR.exists():
        return 0
    return sum(_held(path.name)[1] for path in MAIL_DIR.iterdir()
               if path.is_dir() and not path.name.startswith("_") and path.name != team_id)


def _held_full(count: int, size: int, elsewhere: int) -> str:
    """What there would be too much of if a team held ``count`` messages of
    ``size`` bytes together while the other teams hold ``elsewhere`` bytes:
    their "number", their "size", or "" for neither (each limit 0: none).
    ``config.MAIL_HELD_MB_RESERVED`` megabytes are a team's own, whatever
    the others hold."""
    most, most_mb, server_mb = (config.MAIL_MAX_HELD_MESSAGES, config.MAIL_MAX_HELD_MB,
                                config.MAIL_MAX_HELD_MB_SERVER)
    if most and count > most:
        return "number"
    if most_mb and size > most_mb * _MB:
        return "size"
    if server_mb and size > config.MAIL_HELD_MB_RESERVED * _MB and elsewhere + size > server_mb * _MB:
        return "size"
    return ""


def add_mail_quarantine(team_id: str, item: Dict[str, Any], raw: bytes, *,
                        gives_way: Optional[Callable] = None) -> Dict[str, Any]:
    """Hold a message. ``item`` is the metadata (list, from, subject, reason…);
    ``raw`` the full MIME. Returns the stored metadata with id/at.

    Nothing is held for a team with no mail folder (``append_mail_log``):
    the metadata is returned and nothing is written.

    A held message is kept whole, as large as the mail provider accepts, so
    what is kept has an end (``_held_full``): so many messages and megabytes
    for a team, so many megabytes for all of them. Where this one does not
    fit, ``gives_way`` is asked which others are to be discarded for it
    (``mail/policy.py`` § gives_way). Raises MailStoreFull, with nothing
    written and nothing discarded, when it is this one that is not to be
    kept.
    """
    qdir = _quarantine_dir(team_id)
    record = {"id": _new_id("mq"), "at": _now(), "size": len(raw)}
    record.update(item)
    # Held mail is kept for QUARANTINE_TTL_DAYS and nothing runs on a clock
    # here, so each arrival clears out what is past that.
    purge_expired_quarantine(team_id)
    with entity_lock(f"mail-held:{team_id}"):
        if not _team_dir(team_id).is_dir():
            return record
        count, size = _held(team_id)
        elsewhere = _held_elsewhere(team_id)

        def full(gone: List[Dict[str, Any]]) -> str:
            return _held_full(count + 1 - len(gone), size + len(raw) - sum(int(g.get("size") or 0) for g in gone),
                              elsewhere)

        if full([]):
            going = gives_way(list_mail_quarantine(team_id), record, full) if gives_way else None
            if going is None:
                raise MailStoreFull(team_id)
            for held in going:
                remove_mail_quarantine(team_id, held["id"])
            logger.info("mail: %d held message(s) of %s discarded to make room for one", len(going), team_id)
        qdir.mkdir(exist_ok=True)
        body = qdir / f"{record['id']}.eml"
        try:
            with open(body, "wb") as f:
                f.write(raw)
            atomic_write_json(qdir / f"{record['id']}.json", record)
        except BaseException:
            # A message is held as two files or not at all: one without its
            # record is on no list a coach sees, and would still be counted.
            body.unlink(missing_ok=True)
            raise
    return record


def list_mail_quarantine(team_id: str) -> List[Dict[str, Any]]:
    qdir = _quarantine_dir(team_id)
    if not qdir.exists():
        return []
    items = []
    for path in qdir.glob("mq_*.json"):
        try:
            with open(path, "r") as f:
                items.append(_read_record(f.read()))
        except (json.JSONDecodeError, IOError):
            continue
    items.sort(key=lambda i: i.get("at", ""), reverse=True)
    return items


def get_mail_quarantine(team_id: str, item_id: str) -> Optional[Tuple[Dict[str, Any], bytes]]:
    qdir = _quarantine_dir(team_id)
    meta = qdir / f"{item_id}.json"
    raw = qdir / f"{item_id}.eml"
    if not meta.exists() or not raw.exists():
        return None
    with open(meta, "r") as f:
        item = _read_record(f.read())
    with open(raw, "rb") as f:
        return item, f.read()


def mail_release_lock(team_id: str):
    """The lock a team's held mail is delivered under (mail/relay.py), one
    message at a time: of two requests for the same held message the second
    waits, and then finds the message gone."""
    return entity_lock(f"mail-release:{team_id}")


def remove_mail_quarantine(team_id: str, item_id: str) -> bool:
    qdir = _quarantine_dir(team_id)
    removed = False
    for path in (qdir / f"{item_id}.json", qdir / f"{item_id}.eml"):
        if path.exists():
            path.unlink()
            removed = True
    return removed


def purge_expired_quarantine(team_id: str, days: int = QUARANTINE_TTL_DAYS) -> int:
    """Remove a team's held messages that are past their time. Returns how
    many. A stored message whose record is missing (the server stopped
    between the two files) goes by the date of its file."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    purged = 0
    for item in list_mail_quarantine(team_id):
        try:
            held_at = datetime.fromisoformat(item["at"])
        except (KeyError, ValueError):
            continue
        if held_at < cutoff and remove_mail_quarantine(team_id, item["id"]):
            purged += 1
    try:
        for body in _quarantine_dir(team_id).glob("mq_*.eml"):
            if (not body.with_suffix(".json").exists()
                    and body.stat().st_mtime < cutoff.timestamp()):
                body.unlink(missing_ok=True)
                purged += 1
    except OSError:
        pass
    return purged


def purge_expired_quarantine_everywhere() -> int:
    """``purge_expired_quarantine`` for every team. Run when the server
    starts: a team nobody writes to and whose coaches do not open Email Lists
    would otherwise keep its held mail past its time."""
    purged = 0
    for directory in list_mail_directories():
        team_id = directory.get("teamId")
        if not team_id:
            continue
        try:
            purged += purge_expired_quarantine(team_id)
        except OSError:
            logger.warning("mail: could not clear out held mail past its time for one team",
                           exc_info=True)
    return purged


# ==========================================================================
# Erasure hooks (storage/erasure.py calls these)
# ==========================================================================

def _links_player(directory: Dict[str, Any], player_id: str) -> bool:
    """Whether a team's directory mentions ``player_id`` anywhere: a contact,
    an event list's attendees, or a pickup player (or their guardian) on one."""
    for contact in directory.get("contacts") or []:
        if player_id in (contact.get("playerIds") or []):
            return True
    for event in directory.get("events") or []:
        if player_id in (event.get("playerIds") or []):
            return True
        for contact in event.get("contacts") or []:
            if player_id in (contact.get("playerIds") or []):
                return True
    return False


def _directories_of(teams: Optional[Iterable[str]]) -> Tuple[List[Dict[str, Any]], int]:
    """Every team's directory, or with ``teams`` given only theirs (and then
    nobody else's file is opened). One that is damaged is left out: it must
    not stop whoever goes through them all. The second value says how many
    those are."""
    if teams is None:
        base = Path(MAIL_DIR)
        teams = [path.parent.name for path in base.glob("*/directory.json")] if base.exists() else []
    found, damaged = [], 0
    for team_id in sorted({t for t in teams if isinstance(t, str) and t}):
        try:
            directory = get_mail_directory(team_id)
        except Exception as exc:  # noqa: BLE001 — whatever is wrong with one, the others are asked for
            logger.warning("The email directory of a team is damaged and was left out: %s", type(exc).__name__)
            damaged += 1
            continue
        if directory is not None:
            found.append(directory)
    return found, damaged


def mail_teams_for_player(player_id: str, *, teams: Optional[Iterable[str]] = None) -> List[str]:
    """The teams whose mail directory mentions ``player_id``.

    With ``teams`` given, only those teams' directories are read.
    """
    return [directory["teamId"] for directory in _directories_of(teams)[0]
            if directory.get("teamId") and _links_player(directory, player_id)]


def _drop_player_from_contacts(contacts: List[Dict[str, Any]], player_id: str,
                               removed_emails: set, removed_aliases: set
                               ) -> Tuple[List[Dict[str, Any]], int, bool]:
    """Take ``player_id`` out of one list of contacts (a team's, or an event
    list's). The player's own contact goes; a guardian loses the link and goes
    too once no player is left. Returns ``(kept, removed, changed)``."""
    kept = []
    removed = 0
    changed = False
    for contact in contacts:
        ids = contact.get("playerIds") or []
        if player_id not in ids:
            kept.append(contact)
            continue
        changed = True
        if contact["kind"] == "player":
            removed += 1
            if contact.get("alias"):
                removed_aliases.add(contact["alias"])
            removed_emails.update(contact.get("emails") or [])
            continue
        remaining = [i for i in ids if i != player_id]
        if remaining or contact["kind"] != "guardian":
            contact["playerIds"] = remaining
            contact["updatedAt"] = _now()
            kept.append(contact)
        else:
            removed += 1
            removed_emails.update(contact.get("emails") or [])
    return kept, removed, changed


def _reword_contacts(contacts: List[Dict[str, Any]], reword) -> bool:
    """Run ``reword(holder, key)`` over what is typed about each contact: the
    name, the note, and the subject kept with a bounce. Returns whether any
    contact changed."""
    any_changed = False
    for contact in contacts:
        changed = reword(contact, "name")
        changed = reword(contact, "notes") or changed
        bounces = contact.get("bounces")
        for record in (bounces.values() if isinstance(bounces, dict) else ()):
            if isinstance(record, dict):
                changed = reword(record, "subject") or changed
        if changed:
            contact["updatedAt"] = _now()
            any_changed = True
    return any_changed


def scrub_player_from_mail(player_id: str, *, dry_run: bool = False,
                           teams: Optional[Iterable[str]] = None,
                           rewrite=None,
                           text_teams: Iterable[str] = ()) -> Dict[str, int]:
    """Remove a player from the mail directories.

    Drops the player's own contact (and with it their alias address), unlinks
    them from every guardian and removes guardians left with no player, does
    the same on each event list (where a pickup player and their guardians
    are kept), drops quarantined mail addressed to the alias, and deletes log
    lines that name the alias or a removed contact's address.

    ``rewrite`` takes the player's name out of a line of free text
    (``text -> (text, replaced, left)``, see
    ``storage.erasure.free_text_rewriter``). With one given, what people
    typed is run through it: in the log the subject and the name the sender
    wrote under, and for each contact who stays the name, the note and the
    subject kept with a bounce. That is done in every directory that
    mentions the player and in the directories of ``text_teams`` (the teams
    that hold the player some other way).

    Returns ``{"contacts", "quarantine", "logLines", "freeText",
    "freeTextLeft", "textChecked", "held", "heldText", "damaged"}``: contacts removed,
    held messages removed, log and delivery lines removed, lines of free
    text rewritten, lines that hold a single word the player went by (left
    as they are), directories whose free text was looked through, held
    messages that stay, how many of those name the player in the subject,
    and damaged directories, which could not be searched. Held mail that
    stays is left as it is. Of its text only the subject is read, for that
    count of subjects, and ``rewrite`` finds only a name of two or more
    words there: a player known by one word gets no count, whatever the
    subjects say. Held mail is deleted ``QUARANTINE_TTL_DAYS`` days after
    it arrived (what is already past that goes here, unless this is a dry
    run).

    With ``teams`` given, only those teams' directories are touched; None
    means every team's. A directory that neither mentions the player nor is
    in ``text_teams`` is not rewritten and its logs are not read.
    """
    counts = {"contacts": 0, "quarantine": 0, "logLines": 0, "freeText": 0,
              "freeTextLeft": 0, "textChecked": 0, "held": 0, "heldText": 0, "damaged": 0}
    wanted_text = {t for t in text_teams if isinstance(t, str)} if rewrite else set()

    def reword(holder: Dict[str, Any], key: str) -> bool:
        """Run ``rewrite`` over one typed line and count what it found."""
        text = holder.get(key)
        if not isinstance(text, str) or not text:
            return False
        rewritten, replaced, left = rewrite(text)
        if left:
            counts["freeTextLeft"] += 1
        if replaced:
            holder[key] = rewritten
            counts["freeText"] += 1
        return bool(replaced)

    def reword_log_entry(entry: Dict[str, Any]) -> bool:
        changed = reword(entry, "subject")
        return reword(entry, "fromName") or changed

    directories, counts["damaged"] = _directories_of(teams)
    for directory in directories:
        team_id = directory.get("teamId")
        if not team_id:
            continue
        if not (_links_player(directory, player_id) or team_id in wanted_text):
            continue
        with entity_lock(f"mail:{team_id}"):
            directory = get_mail_directory(team_id)
            if directory is None:
                continue
            linked = _links_player(directory, player_id)
            read_text = rewrite is not None and (linked or team_id in wanted_text)
            if not linked and not read_text:
                continue
            slug = directory["slug"]
            removed_emails: set = set()
            removed_aliases: set = set()
            changed = False

            if linked:
                kept, removed, changed = _drop_player_from_contacts(
                    directory["contacts"], player_id, removed_emails, removed_aliases)
                counts["contacts"] += removed
                directory["contacts"] = kept

                # An event list the player was going to forgets them too, and a
                # pickup player's own entry (with their guardians) is kept there.
                for event in directory.get("events", []):
                    event_changed = False
                    if player_id in (event.get("playerIds") or []):
                        event["playerIds"] = [p for p in event["playerIds"] if p != player_id]
                        event_changed = True
                    kept, removed, contacts_changed = _drop_player_from_contacts(
                        event.get("contacts") or [], player_id, removed_emails, set())
                    counts["contacts"] += removed
                    if contacts_changed:
                        event["contacts"] = kept
                        event_changed = True
                    if event_changed:
                        event["updatedAt"] = _now()
                        changed = True

            if read_text:
                counts["textChecked"] += 1
                if _reword_contacts(directory["contacts"], reword):
                    changed = True
                for event in directory.get("events", []):
                    if _reword_contacts(event.get("contacts") or [], reword):
                        changed = True

            if changed and not dry_run:
                _save_directory(directory)

            if not dry_run:
                purge_expired_quarantine(team_id)
            alias_locals = {f"{a}-{slug}" for a in removed_aliases}
            for item in list_mail_quarantine(team_id):
                if item.get("list") in alias_locals or item.get("from") in removed_emails:
                    counts["quarantine"] += 1
                    if not dry_run:
                        remove_mail_quarantine(team_id, item["id"])
                elif read_text:
                    counts["held"] += 1
                    if isinstance(item.get("subject"), str) and rewrite(item["subject"])[1]:
                        counts["heldText"] += 1

            def keep(entry: Dict[str, Any]) -> bool:
                return not (
                    entry.get("list") in alias_locals
                    or (entry.get("from") and entry.get("from") in removed_emails)
                )
            dropped, _edited = _rewrite_log(
                team_id, keep, reword_log_entry if read_text else None, dry_run=dry_run)
            counts["logLines"] += dropped
            counts["logLines"] += scrub_mail_delivery(
                team_id, removed_emails, lists=alias_locals, dry_run=dry_run)
    return counts
