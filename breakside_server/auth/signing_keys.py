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
- **Fetching is rate limited.** A token naming a key that is not in memory
  causes at most one fetch per ``MIN_SECONDS_BETWEEN_FETCHES``, shared by every
  request waiting on it, so junk tokens cannot make the server hammer Supabase.
- **A failed fetch never discards keys.** The last set fetched successfully
  stays in use until a newer one arrives, so an outage of the discovery
  endpoint signs nobody out. The price: a revoked key stays trusted until the
  next successful fetch, at most ``REFRESH_AFTER_SECONDS`` plus Supabase's own
  cache while the endpoint is reachable. Restarting the server drops every key
  at once.
- **"Cannot tell" is not "invalid".** A token naming an unknown key while the
  set could not be fetched raises ``KeySetUnavailable`` (the caller answers
  503), not ``UnknownSigningKey`` (401): the client should retry, not conclude
  that its session is dead.
"""

import asyncio
import logging
import os
import time
from typing import Any, Dict, NamedTuple, Optional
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
MIN_SECONDS_BETWEEN_FETCHES = 60
FETCH_TIMEOUT_SECONDS = 5.0
MAX_DOCUMENT_BYTES = 64 * 1024
MAX_KEYS = 16

_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


class SigningKey(NamedTuple):
    key: Any         # a cryptography public-key object
    algorithm: str   # the only algorithm this key may verify


class UnknownSigningKey(Exception):
    """The key set is current and has no key with the id the token names."""


class KeySetUnavailable(Exception):
    """The key the token names is not in memory and the set could not be fetched."""


_keys: Dict[str, SigningKey] = {}
_loaded_at: Optional[float] = None          # monotonic clock, last successful fetch
_last_attempt_at: Optional[float] = None    # monotonic clock, last fetch started
_last_attempt_ok = False
_lock: Optional[asyncio.Lock] = None
_lock_loop: Optional[asyncio.AbstractEventLoop] = None
_background: Optional["asyncio.Task[bool]"] = None
_background_loop: Optional[asyncio.AbstractEventLoop] = None
_rejected_url: Optional[str] = None


def _now() -> float:
    """Monotonic seconds. A seam: tests move this clock, not the real one."""
    return time.monotonic()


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
    parts = urlsplit(base)
    host = (parts.hostname or "").lower()
    secure = parts.scheme == "https" and bool(host)
    local = parts.scheme == "http" and host in _LOOPBACK_HOSTS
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


def parse_key_set(document: Any) -> Dict[str, SigningKey]:
    """Turn a JWKS document into ``{kid: SigningKey}``.

    Anything that is not a public ES256 or RS256 verification key is skipped
    with a log line, so one odd entry cannot take the good keys down with it.

    Raises:
        ValueError: if the document is not a key set at all.
    """
    if not isinstance(document, dict) or not isinstance(document.get("keys"), list):
        raise ValueError("not a JSON Web Key Set")

    keys: Dict[str, SigningKey] = {}
    for jwk in document["keys"][:MAX_KEYS]:
        if not isinstance(jwk, dict):
            continue
        kid = jwk.get("kid")
        if not isinstance(kid, str) or not kid or kid in keys:
            continue
        algorithm = _algorithm_for(jwk)
        if algorithm is None:
            logger.warning(
                "Ignoring published key %.64r: not an ES256 or RS256 verification key", kid
            )
            continue
        try:
            public_key = jwt.PyJWK(jwk, algorithm=algorithm).key
        except Exception:
            logger.warning("Ignoring published key %.64r: it could not be loaded", kid, exc_info=True)
            continue
        keys[kid] = SigningKey(public_key, algorithm)
    return keys


async def _fetch() -> Dict[str, SigningKey]:
    """One GET of the discovery document. Raises on anything but a well-formed 200."""
    url = jwks_url()
    if url is None:
        raise ValueError("no usable SUPABASE_URL")

    import httpx

    async with httpx.AsyncClient(timeout=FETCH_TIMEOUT_SECONDS, follow_redirects=False) as client:
        response = await client.get(url, headers={"Accept": "application/json"})
    if response.status_code != 200:
        raise ValueError(f"HTTP {response.status_code}")
    if len(response.content) > MAX_DOCUMENT_BYTES:
        raise ValueError("document too large")
    return parse_key_set(response.json())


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


async def refresh() -> bool:
    """Fetch the key set, unless a fetch started less than
    ``MIN_SECONDS_BETWEEN_FETCHES`` ago.

    Returns True when this call fetched a set. A caller that wants a
    particular key looks in memory afterwards either way: another request may
    have fetched while this one waited for the lock.
    """
    global _keys, _loaded_at, _last_attempt_at, _last_attempt_ok
    if not configured():
        return False

    async with _refresh_lock():
        now = _now()
        if _last_attempt_at is not None and now - _last_attempt_at < MIN_SECONDS_BETWEEN_FETCHES:
            return False

        previous = (_last_attempt_at, _last_attempt_ok)
        _last_attempt_at = now
        try:
            keys = await _fetch()
        except asyncio.CancelledError:
            # The request that was fetching went away. For the rate limit this
            # attempt did not happen, so the next one waiting may fetch.
            _last_attempt_at, _last_attempt_ok = previous
            raise
        except Exception as exc:
            _last_attempt_ok = False
            age = "never loaded" if _loaded_at is None else f"loaded {int(now - _loaded_at)}s ago"
            logger.warning(
                "Could not fetch the Supabase signing keys (%s: %s). Keys in memory: %d (%s).",
                type(exc).__name__, exc, len(_keys), age,
            )
            return False

        _last_attempt_ok = True
        changed = _loaded_at is None or set(keys) != set(_keys)
        _keys, _loaded_at = keys, _now()
        if changed:
            logger.info("Supabase signing keys loaded: %s", describe())
        return True


async def find(kid: str) -> SigningKey:
    """The published key with this id.

    Raises:
        UnknownSigningKey: the set was fetched and has no such key.
        KeySetUnavailable: the key is not in memory and the set could not be
            fetched, so the token can be neither accepted nor called invalid.
    """
    key = _keys.get(kid)
    if key is not None:
        return key

    # Not in memory: the set here may be older than the key. One fetch, shared
    # by everyone who is waiting for the same answer.
    await refresh()
    key = _keys.get(kid)
    if key is not None:
        return key
    if _loaded_at is not None and _last_attempt_ok:
        raise UnknownSigningKey(kid)
    raise KeySetUnavailable(kid)


def refresh_in_background_if_stale() -> None:
    """Start a refresh, without waiting for it, when the set in memory is older
    than ``REFRESH_AFTER_SECONDS`` or was never loaded.

    ``jwt_validation`` calls this after every token it accepts, whichever kind
    the token is. That is how a server whose users still hold shared-secret
    tokens learns a new public key before the first token signed with it
    arrives, and how a revoked key drops out without a restart.
    """
    global _background, _background_loop
    now = _now()
    if _loaded_at is not None and now - _loaded_at < REFRESH_AFTER_SECONDS:
        return
    if _last_attempt_at is not None and now - _last_attempt_at < MIN_SECONDS_BETWEEN_FETCHES:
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


def stop() -> None:
    """Cancel a background refresh that is still running (app shutdown)."""
    global _background, _background_loop
    if _background is not None and not _background.done():
        _background.cancel()
    _background = _background_loop = None


def describe() -> str:
    """The keys in memory, for a log line. Key ids are public."""
    if not _keys:
        return "no public keys published (the project signs with a shared secret only)"
    return ", ".join(f"{kid} ({key.algorithm})" for kid, key in _keys.items())


def reset() -> None:
    """Forget everything. For tests; nothing in the server calls it."""
    global _keys, _loaded_at, _last_attempt_at, _last_attempt_ok
    global _lock, _lock_loop, _rejected_url
    stop()
    _keys = {}
    _loaded_at = _last_attempt_at = None
    _last_attempt_ok = False
    _lock = _lock_loop = None
    _rejected_url = None
