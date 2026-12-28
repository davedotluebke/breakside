"""
Public signing keys of the Supabase project (its JSON Web Key Set).

Supabase Auth can sign access tokens with an asymmetric key: ES256 by default,
RS256 if the project chose it. The public halves are published at
``<SUPABASE_URL>/auth/v1/.well-known/jwks.json``. This module fetches that
document, keeps the keys in memory, and hands ``jwt_validation`` the one a
token names in its ``kid`` header.

What it guarantees (ARCHITECTURE.md § Token verification has the reasoning):

- **A key verifies with one algorithm only**, the one its type implies
  (P-256 gives ES256, RSA gives RS256). A token never chooses how it is
  checked, and nothing in the published set can serve as an HMAC secret.
- **The set is kept current whether or not anyone is signed in.** While the
  app runs, a task of its own (``start``) fetches the set at startup and again
  every ``REFRESH_AFTER_SECONDS``. A key that the project revokes therefore
  stops being trusted within that time plus Supabase's own cache, on a server
  nobody is using as well as on a busy one.
- **Fetching is rate limited.** A token naming a key that is not in memory
  causes at most one fetch per ``MIN_SECONDS_BETWEEN_FETCHES``, shared by every
  request waiting on it, so junk tokens cannot make the server hammer Supabase.
  A fetch that failed is retried sooner (``FIRST_RETRY_SECONDS``, doubling up
  to the same limit), so one network blip does not cost a minute of sign-ins.
- **A failed fetch never discards keys.** The last set fetched successfully
  stays in use until a newer one arrives, so an outage of the discovery
  endpoint signs nobody out. The price: while that endpoint cannot be reached,
  a revoked key stays trusted.
- **A restart during such an outage signs nobody out either.** Memory is
  empty after a restart, so every set that loads is also written to a small
  file in the data directory (``SAVED_FILE_NAME``). It is read in one case
  only: no set has loaded since the start and a fetch has just failed. A copy
  older than ``SAVED_COPY_MAX_AGE_SECONDS``, or one saved for another key
  address, is not used, and the first fetch that works replaces what came
  from it. If no fetch works, the keys from the copy are dropped when the
  copy reaches that age, counted from when it was saved. A write that fails
  removes the earlier copy: none at all is safe, one that has fallen behind
  is not. To drop every key at once while the endpoint is down, delete that
  file and restart.
- **"Cannot tell" is not "invalid".** A token naming an unknown key while the
  set could not be fetched raises ``KeySetUnavailable`` (the caller answers
  503), not ``UnknownSigningKey`` (401): the client should retry, not conclude
  that its session is dead.
- **The fetch is bounded** in time (``FETCH_DEADLINE_SECONDS`` as a whole) and
  in size (``MAX_DOCUMENT_BYTES``, counted while reading, compressed or not).
- **One HTTP client serves every fetch.** Building one sets up TLS, on the
  event loop; it is built once and keeps no connection open in between.
"""

import asyncio
import json
import logging
import math
import os
import time
import zlib
from pathlib import Path
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Set, Tuple
from urllib.parse import urlsplit

import jwt

try:  # Both import modes — see routers/_shared.py.
    import config
except ImportError:  # pragma: no cover - exercised by the package import mode
    from breakside_server import config

logger = logging.getLogger(__name__)

JWKS_PATH = "/auth/v1/.well-known/jwks.json"

# Supabase's edge caches the document for ten minutes, so asking more often
# than that returns the same answer.
REFRESH_AFTER_SECONDS = 600
MIN_SECONDS_BETWEEN_FETCHES = 60     # after a fetch that worked
FIRST_RETRY_SECONDS = 5              # after one that failed; doubles per failure, up to the line above
FETCH_TIMEOUT_SECONDS = 5.0          # each network operation
FETCH_DEADLINE_SECONDS = 10.0        # the fetch as a whole
MAX_DOCUMENT_BYTES = 64 * 1024
MAX_KEYS = 16                        # usable keys kept from one document
MIN_RSA_KEY_BITS = 2048

# The copy of the key set on disk (module docstring, "A restart during such
# an outage").
SAVED_FILE_NAME = "signing-keys.json"
SAVED_COPY_MAX_AGE_SECONDS = 24 * 60 * 60    # an older copy is not used, and its keys are dropped at this age
SAVED_COPY_RESTAMP_SECONDS = 60 * 60         # an unchanged set is written again this often, for its date
SAVED_COPY_CLOCK_SLACK_SECONDS = 300         # a copy dated further ahead of the clock than this is not used
_SAVED_COPY_VERSION = 1

# Log thinning. An endpoint that stays down is retried once a minute; its
# first failures are each logged, after that every thirtieth. One odd document
# may hold many entries; the first few that are ignored are each logged.
FAILURES_LOGGED_ONE_BY_ONE = 5
THEN_EVERY_NTH_FAILURE = 30
IGNORED_ENTRIES_LOGGED_ONE_BY_ONE = 5

_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


class SigningKey(NamedTuple):
    key: Any         # a cryptography public-key object
    algorithm: str   # the only algorithm this key may verify


class UnknownSigningKey(Exception):
    """The key set is current and has no key with the id the token names."""


class KeySetUnavailable(Exception):
    """The key the token names is not in memory and the set could not be fetched."""


_keys: Dict[str, SigningKey] = {}
_loaded_at: Optional[float] = None        # monotonic clock, last successful fetch
_next_fetch_at: Optional[float] = None    # monotonic clock; no fetch starts before this
_failures_in_a_row = 0                    # fetches that failed since the last one that worked
_lock: Optional[asyncio.Lock] = None
_lock_loop: Optional[asyncio.AbstractEventLoop] = None
_background: Optional["asyncio.Task[bool]"] = None
_background_loop: Optional[asyncio.AbstractEventLoop] = None
_keeper: Optional["asyncio.Task[None]"] = None
_keeper_loop: Optional[asyncio.AbstractEventLoop] = None
_rejected_url: Optional[str] = None
_client: Any = None                       # the HTTP client every fetch uses
_client_loop: Optional[asyncio.AbstractEventLoop] = None
_client_transport: Any = None
_closing: "Set[asyncio.Task[None]]" = set()   # clients being closed after a broken fetch
_copy_tried = False                       # the copy on disk has been looked at since the start
_from_copy = False                        # the keys in memory came from it; no fetch has worked yet
_copy_until: Optional[float] = None       # wall clock: keys that came from the copy are dropped then
_written: Optional[Tuple[str, List[Dict[str, Any]], float]] = None   # what the copy holds: address, keys, date
_write_failed = False                     # the last attempt to write the copy failed

# Called, without arguments, after every fetch that worked. ``jwt_validation``
# hangs its "can anything verify a token at all?" check here; this module
# knows nothing about the shared secret. Wiring, not state: ``reset`` keeps it.
on_load: Optional[Callable[[], None]] = None


def _now() -> float:
    """Monotonic seconds. A seam: tests move this clock, not the real one."""
    return time.monotonic()


async def _sleep(seconds: float) -> None:
    """A seam: tests replace it so that the keeper does not really wait."""
    await asyncio.sleep(seconds)


def _wall_clock() -> float:
    """Seconds since the epoch. A seam, like ``_now``. The copy on disk is
    dated with this clock: its date has to mean something after a restart,
    which a monotonic clock's does not."""
    return time.time()


def _saved_file() -> Optional[Path]:
    """Where the copy of the key set is kept: the data directory, beside the
    other small files the server keeps there. A seam: None means no copy at
    all, which is how the test suite runs unless a test names a file."""
    return Path(config.DATA_DIR) / SAVED_FILE_NAME


def supabase_url() -> str:
    """``SUPABASE_URL`` without a trailing slash.

    The environment wins over the import-time constant so a test or a runtime
    change is seen, the same rule ``jwt_validation.get_jwt_secret`` follows.
    """
    return (os.getenv("SUPABASE_URL") or getattr(config, "SUPABASE_URL", "") or "").strip().rstrip("/")


def jwks_url() -> Optional[str]:
    """Where the key set is published, or None when no usable URL is configured.

    The keys fetched here decide who is signed in, so the address must be
    ``https://``. Plain ``http://`` is accepted for a Supabase stack on the
    same machine only.
    """
    global _rejected_url
    base = supabase_url()
    if not base:
        return None
    try:
        parts = urlsplit(base)
        scheme, host = parts.scheme, (parts.hostname or "").lower()
    except ValueError:  # e.g. an unclosed "[" in the host
        scheme, host = "", ""
    secure = scheme == "https" and bool(host)
    local = scheme == "http" and host in _LOOPBACK_HOSTS
    if not (secure or local):
        if _rejected_url != base:
            _rejected_url = base
            logger.error(
                "SUPABASE_URL must be an https:// address (http:// only for "
                "localhost); public signing keys will not be fetched from it."
            )
        return None
    return base + JWKS_PATH


def configured() -> bool:
    """Whether this server can verify tokens signed with a public key at all."""
    return jwks_url() is not None


def _algorithm_for(jwk: Dict[str, Any]) -> Optional[str]:
    """The single algorithm a published key may verify, or None to ignore it."""
    if "d" in jwk or "k" in jwk:
        return None  # private or symmetric material has no place in a published set
    if jwk.get("use") not in (None, "sig"):
        return None
    key_ops = jwk.get("key_ops")
    if key_ops is not None and not (isinstance(key_ops, list) and "verify" in key_ops):
        return None
    kty = jwk.get("kty")
    if kty == "EC" and jwk.get("crv") == "P-256":
        algorithm = "ES256"
    elif kty == "RSA":
        algorithm = "RS256"
    else:
        return None
    if jwk.get("alg") not in (None, algorithm):
        return None
    return algorithm


def printable(kid: str) -> str:
    """A key id as it may appear in a log line: one line, bounded."""
    return "".join(ch if ch.isprintable() else "?" for ch in kid)[:64]


def parse_key_set(document: Any) -> Dict[str, SigningKey]:
    """Turn a JWKS document into ``{kid: SigningKey}``.

    Anything that is not a public ES256 or RS256 verification key (or is an
    RSA key under ``MIN_RSA_KEY_BITS``) is skipped with a log line, so one odd
    entry cannot take the good keys down with it. The first ``MAX_KEYS``
    usable keys are kept, wherever in the document they stand: entries that
    are skipped do not count against that limit.

    Raises:
        ValueError: if the document is not a key set at all.
    """
    if not isinstance(document, dict) or not isinstance(document.get("keys"), list):
        raise ValueError("not a JSON Web Key Set")

    keys: Dict[str, SigningKey] = {}
    ignored = 0
    left_out = 0

    def ignore(kid: str, why: str) -> None:
        nonlocal ignored
        ignored += 1
        if ignored <= IGNORED_ENTRIES_LOGGED_ONE_BY_ONE:
            logger.warning("Ignoring published key %s: %s", printable(kid), why)

    for jwk in document["keys"]:
        if not isinstance(jwk, dict):
            continue
        kid = jwk.get("kid")
        if not isinstance(kid, str) or not kid or kid in keys:
            continue
        algorithm = _algorithm_for(jwk)
        if algorithm is None:
            ignore(kid, "not an ES256 or RS256 verification key")
            continue
        if len(keys) >= MAX_KEYS:
            left_out += 1
            continue
        try:
            public_key = jwt.PyJWK(jwk, algorithm=algorithm).key
        except Exception as exc:
            ignore(kid, f"it could not be loaded ({type(exc).__name__})")
            continue
        if algorithm == "RS256" and getattr(public_key, "key_size", 0) < MIN_RSA_KEY_BITS:
            ignore(kid, f"an RSA key under {MIN_RSA_KEY_BITS} bits")
            continue
        keys[kid] = SigningKey(public_key, algorithm)

    if ignored > IGNORED_ENTRIES_LOGGED_ONE_BY_ONE:
        logger.warning(
            "%d more entries of the published key set were ignored the same way",
            ignored - IGNORED_ENTRIES_LOGGED_ONE_BY_ONE,
        )
    if left_out:
        logger.warning(
            "The published key set holds more than %d usable keys; the %d after "
            "those were left out", MAX_KEYS, left_out,
        )
    return keys


# A seam. None is the real network. Tests put a transport here that answers
# in its place, and the suite's conftest one that refuses every request, so
# no test reaches a real Supabase project.
_transport: Any = None


def _http_client():
    """A new HTTP client: no redirects, every operation timed, and no
    connection kept once its answer has been read. Ten minutes pass between
    two fetches, and a connection kept that long is one the other end has
    closed; what is worth keeping is the client's TLS setup."""
    import httpx

    return httpx.AsyncClient(
        timeout=FETCH_TIMEOUT_SECONDS,
        follow_redirects=False,
        transport=_transport,
        # A stand-in transport answers everything itself; a proxy named in
        # the environment must not route around it.
        trust_env=_transport is None,
        limits=httpx.Limits(max_keepalive_connections=0),
    )


def _shared_client():
    """The one client that every fetch on this event loop uses.

    Building a client costs several milliseconds of the event loop (it reads
    the certificate store), so it is built once and not per fetch. One per
    event loop, like the lock: production has a single loop, the test client
    a new one per request, and a client must not cross from one to the next.
    """
    global _client, _client_loop, _client_transport
    loop = asyncio.get_running_loop()
    stale = (
        _client is None
        or _client_loop is not loop
        or _client_transport is not _transport
        or _client.is_closed
    )
    if stale:
        _client, _client_loop, _client_transport = _http_client(), loop, _transport
    return _client


def _forget_client() -> None:
    """Stop using the shared client, and close it if this is its event loop.
    The next fetch builds another."""
    global _client, _client_loop, _client_transport
    client, loop = _client, _client_loop
    _client = _client_loop = _client_transport = None
    if client is None or client.is_closed:
        return
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        return
    if running is not loop:
        return
    closing = running.create_task(_close(client))
    _closing.add(closing)
    closing.add_done_callback(_closing.discard)


async def _close(client: Any) -> None:
    try:
        await client.aclose()
    except Exception as exc:  # closing is housekeeping; it must not surface
        logger.debug("Closing the key fetch client hit %s", type(exc).__name__)


def _decoded(raw: bytes, content_encoding: str) -> bytes:
    """The document as sent, or inflated under the same size limit.

    The request asks for no compression. A server that compresses anyway is
    still read, but never past ``MAX_DOCUMENT_BYTES`` of output, so a small
    compressed body cannot unfold into a large one in memory.
    """
    encoding = content_encoding.strip().lower()
    if encoding in ("", "identity"):
        return raw
    if encoding in ("gzip", "x-gzip", "deflate"):
        inflater = zlib.decompressobj(wbits=zlib.MAX_WBITS | 32)  # gzip or zlib header
        data = inflater.decompress(raw, MAX_DOCUMENT_BYTES + 1)
        if len(data) > MAX_DOCUMENT_BYTES:
            raise ValueError("document too large")
        return data
    raise ValueError("unsupported content encoding")


async def _fetch() -> Dict[str, SigningKey]:
    """One GET of the discovery document. Raises on anything but a well-formed
    200 of at most ``MAX_DOCUMENT_BYTES``; the body is counted while it
    arrives, so an endless or oversized one is dropped, not collected."""
    url = jwks_url()
    if url is None:
        raise ValueError("no usable SUPABASE_URL")

    headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
    client = _shared_client()
    try:
        # One client, not one session: whatever an earlier answer set as a
        # cookie is not sent back.
        client.cookies.clear()
        async with client.stream("GET", url, headers=headers) as response:
            if response.status_code != 200:
                raise ValueError(f"HTTP {response.status_code}")
            declared = response.headers.get("content-length", "")
            if declared.isdigit() and int(declared) > MAX_DOCUMENT_BYTES:
                raise ValueError("document too large")
            raw = bytearray()
            async for chunk in response.aiter_raw():
                raw += chunk
                if len(raw) > MAX_DOCUMENT_BYTES:
                    raise ValueError("document too large")
            content_encoding = response.headers.get("content-encoding", "")
    except ValueError:
        raise  # an answer this server does not accept; the client is fine
    except BaseException:
        # The connection failed, timed out, or the fetch was cancelled part
        # way. Whatever state that left the client in, the next fetch does
        # not inherit it.
        if client is _client:
            _forget_client()
        raise
    return parse_key_set(json.loads(_decoded(bytes(raw), content_encoding)))


def _public_jwk(kid: str, key: SigningKey) -> Dict[str, Any]:
    """A key as the copy on disk holds it. Rebuilt from the public key that
    was loaded, so nothing of the published entry is passed through."""
    if key.algorithm == "ES256":
        jwk = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(key.key))
        fields = ("kty", "crv", "x", "y")
    else:
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.key))
        fields = ("kty", "n", "e")
    return {"kid": kid, "alg": key.algorithm, **{name: jwk[name] for name in fields}}


def _write_json(path: Path, document: Dict[str, Any]) -> None:
    # Imported here: the storage package imports this one's sibling modules.
    try:
        from storage.file_utils import atomic_write_json
    except ImportError:  # pragma: no cover - exercised by the package import mode
        from breakside_server.storage.file_utils import atomic_write_json
    atomic_write_json(path, document)


def _remove_file(path: Path) -> None:
    path.unlink(missing_ok=True)


def _save_copy() -> None:
    """Write the set in memory to the copy on disk: when it differs from what
    the copy holds, and otherwise once in ``SAVED_COPY_RESTAMP_SECONDS`` so
    that its date stays recent. Never raises.

    When the write fails, the earlier copy is removed: no copy is the safe
    state (a restart that meets an outage starts without keys), and a copy
    that has fallen behind is not (it would vouch for a key the project may
    have withdrawn since)."""
    global _written, _write_failed
    path, source = _saved_file(), jwks_url()
    if path is None or source is None:
        return
    try:
        entries = [_public_jwk(kid, key) for kid, key in _keys.items()]
        now = _wall_clock()
        if (
            _written is not None
            and _written[0] == source
            and _written[1] == entries
            and 0 <= now - _written[2] < SAVED_COPY_RESTAMP_SECONDS
        ):
            return
        _write_json(path, {
            "version": _SAVED_COPY_VERSION,
            "source": source,
            "savedAt": now,
            "keys": entries,
        })
        _written, _write_failed = (source, entries, now), False
    except Exception as exc:
        _written = None
        removed = True
        try:
            _remove_file(path)
        except Exception:
            removed = False
        if _write_failed:  # said once already, not every ten minutes
            return
        _write_failed = True
        if removed:
            logger.warning(
                "The copy of the signing keys could not be written to the data directory "
                "(%s), and the earlier copy was removed so that it cannot fall behind. "
                "Sign-ins are not affected; a restart while the key address gives no key "
                "set would start without keys.", type(exc).__name__,
            )
        else:
            logger.error(
                "The copy of the signing keys could not be written to the data directory "
                "(%s) and the earlier copy could not be removed either. A restart while the "
                "key address gives no key set would trust that earlier copy, whatever the "
                "project has published since. Remove %s from the data directory by hand.",
                type(exc).__name__, path.name,
            )


def _read_copy(path: Path, source: str) -> Tuple[Dict[str, SigningKey], float]:
    """The keys of the copy and its age in seconds. Raises ValueError, with
    the reason, for a copy that must not be used."""
    if path.stat().st_size > MAX_DOCUMENT_BYTES:
        raise ValueError("the file is too large")
    try:
        document = json.loads(path.read_bytes())
    except ValueError:
        raise ValueError("the file is not JSON") from None
    if not isinstance(document, dict) or document.get("version") != _SAVED_COPY_VERSION:
        raise ValueError("the file is not a saved key set")
    if document.get("source") != source:
        raise ValueError("it was saved for another key address")
    saved_at = document.get("savedAt")
    if isinstance(saved_at, bool) or not isinstance(saved_at, (int, float)) or not math.isfinite(saved_at):
        raise ValueError("it has no date")
    age = _wall_clock() - saved_at
    if age > SAVED_COPY_MAX_AGE_SECONDS:
        raise ValueError(f"it is {int(age // 3600)} hours old")
    if age < -SAVED_COPY_CLOCK_SLACK_SECONDS:
        raise ValueError("it is dated ahead of the clock")
    # The same reader as for the published document: only public ES256 and
    # RS256 verification keys come out of it.
    return parse_key_set({"keys": document.get("keys")}), max(age, 0.0)


def _restore_copy() -> None:
    """Put the keys of the copy on disk in memory.

    Called at most once per start, and only when no set has loaded and a
    fetch has just failed: with the key address answering, the copy is never
    read. ``_loaded_at`` stays unset, so the server goes on asking as if it
    had no keys, a key the copy does not hold is "cannot tell" (503) and not
    "unknown" (401), and the first fetch that works replaces these keys.
    If none works, they are dropped once the copy is
    ``SAVED_COPY_MAX_AGE_SECONDS`` old (``_drop_copy_keys_when_due``).
    """
    global _keys, _copy_tried, _from_copy, _copy_until
    _copy_tried = True
    path, source = _saved_file(), jwks_url()
    if path is None or source is None:
        return
    try:
        if not path.is_file():
            return
        keys, age = _read_copy(path, source)
    except Exception as exc:
        reason = str(exc) if isinstance(exc, ValueError) and str(exc) else type(exc).__name__
        logger.warning("The saved copy of the signing keys is not used: %s.", reason)
        return
    if not keys:
        return
    _keys, _from_copy = keys, True
    _copy_until = _wall_clock() - age + SAVED_COPY_MAX_AGE_SECONDS
    # An error, not a warning: sign-ins work, but on borrowed time, and a
    # restart that left the server like this is one somebody should look at.
    logger.error(
        "No key set has loaded since the start: the key address gives none. Using the "
        "signing keys saved %d min ago until it does, for %d more min at most: %s",
        int(age // 60), int((SAVED_COPY_MAX_AGE_SECONDS - age) // 60), describe(),
    )


def _drop_copy_keys_when_due() -> None:
    """Stop using keys that came from the copy once the copy is a day old.

    The copy is trusted for ``SAVED_COPY_MAX_AGE_SECONDS`` from the moment it
    was saved, not from the restart that read it. Without this a server whose
    fetches never work again would go on trusting the copy for as long as it
    runs, and nothing but log lines would say so.
    """
    global _keys, _from_copy, _copy_until
    if not _from_copy or _copy_until is None or _wall_clock() < _copy_until:
        return
    _keys, _from_copy, _copy_until = {}, False, None
    logger.error(
        "The signing keys taken from the saved copy are no longer used: the copy is %d "
        "hours old and no key set has loaded since the start. Tokens signed with a public "
        "key are answered 503 until the key address gives one.",
        SAVED_COPY_MAX_AGE_SECONDS // 3600,
    )


def _refresh_lock() -> asyncio.Lock:
    """One lock per event loop.

    Production has a single loop. The test client starts a new one per
    request, and an ``asyncio.Lock`` must not be shared across loops.
    """
    global _lock, _lock_loop
    loop = asyncio.get_running_loop()
    if _lock is None or _lock_loop is not loop:
        _lock, _lock_loop = asyncio.Lock(), loop
    return _lock


def _retry_delay() -> float:
    """How long to leave the endpoint alone after the fetches that just failed."""
    doublings = min(max(_failures_in_a_row - 1, 0), 8)
    return min(MIN_SECONDS_BETWEEN_FETCHES, FIRST_RETRY_SECONDS * 2 ** doublings)


async def refresh() -> bool:
    """Fetch the key set, unless it is too soon after the last fetch:
    ``MIN_SECONDS_BETWEEN_FETCHES`` after one that worked, less after one that
    failed (``_retry_delay``).

    Returns True when this call fetched a set. A caller that wants a
    particular key looks in memory afterwards either way: another request may
    have fetched while this one waited for the lock.
    """
    global _keys, _loaded_at, _next_fetch_at, _failures_in_a_row, _from_copy, _copy_until
    if not configured():
        return False
    _drop_copy_keys_when_due()

    async with _refresh_lock():
        now = _now()
        if _next_fetch_at is not None and now < _next_fetch_at:
            return False

        previous = _next_fetch_at
        _next_fetch_at = now + MIN_SECONDS_BETWEEN_FETCHES
        try:
            keys = await asyncio.wait_for(_fetch(), FETCH_DEADLINE_SECONDS)
        except asyncio.CancelledError:
            # The request that was fetching went away. For the rate limit this
            # attempt did not happen, so the next one waiting may fetch.
            _next_fetch_at = previous
            raise
        except Exception as exc:
            _failures_in_a_row += 1
            delay = _retry_delay()
            finished = _now()
            _next_fetch_at = finished + delay
            if (_failures_in_a_row <= FAILURES_LOGGED_ONE_BY_ONE
                    or _failures_in_a_row % THEN_EVERY_NTH_FAILURE == 0):
                reason = type(exc).__name__ + (f": {exc}" if str(exc) else "")
                if _loaded_at is not None:
                    age = f"loaded {int(finished - _loaded_at)}s ago"
                else:
                    age = "from the copy on disk" if _from_copy else "never loaded"
                logger.warning(
                    "Could not fetch the Supabase signing keys (%s). Keys in memory: %d (%s). "
                    "Next attempt in %ds at the earliest. Failed attempts in a row: %d.",
                    reason, len(_keys), age, delay, _failures_in_a_row,
                )
            if _loaded_at is None and not _keys and not _copy_tried:
                _restore_copy()
            return False

        failures, _failures_in_a_row = _failures_in_a_row, 0
        first_load = _loaded_at is None
        gone = [kid for kid in _keys if kid not in keys]
        new = [kid for kid in keys if kid not in _keys]
        _keys, _loaded_at = keys, _now()
        _next_fetch_at = _loaded_at + MIN_SECONDS_BETWEEN_FETCHES
        _from_copy, _copy_until = False, None
        _save_copy()

        no_longer = ", ".join(printable(kid) for kid in gone)
        if gone and not keys:
            logger.warning(
                "The Supabase project no longer publishes any signing key (it published: %s). "
                "Tokens signed with a public key are refused from now on.", no_longer,
            )
        elif first_load or gone or new or failures:
            again = ""
            if failures:
                again = f" again after {failures} failed attempt{'' if failures == 1 else 's'}"
            logger.info(
                "Supabase signing keys loaded%s: %s%s",
                again, describe(), f". No longer published: {no_longer}" if gone else "",
            )
        if on_load is not None:
            try:
                on_load()
            except Exception as exc:  # a check hung on the load must not undo it
                logger.warning("The check that runs after a key load failed (%s)", type(exc).__name__)
        return True


async def find(kid: str) -> SigningKey:
    """The published key with this id.

    Raises:
        UnknownSigningKey: the set was fetched and has no such key.
        KeySetUnavailable: the key is not in memory and the set could not be
            fetched, so the token can be neither accepted nor called invalid.
    """
    _drop_copy_keys_when_due()
    key = _keys.get(kid)
    if key is not None:
        return key

    # Not in memory: the set here may be older than the key. One fetch, shared
    # by everyone who is waiting for the same answer.
    await refresh()
    key = _keys.get(kid)
    if key is not None:
        return key
    if _loaded_at is not None and _failures_in_a_row == 0:
        # The set in memory is the answer of the latest fetch, and that fetch
        # is at most MIN_SECONDS_BETWEEN_FETCHES old or was just made.
        raise UnknownSigningKey(kid)
    raise KeySetUnavailable(kid)


def loaded_without_keys() -> bool:
    """True when the endpoint's latest answer held no usable key at all."""
    return _loaded_at is not None and not _keys


def retry_after_seconds() -> int:
    """Whole seconds until the next fetch may start: what a caller that just
    got ``KeySetUnavailable`` should wait before it tries again."""
    if _next_fetch_at is None:
        return 1
    wait = math.ceil(_next_fetch_at - _now())
    return int(min(MIN_SECONDS_BETWEEN_FETCHES, max(1, wait)))


def refresh_in_background_if_stale() -> None:
    """Start a refresh, without waiting for it, when the set in memory is older
    than ``REFRESH_AFTER_SECONDS`` or was never loaded.

    ``jwt_validation`` calls this after every token it accepts, whichever kind
    the token is. With the keeper running (``start``) the set is normally
    fresh and this does nothing; it is the second line, for a process whose
    keeper is not running.
    """
    global _background, _background_loop
    now = _now()
    if _loaded_at is not None and now - _loaded_at < REFRESH_AFTER_SECONDS:
        return
    if _next_fetch_at is not None and now < _next_fetch_at:
        return
    if not configured():
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if _background is not None and _background_loop is loop and not _background.done():
        return
    _background = loop.create_task(refresh())
    _background_loop = loop


def _refresh_due_in() -> float:
    """Seconds until the keeper should fetch again; zero or less means now."""
    now = _now()
    if _loaded_at is None or _failures_in_a_row:
        # Never loaded, or the last attempt failed: as soon as the rate limit allows.
        return 0.0 if _next_fetch_at is None else _next_fetch_at - now
    return _loaded_at + REFRESH_AFTER_SECONDS - now


async def _keep_current() -> None:
    """Fetch the key set now, and again whenever it is ``REFRESH_AFTER_SECONDS``
    old, for as long as the app runs.

    This is what makes the server's view of the keys independent of traffic: a
    key created at Supabase becomes known, and a revoked one stops being
    trusted, on an idle server as well. A fetch that fails is retried on the
    schedule of ``_retry_delay``.
    """
    while True:
        delay = float(MIN_SECONDS_BETWEEN_FETCHES)
        try:
            if configured():
                if _refresh_due_in() <= 0:
                    await refresh()
                delay = _refresh_due_in()
        except Exception as exc:  # the keeper outlives anything unexpected
            logger.warning(
                "Keeping the Supabase signing keys current hit %s; it carries on",
                type(exc).__name__,
            )
        # Never spin, never sleep past one refresh interval.
        await _sleep(min(max(delay, 1.0), float(REFRESH_AFTER_SECONDS)))


def start() -> None:
    """Begin keeping the key set current (app startup). Returns at once: the
    first fetch happens in the background, so an unreachable Supabase does
    not hold up the start. Does nothing without a usable ``SUPABASE_URL``."""
    global _keeper, _keeper_loop
    if not configured():
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if _keeper is not None and _keeper_loop is loop and not _keeper.done():
        return
    _keeper = loop.create_task(_keep_current())
    _keeper_loop = loop


def _cancel(task: "Optional[asyncio.Task[Any]]") -> None:
    if task is not None and not task.done():
        try:
            task.cancel()
        except RuntimeError:  # its event loop is already closed
            pass


def stop() -> None:
    """Cancel the keeper and a background refresh, if they are running."""
    global _background, _background_loop, _keeper, _keeper_loop
    _cancel(_keeper)
    _cancel(_background)
    _background = _background_loop = None
    _keeper = _keeper_loop = None


async def shutdown() -> None:
    """``stop``, then wait until the cancelled tasks have ended and the HTTP
    client is closed (app shutdown)."""
    global _client, _client_loop, _client_transport
    loop = asyncio.get_running_loop()
    mine = [
        task
        for task, task_loop in ((_keeper, _keeper_loop), (_background, _background_loop))
        if task is not None and task_loop is loop and not task.done()
    ]
    stop()
    if mine:
        await asyncio.gather(*mine, return_exceptions=True)
    closing = [task for task in _closing if task.get_loop() is loop]
    if closing:
        await asyncio.gather(*closing, return_exceptions=True)
    client, client_loop = _client, _client_loop
    _client = _client_loop = _client_transport = None
    if client is not None and client_loop is loop:
        await _close(client)


def describe() -> str:
    """The keys in memory, for a log line. Key ids are public."""
    if not _keys:
        return "no public keys published (the project signs with a shared secret only)"
    return ", ".join(f"{printable(kid)} ({key.algorithm})" for kid, key in _keys.items())


def reset() -> None:
    """Forget everything. For tests; nothing in the server calls it."""
    global _keys, _loaded_at, _next_fetch_at, _failures_in_a_row
    global _lock, _lock_loop, _rejected_url
    global _client, _client_loop, _client_transport
    global _copy_tried, _from_copy, _copy_until, _written, _write_failed
    stop()
    _keys = {}
    _loaded_at = _next_fetch_at = None
    _failures_in_a_row = 0
    _lock = _lock_loop = None
    _rejected_url = None
    _client = _client_loop = _client_transport = None
    _copy_tried = _from_copy = _write_failed = False
    _written = _copy_until = None
