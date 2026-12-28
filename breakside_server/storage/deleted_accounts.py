"""
Accounts that were deleted a short while ago.

WHY THIS EXISTS
---------------
A sign-in token is checked by its signature and its expiry, without asking
the sign-in service (``auth/jwt_validation.py``). Deleting an account removes
the identity there, so no new token can be issued, but the token already in
the person's browser stays good until it expires. Left alone, a request made
with it after the deletion would be answered as a signed-in user, and would
quietly write a fresh user record for the account that was just removed.

This is the server's memory of those accounts for as long as such a token can
exist. A verified token whose account is on the list is refused.

WHAT IS KEPT, AND FOR HOW LONG
------------------------------
A salted SHA-256 digest of the account ID and the time the entry stops
counting. Never the ID itself, and nothing else about the account: a list of
the accounts just deleted is exactly what a deletion should not leave behind.
Account IDs are random (UUIDs), so unlike the digests of player IDs in
``tombstones.py`` these cannot be guessed back.

An entry counts for ``RETENTION_SECONDS``, which is longer than the longest
lifetime the sign-in service lets a project give its tokens (one week). After
that every token the account ever had has expired on its own, and the entry
is dropped the next time the list is written.

The list is read with one ``stat`` per request and re-parsed only when the
file has changed. If it cannot be read it is treated as empty, loudly: the
few accounts on it would be let in again until their tokens expire, which is
the lesser failure next to refusing everybody.

WHILE A DELETION RUNS
---------------------
Deleting an account is several steps, and its token is good throughout. Two
more things are kept for that time; see "A deletion that is under way" below.
"""

import hashlib
import json
import logging
import os
import secrets
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from ._config import config
from .file_utils import atomic_write_json, entity_lock

logger = logging.getLogger(__name__)

FILE_NAME = "deleted-accounts.json"

# Eight days: a token lives for a week at most, plus a margin for clocks.
RETENTION_SECONDS = 8 * 24 * 60 * 60

_SCHEMA_VERSION = 1
_LOCK_KEY = "deleted-accounts"

_NO_LIST: Dict[str, Any] = {"salt": "", "accounts": {}}

# (stat key of the file, parsed list). See _load.
_cache: Optional[Tuple[tuple, Dict[str, Any]]] = None


def list_path() -> Path:
    """Where the list is kept. Read from the configuration at call time, so a
    test's data directory is honoured without patching this module."""
    return Path(config.DATA_DIR) / FILE_NAME


def forget_cache() -> None:
    """Drop what this process remembers, as a restart would."""
    global _cache
    _cache = None
    with _held_lock:
        _held.clear()


def _stat_key(path: Path) -> Optional[tuple]:
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return (str(path), stat.st_mtime_ns, stat.st_size)


def _parse(path: Path) -> Optional[dict]:
    """The list as stored, or None when it is not a list this code wrote."""
    try:
        with open(path, "r") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if not isinstance(data.get("salt"), str) or not isinstance(data.get("accounts"), dict):
        return None
    return data


def _load() -> dict:
    """The current list, for reading. Shared between callers: never change it."""
    global _cache
    path = list_path()
    key = _stat_key(path)
    if key is None:
        return _NO_LIST
    cached = _cache
    if cached is not None and cached[0] == key:
        return cached[1]

    data = _parse(path)
    if data is None:
        # Once per state of the file, not once per request.
        logger.error(
            "DELETED-ACCOUNTS LIST UNREADABLE at %s. A token of an account "
            "deleted in the last days is accepted again until this is fixed "
            "or the token expires.", path,
        )
        data = _NO_LIST
    _cache = (key, data)
    return data


def _digest(salt: str, user_id: str) -> str:
    return hashlib.sha256(f"{salt}:account:{user_id}".encode("utf-8")).hexdigest()


def is_deleted(user_id: Any) -> bool:
    """Whether this account was deleted and a token of it may still be about."""
    if not isinstance(user_id, str) or not user_id:
        return False
    if user_id in _held:
        return True
    data = _load()
    accounts = data["accounts"]
    if not accounts:
        return False
    until = accounts.get(_digest(data["salt"], user_id))
    return isinstance(until, (int, float)) and until > time.time()


def remember(user_id: str) -> None:
    """Put a deleted account on the list. Entries past their time are dropped
    in the same write."""
    global _cache
    if not isinstance(user_id, str) or not user_id:
        return
    now = time.time()
    with entity_lock(_LOCK_KEY):
        path = list_path()
        data = _parse(path) if path.exists() else None
        if data is None:
            if path.exists():
                # Not ours to overwrite blindly: keep what is there under a
                # name that says so, and start again.
                aside = path.with_name(f"{path.name}.unreadable-{int(now)}")
                os.replace(path, aside)
                logger.error(
                    "DELETED-ACCOUNTS LIST UNREADABLE: kept as %s and a new "
                    "list started.", aside,
                )
            data = {"salt": secrets.token_hex(16), "accounts": {}}
        accounts = {
            digest: until for digest, until in data["accounts"].items()
            if isinstance(until, (int, float)) and until > now
        }
        accounts[_digest(data["salt"], user_id)] = int(now) + RETENTION_SECONDS
        atomic_write_json(path, {
            "version": _SCHEMA_VERSION,
            "salt": data["salt"],
            "accounts": accounts,
        })
        _cache = None


# ==========================================================================
# A deletion that is under way
# ==========================================================================
#
# In this process: that the account is being deleted. ``is_deleted`` answers
# yes for it meanwhile, so a request made with its token can neither read
# what is on its way out nor store something new behind the deletion. When
# the deletion stops without finishing the account is let in again, and the
# person can send the request again.
#
# On disk: the account's ID and when its deletion began, from just before
# the first step that cannot be taken back until the deletion has finished.
# It is the one place the ID is written down, and it normally lasts seconds.
# A deletion that failed leaves it there until a retry or an operator
# finishes the job, and so does one the process did not live to finish: the
# next start reports those (``main.py``), because nothing else would.

UNFINISHED_FILE_NAME = "account-deletions-unfinished.json"
_UNFINISHED_LOCK_KEY = "account-deletions-unfinished"

# Account ID -> how many deletions of it hold it.
_held: Dict[str, int] = {}
_held_lock = threading.Lock()


def hold(user_id: str) -> None:
    """Refuse the account's token in this process until ``release``."""
    with _held_lock:
        _held[user_id] = _held.get(user_id, 0) + 1


def release(user_id: str) -> None:
    """Undo one ``hold``. After a deletion that finished the account is on
    the list above by now, and stays refused."""
    with _held_lock:
        left = _held.get(user_id, 0) - 1
        if left > 0:
            _held[user_id] = left
        else:
            _held.pop(user_id, None)


def unfinished_path() -> Path:
    return Path(config.DATA_DIR) / UNFINISHED_FILE_NAME


def unfinished() -> Dict[str, str]:
    """The deletions that began and are not recorded as finished: account ID
    to the time each began. Empty if the file is missing or unreadable."""
    try:
        with open(unfinished_path(), "r") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {account: since for account, since in data.items()
            if isinstance(account, str) and isinstance(since, str)}


def note_started(user_id: str) -> None:
    """Write down that a deletion of this account has begun. A later start
    of the same deletion keeps the first time."""
    with entity_lock(_UNFINISHED_LOCK_KEY):
        started = unfinished()
        if user_id in started:
            return
        started[user_id] = datetime.now().isoformat(timespec="seconds")
        atomic_write_json(unfinished_path(), started)


def note_finished(user_id: str) -> None:
    """Take the account off that record: its deletion finished, or stopped
    before anything was deleted. The file goes with its last entry."""
    with entity_lock(_UNFINISHED_LOCK_KEY):
        path = unfinished_path()
        if not path.exists():
            return
        started = unfinished()
        if user_id not in started:
            return
        del started[user_id]
        if started:
            atomic_write_json(path, started)
        else:
            path.unlink(missing_ok=True)

