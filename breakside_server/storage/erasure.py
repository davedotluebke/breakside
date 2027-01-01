"""
True erasure of players and teams.

Everything else in this package *unlinks* — ``delete_player`` removes one JSON
file and leaves the person's name in every game that ever referenced them.
This module removes the person.

THE TRAP THIS MODULE EXISTS FOR
-------------------------------
Breakside entity IDs embed the person's name: ``generate_entity_id`` builds
``{sanitized-name}-{4-char-hash}``, so ``Alice-7f3a`` *is* the name. Scrubbing
``name`` fields while leaving IDs in place erases nothing. Every reference —
ID and display name alike — has to be rewritten.

So each erasure mints an opaque **tombstone**: a fresh ID (``Removed-3f9a1c02``)
plus the display name ``Removed Player``. Game history keeps its shape — the
point still had seven players on the field, the assist still has a thrower —
but the row is no longer a person. The tombstone is **per erasure**, not one
global sentinel, so two erased players never merge into one row in historical
stats. It is *random*, deliberately not derived from the original ID: a
deterministic hash of a low-entropy ID like ``Alice-7f3a`` would let anyone
confirm a guessed name by hashing it, which is the leak we are closing.

``Unknown Player`` is NOT reused as the display name: that string already means
"nobody was credited with this throw" (narration/narrationEngine.js,
playByPlay/fullPbp.js). Erased and unattributed must stay distinguishable.

WHY THE VERSION BACKUPS DOMINATE THE DESIGN
-------------------------------------------
Every sync writes a full copy of the game document to ``games/<id>/versions/``.
Production holds thousands of them. (A sync whose copy diverged from the
stored one also leaves the losing copy in ``games/<id>/conflicts/``; those are
scrubbed and counted exactly like version backups.) Each one contains the roster snapshot and
the whole event log, so skipping them leaves the name in thousands of files and
the "erasure" is theatre. They are scrubbed with the same traversal as
``current.json``.

Finding which files are affected means looking inside every one of them, and
there is no cheaper oracle than the bytes. So the scan reads each file's raw
bytes and tests for the ID/name as a substring — a hit is the only thing that
pays for a ``json.loads``. It never misses: any file whose text contains the
needle is parsed and offered to the structural scrub, which then decides on
*fields*, not on substrings.

Measured on a corpus matching production shape (34 games, 6,800 version files,
370MB): a scan finding nothing takes ~1.5s against ~2.0s to parse everything,
so the parse saving is real but modest — the substantial win is that a
non-matching file is never re-serialized or rewritten, and that memory stays
flat because exactly one document is held at a time. Erasing a player who
appears in every file took ~14s end to end; the endpoints therefore run this
off the event loop (the server is single-worker).

Note ``atomic_write_json`` uses ``json.dump`` defaults, i.e.
``ensure_ascii=True``, so a name like ``José`` is stored as ``Jos\\u00e9``.
The prefilter therefore searches for both the raw UTF-8 form and the
JSON-escaped form (see ``_needles``); searching only the raw form would sail
straight past every non-ASCII name.

ORDER OF OPERATIONS (partial-failure behaviour is deliberate)
-------------------------------------------------------------
Game data is scrubbed FIRST and the player's own record is deleted LAST. If a
write fails partway through — the known way this happens here is a root-owned
directory, the 2026-07-03 incident — the player record still exists, so the
operation is *resumable*: re-running recovers the display name from that record
and finishes the job. Deleting the record first would strand any name-only
legacy reference with no way left to find it.

Before touching anything, the scan checks that every file it intends to rewrite
lives in a writable directory (atomic writes need write+exec on the *directory*,
not the file). If any doesn't, the whole erasure is refused with
``ErasureBlocked`` and nothing is mutated — same fail-fast posture as
``assert_data_dir_writable``.

WHO DECIDES, AND HOW FAR IT REACHES
-----------------------------------
A team *holds* a player when its roster lists them. Erasing a player takes the
say of every team that holds them. ``erase_player`` is told which teams the
caller coaches (``allowed_teams``; None for an administrator or an internal
call):

1. If the player has a record and a team outside ``allowed_teams`` lists them
   on its roster, stop with ``ErasureNotPermitted`` before anything is written.
2. Rewrite. No document of a team outside ``allowed_teams`` is ever written.

A roster entry is the one thing that counts, because it is the one reference
the server admits (``auth.admit_roster_entries``). A team can also *mention* a
player: in a game, on an event roster, on an email list. Anybody can write
such a mention into a document of their own team, so it gives that team no
say, and it does not hold an erasure up. It is also not this caller's to
rewrite: those documents stay as they are, and the result says how many there
were. Through the API a coach of that team (or an administrator) erases the
player from them the same way. The app has no button for that: it offers
Erase for a player on a roster, and that team's roster does not list this
one. So the result tells the caller to write in.

A player with no record (a pickup player, who only ever exists inside a
team's event and games; or a player whose record was deleted) belongs to the
teams whose documents mention them. Such an ID is searched for in the
caller's own teams only, and erased from those documents only; nothing is
said about anybody else's.

Display names are matched far more narrowly than IDs, because a name is not an
identifier: two teams each have a "Sam". For a coach, a name counts in the
documents of the coach's own teams, which is where a player who has since
left the roster may be named without an ID (a saved line, a game from before
games carried IDs). It never counts in another team's documents. For an
erasure without a limit it counts in the teams that refer to the player by
ID; a document elsewhere that has only the name is left and counted. A value
sitting where an ID belongs is never compared with a name. The names used are
the record's and whatever the team's own documents call that ID, so a player
renamed since an old game is still found under the old name there, and what
one team calls a player is never looked for in another team's documents.

IDEMPOTENCE
-----------
Re-running is a no-op returning zero counts, never an error. Nothing gates on
the player still existing; the operation is driven by the ID, and after a
successful run that ID appears nowhere. The result says whether anything was
there (``found``) and whether the caller may be told the ID was erased before
(``alreadyErased``), which is how the API tells "done already" from "no such
player".

OUT OF REACH
------------
Spreadsheet and JSON exports that have already been downloaded still contain
the original name. Breakside cannot reach them, and the privacy policy has to
say so.
"""
import contextlib
import json
import logging
import os
import re
import shutil
import secrets
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from . import (
    event_storage, game_storage, index_storage, invite_storage, mail_storage,
    membership_storage, player_storage, share_storage, team_storage,
    tombstones,
)
from .file_utils import atomic_write_json

logger = logging.getLogger(__name__)

# Display name written over every erased player reference.
TOMBSTONE_NAME = "Removed Player"

# How a warning names the one way out where the app has no button: whoever
# runs the service does it by hand. The app's menu and the privacy page say
# where to write.
WRITE_TO_US = "write to us"

# Tombstone IDs look like an entity ID (so anything validating IDs against
# ``^[A-Za-z0-9_-]+$`` keeps working) but carry no name.
TOMBSTONE_PREFIX = "Removed-"

# 8 hex chars, not the 4 the rest of the ID format uses. Ordinary IDs get 4
# because they are disambiguated by the name in front of them; a tombstone has
# no name, so 4 hex is the entire ID space. At 4 hex, ~100 erasures already
# carry a ~7% chance that two erased people collide onto one ID and merge into
# a single row in historical stats — the exact outcome the per-erasure
# tombstone exists to prevent. 8 hex makes that negligible and costs nothing.
_TOMBSTONE_HEX = 8

# Shape a caller-supplied tombstone must match. ``erase_player`` accepts one
# so a retry can finish under the tombstone the first attempt already wrote;
# validating it keeps that parameter from becoming a way to inject an
# arbitrary string into thousands of stored documents.
TOMBSTONE_RE = re.compile(r"^Removed-[0-9a-f]{4,16}$")

# --------------------------------------------------------------------------
# Player-reference field maps, verified against stored production documents
# and against the client serializer (store/storage.js: serializeEvent /
# serializeGame).
# --------------------------------------------------------------------------

# Play-by-play event fields: {field holding a player ID: field holding that
# same player's display NAME}. ``assist`` is in this list and is absent from
# the original spec table — it is a real Player reference on scoring throws
# (store/storage.js serializeEvent), so leaving it out would strand the name
# on every goal the player assisted.
_EVENT_ID_TO_NAME = {
    "throwerId": "thrower",
    "receiverId": "receiver",
    "defenderId": "defender",
    "pullerId": "puller",
    "assistId": "assist",
    "hockeyAssistId": "hockeyAssist",
}

# Per-point lists of player references. Some stored data uses IDs, but the
# current client writes display names here (store/storage.js serializes
# point.players as-is), so both are matched — and a name with no ID beside it
# is only the erased player's when no live player in the same game claims it
# (PlayerScrubber._claims).
# ``substitutedInPlayers`` is likewise absent from the spec table but is
# written by the same serializer as ``substitutedOutPlayers``.
_POINT_REF_LISTS = ("players", "substitutedOutPlayers", "substitutedInPlayers")

# What an ``Other`` event keeps about a substitution (store/models.js): the
# lineup as it was just before, in three lists of player references like the
# point's own, so that the substitution can be undone.
_EVENT_REF_LISTS = ("playersBefore", "subbedOutBefore", "subbedInBefore")

# ...and a note: a sentence the app composes from display names
# (game/gameScreenEvents.js). "Sub: Alice, Bob in for Charlie" for a
# substitution, with first names; "Corrected lineup: Alice Example in for Bob
# Example (2 events reassigned)" for a lineup correction, with full names.
_EVENT_NOTE_FIELD = "description"

# The words of those sentences that are not names. A player whose one-word
# name is one of them keeps it in a note; rewriting it would rewrite the
# sentence itself.
_NOTE_WORDS = frozenset({
    "Sub", "in", "for", "added", "removed",
    "Corrected", "lineup", "event", "events", "reassigned",
})

# pendingNextLine holds the *plan* for upcoming points, not history.
_PENDING_LINE_KEYS = ("oLine", "dLine", "odLine", "odOnDeckLine")

# ...and two scalar fields beside those arrays that carry a bare display name.
# See PlayerScrubber._scrub_pending_scalars.
_PENDING_SCALAR_KEYS = ("lineupReadyBy", "lineCoachViewing")

# Per-person attributes on a roster-snapshot entry, nulled on erasure. A
# tombstone keeps its ID and "Removed Player" and nothing else.
#
# The jersey number is the one that matters most and is the least obvious:
# "Removed Player, #7" re-identifies the person to anyone who knows the team,
# which is everyone the share link reached. Gender is a per-person attribute by
# the same argument, and there is no reason an erased entry keeps a position or
# a default-line preference. This costs real historical fidelity — after an
# erasure nobody can tell who wore #7 in that game — and that is the intended
# trade: the record must stop pointing at a person.
#
# ``None`` specifically, not ``""``. utils/helpers.js formatPlayerName tests
# ``number !== null && number !== undefined``, so a null number renders as just
# the name while an empty string would render "Removed Player ()". Every other
# consumer (viewer.js ``|| '-'``, the ``=== 'FMP'`` gender comparisons,
# formatPlayerNameWithRole's ``|| null``) already degrades correctly on null.
_ROSTER_PERSON_ATTRS = ("nickname", "number", "gender", "position", "defaultLine")

# A Pull event records the puller's gender inline, so nulling the roster
# entry's gender is not enough on its own — an erased player's pulls would
# still publish it. ``Gender.UNKNOWN`` is the model's own "we don't know"
# sentinel (store/models.js), and playByPlay/pullDialog.js already skips
# events carrying it when tracking alternating-gender pulls, so this degrades
# along a path the client already handles. (The public share projection
# strips pullerGender entirely — see routers/shares.py — so this closes the
# authenticated surfaces.)
_UNKNOWN_GENDER = "Unknown"

# Strings the app itself writes where a player's name would go: the tombstone
# name, and the stand-in for a throw nobody was credited with. Neither is ever
# one player's display name, whatever a record says, so neither is matched.
_PLACEHOLDER_NAMES = frozenset({TOMBSTONE_NAME, "Unknown Player"})

# What ``pendingNextLine.lineCoachViewing`` normally holds: the line type the
# Line Coach is looking at (store/models.js). Never read as somebody's name.
_LINE_VIEW_TOKENS = frozenset({"o", "d", "od", "odOnDeck"})


class ErasureBlocked(Exception):
    """Raised before any mutation when some target file cannot be rewritten.

    Carries the offending paths so the caller can report them. Refusing up
    front is the point: a half-scrubbed game history is worse than a refused
    erasure, because the caller believes the name is gone.
    """

    def __init__(self, paths: List[str]):
        self.paths = paths
        super().__init__(
            f"{len(paths)} file(s) are in unwritable directories; erasure refused "
            f"before making any change: {', '.join(paths[:5])}"
            + (" ..." if len(paths) > 5 else "")
        )


class ErasureNotPermitted(Exception):
    """Raised before any mutation when other teams hold the player too.

    ``other_teams`` is how many teams the caller does not coach have the
    player on a roster, in a game, in an event or on an email list. Which
    teams they are is not the caller's to know.
    """

    def __init__(self, other_teams: int):
        self.other_teams = other_teams
        super().__init__(
            f"{other_teams} other team(s) list this player; erasure refused "
            f"before making any change"
        )


def mint_tombstone_id() -> str:
    """A fresh, name-free player ID that collides with nothing on disk."""
    for _ in range(20):
        candidate = f"{TOMBSTONE_PREFIX}{secrets.token_hex(_TOMBSTONE_HEX // 2)}"
        if not player_storage.player_exists(candidate):
            return candidate
    # 2^32 space; reaching here means something is very wrong. Widen rather
    # than return a known-colliding ID.
    return f"{TOMBSTONE_PREFIX}{secrets.token_hex(8)}"


def _needles(value: str) -> List[bytes]:
    """Byte forms ``value`` can take inside a stored JSON document.

    Both the raw UTF-8 bytes and the ``\\uXXXX``-escaped form that
    ``json.dump``'s default ``ensure_ascii=True`` produces. Only searching the
    raw form would miss every non-ASCII name.

    A name stored with half of a character pair in it has no UTF-8 form;
    ``surrogatepass`` keeps this from failing on one, and the escaped form is
    the one such a name is found by.
    """
    raw = value.encode("utf-8", "surrogatepass")
    forms = [raw]
    escaped = json.dumps(value)[1:-1].encode("utf-8")
    if escaped != raw:
        forms.append(escaped)
    return forms


def _first_word(value: str) -> str:
    """A name's first word, cut the way the app cuts it for a note."""
    return value.split(" ")[0]


def _spelling_pattern(as_written: Iterable[str], any_capitals: Iterable[str] = (), *,
                      keep: str = TOMBSTONE_NAME, joiners: str = "-") -> Optional["re.Pattern"]:
    """One pattern that finds any of the given spellings as whole words.

    ``as_written`` are matched exactly; ``any_capitals`` whatever their
    capitals. A spelling counts only when it is not part of a longer word:
    not next to a letter, a digit, or one of ``joiners`` (so "Al" is not
    found in "Alice", nor "Mary" in "Mary-kate"). ``keep`` is matched too,
    ahead of everything else, so that a stand-in already in the text is
    passed over whole instead of having one of its words taken for a name.
    """
    spellings = [(text, False) for text in {s for s in as_written if s}]
    spellings += [(text, True) for text in {s for s in any_capitals if s}]
    if not spellings:
        return None
    # Longest first: where one spelling starts another, the longer one wins.
    spellings.sort(key=lambda pair: (-len(pair[0]), pair[0]))
    alternatives = [re.escape(keep)] + [
        f"(?i:{re.escape(text)})" if loose else re.escape(text)
        for text, loose in spellings
    ]
    edge = r"\w" + re.escape(joiners)
    return re.compile(f"(?<![{edge}])(?:{'|'.join(alternatives)})(?![{edge}])")


def _replace_spellings(pattern: "re.Pattern", text: str, stand_in: str = TOMBSTONE_NAME,
                       keep: str = TOMBSTONE_NAME) -> Tuple[str, int]:
    """``text`` with every match of ``pattern`` replaced: ``(text, how many)``."""
    hits = 0

    def substitute(match: "re.Match") -> str:
        nonlocal hits
        if match.group(0) == keep:
            return keep
        hits += 1
        return stand_in

    rewritten = pattern.sub(substitute, text)
    return (rewritten, hits) if hits else (text, 0)


def free_text_rewriter(names: Iterable[Any]):
    """A function that takes a player's display names out of a line somebody
    typed (an email subject, a note on a contact):
    ``text -> (text, replaced, left)``. None when there is no name to look
    for.

    A name of two or more words is replaced, whatever its capitals. A single
    word (a nickname, a one-word name) is not: in a sentence it cannot be
    told from an ordinary word (a player called Will, a practice in May) or
    from somebody else who goes by it, and a replacement cannot be taken
    back. ``left`` is how often such a word stands in the text, written as
    the player's is, for the caller to report. What this cannot find at all
    is the player mentioned some other way, by first name alone for one;
    callers say so to whoever asked for the erasure.
    """
    spellings = {
        name.strip() for name in names
        if isinstance(name, str) and name.strip() and name.strip() not in _PLACEHOLDER_NAMES
    }
    replaced_pattern = _spelling_pattern((), any_capitals={s for s in spellings if " " in s})
    left_pattern = _spelling_pattern(as_written={s for s in spellings if " " not in s})
    if replaced_pattern is None and left_pattern is None:
        return None

    def rewrite(text: str) -> Tuple[str, int, int]:
        replaced = 0
        if replaced_pattern is not None:
            text, replaced = _replace_spellings(replaced_pattern, text)
        left = 0
        if left_pattern is not None:
            left = sum(1 for match in left_pattern.finditer(text)
                       if match.group(0) != TOMBSTONE_NAME)
        return text, replaced, left

    return rewrite


# ==========================================================================
# The scrub itself — pure functions over a parsed document.
# ==========================================================================

class PlayerScrubber:
    """Rewrites every reference to one player inside a game/team/event document.

    Pure: takes a parsed dict, mutates it, reports whether anything changed.
    Preview and execution run the *same* traversal — preview simply throws the
    mutated object away instead of writing it (see ``_PlayerErasure.scrub``), so a
    preview can never disagree with the erasure that follows it.

    Name matching is deliberately conservative. When a reference carries an ID
    field, the ID decides and the paired name is rewritten only if that ID
    matches; a teammate who happens to share a display name is untouched. Only
    when there is NO ID (legacy name-only data, which predates ID references)
    does the name alone decide. Those matches are counted in
    ``name_only_matches`` and surfaced as a warning, because that is precisely
    the case where two people called "Alex" are indistinguishable and privacy
    has to win over the small risk of over-scrubbing.

    **The nickname is a display name, not decoration.** Both the PWA
    (``utils/helpers.js`` formatPlayerName) and a share-link guest session
    (``teams/shareGuest.js`` resolvePlayerName) render ``nickname ||
    name``, so a stored display-name field holds the NICKNAME whenever the
    player has one. A legacy ID-less event is therefore *more* likely to carry
    "Seph" than "Persephone", which makes the nickname the common case for
    name-only matching rather than an exotic one. It is matched everywhere the
    name is, and — critically — it is a byte needle too: leaving it out of
    ``needles`` meant a file whose only trace was the nickname was never even
    opened by ``_iter_candidate_files``. That is a silent miss, not a partial
    scrub, which is the worst failure mode this module can have.
    """

    def __init__(self, player_id: Optional[str], player_name: Optional[str],
                 tombstone_id: str, tombstone_name: str = TOMBSTONE_NAME,
                 player_nickname: Optional[str] = None,
                 extra_names: Iterable[Any] = ()):
        # None for a scrubber that knows the player by display name only: it
        # then matches no ID anywhere. An ID and a name are different kinds of
        # value and are never tested against each other's fields.
        self.player_id = player_id or None
        # Empty/None disables name matching entirely — matching "" would hit
        # every blank field in the corpus.
        self.player_name = player_name or None
        self.player_nickname = player_nickname or None
        # Every string this person is displayed as: the record's name and
        # nickname, and (``extra_names``) whatever else a document calls them.
        # All are matched by the same rules; the ID gate still protects a
        # teammate who shares one.
        self._display_names = {
            n for n in (self.player_name, self.player_nickname, *extra_names)
            if isinstance(n, str) and n and n not in _PLACEHOLDER_NAMES
        }
        self.tombstone_id = tombstone_id
        self.tombstone_name = tombstone_name
        self.name_only_matches = 0
        # Strings that, in the document being scrubbed, belong to a live
        # player with a different ID: their display names and their ID. Set
        # per document by scrub_game / scrub_team; see _claims.
        self._claimed: set = set()
        # The pattern for notes, built for one set of claims at a time.
        self._note_pattern_for: Optional[Tuple[set, Any]] = None

    # -- predicates --------------------------------------------------------

    def _is_id(self, value: Any) -> bool:
        return (self.player_id is not None and isinstance(value, str)
                and value == self.player_id)

    def _is_name(self, value: Any) -> bool:
        """True for any string this player is displayed as (name or nickname)."""
        return (isinstance(value, str) and value in self._display_names
                and value not in self._claimed)

    def _claims(self, players: Iterable[Any]) -> set:
        """Strings held by someone other than this player.

        Point lineups, pendingNextLine and team lines store bare display
        names, with no ID beside them to gate on. When the same document
        identifies a live player by a different ID who goes by that name, the
        name is theirs, not the erased person's: erasing one team's "Cyrus"
        must not rewrite another team's Cyrus out of every lineup he plays
        (it did, 2026-10-03). A document where an erased player and a live
        teammate share a display name keeps that name in name-only fields;
        the name then identifies the live teammate as much as anyone, and the
        ID-bearing fields are still scrubbed.

        The live player's ID is claimed along with their names. Those same
        lists hold IDs in older data, and a display name can be typed to look
        like anything: an erased player whose *name* is spelled like a
        teammate's ID must not take the teammate out of every lineup.
        """
        claimed = set()
        for player in players or []:
            if not isinstance(player, dict):
                continue
            pid = player.get("id")
            if not isinstance(pid, str) or not pid or pid == self.player_id:
                continue
            if pid.startswith(TOMBSTONE_PREFIX):
                continue
            claimed.add(pid)
            for key in ("name", "nickname"):
                value = player.get(key)
                if isinstance(value, str) and value:
                    claimed.add(value)
        return claimed

    def _claimed_ids(self, ids: Any) -> set:
        """Bare IDs of other live players (a roster's ``playerIds``)."""
        if not isinstance(ids, (list, tuple, set, frozenset)):
            return set()
        return {
            value for value in ids
            if isinstance(value, str) and value and value != self.player_id
            and not value.startswith(TOMBSTONE_PREFIX)
        }

    def _is_entry(self, player: Any) -> bool:
        """Does an inline player record (id/name) refer to this player?

        A present ID decides, exactly as for events; the name decides only
        for an ID-less legacy record.
        """
        if not isinstance(player, dict):
            return False
        if player.get("id"):
            return self._is_id(player.get("id"))
        return self._is_name(player.get("name"))

    def needles(self) -> List[bytes]:
        """Byte needles for the cheap pre-parse file filter.

        Must cover every string that could be this player's only trace in a
        file, nickname included — a needle omitted here is a file never opened.

        A short nickname matches broadly and costs extra parses. Measured on a
        production-shaped corpus (6,834 files, 370MB): a scan finding nothing
        takes ~1.8s with no nickname, ~2.0s for "Sparrow", ~2.3s for "Al", and
        a pathological one-character nickname makes every file a candidate and
        degrades to the cost of parsing the whole corpus. That is a performance
        cliff, never a correctness one: a false-positive needle costs one parse
        and ZERO mutations, because the structural scrub decides on fields
        rather than substrings.
        """
        forms = _needles(self.player_id)
        for display_name in sorted(self._display_names):
            forms.extend(_needles(display_name))
        return forms

    # -- reference lists ---------------------------------------------------

    def _scrub_ref_list(self, container: dict, key: str, remove: bool = False) -> bool:
        """Rewrite a list of player references held at ``container[key]``.

        ``remove=True`` drops the entry instead of substituting the tombstone.
        Used for ``pendingNextLine``, which is a plan for an upcoming point
        rather than history: a tombstone there would leave the line-selection
        UI holding a reference it cannot resolve, whereas a shorter line is
        exactly what "this player is gone" means. Point history keeps the
        tombstone so the point still shows the right number of players.
        """
        values = container.get(key)
        if not isinstance(values, list):
            return False

        changed = False
        out: List[Any] = []
        for value in values:
            if self._is_id(value):
                changed = True
                if not remove:
                    out.append(self.tombstone_id)
                continue
            if self._is_name(value):
                changed = True
                self.name_only_matches += 1
                if not remove:
                    out.append(self.tombstone_name)
                continue
            out.append(value)

        if changed:
            container[key] = out
        return changed

    def _drop_from_id_list(self, container: dict, key: str) -> bool:
        """Remove the player from a roster ID list (team/event rosters).

        Rosters are membership, not history: an erased player is not on the
        roster at all, so no tombstone is left behind.

        By ID only. Every entry here is a player ID, so comparing it with a
        display name could only ever remove somebody else: the player whose
        ID happens to be spelled like the erased player's name.
        """
        values = container.get(key)
        if not isinstance(values, list):
            return False
        kept = [v for v in values if not self._is_id(v)]
        if len(kept) == len(values):
            return False
        container[key] = kept
        return True

    # -- game documents ----------------------------------------------------

    def scrub_event(self, event: dict) -> bool:
        changed = False
        for id_field, name_field in _EVENT_ID_TO_NAME.items():
            stored_id = event.get(id_field)
            if stored_id:
                if stored_id == self.player_id:
                    event[id_field] = self.tombstone_id
                    if name_field in event:
                        event[name_field] = self.tombstone_name
                    self._scrub_event_attrs(event, name_field)
                    changed = True
                # A present, non-matching ID settles it: the name belongs to
                # somebody else, even if the string is identical.
                continue
            if self._is_name(event.get(name_field)):
                event[name_field] = self.tombstone_name
                self._scrub_event_attrs(event, name_field)
                self.name_only_matches += 1
                changed = True

        # A substitution keeps the lineup it replaced. That is history like
        # the point's own lists: the tombstone takes the player's place, and
        # an undo still restores a lineup of the right size.
        for key in _EVENT_REF_LISTS:
            if key in event:
                changed |= self._scrub_ref_list(event, key)
        if _EVENT_NOTE_FIELD in event:
            changed |= self._scrub_note(event, _EVENT_NOTE_FIELD)
        return changed

    def _note_spellings(self) -> set:
        """What a substitution or correction note may call this player.

        The ID, each display name, and each display name's first word, which
        is all a substitution note uses. A first word that a live player in
        the same document also goes by is left out: "Alice" then names the
        Alice who is still there as much as the one who is not, the same rule
        as for a display name in a lineup (see _claims).
        """
        taken = {_first_word(value) for value in self._claimed}
        spellings = set()
        if self.player_id is not None:
            spellings.add(self.player_id)
        for name in self._display_names:
            if name in self._claimed:
                continue
            first = _first_word(name)
            if first != name:
                spellings.add(name)
            if first and first not in taken and first not in _NOTE_WORDS:
                spellings.add(first)
        return spellings

    def _scrub_note(self, container: dict, key: str) -> bool:
        """Take the player out of a sentence the app wrote about them."""
        text = container.get(key)
        if not isinstance(text, str) or not text:
            return False
        cached = self._note_pattern_for
        if cached is None or cached[0] is not self._claimed:
            # Notes are rare (one per substitution), so the pattern is built
            # only when one turns up, once per document.
            cached = (self._claimed, _spelling_pattern(
                self._note_spellings(), keep=self.tombstone_name, joiners="-'\u2019"))
            self._note_pattern_for = cached
        pattern = cached[1]
        if pattern is None:
            return False
        rewritten, hits = _replace_spellings(
            pattern, text, self.tombstone_name, self.tombstone_name)
        if not hits:
            return False
        container[key] = rewritten
        if self.player_id is None or self.player_id not in text:
            self.name_only_matches += hits
        return True

    @staticmethod
    def _scrub_event_attrs(event: dict, name_field: str) -> None:
        """Clear per-person attributes an event records inline about the player.

        Only ``pullerGender`` today. Nulling the roster snapshot's gender is
        not enough on its own: a Pull event carries the puller's gender in the
        event itself, so an erased player's pulls would still publish it.
        """
        if name_field == "puller" and "pullerGender" in event:
            event["pullerGender"] = _UNKNOWN_GENDER

    def scrub_point(self, point: dict) -> bool:
        changed = False
        for key in _POINT_REF_LISTS:
            changed |= self._scrub_ref_list(point, key)
        for possession in point.get("possessions") or []:
            if not isinstance(possession, dict):
                continue
            for event in possession.get("events") or []:
                if isinstance(event, dict):
                    changed |= self.scrub_event(event)
        return changed

    def scrub_roster_snapshot(self, snapshot: dict) -> bool:
        changed = False
        for player in snapshot.get("players") or []:
            if not isinstance(player, dict):
                continue
            matched_by_id = self._is_id(player.get("id"))
            # An ID-less legacy entry is identified by either display string.
            matched_by_name = not player.get("id") and (
                self._is_name(player.get("name"))
                or self._is_name(player.get("nickname"))
            )
            if not (matched_by_id or matched_by_name):
                continue
            if matched_by_name:
                self.name_only_matches += 1
            if "id" in player:
                player["id"] = self.tombstone_id
            player["name"] = self.tombstone_name
            for attribute in _ROSTER_PERSON_ATTRS:
                if attribute in player:
                    player[attribute] = None
            changed = True
        return changed

    def scrub_game(self, game: dict, claims: Any = ()) -> bool:
        """Rewrite every player reference in one game document.

        ``claims`` are IDs of other live players the caller knows of and the
        document may not list: the team's current roster, for a game that has
        no roster snapshot of its own.
        """
        if not isinstance(game, dict):
            return False

        snapshot = game.get("rosterSnapshot")
        # Read the claims before the snapshot is scrubbed: the scrub is what
        # would turn this player's own entry into a tombstone.
        outer = self._claimed
        self._claimed = (
            outer
            | self._claims(snapshot.get("players") if isinstance(snapshot, dict) else None)
            | self._claimed_ids(claims)
        )
        try:
            return self._scrub_game_document(game, snapshot)
        finally:
            self._claimed = outer

    def _scrub_game_document(self, game: dict, snapshot: Any) -> bool:
        changed = False

        if isinstance(snapshot, dict):
            changed |= self.scrub_roster_snapshot(snapshot)

        for point in game.get("points") or []:
            if isinstance(point, dict):
                changed |= self.scrub_point(point)

        pending = game.get("pendingNextLine")
        if isinstance(pending, dict):
            for key in _PENDING_LINE_KEYS:
                changed |= self._scrub_ref_list(pending, key, remove=True)
            changed |= self._scrub_pending_scalars(pending)

        return changed

    def _scrub_pending_scalars(self, pending: dict) -> bool:
        """Anonymise the two pendingNextLine fields that hold a bare name.

        ``lineupReadyBy`` is the Line Coach's display name on the "lineup is
        ready" ping (game/gameScreenEvents.js), and ``lineCoachViewing``
        normally holds a line type but is not guaranteed to. Both are COACH
        identity rather than player identity, which is why the field table
        missed them — but a player is often also a coach, and the guarantee
        being sold is that this person's name appears nowhere.

        Matched on name equality with no ID gate, because there is no ID
        alongside them to gate on. That can catch a same-named coach who was
        not erased; the cost is a stale planning ping losing its attribution,
        which is nothing. For the same reason these are NOT counted in
        ``name_only_matches``: that counter drives a warning about a *teammate*
        being caught by a shared display name, and a coach ping is not that.

        Set to None rather than the tombstone name: this is transient plan
        state, and null is the unset value both consumers already handle
        (``lineupReadyBy || null`` and the null-lcView branch in
        store/pendingLineLogic.js). "Removed Player says the lineup is ready"
        would be a worse thing to render than no ping at all.
        """
        changed = False
        for key in _PENDING_SCALAR_KEYS:
            value = pending.get(key)
            if (key == "lineCoachViewing" and isinstance(value, str)
                    and value in _LINE_VIEW_TOKENS):
                # A line type, which is what this field is for. A player who
                # happens to be called "od" does not make it a name.
                continue
            if self._is_name(value):
                pending[key] = None
                changed = True
        return changed

    # -- team documents ----------------------------------------------------

    def scrub_team(self, team: dict, roster: Optional[Iterable[Any]] = None) -> bool:
        """Drop the player from a team's roster, its lines, and legacy blobs.

        ``roster`` is the team's live player records ({id, name, nickname}),
        which the pure scrub cannot load itself. Lines hold bare display
        names, so without it a teammate who shares an erased player's name
        is dropped from every line (see _claims).
        """
        if not isinstance(team, dict):
            return False

        legacy = team.get("teamRoster")
        outer = self._claimed
        self._claimed = (outer
                         | self._claims(roster)
                         | self._claims(legacy if isinstance(legacy, list) else None)
                         | self._claimed_ids(index_storage.roster_ids(team)))
        try:
            return self._scrub_team_document(team, legacy)
        finally:
            self._claimed = outer

    def _scrub_team_document(self, team: dict, roster: Any) -> bool:
        changed = self._drop_from_id_list(team, "playerIds")
        # ...and what the team remembers of its earlier roster
        # (storage/team_storage.py), which is a list of the same kind.
        changed |= self._drop_from_id_list(team, index_storage.FORMER_ROSTER_FIELD)

        # Saved lines hold display names (IDs in older data), so unlike the
        # roster above they are matched both ways; the claims keep a teammate
        # who shares the name. The entry is dropped, as in a pending line.
        for line in team.get("lines") or []:
            if isinstance(line, dict):
                changed |= self._scrub_ref_list(line, "players", remove=True)

        # Legacy embedded shapes. The server stores whatever the client posts
        # and ``serializeTeam`` still emits ``teamRoster`` (full player objects)
        # and ``games`` (full game documents). Current production team files
        # carry neither, but a stale client could put a name here, and a name
        # that survives in one file is a failed erasure.
        if isinstance(roster, list):
            kept = [p for p in roster if not self._is_entry(p)]
            if len(kept) != len(roster):
                team["teamRoster"] = kept
                changed = True

        for game in team.get("games") or []:
            changed |= self.scrub_game(game)

        return changed

    # -- tournament events -------------------------------------------------

    def scrub_tournament_event(self, event: dict) -> bool:
        """Drop the player from a tournament event's roster."""
        if not isinstance(event, dict):
            return False

        roster = event.get("roster")
        if not isinstance(roster, dict):
            return False

        changed = self._drop_from_id_list(roster, "playerIds")

        # Pickup players are inline records (id/name/gender/number) that never
        # reach players/, but their IDs embed a name just the same.
        pickups = roster.get("pickupPlayers")
        if isinstance(pickups, list):
            kept = [p for p in pickups if not self._is_entry(p)]
            if len(kept) != len(pickups):
                roster["pickupPlayers"] = kept
                changed = True

        # Settings for one player at this event (position, line) are filed
        # under the player's ID, which is the name again.
        overrides = roster.get("overrides")
        if (self.player_id is not None and isinstance(overrides, dict)
                and self.player_id in overrides):
            del overrides[self.player_id]
            changed = True

        return changed


# ==========================================================================
# File-level plumbing
# ==========================================================================

def _writable_dir(path: Path) -> bool:
    """Can ``atomic_write_json`` replace this file?

    Atomic writes create a temp file next to the target and ``os.replace`` it,
    so what matters is write+exec on the containing directory, not permission
    on the file itself.
    """
    return os.access(str(path.parent), os.W_OK | os.X_OK)


def _live_roster(team: dict) -> List[dict]:
    """The team's player records, for the line-name claims in scrub_team.

    Missing or unreadable records are skipped: a player who cannot be loaded
    cannot claim a name, which errs toward scrubbing.
    """
    records = []
    for pid in index_storage.roster_ids(team):
        try:
            records.append(player_storage.get_player(pid))
        except Exception:
            continue
    return records


def _load_json(path: Path) -> Any:
    """A stored document, or None when the file cannot be read or parsed."""
    try:
        with open(path, "r") as handle:
            return json.load(handle)
    except (json.JSONDecodeError, OSError, UnicodeDecodeError):
        return None


def _document_team(document: Any, kind: str, path: Optional[Path] = None) -> Optional[str]:
    """The team a document belongs to, or None when it does not say.

    A team file is named after its team; a game and a tournament event carry
    ``teamId``.
    """
    if kind == "team":
        if path is not None:
            return path.stem
        team = document.get("id") if isinstance(document, dict) else None
    else:
        team = document.get("teamId") if isinstance(document, dict) else None
    return team if isinstance(team, str) and team else None


def _names_for_id(document: Any, kind: str, player_id: Optional[str]) -> set:
    """The display names a document itself gives ``player_id``.

    A roster entry, a pickup entry and an event's ID/name pair each say what
    the player was called when that document was written. That is the only
    source there is for a player with no record, and for a player renamed
    since: the record knows today's name, an old game the one in its lineups.
    """
    names: set = set()
    if not player_id or not isinstance(document, dict):
        return names

    def from_entry(entry: Any) -> None:
        if isinstance(entry, dict) and entry.get("id") == player_id:
            for key in ("name", "nickname"):
                value = entry.get(key)
                if isinstance(value, str) and value:
                    names.add(value)

    def from_game(game: Any) -> None:
        if not isinstance(game, dict):
            return
        snapshot = game.get("rosterSnapshot")
        if isinstance(snapshot, dict):
            for entry in snapshot.get("players") or []:
                from_entry(entry)
        for point in game.get("points") or []:
            if not isinstance(point, dict):
                continue
            for possession in point.get("possessions") or []:
                if not isinstance(possession, dict):
                    continue
                for event in possession.get("events") or []:
                    if not isinstance(event, dict):
                        continue
                    for id_field, name_field in _EVENT_ID_TO_NAME.items():
                        value = event.get(name_field)
                        if (event.get(id_field) == player_id
                                and isinstance(value, str) and value):
                            names.add(value)

    if kind == "game":
        from_game(document)
    elif kind == "team":
        for entry in document.get("teamRoster") or []:
            from_entry(entry)
        for game in document.get("games") or []:
            from_game(game)
    elif kind == "event":
        roster = document.get("roster")
        if isinstance(roster, dict):
            for entry in roster.get("pickupPlayers") or []:
                from_entry(entry)
    return names


def _team_roster_ids(team_id: Optional[str]) -> List[str]:
    """The IDs on a team's stored roster; empty when there is no such team."""
    if not team_id:
        return []
    try:
        if not team_storage.team_exists(team_id):
            return []
        return index_storage.roster_ids(team_storage.get_team(team_id))
    except Exception:
        return []


def _scrub_document(scrubber: PlayerScrubber, document: Any, kind: str,
                    roster_ids: Any = ()) -> bool:
    """Run one scrubber over one parsed document of the given kind."""
    if kind == "game":
        return scrubber.scrub_game(document, claims=roster_ids)
    if kind == "team":
        return scrubber.scrub_team(document, _live_roster(document))
    if kind == "event":
        return scrubber.scrub_tournament_event(document)
    raise ValueError(f"unknown document kind: {kind}")  # pragma: no cover


def _game_dir_team(game_dir: Path) -> Optional[str]:
    """The team of the game stored in ``game_dir``, read from its current file."""
    document = _load_json(game_dir / "current.json")
    return _document_team(document, "game") if document is not None else None


def _game_dir_documents(game_dir: Path) -> Iterable[Path]:
    """Every whole game document kept for one game: the current file, the
    version backups, and the losing copies of diverged syncs
    (storage/game_conflict.py). Each has the roster snapshot and the event
    log."""
    current = game_dir / "current.json"
    if current.exists():
        yield current
    for backups in ("versions", "conflicts"):
        backup_dir = game_dir / backups
        if backup_dir.is_dir():
            yield from sorted(backup_dir.glob("*.json"))


def _quiet_game_dirs(needles: Iterable[bytes]) -> frozenset:
    """The game directories in which no document contains any of ``needles``.

    For erasing several players in a row. Finding one player means reading
    every stored game document, backups included, and that is most of what an
    erasure costs. This reads them once for the whole group, so that the
    search for each player can then pass over the games that mention none of
    them (``_iter_candidate_files``): after a team's own games are gone, that
    is nearly all of them.
    """
    wanted = sorted({needle for needle in needles if needle}, key=len, reverse=True)
    games_dir = Path(game_storage.GAMES_DIR)
    if not wanted or not games_dir.exists():
        return frozenset()
    pattern = re.compile(b"|".join(re.escape(needle) for needle in wanted))

    def mentions(path: Path) -> bool:
        try:
            return pattern.search(path.read_bytes()) is not None
        except OSError:
            return False

    return frozenset(
        game_dir for game_dir in games_dir.iterdir()
        if game_dir.is_dir()
        and not any(mentions(path) for path in _game_dir_documents(game_dir))
    )


def _iter_candidate_files(needles: List[bytes],
                          teams: Optional[Iterable[str]] = None,
                          quiet_dirs: frozenset = frozenset(),
                          since: Optional[float] = None,
                          ) -> Iterable[Tuple[Path, str]]:
    """Yield (path, kind) for every stored document that mentions the player.

    Raw-bytes containment, not parsing: reading is unavoidable (nothing else
    knows what is inside a version backup) but parsing thousands of full game
    documents is not. A false positive here costs one wasted parse and zero
    mutations, because the structural scrub decides on fields.

    With ``teams`` given, only those teams' documents are read at all: a game
    directory is skipped unless its current file names one of them, and a
    team file unless it is one of theirs. (Tournament events say which team
    they belong to only once parsed; the caller checks that.) An empty
    ``teams`` reads nothing.

    ``quiet_dirs`` are game directories already known to hold none of
    ``needles`` (``_quiet_game_dirs``); they are not read again.

    With ``since`` (a ``time.time()``), only files written at or after that
    moment are read. A game's folders are opened only if something was put
    into them since (``_written_since``), so this costs a few looks per game
    and not one per backup. It is for looking again at what was stored while
    an erasure was at work, and is called without ``quiet_dirs``: what was
    true of a directory before says nothing about a file stored since.

    Directories are read from the storage modules at call time, never captured
    at import, so the per-module ``*_DIR`` patching the test suite relies on
    keeps working.
    """
    only = None if teams is None else set(teams)
    if only is not None and not only:
        return

    def mentions(path: Path) -> bool:
        try:
            if since is not None and path.stat().st_mtime < since:
                return False
            blob = path.read_bytes()
        except OSError:
            return False
        return any(needle in blob for needle in needles)

    games_dir = Path(game_storage.GAMES_DIR)
    if games_dir.exists():
        for game_dir in sorted(games_dir.iterdir()):
            if not game_dir.is_dir():
                continue
            if game_dir in quiet_dirs:
                continue
            if since is not None and not _written_since(game_dir, since):
                continue
            if only is not None and _game_dir_team(game_dir) not in only:
                continue
            for document in _game_dir_documents(game_dir):
                if mentions(document):
                    yield document, "game"

    teams_dir = Path(team_storage.TEAMS_DIR)
    if teams_dir.exists():
        for team_file in sorted(teams_dir.glob("*.json")):
            if team_file.name.startswith("_"):
                continue
            if only is not None and team_file.stem not in only:
                continue
            if mentions(team_file):
                yield team_file, "team"

    events_dir = Path(event_storage.EVENTS_DIR)
    if events_dir.exists():
        for event_file in sorted(events_dir.glob("*.json")):
            if not event_file.name.startswith("_") and mentions(event_file):
                yield event_file, "event"


def _game_dir_of(path: Path) -> Path:
    return path.parent if path.name == "current.json" else path.parent.parent


def _written_since(game_dir: Path, since: float) -> bool:
    """Whether a document was stored in this game's folders at or after
    ``since``. A document is stored by writing a new file and moving it into
    place (``atomic_write_json``), which changes the folder's own time."""
    for folder in (game_dir, game_dir / "versions", game_dir / "conflicts"):
        try:
            if folder.stat().st_mtime >= since:
                return True
        except OSError:
            continue
    return False


# How far back "written since" reaches beyond the moment it names: file
# times and the clock need not agree to the millisecond.
_CLOCK_SLACK = 2.0


def _find_references(player_id: str, teams: Optional[Iterable[str]] = None,
                     quiet_dirs: frozenset = frozenset()
                     ) -> Tuple[set, Dict[Optional[str], set], set]:
    """Which teams' documents refer to ``player_id`` by ID, what each of those
    teams calls the player, and which of them do so on an email list:
    ``(teams, names by team, mail teams)``. Reads only; nothing is changed.

    A document counts when the scrub would change it on the ID alone, which
    is a stricter test than its bytes containing the ID (``Al-7f3a`` is
    inside ``Hal-7f3a``). One such document per game is enough to count the
    game's team, so the version backups are not all parsed here.

    A document that names no team (``None`` in the result) counts as a team
    of its own that nobody coaches.

    With ``teams`` given, only those teams' documents are looked at.
    """
    only = None if teams is None else set(teams)
    found: set = set()
    names: Dict[Optional[str], set] = {}
    counted_games: set = set()

    for path, kind in _iter_candidate_files(_needles(player_id), only, quiet_dirs):
        game_dir = _game_dir_of(path) if kind == "game" else None
        if game_dir is not None and game_dir in counted_games:
            continue
        document = _load_json(path)
        if document is None:
            continue
        team = _document_team(document, kind, path)
        if only is not None and team not in only:
            continue
        called = _names_for_id(document, kind, player_id)
        probe = PlayerScrubber(player_id, None, _PROBE_TOMBSTONE)
        if not _scrub_document(probe, document, kind):
            continue
        found.add(team)
        names.setdefault(team, set()).update(called)
        if game_dir is not None:
            counted_games.add(game_dir)

    mail_teams = set(mail_storage.mail_teams_for_player(player_id, teams=only))
    found |= mail_teams
    return found, names, mail_teams


# Stands in for the tombstone while a document is only being examined.
_PROBE_TOMBSTONE = f"{TOMBSTONE_PREFIX}00000000"


class _PlayerErasure:
    """One erasure's pass over the stored documents.

    Knows which documents may be rewritten (``allowed``: the caller's teams,
    or None for all), and what the player is called where: the record's names
    everywhere a name counts, and beside them what each team's own documents
    call the ID (``team_names``), in that team's documents only. See the
    module docstring, "Who decides, and how far it reaches".
    """

    def __init__(self, player_id: str, tombstone: str, record_names: Iterable[str], *,
                 team_names: Dict[Optional[str], set],
                 allowed: Optional[set], name_teams: Iterable[Optional[str]],
                 count_left: bool, dry_run: bool):
        self.player_id = player_id
        self.tombstone = tombstone
        self.record_names = set(record_names)
        self.team_names = {team: set(names) for team, names in team_names.items()}
        self.allowed = allowed
        self.name_teams = {t for t in name_teams if t}
        self.count_left = count_left
        self.dry_run = dry_run
        self.name_only_matches = 0
        self.unreadable = 0
        # Documents of a team outside ``allowed`` that refer to the player,
        # and how many teams those are.
        self.left_alone = 0
        self.left_teams: set = set()
        # Documents that carry one of the names and no ID, in a team where a
        # name does not count.
        self.names_left = 0
        self.names_left_teams: set = set()
        # What each team's rewritten documents called the player, and so
        # which teams this run reached.
        self.seen: Dict[Optional[str], set] = {}
        # Games (by current file) and team files that were rewritten: what the
        # index has to follow when the erasure does not cover every team.
        self.games: set = set()
        self.team_files: set = set()
        # Directories of the games in which any document was rewritten.
        self.game_dirs: set = set()
        self._rosters: Dict[Optional[str], List[str]] = {}

    def _may_rewrite(self, team: Optional[str]) -> bool:
        return self.allowed is None or team in self.allowed

    def _names_count_for(self, team: Optional[str]) -> bool:
        if not team:
            # A document that names no team: old data that belongs to nobody
            # in particular and that no member can open. A coach's erasure
            # never rewrites one (_may_rewrite). One without a limit matches
            # names in it, as the only way left to find the player there.
            return self.allowed is None
        if self.allowed is not None:
            # A coach's erasure, in one of that coach's own teams (anything
            # else was turned away by _may_rewrite). The player may have left
            # the roster since, and what is left may name them without an ID.
            return True
        # Without a limit a name alone is not enough to tell whose it is, so
        # it counts where the player is also known by ID. The second half is
        # for a run that finishes an interrupted one: the documents already
        # rewritten no longer show that this team had the player, but the
        # first run wrote it down.
        return (team in self.name_teams
                or tombstones.team_in_erasure(self.player_id, team))

    def names_for(self, team: Optional[str]) -> set:
        return self.record_names | self.team_names.get(team, set())

    def all_names(self) -> set:
        """Every name used in this run, for the documents it rewrote."""
        found = set(self.record_names)
        for names in self.seen.values():
            found |= names
        return found

    def _roster_ids(self, team: Optional[str]) -> List[str]:
        if team not in self._rosters:
            self._rosters[team] = _team_roster_ids(team)
        return self._rosters[team]

    def _lock_for(self, path: Path, kind: str):
        """The lock whoever else reads this file and writes it back holds
        meanwhile. Without it a sync, a game joining an event or a roster
        save that read the file just before this rewrote it would write its
        own copy afterwards, and the player with it. A backup has no other
        writer; a dry run writes nothing."""
        if self.dry_run:
            return contextlib.nullcontext()
        if kind == "game" and path.name == "current.json":
            return tombstones.write_gate()
        if kind == "event":
            return event_storage.event_lock(path.stem)
        if kind == "team":
            return team_storage.team_lock(path.stem)
        return contextlib.nullcontext()

    def scrub(self, path: Path, kind: str) -> bool:
        """Load, scrub, and (unless a dry run) rewrite one stored document.

        Returns True if the document referred to the player and may be
        rewritten. The traversal is identical in both modes; a dry run only
        skips the write.
        """
        with self._lock_for(path, kind):
            return self._scrub(path, kind)

    def _scrub(self, path: Path, kind: str) -> bool:
        document = _load_json(path)
        if document is None:
            # A corrupt or unreadable file cannot be scrubbed. It cannot be
            # read by the app either, but it is still on disk and in every
            # backup of the disk, so the caller is told (see the warnings).
            self.unreadable += 1
            logger.warning("ERASURE: could not parse %s; skipped", path)
            return False

        team = _document_team(document, kind, path)
        roster_ids = self._roster_ids(team) if kind == "game" else ()
        called = _names_for_id(document, kind, self.player_id)
        by_id = PlayerScrubber(self.player_id, None, self.tombstone)

        if not self._may_rewrite(team):
            # Another team's document. It stays as it is, and the caller
            # hears that something did: but only about a player the caller
            # has a say over, never on the strength of an ID anyone could
            # have typed.
            if self.count_left and _scrub_document(by_id, document, kind, roster_ids):
                self.left_alone += 1
                self.left_teams.add(team)
            return False

        changed = _scrub_document(by_id, document, kind, roster_ids)
        names = self.names_for(team) | called
        if changed or self._names_count_for(team):
            if names:
                by_name = PlayerScrubber(None, None, self.tombstone, extra_names=names)
                changed |= _scrub_document(by_name, document, kind, roster_ids)
                self.name_only_matches += by_name.name_only_matches
        elif names:
            # Only a name, in a team where that is not enough. Looked at, so
            # that the result can say such documents exist; not written.
            by_name = PlayerScrubber(None, None, self.tombstone, extra_names=names)
            if _scrub_document(by_name, document, kind, roster_ids):
                self.names_left += 1
                self.names_left_teams.add(team)
            return False
        if not changed:
            return False

        self.seen.setdefault(team, set()).update(called)
        if kind == "game":
            self.game_dirs.add(_game_dir_of(path))
            if path.name == "current.json":
                self.games.add(path.parent.name)
        elif kind == "team":
            self.team_files.add(path.stem)
        if not self.dry_run:
            atomic_write_json(path, document)
        return True


# ==========================================================================
# Write-path guards — what stops a stale client from undoing an erasure.
#
# Breakside's sync queue re-POSTs whole entities, so a device that has not
# synced since an erasure will happily push back the player record, the roster
# that lists them, and a game whose event log names them. These run on the
# INBOUND body, before it is stored. See storage/tombstones.py.
# ==========================================================================

def _collect_player_refs(game: dict) -> Tuple[set, set]:
    """Every string in a game document that could name a player: (ids, names).

    Deliberately over-collects. A value is only a candidate for a deny-list
    lookup; it is the structural scrub that decides what actually gets
    rewritten, so a wrong guess here costs one hash and nothing else.
    """
    ids, names = set(), set()
    if not isinstance(game, dict):
        return ids, names

    snapshot = game.get("rosterSnapshot")
    if isinstance(snapshot, dict):
        for player in snapshot.get("players") or []:
            if isinstance(player, dict):
                if isinstance(player.get("id"), str):
                    ids.add(player["id"])
                # Nickname as well as name: the app displays `nickname || name`,
                # so a stale client's document may carry only the nickname.
                for key in ("name", "nickname"):
                    if isinstance(player.get(key), str):
                        names.add(player[key])

    for point in game.get("points") or []:
        if not isinstance(point, dict):
            continue
        for key in _POINT_REF_LISTS:
            for value in point.get(key) or []:
                if isinstance(value, str):
                    # These lists hold IDs in current data and display names in
                    # older data, so every entry is both candidates.
                    ids.add(value)
                    names.add(value)
        for possession in point.get("possessions") or []:
            if not isinstance(possession, dict):
                continue
            for event in possession.get("events") or []:
                if not isinstance(event, dict):
                    continue
                for id_field, name_field in _EVENT_ID_TO_NAME.items():
                    if isinstance(event.get(id_field), str):
                        ids.add(event[id_field])
                    if isinstance(event.get(name_field), str):
                        names.add(event[name_field])
                for key in _EVENT_REF_LISTS:
                    values = event.get(key)
                    for value in values if isinstance(values, list) else []:
                        if isinstance(value, str):
                            ids.add(value)
                            names.add(value)

    pending = game.get("pendingNextLine")
    if isinstance(pending, dict):
        for key in _PENDING_LINE_KEYS:
            for value in pending.get(key) or []:
                if isinstance(value, str):
                    ids.add(value)
                    names.add(value)
        for key in _PENDING_SCALAR_KEYS:
            if isinstance(pending.get(key), str):
                names.add(pending[key])

    return ids, names


def _scrubbers_for(document: Any, kind: str, id_hits: Dict[str, str],
                   name_hits: Dict[str, str]) -> List[PlayerScrubber]:
    """The scrubbers for the erased references found in an inbound document.

    An erased ID and an erased name are two different matches and stay
    different: an ID hit yields a scrubber that matches that ID where IDs
    are, and a name hit one that matches that name where names are. The value
    of one is never offered as the other, so a name spelled like somebody's
    ID cannot remove that somebody.

    A scrubber for an ID also gets the names the document itself gives that
    ID (its roster entry, its event lines), and any erased name recorded
    under the same tombstone. That is what scrubs a stale device's game
    completely even when the erased player's name was never recorded: the
    document says who it means.
    """
    by_tombstone: Dict[str, set] = {}
    for name, tombstone in name_hits.items():
        if tombstone:
            by_tombstone.setdefault(tombstone, set()).add(name)

    scrubbers = []
    for player_id, tombstone in id_hits.items():
        if not tombstone:
            continue
        names = _names_for_id(document, kind, player_id) | by_tombstone.pop(tombstone, set())
        scrubbers.append(PlayerScrubber(player_id, None, tombstone, extra_names=names))
    for tombstone, names in by_tombstone.items():
        scrubbers.append(PlayerScrubber(None, None, tombstone, extra_names=names))
    return scrubbers


def scrub_erased_from_game(game_data: dict, team_id: Optional[str] = None) -> int:
    """Rewrite references to already-erased players in an INBOUND game sync.

    Mutates ``game_data`` in place and returns how many erased references
    were found. Returns 0 immediately when nothing has ever been erased, so
    the normal sync path pays one cached lookup.

    ``team_id`` is the team the game belongs to (the stored game's, or the
    body's for a new game). Only erasures that reached that team apply: a
    game of another team is stored as sent even if it lists the same ID or
    the same name, so nothing here tells one team who was erased from another.

    Without this, ``POST /api/games/{id}/sync`` from a phone holding a cached
    copy of the game silently reinstates the name in the event log and the
    roster snapshot — and, because every sync writes a version backup, in a
    fresh permanent file too.
    """
    if not isinstance(game_data, dict) or not tombstones.any_erased_players():
        return 0

    team = team_id if team_id else _document_team(game_data, "game")
    ids, names = _collect_player_refs(game_data)
    id_hits, name_hits = tombstones.lookup_for_team(team, ids, names)
    if not id_hits and not name_hits:
        return 0

    roster_ids = [value for value in _team_roster_ids(team) if value not in id_hits]
    for scrubber in _scrubbers_for(game_data, "game", id_hits, name_hits):
        scrubber.scrub_game(game_data, claims=roster_ids)

    found = len(id_hits) + len(name_hits)
    logger.warning(
        "ERASURE GUARD: an inbound game sync carried %d erased player "
        "reference(s); they were scrubbed before storage. A client still "
        "holds pre-erasure data.", found,
    )
    return found


def strip_erased_from_team(team_data: dict, team_id: Optional[str] = None) -> int:
    """Remove already-erased players from an INBOUND team document.

    Mutates ``team_data`` in place and returns how many were removed. The rest
    of the update is legitimate — a coach editing a roster on a stale device is
    doing normal work — so the team write proceeds; only the erased entries are
    dropped from ``playerIds`` and ``lines[].players``.

    ``team_id`` is the team being written. As for games, only erasures that
    reached that team apply.
    """
    if not isinstance(team_data, dict) or not tombstones.any_erased_players():
        return 0

    team = team_id if team_id else _document_team(team_data, "team")

    # What sits where an ID belongs, and what sits where a name does. Lines
    # hold names in current data and IDs in older data, so their entries are
    # candidates for both; ``playerIds`` holds IDs and nothing else.
    ids, names = set(), set()
    ids.update(index_storage.roster_ids(team_data))
    for line in team_data.get("lines") or []:
        if isinstance(line, dict):
            for value in line.get("players") or []:
                if isinstance(value, str):
                    ids.add(value)
                    names.add(value)
    for player in team_data.get("teamRoster") or []:
        if isinstance(player, dict):
            if isinstance(player.get("id"), str):
                ids.add(player["id"])
            for key in ("name", "nickname"):
                if isinstance(player.get(key), str):
                    names.add(player[key])
    for game in team_data.get("games") or []:
        game_ids, game_names = _collect_player_refs(game)
        ids |= game_ids
        names |= game_names

    id_hits, name_hits = tombstones.lookup_for_team(team, ids, names)
    if not id_hits and not name_hits:
        return 0

    roster = [p for p in _live_roster(team_data)
              if isinstance(p, dict) and p.get("id") not in id_hits]
    for scrubber in _scrubbers_for(team_data, "team", id_hits, name_hits):
        scrubber.scrub_team(team_data, roster)

    found = len(id_hits) + len(name_hits)
    logger.warning(
        "ERASURE GUARD: an inbound team write carried %d erased player "
        "reference(s); they were stripped before storage.", found,
    )
    return found


def strip_erased_from_event(event_data: dict, team_id: Optional[str] = None) -> int:
    """Remove already-erased players from an INBOUND tournament event.

    Mutates ``event_data`` in place and returns how many were found. The app
    sends the whole event whenever a coach changes anything about it, so a
    device that loaded the event before an erasure sends the old roster back
    with its next edit. The edit is kept; the erased player is dropped from
    the roster, from the per-player settings and from the pickup players.

    ``team_id`` is the team the event belongs to. As for games and teams,
    only erasures that reached that team apply.
    """
    if not isinstance(event_data, dict) or not tombstones.any_erased_players():
        return 0
    roster = event_data.get("roster")
    if not isinstance(roster, dict):
        return 0

    team = team_id if team_id else _document_team(event_data, "event")
    ids, names = set(), set()
    listed = roster.get("playerIds")
    for value in listed if isinstance(listed, list) else []:
        if isinstance(value, str):
            ids.add(value)
    overrides = roster.get("overrides")
    for value in overrides if isinstance(overrides, dict) else []:
        if isinstance(value, str):
            ids.add(value)
    pickups = roster.get("pickupPlayers")
    for entry in pickups if isinstance(pickups, list) else []:
        if isinstance(entry, dict):
            if isinstance(entry.get("id"), str):
                ids.add(entry["id"])
            if isinstance(entry.get("name"), str):
                names.add(entry["name"])

    id_hits, name_hits = tombstones.lookup_for_team(team, ids, names)
    if not id_hits and not name_hits:
        return 0

    for scrubber in _scrubbers_for(event_data, "event", id_hits, name_hits):
        scrubber.scrub_tournament_event(event_data)

    found = len(id_hits) + len(name_hits)
    logger.warning(
        "ERASURE GUARD: an inbound tournament event carried %d erased player "
        "reference(s); they were stripped before storage.", found,
    )
    return found


def _empty_counts() -> Dict[str, int]:
    return {
        "players": 0,
        "teams": 0,
        "rosters": 0,
        "games": 0,
        "versions": 0,
        "events": 0,
        "memberships": 0,
        "shares": 0,
        "invites": 0,
        "mailContacts": 0,
    }


# ==========================================================================
# Player erasure
# ==========================================================================

def _record_names(stored: Optional[dict]) -> set:
    """The display names on a player record: the name and the nickname. The
    app renders ``nickname || name``, so each is a display name in its own
    right and has to be matched and searched for like the other. A name that
    was stored with half of a character pair in it counts in its whole form
    as well: a document stored since has it in that one."""
    names = {
        value for value in ((stored or {}).get("name"), (stored or {}).get("nickname"))
        if isinstance(value, str) and value
    }
    return names | {tombstones.whole_text(name) for name in names}


def erase_player(player_id: str, *, dry_run: bool = False,
                 tombstone_id: Optional[str] = None,
                 allowed_teams: Optional[Iterable[str]] = None,
                 requested_by: Optional[str] = None,
                 quiet_dirs: frozenset = frozenset(),
                 quiet_since: Optional[float] = None) -> Dict[str, Any]:
    """Erase one player everywhere, or report what erasing them would touch.

    Deletes the player record and rewrites every reference to them — in team
    rosters and lines, in tournament-event rosters, in each game's
    ``current.json`` and in **every file under its ``versions/`` and
    ``conflicts/``** — to an opaque tombstone.

    Args:
        player_id: The player to erase.
        dry_run: Run the identical traversal and return counts without writing
            anything. This is what the preview endpoint calls.
        tombstone_id: Reuse a specific tombstone instead of minting one. Not
            exposed over HTTP; it exists so a retry after a partial failure can
            finish the job under the tombstone the first attempt already wrote.
        allowed_teams: The teams the caller coaches. None means no limit (an
            administrator, or a call made by the server itself). With a limit,
            a player who has a record is erased only if every team whose
            roster lists them is on it, and only those teams' documents are
            rewritten, for a player with a record or without. See the module
            docstring.
        requested_by: The account asking, recorded with the erasure.
        quiet_dirs: Game directories known to mention neither this player's
            ID nor a name on their record (``erase_players`` works them out
            for a whole group). Not exposed over HTTP.

    Returns:
        ``{"playerId", "tombstoneId", "dryRun", "counts", "warnings",
        "found", "alreadyErased"}``.
        ``counts`` uses the shared preview shape; for a player erasure
        ``games`` counts games *scrubbed* (not deleted), ``versions`` counts
        backups rewritten (version and conflict backups), ``rosters`` counts
        team documents edited, and teams/memberships/shares/invites are always
        zero. ``found`` is whether there was a record or any reference to
        erase; ``alreadyErased`` whether this ID was erased before by this
        requester or for one of ``allowed_teams`` (always, without a limit).

    Raises:
        ErasureNotPermitted: A team outside ``allowed_teams`` lists the
            player on its roster. Raised before any mutation.
        ErasureBlocked: Some target file sits in an unwritable directory.
            Raised before any mutation; nothing has been changed.
    """
    if tombstone_id is not None and not TOMBSTONE_RE.match(tombstone_id):
        raise ValueError(f"Invalid tombstone id: {tombstone_id!r}")

    allowed = None if allowed_teams is None else {
        team for team in allowed_teams if isinstance(team, str) and team
    }
    # Everything stored from here on is looked at once more after the erasure
    # is written down (below). With ``quiet_dirs`` that has to reach back to
    # when they were worked out; a little further does no harm.
    looked_from = (time.time() if quiet_since is None else quiet_since) - _CLOCK_SLACK

    # The name comes from the player record. On a retry after a partial
    # failure the record is still there (it is deleted last, deliberately), so
    # name-only references remain reachable. Once the record is gone the
    # erasure is ID-driven, which is exactly right: after a clean run the ID
    # appears nowhere and the re-run finds nothing.
    stored = None
    if player_storage.player_exists(player_id):
        try:
            stored = player_storage.get_player(player_id)
        except (FileNotFoundError, ValueError):
            stored = None

    # The nickname is a display name in its own right — the app renders
    # `nickname || name` — so it has to be matched and pre-filtered on exactly
    # like the name. See PlayerScrubber.
    record_names = _record_names(stored)

    # A retry reuses the tombstone the first attempt already wrote into the
    # documents it reached, so a partially-failed erasure doesn't split one
    # person across two tombstone rows in historical stats. The deny-list is
    # where that mapping lives (keyed by a hash of the ID, never the ID).
    entry = tombstones.player_entry(player_id)
    tombstone = (
        tombstone_id
        or (entry or {}).get("tombstoneId")
        or mint_tombstone_id()
    )
    already_erased = entry is not None and (
        allowed is None
        or tombstones.erasure_known_to(player_id, team_ids=allowed, user_id=requested_by)
    )

    # Who has a say: every team whose roster lists the player. Read from the
    # team files; the index is a cache of them.
    if allowed is not None and stored is not None:
        others = {team for team in index_storage.get_teams_listing_player(player_id)
                  if team not in allowed}
        if others:
            raise ErasureNotPermitted(len(others))

    # Where to look. A player with a record is looked for everywhere, so that
    # the result can say what other teams still have. One without is looked
    # for in the caller's own teams: those documents are the caller's, and
    # nobody else's are read on the strength of an ID anyone could have typed.
    search = None if (stored is not None or allowed is None) else allowed

    holding, team_names, mail_teams = _find_references(player_id, search, quiet_dirs)
    # The teams this run may rewrite and that refer to the player by ID. What
    # one of them calls the player counts in its own documents; what another
    # team calls them is nothing to this run.
    reach = {team for team in holding
             if team and (allowed is None or team in allowed)}
    found_names: set = set()
    for team, called in team_names.items():
        if allowed is None or team in allowed:
            found_names |= called
    if found_names - record_names:
        # A stored document calls this player something the record does not.
        # Whoever worked out the quiet directories did not look for that
        # name, so they are all read after all.
        quiet_dirs = frozenset()

    counts = _empty_counts()
    warnings: List[str] = []
    exists = stored is not None or bool(holding)
    left_alone = 0

    if exists:
        names = record_names | found_names
        scrubber = PlayerScrubber(player_id, None, tombstone, extra_names=names)
        run = _PlayerErasure(player_id, tombstone, record_names,
                             team_names=team_names, allowed=allowed,
                             name_teams=reach, count_left=stored is not None,
                             dry_run=dry_run)

        def remember(teams: Iterable[Optional[str]], seen: Dict[Optional[str], set]) -> None:
            """Write the erasure down, team by team: each with the record's
            names and its own."""
            listed = sorted(team for team in teams if team)
            if not listed:
                tombstones.record_player_erasure(
                    player_id, tombstone, names=record_names, requested_by=requested_by)
            for team in listed:
                tombstones.record_player_erasure(
                    player_id, tombstone,
                    names=record_names | team_names.get(team, set()) | seen.get(team, set()),
                    team_ids=[team], requested_by=requested_by,
                )

        targets = list(_iter_candidate_files(scrubber.needles(), search, quiet_dirs))

        # Fail before destroying anything: a refused erasure is recoverable, a
        # half-scrubbed history that the caller believes is clean is not.
        if not dry_run:
            blocked = [str(p) for p, _ in targets if not _writable_dir(p)]
            if stored is not None:
                player_file = Path(player_storage.PLAYERS_DIR) / f"{player_id}.json"
                if player_file.exists() and not _writable_dir(player_file):
                    blocked.append(str(player_file))
            if blocked:
                raise ErasureBlocked(blocked)

            # Record the erasure BEFORE rewriting anything. From here on a
            # write from a device that has not caught up is refused or
            # scrubbed on arrival, including one that lands while the files
            # below are still being rewritten (see storage/tombstones.py).
            remember(reach, {})

            # ...and one that landed between the search above and this
            # moment was stored as it came. Whatever has been written since
            # the search began is looked at again.
            listed = {path for path, _ in targets}
            targets.extend(
                (path, kind) for path, kind in _iter_candidate_files(
                    scrubber.needles(), search, since=looked_from)
                if path not in listed)

        for path, kind in targets:
            if not run.scrub(path, kind):
                continue
            if kind == "game":
                if path.name == "current.json":
                    counts["games"] += 1
                else:
                    counts["versions"] += 1
            elif kind == "team":
                counts["rosters"] += 1
            elif kind == "event":
                counts["events"] += 1

        # A server set up to keep each game under version control
        # (BREAKSIDE_ENABLE_GIT_VERSIONING) has every earlier state of the
        # game in that history, names included. It cannot be rewritten file
        # by file like the backups, so for a game this erasure changed it
        # goes; the next sync starts a new one.
        histories = sorted(game_dir / ".git" for game_dir in run.game_dirs
                           if (game_dir / ".git").is_dir())
        histories_left = 0
        if not dry_run:
            for history in histories:
                try:
                    shutil.rmtree(history)
                except OSError:
                    histories_left += 1
                    logger.error("ERASURE: could not delete the version-control "
                                 "history at %s", history)

        if not dry_run:
            # What the run itself turned up: a team reached by name alone, or
            # a document that called the player something new.
            more = {team: seen for team, seen in run.seen.items() if team and (
                team not in reach
                or seen - record_names - team_names.get(team, set()))}
            if more:
                remember(more, run.seen)

            # Index buckets. Done after the documents so that a rebuild would
            # produce exactly this state: the tombstone now appears in the
            # scrubbed games, so it takes the player's place in
            # gameRoster/playerGames, while playerTeams simply loses the entry
            # (the tombstone is on no roster). An erasure limited to some
            # teams' documents changes those games' and teams' rows only: the
            # player keeps the rows of another team's games that still name
            # them.
            if allowed is None:
                index_storage.replace_player_in_index(player_id, tombstone)
                cleaned = set(run.games)
            else:
                # The games this run rewrote, and the caller's teams' games
                # that somebody else cleaned first: a sync that landed while
                # this was at work was scrubbed as it was stored, and left
                # this run nothing to rewrite in that game.
                cleaned = set(run.games) | {
                    game_id for game_id in index_storage.get_player_games(player_id)
                    if _game_dir_team(Path(game_storage.GAMES_DIR) / game_id) in allowed}
                index_storage.replace_player_in_index(
                    player_id, tombstone,
                    game_ids=cleaned, team_ids=run.team_files,
                )
            # ...and whatever else those games no longer list. The index
            # takes a lineup entry with a hyphen in it for an ID, so a
            # hyphenated display name can be in that file as well.
            index_storage.reindex_games(cleaned)

        # Mailing lists (storage/mail_storage.py): the player's own alias
        # address, their guardians' links (a guardian left with no player goes
        # too), a pickup player's entry on an event list, held mail addressed
        # to the alias, and log lines that name it.
        mail_counts = mail_storage.scrub_player_from_mail(
            player_id, dry_run=dry_run, teams=allowed,
            rewrite=free_text_rewriter(run.all_names() | names),
            text_teams=reach,
        )
        if run.count_left and allowed is not None:
            elsewhere = {team for team in mail_teams if team not in allowed}
            run.left_alone += len(elsewhere)
            run.left_teams |= elsewhere
        counts["mailContacts"] = mail_counts["contacts"]

        # The record itself, last.
        if stored is not None:
            counts["players"] = 1
            if not dry_run:
                player_storage.delete_player(player_id)

        if run.name_only_matches:
            # What "by name alone" can catch follows PlayerScrubber._claims:
            # a name stays where the document itself lists a teammate who
            # goes by it, and nowhere else.
            warnings.append(
                f"{run.name_only_matches} reference(s) carry a name but no "
                f"player ID and were matched by name alone. A name is left "
                f"where the same document lists a teammate who goes by it. In "
                f"a document that lists no such teammate, such as a game "
                f"stored without its own copy of the roster, a teammate with "
                f"the same display name is affected too."
            )
        if counts["versions"]:
            warnings.append(
                f"{counts['versions']} version backup(s) will be rewritten in place; "
                f"the pre-erasure snapshots are not recoverable."
            )
        if histories:
            warnings.append(
                f"{len(histories)} game(s) are also kept under version control on "
                f"this server. That history cannot be rewritten, so it is deleted."
            )
        if histories_left:
            warnings.append(
                f"The version-control history of {histories_left} game(s) could "
                f"not be deleted and still holds this player's name. Whoever "
                f"runs the server has to remove it."
            )
        if run.unreadable:
            warnings.append(
                f"{run.unreadable} stored file(s) that mention this player could not "
                f"be read and were skipped. They are damaged copies the app cannot "
                f"open either, but they are still on the server."
            )
        left_alone = run.left_alone
        if run.left_alone:
            # No roster of those teams lists the player (the erasure would
            # have been refused), and the app offers Erase for a player on a
            # roster only. So nobody can do it from the app.
            teams_left = len(run.left_teams)
            warnings.append(
                f"{run.left_alone} document(s) of {teams_left} other team"
                f"{'' if teams_left == 1 else 's'} mention this player and were "
                f"left as they are: what another team has written down is that "
                f"team's. A coach of {'that team' if teams_left == 1 else 'those teams'} "
                f"cannot erase the player there either: the app offers Erase "
                f"only for a player on the team's roster. To have the name "
                f"taken out of those documents, {WRITE_TO_US}."
            )
        if run.names_left:
            teams_left = len(run.names_left_teams)
            warnings.append(
                f"{run.names_left} document(s) of {teams_left} team"
                f"{'' if teams_left == 1 else 's'} that never had this player "
                f"by ID carry the same name with no player ID. They may be "
                f"about somebody else and were left as they are."
            )
        if stored is None and search is not None:
            warnings.append(
                "This player has no record of their own, so only your own teams' "
                "games, events and email lists were searched."
            )
        replaced, left = mail_counts.get("freeText"), mail_counts.get("freeTextLeft")
        if replaced:
            warnings.append(
                f"{replaced} email subject(s), name(s) or contact note(s) spell "
                f"out this player's name; there it is replaced with "
                f"\"{TOMBSTONE_NAME}\"."
            )
        if left:
            warnings.append(
                f"{left} {'more ' if replaced else ''}"
                f"{'contain(s)' if replaced else 'email subject(s), name(s) or contact note(s) contain'} "
                f"a single word this player went by. A single word can be an "
                f"ordinary word or somebody else's name, so these are left as "
                f"they are. A contact's name can be changed in Email Lists. "
                f"The app has no field for a contact's note; for a note, "
                f"{WRITE_TO_US}. A subject or a sender's name in the activity "
                f"log cannot be changed and stays until the team is erased."
            )
        if mail_counts.get("textChecked"):
            warnings.append(
                "Email subjects and contact notes are free text. A name of two "
                "or more words is replaced where it is spelled out; a first name "
                "or nickname on its own, or another spelling, is not."
            )
        if mail_counts.get("damaged"):
            warnings.append(
                f"The email lists of {mail_counts['damaged']} team(s) could not be "
                f"searched, because the file with them is damaged. If this player "
                f"or their contacts are in it, they still are."
            )
        if mail_counts.get("held"):
            # The count comes from the subjects alone, and from names of two
            # or more words alone (mail_storage.scrub_player_from_mail).
            named = mail_counts.get("heldText")
            warnings.append(
                f"{mail_counts['held']} email(s) held for a coach's decision are "
                f"left as they are"
                + (f" ({named} name this player in the subject)" if named else "")
                + f". In held email only the subject is read, and only to "
                f"count those that spell out a name of two or more words: a "
                f"single word this player went by is not looked for, and the "
                f"rest of the message is not read. Held email is deleted "
                f"{mail_storage.QUARANTINE_TTL_DAYS} "
                f"days after it arrives unless a coach releases it."
            )

    warnings.append(
        "Erasure is irreversible. Spreadsheet and JSON exports already downloaded "
        "still contain the original name and cannot be reached."
    )

    return {
        "playerId": player_id,
        "tombstoneId": tombstone,
        "dryRun": dry_run,
        "counts": counts,
        "warnings": warnings,
        "found": exists,
        "alreadyErased": already_erased,
        # Documents of teams outside ``allowed_teams`` that still mention the
        # player. For the server's own use; the API says it in a warning.
        "leftAlone": left_alone,
    }


def erase_players(player_ids: Iterable[str], *,
                  allowed_teams: Optional[Iterable[str]] = None,
                  requested_by: Optional[str] = None,
                  report_left: bool = False):
    """Erase several players, one after another: ``(erased, held)``, or with
    ``report_left`` ``(erased, held, elsewhere)``, where ``elsewhere`` are the
    erased players another team's documents still mention.

    Each is erased exactly as ``erase_player`` would erase them alone, with
    the same ``allowed_teams`` and ``requested_by``. ``held`` are the players
    a team outside ``allowed_teams`` lists on its roster; they are left as
    they are.

    The stored games are read once for the whole group instead of once (in
    fact twice) per player, which is the difference between seconds and
    minutes for a full roster.

    Raises:
        ErasureBlocked: as ``erase_player``. Players before the one that was
            blocked are erased; that one and the rest are not.
    """
    ordered = list(dict.fromkeys(p for p in player_ids if isinstance(p, str) and p))
    quiet_dirs: frozenset = frozenset()
    quiet_since = time.time()
    if len(ordered) > 1:
        needles: List[bytes] = []
        for player_id in ordered:
            needles.extend(_needles(player_id))
            stored = None
            if player_storage.player_exists(player_id):
                try:
                    stored = player_storage.get_player(player_id)
                except (FileNotFoundError, ValueError):
                    stored = None
            for name in _record_names(stored):
                needles.extend(_needles(name))
        quiet_dirs = _quiet_game_dirs(needles)

    erased: List[str] = []
    held: List[str] = []
    elsewhere: List[str] = []
    for player_id in ordered:
        try:
            result = erase_player(player_id, allowed_teams=allowed_teams,
                                  requested_by=requested_by, quiet_dirs=quiet_dirs,
                                  quiet_since=quiet_since)
        except ErasureNotPermitted:
            held.append(player_id)
            continue
        erased.append(player_id)
        if result["leftAlone"]:
            elsewhere.append(player_id)
    if report_left:
        return erased, held, elsewhere
    return erased, held


# ==========================================================================
# Team erasure
# ==========================================================================

def _games_by_team() -> Dict[str, Optional[str]]:
    """``{game id: team id}`` for every stored game, read from disk rather
    than the index.

    ``teamGames`` is a cache and this codebase has already been burned by
    trusting it (see ``get_player_teams_verified``): an index that had not been
    rebuilt in eight months was found in production. A missed game here would
    survive the erasure of its team with its full roster snapshot intact.
    """
    return {game["game_id"]: game.get("teamId")
            for game in game_storage.list_all_games()}


def _named_by_another_team(player_id: str, own: set, games: Dict[str, Optional[str]]) -> bool:
    """Whether a team outside ``own`` has ``player_id`` in a game, on an event
    roster or on an email list.

    The quick form of what ``erase_player`` finds by reading every file: it
    trusts the index for which games a player is in. Good enough to say in a
    preview that some of another team's documents will be left as they are.
    It decides nothing: a mention gives that team no say over the erasure.
    """
    for game_id in index_storage.get_player_games(player_id):
        # A row for a game that is no longer stored says nothing.
        if game_id in games and games[game_id] not in own:
            return True
    for event in event_storage.list_events():
        if event.get("teamId") in own:
            continue
        roster = event.get("roster")
        if not isinstance(roster, dict):
            continue
        if player_id in index_storage.id_list(roster.get("playerIds")):
            return True
        pickups = roster.get("pickupPlayers")
        if any(isinstance(entry, dict) and entry.get("id") == player_id
               for entry in (pickups if isinstance(pickups, list) else [])):
            return True
    return any(team not in own
               for team in mail_storage.mail_teams_for_player(player_id))


def players_named_elsewhere(player_ids: Iterable[str], *,
                            ignoring_teams: Iterable[str] = ()) -> List[str]:
    """Of ``player_ids``, those a team's games, tournament events or email
    lists mention (teams in ``ignoring_teams`` aside). The quick form, like
    ``_named_by_another_team``, and like it for saying so in a preview."""
    own = {t for t in ignoring_teams if isinstance(t, str)}
    games = _games_by_team()
    return [player_id for player_id in player_ids
            if _named_by_another_team(player_id, own, games)]


def _shares_of_team(team_id: str, games: Iterable[str],
                    events: Iterable[str]) -> List[share_storage.StoredShare]:
    """The share links of a team: every one whose record names the team, and
    every one that opens one of its ``games`` or ``events``, since it goes
    when they do. Found by the records and not by their look-up file, which
    can lack one."""
    own = {("game", game_id) for game_id in games}
    own |= {("event", event_id) for event_id in events}
    return [share for share in share_storage.stored_shares()
            if share.record.get("teamId") == team_id or share.opens & own]


def _shares_of_no_known_team(games: Iterable[str]) -> List[str]:
    """The share links that could be any team's, by their IDs, which are
    random: the record does not name a team (most likely it cannot be read),
    and what the link opens is none of ``games``, which are all that are
    stored, and no stored event."""
    silent = [share for share in share_storage.stored_shares()
              if not share.record.get("teamId")]
    if not silent:
        return []
    stored = {("game", game_id) for game_id in games}
    stored |= {("event", event["id"]) for event in event_storage.list_events()}
    return [share.id for share in silent if not share.opens & stored]


def _invites_of_team(team_id: str) -> List[str]:
    """The invites of a team, by their IDs, also those that are damaged."""
    return [invite.id for invite in invite_storage.stored_invites()
            if team_id in invite.teams]


def _memberships_of_team(team_id: str) -> List[str]:
    """The memberships of a team, by their IDs, also those that are damaged."""
    return [membership.id for membership in membership_storage.stored_memberships()
            if team_id in membership.teams]


def _access_records_of_no_known_team() -> List[str]:
    """The invites and memberships that could be any team's, by their IDs,
    which are random: they are damaged, and nothing says whose they are. The
    log names them, since they stay when a team goes."""
    left = [stored.id for stored in (*invite_storage.stored_invites(),
                                     *membership_storage.stored_memberships())
            if not stored.teams]
    if left:
        logger.warning("Invite and membership record(s) that cannot be matched to a team: %s",
                       ", ".join(left))
    return left


def team_dependants(team_id: str) -> Dict[str, int]:
    """What is stored under ``team_id`` besides the team record, by kind.

    ``memberships``, ``invites``, ``games``, ``shares``, ``events``, and
    ``mail`` (1 when the team has email lists or an address name). Everything
    here is keyed to the ID and nothing else, so it all belongs to whoever
    holds the ID: this is what a caller asks before letting anyone create a
    team under an ID with no record, and before deleting a record out from
    under the rest.

    Games are found on disk, as ``erase_team`` finds them, so this costs a
    read of every game's current file: call it off the event loop.
    """
    games = [g for g, t in _games_by_team().items() if t == team_id]
    events = [event["id"] for event in event_storage.list_team_events(team_id)]
    return {
        "memberships": len(_memberships_of_team(team_id)),
        "invites": len(_invites_of_team(team_id)),
        "games": len(games),
        "shares": len(_shares_of_team(team_id, games, events)),
        "events": len(events),
        "mail": 1 if mail_storage.team_has_mail(team_id) else 0,
    }


def delete_team_and_members(team_id: str) -> Dict[str, int]:
    """Delete a team that has nothing but members: its record, its
    memberships and its invites, so that nothing is left under the ID.

    Not an erasure. The ID is not retired, the players keep their records,
    and nothing is rewritten; the caller has checked (``team_dependants``)
    that the team has no games, events, share links or email lists, which is
    what an erasure is for. ``delete_team_if_empty`` is that check and this
    in one step.

    Returns how many memberships and invites went with it.
    """
    invites = invite_storage.delete_invites(_invites_of_team(team_id))
    memberships = membership_storage.delete_memberships(_memberships_of_team(team_id))
    if team_storage.team_exists(team_id):
        team_storage.delete_team(team_id)
    index_storage.remove_team_from_index(team_id, [])
    # The ID can be used again, and the next team under it starts with
    # nothing filed there.
    membership_storage.remove_team_from_membership_index(team_id)
    invite_storage.drop_entries_without_record()
    _access_records_of_no_known_team()  # For the log: one may have been its
    return {"memberships": memberships, "invites": invites}


def team_has_content(left: Dict[str, int]) -> bool:
    """Whether what ``team_dependants`` found is more than members: games,
    tournament events, share links or email lists."""
    return bool(left["games"] or left["events"] or left["shares"] or left["mail"])


def delete_team_if_empty(team_id: str) -> Optional[Dict[str, int]]:
    """Delete ``team_id`` if it has nothing but members; otherwise change
    nothing and return what it has (``team_dependants``).

    The ID takes no writes while this looks and deletes
    (``tombstones.close_team_for_delete``): a game that syncs in the meantime
    is refused, and so is not left behind with no team. A game that got in
    just before is found by the look. Slow for the same reason as
    ``team_dependants``: call it off the event loop.
    """
    tombstones.close_team_for_delete(team_id)
    try:
        left = team_dependants(team_id)
        if team_has_content(left):
            return left
        delete_team_and_members(team_id)
        return None
    finally:
        tombstones.reopen_team(team_id)


def _stored_under_team(team_id: str,
                       games_by_team: Optional[Dict[str, Optional[str]]] = None
                       ) -> Dict[str, Any]:
    """What is stored under ``team_id`` besides the team record and the email
    lists, as IDs: what an erase of the team deletes.

    ``games_by_team`` saves reading every game again; pass ``{}`` to leave
    the games out.
    """
    if games_by_team is None:
        games_by_team = _games_by_team()
    games = sorted(g for g, t in games_by_team.items() if t == team_id)
    team_events = event_storage.list_team_events(team_id)
    events = {event["id"] for event in team_events}
    shares = _shares_of_team(team_id, games, events)
    live = {opened for share in shares
            if share.record and share_storage.is_share_valid(share.record)
            for opened in share.opens}
    # A link to an event opens the event's games as well.
    shown = {game_id for kind, game_id in live if kind == "game"}
    shown.update(game_id for event in team_events if ("event", event["id"]) in live
                 for game_id in event_storage.listed_game_ids(event))

    return {
        "games": games,
        "shares": {share.id for share in shares},
        "gamesWithLiveLinks": shown & set(games),
        "invites": set(_invites_of_team(team_id)),
        "memberships": set(_memberships_of_team(team_id)),
        "events": events,
    }


def _delete_stored_under_team(team_id: str, held: Dict[str, Any]) -> None:
    """Delete what ``_stored_under_team`` listed, memberships aside (they go
    last: until then a coach of the team can ask for the erase again)."""
    # The links first. If a link's record cannot be read, only the game or the
    # event it opens says whose it is, and an erase that stops in between has
    # to find it again.
    share_storage.delete_shares(held["shares"])
    # A game and an event take their links with them, so also one that was
    # made since the list was.
    for game_id in held["games"]:
        game_storage.delete_game(game_id)
    for event_id in sorted(held["events"]):
        event_storage.delete_event(event_id)
    invite_storage.delete_invites(held["invites"])
    mail_storage.delete_mail_directory(team_id)


def _count_versions(game_id: str) -> int:
    versions = Path(game_storage.GAMES_DIR) / game_id / "versions"
    if not versions.is_dir():
        return 0
    return sum(1 for _ in versions.glob("*.json"))


def erase_team(team_id: str, *, dry_run: bool = False,
               erase_orphaned_players: bool = False,
               allowed_teams: Optional[Iterable[str]] = None,
               requested_by: Optional[str] = None,
               already_gone: Iterable[str] = ()) -> Dict[str, Any]:
    """Erase a team and everything that only existed because of it.

    Cascade: the team's share links, every game whose ``teamId`` is this
    team (whole directory, ``versions/`` included), its tournament events, its
    invites, its memberships, and finally the team record and its index
    entries.

    Players are NOT erased by default. A player on this team *and* another team
    must survive, and a player on only this team is a person, not a side
    effect — the count is reported so the caller can decide.

    Args:
        team_id: The team to erase.
        dry_run: Identical traversal, no writes. What the preview calls.
        erase_orphaned_players: Also erase players left on no other team. The
            caller has to ask for this explicitly.
        allowed_teams: The teams the caller coaches; None for no limit (an
            administrator, or a call made by the server itself). It decides
            one thing here: a player on no other *roster* can still be in
            another team's games, events or email lists. They are erased
            with this team all the same, and those documents are rewritten
            only if that other team is the caller's too.
        requested_by: The account asking, recorded with the erasure.
        already_gone: Teams to treat as erased already. For a preview of
            several erasures in a row: a player on two of those teams is
            left on no team by the second one, not by neither.

    Returns:
        ``{"teamId", "dryRun", "counts", "orphanedPlayerIds",
        "unmatchedShares", "unmatchedAccessRecords", "playersNamedElsewhere",
        "warnings"}``. Here
        ``games`` counts games *deleted* and ``versions`` the backups
        destroyed with them.
        ``orphanedPlayerIds`` lists the players this leaves on no roster: all
        of them in a preview, and after an erasure the ones that were not
        erased with the team. ``unmatchedShares`` counts the damaged share
        links that are left because they could be any team's, and
        ``unmatchedAccessRecords`` the damaged invites and memberships.
        ``playersNamedElsewhere`` is how many of the players erased with the
        team are still in the documents of a team outside ``allowed_teams``:
        the number in the warning that says so, for a caller that words its
        own (``account_deletion``). The API does not pass it on.
    """
    counts = _empty_counts()
    warnings: List[str] = []

    exists = team_storage.team_exists(team_id)
    team = team_storage.get_team(team_id) if exists else {}

    games_by_team = _games_by_team()
    held = _stored_under_team(team_id, games_by_team)
    game_ids = held["games"]
    counts["games"] = len(game_ids)
    counts["versions"] = sum(_count_versions(gid) for gid in game_ids)

    # "Shared publicly" means a currently-valid share link, to the game or to
    # an event that lists it: anyone holding one can view the game with no
    # account. (It used to count the ``listed`` flag — the landing-page
    # listing — which has been disabled; see ``config.public_listing_enabled``.)
    share_ids = held["shares"]
    counts["shares"] = len(share_ids)
    listed_public = len(held["gamesWithLiveLinks"])
    unmatched_shares = _shares_of_no_known_team(games_by_team)
    unmatched_access = _access_records_of_no_known_team()

    invites = held["invites"]
    counts["invites"] = len(invites)

    memberships = held["memberships"]
    counts["memberships"] = len(memberships)

    # Tournament events belong to exactly one team. The spec's cascade omits
    # them, but leaving them behind orphans a document whose ``teamId`` points
    # at nothing and whose roster is a list of this team's player IDs — i.e.
    # names, in a file nothing can now reach through the UI.
    events = held["events"]
    counts["events"] = len(events)

    counts["teams"] = 1 if exists else 0

    # The team's mail directory (parent/player addresses) goes with the team.
    has_mail = mail_storage.team_has_mail(team_id)
    mail_contacts = mail_storage.count_mail_contacts(team_id)
    counts["mailContacts"] = mail_contacts or 0

    anything_stored = exists or has_mail or bool(
        game_ids or share_ids or invites or memberships or events)

    # Orphans: on this roster and no other.
    gone = {t for t in already_gone if isinstance(t, str)}
    orphans: List[str] = []
    for player_id in index_storage.roster_ids(team):
        others = [
            t for t in index_storage.get_player_teams_verified(player_id)
            if t != team_id and t not in gone
        ]
        if not others:
            orphans.append(player_id)

    # ...of which some may still be in another team's history. That history
    # is rewritten only if the team is the caller's as well; otherwise it is
    # left, and the result says so.
    own = None if allowed_teams is None else (
        {t for t in allowed_teams if isinstance(t, str) and t} | {team_id})
    named_elsewhere: List[str] = []
    if own is not None and erase_orphaned_players and dry_run:
        named_elsewhere = [player_id for player_id in orphans
                           if _named_by_another_team(player_id, own, games_by_team)]

    if listed_public:
        warnings.append(
            f"{listed_public} game(s) are shared publicly — an active share "
            f"link lets anyone holding it watch without an account"
        )
    # The app offers Erase for a player on a roster and lists no player who
    # is on none, so a record this leaves behind has no button afterwards.
    no_button = (
        "the app has no button that erases a player who is on no roster"
    )
    if orphans and not erase_orphaned_players:
        warnings.append(
            f"{len(orphans)} player(s) are on no other team. Unless they are "
            f"erased with this team, their records stay on the server, on no "
            f"team, and {no_button}: to have one erased later, {WRITE_TO_US}."
        )
    held_warning = (
        "{n} player(s) were put on another team's roster in the meantime and "
        "are not erased with this team; that takes a coach of every team "
        "that lists them"
    )
    elsewhere_warning = (
        "{n} of the player(s) erased with this team are also in another team's "
        "games, events or email lists. Their records are erased; what another "
        "team has written down is that team's, and those documents are left as "
        "they are. To have a name taken out there, " + WRITE_TO_US + "."
    )
    if named_elsewhere:
        warnings.append(elsewhere_warning.format(n=len(named_elsewhere)))
    if not exists and anything_stored:
        warnings.append(
            "This team's own record is already gone, and with it the roster. "
            "Player records that were only on this team are not erased here, "
            f"and {no_button}: to have one erased, {WRITE_TO_US}."
        )
    if unmatched_shares:
        logger.warning("Share record(s) that cannot be matched to a team: %s",
                       ", ".join(unmatched_shares))
        warnings.append(
            f"{len(unmatched_shares)} damaged share link(s) cannot be matched "
            f"to a team and will remain — such a link opens nothing, but it "
            f"may have been this team's"
        )
    if unmatched_access:
        warnings.append(
            f"{len(unmatched_access)} damaged invite(s) or membership(s) cannot "
            f"be matched to a team and will remain — such a file lets nobody "
            f"in, but it may have been this team's"
        )
    if mail_contacts is None:
        warnings.append(
            "This team's email contacts cannot be counted, because the file "
            "with them is damaged. It is erased with the team."
        )
    warnings.append(
        "Erasure is irreversible. Spreadsheet and JSON exports already downloaded "
        "are not affected and cannot be reached."
    )

    if dry_run:
        # Count the orphans only when the caller says they intend to erase
        # them, so the preview describes the operation that is actually about
        # to run rather than a different one.
        if erase_orphaned_players:
            counts["players"] = len(orphans)
        return {
            "teamId": team_id,
            "dryRun": True,
            "counts": counts,
            "orphanedPlayerIds": orphans,
            "unmatchedShares": len(unmatched_shares),
            "unmatchedAccessRecords": len(unmatched_access),
            "playersNamedElsewhere": len(named_elsewhere),
            "warnings": warnings,
        }

    # --- destructive from here -------------------------------------------
    #
    # The order is what makes this safe to interrupt and safe to run beside
    # other requests:
    #
    # 1. The ID is retired first. From then on nothing more is stored under
    #    it (storage/tombstones.py, "A team ID that takes no writes"), so
    #    what is found next is all there will ever be. Only when there was
    #    something to erase: an ID nothing was ever stored under is not
    #    retired by asking.
    # 2. What is stored under the ID is listed again, and deleted.
    # 3. The record, then the memberships, last: until they are gone a coach
    #    of the team can ask for the erase again and finish one that stopped
    #    partway (and so can whoever asked, afterwards).
    if anything_stored:
        tombstones.record_team_erasure(team_id, requested_by=requested_by)
        held = _stored_under_team(team_id)
        late_games = [g for g in held["games"] if g not in game_ids]
        counts["versions"] += sum(_count_versions(g) for g in late_games)
        game_ids = sorted(set(game_ids) | set(held["games"]))
        held["games"] = game_ids
        for kind in ("shares", "invites", "events", "memberships"):
            held[kind] = set(held[kind]) | {
                "shares": share_ids, "invites": invites,
                "events": events, "memberships": memberships}[kind]
            counts[kind] = len(held[kind])
        counts["games"] = len(game_ids)

    _delete_stored_under_team(team_id, held)

    # Orphaned players before the record goes, so erase_player's scan runs
    # while the data dir is otherwise settled. Their games are already gone, so
    # this reduces to deleting each record and its index rows.
    survivors = list(orphans)
    elsewhere: List[str] = []
    if erase_orphaned_players:
        erased, refused, elsewhere = erase_players(
            orphans, allowed_teams=own, requested_by=requested_by, report_left=True)
        counts["players"] = len(erased)
        survivors = [player_id for player_id in orphans if player_id not in erased]
        if elsewhere:
            warnings.insert(0, elsewhere_warning.format(n=len(elsewhere)))
        if refused:
            warnings.insert(0, held_warning.format(n=len(refused)))

    if team_storage.team_exists(team_id):
        team_storage.delete_team(team_id)

    membership_storage.delete_memberships(held["memberships"])

    # Once more, for what a request that was past its checks before the ID
    # was retired stored while the rest was going. A game cannot be among
    # it (the save asks under the lock the ID was retired under).
    if anything_stored:
        late = _stored_under_team(team_id, {})
        _delete_stored_under_team(team_id, late)
        membership_storage.delete_memberships(late["memberships"])

    # The indexes, last: none names the team or anything of the team's
    # afterwards. Those of the memberships, the invites and the share links
    # can have an entry with nothing behind it (an earlier erase stopped
    # partway, say), which the deletes above did not come across.
    index_storage.remove_team_from_index(team_id, game_ids)
    membership_storage.remove_team_from_membership_index(team_id)
    invite_storage.drop_entries_without_record()
    share_storage.drop_entries_without_record()

    return {
        "teamId": team_id,
        "dryRun": False,
        "counts": counts,
        "orphanedPlayerIds": survivors,
        "unmatchedShares": len(unmatched_shares),
        "unmatchedAccessRecords": len(unmatched_access),
        "playersNamedElsewhere": len(elsewhere),
        "warnings": warnings,
    }
