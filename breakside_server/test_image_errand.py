"""
The process a team-icon errand runs in (image_errand.py).

Most of these tests start the real program. Where one has to fetch
something, the program is started through a few lines that send it to a small
server on this machine (which it would refuse by itself); nothing leaves the
machine. What the program will fetch and decode is in test_image_fetch.py.

Where a test bounds a time from above, the bound tells one end from another
that would come much later, and leaves a slow machine many times what it
needs.

Run: cd breakside_server && python -m pytest test_image_errand.py -v
"""
import asyncio
import base64
import datetime
import json
import os
import signal
import socketserver
import ssl
import subprocess
import sys
import textwrap
import threading
import time
from io import BytesIO

import pytest
from PIL import Image

import config
import image_errand
import image_fetch
from image_fetch import (
    BUSY, NOT_A_PICTURE, NOT_ALLOWED, NOT_AN_ADDRESS, NOT_AVAILABLE, NOT_FOUND, TOO_LARGE, TOO_SLOW,
    Refused,
)

ICON = "data:image/png;base64,AAAA"
SAID_ICON = json.dumps({"icon": ICON}).encode("ascii")
MARKER = "MARKER-7f3a"


def png(width=300, height=200):
    out = BytesIO()
    Image.new("RGB", (width, height), (200, 30, 30)).save(out, "PNG")
    return out.getvalue()


# =============================================================================
# A far side on this machine
# =============================================================================

class FarSide(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    block_on_close = False

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Answer)
        self.asked = []
        self.closing = threading.Event()

    @property
    def port(self):
        return self.server_address[1]


class Answer(socketserver.StreamRequestHandler):
    """What it does goes by the path it is asked for."""

    def handle(self):
        lines = []
        while True:
            line = self.rfile.readline()
            if line in (b"\r\n", b""):
                break
            lines.append(line.decode("latin-1").strip())
        if not lines:
            return
        self.server.asked.append(lines)
        try:
            getattr(self, "say_" + lines[0].split(" ")[1].strip("/").split("?")[0].split(".")[0])()
        except OSError:
            pass                                    # the program was ended

    def head(self, *lines):
        self.wfile.write(("\r\n".join(("HTTP/1.1 200 " + MARKER, "Content-Type: image/png") + lines)
                          + "\r\n\r\n").encode())

    def say_picture(self):
        body = png()
        self.head(f"Content-Length: {len(body)}")
        self.wfile.write(body)

    def say_nothing(self):
        self.server.closing.wait(20)

    def say_crumbs(self):
        """A body in pieces of one byte, as fast as they are taken."""
        self.head("Transfer-Encoding: chunked")
        while not self.server.closing.is_set():
            self.wfile.write(b"1\r\nx\r\n" * 10_000)

    def say_soon(self):
        """An answer that is announced again and again and never given."""
        while not self.server.closing.is_set():
            self.wfile.write(b"HTTP/1.1 100 Continue\r\n\r\n" * 2_000)


@pytest.fixture
def far_side():
    server = FarSide()
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    yield server
    server.closing.set()
    server.shutdown()
    server.server_close()


@pytest.fixture
def program(far_side, tmp_path, monkeypatch):
    """Start the real program with ``extra`` lines run before it begins, and
    every name leading to the far side above (or to ``port``). Returns the
    processes that were started, each with the arguments it was started with.
    A test that is about the time sets a short one itself."""
    monkeypatch.setattr(config, "IMAGE_FETCH_SECONDS", 90)
    started = []
    real = subprocess.Popen

    def recording(*args, **kwargs):
        process = real(*args, **kwargs)
        started.append((process, kwargs))
        return process

    def set_up(extra="", port=None):
        script = tmp_path / "errand.py"
        script.write_text(textwrap.dedent('''
            import importlib.util, sys
            spec = importlib.util.spec_from_file_location("image_fetch", {path!r})
            image_fetch = importlib.util.module_from_spec(spec)
            sys.modules["image_fetch"] = image_fetch
            spec.loader.exec_module(image_fetch)
            async def here(host):
                return "127.0.0.1:{port}"
            image_fetch.public_address_of = here
        ''').format(path=image_fetch.__file__, port=port or far_side.port)
            + textwrap.dedent(extra) + "\nimage_fetch.main()\n")
        monkeypatch.setattr(image_errand, "_PROGRAM", [sys.executable, "-I", "-B", str(script)])
        monkeypatch.setattr(image_errand.subprocess, "Popen", recording)
        return started

    yield set_up
    assert image_errand._out == set(), "an errand was left counted as under way"
    for process, _kwargs in started:
        assert process.returncode is not None, "a process was left behind"


def send(path, who="coach-1"):
    return asyncio.run(image_errand.icon_from(f"http://example.com/{path}", who))


def refusal(path, who="coach-1"):
    with pytest.raises(Refused) as caught:
        send(path, who)
    return caught.value.status, caught.value.detail


# =============================================================================
# The program
# =============================================================================

class TestTheProgram:
    def test_it_makes_an_icon_of_a_picture(self, program, far_side):
        started = program()
        icon = send("picture.png?size=large")
        image = Image.open(BytesIO(base64.b64decode(icon.split(",", 1)[1])))
        assert image.size == (256, 170)
        [asked] = far_side.asked
        assert asked[0] == "GET /picture.png?size=large HTTP/1.1"
        assert "Host: example.com" in asked
        assert f"User-Agent: Breakside/1.0 (team icon fetcher; +{config.APP_ORIGIN})" in asked
        assert [process.returncode for process, _ in started] == [0]

    def test_as_the_server_starts_it_it_refuses_this_machine(self, caplog):
        """The program as it is, with nothing put in front of it. A name of
        this machine is no site: it is refused before anything is sent (a
        connection that failed would leave its kind of fault in the log)."""
        with caplog.at_level("INFO"), pytest.raises(Refused) as caught:
            asyncio.run(image_errand.icon_from("http://localhost/x.png", "coach-1"))
        assert (caught.value.status, caught.value.detail) == (400, NOT_FOUND)
        assert [r.getMessage() for r in caplog.records if r.name == "image_errand"] == []

    def test_it_starts_with_nothing_of_the_servers(self, program, monkeypatch):
        """Not its environment, its folder, its modules, its open files or
        its group of processes."""
        monkeypatch.setenv("BREAKSIDE_TEST_SETTING", MARKER)
        started = program('''
            import os
            if ("BREAKSIDE_TEST_SETTING" in os.environ or os.getcwd() != "/" or "config" in sys.modules
                    or os.getpgid(0) != os.getpid()):
                raise SystemExit(9)
        ''')
        assert send("picture").startswith("data:image/png;base64,")
        [(_, kwargs)] = started
        assert kwargs["env"] == {} and kwargs["cwd"] == "/" and kwargs.get("close_fds", True) is True

    def test_it_is_isolated_from_the_folder_it_is_in(self, tmp_path):
        """What lies beside the program is not found by its imports, and it
        leaves no compiled files there."""
        script = tmp_path / "program.py"
        script.write_text("import json, sys; print(json.dumps([sys.flags.isolated, sys.dont_write_bytecode, sys.path]))")
        out = subprocess.run([*image_errand._PROGRAM[:-1], str(script)], capture_output=True, text=True, check=True)
        isolated, writes_nothing, path = json.loads(out.stdout)
        assert isolated and writes_nothing and str(tmp_path) not in path

    def test_it_gives_way_to_the_server(self, program):
        """Looked at once it has its order: the server sets this first."""
        program(f'''
            import os
            make_icon = image_fetch.make_icon
            def when_the_server_is_not_first(data, max_pixels):
                if os.nice(0) < min({os.nice(0)} + 10, 19):
                    raise SystemExit(9)
                return make_icon(data, max_pixels)
            image_fetch.make_icon = when_the_server_is_not_first
        ''')
        assert send("picture").startswith("data:image/png;base64,")

    def test_an_address_that_is_wrong_as_written_starts_nothing(self, program):
        started = program()
        for url, said in (("ftp://example.com/x.png", NOT_AN_ADDRESS), (7, NOT_AN_ADDRESS),
                          ("http://127.0.0.1/x.png", NOT_ALLOWED), ("http://[::1]/x.png", NOT_ALLOWED)):
            with pytest.raises(Refused) as caught:
                asyncio.run(image_errand.icon_from(url, "coach-1"))
            assert (caught.value.status, caught.value.detail) == (400, said)
        assert started == []

    def test_the_limits_the_system_keeps_for_it(self):
        """Read back in a process that has set them."""
        script = textwrap.dedent('''
            import importlib.util, json, resource, signal, sys
            spec = importlib.util.spec_from_file_location("image_fetch", sys.argv[1])
            image_fetch = importlib.util.module_from_spec(spec)
            sys.modules["image_fetch"] = image_fetch
            spec.loader.exec_module(image_fetch)
            image_fetch._bound_this_process(image_fetch.Limits(
                seconds=7.5, max_bytes=1, max_pixels=1, max_memory=300_000_000, user_agent=""))
            print(json.dumps({
                "alarm": signal.getitimer(signal.ITIMER_REAL)[0],
                "cpu": resource.getrlimit(resource.RLIMIT_CPU),
                "file": resource.getrlimit(resource.RLIMIT_FSIZE),
                "core": resource.getrlimit(resource.RLIMIT_CORE),
                "data": resource.getrlimit(resource.RLIMIT_DATA)}))
        ''')
        out = subprocess.run([sys.executable, "-I", "-c", script, image_fetch.__file__],
                             capture_output=True, text=True, check=True, env={}).stdout
        kept = json.loads(out)
        assert 5 < kept["alarm"] <= 7.5
        assert kept["cpu"] == [9, 9] and kept["file"] == [0, 0] and kept["core"] == [0, 0]
        if sys.platform.startswith("linux"):
            assert kept["data"] == [300_000_000, 300_000_000]

    def test_the_bound_on_memory_follows_from_the_pixels(self, monkeypatch):
        """Room for the largest picture that is decoded, four bytes a pixel,
        held a few times over."""
        assert image_errand._limits()["max_memory"] >= 200_000_000 + 4 * 4 * config.IMAGE_MAX_PIXELS
        before = image_errand._limits()["max_memory"]
        monkeypatch.setattr(config, "IMAGE_MAX_PIXELS", 2 * config.IMAGE_MAX_PIXELS)
        assert image_errand._limits()["max_memory"] > before


# =============================================================================
# Over https
# =============================================================================

class TlsFarSide(FarSide):
    """The same far side behind a certificate; keeps the names it was asked
    for in the handshake."""

    def __init__(self, certificate):
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(certificate)
        self.names = []
        self.context.sni_callback = lambda _socket, name, _context: self.names.append(name)
        super().__init__()

    def get_request(self):
        connection, address = super().get_request()
        return self.context.wrap_socket(connection, server_side=True), address


class TestOverHttps:
    """The connection goes to an address, so the name has to be said and
    checked by the program itself: in the handshake, against the certificate,
    and in the request."""

    @staticmethod
    def _signed(folder, *names):
        """An authority of the test's own, and a certificate and key for each
        of ``names`` that it has signed. Returns their files."""
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec

        now = datetime.datetime.now(datetime.timezone.utc)

        def certificate(name, key, issuer, issuer_key, authority):
            subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, name)])
            builder = (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer or subject)
                       .public_key(key.public_key()).serial_number(x509.random_serial_number())
                       .not_valid_before(now - datetime.timedelta(days=1))
                       .not_valid_after(now + datetime.timedelta(days=1))
                       .add_extension(x509.BasicConstraints(ca=authority, path_length=None), critical=True))
            if not authority:
                builder = builder.add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
            return builder.sign(issuer_key, hashes.SHA256())

        def pem(thing):
            return thing.public_bytes(serialization.Encoding.PEM)

        authority_key = ec.generate_private_key(ec.SECP256R1())
        authority = certificate("Test Authority", authority_key, None, authority_key, True)
        (folder / "authority.pem").write_bytes(pem(authority))
        files = []
        for name in names:
            key = ec.generate_private_key(ec.SECP256R1())
            file = folder / f"{name}.pem"
            file.write_bytes(pem(certificate(name, key, authority.subject, authority_key, False))
                             + key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                 serialization.NoEncryption()))
            files.append(file)
        return folder / "authority.pem", files

    @pytest.mark.parametrize("certificate,trusted,fetched", [
        ("example.com", True, True), ("other.example", True, False), ("example.com", False, False),
    ], ids=["the site's own", "another site's", "from an authority nobody knows"])
    def test_the_certificate_has_to_be_the_sites(self, program, tmp_path, caplog, certificate, trusted, fetched):
        authority, [file] = self._signed(tmp_path, certificate)
        server = TlsFarSide(file)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        try:
            program(f"import certifi; certifi.where = lambda: {str(authority)!r}" if trusted else "",
                    port=server.port)
            url = "https://example.com/picture.png"
            if fetched:
                assert asyncio.run(image_errand.icon_from(url, "coach-1")).startswith("data:image/png;base64,")
                assert "Host: example.com" in server.asked[0]
            else:
                with caplog.at_level("INFO"), pytest.raises(Refused) as caught:
                    asyncio.run(image_errand.icon_from(url, "coach-1"))
                assert (caught.value.status, caught.value.detail) == (400, NOT_FOUND)
                assert "(ConnectError)" in caplog.text and server.asked == []
            assert server.names == ["example.com"], "the name is said in the handshake"
        finally:
            server.closing.set()
            server.shutdown()
            server.server_close()


# =============================================================================
# Its time
# =============================================================================

class TestItsTime:
    """An errand ends at its time whatever it is busy with, and the server
    goes on answering everybody else meanwhile."""

    # Far more than ending takes, and less than anything these tests would
    # otherwise wait for.
    SOON = 15

    # Lines that make decoding last forever: in the interpreter, and inside
    # one call the interpreter cannot interrupt.
    DECODES_FOREVER = '''
        def make_icon(data, max_pixels):
            while True:
                pass
        image_fetch.make_icon = make_icon
    '''
    DECODES_FOREVER_IN_ONE_CALL = '''
        import re
        def make_icon(data, max_pixels):
            re.match(r"(a+)+$", "a" * 60 + "b")
        image_fetch.make_icon = make_icon
    '''

    @pytest.mark.parametrize("path,extra", [
        ("nothing", ""), ("crumbs", ""), ("soon", ""),
        ("picture", DECODES_FOREVER), ("picture", DECODES_FOREVER_IN_ONE_CALL),
    ], ids=["says nothing", "one byte at a time", "always about to answer", "decodes forever",
            "decodes forever in one call"])
    def test_it_ends_and_nobody_else_waits(self, program, monkeypatch, path, extra):
        seconds = 2
        monkeypatch.setattr(config, "IMAGE_FETCH_SECONDS", seconds)
        started = program(extra)

        async def scene():
            turns = 0

            async def everybody_else():
                nonlocal turns
                while True:
                    await asyncio.sleep(0.01)
                    turns += 1

            others = asyncio.create_task(everybody_else())
            began = time.monotonic()
            with pytest.raises(Refused) as caught:
                await image_errand.icon_from(f"http://example.com/{path}", "coach-1")
            others.cancel()
            return caught.value, time.monotonic() - began, turns

        refused, took, turns = asyncio.run(scene())
        assert (refused.status, refused.detail) == (504, TOO_SLOW)
        assert took < self.SOON, "started, ran out of time, and was ended"
        assert turns > 10, "the server was kept from its other requests"
        [(process, _)] = started
        assert process.returncode in (-signal.SIGALRM, -signal.SIGKILL)

    def test_it_keeps_its_time_without_the_server(self, program, far_side):
        """The clock is its own: a server that has gone away leaves nothing
        running."""
        program()
        order = {"url": "http://example.com/crumbs", "limits": {**image_errand._limits(), "seconds": 0.5}}
        ended = subprocess.run(image_errand._PROGRAM, input=json.dumps(order).encode(), capture_output=True,
                               timeout=60)
        assert ended.returncode == -signal.SIGALRM and ended.stdout == b""

    @pytest.mark.parametrize("own_group,then", [
        (False, "raise SystemExit(0)"), (False, "time.sleep(60)"), (True, "raise SystemExit(0)"),
    ], ids=["it ends", "it stays", "it ends and the other has gone its own way"])
    def test_what_it_leaves_behind_is_not_waited_for_either(
            self, program, monkeypatch, tmp_path, own_group, then):
        """The program starts nothing itself. If it did, what it started
        would hold the pipe its answer comes through."""
        monkeypatch.setattr(config, "IMAGE_FETCH_SECONDS", 0.5)
        note = tmp_path / "left"
        program(f'''
            import subprocess, time
            left = subprocess.Popen(["/bin/sleep", "60"], start_new_session={own_group})
            open({str(note)!r}, "w").write(str(left.pid))
            {then}
        ''')
        began = time.monotonic()
        assert refusal("picture") == (504, TOO_SLOW)
        assert time.monotonic() - began < self.SOON
        left = int(note.read_text())
        if own_group:
            # Out of reach, as it wanted; the errand is over all the same.
            os.kill(left, signal.SIGKILL)
            return
        for _ in range(400):
            try:
                os.kill(left, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        else:
            pytest.fail("something the program started is still running")

    def test_the_server_ends_one_that_does_not_keep_its_time(self, program, monkeypatch):
        monkeypatch.setattr(config, "IMAGE_FETCH_SECONDS", 0.5)
        started = program("image_fetch._bound_this_process = lambda limits: None")
        began = time.monotonic()
        assert refusal("crumbs") == (504, TOO_SLOW)
        assert time.monotonic() - began < self.SOON
        [(process, _)] = started
        assert process.returncode == -signal.SIGKILL

    def test_one_that_has_said_all_it_will_is_ended_then(self, program):
        """It closes its answer and stays: nothing more can come of it."""
        started = program("import os, time; os.close(1); time.sleep(60)")
        began = time.monotonic()
        assert refusal("picture") == (400, NOT_A_PICTURE)
        assert time.monotonic() - began < self.SOON
        [(process, _)] = started
        assert process.returncode == -signal.SIGKILL


# =============================================================================
# What it says
# =============================================================================

class TestWhatItSays:
    @pytest.mark.parametrize("ends", [
        # Not a crash: macOS puts up a window for every program that has one.
        "import os, signal; os.kill(os.getpid(), signal.SIGKILL)",
        "print('half an answ', end=''); raise SystemExit(0)", "print('[]'); raise SystemExit(0)",
        "print('{}'); raise SystemExit(0)", "print('[' * 200_000); raise SystemExit(0)",
        "print('x' * 3_000_000); import time; time.sleep(60)",
        """import json; print(json.dumps({"icon": "data:text/html;base64,AAAA"})); raise SystemExit(0)""",
        """import json; print(json.dumps({"icon": "https://example.com/x.png"})); raise SystemExit(0)""",
        """import json; print(json.dumps({"icon": "data:image/png;base64,AAAA<b>"})); raise SystemExit(0)""",
        """import json; print(json.dumps({"icon": "data:image/png;base64,AAAA\\n"})); raise SystemExit(0)""",
        """import json; print(json.dumps({"status": 400, "detail": "MARKER-7f3a"})); raise SystemExit(0)""",
        """import json; print(json.dumps({"status": 200, "detail": image_fetch.NOT_FOUND})); raise SystemExit(0)""",
        """import json; print(json.dumps({"status": 400, "detail": ["x"]})); raise SystemExit(0)""",
    ], ids=lambda value: None)
    def test_one_that_ends_without_a_proper_answer_gave_no_picture(self, program, caplog, ends):
        program(ends)
        began = time.monotonic()
        with caplog.at_level("INFO"):
            assert refusal("picture") == (400, NOT_A_PICTURE)
        assert time.monotonic() - began < TestItsTime.SOON, "one that said too much is not waited for"
        [line] = [r.getMessage() for r in caplog.records if r.name == "image_errand"]
        assert line.startswith("A team icon errand ended without an answer (exit status ")
        assert MARKER not in caplog.text

    def test_an_answer_longer_than_an_icon_can_be_is_none(self):
        """Also one that was read in full because it is only a little longer."""
        def said(characters):
            return json.dumps({"icon": "data:image/png;base64," + "A" * characters}).encode("ascii")
        assert image_errand._icon_in(said(900_000), 0, False).endswith("AAAA")
        with pytest.raises(Refused) as caught:
            image_errand._icon_in(said(1_000_000), 0, False)
        assert (caught.value.status, caught.value.detail) == (400, NOT_A_PICTURE)

    @pytest.mark.parametrize("extra,said", [
        ("raise SystemExit(3)", "The team icon program failed (exit status 3)"),
        ("raise RuntimeError('MARKER-7f3a')", "The team icon program failed (exit status 1)"),
        ("def fails(url, limits): raise KeyError('MARKER-7f3a')\nimage_fetch.errand = fails",
         "A team icon could not be made (KeyError)"),
        ("sys.modules['PIL'] = None", "A team icon could not be made (ModuleNotFoundError)"),
    ], ids=["ends itself", "fails before it begins", "fails on the way", "has no image library"])
    def test_a_fault_of_its_own_is_not_put_down_to_the_picture(self, program, caplog, extra, said):
        """The coach is told that pictures cannot be processed, and the log
        has it as an error, in the program's words for it and no others."""
        program(extra)
        with caplog.at_level("INFO"):
            assert refusal("picture") == (503, NOT_AVAILABLE)
        [record] = [r for r in caplog.records if r.name == "image_errand"]
        assert (record.levelname, record.getMessage()) == ("ERROR", said)
        assert MARKER not in caplog.text

    def test_so_is_a_library_it_cannot_find(self, monkeypatch, tmp_path, caplog):
        """The program sees only what is installed with its interpreter,
        whatever else the server was told to look through."""
        script = tmp_path / "errand.py"
        script.write_text(f"import runpy, sys; sys.modules['httpx'] = None\n"
                          f"runpy.run_path({image_fetch.__file__!r}, run_name='__main__')\n")
        monkeypatch.setattr(image_errand, "_PROGRAM", [*image_errand._PROGRAM[:-1], str(script)])
        with caplog.at_level("INFO"):
            assert refusal("picture") == (503, NOT_AVAILABLE)
        [record] = [r for r in caplog.records if r.name == "image_errand"]
        assert (record.levelname, record.getMessage()) == ("ERROR", "A team icon could not be made (ImportError)")

    def test_a_refusal_is_passed_on_with_its_kind_of_fault_in_the_log(self, caplog):
        said = {"status": 400, "detail": NOT_FOUND, "fault": "ConnectError"}
        with caplog.at_level("INFO"), pytest.raises(Refused) as caught:
            image_errand._icon_in(json.dumps(said).encode(), 0, False)
        assert (caught.value.status, caught.value.detail) == (400, NOT_FOUND)
        assert [r.getMessage() for r in caplog.records] == ["A team icon could not be made (ConnectError)"]
        caplog.clear()
        for fault in (None, 7, "", "two words", "line\nbreak", ["x"]):
            with caplog.at_level("INFO"), pytest.raises(Refused):
                image_errand._icon_in(json.dumps({**said, "fault": fault}).encode(), 0, False)
        assert caplog.records == [], "only something that is a name is logged"

    def test_an_answer_counts_even_if_it_came_at_the_last_moment(self):
        assert image_errand._icon_in(SAID_ICON, -signal.SIGALRM, True) == ICON

    def test_nothing_of_the_address_or_the_far_side_is_in_the_log(self, program, caplog, capfd):
        """In the whole log, whoever writes to it, and in what the program
        itself writes beside its answer."""
        program("print('MARKER-7f3a', file=sys.stderr, flush=True)")
        with caplog.at_level("DEBUG"):
            assert send("picture.png?key=SECRET-IN-QUERY").startswith("data:image/png;base64,")
        written = caplog.text + "".join(capfd.readouterr())
        for word in (MARKER, "SECRET-IN-QUERY", "example.com", "picture.png"):
            assert word not in written

    def test_a_program_that_cannot_be_started_is_said_to_be_missing(self, monkeypatch, caplog):
        monkeypatch.setattr(image_errand, "_PROGRAM", ["/nonexistent/" + MARKER])
        with caplog.at_level("INFO"):
            assert refusal("picture") == (503, NOT_AVAILABLE)
        assert "could not be started (FileNotFoundError)" in caplog.text and MARKER not in caplog.text
        assert image_errand._out == set()


# =============================================================================
# How many at once
# =============================================================================

class TestHowMany:
    @pytest.fixture
    def held(self, monkeypatch):
        """Errands that last until ``release`` is set."""
        class Held:
            release = threading.Event()
            entered = threading.Semaphore(0)
            sent = 0

        def run(order):
            Held.sent += 1
            Held.entered.release()
            assert Held.release.wait(20)
            return SAID_ICON, 0, False

        monkeypatch.setattr(image_errand, "_run", run)
        yield Held
        Held.release.set()
        assert image_errand._out == set()

    @staticmethod
    async def _until(true):
        for _ in range(6000):
            if true():
                return
            await asyncio.sleep(0.005)
        pytest.fail("waited half a minute for nothing")

    async def _entered(self, held):
        await self._until(lambda: held.entered.acquire(blocking=False))

    def test_one_at_a_time_for_an_account_and_two_for_the_server(self, held):
        assert config.IMAGE_FETCH_CONCURRENCY == 2

        async def scene():
            url = "http://example.com/x.png"
            first = asyncio.create_task(image_errand.icon_from(url, "coach-1"))
            await self._entered(held)
            with pytest.raises(Refused) as again:
                await image_errand.icon_from(url, "coach-1")
            second = asyncio.create_task(image_errand.icon_from(url, "coach-2"))
            await self._entered(held)
            with pytest.raises(Refused) as third:
                await image_errand.icon_from(url, "coach-3")
            held.release.set()
            icons = await asyncio.gather(first, second)
            icons.append(await image_errand.icon_from(url, "coach-1"))
            icons.append(await image_errand.icon_from(url, "coach-3"))
            return again.value, third.value, icons

        again, third, icons = asyncio.run(scene())
        for refused in (again, third):
            assert (refused.status, refused.detail) == (503, BUSY)
            assert refused.headers == {"Retry-After": "5"}
        assert icons == [ICON] * 4
        assert held.sent == 4, "the ones that were turned away started nothing"

    def test_an_errand_counts_until_it_has_ended_not_until_nobody_waits(self, held):
        async def scene():
            url = "http://example.com/x.png"
            waiting = asyncio.create_task(image_errand.icon_from(url, "coach-1"))
            await self._entered(held)
            waiting.cancel()
            await asyncio.sleep(0.05)
            counted = set(image_errand._out)
            with pytest.raises(Refused) as again:
                await image_errand.icon_from(url, "coach-1")
            held.release.set()
            with pytest.raises(asyncio.CancelledError):
                await waiting
            await self._until(lambda: not image_errand._out)
            return counted, again.value

        counted, again = asyncio.run(scene())
        assert counted == {"coach-1"}
        assert (again.status, again.detail) == (503, BUSY)

    @pytest.mark.parametrize("said,code,late", [
        (SAID_ICON, 0, False), (b"", -signal.SIGALRM, True), (b"nonsense", 1, False),
        (json.dumps({"status": 400, "detail": TOO_LARGE, "fault": None}).encode(), 0, False),
    ], ids=["icon", "too slow", "nonsense", "refused"])
    def test_the_place_is_free_again_however_it_ended(self, monkeypatch, said, code, late):
        monkeypatch.setattr(image_errand, "_run", lambda order: (said, code, late))
        for _ in range(5):
            try:
                send("x.png")
            except Refused as refused:
                assert refused.detail != BUSY
        assert image_errand._out == set()
