"""
The team-icon fetcher (image_fetch.py, POST /api/proxy-image).

An errand goes to an address a user chose and decodes what comes back.
These tests pin where it will go, how much it will take, what it will decode
and what it says, with a stand-in for the network: nothing here leaves the
machine. The process an errand runs in, and its time, are in
test_image_errand.py.

Run: cd breakside_server && python -m pytest test_image_fetch.py -v
"""
import asyncio
import base64
import json
import struct
import time
import zlib
from dataclasses import replace
from io import BytesIO

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image, features

import config
import image_errand
import image_fetch
from image_fetch import (
    BUSY, MOVED, NOT_A_PICTURE, NOT_ALLOWED, NOT_AN_ADDRESS, NOT_AVAILABLE, NOT_FOUND,
    SENTENCES, TOO_LARGE, TOO_SLOW, Limits, Refused,
)

COACH = {"id": "icon-coach", "email": "coach@test", "role": "authenticated"}
PUBLIC = "93.184.216.34"
MIB = 1024 * 1024
LIMITS = Limits(seconds=15, max_bytes=5 * MIB, max_pixels=16_000_000, max_memory=512 * MIB,
                user_agent="Breakside/1.0 (a test)")


def picture(width=40, height=30, mode="RGB", fmt="PNG", **save):
    image = Image.new(mode, (width, height), 0 if mode in ("P", "L", "1") else (200, 30, 30, 128)[:len(mode)])
    out = BytesIO()
    image.save(out, format=fmt, **save)
    return out.getvalue()


def png_claiming(width, height):
    """A PNG whose header announces a size, with no picture data to match."""
    def chunk(kind, body):
        return (struct.pack(">I", len(body)) + kind + body
                + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF))
    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(b"\x00")) + chunk(b"IEND", b""))


def decoded(data_url):
    assert data_url.startswith("data:image/png;base64,")
    image = Image.open(BytesIO(base64.b64decode(data_url.split(",", 1)[1])))
    assert image.format == "PNG"
    return image


class Network:
    """What stands in for the network: it answers every request with what a
    test set, and keeps the requests it was sent."""

    def __init__(self):
        self.requests = []
        self.status = 200
        self.headers = {"content-type": "image/png"}
        self.body = picture()
        self.pieces = None          # an iterable of byte pieces, in place of body
        self.pulled = 0
        self.fault = None           # an exception to raise in place of an answer
        self.hold = None            # an asyncio.Event to wait for before answering
        self.resolved = []
        self.addresses = [PUBLIC]

    async def resolve(self, host):
        self.resolved.append(host)
        return list(self.addresses)

    async def handle(self, request):
        self.requests.append(request)
        if self.hold is not None:
            await self.hold.wait()
        if self.fault is not None:
            raise self.fault

        # Always as a stream that has not been read, as the network gives it.
        network = self
        pieces = [self.body] if self.pieces is None else self.pieces

        class Pieces(httpx.AsyncByteStream):
            async def __aiter__(self):
                for piece in pieces:
                    network.pulled += 1
                    yield piece

        return httpx.Response(self.status, headers=self.headers, stream=Pieces())


@pytest.fixture
def network(monkeypatch):
    net = Network()
    monkeypatch.setattr(image_fetch, "_transport", httpx.MockTransport(net.handle))
    monkeypatch.setattr(image_fetch, "_resolve", net.resolve)
    return net


def fetch(url, **limits):
    return asyncio.run(image_fetch.errand(url, replace(LIMITS, **limits)))


def refusal(url, **limits):
    with pytest.raises(Refused) as caught:
        fetch(url, **limits)
    assert caught.value.detail in SENTENCES
    return caught.value


# =============================================================================
# Where it goes
# =============================================================================

class TestAddresses:
    @pytest.mark.parametrize("url", [
        7, 7.5, True, None, ["http://example.com/x.png"], {"url": "http://example.com/x.png"}, "",
        "ftp://example.com/x.png", "file:///etc/hostname", "javascript:alert(1)", "data:image/png;base64,AAAA",
        "//example.com/x.png", "example.com/x.png", "http:///x.png", "http://", "gopher://example.com/",
        "http://example.com/a b.png", "http://example.com/x.png\r\nX-Injected: 1", "http://example.com/\tx",
        " http://example.com/x.png", "http://ex\u00e4mple.com/x.png", "http://example.com/\u00e9.png",
        "http://example.com:99999/x.png", "http://example.com:port/x.png",
        "http://example.com/" + "a" * 2000,
    ], ids=lambda value: None)
    def test_what_is_not_a_plain_web_address_is_refused(self, network, url):
        refused = refusal(url)
        assert (refused.status, refused.detail) == (400, NOT_AN_ADDRESS)
        assert network.requests == [] and network.resolved == []

    @pytest.mark.parametrize("url", [
        "http://user:secret@example.com/x.png", "http://user@example.com/x.png", "https://:pw@example.com/",
        "http://example.com:8080/x.png", "http://example.com:8000/api", "https://example.com:80/x.png",
        "http://example.com:443/x.png", "http://example.com:22/", "https://example.com:8443/x.png",
        "http://[::1]/x.png", "http://[2001:db8::1]/x.png", "http://[::ffff:10.0.0.1]/x.png",
        "http://exa_mple.com/x.png", "http://-example.com/x.png", "http://example.com-/x.png",
        "http://exa%6dple.com/x.png", "http://example.com\\@internal/x.png",
        "http://2130706433/x.png", "http://0x7f000001/x.png", "http://0x7f.1/x.png",
        "http://0177.0.0.1/x.png", "http://127.1/x.png", "http://0/x.png", "http://1.2.3/x.png",
        "http://010.0.0.1/x.png", "http://93.184.216.034/x.png", "http://example.123/x.png",
        "http://1.2.3.4.5/x.png", "http://256.1.1.1/x.png",
        "http://127.0.0.1/x.png", "http://0.0.0.0/x.png", "http://169.254.169.254/x.png",
        "http://10.0.0.5/i.png", "http://192.168.0.1/x.png", "http://224.0.0.1/x.png",
    ])
    def test_an_address_with_a_user_name_another_port_or_an_odd_host_is_refused(self, network, url):
        refused = refusal(url)
        assert (refused.status, refused.detail) == (400, NOT_ALLOWED)
        assert network.requests == [] and network.resolved == []

    @pytest.mark.parametrize("url,scheme,host,path", [
        ("http://example.com", "http", "example.com", "/"),
        ("https://Example.COM:443/a/b.png?x=1&y=2", "https", "example.com", "/a/b.png?x=1&y=2"),
        ("http://example.com:80/x.png", "http", "example.com", "/x.png"),
        ("http://example.com./x.png", "http", "example.com", "/x.png"),
        ("HTTPS://cdn.example.com/x.png#top", "https", "cdn.example.com", "/x.png"),
        ("http://93.184.216.34/x.png", "http", "93.184.216.34", "/x.png"),
    ])
    def test_a_plain_address_is_taken_apart(self, url, scheme, host, path):
        target = image_fetch.parse_address(url)
        assert (target.scheme, target.host, target.path) == (scheme, host, path)

    @pytest.mark.parametrize("address", [
        "127.0.0.1", "127.8.8.8", "10.0.0.5", "172.16.0.1", "172.31.255.255", "192.168.1.1",
        "169.254.169.254", "169.254.0.1", "100.64.0.1", "0.0.0.0", "224.0.0.1", "239.255.255.250",
        "240.0.0.1", "255.255.255.255", "198.18.0.1", "192.0.2.1", "203.0.113.5",
        "192.0.0.1", "192.0.0.8", "192.0.0.9", "192.0.0.10", "192.0.0.255",
        "::1", "fe80::1", "fc00::1", "2001:4860:4860::8888", "::ffff:8.8.8.8", "not an address", "",
    ])
    def test_an_address_that_is_not_public_is_not_public(self, address):
        assert image_fetch._is_public(address) is False

    @pytest.mark.parametrize("address", ["8.8.8.8", "1.1.1.1", "93.184.216.34", "151.101.1.140"])
    def test_a_public_address_is_public(self, address):
        assert image_fetch._is_public(address) is True

    @pytest.mark.parametrize("addresses", [
        ["127.0.0.1"], ["169.254.169.254"], ["10.0.0.5"], ["93.184.216.34", "10.0.0.5"],
        ["10.0.0.5", "93.184.216.34"], ["93.184.216.34", "224.0.0.1"], ["::1"],
    ])
    def test_a_name_with_any_address_that_is_not_public_is_refused(self, network, addresses):
        """In the words for a name that does not exist."""
        network.addresses = addresses
        refused = refusal("http://example.com/x.png")
        assert (refused.status, refused.detail) == (400, NOT_FOUND)
        assert network.requests == []

    def test_a_name_that_does_not_resolve_is_refused(self, network):
        network.addresses = []
        refused = refusal("http://example.com/x.png")
        assert (refused.status, refused.detail) == (400, NOT_FOUND)
        assert network.requests == []

    @pytest.mark.parametrize("url", [
        "http://localhost/x.png", "http://127.0.0.1/x.png", "http://0.0.0.0/x.png",
        "http://169.254.169.254/latest/meta-data/", "http://10.0.0.5/i.png",
        "http://192.168.0.1/x.png", "http://localhost.localdomain/x.png",
    ])
    def test_this_machine_and_its_neighbours_are_refused(self, monkeypatch, url):
        """With the real lookup (these names and addresses need no network):
        the answer is no, or the name is not known here at all."""
        monkeypatch.setattr(image_fetch, "_transport", httpx.MockTransport(
            lambda request: pytest.fail("a request was sent")))
        refused = refusal(url)
        assert refused.status == 400 and refused.detail in (NOT_ALLOWED, NOT_FOUND)

    def test_the_request_goes_to_the_address_that_was_checked(self, network):
        network.addresses = ["93.184.216.34", "151.101.1.140"]
        fetch("https://Example.com/logos/team.png?size=large")
        assert network.resolved == ["example.com"], "the name is looked up once"
        [request] = network.requests
        assert str(request.url) == "https://93.184.216.34/logos/team.png?size=large"
        assert request.headers["host"] == "example.com"
        assert request.extensions["sni_hostname"] == "example.com"
        assert request.headers["accept-encoding"] == "identity"
        assert request.headers["user-agent"] == LIMITS.user_agent
        assert "authorization" not in request.headers and "cookie" not in request.headers

    @pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
    def test_a_redirect_is_not_followed(self, network, status):
        network.status = status
        network.headers = {"location": "http://169.254.169.254/latest/meta-data/", "content-type": "image/png"}
        refused = refusal("http://example.com/x.png")
        assert (refused.status, refused.detail) == (400, MOVED)
        assert len(network.requests) == 1


# =============================================================================
# How much it takes
# =============================================================================

class TestHowMuch:
    @pytest.mark.parametrize("status", [201, 204, 206, 401, 403, 404, 410, 429, 500, 503])
    def test_any_answer_but_200_is_no_picture(self, network, status):
        network.status = status
        network.pieces = [picture()]
        assert refusal("http://example.com/x.png").detail == NOT_FOUND
        assert network.pulled == 0

    @pytest.mark.parametrize("headers", [
        {}, {"content-type": "text/html"}, {"content-type": "application/octet-stream"},
        {"content-type": "text/html; <script>alert(1)</script>"},
        {"content-type": "image/png", "content-encoding": "gzip"},
        {"content-type": "image/png", "content-encoding": "br"},
        {"content-type": "image/png", "content-encoding": "deflate, gzip"},
    ], ids=lambda value: None)
    def test_what_is_not_announced_as_a_plain_picture_is_refused_unread(self, network, headers):
        network.headers = headers
        network.pieces = [picture()]
        refused = refusal("http://example.com/x.png")
        assert (refused.status, refused.detail) == (400, NOT_A_PICTURE)
        assert network.pulled == 0

    def test_a_size_announced_over_the_limit_is_refused_unread(self, network):
        network.headers = {"content-type": "image/png", "content-length": str(LIMITS.max_bytes + 1)}
        network.pieces = [b"x" * 1024] * 10
        refused = refusal("http://example.com/x.png")
        assert (refused.status, refused.detail) == (400, TOO_LARGE)
        assert network.pulled == 0

    @pytest.mark.parametrize("length", ["abc", "-5", "1e3", "12 34", ""])
    def test_a_size_that_is_not_a_number_is_refused_unread(self, network, length):
        network.headers = {"content-type": "image/png", "content-length": length}
        network.pieces = [picture()]
        assert refusal("http://example.com/x.png").detail == NOT_A_PICTURE
        assert network.pulled == 0

    def test_reading_stops_at_the_limit_when_no_size_was_announced(self, network):
        network.pieces = (b"x" * MIB for _ in range(10_000))
        refused = refusal("http://example.com/x.png", max_bytes=3 * MIB)
        assert (refused.status, refused.detail) == (400, TOO_LARGE)
        assert network.pulled == 4, "one piece past the limit, and no more"

    def test_a_picture_of_exactly_the_limit_is_taken(self, network):
        body = picture(64, 64)
        network.body = body
        assert decoded(fetch("http://example.com/x.png", max_bytes=len(body))).size == (64, 64)
        network.headers = {"content-type": "image/png"}
        network.pieces = [body]
        assert refusal("http://example.com/x.png", max_bytes=len(body) - 1).detail == TOO_LARGE

    def test_a_picture_in_many_small_pieces_is_put_together(self, network):
        body = picture(64, 64)
        network.pieces = [body[i:i + 1] for i in range(len(body))]
        assert decoded(fetch("http://example.com/x.png")).size == (64, 64)

    def test_a_far_side_that_times_out_is_too_slow(self, network):
        network.fault = httpx.ReadTimeout("slow")
        refused = refusal("http://example.com/x.png")
        assert (refused.status, refused.detail, refused.fault) == (504, TOO_SLOW, "ReadTimeout")

    @pytest.mark.parametrize("fault", [
        httpx.ConnectError("refused"), httpx.RemoteProtocolError("broke off"),
        httpx.ReadError("reset"), OSError("no route"), httpx.InvalidURL("bad"),
        AttributeError("not a kind of fault anybody planned for"),
    ], ids=lambda fault: type(fault).__name__)
    def test_a_connection_that_fails_gives_no_picture(self, network, fault):
        network.fault = fault
        refused = refusal("http://example.com/x.png")
        assert (refused.status, refused.detail, refused.fault) == (400, NOT_FOUND, type(fault).__name__)


# =============================================================================
# What it decodes
# =============================================================================

class TestPictures:
    @pytest.mark.parametrize("size,expected", [
        ((40, 30), (40, 30)), ((256, 256), (256, 256)), ((1000, 500), (256, 128)),
        ((500, 1000), (128, 256)), ((300, 300), (256, 256)), ((3000, 1), (256, 1)),
        ((1, 3000), (1, 256)), ((1, 1), (1, 1)), ((257, 10), (256, 9)),
    ])
    def test_an_icon_is_at_most_256_pixels_a_side(self, network, size, expected):
        network.body = picture(*size)
        assert decoded(fetch("http://example.com/x.png")).size == expected

    @pytest.mark.parametrize("fmt,mode,content_type", [
        ("PNG", "RGB", "image/png"), ("PNG", "RGBA", "image/png"), ("PNG", "L", "image/png"),
        ("PNG", "P", "image/png"), ("JPEG", "RGB", "image/jpeg"), ("JPEG", "L", "image/jpeg"),
        ("JPEG", "CMYK", "image/jpeg"), ("GIF", "P", "image/gif"), ("WEBP", "RGB", "image/webp"),
        ("WEBP", "RGBA", "image/webp"),
    ])
    def test_the_four_formats_are_decoded(self, network, fmt, mode, content_type):
        if fmt == "WEBP" and not features.check("webp"):
            pytest.skip("this image library was built without WebP")
        network.body = picture(600, 400, mode, fmt)
        network.headers = {"content-type": content_type}
        icon = decoded(fetch("http://example.com/x"))
        assert icon.size == (256, 170)
        assert icon.mode == ("RGBA" if mode == "RGBA" else "RGB")

    def test_transparency_is_kept(self, network):
        out = BytesIO()
        Image.new("P", (20, 20), 0).save(out, format="PNG", transparency=0)
        network.body = out.getvalue()
        assert decoded(fetch("http://example.com/x.png")).mode == "RGBA"
        network.body = picture(20, 20, "LA")
        assert decoded(fetch("http://example.com/x.png")).mode == "RGBA"

    def test_one_colour_that_counts_as_clear_is_clear_in_the_icon(self, network):
        """A logo saved with its background colour named as transparent."""
        logo = Image.new("RGB", (400, 400), (255, 255, 255))
        logo.paste((200, 30, 30), (100, 100, 300, 300))
        out = BytesIO()
        logo.save(out, format="PNG", transparency=(255, 255, 255))
        network.body = out.getvalue()
        icon = decoded(fetch("http://example.com/x.png"))
        assert icon.mode == "RGBA"
        assert icon.getpixel((5, 5))[3] == 0
        assert icon.getpixel((128, 128)) == (200, 30, 30, 255)

    @pytest.mark.parametrize("clear", [None, 65535], ids=["nothing clear", "white is clear"])
    @pytest.mark.parametrize("size", [(40, 40), (600, 600)], ids=["small", "resized"])
    def test_a_grey_picture_of_16_bits_keeps_its_greys(self, network, size, clear):
        """Black, middle grey and white in three bands. Cut to 8 bits instead
        of scaled, all but the black would be white."""
        width, height = size
        band = b"".join(struct.pack("<H", value) * height for value in (0, 32768, 65535))
        third = Image.frombytes("I;16", (height, 3), band).resize((height, height - height % 3), Image.Resampling.NEAREST)
        out = BytesIO()
        third.save(out, format="PNG", **({} if clear is None else {"transparency": clear}))
        assert Image.open(BytesIO(out.getvalue())).mode.startswith("I"), "this is a picture of 16 bits"
        network.body = out.getvalue()
        icon = decoded(fetch("http://example.com/x.png"))
        at = [icon.getpixel((icon.width // 2, icon.height * part // 6)) for part in (1, 3, 5)]
        assert [pixel[:3] for pixel in at[:2]] == [(0, 0, 0), (128, 128, 128)]
        if clear is None:
            assert icon.mode == "RGB" and at[2] == (255, 255, 255)
        else:
            assert icon.mode == "RGBA" and [pixel[3] for pixel in at] == [255, 255, 0]

    @pytest.mark.parametrize("fmt", ["PNG", "JPEG", "WEBP"])
    @pytest.mark.parametrize("size", [(40, 40), (600, 400)], ids=["small", "resized"])
    def test_only_the_pixels_go_into_the_icon(self, network, fmt, size):
        """A file can carry a colour profile, notes and a preview beside its
        pixels, some of them large. None of it is in the icon."""
        if fmt == "WEBP" and not features.check("webp"):
            pytest.skip("this image library was built without WebP")
        marker = b"MARKER-7f3a"
        exif = Image.Exif()
        exif[0x010E] = marker.decode()
        extra = {"icc_profile": marker * 5000, "exif": exif.tobytes()}
        if fmt == "JPEG":
            extra["comment"] = marker
        network.body = picture(*size, fmt=fmt, **extra)
        assert marker in network.body or fmt == "PNG", "the file carries it (a PNG packs it)"
        icon = fetch("http://example.com/x")
        plain = picture(*size, fmt=fmt)
        network.body = plain
        assert icon == fetch("http://example.com/x"), "the same icon as without any of it"
        assert not {"icc_profile", "exif"} & set(decoded(icon).info)

    @pytest.mark.parametrize("fmt", ["BMP", "TIFF", "ICO", "PPM", "TGA", "PCX", "ICNS", "DDS"])
    def test_a_format_off_the_list_is_not_decoded_whatever_it_is_called(self, network, fmt):
        network.body = picture(64, 64, "RGB", fmt)
        for content_type in ("image/png", "image/" + fmt.lower()):
            network.headers = {"content-type": content_type}
            refused = refusal("http://example.com/x.png")
            assert (refused.status, refused.detail) == (400, NOT_A_PICTURE)

    @pytest.mark.parametrize("body", [
        b"", b"\x00" * 100, b"<svg xmlns='http://www.w3.org/2000/svg'/>", b"GIF89a",
        b"\x89PNG\r\n\x1a\n", picture()[:40], picture(fmt="JPEG")[:60], b"%PDF-1.4",
        b"<html><script>alert(1)</script></html>",
    ], ids=lambda value: None)
    def test_what_does_not_decode_is_no_picture(self, network, body):
        network.body = body
        refused = refusal("http://example.com/x.png")
        assert (refused.status, refused.detail) == (400, NOT_A_PICTURE)

    def test_a_picture_with_too_many_pixels_is_refused_from_its_header(self, network):
        network.body = picture(1000, 1000)
        assert decoded(fetch("http://example.com/x.png", max_pixels=1_000_000)).size == (256, 256)
        network.body = picture(1001, 1000)
        refused = refusal("http://example.com/x.png", max_pixels=1_000_000)
        assert (refused.status, refused.detail) == (400, TOO_LARGE)

    @pytest.mark.filterwarnings("ignore::PIL.Image.DecompressionBombWarning")
    @pytest.mark.parametrize("size", [
        (6000, 6000), (10000, 9000), (60000, 60000), (2 ** 31 - 1, 2 ** 31 - 1), (20000, 1000)])
    def test_a_header_that_announces_a_huge_picture_is_refused_quickly(self, network, size):
        network.body = png_claiming(*size)
        started = time.monotonic()
        refused = refusal("http://example.com/x.png")
        assert (refused.status, refused.detail) == (400, TOO_LARGE)
        assert time.monotonic() - started < 2, "nothing of that size was decoded"

    def test_a_picture_there_is_no_memory_for_is_too_large(self, network, monkeypatch):
        def full(*_args, **_kwargs):
            raise MemoryError()
        monkeypatch.setattr(Image.Image, "resize", full)
        network.body = picture(600, 400)
        refused = refusal("http://example.com/x.png")
        assert (refused.status, refused.detail) == (400, TOO_LARGE)

    def test_the_default_limits(self):
        assert config.IMAGE_MAX_PIXELS == 16_000_000
        assert config.IMAGE_FETCH_MAX_BYTES == 5 * MIB
        assert config.IMAGE_FETCH_SECONDS == 15
        assert config.IMAGE_FETCH_CONCURRENCY == 2

    def test_without_the_image_library_nothing_is_handed_back(self, network, monkeypatch):
        import sys
        monkeypatch.setitem(sys.modules, "PIL", None)
        refused = refusal("http://example.com/x.png")
        assert (refused.status, refused.detail) == (503, NOT_AVAILABLE)


# =============================================================================
# The route
# =============================================================================

@pytest.fixture
def client(network, monkeypatch):
    """The errand is run in this process, where the stand-in network is."""
    monkeypatch.setattr(image_errand, "_run", lambda order: (
        json.dumps(image_fetch.answer_to(order)).encode("ascii"), 0, False))
    monkeypatch.setenv("BREAKSIDE_AUTH_REQUIRED", "true")
    from main import app
    from auth.jwt_validation import get_current_user, get_optional_user
    app.dependency_overrides[get_current_user] = lambda: COACH
    app.dependency_overrides[get_optional_user] = lambda: COACH
    yield TestClient(app)
    app.dependency_overrides.clear()


class TestTheRoute:
    def test_it_needs_a_signed_in_user(self, client):
        from main import app
        app.dependency_overrides.clear()
        assert client.post("/api/proxy-image", json={"url": "http://example.com/x.png"}).status_code == 401

    def test_a_picture_comes_back_inline(self, client, network):
        network.body = picture(800, 600)
        response = client.post("/api/proxy-image", json={"url": "https://example.com/logo.png"})
        assert response.status_code == 200, response.text
        assert set(response.json()) == {"dataUrl", "originalUrl"}
        assert response.json()["originalUrl"] == "https://example.com/logo.png"
        assert decoded(response.json()["dataUrl"]).size == (256, 192)
        [request] = network.requests
        assert request.headers["user-agent"] == f"Breakside/1.0 (team icon fetcher; +{config.APP_ORIGIN})"

    def test_the_limits_are_the_settings(self, client, network, monkeypatch):
        network.body = picture(100, 100)
        network.pieces = [network.body]
        for name, value, said in (
            ("IMAGE_FETCH_MAX_BYTES", len(network.body) - 1, TOO_LARGE), ("IMAGE_MAX_PIXELS", 9_999, TOO_LARGE),
        ):
            with monkeypatch.context() as patched:
                patched.setattr(config, name, value)
                response = client.post("/api/proxy-image", json={"url": "http://example.com/x.png"})
                assert (response.status_code, response.json()["detail"]) == (400, said), name
        assert client.post("/api/proxy-image", json={"url": "http://example.com/x.png"}).status_code == 200

    def test_a_far_side_that_is_too_slow_is_a_504(self, client, network):
        """Not a 408: a browser may send a request that was answered 408
        again by itself."""
        network.fault = httpx.ConnectTimeout("slow")
        response = client.post("/api/proxy-image", json={"url": "http://example.com/x.png"})
        assert (response.status_code, response.json()["detail"]) == (504, TOO_SLOW)

    @pytest.mark.parametrize("body", [
        {}, {"url": ""}, {"url": None}, {"url": 7}, {"url": True}, {"url": ["http://example.com/x.png"]},
        {"url": {"href": "http://example.com/x.png"}}, {"address": "http://example.com/x.png"},
    ], ids=lambda value: None)
    def test_an_address_that_is_not_text_is_a_400(self, client, network, body):
        response = client.post("/api/proxy-image", json=body)
        assert response.status_code == 400, response.text
        assert network.requests == []

    @pytest.mark.parametrize("body", [[1], "http://example.com/x.png", 7, None])
    def test_a_body_that_is_not_an_object_is_refused(self, client, network, body):
        assert client.post("/api/proxy-image", json=body).status_code in (400, 422)
        assert network.requests == []

    def test_nothing_the_far_side_sent_is_in_the_answer(self, client, network):
        marker = "MARKER-7f3a"
        for headers, body in (
            ({"content-type": "text/html; " + marker}, marker.encode()),
            ({"content-type": "image/png", "x-note": marker}, marker.encode() * 50),
            ({"content-type": "image/png", "content-encoding": marker}, picture()),
        ):
            network.headers, network.body = headers, body
            response = client.post("/api/proxy-image", json={"url": f"http://example.com/{marker}.png"})
            assert response.status_code == 400
            assert response.json()["detail"] in SENTENCES
            assert marker not in response.text
        network.fault = httpx.ConnectError(f"cannot reach {marker}")
        response = client.post("/api/proxy-image", json={"url": "http://example.com/x.png"})
        assert response.json()["detail"] == NOT_FOUND and marker not in response.text

    def test_a_busy_server_says_when_to_come_back(self, client, network, monkeypatch):
        monkeypatch.setattr(image_errand, "_out", {COACH["id"]})
        response = client.post("/api/proxy-image", json={"url": "http://example.com/x.png"})
        assert response.status_code == 503
        assert response.headers["retry-after"] == "5"
        assert response.json()["detail"] == BUSY
        assert network.requests == []

    def test_the_log_does_not_quote_the_address_or_the_file(self, client, network, caplog):
        marker = "MARKER-7f3a"
        network.fault = httpx.ConnectError(f"cannot reach {marker}")
        with caplog.at_level("DEBUG"):
            client.post("/api/proxy-image", json={"url": f"http://example.com/{marker}.png"})
            network.fault = None
            network.body = marker.encode() * 20
            client.post("/api/proxy-image", json={"url": f"http://example.com/{marker}.png"})
        ours = [r.getMessage() for r in caplog.records if r.name == "image_errand"]
        assert ours == ["A team icon could not be made (ConnectError)",
                        "A team icon could not be made (UnidentifiedImageError)"]
        # In the server the request itself is made by another process, so the
        # HTTP client's own line for it is not in this log either
        # (test_image_errand.py looks at the whole log).
