"""
Fetch a picture from an address a signed-in user gave, and make a team icon
of it (POST /api/proxy-image).

The server goes to an address of someone else's choosing and decodes what
comes back. Each step is therefore bounded, and each limit is one setting in
config.py:

**Where it goes.** A plain ``http`` or ``https`` address, on that scheme's
own port, whose host is a name or an IPv4 address in ASCII, without a user
name in it. The name is resolved once; every address it resolves to must be
a public one; and the connection is then made to that very address, with the
name sent along for the far side to pick the site (and, on https, checked
against its certificate). There is no second lookup between the check and
the connection for an answer to change in. A redirect is not followed. The
request says who is asking (the app's own address), which some sites want
before they hand a picture to a program.

**How much it takes.** The picture is read in pieces and the reading stops
at ``IMAGE_FETCH_MAX_BYTES``; a size announced as larger is refused before a
byte is read. It is asked for uncompressed and refused if it comes
compressed anyway, so the count is of the bytes that arrive. The whole
errand has ``IMAGE_FETCH_SECONDS``. At most ``IMAGE_FETCH_CONCURRENCY`` run
at once; one more is told to try again in a moment.

**What it decodes.** PNG, JPEG, GIF and WebP, and nothing else the image
library could read. A picture with more than ``IMAGE_MAX_PIXELS`` pixels is
refused from its header, before it is decoded. Decoding runs on a worker
thread, so a large picture does not hold up every other request. Without
the image library the answer is "not available": the server never hands
back bytes it has not decoded and encoded again itself.

**What it says.** One of a few fixed sentences. Nothing of what the far
side sent, and nothing of an error's own text, goes into an answer.
"""
import asyncio
import base64
import ipaddress
import logging
import re
import socket
from io import BytesIO
from typing import Any, List, Optional
from urllib.parse import urlsplit

import httpx
from fastapi.concurrency import run_in_threadpool

try:  # Both import modes: `uvicorn main:app` from this directory, and the package.
    import config
except ImportError:  # pragma: no cover - which branch runs depends on how the app is started
    from breakside_server import config

logger = logging.getLogger(__name__)

# The longest side of an icon, in pixels.
ICON_SIDE = 256
# What may be decoded. Passed to the image library, which then tries no
# other decoder whatever the bytes look like.
FORMATS = ("PNG", "JPEG", "GIF", "WEBP")
MAX_URL_CHARS = 2000
PORTS = {"http": 80, "https": 443}
_HOST_NAME_RE = re.compile(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?")

# The sentences an answer can carry.
NOT_AN_ADDRESS = "Give the web address of a picture (http or https)"
NOT_ALLOWED = "That address is not allowed"
NOT_FOUND = "No picture could be fetched from that address"
MOVED = "That address leads on to another one; give the address of the picture itself"
NOT_A_PICTURE = "That address did not give a picture (PNG, JPEG, GIF or WebP)"
TOO_LARGE = "The picture is too large"
TOO_SLOW = "The picture took too long to fetch"
BUSY = "The server is fetching other pictures; try again in a moment"
NOT_AVAILABLE = "Pictures cannot be processed on this server"


class Refused(Exception):
    """A picture that is not fetched or not made into an icon: the HTTP
    status, one of the sentences above, and any headers for the answer."""

    def __init__(self, status: int, detail: str, headers: Optional[dict] = None):
        super().__init__(detail)
        self.status = status
        self.detail = detail
        self.headers = headers


# For tests: a transport to answer in place of the network.
_transport: Optional[httpx.AsyncBaseTransport] = None
# How many errands are under way.
_under_way = 0


class _Target:
    """Where a request goes: the scheme, the host as the user wrote it, and
    the path and query to ask for."""

    def __init__(self, scheme: str, host: str, path: str):
        self.scheme = scheme
        self.host = host
        self.path = path


def parse_address(url: Any) -> _Target:
    """Take a user's address apart, or refuse it."""
    if not isinstance(url, str) or not url or len(url) > MAX_URL_CHARS:
        raise Refused(400, NOT_AN_ADDRESS)
    if not url.isascii() or any(ord(c) <= 0x20 or ord(c) == 0x7F for c in url):
        raise Refused(400, NOT_AN_ADDRESS)
    try:
        parts = urlsplit(url)
        port = parts.port
        host = parts.hostname
    except ValueError:
        raise Refused(400, NOT_AN_ADDRESS)
    scheme = parts.scheme.lower()
    if scheme not in PORTS or not host:
        raise Refused(400, NOT_AN_ADDRESS)
    if parts.username is not None or parts.password is not None:
        raise Refused(400, NOT_ALLOWED)
    if port is not None and port != PORTS[scheme]:
        raise Refused(400, NOT_ALLOWED)
    host = host.lower().rstrip(".")
    if not _HOST_NAME_RE.fullmatch(host):
        # Not a name and not an IPv4 address: an IPv6 address, or something
        # only some parsers would read as a host.
        raise Refused(400, NOT_ALLOWED)
    last_label = host.rsplit(".", 1)[-1]
    if last_label.isdigit() or last_label.startswith("0x"):
        # A host that ends in a number is an address, and an address is
        # written one way: four decimal numbers. Other spellings (one
        # number, octal, hexadecimal, fewer parts) are read differently by
        # different resolvers, so none of them is taken.
        try:
            ipaddress.IPv4Address(host)
        except ValueError:
            raise Refused(400, NOT_ALLOWED)
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    return _Target(scheme, host, path)


def _is_public(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return ip.version == 4 and ip.is_global and not ip.is_multicast


async def _resolve(host: str) -> List[str]:
    """The IPv4 addresses a host name resolves to (or the address itself)."""
    try:
        ipaddress.ip_address(host)
        return [host]
    except ValueError:
        pass
    loop = asyncio.get_running_loop()
    try:
        found = await loop.getaddrinfo(host, None, family=socket.AF_INET, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError, OSError):
        return []
    return list(dict.fromkeys(info[4][0] for info in found))


async def public_address_of(host: str) -> str:
    """One public address of ``host`` to connect to. Refused if it has none,
    or if any address it resolves to is not public."""
    addresses = await _resolve(host)
    if not addresses:
        raise Refused(400, NOT_FOUND)
    if not all(_is_public(address) for address in addresses):
        raise Refused(400, NOT_ALLOWED)
    return addresses[0]


async def _download(target: _Target) -> bytes:
    address = await public_address_of(target.host)
    limit = config.IMAGE_FETCH_MAX_BYTES
    timeout = httpx.Timeout(config.IMAGE_FETCH_SECONDS, connect=min(5.0, config.IMAGE_FETCH_SECONDS))
    async with httpx.AsyncClient(
        timeout=timeout, follow_redirects=False, trust_env=False, transport=_transport,
    ) as client:
        request = client.build_request(
            "GET",
            f"{target.scheme}://{address}{target.path}",
            headers={
                # The site is named here and (on https) in the handshake;
                # the connection itself goes to the address that was checked.
                "Host": target.host,
                "User-Agent": f"Breakside/1.0 (team icon fetcher; +{config.APP_ORIGIN})",
                "Accept": "image/png, image/jpeg, image/gif, image/webp",
                "Accept-Encoding": "identity",
            },
            extensions={"sni_hostname": target.host},
        )
        response = await client.send(request, stream=True)
        try:
            if 300 <= response.status_code < 400:
                raise Refused(400, MOVED)
            if response.status_code != 200:
                raise Refused(400, NOT_FOUND)
            if response.headers.get("content-encoding", "identity").strip().lower() not in ("", "identity"):
                raise Refused(400, NOT_A_PICTURE)
            if not response.headers.get("content-type", "").strip().lower().startswith("image/"):
                raise Refused(400, NOT_A_PICTURE)
            announced = response.headers.get("content-length")
            if announced is not None:
                if not announced.strip().isdigit():
                    raise Refused(400, NOT_A_PICTURE)
                if int(announced.strip()[:20]) > limit:
                    raise Refused(400, TOO_LARGE)
            pieces = []
            taken = 0
            async for piece in response.aiter_raw():
                taken += len(piece)
                if taken > limit:
                    raise Refused(400, TOO_LARGE)
                pieces.append(piece)
            return b"".join(pieces)
        finally:
            await response.aclose()


def make_icon(data: bytes) -> str:
    """An icon of a downloaded picture, as an inline PNG. Runs on a worker
    thread: decoding and resizing are the slow part."""
    try:
        from PIL import Image
    except ImportError:
        raise Refused(503, NOT_AVAILABLE)

    try:
        with Image.open(BytesIO(data), formats=FORMATS) as picture:
            width, height = picture.size
            if width < 1 or height < 1 or width * height > config.IMAGE_MAX_PIXELS:
                raise Refused(400, TOO_LARGE)
            # A JPEG can be decoded at a fraction of its size; nothing else
            # can, and for those this does nothing.
            picture.draft("RGB", (ICON_SIDE, ICON_SIDE))
            # Keep transparency where the picture has it.
            if picture.mode in ("RGBA", "LA") or (picture.mode == "P" and "transparency" in picture.info):
                mode = "RGBA"
            else:
                mode = "RGB"
            # The full-size picture is held once, or twice while its colours
            # are converted, and only until the small one is made.
            icon = picture if picture.mode == mode else picture.convert(mode)
            width, height = icon.size
            if width > ICON_SIDE or height > ICON_SIDE:
                if width > height:
                    size = (ICON_SIDE, max(1, int(height * ICON_SIDE / width)))
                else:
                    size = (max(1, int(width * ICON_SIDE / height)), ICON_SIDE)
                icon = icon.resize(size, Image.Resampling.LANCZOS)
            elif icon is picture:
                icon = picture.copy()
        output = BytesIO()
        icon.save(output, format="PNG", optimize=True)
    except Refused:
        raise
    except Image.DecompressionBombError:
        raise Refused(400, TOO_LARGE)
    except Exception as failure:
        # Whatever the image library says of a file it cannot read, the
        # answer is the same; the log gets the kind of fault and no more
        # (its text can quote the file).
        logger.info("A fetched file could not be made into an icon (%s)", type(failure).__name__)
        raise Refused(400, NOT_A_PICTURE)
    return "data:image/png;base64," + base64.b64encode(output.getvalue()).decode("ascii")


async def icon_from(url: Any) -> str:
    """The icon for the picture at ``url``, as an inline PNG, or ``Refused``."""
    global _under_way
    target = parse_address(url)
    if _under_way >= config.IMAGE_FETCH_CONCURRENCY:
        raise Refused(503, BUSY, {"Retry-After": "5"})
    _under_way += 1
    try:
        try:
            async with asyncio.timeout(config.IMAGE_FETCH_SECONDS):
                data = await _download(target)
        except Refused:
            raise
        except (TimeoutError, httpx.TimeoutException):
            raise Refused(408, TOO_SLOW)
        except (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError) as failure:
            # Could not connect, the far side broke off, its certificate is
            # not the site's, or the address was one the client would not
            # send. The log gets the kind of fault, not its text, which can
            # quote the address.
            logger.info("A picture could not be fetched (%s)", type(failure).__name__)
            raise Refused(400, NOT_FOUND)
        return await run_in_threadpool(make_icon, data)
    finally:
        _under_way -= 1
