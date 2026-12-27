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
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

import config
from main import app

APP = "https://www.breakside.pro"
REPO_ROOT = Path(__file__).resolve().parent.parent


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

    @pytest.mark.parametrize("query", [
        "next=//evil.example", "a=%0d%0aSet-Cookie:%20a=b", "a=b#c", "a=<script>",
        "a=" + "b" * 3000,
    ])
    def test_a_query_is_repeated_as_sent_or_dropped(self, client, query):
        response = client.get("/?" + query)
        target = urlsplit(location(response))
        assert (target.scheme, target.netloc, target.path) == ("https", "www.breakside.pro", "/")
        # The test client percent-encodes what a URL may not hold raw.
        sent = response.request.url.query.decode("ascii")
        assert target.query in ("", sent)
        assert "<" not in response.headers["location"]
        assert "set-cookie" not in response.headers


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

    def test_a_range_header_is_nothing_special(self, client):
        """There is no file response left to take a byte range of."""
        response = client.get("/", headers={"Range": "bytes=" + ",".join(["0-1"] * 2000)})
        assert response.status_code == 301


# =============================================================================
# An install made on this host
# =============================================================================

class TestAnOldInstall:
    """A home-screen install made on this host keeps a service worker that
    answers from its cache. The browser asks for the worker's script again
    sooner or later; what it gets now removes the worker and its caches."""

    def test_the_worker_script_is_answered_as_a_script(self, client):
        response = client.get("/service-worker.js")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("application/javascript")

    def test_it_is_never_served_from_a_cache(self, client):
        assert "no-store" in client.get("/service-worker.js").headers["cache-control"]

    def test_it_removes_itself_and_its_caches(self, client):
        script = client.get("/service-worker.js").text
        assert "registration.unregister()" in script
        assert "caches.delete" in script
        assert "skipWaiting" in script

    def test_it_answers_no_request_itself(self, client):
        """No fetch handler: from the moment it is active every request goes
        to the network, where the redirects above take over."""
        assert "'fetch'" not in client.get("/service-worker.js").text
        assert '"fetch"' not in client.get("/service-worker.js").text

    def test_it_leaves_an_open_window_alone(self, client):
        """The page reloads itself when its worker is replaced, unless a game
        is on screen; the worker does not take that decision from it."""
        script = client.get("/service-worker.js").text
        assert ".navigate(" not in script
        assert "postMessage" not in script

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
