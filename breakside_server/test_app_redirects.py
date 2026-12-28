"""
What the API host answers outside ``/api/``.

The app is served from its own site. This server used to hand out a second
copy of it, read from its own checkout; it now reads no file at all for a
request. The addresses people may still hold (a bookmark, an old home-screen
install, an invite or share link typed against this host) are redirected to
the app's site, an old install's service worker is told to remove itself, and
everything else is not found.

Run: pytest breakside_server/test_app_redirects.py
"""
import json
import os
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request
from starlette.routing import Mount

import config
from main import app
from routers import app_redirects

APP = "https://www.breakside.pro"
REPO_ROOT = Path(__file__).resolve().parent.parent
SERVER_ROOT = Path(__file__).resolve().parent


@pytest.fixture
def client(isolated_data):
    return TestClient(app, follow_redirects=False)


def location(response):
    assert response.status_code in (301, 302), (response.status_code, response.text[:200])
    return response.headers["location"]


# =============================================================================
# Where the old addresses go
# =============================================================================

class TestTheAppHasMoved:
    def test_the_root_goes_to_the_app(self, client):
        assert location(client.get("/")) == f"{APP}/"

    def test_what_followed_the_question_mark_is_kept(self, client):
        assert location(client.get("/?open=mail&team=Team-A-aaaa")) == (
            f"{APP}/?open=mail&team=Team-A-aaaa")

    @pytest.mark.parametrize("path", [
        "/app", "/app/", "/app/index.html", "/app/main.js", "/app/game/pointManagement.js",
    ])
    def test_the_old_app_path_goes_to_the_app_root(self, client, path):
        # The app's site has no /app/ path; the app is at its root.
        assert location(client.get(path)) == f"{APP}/"

    @pytest.mark.parametrize("path, target", [
        ("/landing", "/landing/"),
        ("/landing/", "/landing/"),
        ("/landing/index.html", "/landing/index.html"),
        ("/landing/landing.css", "/landing/landing.css"),
        ("/landing/join.html?code=ABC12", "/landing/join.html?code=ABC12"),
    ])
    def test_the_landing_pages_go_to_the_same_page_there(self, client, path, target):
        assert location(client.get(path)) == f"{APP}{target}"

    def test_an_invite_link_goes_to_the_link_the_app_hands_out(self, client):
        response = client.get("/join/ABC12")
        assert response.status_code == 302
        assert response.headers["location"] == f"{APP}/join/ABC12"

    def test_a_share_link_goes_to_the_link_the_app_hands_out(self, client):
        response = client.get("/view/a8f3e2b1c9d4")
        assert response.status_code == 302
        assert response.headers["location"] == f"{APP}/view/a8f3e2b1c9d4"

    @pytest.mark.parametrize("path", ["/", "/app/", "/landing/"])
    def test_a_moved_page_says_so_for_good_but_not_for_ever(self, client, path):
        """Permanent, so a crawler drops the old address. With a lifetime, so
        a browser does not hold on to the answer indefinitely."""
        response = client.get(path)
        assert response.status_code == 301
        assert "max-age=3600" in response.headers["cache-control"]

    @pytest.mark.parametrize("path", ["/", "/app/main.js", "/landing/index.html"])
    def test_a_head_request_gets_the_same_answer(self, client, path):
        assert location(client.head(path)) == location(client.get(path))


class TestARedirectOnlyEverGoesToTheApp:
    @pytest.mark.parametrize("path", [
        "/landing//evil.example/x",
        "/landing/%2F%2Fevil.example/x",
        "/landing/%5Cevil.example",
        "/landing/https://evil.example/",
        "/landing/%0d%0aSet-Cookie:%20a=b",
        "/landing/..%2F..%2Fconfig.py",
        "/landing/%2e%2e/%2e%2e/config.py",
        "/landing/a%20b.html",
        "/landing/@evil.example",
        "/app//evil.example",
        "//evil.example",
        "/%2F%2Fevil.example",
    ])
    def test_whatever_the_path(self, client, path):
        response = client.get(path)
        if response.status_code == 404:
            return
        target = urlsplit(location(response))
        assert (target.scheme, target.netloc) == ("https", "www.breakside.pro")
        assert ".." not in target.path
        assert "\r" not in response.headers["location"]
        assert "\n" not in response.headers["location"]
        assert "set-cookie" not in response.headers

    @pytest.mark.parametrize("path", [
        "/join/join.js", "/join/ABC-12", "/join/../x", "/join/%2e%2e", "/join/a/b",
        "/view/viewer.js", "/view/a8f3%2Fb1", "/view/a/b",
        "/join/" + "A" * 65, "/view/" + "a" * 65,
    ])
    def test_a_link_code_is_letters_and_digits_or_nothing(self, client, path):
        assert client.get(path).status_code == 404

    @pytest.mark.parametrize("header", ["Host", "X-Forwarded-Host", "Origin", "Referer"])
    @pytest.mark.parametrize("path", ["/", "/app/", "/landing/index.html", "/join/ABC12"])
    def test_no_header_has_a_say(self, client, path, header):
        target = urlsplit(location(client.get(path, headers={header: "evil.example"})))
        assert (target.scheme, target.netloc) == ("https", "www.breakside.pro")

    @pytest.mark.parametrize("method", ["GET", "HEAD", "POST", "PUT", "DELETE"])
    @pytest.mark.parametrize("path", [
        "/join/ABC12/", "/view/a8f3e2b1c9d4/", "/health/", "/service-worker.js/",
        "/api/teams/", "/api/auth/me/",
        "/api/games/Game-1/sync/", "/api/invites/ABCD2345/info/",
    ])
    def test_a_slash_too_many_is_not_sent_anywhere(self, client, path, method):
        """A path one slash longer than a real one is simply not found. It is
        not answered with a redirect built from the address the request
        claims to have been sent to."""
        response = client.request(method, path, headers={"Host": "evil.example"})
        assert response.status_code in (404, 405), (response.status_code, response.headers)
        assert "location" not in response.headers

    def test_no_route_redirects_on_its_own(self):
        assert app.router.redirect_slashes is False

    @pytest.mark.parametrize("path", [
        "/landing/a%20b.html", "/landing/%5Cevil.example", "/landing/@evil.example",
        "/landing/%2e%2e/config.py", "/landing/..%2Fconfig.py", "/landing/a//b.html",
        "/landing/.hidden", "/landing/-x", "/landing/a%00b",
        "/landing/%C3%A9.html", "/landing/a%3Fb", "/landing/a%23b",
        "/landing/" + "a" * 2001,
    ])
    def test_a_landing_path_of_anything_but_plain_names_is_not_found(self, client, path):
        assert client.get(path).status_code == 404

    def test_the_longest_landing_path_that_is_still_sent_on(self, client):
        path = "/landing/" + "a" * 2000
        assert location(client.get(path)) == APP + path

    @pytest.mark.parametrize("path", [
        "/join/%EF%BC%A1%EF%BC%A2%EF%BC%A3",       # full-width letters
        "/join/%D9%A1%D9%A2%D9%A3",                # digits of another script
        "/view/%C3%A9%C3%A9%C3%A9",                # accented letters
        "/view/a8f3%C2%B2",                        # a superscript digit
    ])
    def test_a_link_code_is_plain_ascii(self, client, path):
        assert client.get(path).status_code == 404

    @pytest.mark.parametrize("query", [
        "code=ABC12", "a=1&b=two%20words", "next=//evil.example", "utm_source=x&x=y;z",
        "a=%0d%0aSet-Cookie:%20a=b", "q=" + "b" * 1998,
    ])
    def test_a_plain_query_is_repeated_as_sent(self, client, query):
        response = client.get("/?" + query)
        assert response.request.url.query.decode("ascii") == query, "the client changed it"
        assert location(response) == f"{APP}/?{query}"
        assert "set-cookie" not in response.headers

    def test_a_query_too_long_is_dropped(self, client):
        assert location(client.get("/?q=" + "b" * 1999)) == APP + "/"
        assert location(client.get("/landing/join.html?q=" + "b" * 3000)) == (
            APP + "/landing/join.html")

    @pytest.mark.parametrize("raw", [
        b"a=<script>", b'a="x"', b"a=b c", b"a=\\evil", b"a=b\r\nSet-Cookie: c=d",
        b"a=\x00", b"a=\xc3\xa9", b"a={x}", b"a=^", b"a=`x`", b"a=|",
    ])
    def test_a_query_of_anything_else_is_dropped(self, raw):
        """A client that does not encode what a URL may not hold raw. The
        test client would encode it, so this one is put to the function."""
        request = Request({"type": "http", "method": "GET", "path": "/",
                           "query_string": raw, "headers": []})
        assert app_redirects._query_suffix(request) == ""

    def test_the_same_function_repeats_a_plain_one(self):
        request = Request({"type": "http", "method": "GET", "path": "/",
                           "query_string": b"code=ABC12&x=%3Cy%3E", "headers": []})
        assert app_redirects._query_suffix(request) == "?code=ABC12&x=%3Cy%3E"


# =============================================================================
# No file is served
# =============================================================================

class TestNoFileIsServed:
    @pytest.mark.parametrize("path", [
        "/version.json", "/main.js", "/main.css", "/manifest.json", "/index.html",
        "/game/gameLogic.js", "/store/models.js", "/images/icon-192.png",
        "/data/anything.json", "/data/teams/Team-A-aaaa.json",
        "/breakside_server/config.py", "/breakside_server/requirements.lock",
        "/README.md", "/.git/config", "/.gitignore", "/scripts/deploy-backend.sh",
        "/favicon.ico", "/robots.txt",
    ])
    def test_a_file_of_the_checkout_is_not_found(self, client, path):
        assert client.get(path).status_code == 404

    def test_the_files_asked_for_above_do_exist(self):
        """So the test above is about the server, not about a missing file."""
        for name in ("version.json", "main.js", "index.html", "README.md",
                     "breakside_server/config.py"):
            assert (REPO_ROOT / name).is_file(), name

    @pytest.mark.parametrize("path", [
        "/app/%2e%2e/%2e%2e/breakside_server/config.py",
        "/app/..%2F..%2Fbreakside_server%2Fconfig.py",
        "/landing/%2e%2e/breakside_server/config.py",
        "/landing/..%2Fversion.json",
        "/%2e%2e/%2e%2e/etc/passwd",
        "/app/....//....//etc/passwd",
    ])
    def test_no_path_reaches_a_file_through_dots(self, client, path):
        response = client.get(path)
        assert response.status_code in (301, 302, 404)
        assert "SUPABASE" not in response.text
        assert "root:" not in response.text

    def test_the_server_does_not_know_where_the_app_files_are(self):
        """Nothing to serve from, so nothing a path could be made to reach."""
        import routers

        assert not hasattr(routers, "static_files")
        import main
        assert not hasattr(main, "StaticFiles")

    def test_no_directory_is_mounted(self):
        """A mounted directory is how a framework serves files in one line."""
        def mounts(routes):
            for route in routes:
                if isinstance(route, Mount):
                    yield route
                yield from mounts(getattr(route, "routes", None) or [])

        assert [mount.path for mount in mounts(app.routes)] == []

    def test_no_module_of_the_server_builds_a_file_response(self):
        """The server answers from memory. A response that reads a file named
        by a request is what this release took out; one that comes back has to
        change this test, and say why."""
        skipped = {"venv", ".venv", "__pycache__", "tests", "node_modules"}
        offenders = []
        for path in sorted(SERVER_ROOT.rglob("*.py")):
            relative = path.relative_to(SERVER_ROOT)
            if skipped & set(relative.parts) or path.name.startswith("test_") \
                    or path.name == "conftest.py":
                continue
            text = path.read_text()
            for name in ("FileResponse", "StaticFiles", "send_file"):
                if name in text:
                    offenders.append(f"{relative}: {name}")
        assert offenders == []

    def test_a_range_header_is_nothing_special(self, client):
        """There is no file response left to take a byte range of."""
        response = client.get("/", headers={"Range": "bytes=" + ",".join(["0-1"] * 2000)})
        assert response.status_code == 301


# =============================================================================
# An install made on this host
# =============================================================================

WORKER_HARNESS = r"""
const script = require('fs').readFileSync(0, 'utf8');
const mode = process.argv[process.argv.length - 1];
const listeners = {};
const calls = [];
const store = new Set(['breakside-v1708', 'something-else']);
const worker = {
    addEventListener: (name, fn) => { (listeners[name] = listeners[name] || []).push(fn); },
    skipWaiting: () => { calls.push('skipWaiting'); return Promise.resolve(); },
    clients: {
        claim: () => { calls.push('claim'); return Promise.resolve(); },
        matchAll: () => { calls.push('matchAll'); return Promise.resolve([]); },
    },
    registration: {
        unregister: () => { calls.push('unregister'); return Promise.resolve(true); },
    },
};
const storage = mode === 'no-cache-storage'
    ? { keys: () => Promise.reject(new Error('no cache storage here')) }
    : {
        keys: () => Promise.resolve([...store]),
        delete: (name) => { calls.push('delete:' + name); store.delete(name); return Promise.resolve(true); },
    };
new Function('self', 'caches', 'clients', script)(worker, storage, worker.clients);
(async () => {
    for (const name of ['install', 'activate']) {
        const waits = [];
        for (const fn of listeners[name] || []) {
            fn({ waitUntil: (promise) => waits.push(promise) });
        }
        await Promise.all(waits);
    }
    console.log(JSON.stringify({
        listeners: Object.keys(listeners).sort(), calls, left: [...store],
    }));
})();
"""


def _node():
    found = shutil.which("node")
    if found:
        return found
    for path in ("/opt/homebrew/bin/node", "/usr/local/bin/node"):
        if os.access(path, os.X_OK):
            return path
    return None


def _run_worker(script, mode="plain"):
    node = _node()
    if node is None:
        pytest.skip("node is not installed here")
    done = subprocess.run([node, "-e", WORKER_HARNESS, mode], input=script,
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def _code(script):
    """The script without its comments."""
    lines = []
    for line in script.splitlines():
        line = line.split("//", 1)[0].rstrip()
        if line.strip():
            lines.append(line)
    return "\n".join(lines)


class TestAnOldInstall:
    """A home-screen install made on this host keeps a service worker that
    answers from its cache. The browser asks for the worker's script again
    sooner or later; what it gets now removes the worker and its caches."""

    WORKER_PATHS = ["/service-worker.js", "/app/service-worker.js"]

    @pytest.mark.parametrize("path", WORKER_PATHS)
    def test_the_worker_script_is_answered_as_a_script(self, client, path):
        response = client.get(path)
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("application/javascript")
        assert response.text == app_redirects.RETIRING_SERVICE_WORKER

    @pytest.mark.parametrize("path", WORKER_PATHS)
    def test_it_is_never_served_from_a_cache(self, client, path):
        assert "no-store" in client.get(path).headers["cache-control"]

    @pytest.mark.parametrize("path", WORKER_PATHS)
    def test_it_is_not_a_redirect(self, client, path):
        """A browser refuses a worker script that arrives through a redirect,
        and then keeps the worker it has. An install made under ``/app/``
        asks for the script there."""
        for response in (client.get(path), client.head(path), client.get(path + "?v=3")):
            assert response.status_code == 200
            assert "location" not in response.headers

    def test_the_rest_of_the_old_app_path_still_moves(self, client):
        assert location(client.get("/app/service-worker.json")) == APP + "/"
        assert location(client.get("/app/x/service-worker.js")) == APP + "/"

    def test_it_removes_itself_and_its_caches(self, client):
        code = _code(client.get("/service-worker.js").text)
        assert "await self.registration.unregister();" in code
        assert "caches.delete(name)" in code
        assert "caches.keys()" in code

    def test_run_it_deletes_every_cache_and_then_unregisters(self, client):
        ran = _run_worker(client.get("/service-worker.js").text)
        assert ran["left"] == []
        assert sorted(ran["calls"][:-1]) == ["delete:breakside-v1708", "delete:something-else"]
        assert ran["calls"][-1] == "unregister"

    def test_run_without_cache_storage_it_still_unregisters(self, client):
        ran = _run_worker(client.get("/service-worker.js").text, "no-cache-storage")
        assert ran["calls"] == ["unregister"]

    def test_it_waits_for_the_pages_of_the_old_worker_to_close(self, client):
        """It does not push the old worker aside. A page that is open, a game
        being scored on it perhaps, keeps the worker and the cache it was
        loaded with until it closes; only then does this one take over, and
        all it does then is clean up."""
        code = _code(client.get("/service-worker.js").text)
        assert "skipWaiting" not in code
        assert "claim" not in code

    def test_run_it_does_nothing_until_it_is_activated(self, client):
        ran = _run_worker(client.get("/service-worker.js").text)
        assert ran["listeners"] == ["activate"]
        assert "skipWaiting" not in ran["calls"]
        assert "claim" not in ran["calls"]

    def test_it_answers_no_request_itself(self, client):
        """No fetch handler: from the moment it is active every request goes
        to the network, where the redirects above take over."""
        code = _code(client.get("/service-worker.js").text)
        assert "'fetch'" not in code
        assert '"fetch"' not in code
        assert "respondWith" not in code

    def test_it_leaves_an_open_window_alone(self, client):
        code = _code(client.get("/service-worker.js").text)
        assert ".navigate(" not in code
        assert "postMessage" not in code
        assert "matchAll" not in code

    def test_it_is_not_the_apps_own_worker(self, client):
        own = (REPO_ROOT / "service-worker.js").read_text()
        assert client.get("/service-worker.js").text != own


# =============================================================================
# Where the app is
# =============================================================================

class TestWhereTheAppIs:
    """One setting names the app's site; links and redirects are built on it."""

    @pytest.mark.parametrize("value, origin", [
        ("https://www.example.org", "https://www.example.org"),
        ("https://www.example.org/", "https://www.example.org"),
        (" http://localhost:3000 ", "http://localhost:3000"),
        ("https://app.example.org:8443", "https://app.example.org:8443"),
    ])
    def test_a_scheme_and_a_host_are_taken(self, value, origin):
        assert config._app_origin(value) == origin

    @pytest.mark.parametrize("value", [
        "", "www.example.org", "//www.example.org", "ftp://www.example.org",
        "javascript:alert(1)", "https://", "https://www.example.org/app",
        "https://www.example.org?x=1", "https://www.example.org#x",
        "https://user@www.example.org", "https://www.example.org\\@evil.example",
        "https://www.example.org\r\nX-Header: y", "https://www.example.org:port",
        "https://www.exa mple.org", "https://[::1]", "https://www.example.org.",
    ])
    def test_anything_else_refuses_the_start(self, value):
        with pytest.raises(RuntimeError):
            config._app_origin(value)

    def test_the_default_is_the_public_site(self):
        assert config.APP_ORIGIN == APP

    @pytest.mark.parametrize("value", [None, "", "   ", "\t"])
    def test_a_setting_left_blank_is_the_default(self, value):
        """``BREAKSIDE_APP_ORIGIN=`` in an environment file is a setting
        nobody filled in, not a reason to refuse the start."""
        assert config._configured_app_origin(value) == APP

    def test_a_setting_that_is_filled_in_is_used_or_refused(self):
        assert config._configured_app_origin("http://localhost:3000/") == "http://localhost:3000"
        with pytest.raises(RuntimeError):
            config._configured_app_origin("www.example.org")

    def test_redirects_and_links_follow_it(self, client, monkeypatch):
        monkeypatch.setattr(config, "APP_ORIGIN", "http://localhost:3000")
        assert location(client.get("/")) == "http://localhost:3000/"
        assert location(client.get("/landing/join.html?code=ABC12")) == (
            "http://localhost:3000/landing/join.html?code=ABC12")
        assert location(client.get("/join/ABC12")) == "http://localhost:3000/join/ABC12"
        assert location(client.get("/view/a8f3e2b1c9d4")) == (
            "http://localhost:3000/view/a8f3e2b1c9d4")


# =============================================================================
# The API is where it was
# =============================================================================

class TestTheApiIsUntouched:
    def test_health(self, client):
        assert client.get("/health").status_code == 200

    def test_an_api_route_still_asks_who_is_calling(self, client, monkeypatch):
        monkeypatch.setenv("BREAKSIDE_AUTH_REQUIRED", "true")
        assert client.get("/api/auth/me").status_code == 401

    def test_an_unknown_api_path_is_not_found(self, client):
        assert client.get("/api/no-such-thing").status_code == 404
