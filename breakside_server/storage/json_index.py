"""
A look-up file and the records it is worked out from.

Memberships, invites and share links are stored one JSON file each, and beside
them each kind keeps a small ``_index.json`` that says which records to open
for a team, an account, a code or a hash. The email lists have one file per
team and ``_slugs.json``, which says the same of an address.
:class:`JsonIndex` is that pattern written once.

**The records are what counts.** The look-up file only says where to look, and
all it says can be worked out from them. So one that cannot be used (it may
not be opened, is torn, is not text, holds something else, or is gone while
records are stored) is made anew from the records at once, by whoever comes
across it first, reader or writer (:meth:`JsonIndex.load`). It is never taken
for an empty one: that would tell everybody that they are on no team, and the
next new entry, written back into it, would make that last.

**A damaged record** is one whose file is there and does not give a record.
Either of two things is wrong with it:

- It is *unreadable*: the file cannot be opened, most likely because of its
  owner or its mode. It can come back as it was. Whoever asks for that very
  record is told that the server cannot tell (:class:`RecordsUnreadable`), and
  not that there is none.
- It is *broken*: the file is torn, is not text, or holds something else.
  Nothing is left in it that could count, so it counts for nothing.

A list leaves out either, and the log names the record by its ID. Whose it is,
only the look-up file still says. So a new one has the damaged record where the
last good one had it, and names it under ``DAMAGED`` as well: it is made anew
once more as soon as the record reads again.

**What nobody can tell.** A look-up file can be lost together with a record.
If the server has not seen it whole since it was started, nothing says whose
that record is. It is nobody's then, and whoever asks for theirs is told that
there is none, until its file reads again. That can be wrong for one person,
and is better than an answer to nobody: a stray file would be enough for that.
It is another matter if there are more such records than others, because the
whole folder has the wrong owner, say. Then nobody is told that there is none
(:meth:`JsonIndex.assert_may_say_none`).
"""
import copy
import errno
import json
import logging
import os
import re
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import (
    Any, Callable, Dict, Iterable, Iterator, List, Mapping, NamedTuple,
    Optional, Set, Tuple,
)

from .file_utils import atomic_write_json

logger = logging.getLogger(__name__)

# The key of a look-up file for the records that were damaged when it was made.
DAMAGED = "damaged"


class RecordsUnreadable(Exception):
    """The answer depends on a file that is there and that the server cannot
    read, so that "no" would be a guess. The app is answered 503 (``main.py``),
    which it takes for a reason to wait and not for a refusal."""

    def __init__(self):
        super().__init__(
            "The server cannot read some of its own files right now, so it "
            "cannot answer this. Whoever runs it has to put that right. "
            "Try again later."
        )


def read_record(path: Path) -> Optional[Dict[str, Any]]:
    """
    The JSON object in a file.

    Returns:
        The object; ``{}`` if the file holds none (it is torn, is not text,
        or is JSON of another kind); None if it cannot be read (its owner or
        its mode, or the disk), so that nobody knows what it holds

    Raises:
        FileNotFoundError: There is no such file, also because none can have
            that name (an ID comes from whoever asks)
    """
    try:
        f = open(path, "r")
    except FileNotFoundError:
        raise
    except (OSError, ValueError) as exc:
        if isinstance(exc, ValueError) or exc.errno == errno.ENAMETOOLONG:
            raise FileNotFoundError(errno.ENOENT, "No file can have this name") from exc
        return None
    with f:
        try:
            record = json.load(f)
        except OSError:
            return None
        except (ValueError, RecursionError):
            return {}
    return record if isinstance(record, dict) else {}


def record_ids(folder: Path) -> List[str]:
    """The IDs of the records in a folder that has one file for each, whatever
    has become of the files. Raises OSError if the folder cannot be listed:
    that is not one with nothing in it."""
    try:
        names = os.listdir(folder)
    except FileNotFoundError:
        return []  # Nothing was ever stored
    return sorted(name[:-len(".json")] for name in names
                  if name.endswith(".json") and not name.startswith("_"))


class Stored(NamedTuple):
    """A record that is stored, whatever has become of its file."""
    id: str
    record: Dict[str, Any]        # What the file holds, as far as it reads
    whole: bool                   # Whether that is such a record, and counts
    unreadable: bool              # Whether the file cannot be opened
    filed: Dict[str, Set[str]]    # For each map of the index, its keys there

    def about(self, field: str, bucket: str) -> Set[str]:
        """Whose the record is. A whole one says so itself, in ``field``. A
        damaged one is of whoever it still names there, and of whoever the
        index has it under in ``bucket``: the two differ if its file has
        become a copy of another's, and then both have to find it."""
        said = self.record.get(field)
        named = {said} if isinstance(said, str) and said else set()
        return named if self.whole else named | self.filed.get(bucket, set())


def ids_in_entry(bucket: str, key: str, value: Any) -> List[str]:
    """The records that an entry of an index is about: the IDs in its list, or
    the one it holds."""
    values = value if isinstance(value, list) else [value]
    return [record_id for record_id in values if isinstance(record_id, str)]


def made_at(record: Dict[str, Any]) -> str:
    """When a record was made, as text, for putting records in that order. One
    that does not say comes first."""
    made = record.get("joinedAt") or record.get("createdAt")
    return made if isinstance(made, str) else ""


def _is_entry(value: Any, kind: type) -> bool:
    """Whether a map of this kind can have such a value under a key."""
    if not isinstance(value, kind) or not value:
        return False
    return kind is not list or all(isinstance(item, str) for item in value)


class JsonIndex:
    def __init__(
        self,
        what: str,
        path_getter: Callable[[], Path],
        maps: Mapping[str, type],
        stored_ids: Callable[[], List[str]],
        file_of: Callable[[str], Path],
        is_record: Callable[[str, Dict[str, Any]], bool],
        add_entry: Callable[[Dict[str, Any], Dict[str, Any]], None],
        ids_of: Callable[[str, str, Any], List[str]] = ids_in_entry,
        id_prefix: Optional[str] = None,
    ):
        """
        Paths come from callables, so that tests can patch the module-level
        directories and ``INDEX_FILE`` constants after import.

        Args:
            what: What a record is called in the log ("membership").
            path_getter: Returns the path of the look-up file.
            maps: The maps of the index, and what each has under a key:
                ``list`` (of record IDs), ``str`` or ``dict``.
            stored_ids: Returns the IDs of everything that is stored, in
                whatever state. Raises OSError if that cannot be seen.
            file_of: Returns the path of a record's file.
            is_record: ``is_record(record_id, object)``: whether what the
                record's file holds is such a record.
            add_entry: ``add_entry(index, record)`` files one record.
            ids_of: ``ids_of(map, key, value)``: the IDs of the records that
                an entry is about.
            id_prefix: What the ID of every such record begins with; the rest
                is random, in hexadecimal. None if the IDs are made of names:
                the log does not name a damaged record then.
        """
        self._what = what
        self._path = path_getter
        self._maps = dict(maps)
        self._stored_ids = stored_ids
        self._file_of = file_of
        self._is_record = is_record
        self._add_entry = add_entry
        self._ids_of = ids_of
        self._id = re.compile(f"{id_prefix}[0-9a-f]+") if id_prefix else None
        # Re-entrant, because whoever finds the look-up file damaged makes it
        # anew, and can be somebody who holds the lock already.
        self._lock = threading.RLock()
        self._updating = False
        # The last look-up file that was whole, and what was in it. Nobody
        # changes that: ``update`` works on a copy.
        self._last_good: Tuple[Optional[Path], Dict[str, Any]] = (None, {})
        # The damaged files that the log has been told of, and their state.
        self._told: Dict[str, Any] = {}

    # ----------------------------------------------------------------------
    # The look-up file
    # ----------------------------------------------------------------------

    def load(self) -> Dict[str, Any]:
        """
        The index, for looking something up and not for changing it. All of
        its maps are there and hold what they should: a file of which that is
        not true is made anew first.

        Raises:
            RecordsUnreadable: It has to be made anew, and the folder of the
                records cannot be listed. Nothing is written then.
        """
        index = self._in_file()
        if index is not None:
            return index
        with self._lock:
            # Somebody else may have made it anew while this one waited.
            index = self._in_file()
            if index is None:
                index = self._make()
                self._put_in_place(index)
        return index

    def save(self, index: Dict[str, Any]) -> None:
        """Save the index atomically."""
        path = self._path()
        atomic_write_json(path, index)
        self._last_good = (path, index)

    @contextmanager
    def update(self):
        """Serialized read-modify-write: lock, load, yield the index, save. If
        nothing was changed, nothing is written. Not to be used inside itself:
        the outer one would write back a copy without the inner one's change."""
        with self._lock:
            if self._updating:
                raise RuntimeError("an update of this index is under way already")
            self._updating = True
            try:
                before = self.load()
                index = copy.deepcopy(before)
                yield index
                if index != before:
                    self.save(index)
            finally:
                self._updating = False

    def lock(self):
        """The lock that every writer of the index holds, and with it whoever
        makes, changes or deletes a record, from reading it to writing it. A
        record written back after somebody else deleted it would be there
        again, and one made while the index is made anew would be missing from
        it. Re-entrant."""
        return self._lock

    def rebuild(self) -> Dict[str, Any]:
        """
        Make the index anew from the records, whatever state its file is in.
        A damaged record is passed over and keeps its entries.

        Returns:
            The rebuilt index

        Raises:
            RecordsUnreadable: As :meth:`load`
        """
        with self._lock:
            index = self._make()
            self.save(index)
        return index

    def _in_file(self) -> Optional[Dict[str, Any]]:
        """The index as its file has it, or None if it has to be made anew."""
        path = self._path()
        try:
            index = read_record(path)
        except FileNotFoundError:
            return None
        if not index or not self._is_index(index):
            return None
        self._last_good = (path, index)
        damaged = index.get(DAMAGED, ())
        if sum(not stored.whole for stored in self._read(damaged)) < len(damaged):
            return None  # One can say now whose it is, or it is gone
        return index

    def _is_index(self, held: Dict[str, Any]) -> bool:
        if DAMAGED in held and not _is_entry(held[DAMAGED], list):
            return False
        return all(
            isinstance(held.get(name), dict)
            and all(_is_entry(value, kind) for value in held[name].values())
            for name, kind in self._maps.items())

    def _make(self) -> Dict[str, Any]:
        """The index, worked out from the records. Called under the lock."""
        stored = list(self._read(self._all_ids()))
        index: Dict[str, Any] = {name: {} for name in self._maps}
        damaged = {s.id for s in stored if not s.whole}
        if damaged:
            # They come before the others: a name that one of them has is not
            # free.
            for held in self.before():
                self._keep_entries(index, held, damaged)
            index[DAMAGED] = sorted(damaged)
        for record in sorted((s.record for s in stored if s.whole), key=made_at):
            self._add_entry(index, record)
        return index

    def before(self, whole: bool = False) -> List[Dict[str, Any]]:
        """What an index that is made anew can ask for where a damaged record
        was filed: the file that is there, as far as it reads, and the last
        one that was whole. The first is left out for ``whole``, if it is
        not."""
        path, last_good = self._path(), self._last_good
        try:
            held = [read_record(path) or {}]
        except FileNotFoundError:
            held = []
        if last_good[0] == path:
            held.append(last_good[1])
        return [index for index in held if self._is_index(index)] if whole else held

    def _put_in_place(self, index: Dict[str, Any]) -> None:
        """Write an index that was made anew. If it cannot be written it is
        made anew for every request until it can: slow, and right."""
        path = self._path()
        if not any(index.values()) and not os.path.lexists(path):
            return  # Nothing is stored, so there is nothing to look up yet
        try:
            self.save(index)
        except OSError as exc:
            if self.is_news(path):
                logger.error("The look-up file %s cannot be used and cannot be "
                             "written: %s", path, exc)
            return
        self._told.pop(str(path), None)
        unknown = len(self.unknown(index))
        logger.log(
            logging.ERROR if unknown else logging.WARNING,
            "The look-up file %s could not be used as it was. It was made anew "
            "from the %s records. Damaged records: %d. Records that cannot be "
            "opened, with nothing to say whose they are: %d",
            path, self._what, len(index.get(DAMAGED, ())), unknown)

    # ----------------------------------------------------------------------
    # The entries of an index
    # ----------------------------------------------------------------------

    def _keep_entries(self, index: Dict[str, Any], held: Dict[str, Any],
                      record_ids: Set[str]) -> None:
        """Copy into the index what ``held``, the content of a look-up file,
        damaged or not, has about these records."""
        for name, kind in self._maps.items():
            entries = held.get(name)
            for key, value in entries.items() if isinstance(entries, dict) else ():
                if not isinstance(value, kind):
                    continue
                kept = [i for i in self._ids_of(name, key, value) if i in record_ids]
                if kind is list:
                    for record_id in kept:
                        add_to_bucket(index, name, key, record_id)
                elif kept:
                    index[name].setdefault(key, value)

    def filed(self, index: Dict[str, Any]) -> Dict[str, Dict[str, Set[str]]]:
        """The records that the index names: for each ID, the maps that have
        it, and the keys it is under there."""
        found: Dict[str, Dict[str, Set[str]]] = {}
        for name in self._maps:
            for key, value in index[name].items():
                for record_id in self._ids_of(name, key, value):
                    found.setdefault(record_id, {}).setdefault(name, set()).add(key)
        return found

    def drop(self, index: Dict[str, Any], record_ids: Iterable[str]) -> None:
        """Take records out of the index, wherever it has them, and with them
        a key that has nothing left."""
        gone = set(record_ids)
        for name in self._maps:
            for key, value in list(index[name].items()):
                if gone.isdisjoint(self._ids_of(name, key, value)):
                    continue
                kept = ([i for i in value if i not in gone]
                        if isinstance(value, list) else None)
                if kept:
                    index[name][key] = kept
                else:
                    del index[name][key]
        damaged = [i for i in index.pop(DAMAGED, ()) if i not in gone]
        if damaged:
            index[DAMAGED] = damaged

    def drop_entries_without_record(self) -> None:
        """Take out the entries that lead to no record: a delete that stopped
        after the records and before the index leaves such entries. What has a
        record behind it stays, also if that is damaged."""
        with self.update() as index:
            self.drop(index, set(self.filed(index)) - set(self._all_ids()))

    # ----------------------------------------------------------------------
    # The records
    # ----------------------------------------------------------------------

    def _all_ids(self) -> List[str]:
        """The IDs of everything that is stored, in whatever state."""
        try:
            return self._stored_ids()
        except OSError as exc:
            folder = self._path().parent
            if self.is_news(folder):
                # Without the path in ``exc``: that can be a team's folder.
                logger.error("The folder of the %s records cannot be listed (%s). Put its owner "
                             "and its mode right: %s", self._what, exc.strerror, folder)
            raise RecordsUnreadable() from exc

    def _read(self, record_ids: Iterable[str]) -> Iterator[Stored]:
        """What is stored under these IDs, whatever has become of it. The log
        is told of what is damaged. An ID with no file is passed over. So is
        a file that holds no record and has a name that none is ever given
        (a copy made by hand, say): it was never one."""
        for record_id in record_ids:
            try:
                record = read_record(self._file_of(record_id))
            except FileNotFoundError:
                continue
            whole = bool(record) and self._is_record(record_id, record)
            if not whole:
                if self._id and not self._id.fullmatch(record_id):
                    continue
                self._say_damaged(record_id, unreadable=record is None)
            yield Stored(record_id, record or {}, whole, record is None, filed={})

    def get(self, record_id: str) -> Optional[Dict[str, Any]]:
        """
        One record, for whoever asks for this one.

        Returns:
            The record, or None if there is none: it has no file, or a broken
            one, which the log names

        Raises:
            RecordsUnreadable: It has a file, and that is unreadable
        """
        for stored in self._read([record_id]):
            if stored.unreadable:
                raise RecordsUnreadable()
            if stored.whole:
                return stored.record
        return None

    def records(self, record_ids: Optional[Iterable[str]] = None) -> List[Dict[str, Any]]:
        """The records with these IDs, or all of them, for a list. An ID with
        no record behind it is passed over. A damaged record is left out: one
        such file must not take the whole list down."""
        if record_ids is None:
            record_ids = self._all_ids()
        return [stored.record for stored in self._read(record_ids) if stored.whole]

    def is_unreadable(self, record_id: str) -> bool:
        """Whether the record has a file, and that is unreadable."""
        return any(stored.unreadable for stored in self._read([record_id]))

    def stored(self, record_ids: Optional[Iterable[str]] = None) -> List[Stored]:
        """
        Everything that is stored, or what is under these IDs, also what no
        list has: a record that is damaged, or that the index lacks. For
        whoever has to find all there is of somebody's.
        """
        filed = self.filed(self.load())
        if record_ids is None:
            record_ids = self._all_ids()
        return [stored._replace(filed=filed.get(stored.id, {}))
                for stored in self._read(record_ids)]

    def filed_nowhere(self, index: Dict[str, Any]) -> List[str]:
        """The IDs of what is stored and has no entry in the index: a damaged
        record that nothing places, or a whole one that the index lacks."""
        filed = self.filed(index)
        return [record_id for record_id in self._all_ids() if record_id not in filed]

    def unknown(self, index: Dict[str, Any]) -> List[str]:
        """The records of which nobody can tell whose they are: their files
        are unreadable, and the index has them under nothing."""
        if DAMAGED not in index:
            return []
        filed = self.filed(index)
        return [record_id for record_id in index[DAMAGED]
                if record_id not in filed and self.is_unreadable(record_id)]

    def assert_may_say_none(self, index: Dict[str, Any]) -> None:
        """
        For a look-up that found nothing and is about to say so. It may, also
        if one of the records that nothing places could be the one that was
        asked for: see the top of this file.

        Raises:
            RecordsUnreadable: There are more of those than the index has
        """
        unknown = self.unknown(index)
        if unknown and len(unknown) > len(self.filed(index)):
            raise RecordsUnreadable()

    def add(self, record: Dict[str, Any]) -> None:
        """
        Store a new record.

        Its entries go first. Stopped in between, that leaves entries that
        lead nowhere, which count for nothing. The other way round it would
        leave a record that whoever asked for it was told had failed, and
        that would count once the index is made anew.
        """
        with self._lock:
            with self.update() as index:
                self._add_entry(index, record)
            atomic_write_json(self._file_of(record["id"]), record)

    def delete(self, record_ids: Iterable[str]) -> int:
        """
        Delete records, whatever is in them, and then their entries.

        The records go first, since a record is what counts: stopped in
        between, this leaves entries that lead nowhere. It is one step,
        however many there are. The look-up file is written once, and whoever
        makes or changes a record meanwhile waits for that long, with every
        other request behind them. Record by record, they could wait until the
        last one is gone: whoever lets go of the lock and asks for it again
        mostly gets it before those who wait.

        Returns:
            How many records there were
        """
        gone, deleted = set(record_ids), 0
        with self.update() as index:
            for record_id in sorted(gone):
                try:
                    self._file_of(record_id).unlink()
                except FileNotFoundError:
                    continue
                deleted += 1
            self.drop(index, gone)
        return deleted

    # ----------------------------------------------------------------------
    # The log
    # ----------------------------------------------------------------------

    def _say_damaged(self, record_id: str, unreadable: bool) -> None:
        if not self.is_news(self._file_of(record_id)):
            return
        logger.warning(
            "%s record %s is damaged and left out: %s",
            self._what.capitalize(),
            record_id if self._id else "(its ID is made of a name)",
            "its file cannot be opened. Put its owner and its mode right."
            if unreadable else "its file does not hold one.")

    def is_news(self, path: Path) -> bool:
        """Whether the log has yet to be told of this file in the state it is
        in. It is told once, and not by every request that comes across it."""
        state: Tuple[int, ...] = ()
        for place in (path, *path.parents):
            try:
                stat = os.stat(place)
            except FileNotFoundError:
                break
            except OSError:
                continue  # Its folder may not be entered: the state of that one
            state = (stat.st_ino, stat.st_ctime_ns)
            break
        if self._told.get(str(path)) == state:
            return False
        self._told[str(path)] = state
        return True


def add_to_bucket(index: Dict[str, Any], bucket: str, key: str, value: str) -> None:
    """Append ``value`` to the ``index[bucket][key]`` list (deduplicated)."""
    entries = index[bucket].setdefault(key, [])
    if value not in entries:
        entries.append(value)
