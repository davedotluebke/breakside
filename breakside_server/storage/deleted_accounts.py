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
"""

import hashlib
import json
import logging
import os
import secrets
import time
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
    """Drop the parsed copy, as a restart would."""
    global _cache
    _cache = None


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
