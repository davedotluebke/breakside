"""
One errand for a team icon: fetch a picture from an address a signed-in user
gave, and make an icon of it.

The errand goes to an address of someone else's choosing and decodes what
comes back. How fast the far side talks, and how long a decoder works on a
file, are not ours to decide. So this file is a program of its own:
image_errand.py starts one for each errand, hands it the address and the
limits, and ends it when its time is up (POST /api/proxy-image). Nothing of
the server's is imported here, and every limit comes with the order; each is
one setting in config.py.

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
at the size limit; a size announced as larger is refused before a byte is
read. It is asked for uncompressed and refused if it comes compressed
anyway, so the count is of the bytes that arrive. The process has a fixed
time from its start to its end, decoding included, and the system ends it
then whatever it is doing; it has a bound on memory and writes no file.

**What it decodes.** PNG, JPEG, GIF and WebP, and nothing else the image
library could read. A picture with more pixels than the limit is refused
from its header, before it is decoded. Without the image library the answer
is "not available": the server never hands back bytes it has not decoded
and encoded again itself. The icon is made from the decoded pixels alone;
what else a file carries (a colour profile, notes, a preview) stays behind.

**What it says.** An icon, or one of a few fixed sentences. Nothing of what
the far side sent, and nothing of an error's own text, goes into an answer.
"""
import asyncio
import base64
import ipaddress
import json
import math
import re
import signal
import socket
import sys
from dataclasses import dataclass
from io import BytesIO
from typing import Any, List, Optional
from urllib.parse import urlsplit

try:
    import httpx
except ImportError:  # the program finds only what is installed with its interpreter
    httpx = None

# The longest side of an icon, in pixels.
ICON_SIDE = 256
# What may be decoded. Passed to the image library, which then tries no
# other decoder whatever the bytes look like.
FORMATS = ("PNG", "JPEG", "GIF", "WEBP")
MAX_URL_CHARS = 2000
PORTS = {"http": 80, "https": 443}
_HOST_NAME_RE = re.compile(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?")

# Addresses the interpreter's own table has called public or not depending
# on its version (it changed in 3.12.4). None of them is a web site.
_NEVER_PUBLIC = (ipaddress.ip_network("192.0.0.0/24"),)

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
SENTENCES = frozenset({
    NOT_AN_ADDRESS, NOT_ALLOWED, NOT_FOUND, MOVED, NOT_A_PICTURE, TOO_LARGE, TOO_SLOW, BUSY,
    NOT_AVAILABLE,
})


class Refused(Exception):
    """A picture that is not fetched or not made into an icon: the HTTP
    status, one of the sentences above, and any headers for the answer.
    ``fault`` is for the log: the kind of error behind it, never its text."""

    def __init__(self, status: int, detail: str, headers: Optional[dict] = None,
                 fault: Optional[str] = None):
        super().__init__(detail)
        self.status = status
        self.detail = detail
        self.headers = headers
        self.fault = fault


@dataclass(frozen=True)
class Limits:
    """What one errand may use, and the name it gives itself."""
    seconds: float          # from the start of the process to its end
    max_bytes: int          # of the picture as it arrives
    max_pixels: int         # of the picture as its header announces it
    max_memory: int         # bytes the process may hold
    user_agent: str


# For tests: a transport (``httpx.AsyncBaseTransport``) to answer in place
# of the network.
_transport: Any = None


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
        if not _is_public(host):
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
    return (ip.version == 4 and ip.is_global and not ip.is_multicast
            and not any(ip in network for network in _NEVER_PUBLIC))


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
    or if any address it resolves to is not public; the answer is the same
    for both."""
    addresses = await _resolve(host)
    if not addresses or not all(_is_public(address) for address in addresses):
        raise Refused(400, NOT_FOUND)
    return addresses[0]


async def _download(target: _Target, limits: Limits) -> bytes:
    address = await public_address_of(target.host)
    timeout = httpx.Timeout(limits.seconds, connect=min(5.0, limits.seconds))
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
                "User-Agent": limits.user_agent,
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
                if int(announced.strip()[:20]) > limits.max_bytes:
                    raise Refused(400, TOO_LARGE)
            taken = bytearray()
            async for piece in response.aiter_raw():
                if len(taken) + len(piece) > limits.max_bytes:
                    raise Refused(400, TOO_LARGE)
                taken += piece
            return bytes(taken)
        finally:
            await response.aclose()


def _from_16_bits(picture, Image):
    """A grey picture of 16 bits a pixel as one of 8, with its clear value,
    if it names one, as transparency. (The library's own conversion cuts
    every value above 255 off instead of scaling it.)"""
    deep = picture.convert("I")
    grey = deep.point([value >> 8 for value in range(65536)], "L")
    clear = picture.info.get("transparency")
    if not isinstance(clear, int):
        return grey
    return Image.merge("LA", (grey, deep.point([0 if value == clear else 255 for value in range(65536)], "L")))


def make_icon(data: bytes, max_pixels: int) -> str:
    """An icon of a downloaded picture, as an inline PNG."""
    try:
        from PIL import Image
    except ImportError as failure:
        raise Refused(503, NOT_AVAILABLE, fault=type(failure).__name__)

    try:
        with Image.open(BytesIO(data), formats=FORMATS) as picture:
            width, height = picture.size
            if width < 1 or height < 1 or width * height > max_pixels:
                raise Refused(400, TOO_LARGE)
            # A JPEG can be decoded at a fraction of its size; nothing else
            # can, and for those this does nothing.
            picture.draft("RGB", (ICON_SIDE, ICON_SIDE))
            icon = _from_16_bits(picture, Image) if picture.mode.startswith("I") else picture
            # Keep transparency where the picture has it: in its pixels, or
            # as one colour that counts as clear.
            clear = icon.mode in ("RGBA", "LA", "PA") or (icon is picture and "transparency" in picture.info)
            mode = "RGBA" if clear else "RGB"
            # The full-size picture is held once, or a few times over while
            # its colours are converted, and only until the small one is made.
            icon = icon if icon.mode == mode else icon.convert(mode)
            width, height = icon.size
            if width > ICON_SIDE or height > ICON_SIDE:
                if width > height:
                    size = (ICON_SIDE, max(1, int(height * ICON_SIDE / width)))
                else:
                    size = (max(1, int(width * ICON_SIDE / height)), ICON_SIDE)
                icon = icon.resize(size, Image.Resampling.LANCZOS)
            # A new picture of the pixels and nothing else: the library would
            # write some of what the file carried beside them into the icon.
            icon = Image.frombytes(mode, icon.size, icon.tobytes())
        output = BytesIO()
        icon.save(output, format="PNG", optimize=True)
    except Refused:
        raise
    except (Image.DecompressionBombError, MemoryError) as failure:
        raise Refused(400, TOO_LARGE, fault=type(failure).__name__)
    except Exception as failure:
        # Whatever the image library says of a file it cannot read, the
        # answer is the same.
        raise Refused(400, NOT_A_PICTURE, fault=type(failure).__name__)
    return "data:image/png;base64," + base64.b64encode(output.getvalue()).decode("ascii")


async def errand(url: Any, limits: Limits) -> str:
    """The icon for the picture at ``url``, as an inline PNG, or ``Refused``.
    The time as a whole is the process's to keep (``_bound_this_process``)."""
    target = parse_address(url)
    if httpx is None:
        raise Refused(503, NOT_AVAILABLE, fault="ImportError")
    try:
        data = await _download(target, limits)
    except Refused:
        raise
    except (TimeoutError, httpx.TimeoutException) as failure:
        raise Refused(504, TOO_SLOW, fault=type(failure).__name__)
    except Exception as failure:
        # Could not connect, the far side broke off or does not speak HTTP,
        # its certificate is not the site's, or the address was one the
        # client would not send.
        raise Refused(400, NOT_FOUND, fault=type(failure).__name__)
    return make_icon(data, limits.max_pixels)


def answer_to(order: dict) -> dict:
    """What the program writes for what it read: ``icon``, or the ``status``
    and ``detail`` of a refusal and the kind of ``fault`` behind it."""
    try:
        return {"icon": asyncio.run(errand(order["url"], Limits(**order["limits"])))}
    except Refused as refused:
        return {"status": refused.status, "detail": refused.detail, "fault": refused.fault}
    except Exception as failure:
        # What a far side or a picture can cause is caught where it is dealt
        # with. This is the program's own.
        return {"status": 503, "detail": NOT_AVAILABLE, "fault": type(failure).__name__}


def _bound_this_process(limits: Limits) -> None:
    """Limits the system itself keeps, whatever this process is busy with: a
    decoder deep in a file, or a far side that never stops talking."""
    import resource

    # At the time limit the system ends the process. This is its own clock,
    # so it holds too if the server that started it is no longer there.
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    signal.setitimer(signal.ITIMER_REAL, limits.seconds)
    for what, most in (
        (resource.RLIMIT_CPU, math.ceil(limits.seconds) + 1),
        (resource.RLIMIT_DATA, limits.max_memory),
        (resource.RLIMIT_FSIZE, 0),
        (resource.RLIMIT_CORE, 0),
    ):
        try:
            resource.setrlimit(what, (most, most))
        except (ValueError, OSError):
            pass        # this system does not know the limit, or keeps a lower one


def main() -> None:
    order = json.loads(sys.stdin.buffer.read())
    _bound_this_process(Limits(**order["limits"]))
    sys.stdout.buffer.write(json.dumps(answer_to(order)).encode("ascii"))


if __name__ == "__main__":
    main()
