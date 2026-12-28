"""
What this server answers outside ``/api/``.

The app is a static site of its own (``config.APP_ORIGIN``). This server
reads no file to answer a request: it has no copy of the app to hand out.
What it does answer here:

- the addresses someone may still hold from the time it did serve a copy
  (``/``, ``/app/...``, ``/landing/...``) are redirected to the app's site;
- invite and share short links (``/join/<code>``, ``/view/<hash>``) go to the
  same link the app hands out;
- ``/service-worker.js`` and ``/app/service-worker.js`` are a small script,
  kept in this module, that makes the service worker of an install made on
  this host remove itself.

Every other path is not found. A redirect always goes to ``APP_ORIGIN``;
nothing of a request can choose another host, and a path that is not made of
plain file-name characters is not redirected at all. The app is created with
``redirect_slashes=False`` (``main.py``) for the same reason: the framework's
own redirect for a path with one slash too many is built from the ``Host``
header of the request.
"""
import re

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse, Response

from ._shared import config
from .invites import invite_url
from .shares import share_url

router = APIRouter()

# A browser keeps a permanent redirect for as long as it likes unless told
# otherwise. An hour is long enough to spare this server the repeat visits
# and short enough to change our mind.
_MOVED_HEADERS = {"Cache-Control": "public, max-age=3600"}

# Path segments of plain file-name characters, the first one a letter or a
# digit: no empty segment, no "." or "..", no backslash, no control character.
_PLAIN_PATH = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*)*/?")
# What a query string may be made of (RFC 3986), already percent-encoded.
_PLAIN_QUERY = re.compile(r"[A-Za-z0-9._~%!$&'()*+,;=:@/?-]*")
_MAX_REDIRECT_CHARS = 2000
# Invite codes and share hashes are short and alphanumeric.
_MAX_LINK_CODE_CHARS = 64


def _query_suffix(request: Request) -> str:
    """The request's query string, as ``?...``, when it is safe to repeat."""
    try:
        query = request.scope.get("query_string", b"").decode("ascii")
    except UnicodeDecodeError:
        return ""
    if not query or len(query) > _MAX_REDIRECT_CHARS or not _PLAIN_QUERY.fullmatch(query):
        return ""
    return f"?{query}"


def _moved(request: Request, path: str) -> RedirectResponse:
    """A permanent redirect to ``path`` on the app's site."""
    return RedirectResponse(
        url=f"{config.APP_ORIGIN}{path}{_query_suffix(request)}",
        status_code=301,
        headers=_MOVED_HEADERS,
    )


def _link_code(value: str) -> str:
    if not (value.isascii() and value.isalnum() and len(value) <= _MAX_LINK_CODE_CHARS):
        raise HTTPException(status_code=404, detail="Not found")
    return value


# =============================================================================
# An install made on this host
# =============================================================================

# A browser that installed the app from this host still runs the service
# worker it got then, which answers from its cache when the network fails. The
# app asks for its worker's script again when one of its pages loads and every
# few minutes while it is open; this is what it gets now.
#
# It does not push the old worker aside (no ``skipWaiting``). A page that is
# open keeps the worker and the cache it was loaded with, so a coach in the
# middle of a game loses nothing, and the API that page talks to has not
# moved. When the last such page has closed the browser makes this worker the
# active one, and all it does then is delete the caches and remove the
# registration. It has no request handler, so from then on every request goes
# to the network, where the redirects below answer.
#
# What does not start this: a visit that the server redirects before any page
# of the old copy has loaded. The install then stays on the device until the
# old copy next runs, which it can only do from its cache.
RETIRING_SERVICE_WORKER = """\
// The app is no longer served from this address.
// This worker replaces the one an earlier install left here. It waits until
// the pages that worker serves have closed. Then it deletes the caches and
// removes the registration, and it answers no request itself, so the next
// page this browser loads here comes from the server, which sends it on to
// the app's own address.
self.addEventListener('activate', (event) => {
    event.waitUntil((async () => {
        try {
            const names = await caches.keys();
            await Promise.all(names.map((name) => caches.delete(name)));
        } catch (_) {
            // Nothing cached, or no cache storage here.
        }
        await self.registration.unregister();
    })());
});
"""


# Both addresses a page of the old copy registered its worker at: the root,
# and ``/app/``, where the copy was also served. A browser does not accept a
# worker script through a redirect, so the second one is answered here, ahead
# of the route that moves everything else under ``/app/``.
@router.api_route("/service-worker.js", methods=["GET", "HEAD"], include_in_schema=False)
@router.api_route("/app/service-worker.js", methods=["GET", "HEAD"], include_in_schema=False)
async def retiring_service_worker():
    return Response(
        content=RETIRING_SERVICE_WORKER,
        media_type="application/javascript",
        headers={"Cache-Control": "no-store"},
    )


# =============================================================================
# The app and its landing pages
# =============================================================================

@router.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
@router.api_route("/app", methods=["GET", "HEAD"], include_in_schema=False)
@router.api_route("/app/{rest:path}", methods=["GET", "HEAD"], include_in_schema=False)
async def app_has_moved(request: Request):
    """The app is at the root of its own site; there is no ``/app/`` there."""
    return _moved(request, "/")


@router.api_route("/landing", methods=["GET", "HEAD"], include_in_schema=False)
async def landing_has_moved(request: Request):
    return _moved(request, "/landing/")


@router.api_route("/landing/{rest:path}", methods=["GET", "HEAD"], include_in_schema=False)
async def landing_file_has_moved(request: Request, rest: str):
    """The same page on the app's site."""
    if rest and not (len(rest) <= _MAX_REDIRECT_CHARS and _PLAIN_PATH.fullmatch(rest)):
        raise HTTPException(status_code=404, detail="Not found")
    return _moved(request, f"/landing/{rest}")


# =============================================================================
# Short links
# =============================================================================

@router.api_route("/join/{code}", methods=["GET", "HEAD"], include_in_schema=False)
async def join_link(code: str):
    """An invite link: the app's site opens the join page for it."""
    return RedirectResponse(url=invite_url(_link_code(code)), status_code=302)


@router.api_route("/view/{hash}", methods=["GET", "HEAD"], include_in_schema=False)
async def view_link(hash: str):
    """A share link: the app renders it as a read-only guest session.

    The redirect is routing, not validation; the app shows the not-found or
    expired state from what the API then answers.
    """
    return RedirectResponse(url=share_url(_link_code(hash)), status_code=302)


