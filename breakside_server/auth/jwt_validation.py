"""
JWT validation for Supabase tokens.

Supabase issues JWTs that we validate server-side. The JWT contains:
- sub: The user's UUID (Supabase auth.users.id)
- email: The user's email
- exp: Expiration timestamp
- aud: Audience (should be "authenticated")
- role: Usually "authenticated" for logged-in users

Two kinds of signature are accepted, each only when the server is configured
for it (ARCHITECTURE.md § Token verification):

- **Public key (ES256 or RS256)**, checked against the key set the project
  publishes. Needs ``SUPABASE_URL``; see ``signing_keys.py``.
- **Shared secret (HS256)**, the project's legacy JWT secret. Accepted only
  while ``SUPABASE_JWT_SECRET`` is set, and a value under
  ``MIN_SHARED_SECRET_BYTES`` never counts as set: a blank, a pair of quotes
  or a placeholder would be a key anyone can guess. Once a project signs with
  a public key and its last shared-secret token has expired, remove the
  variable and this kind of token stops being accepted at all.

A token's header selects which of the configured checks applies. It never gets
to pick the key or the algorithm: a shared-secret token is only ever checked
against the secret, a public-key token only against the published key it
names and only with the one algorithm that key's type implies.

Both kinds must carry an expiry, and both get the same small allowance for
two clocks that do not agree to the second (``CLOCK_LEEWAY_SECONDS``).
"""

import jwt
import logging
from datetime import datetime, timezone
from typing import Any, Optional, Set, Tuple
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials

from . import signing_keys

logger = logging.getLogger(__name__)

# Import config - handle both relative and absolute imports
try:
    from config import SUPABASE_JWT_SECRET, auth_required
except ImportError:
    from breakside_server.config import SUPABASE_JWT_SECRET, auth_required


# HTTP Bearer token extractor
# auto_error=False means it won't raise an exception if no token is provided
security = HTTPBearer(auto_error=False)


# HS256 wants a key of at least 256 bits (RFC 7518, section 3.2), and Supabase's
# own JWT secrets are longer than that. Anything shorter is not a secret this
# server will use.
MIN_SHARED_SECRET_BYTES = 32


def _configured_secret() -> str:
    """``SUPABASE_JWT_SECRET`` exactly as configured, usable or not."""
    # Re-read from environment to support testing/runtime changes
    import os
    return os.getenv("SUPABASE_JWT_SECRET", SUPABASE_JWT_SECRET) or ""


def get_jwt_secret() -> str:
    """The shared secret that HS256 tokens are checked against, or ``""`` when
    there is none this server will use: not set, blank, or shorter than
    ``MIN_SHARED_SECRET_BYTES``.

    The length rule matters most on the day the variable is meant to be
    removed. A line left behind as ``SUPABASE_JWT_SECRET=""`` reaches some
    launchers as the two quote characters, and those two characters would be
    a working HMAC key that anyone can guess.
    """
    secret = _configured_secret()
    if len(secret.strip().encode("utf-8")) < MIN_SHARED_SECRET_BYTES:
        return ""
    return secret


# Signature algorithms of the tokens checked against the published key set.
ASYMMETRIC_ALGORITHMS = ("ES256", "RS256")

# Two machines never agree to the second. Without an allowance a token that
# Supabase stamped a moment ahead of this server's clock is refused until the
# clock catches up, which a client sees as a sign-in that fails and then
# works. The same allowance applies at the other end: a token is accepted for
# this long after its expiry. Seconds, not minutes: both ends keep their
# clocks by NTP, and the allowance is also time added to every token's life.
CLOCK_LEEWAY_SECONDS = 30


def assert_auth_configured() -> None:
    """Fail fast at startup if auth is required but no token could ever verify.

    The server needs at least one of ``SUPABASE_URL`` (public-key tokens,
    checked against the project's published keys) and ``SUPABASE_JWT_SECRET``
    (shared-secret tokens). Without this check a misconfigured server boots
    fine and then rejects every authenticated request. Called from the app
    lifespan in main.py, so uvicorn refuses to start, and systemd marks the
    unit failed, instead of serving a broken API.

    One broken configuration cannot be seen from here: no shared secret, and
    a project that turns out to publish no signing key. That shows only once
    the key set has been fetched; see ``verification_problem``.

    Raises:
        RuntimeError: If auth_required() and neither setting is usable, or
            ``SUPABASE_JWT_SECRET`` holds something too short to be a secret.
    """
    if not auth_required():
        return
    if _configured_secret().strip() and not get_jwt_secret():
        raise RuntimeError(
            "SUPABASE_JWT_SECRET is set but is shorter than "
            f"{MIN_SHARED_SECRET_BYTES} bytes, so it cannot be the project's "
            "JWT secret: a placeholder or a pair of quotes would be a key that "
            "anyone can guess. Set the real secret, or remove the variable "
            "altogether if the project signs with its signing keys."
        )
    with_secret = bool(get_jwt_secret())
    with_public_keys = signing_keys.configured()
    if not (with_secret or with_public_keys):
        raise RuntimeError(
            "Auth is required (BREAKSIDE_AUTH_REQUIRED defaults to true) but "
            "no token could ever verify: set SUPABASE_URL to the project's "
            "https:// address (tokens signed with its signing keys are checked "
            "against the public keys it publishes), or SUPABASE_JWT_SECRET "
            "(tokens signed with the legacy shared secret), or both. For a "
            "local/dev server, explicitly set BREAKSIDE_AUTH_REQUIRED=false."
        )
    logger.info(
        "Token verification: public signing keys %s, shared secret (HS256) %s",
        "on" if with_public_keys else "off (no usable SUPABASE_URL)",
        "on" if with_secret else "off (SUPABASE_JWT_SECRET is not set)",
    )


def start_loading_signing_keys() -> None:
    """Begin fetching the project's public signing keys, and keep them
    current for as long as the app runs (app startup).

    Not awaited and never fatal: an unreachable Supabase must not keep the
    API from starting, and the keys are fetched on demand anyway. Nothing to
    do for a server that runs without auth.
    """
    if auth_required():
        signing_keys.start()


def verification_problem() -> Optional[str]:
    """Why no token at all can be verified, or None.

    ``assert_auth_configured`` refuses to start a server with neither setting.
    This is the one fault it cannot see at startup: no usable shared secret,
    and a project whose key set has been fetched and holds no key. A project
    that still signs with its legacy secret and a server that lost
    ``SUPABASE_JWT_SECRET`` looks exactly like that, and without this check it
    would start cleanly, answer ``/health`` with 200, and refuse every
    signed-in request. ``/health`` reports the state as a 503 and the log
    carries the line below, so a deploy that causes it does not pass quietly.

    A key set that could not be fetched yet is not this fault: that is an
    outage that may heal, and tokens get a 503 meanwhile.
    """
    if not auth_required() or get_jwt_secret():
        return None
    if signing_keys.configured() and signing_keys.loaded_without_keys():
        return (
            "No sign-in token can be verified: SUPABASE_JWT_SECRET is not set "
            "and the Supabase project publishes no signing key. Every "
            "signed-in request is refused until the secret is set (a project "
            "that still signs with its legacy JWT secret) or the project has "
            "a signing key."
        )
    return None


def _report_if_nothing_verifies() -> None:
    """Runs after every key set that loads (``signing_keys.on_load``)."""
    problem = verification_problem()
    if problem:
        logger.error(problem)


signing_keys.on_load = _report_if_nothing_verifies


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def _decode(token: str, key: Any, algorithm: str) -> dict:
    """Verify signature, expiry and audience with exactly one algorithm.

    A token without an expiry is refused, whichever kind it is: it would be
    good for as long as its key is, whatever became of the session.
    """
    try:
        return jwt.decode(
            token,
            key,
            algorithms=[algorithm],
            audience="authenticated",  # Supabase sets this for authenticated users
            leeway=CLOCK_LEEWAY_SECONDS,
            options={"require": ["exp"]},
        )
    except jwt.ExpiredSignatureError:
        raise _unauthorized("Token has expired")
    except jwt.InvalidAudienceError:
        raise _unauthorized("Invalid token audience")
    except jwt.InvalidTokenError as e:
        raise _unauthorized(f"Invalid token: {str(e)}")
    except Exception as exc:
        # Nothing a caller sends as a token may turn into a 500, or into a
        # traceback in the log for every request that repeats it.
        logger.warning("Unexpected %s while verifying a token", type(exc).__name__)
        raise _unauthorized("Invalid token")


# Which kinds of token this process has accepted so far: one log line the
# first time each is seen, so an operator switching signing keys can watch the
# change arrive (and see the old kind stop after a restart).
_accepted_kinds: Set[str] = set()


def _note_accepted(kind: str) -> None:
    if kind not in _accepted_kinds:
        _accepted_kinds.add(kind)
        logger.info("First token accepted since start that was signed with %s", kind)


async def verify_supabase_token(token: str) -> dict:
    """
    Verify a Supabase JWT and return the decoded payload.

    Args:
        token: The JWT string (without "Bearer " prefix)

    Returns:
        Decoded JWT payload with user info

    Raises:
        HTTPException 401: the token is invalid, expired, or of a kind this
            server is not configured to accept.
        HTTPException 503: the token names a signing key this server has not
            seen and the project's key set could not be fetched. The token may
            be perfectly good, so the answer is "retry", not "sign in again".
    """
    try:
        header = jwt.get_unverified_header(token)
    except jwt.InvalidTokenError as e:
        raise _unauthorized(f"Invalid token: {str(e)}")
    except Exception as exc:
        # Nothing a caller sends as a token may turn into a 500, or into a
        # traceback in the log for every request that repeats it.
        logger.warning("Unexpected %s while reading a token header", type(exc).__name__)
        raise _unauthorized("Invalid token")
    algorithm = header.get("alg")

    if algorithm == "HS256":
        jwt_secret = get_jwt_secret()
        if not jwt_secret:
            raise _unauthorized("Invalid token: unsupported signing algorithm")
        payload = _decode(token, jwt_secret, "HS256")
        kind = "the shared secret (HS256)"

    elif algorithm in ASYMMETRIC_ALGORITHMS:
        if not signing_keys.configured():
            raise _unauthorized("Invalid token: unsupported signing algorithm")
        kid = header.get("kid")
        if not isinstance(kid, str) or not kid:
            raise _unauthorized("Invalid token: no signing key id")
        try:
            signing_key = await signing_keys.find(kid)
        except signing_keys.UnknownSigningKey:
            raise _unauthorized("Invalid token: unknown signing key")
        except signing_keys.KeySetUnavailable:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Sign-in keys are temporarily unavailable. Try again shortly.",
                headers={"Retry-After": str(signing_keys.retry_after_seconds())},
            )
        if signing_key.algorithm != algorithm:
            raise _unauthorized("Invalid token: algorithm does not match the signing key")
        payload = _decode(token, signing_key.key, signing_key.algorithm)
        kind = f"public key {signing_keys.printable(kid)} ({signing_key.algorithm})"

    else:
        raise _unauthorized("Invalid token: unsupported signing algorithm")

    # Extract user info from the token
    user_id = payload.get("sub")
    if not user_id:
        raise _unauthorized("Invalid token: missing user ID")
    if _account_deleted(user_id):
        # Signed by the right key and not yet expired, but the account behind
        # it has been deleted since. Without this the token would be good for
        # the rest of its life, and the first request made with it would write
        # a fresh user record for the account that was just removed.
        raise _unauthorized("This account has been deleted")

    _note_accepted(kind)
    # Keep the published keys current. Done for both kinds of token, so a
    # server whose sessions are all still on the shared secret already knows
    # the public key the project will rotate to. Starts at most one fetch per
    # refresh interval and never waits for it.
    signing_keys.refresh_in_background_if_stale()
    return {
        "id": user_id,
        "email": payload.get("email"),
        "role": payload.get("role", "authenticated"),
        "exp": payload.get("exp"),
        "iat": payload.get("iat"),
        # Include any app-specific metadata Supabase might include
        "app_metadata": payload.get("app_metadata", {}),
        "user_metadata": payload.get("user_metadata", {}),
    }


def _account_deleted(user_id: Any) -> bool:
    """Whether the account was deleted while a token of it could still be
    valid (``storage/deleted_accounts.py``)."""
    # Imported lazily for the same reason as in _mirror_user_record.
    try:
        from storage import deleted_accounts
    except ImportError:
        from breakside_server.storage import deleted_accounts
    return deleted_accounts.is_deleted(user_id)


def forget_signed_in_user(user_id: str) -> None:
    """Drop what this process remembers about an account that is gone."""
    for key in [key for key in _synced_users if key[0] == user_id]:
        _synced_users.discard(key)


# (user_id, email) pairs already mirrored into local storage this process
# lifetime. Without it every authenticated request — including the 2-second
# poll loop of a live game — would take the user entity lock and read a file.
# Keyed on the email too, so a Supabase-side address change still re-syncs.
# A restart just means one upsert per active user.
_synced_users: Set[Tuple[str, str]] = set()


def _mirror_user_record(payload: dict) -> None:
    """Ensure the authenticated user has a local record, best-effort.

    Supabase owns identity; ``data/users/`` is our mirror of it, and it is what
    ``is_admin()`` and the team-members endpoint read. Nothing used to populate
    it except ``GET /api/auth/me`` — so a user who signed up and went straight
    to creating a team or redeeming an invite never got a record, while their
    membership referenced them anyway. An August 2026 audit found 13 such
    users, including coaches on live teams, whose entries in
    ``GET /api/teams/{team_id}/members`` therefore rendered with a null email.

    Deliberately swallows storage errors: the caller is already authenticated,
    and a full disk or a permissions problem must not escalate into a total
    auth outage. Worst case the mirror stays stale, which is the status quo.
    """
    user_id = payload.get("id")
    email = payload.get("email")
    if not user_id:
        return

    key = (user_id, email or "")
    if key in _synced_users:
        return

    try:
        # Imported lazily so this module stays importable during early startup
        # (main.py pulls in assert_auth_configured before the routers load).
        try:
            from storage.user_storage import create_or_update_user
        except ImportError:
            from breakside_server.storage.user_storage import create_or_update_user

        create_or_update_user(
            user_id,
            email or f"{user_id}@unknown.invalid",
            (payload.get("user_metadata") or {}).get("full_name"),
        )
        _synced_users.add(key)
    except Exception:
        logger.warning("Could not mirror user record for %s", user_id, exc_info=True)


async def get_current_user(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security)
) -> dict:
    """
    FastAPI dependency that extracts and validates the current user from JWT.

    Use this for endpoints that REQUIRE authentication.

    The ``X-Test-User-Id`` impersonation header is honored ONLY when auth is
    disabled (``auth_required()`` is False — i.e. local dev/agent servers that
    explicitly set ``BREAKSIDE_AUTH_REQUIRED=false``). Whenever auth is
    required (the production default) the header is ignored and a valid JWT is
    mandatory, so a caller can never become an arbitrary user by sending it.

    Returns:
        Dict with user info: {"id": str, "email": str, "role": str, ...}

    Raises:
        HTTPException 401: If no token provided or token is invalid
        HTTPException 503: If the token names a signing key that is not in
            memory while the project's key set cannot be fetched
    """
    if not auth_required():
        # Auth disabled (local dev only): use X-Test-User-Id header or a
        # default so multi-coach tests can impersonate distinct users.
        test_user_id = request.headers.get("x-test-user-id", "test-user")
        return {
            "id": test_user_id,
            "email": f"{test_user_id}@breakside.test",
            "role": "authenticated",
        }

    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )

    payload = await verify_supabase_token(credentials.credentials)
    _mirror_user_record(payload)
    return payload


async def get_optional_user(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security)
) -> Optional[dict]:
    """
    FastAPI dependency for endpoints that also answer a caller who is not
    signed in: the user when a token is presented, None when none is.

    A token that is presented and does not verify is a 401 here as well, not
    "nobody is signed in". Answered as signed out, a signed-in app would show
    an empty account (the team list of nobody), and it renews its session
    only when it sees a 401. A request without a bearer token, or with
    another kind of ``Authorization`` header, is simply not signed in.

    When auth is disabled (local dev / agent servers), mirrors
    ``get_current_user``'s synthetic test user (``X-Test-User-Id`` or
    "test-user") — otherwise optional-user endpoints like the games/teams
    lists treat every dev request as anonymous and return empty lists,
    while the rest of the API sees the test user. Ignored whenever auth is
    required, so this can never widen production access.

    Returns:
        Dict with user info if a token was presented, None if none was

    Raises:
        HTTPException 401: a token was presented and is invalid or expired
        HTTPException 503: a token was presented and cannot be checked right
            now (see ``get_current_user``)
    """
    if not auth_required():
        test_user_id = request.headers.get("x-test-user-id", "test-user")
        return {
            "id": test_user_id,
            "email": f"{test_user_id}@breakside.test",
            "role": "authenticated",
        }

    if credentials is None:
        return None

    payload = await verify_supabase_token(credentials.credentials)
    _mirror_user_record(payload)
    return payload

