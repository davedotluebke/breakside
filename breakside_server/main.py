"""
Main FastAPI application for the Breakside server.

App wiring only: the endpoints live in the routers/ package (games, teams,
players, invites, shares, controller, events, feedback, auth_api, misc,
app_redirects) and share storage/auth imports via routers/_shared.py.
"""
import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

# Dual-mode import: top-level modules (`uvicorn main:app` from inside
# breakside_server/) or package (`from breakside_server.main import app`).
# The equivalent resolution for storage/validation/auth happens once in
# routers/_shared.py.
try:
    from config import HOST, PORT, DEBUG, ALLOWED_ORIGINS
    from auth.jwt_validation import assert_auth_configured, start_loading_signing_keys
    from auth import signing_keys
    from storage.file_utils import assert_data_dir_writable
    from storage.json_index import RecordsUnreadable
    from storage.mail_storage import purge_expired_quarantine_everywhere
    from storage.tombstones import TeamClosed
    from auth.dependencies import team_closed_error
    from json_response import SafeJSONResponse
    import account_deletion
    from narration import router as narration_router
    from narration_lineup import router as narration_lineup_router
    from narration_squads import router as narration_squads_router
    from mail.inbound import build_poller
    import routers
except ImportError:
    from breakside_server.config import HOST, PORT, DEBUG, ALLOWED_ORIGINS
    from breakside_server.auth.jwt_validation import (
        assert_auth_configured,
        start_loading_signing_keys,
    )
    from breakside_server.auth import signing_keys
    from breakside_server.storage.file_utils import assert_data_dir_writable
    from breakside_server.storage.json_index import RecordsUnreadable
    from breakside_server.storage.mail_storage import purge_expired_quarantine_everywhere
    from breakside_server.storage.tombstones import TeamClosed
    from breakside_server.auth.dependencies import team_closed_error
    from breakside_server.json_response import SafeJSONResponse
    from breakside_server import account_deletion
    from breakside_server.narration import router as narration_router
    from breakside_server.narration_lineup import router as narration_lineup_router
    from breakside_server.narration_squads import router as narration_squads_router
    from breakside_server.mail.inbound import build_poller
    from breakside_server import routers

# Minimal app-wide logging setup. Uvicorn configures its own access/error
# loggers; this covers our module loggers (logging.getLogger(__name__)),
# which otherwise print nothing above WARNING. Under systemd, stdout/stderr
# land in the journal.
logging.basicConfig(
    level=logging.DEBUG if DEBUG else logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

logger = logging.getLogger(__name__)

# How long the app waits before it asks again when the answer needs a file
# that the server cannot read. That takes somebody to put it right.
RECORDS_UNREADABLE_RETRY_SECONDS = 60

# The SQS long-poll is 20s; give a stopping poller one full poll to return.
RECEIVE_SHUTDOWN_SECONDS = 25


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Fail fast on a broken auth config (auth required, nothing a token
    # could be verified with) instead of rejecting every request after a
    # seemingly clean boot.
    assert_auth_configured()
    # Start loading the Supabase project's public signing keys, and keep
    # them current for as long as the app runs (a task of its own, so a key
    # the project revokes drops out on an idle server too). Not awaited and
    # never fatal: an unreachable Supabase must not keep the API from
    # starting, and the keys are fetched on demand anyway.
    start_loading_signing_keys()
    # Fail fast if the data dir isn't writable (and log any unwritable
    # nested dirs) instead of 500ing on every later save. Root-owned dirs
    # from scripts run as root are the known way this breaks (2026-07-03).
    assert_data_dir_writable()
    # Held mail is kept for two weeks and nothing here runs on a clock, so
    # what is past that goes now (and whenever a team's lists are next used).
    # Never fatal: a team's mail folder in an odd state must not keep the API
    # from starting.
    try:
        cleared = purge_expired_quarantine_everywhere()
        if cleared:
            logger.info("mail: cleared out %d held message(s) past their time", cleared)
    except Exception:
        logger.warning("mail: could not clear out held mail past its time", exc_info=True)
    # An account deletion that began and was never finished, by a process
    # that failed or was stopped in the middle of one. Said at every start
    # until somebody finishes it.
    try:
        account_deletion.report_unfinished()
    except Exception:
        logger.warning("could not look for unfinished account deletions", exc_info=True)
    # Team mailing lists: long-poll the inbound queue while the app runs.
    # build_poller() returns None unless BREAKSIDE_MAIL_TRANSPORT=ses and a
    # queue URL are configured, so dev backends and tests start nothing.
    poller = build_poller()
    stop_polling = asyncio.Event()
    poller_task = asyncio.create_task(poller.run(stop_polling)) if poller else None
    try:
        yield
    finally:
        try:
            await signing_keys.shutdown()
        finally:
            if poller_task:
                stop_polling.set()
                try:
                    await asyncio.wait_for(poller_task, timeout=RECEIVE_SHUTDOWN_SECONDS)
                except (asyncio.TimeoutError, asyncio.CancelledError):
                    poller_task.cancel()


# Create FastAPI app.
#
# The interactive docs are development-only. FastAPI serves /docs, /redoc and
# /openapi.json unauthenticated by default, and the schema is a complete map of
# every route, path parameter and request body — a free reconnaissance document
# for anyone probing api.breakside.pro, and a standing hint whenever a new
# endpoint ships before its authorization does. Nothing in the app consumes the
# schema at runtime (the PWA calls fixed URLs), so gating on DEBUG costs local
# development nothing and removes the endpoint map from production.
app = FastAPI(
    title="Breakside API",
    description="API for the Breakside PWA - Ultimate Frisbee Statistics Tracker",
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/docs" if DEBUG else None,
    redoc_url="/redoc" if DEBUG else None,
    openapi_url="/openapi.json" if DEBUG else None,
    # A path with one slash too many (or too few) is not found. The default
    # is a redirect to the other spelling, built from the request's own Host
    # header: an address this server would be sending people to on the say-so
    # of whoever wrote the request. No route here is spelled with a slash at
    # the end, and the app asks for none that way.
    redirect_slashes=False,
    # An answer made from a stored document is written even when the
    # document holds a value JSON cannot carry (json_response.py).
    default_response_class=SafeJSONResponse,
)

# CORS middleware.
# NOTE: keep this config in sync with _cors_headers_for_error below, which
# mirrors it for unhandled-exception responses (they bypass this middleware).
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    # Response headers are NOT symmetric with request headers: `allow_headers`
    # governs what the browser may *send*, and JS can only read a response
    # header if it is CORS-safelisted or named here. X-Game-Stamp is neither
    # safelisted nor covered by the wildcard above, so without this the header
    # arrives on the wire and reads back as null in fetch(). Retry-After is
    # here for the same reason: an answer that says "not now" says when, and
    # the app can only wait that long if it may read the header.
    expose_headers=["X-Game-Stamp", "X-Game-Play", "Retry-After"],
)


def _cors_headers_for_error(request: Request, allowed_origins=None) -> dict:
    """CORS headers for an error response, mirroring CORSMiddleware exactly.

    Why this exists: an UNHANDLED exception propagates past CORSMiddleware
    without sending a response through it — Starlette's ServerErrorMiddleware
    (outermost, where Exception handlers run) builds the 500 outside the CORS
    layer, so the bare 500 reaches the browser with no CORS headers. The
    browser then blocks the response and fetch() rejects with an opaque
    TypeError ("Load failed" on Safari), which the client sync layer can't
    distinguish from being offline — the poison-pill root cause of the
    2026-07-03 staging incident. Normal HTTPExceptions are unaffected: they
    are handled by ExceptionMiddleware INSIDE the CORS layer and already get
    headers.

    Mirrors the simple-response logic of the CORSMiddleware configured above
    (allow_origins=ALLOWED_ORIGINS, allow_credentials=True), per Starlette:
      - No Origin request header -> not a CORS request -> no headers.
      - Credentials are allowed -> always Access-Control-Allow-Credentials.
      - Wildcard mode ("*" in origins) -> Allow-Origin "*", EXCEPT for
        credentialed (cookie-bearing) requests, which must echo the explicit
        Origin (+ Vary: Origin) because browsers reject "*" with credentials.
      - Explicit-origins mode -> echo the Origin (+ Vary: Origin) ONLY if it
        is in the allowlist; a disallowed origin gets no Allow-Origin header,
        so the browser still (correctly) blocks it.

    ``allowed_origins`` overrides ALLOWED_ORIGINS for tests.
    """
    origins = ALLOWED_ORIGINS if allowed_origins is None else allowed_origins
    origin = request.headers.get("origin")
    if origin is None:
        return {}

    headers = {"Access-Control-Allow-Credentials": "true"}
    allow_all = "*" in origins
    if allow_all:
        if "cookie" in request.headers:
            headers["Access-Control-Allow-Origin"] = origin
            headers["Vary"] = "Origin"
        else:
            headers["Access-Control-Allow-Origin"] = "*"
    elif origin in origins:
        headers["Access-Control-Allow-Origin"] = origin
        headers["Vary"] = "Origin"
    return headers


@app.exception_handler(RequestValidationError)
async def request_validation_handler(request: Request, exc: RequestValidationError):
    """FastAPI's own answer to a request in the wrong form, as it would give
    it. It repeats the value that was wrong, which can be one that the plain
    way has no form for (json_response.py)."""
    return SafeJSONResponse(status_code=422, content={"detail": jsonable_encoder(exc.errors())})


@app.exception_handler(TeamClosed)
async def team_closed_handler(request: Request, exc: TeamClosed):
    """A write under a team ID that takes none (erased, or being deleted)
    is a 410 or a 409 from whichever route reached storage with it. The
    routes that expect it answer it themselves; this is for the rest."""
    error = team_closed_error(exc)
    return JSONResponse(status_code=error.status_code, content={"detail": error.detail})


@app.exception_handler(RecordsUnreadable)
async def records_unreadable_handler(request: Request, exc: RecordsUnreadable):
    """A file that the answer depends on is there and cannot be read: "I
    cannot tell" (503), from whichever route came across it. Storage has
    named the file in the log, once and not for every request."""
    return JSONResponse(
        status_code=503, content={"detail": str(exc)},
        headers={"Retry-After": str(RECORDS_UNREADABLE_RETRY_SECONDS)})


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    """Turn unhandled exceptions into 500 JSON responses WITH CORS headers.

    Registered for bare Exception, so Starlette wires it into
    ServerErrorMiddleware as the 500 handler. It must attach CORS headers
    itself (see _cors_headers_for_error) — its response never passes through
    CORSMiddleware. Starlette re-raises the exception after sending the
    response, so uvicorn still logs the traceback as usual.
    """
    logger.error(
        "Unhandled exception on %s %s", request.method, request.url.path,
        exc_info=exc,
    )
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error"},
        headers=_cors_headers_for_error(request),
    )

# Mount AI narration router (speech-to-events)
app.include_router(narration_router)
# Mount lineup narration router (speech-to-lineup for the Lines tab —
# separate layer from in-point narration; see narration_lineup.py)
app.include_router(narration_lineup_router)
# The squads of a scrimmage, the lineup layer's sibling (narration_squads.py;
# the two share narration_common.py)
app.include_router(narration_squads_router)

# The app is a static site of its own and this server hands out no file:
# nothing is mounted, and no route reads the checkout. The few paths outside
# /api/ (redirects to the app's site, and the script that retires an old
# install's service worker) are in routers/app_redirects.py.

# API routers. All API paths carry the /api/ prefix (or are fixed paths like
# /health), and no router has a catch-all, so their order doesn't matter.
app.include_router(routers.misc.router)
app.include_router(routers.auth_api.router)
app.include_router(routers.events.router)
app.include_router(routers.games.router)
app.include_router(routers.controller.router)
app.include_router(routers.shares.router)
app.include_router(routers.invites.router)
app.include_router(routers.mail.router)
app.include_router(routers.feedback.router)
app.include_router(routers.teams.router)
app.include_router(routers.players.router)
app.include_router(routers.app_redirects.router)


if __name__ == "__main__":
    import uvicorn
    # Single-worker by construction: passing the app *object* means uvicorn
    # cannot spawn workers. Required — controller state is in-memory
    # (see storage/controller_storage.py).
    uvicorn.run(app, host=HOST, port=PORT, log_level="debug" if DEBUG else "info")
