"""
Tests for self-service account deletion (erasure spec § C).

Covers GET /api/auth/me/delete-preview and DELETE /api/auth/me:

- unauthenticated is rejected; there is no way to name another user
- the preview mutates nothing
- a Supabase admin failure aborts BEFORE anything local is touched
- the sole-coach split: blocked when others are on the team, cascaded only
  behind an explicit confirmation when the account is the team's only member
- after a successful delete the user cannot be resolved and no membership,
  invite, game or version file survives

The Supabase admin API is NEVER called for real. Every test either patches
``account_deletion.delete_supabase_auth_user`` outright or clears the config so
the "not configured" branch fires without touching the network.

Every request goes to the app as production starts it: the ``client`` fixture
runs the app's startup, so what these tests exercise is what a server does.

Run: pytest breakside_server/test_account_deletion.py
"""
import json
import logging
import time
from types import SimpleNamespace

import jwt
import pytest
from fastapi.testclient import TestClient

# Long enough to be a signing secret (auth/jwt_validation.py refuses less).
TOKEN_SECRET = "account-deletion-tests-" + "s" * 32


SOLO = {"id": "acct-solo", "email": "solo@test", "role": "authenticated"}
SHARED_COACH = {"id": "acct-shared-coach", "email": "shared@test", "role": "authenticated"}
CO_COACH = {"id": "acct-co-coach", "email": "co@test", "role": "authenticated"}
VIEWER = {"id": "acct-viewer", "email": "viewer@test", "role": "authenticated"}
OUTSIDER = {"id": "acct-outsider", "email": "out@test", "role": "authenticated"}

SOLO_GAME = "2026-08-01_Solo-Team_vs_Rivals_s0l0"
SHARED_GAME = "2026-08-02_Shared-Team_vs_Rivals_5h4r"
CO_GAME = "2026-08-03_Co-Team_vs_Rivals_c0c0"


# =============================================================================
# Fixtures
# =============================================================================

@pytest.fixture
def seeded(isolated_data, monkeypatch):
    """Function-scoped isolated data dir (conftest's ``isolated_data``, which
    redirects every storage module, the erasure list and the email lists).
    Deletion is destructive, so no test may inherit another's leftovers.

    Seeds four positions the sole-coach logic has to tell apart:

    * ``Solo Team``   — SOLO is the only member. Cascade candidate.
    * ``Shared Team`` — SHARED_COACH is the only coach, VIEWER is also a
                        member. Blocks deletion.
    * ``Co Team``     — SHARED_COACH and CO_COACH both coach it. Survives.
    * SOLO also holds a viewer membership on ``Co Team`` so the
      "membership goes, team carries on" path is exercised too.
    """
    from storage import (
        game_storage, team_storage, player_storage, user_storage,
        membership_storage, share_storage, invite_storage, event_storage,
        index_storage,
    )

    tmp_path = isolated_data
    monkeypatch.setenv("BREAKSIDE_AUTH_REQUIRED", "true")
    # The app's startup refuses to run with auth on and nothing to check a
    # token against.
    monkeypatch.setenv("SUPABASE_JWT_SECRET", TOKEN_SECRET)

    # --- players (names live in the ids, which is the whole point of § A) ---
    solo_player = player_storage.save_player({"name": "Solo Only Player"})
    shared_player = player_storage.save_player({"name": "Shared Player"})

    solo_team = team_storage.save_team(
        {"name": "Solo Team", "playerIds": [solo_player]})
    shared_team = team_storage.save_team(
        {"name": "Shared Team", "playerIds": [shared_player]})
    co_team = team_storage.save_team({"name": "Co Team", "playerIds": []})

    for user in (SOLO, SHARED_COACH, CO_COACH, VIEWER, OUTSIDER):
        user_storage.create_or_update_user(user["id"], user["email"])

    membership_storage.create_membership(solo_team, SOLO["id"], "coach")
    membership_storage.create_membership(shared_team, SHARED_COACH["id"], "coach")
    membership_storage.create_membership(shared_team, VIEWER["id"], "viewer")
    membership_storage.create_membership(co_team, SHARED_COACH["id"], "coach")
    # invited_by points at SOLO so the scrub of *other people's* records has
    # something to redact.
    membership_storage.create_membership(
        co_team, CO_COACH["id"], "coach", invited_by=SOLO["id"])
    membership_storage.create_membership(co_team, SOLO["id"], "viewer")

    for game_id, team_id, name in (
        (SOLO_GAME, solo_team, "Solo Team"),
        (SHARED_GAME, shared_team, "Shared Team"),
        (CO_GAME, co_team, "Co Team"),
    ):
        game_storage.save_game_version(game_id, {
            "id": game_id, "teamId": team_id, "team": name,
            "opponent": "Rivals", "points": [],
        })
        # A second write mints a version backup — the spec's "at least one
        # version file" requirement, and what a cascade must take with it.
        game_storage.save_game_version(game_id, {
            "id": game_id, "teamId": team_id, "team": name,
            "opponent": "Rivals", "points": [{"players": []}],
        })

    event_storage.save_event({"name": "Solo Tourney", "teamId": solo_team})
    invite_storage.create_invite(solo_team, "viewer", SOLO["id"])
    invite_storage.create_invite(co_team, "viewer", SOLO["id"])
    share_storage.create_share_link(CO_GAME, co_team, SOLO["id"])
    index_storage.rebuild_index()

    yield {
        "data_dir": tmp_path,
        "solo_team": solo_team,
        "shared_team": shared_team,
        "co_team": co_team,
        "solo_player": solo_player,
        "shared_player": shared_player,
    }

    from main import app
    app.dependency_overrides.clear()


@pytest.fixture
def client(seeded):
    """The app, started the way a server starts it.

    ``with`` is what runs the startup and shutdown code. A client made
    without it talks to an app that never started, and whatever startup would
    have set up is then missing from every test.
    """
    from main import app
    with TestClient(app) as started:
        yield started
    app.dependency_overrides.clear()


@pytest.fixture
def quiet_client(seeded):
    """As ``client``, but a server error comes back as a 500 response instead
    of being raised into the test."""
    from main import app
    with TestClient(app, raise_server_exceptions=False) as started:
        yield started
    app.dependency_overrides.clear()


@pytest.fixture
def no_supabase_calls(monkeypatch):
    """Make a real Supabase admin call impossible for the whole test.

    Belt and braces on top of patching ``delete_supabase_auth_user``: if a code
    path ever reached httpx, this turns it into a loud failure instead of a
    request against a live project with the service key in the environment.
    """
    import httpx

    def _explode(*args, **kwargs):
        raise AssertionError("a test tried to make a real HTTP call")

    monkeypatch.setattr(httpx.AsyncClient, "request", _explode)
    monkeypatch.setattr(httpx.AsyncClient, "delete", _explode)


def _route_paths(routes):
    """Every route path the app serves, whatever Starlette wraps them in.

    Starlette < 1.0 listed the included routers' routes flat on app.routes,
    each with a `path`; 1.x lists one `_IncludedRouter` per include, whose
    routes sit on `original_router`. Walk both shapes, so the guard below
    keeps seeing the auth routes rather than an empty set.
    """
    paths = set()
    for route in routes:
        path = getattr(route, "path", None)
        if path:
            paths.add(path)
        inner = getattr(route, "original_router", None) or getattr(route, "router", None)
        nested = getattr(inner, "routes", None) if inner is not None else getattr(route, "routes", None)
        if nested:
            paths |= _route_paths(nested)
    return paths


def _as(user):
    from main import app
    from auth.jwt_validation import get_current_user, get_optional_user
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_optional_user] = lambda: user


def _allow_auth_delete(monkeypatch, recorder=None):
    """Stub the Supabase admin call with a success. Never touches the network."""
    import account_deletion

    async def _fake(user_id):
        if recorder is not None:
            recorder.append(user_id)

    monkeypatch.setattr(account_deletion, "delete_supabase_auth_user", _fake)


def _snapshot(data_dir):
    """Every file under the data dir, with contents. Used to prove no mutation."""
    return {
        str(p.relative_to(data_dir)): p.read_bytes()
        for p in sorted(data_dir.rglob("*")) if p.is_file()
    }


def _token(user, lifetime=3600):
    """A sign-in token for ``user`` as the server's shared secret signs one."""
    now = int(time.time())
    return jwt.encode(
        {"sub": user["id"], "email": user["email"], "aud": "authenticated",
         "role": "authenticated", "iat": now, "exp": now + lifetime},
        TOKEN_SECRET, algorithm="HS256")


def _bearer(user):
    return {"Authorization": f"Bearer {_token(user)}"}


def _signed_in_for_real():
    """Drop the stand-in sign-in, so requests are checked by their token."""
    from main import app
    app.dependency_overrides.clear()


def _log_text(caplog):
    return "\n".join(record.getMessage() for record in caplog.records)


# =============================================================================
# Authorization
# =============================================================================

class TestSelfOnly:
    def test_preview_requires_auth(self, client):
        assert client.get("/api/auth/me/delete-preview").status_code == 401

    def test_delete_requires_auth(self, client):
        assert client.delete("/api/auth/me").status_code == 401

    def test_delete_ignores_a_body_naming_someone_else(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        """There is no target-user parameter, so a body claiming one is inert.

        The route deletes whoever the JWT says, and nothing else — this pins
        that a hand-rolled request cannot redirect it at another account.
        """
        from storage import user_storage

        recorder = []
        _allow_auth_delete(monkeypatch, recorder)
        _as(SOLO)
        response = client.request(
            "DELETE", "/api/auth/me?confirm_erase_teams=true",
            json={"userId": OUTSIDER["id"], "id": OUTSIDER["id"]},
        )

        assert response.status_code == 200, response.text
        assert recorder == [SOLO["id"]]
        assert user_storage.get_user(OUTSIDER["id"]) is not None
        assert user_storage.get_user(SOLO["id"]) is None

    def test_no_route_accepts_a_user_id_path_parameter(self):
        """A belt-and-braces guard against someone adding one later."""
        from main import app
        paths = _route_paths(app.routes)
        assert "/api/auth/me/delete-preview" in paths
        assert not any(
            p.startswith("/api/auth/") and "{" in p for p in paths
        ), "auth routes must never take a path parameter"


# =============================================================================
# Preview
# =============================================================================

class TestPreview:
    def test_preview_mutates_nothing(self, client, seeded, no_supabase_calls):
        before = _snapshot(seeded["data_dir"])
        _as(SOLO)
        assert client.get("/api/auth/me/delete-preview").status_code == 200
        assert _snapshot(seeded["data_dir"]) == before

    def test_preview_counts_the_solo_cascade(self, client, seeded):
        _as(SOLO)
        body = client.get("/api/auth/me/delete-preview").json()

        will = body["willErase"]
        assert will["teams"] == 1
        assert will["games"] == 1
        assert will["versions"] >= 1, "version backups must be counted"
        assert will["events"] == 1
        # Solo Team's invite (cascaded) + the one SOLO minted on Co Team.
        assert will["invites"] == 2
        # Solo Team's own membership + the viewer membership on Co Team.
        assert will["memberships"] == 2
        # The one player who is on Solo Team and nowhere else goes with it.
        assert will["players"] == 1

        assert body["canDelete"] is True
        assert body["requiresTeamCascadeConfirmation"] is True
        assert [t["teamId"] for t in body["teamsToErase"]] == [seeded["solo_team"]]

    def test_preview_says_which_players_go_and_which_links_stay(self, client, seeded):
        _as(SOLO)
        warnings = " ".join(client.get("/api/auth/me/delete-preview").json()["warnings"])
        assert "1 player on no other team will be permanently erased" in warnings
        assert "share link" in warnings

    def test_preview_matches_what_the_delete_then_does(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        _allow_auth_delete(monkeypatch)
        _as(SOLO)
        promised = client.get("/api/auth/me/delete-preview").json()["willErase"]
        done = client.request(
            "DELETE", "/api/auth/me?confirm_erase_teams=true").json()["erased"]
        assert done == promised

    def test_preview_excludes_records_the_cascade_will_delete(self, seeded):
        """The redaction warning must not promise anything about doomed data.

        At preview time the solo team's own share and invite are still on disk
        and still name the user, so an unfiltered dry run counts them — and
        then tells a solo coach with no surviving teams that their ID will be
        replaced on "teams that continue without you". It won't; those files
        are about to be deleted outright.
        """
        import account_deletion

        before = _snapshot(seeded["data_dir"])
        everything = account_deletion._scrub_user_references(
            SOLO["id"], "", dry_run=True)
        survivors = account_deletion._scrub_user_references(
            SOLO["id"], "", dry_run=True, skip_team_ids=[seeded["solo_team"]])

        assert everything > survivors
        assert _snapshot(seeded["data_dir"]) == before, "a dry run must not write"

    def test_preview_blocks_the_sole_coach_of_a_shared_team(self, client, seeded):
        _as(SHARED_COACH)
        body = client.get("/api/auth/me/delete-preview").json()

        assert body["canDelete"] is False
        assert [t["teamId"] for t in body["blockingTeams"]] == [seeded["shared_team"]]
        assert body["blockingTeams"][0]["otherMemberCount"] == 1
        # Co Team has another coach, so it is neither blocking nor erased.
        assert body["teamsToErase"] == []
        assert "Shared Team" in " ".join(body["blockers"])

    def test_preview_for_a_user_with_nothing(self, client, seeded, no_supabase_calls):
        _as(OUTSIDER)
        body = client.get("/api/auth/me/delete-preview").json()
        assert body["canDelete"] is True
        assert body["requiresTeamCascadeConfirmation"] is False
        assert body["willErase"] == {
            "players": 0, "teams": 0, "games": 0, "versions": 0,
            "events": 0, "memberships": 0, "shares": 0, "invites": 0,
        }


# =============================================================================
# Supabase failure must abort before anything local is touched
# =============================================================================

class TestAuthIdentityFailure:
    def test_missing_service_key_deletes_nothing(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        import config
        monkeypatch.setattr(config, "SUPABASE_SECRET_KEY", "")
        monkeypatch.setattr(config, "SUPABASE_SERVICE_KEY", "")
        monkeypatch.setattr(config, "SUPABASE_URL", "https://example.invalid")

        before = _snapshot(seeded["data_dir"])
        _as(SOLO)
        response = client.request(
            "DELETE", "/api/auth/me?confirm_erase_teams=true")

        assert response.status_code == 503
        assert response.json()["detail"]["deletedAnything"] is False
        assert _snapshot(seeded["data_dir"]) == before

    def test_admin_api_error_deletes_nothing(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        """The user file and the memberships must both still be there."""
        import account_deletion
        from storage import membership_storage, user_storage

        async def _fail(user_id):
            raise account_deletion.AuthIdentityDeletionFailed("boom")

        monkeypatch.setattr(account_deletion, "delete_supabase_auth_user", _fail)

        before = _snapshot(seeded["data_dir"])
        _as(SOLO)
        response = client.request(
            "DELETE", "/api/auth/me?confirm_erase_teams=true")

        assert response.status_code == 502
        assert user_storage.get_user(SOLO["id"]) is not None
        assert len(membership_storage.get_user_memberships(SOLO["id"])) == 2
        assert _snapshot(seeded["data_dir"]) == before

    def test_unconfigured_server_reports_not_configured(self, seeded, monkeypatch):
        """The 503-vs-502 distinction comes from this flag, not the status."""
        import asyncio

        import account_deletion
        import config

        monkeypatch.setattr(config, "SUPABASE_SECRET_KEY", "")
        monkeypatch.setattr(config, "SUPABASE_SERVICE_KEY", "")
        with pytest.raises(account_deletion.AuthIdentityDeletionFailed) as exc:
            asyncio.run(account_deletion.delete_supabase_auth_user("whoever"))
        assert exc.value.configured is False


# =============================================================================
# Which admin key is sent, and on which headers
# =============================================================================

# Shaped like the two kinds of key, assembled so that neither is a literal a
# secret scanner could mistake for a real one.
SECRET_API_KEY = "sb_secret_" + "example-not-a-real-key"
LEGACY_SERVICE_KEY = ".".join(
    ["eyJhbGciOiJIUzI1NiJ9", "eyJyb2xlIjoic2VydmljZV9yb2xlIn0", "bm90LWEtcmVhbC1zaWduYXR1cmU"])


class TestAdminKey:
    def _delete(self, monkeypatch, *, secret_key, service_key, status=200,
                project_url="https://project.example.test/"):
        """Run the Supabase call against a stubbed HTTP client; return what it sent."""
        import asyncio

        import httpx

        import account_deletion
        import config

        sent = {}

        async def _fake_delete(client, url, **kwargs):
            sent["url"] = url
            sent["headers"] = dict(kwargs.get("headers") or {})
            return httpx.Response(status, json={})

        monkeypatch.setattr(httpx.AsyncClient, "delete", _fake_delete)
        monkeypatch.setattr(config, "SUPABASE_URL", project_url)
        monkeypatch.setattr(config, "SUPABASE_SECRET_KEY", secret_key)
        monkeypatch.setattr(config, "SUPABASE_SERVICE_KEY", service_key)
        asyncio.run(account_deletion.delete_supabase_auth_user("user-123"))
        return sent

    def test_a_secret_api_key_goes_on_the_apikey_header_only(self, monkeypatch):
        """It is not a JWT; Supabase says to send it on apikey, not as a bearer token."""
        sent = self._delete(monkeypatch, secret_key=SECRET_API_KEY, service_key="")
        assert sent["url"] == "https://project.example.test/auth/v1/admin/users/user-123"
        assert sent["headers"] == {"apikey": SECRET_API_KEY}

    def test_the_legacy_service_key_still_goes_on_both_headers(self, monkeypatch):
        sent = self._delete(monkeypatch, secret_key="", service_key=LEGACY_SERVICE_KEY)
        assert sent["headers"] == {
            "apikey": LEGACY_SERVICE_KEY,
            "Authorization": f"Bearer {LEGACY_SERVICE_KEY}",
        }

    def test_the_secret_api_key_wins_when_both_are_set(self, monkeypatch):
        sent = self._delete(
            monkeypatch, secret_key=SECRET_API_KEY, service_key=LEGACY_SERVICE_KEY)
        assert sent["headers"] == {"apikey": SECRET_API_KEY}

    def test_surrounding_whitespace_in_the_setting_is_not_sent(self, monkeypatch):
        sent = self._delete(monkeypatch, secret_key=f"  {SECRET_API_KEY}\n", service_key="")
        assert sent["headers"] == {"apikey": SECRET_API_KEY}

    def test_a_blank_secret_api_key_does_not_hide_the_legacy_key(self, monkeypatch):
        """A line left as ``SUPABASE_SECRET_KEY= `` must not turn deletion off
        on a server whose legacy key is still set."""
        sent = self._delete(monkeypatch, secret_key="  \n", service_key=LEGACY_SERVICE_KEY)
        assert sent["headers"]["apikey"] == LEGACY_SERVICE_KEY

    def test_whitespace_around_the_project_url_does_not_reach_the_address(self, monkeypatch):
        """A wrong address answers 404, and a 404 reads as "already gone"."""
        sent = self._delete(
            monkeypatch, secret_key=SECRET_API_KEY, service_key="",
            project_url=" https://project.example.test/ \n")
        assert sent["url"] == "https://project.example.test/auth/v1/admin/users/user-123"

    def test_a_refusal_is_still_a_failure_with_the_new_key(self, monkeypatch):
        import account_deletion

        with pytest.raises(account_deletion.AuthIdentityDeletionFailed) as exc:
            self._delete(monkeypatch, secret_key=SECRET_API_KEY, service_key="", status=401)
        assert exc.value.configured is True
        assert SECRET_API_KEY not in str(exc.value)


# =============================================================================
# The sole-coach decision
# =============================================================================

class TestSoleCoach:
    def test_sole_coach_of_a_shared_team_is_refused(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        """Deleting must neither orphan nor destroy a team others still use.

        409 with the offending team named, and — crucially — the refusal
        happens before the Supabase call, so the account is fully intact.
        """
        recorder = []
        _allow_auth_delete(monkeypatch, recorder)

        before = _snapshot(seeded["data_dir"])
        _as(SHARED_COACH)
        response = client.request(
            "DELETE", "/api/auth/me?confirm_erase_teams=true")

        assert response.status_code == 409
        detail = response.json()["detail"]
        assert detail["reason"] == "team_handover_required"
        assert [t["teamId"] for t in detail["teams"]] == [seeded["shared_team"]]
        assert recorder == [], "must not touch the auth identity when refusing"
        assert _snapshot(seeded["data_dir"]) == before

    def test_handing_over_coaching_unblocks_the_delete(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        """The remedy the error message points at actually works."""
        from storage import membership_storage

        _allow_auth_delete(monkeypatch)

        viewer_membership = membership_storage.get_user_team_membership(
            VIEWER["id"], seeded["shared_team"])
        membership_storage.update_membership_role(viewer_membership["id"], "coach")

        _as(SHARED_COACH)
        response = client.request("DELETE", "/api/auth/me")

        assert response.status_code == 200, response.text
        # Shared Team keeps its games — the promoted coach still has them.
        from storage import game_storage
        assert game_storage.game_exists(SHARED_GAME)

    def test_cascade_requires_explicit_confirmation(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        recorder = []
        _allow_auth_delete(monkeypatch, recorder)

        before = _snapshot(seeded["data_dir"])
        _as(SOLO)
        response = client.request("DELETE", "/api/auth/me")

        assert response.status_code == 409
        assert response.json()["detail"]["reason"] == "team_cascade_not_confirmed"
        assert recorder == []
        assert _snapshot(seeded["data_dir"]) == before

    def test_confirmed_cascade_erases_the_sole_member_team(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        from storage import event_storage, game_storage, team_storage

        _allow_auth_delete(monkeypatch)
        _as(SOLO)
        response = client.request(
            "DELETE", "/api/auth/me?confirm_erase_teams=true")

        assert response.status_code == 200, response.text
        assert response.json()["erased"]["teams"] == 1

        assert not team_storage.team_exists(seeded["solo_team"])
        assert not game_storage.game_exists(SOLO_GAME)
        assert not (seeded["data_dir"] / "games" / SOLO_GAME).exists(), \
            "the game directory, versions/ included, must be gone"
        assert event_storage.list_team_events(seeded["solo_team"]) == []

        # A team this user merely viewed is untouched.
        assert team_storage.team_exists(seeded["co_team"])
        assert game_storage.game_exists(CO_GAME)

    def test_cascade_leaves_other_peoples_teams_alone(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        from storage import game_storage, membership_storage, team_storage

        _allow_auth_delete(monkeypatch)
        _as(SOLO)
        client.request("DELETE", "/api/auth/me?confirm_erase_teams=true")

        assert team_storage.team_exists(seeded["shared_team"])
        assert game_storage.game_exists(SHARED_GAME)
        assert len(membership_storage.get_team_memberships(seeded["co_team"])) == 2


# =============================================================================
# What survives a successful delete
# =============================================================================

class TestAfterDeletion:
    @pytest.fixture(autouse=True)
    def _deleted(self, client, seeded, monkeypatch, no_supabase_calls):
        _allow_auth_delete(monkeypatch)
        _as(SOLO)
        self.response = client.request(
            "DELETE", "/api/auth/me?confirm_erase_teams=true")
        assert self.response.status_code == 200, self.response.text

    def test_user_cannot_be_resolved(self, seeded):
        from storage import user_storage
        assert user_storage.get_user(SOLO["id"]) is None
        assert user_storage.user_exists(SOLO["id"]) is False
        assert SOLO["id"] not in [u["id"] for u in user_storage.list_users()]
        assert self.response.json()["userRecordDeleted"] is True

    def test_every_membership_is_gone(self, seeded):
        from storage import membership_storage
        assert membership_storage.get_user_memberships(SOLO["id"]) == []
        assert membership_storage.get_user_teams(SOLO["id"]) == []
        index = membership_storage._index.load()
        assert SOLO["id"] not in index.get("byUser", {})

    def test_invites_minted_by_the_user_are_gone(self, seeded):
        from storage import invite_storage
        remaining = invite_storage.list_team_invites(seeded["co_team"])
        assert [i for i in remaining if i["createdBy"] == SOLO["id"]] == []

    def test_the_user_id_appears_nowhere_on_disk(self, seeded):
        """The strongest available assertion for § C: nothing references them.

        Deliberately a grep of the whole serialized tree rather than a list of
        known files — a reference we forgot to clean is exactly the failure
        mode this feature exists to prevent.
        """
        hits = [
            str(p.relative_to(seeded["data_dir"]))
            for p in seeded["data_dir"].rglob("*")
            if p.is_file() and SOLO["id"].encode() in p.read_bytes()
        ]
        assert hits == [], f"deleted user id still referenced in {hits}"

    def test_surviving_share_stays_live_but_anonymous(self, seeded):
        """Other people's data is redacted, never destroyed.

        A share the deleted user created on a team that carries on is still
        being watched by that team's parents; revoking it would be collateral
        damage. The reference to the deleted account goes instead.
        """
        from storage import share_storage

        shares = share_storage.list_game_shares(CO_GAME)
        assert len(shares) == 1
        share = shares[0]
        assert share_storage.is_share_valid(share), "must not be revoked"
        assert share["createdBy"] != SOLO["id"]
        assert share["createdBy"].startswith("deleted-user-")

    def test_another_users_membership_is_kept_but_redacted(self, seeded):
        from storage import membership_storage

        membership = membership_storage.get_user_team_membership(
            CO_COACH["id"], seeded["co_team"])
        assert membership is not None, "must not delete somebody else's membership"
        assert membership["invitedBy"] != SOLO["id"]
        assert membership["invitedBy"].startswith("deleted-user-")

    def test_scrub_count_is_reported(self):
        assert self.response.json()["referencesScrubbed"] >= 2

    def test_index_has_no_dangling_entries_for_the_erased_team(self, seeded):
        from storage import index_storage
        index = index_storage.get_index()
        assert seeded["solo_team"] not in index.get("teamGames", {})
        assert SOLO_GAME not in index.get("gameRoster", {})
        assert seeded["solo_player"] not in index.get("playerTeams", {})

    def test_deleting_again_is_idempotent(self, client, seeded, monkeypatch):
        """A retry must be a no-op, not a 500 (spec § Non-negotiables)."""
        _allow_auth_delete(monkeypatch)
        _as(SOLO)
        again = client.request("DELETE", "/api/auth/me?confirm_erase_teams=true")
        assert again.status_code == 200, again.text
        assert again.json()["erased"] == {
            "players": 0, "teams": 0, "games": 0, "versions": 0,
            "events": 0, "memberships": 0, "shares": 0, "invites": 0,
        }
        assert again.json()["userRecordDeleted"] is False


# =============================================================================
# What goes with a team that was this account's alone
# =============================================================================

class TestTeamsErasedWithTheAccount:
    """The team goes the way an erased team goes, with all that entails."""

    def _delete(self, client, monkeypatch, user=SOLO):
        _allow_auth_delete(monkeypatch)
        _as(user)
        response = client.request("DELETE", "/api/auth/me?confirm_erase_teams=true")
        assert response.status_code == 200, response.text
        return response.json()

    def test_the_team_cannot_be_created_again_afterwards(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        """A device that still holds the team must not be able to send it back."""
        self._delete(client, monkeypatch)

        _as(OUTSIDER)
        response = client.post(
            "/api/teams", json={"id": seeded["solo_team"], "name": "Solo Team"})

        assert response.status_code == 410

    def test_the_players_who_were_only_on_that_team_are_erased(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        from storage import player_storage

        result = self._delete(client, monkeypatch)

        assert result["erased"]["players"] == 1
        assert not player_storage.player_exists(seeded["solo_player"])
        assert player_storage.player_exists(seeded["shared_player"])

    def test_a_player_who_is_also_on_another_team_stays(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        from storage import index_storage, player_storage, team_storage

        co_team = team_storage.get_team(seeded["co_team"])
        co_team["playerIds"] = [seeded["solo_player"]]
        team_storage.save_team(co_team, seeded["co_team"])
        index_storage.rebuild_index()

        result = self._delete(client, monkeypatch)

        assert result["erased"]["players"] == 0
        assert player_storage.player_exists(seeded["solo_player"])
        assert team_storage.get_team(seeded["co_team"])["playerIds"] == [seeded["solo_player"]]

    def test_a_player_in_another_teams_games_goes_and_that_game_is_untouched(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        """On no other roster, but in the history of a team that carries on:
        the record goes with the team it belonged to, and that history is not
        this account's to rewrite."""
        from storage import game_storage, index_storage, player_storage

        game = game_storage.get_game_current(CO_GAME)
        game["rosterSnapshot"] = {"players": [
            {"id": seeded["solo_player"], "name": "Solo Only Player"}]}
        game_storage.save_game_version(CO_GAME, game)
        index_storage.rebuild_index()
        before = (seeded["data_dir"] / "games" / CO_GAME / "current.json").read_bytes()

        _as(SOLO)
        preview = client.get("/api/auth/me/delete-preview").json()
        assert preview["willErase"]["players"] == 1
        assert "kept" not in " ".join(preview["warnings"])

        result = self._delete(client, monkeypatch)

        assert result["erased"]["players"] == 1
        assert not player_storage.player_exists(seeded["solo_player"])
        assert (seeded["data_dir"] / "games" / CO_GAME / "current.json").read_bytes() == before

    def _name_in_the_co_teams_game(self, *players):
        """Put players into a game of Co Team, which carries on."""
        from storage import game_storage, index_storage

        game = game_storage.get_game_current(CO_GAME)
        game["rosterSnapshot"] = {"players": [
            {"id": player_id, "name": name} for player_id, name in players]}
        game_storage.save_game_version(CO_GAME, game)
        index_storage.rebuild_index()

    def test_the_preview_says_that_another_teams_records_of_such_a_player_stay(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        """The player goes with the team. What a team that carries on wrote
        down about them does not, and the person is told before confirming:
        the same line as for a record on no roster."""
        self._name_in_the_co_teams_game((seeded["solo_player"], "Solo Only Player"))

        _as(SOLO)
        preview = client.get("/api/auth/me/delete-preview").json()

        assert preview["willErase"]["players"] == 1
        said = [w for w in preview["warnings"] if "another team" in w]
        assert said == [
            "1 of those players is also in another team's games, events or "
            "email lists. The record is erased; what another team has written "
            "down is that team's and stays as it is. To have a name taken out "
            "there, write to us."
        ]
        # ...and the answer to the deletion itself says it again.
        result = self._delete(client, monkeypatch)
        assert said[0] in result["warnings"]

    def test_it_says_nothing_of_the_kind_when_no_other_team_names_the_player(
        self, client, seeded
    ):
        _as(SOLO)
        preview = client.get("/api/auth/me/delete-preview").json()

        assert preview["willErase"]["players"] == 1
        assert not any("another team" in w for w in preview["warnings"])

    def test_players_of_the_team_and_records_on_no_roster_are_counted_together(
        self, client, seeded
    ):
        from storage import player_storage

        loose = player_storage.save_player(
            {"name": "Loose Player", "createdBy": SOLO["id"]})
        self._name_in_the_co_teams_game(
            (seeded["solo_player"], "Solo Only Player"), (loose, "Loose Player"))

        _as(SOLO)
        preview = client.get("/api/auth/me/delete-preview").json()

        assert preview["willErase"]["players"] == 2
        said = [w for w in preview["warnings"] if "another team" in w]
        assert len(said) == 1
        assert said[0].startswith(
            "2 of those players are also in another team's games, events or email lists.")

    def test_a_team_that_goes_with_the_account_too_is_not_another_team(
        self, client, seeded
    ):
        """Its documents go with the account as well, so nothing of the
        player stays in them."""
        from storage import game_storage, index_storage, membership_storage, team_storage

        second = team_storage.save_team({"name": "Solo Team Two", "playerIds": []})
        membership_storage.create_membership(second, SOLO["id"], "coach")
        second_game = "2026-08-04_Solo-Team-Two_vs_Rivals_5ec0"
        game_storage.save_game_version(second_game, {
            "id": second_game, "teamId": second, "team": "Solo Team Two",
            "opponent": "Rivals", "points": [],
            "rosterSnapshot": {"players": [
                {"id": seeded["solo_player"], "name": "Solo Only Player"}]},
        })
        index_storage.rebuild_index()

        _as(SOLO)
        preview = client.get("/api/auth/me/delete-preview").json()

        assert preview["willErase"]["teams"] == 2
        assert preview["willErase"]["players"] == 1
        assert not any("another team" in w for w in preview["warnings"])

    def test_two_teams_that_share_a_player_count_that_player_once(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        """Last season's team and this season's, with the same players: the
        preview has to say what the delete then does."""
        from storage import index_storage, membership_storage, player_storage, team_storage

        second = team_storage.save_team(
            {"name": "Solo Team Two", "playerIds": [seeded["solo_player"]]})
        membership_storage.create_membership(second, SOLO["id"], "coach")
        index_storage.rebuild_index()

        _as(SOLO)
        preview = client.get("/api/auth/me/delete-preview").json()
        assert preview["willErase"]["teams"] == 2
        assert preview["willErase"]["players"] == 1

        result = self._delete(client, monkeypatch)

        assert result["erased"]["teams"] == 2
        assert result["erased"]["players"] == 1
        assert not player_storage.player_exists(seeded["solo_player"])

    def test_the_teams_email_lists_go_with_it(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        from storage import mail_storage

        mail_storage.create_mail_directory(seeded["solo_team"], "soloteam", "Solo Team")
        mail_storage.add_mail_contact(seeded["solo_team"], {
            "kind": "other", "name": "Morgan Vale", "emails": ["morgan@example.test"]})

        self._delete(client, monkeypatch)

        assert mail_storage.get_mail_directory(seeded["solo_team"]) is None
        assert not (seeded["data_dir"] / "mail" / seeded["solo_team"]).exists()

    def test_share_links_to_the_teams_events_go_with_it(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        from storage import event_storage, share_storage

        event_id = event_storage.list_team_events(seeded["solo_team"])[0]["id"]
        share = share_storage.create_event_share_link(
            event_id, seeded["solo_team"], SOLO["id"])

        _as(SOLO)
        assert client.get("/api/auth/me/delete-preview").json()["willErase"]["shares"] == 1
        result = self._delete(client, monkeypatch)

        assert result["erased"]["shares"] == 1
        assert share_storage.get_share_by_hash(share["hash"]) is None

    def test_what_is_left_of_a_team_whose_record_is_gone_goes_too(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        """The record was deleted and its games were left behind. This account
        is the only one that can still reach them, so they go with it."""
        from storage import game_storage, team_storage

        team_storage.delete_team(seeded["solo_team"])

        _as(SOLO)
        preview = client.get("/api/auth/me/delete-preview").json()
        assert [t["teamId"] for t in preview["teamsToErase"]] == [seeded["solo_team"]]
        assert preview["willErase"]["games"] == 1
        assert preview["willErase"]["teams"] == 0

        self._delete(client, monkeypatch)

        assert not game_storage.game_exists(SOLO_GAME)

    def test_a_membership_of_a_team_with_nothing_left_is_simply_removed(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        from storage import erasure, membership_storage, team_storage

        erasure.erase_team(seeded["solo_team"])
        membership_storage.create_membership(seeded["solo_team"], SOLO["id"], "coach")
        assert not team_storage.team_exists(seeded["solo_team"])

        _as(SOLO)
        preview = client.get("/api/auth/me/delete-preview").json()
        assert preview["teamsToErase"] == []
        assert preview["requiresTeamCascadeConfirmation"] is False

        _allow_auth_delete(monkeypatch)
        assert client.request("DELETE", "/api/auth/me").status_code == 200
        assert membership_storage.get_user_memberships(SOLO["id"]) == []


# =============================================================================
# Player records only this account could reach
# =============================================================================

class TestPlayersOnNoTeam:
    def _own_player(self, name):
        from storage import player_storage
        return player_storage.save_player({"name": name, "createdBy": CO_COACH["id"]})

    def _delete(self, client, monkeypatch):
        _allow_auth_delete(monkeypatch)
        _as(CO_COACH)
        response = client.request("DELETE", "/api/auth/me")
        assert response.status_code == 200, response.text
        return response.json()

    def test_a_record_on_no_team_is_deleted_with_its_creator(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        """Nobody else can open, edit or erase it once the account is gone."""
        from storage import player_storage

        loose = self._own_player("Loose Player")

        _as(CO_COACH)
        preview = client.get("/api/auth/me/delete-preview").json()
        assert preview["willErase"]["players"] == 1

        result = self._delete(client, monkeypatch)

        assert result["erased"]["players"] == 1
        assert not player_storage.player_exists(loose)

    def test_a_record_that_a_teams_games_still_name_goes_and_the_game_stays(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        """Nobody but this account could reach the record, so it goes with
        the account. The game is that team's and says what it said."""
        from storage import game_storage, index_storage, player_storage

        former = self._own_player("Former Player")
        game = game_storage.get_game_current(CO_GAME)
        game["rosterSnapshot"] = {"players": [{"id": former, "name": "Former Player"}]}
        game_storage.save_game_version(CO_GAME, game)
        index_storage.rebuild_index()

        _as(CO_COACH)
        preview = client.get("/api/auth/me/delete-preview").json()
        assert preview["willErase"]["players"] == 1
        assert any("another team" in w and "stays as it is" in w for w in preview["warnings"])

        result = self._delete(client, monkeypatch)

        assert result["erased"]["players"] == 1
        assert not player_storage.player_exists(former)
        assert game_storage.get_game_current(CO_GAME)["rosterSnapshot"]["players"][0]["id"] == former

    def test_a_record_on_a_roster_is_kept(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        from storage import index_storage, player_storage, team_storage

        rostered = self._own_player("Rostered Player")
        co_team = team_storage.get_team(seeded["co_team"])
        co_team["playerIds"] = [rostered]
        team_storage.save_team(co_team, seeded["co_team"])
        index_storage.rebuild_index()

        result = self._delete(client, monkeypatch)

        assert result["erased"]["players"] == 0
        assert player_storage.player_exists(rostered)

    def test_somebody_elses_record_on_no_team_is_left_alone(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        from storage import player_storage

        theirs = player_storage.save_player(
            {"name": "Their Player", "createdBy": SHARED_COACH["id"]})

        self._delete(client, monkeypatch)

        assert player_storage.player_exists(theirs)


# =============================================================================
# The sign-in token of a deleted account
# =============================================================================

class TestTheTokenAfterwards:
    """A token is checked without asking the sign-in service, so the one in
    the deleted person's browser stays valid until it expires. The server
    refuses it from the moment the account is deleted."""

    def _delete_with_token(self, client, monkeypatch, user=OUTSIDER):
        _allow_auth_delete(monkeypatch)
        _signed_in_for_real()
        assert client.get("/api/auth/me", headers=_bearer(user)).status_code == 200
        response = client.request("DELETE", "/api/auth/me", headers=_bearer(user))
        assert response.status_code == 200, response.text

    def test_the_token_is_refused(self, client, seeded, monkeypatch, no_supabase_calls):
        self._delete_with_token(client, monkeypatch)

        for path in ("/api/auth/me", "/api/auth/me/delete-preview"):
            response = client.get(path, headers=_bearer(OUTSIDER))
            assert response.status_code == 401, (path, response.text)

    def test_a_route_that_also_serves_the_signed_out_refuses_it_too(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        self._delete_with_token(client, monkeypatch, user=VIEWER)

        for path in ("/api/teams", "/api/games", "/api/players"):
            response = client.get(path, headers=_bearer(VIEWER))
            assert response.status_code == 401, (path, response.text)
            assert "Shared Team" not in response.text

    def test_it_cannot_bring_the_user_record_back(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        from storage import user_storage

        self._delete_with_token(client, monkeypatch)
        client.get("/api/auth/me", headers=_bearer(OUTSIDER))
        client.post("/api/teams", json={"name": "Team E"}, headers=_bearer(OUTSIDER))

        assert user_storage.get_user(OUTSIDER["id"]) is None
        assert not list((seeded["data_dir"] / "teams").glob("Team-E-*.json"))

    def test_it_is_still_refused_after_a_restart(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        from auth import jwt_validation
        from storage import deleted_accounts

        self._delete_with_token(client, monkeypatch)
        # What a restart forgets.
        deleted_accounts.forget_cache()
        jwt_validation._synced_users.clear()

        response = client.get("/api/auth/me", headers=_bearer(OUTSIDER))

        assert response.status_code == 401

    def test_other_accounts_are_not_affected(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        self._delete_with_token(client, monkeypatch)
        assert client.get("/api/auth/me", headers=_bearer(VIEWER)).status_code == 200

    def test_the_account_id_is_not_what_is_remembered(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        self._delete_with_token(client, monkeypatch)
        hits = [
            str(p.relative_to(seeded["data_dir"]))
            for p in seeded["data_dir"].rglob("*")
            if p.is_file() and OUTSIDER["id"].encode() in p.read_bytes()
        ]
        assert hits == []

    def test_an_entry_stops_counting_after_its_time(self, seeded, monkeypatch):
        from storage import deleted_accounts

        deleted_accounts.remember("some-account-id")
        assert deleted_accounts.is_deleted("some-account-id") is True

        # The module's own clock only, not everybody's.
        later = time.time() + deleted_accounts.RETENTION_SECONDS + 60
        monkeypatch.setattr(deleted_accounts, "time", SimpleNamespace(time=lambda: later))
        assert deleted_accounts.is_deleted("some-account-id") is False

    def test_an_unreadable_list_refuses_nobody(self, seeded, caplog):
        """A damaged file must not lock every account out."""
        from storage import deleted_accounts

        deleted_accounts.remember("some-account-id")
        deleted_accounts.list_path().write_text("{ not json")
        deleted_accounts.forget_cache()

        assert deleted_accounts.is_deleted("some-account-id") is False
        assert deleted_accounts.is_deleted("another-account-id") is False
        assert any(r.levelno >= logging.ERROR for r in caplog.records)


# =============================================================================
# What the erasure list and the log keep
# =============================================================================

class TestWhatIsKeptAboutTheAccount:
    def test_an_earlier_erasure_no_longer_points_at_the_account(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        """An erasure records who asked for it. When that account is deleted
        the erasure stays on record and the pointer to the person goes."""
        _as(SOLO)
        erased = client.post(f"/api/players/{seeded['solo_player']}/erase")
        assert erased.status_code == 200, erased.text
        on_record = json.loads((seeded["data_dir"] / "erased.json").read_text())
        assert SOLO["id"] in json.dumps(on_record)

        _allow_auth_delete(monkeypatch)
        response = client.request("DELETE", "/api/auth/me?confirm_erase_teams=true")
        assert response.status_code == 200, response.text

        after = json.loads((seeded["data_dir"] / "erased.json").read_text())
        assert SOLO["id"] not in json.dumps(after)
        assert len(after["players"]) == len(on_record["players"])

    def test_the_log_line_names_no_team(
        self, client, seeded, monkeypatch, no_supabase_calls, caplog
    ):
        caplog.set_level(logging.DEBUG)
        _allow_auth_delete(monkeypatch)
        _as(SOLO)
        assert client.request(
            "DELETE", "/api/auth/me?confirm_erase_teams=true").status_code == 200

        text = _log_text(caplog)
        assert "Account deleted" in text
        assert seeded["solo_team"] not in text
        assert seeded["solo_player"] not in text
        assert SOLO["email"] not in text

    def test_a_failure_after_the_sign_in_is_gone_is_logged_for_an_operator(
        self, quiet_client, seeded, monkeypatch, no_supabase_calls, caplog
    ):
        """The sign-in identity goes first and cannot be brought back. If a
        later step fails, the person can no longer sign in to retry once
        their token has expired, so somebody has to be told."""
        import account_deletion

        def _unwritable(user_id):
            raise OSError("read-only file system")

        _allow_auth_delete(monkeypatch)
        monkeypatch.setattr(account_deletion, "delete_user", _unwritable)
        caplog.set_level(logging.DEBUG)
        _as(SOLO)

        response = quiet_client.request(
            "DELETE", "/api/auth/me?confirm_erase_teams=true")

        assert response.status_code == 500
        errors = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
        assert any("ACCOUNT DELETION INCOMPLETE" in line and SOLO["id"] in line
                   for line in errors)

    def test_a_retry_after_such_a_failure_finishes_the_job(
        self, quiet_client, seeded, monkeypatch, no_supabase_calls
    ):
        import account_deletion
        from storage import user_storage

        real_delete_user = account_deletion.delete_user
        _allow_auth_delete(monkeypatch)
        _signed_in_for_real()
        headers = _bearer(SOLO)

        def _unwritable(user_id):
            raise OSError("read-only file system")

        monkeypatch.setattr(account_deletion, "delete_user", _unwritable)
        failed = quiet_client.request(
            "DELETE", "/api/auth/me?confirm_erase_teams=true", headers=headers)
        assert failed.status_code == 500

        monkeypatch.setattr(account_deletion, "delete_user", real_delete_user)
        retried = quiet_client.request(
            "DELETE", "/api/auth/me?confirm_erase_teams=true", headers=headers)

        assert retried.status_code == 200, retried.text
        assert user_storage.get_user(SOLO["id"]) is None

    def test_an_operator_can_finish_it_without_the_person(
        self, quiet_client, seeded, monkeypatch, no_supabase_calls
    ):
        """Once the token has expired nobody can send the request again. The
        part that runs on this server can be run on its own."""
        import account_deletion
        from storage import membership_storage, team_storage, user_storage

        real_delete_user = account_deletion.delete_user
        _allow_auth_delete(monkeypatch)
        _signed_in_for_real()

        def _unwritable(user_id):
            raise OSError("read-only file system")

        monkeypatch.setattr(account_deletion, "delete_user", _unwritable)
        failed = quiet_client.request(
            "DELETE", "/api/auth/me?confirm_erase_teams=true", headers=_bearer(SOLO))
        assert failed.status_code == 500
        monkeypatch.setattr(account_deletion, "delete_user", real_delete_user)

        account_deletion.delete_local_data(SOLO["id"], confirm_erase_teams=True)

        assert user_storage.get_user(SOLO["id"]) is None
        assert membership_storage.get_user_memberships(SOLO["id"]) == []
        assert not team_storage.team_exists(seeded["solo_team"])
        response = quiet_client.get("/api/auth/me", headers=_bearer(SOLO))
        assert response.status_code == 401

    def test_nothing_in_memory_still_knows_the_account(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        from auth import jwt_validation

        _allow_auth_delete(monkeypatch)
        _signed_in_for_real()
        assert client.get("/api/auth/me", headers=_bearer(OUTSIDER)).status_code == 200
        assert any(key[0] == OUTSIDER["id"] for key in jwt_validation._synced_users)

        assert client.request(
            "DELETE", "/api/auth/me", headers=_bearer(OUTSIDER)).status_code == 200

        assert not any(key[0] == OUTSIDER["id"] for key in jwt_validation._synced_users)


# =============================================================================
# What the preview says about email lists
# =============================================================================

class TestEmailListsInThePreview:
    def _warnings(self, client, user):
        _as(user)
        return " ".join(client.get("/api/auth/me/delete-preview").json()["warnings"])

    def test_the_lists_of_a_team_that_goes_are_named(self, client, seeded):
        from storage import mail_storage

        assert "email lists" not in self._warnings(client, SOLO)

        mail_storage.create_mail_directory(seeded["solo_team"], "soloteam", "Solo Team")

        assert "The email lists of 1 team will be deleted with it" in self._warnings(client, SOLO)

    def test_an_address_on_a_list_that_stays_is_named(self, client, seeded):
        from storage import mail_storage, user_storage

        user_storage.create_or_update_user(SOLO["id"], "Solo.Coach@example.test")
        mail_storage.create_mail_directory(seeded["co_team"], "coteam", "Co Team")
        mail_storage.add_mail_contact(seeded["co_team"], {
            "kind": "other", "name": "Morgan Vale", "emails": ["solo.coach@example.test"]})

        warnings = self._warnings(client, SOLO)

        assert "Your email address is on the email lists of 1 team" in warnings

    def test_mail_sent_to_a_list_that_stays_is_named(self, client, seeded):
        from storage import mail_storage

        mail_storage.create_mail_directory(seeded["co_team"], "coteam", "Co Team")
        mail_storage.append_mail_log(seeded["co_team"], {
            "action": "relayed", "list": "coaches-coteam", "from": SOLO["email"],
            "subject": "Practice moved to Sunday", "recipients": 2})

        warnings = self._warnings(client, SOLO)

        assert "The email log of 1 team" in warnings
        assert "email lists of" not in warnings

    def test_nothing_is_said_when_no_list_is_involved(self, client, seeded):
        from storage import mail_storage

        mail_storage.create_mail_directory(seeded["co_team"], "coteam", "Co Team")

        warnings = self._warnings(client, SOLO)

        assert "email" not in warnings.lower()


# =============================================================================
# While a deletion is running
# =============================================================================

def _invite_code(team_id):
    from storage import invite_storage
    return invite_storage.list_team_invites(team_id)[0]["code"]


def _sign_in_service(monkeypatch, *, failure=None, status=200):
    """Let the call to the sign-in service be made, against a stand-in that
    raises ``failure`` or answers ``status``. Returns the list of calls."""
    import httpx

    import config

    calls = []

    async def _delete(client, url, **kwargs):
        calls.append(url)
        if failure is not None:
            raise failure
        return httpx.Response(status, json={})

    monkeypatch.setattr(httpx.AsyncClient, "delete", _delete)
    monkeypatch.setattr(config, "SUPABASE_URL", "https://project.example.test")
    monkeypatch.setattr(config, "SUPABASE_SECRET_KEY", SECRET_API_KEY)
    monkeypatch.setattr(config, "SUPABASE_SERVICE_KEY", "")
    return calls


def _operator_lines(caplog, user):
    return [record.getMessage() for record in caplog.records
            if record.levelno >= logging.ERROR
            and "ACCOUNT DELETION INCOMPLETE" in record.getMessage()
            and user["id"] in record.getMessage()]


class TestWhileADeletionIsRunning:
    """A deletion is several steps, and other requests arrive in between.
    From its first step to its last the account's own token is refused, and
    nobody joins a team that is going with the account."""

    def test_the_accounts_own_token_is_refused_meanwhile(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        import account_deletion
        from starlette.concurrency import run_in_threadpool
        from storage import user_storage

        _signed_in_for_real()
        headers = _bearer(SOLO)
        seen = {}

        def _ask(moment):
            seen[moment] = client.get("/api/auth/me", headers=headers).status_code

        async def _sign_in_gone(user_id):
            # From another thread, so that the app is free to answer.
            await run_in_threadpool(_ask, "while the sign-in goes")

        real_erase = account_deletion._erase_team_for_account

        def _erase(team_id, going, gone, *, dry_run):
            if not dry_run:
                _ask("while a team goes")
                seen["a new team"] = client.post(
                    "/api/teams", json={"name": "Team E"}, headers=headers).status_code
            return real_erase(team_id, going, gone, dry_run=dry_run)

        real_delete_user = account_deletion.delete_user

        def _delete_user(user_id):
            done = real_delete_user(user_id)
            _ask("once the record is gone")
            return done

        monkeypatch.setattr(account_deletion, "delete_supabase_auth_user", _sign_in_gone)
        monkeypatch.setattr(account_deletion, "_erase_team_for_account", _erase)
        monkeypatch.setattr(account_deletion, "delete_user", _delete_user)

        response = client.request(
            "DELETE", "/api/auth/me?confirm_erase_teams=true", headers=headers)

        assert response.status_code == 200, response.text
        assert seen == {
            "while the sign-in goes": 401,
            "while a team goes": 401,
            "a new team": 401,
            "once the record is gone": 401,
        }
        assert user_storage.get_user(SOLO["id"]) is None
        assert not list((seeded["data_dir"] / "teams").glob("Team-E-*.json"))

    def test_a_refused_deletion_leaves_the_token_as_it_was(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        _allow_auth_delete(monkeypatch)
        _signed_in_for_real()
        headers = _bearer(SOLO)

        refused = client.request("DELETE", "/api/auth/me", headers=headers)

        assert refused.status_code == 409
        assert client.get("/api/auth/me", headers=headers).status_code == 200

    def test_nobody_can_join_a_team_that_is_going_with_the_account(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        import account_deletion
        from starlette.concurrency import run_in_threadpool
        from storage import membership_storage, team_storage

        code = _invite_code(seeded["solo_team"])
        _signed_in_for_real()
        seen = {}

        async def _sign_in_gone(user_id):
            seen["join"] = await run_in_threadpool(
                lambda: client.post(f"/api/invites/{code}/redeem", headers=_bearer(VIEWER)))

        monkeypatch.setattr(account_deletion, "delete_supabase_auth_user", _sign_in_gone)
        response = client.request(
            "DELETE", "/api/auth/me?confirm_erase_teams=true", headers=_bearer(SOLO))

        assert response.status_code == 200, response.text
        # Not 409: the app reads that as "you are on this team already".
        assert seen["join"].status_code == 410, seen["join"].text
        assert isinstance(seen["join"].json()["detail"], str)
        assert not team_storage.team_exists(seeded["solo_team"])
        assert membership_storage.get_user_team_membership(
            VIEWER["id"], seeded["solo_team"]) is None

    def test_the_team_can_be_joined_again_if_the_deletion_does_not_go_ahead(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        import account_deletion
        from starlette.concurrency import run_in_threadpool
        from storage import membership_storage, tombstones

        code = _invite_code(seeded["solo_team"])
        _signed_in_for_real()
        seen = {}

        def _join():
            return client.post(f"/api/invites/{code}/redeem", headers=_bearer(VIEWER))

        async def _refuses(user_id):
            seen["join"] = (await run_in_threadpool(_join)).status_code
            raise account_deletion.AuthIdentityDeletionFailed("boom")

        monkeypatch.setattr(account_deletion, "delete_supabase_auth_user", _refuses)
        response = client.request(
            "DELETE", "/api/auth/me?confirm_erase_teams=true", headers=_bearer(SOLO))

        assert response.status_code == 502
        assert seen == {"join": 410}
        assert not tombstones.is_team_closed(seeded["solo_team"])
        assert _join().status_code == 200
        assert membership_storage.get_user_team_membership(
            VIEWER["id"], seeded["solo_team"])["role"] == "viewer"

    def test_somebody_who_joined_a_moment_earlier_stops_the_deletion(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        """Looking at the teams and holding them are two steps. Whoever joins
        in between is a member, and the deletion is refused before anything
        is deleted."""
        import account_deletion
        from storage import (
            game_storage, invite_storage, membership_storage, team_storage, tombstones,
        )

        code = _invite_code(seeded["solo_team"])
        recorder = []
        _allow_auth_delete(monkeypatch, recorder)
        real_plan = account_deletion.plan_account_deletion

        def _a_look_and_then_a_join(user_id):
            plan = real_plan(user_id)
            invite_storage.redeem_invite(code, VIEWER["id"])
            return plan

        monkeypatch.setattr(
            account_deletion, "plan_account_deletion", _a_look_and_then_a_join)
        _as(SOLO)
        response = client.request("DELETE", "/api/auth/me?confirm_erase_teams=true")

        assert response.status_code == 409, response.text
        assert response.json()["detail"]["reason"] == "teams_changed"
        assert recorder == []
        assert team_storage.team_exists(seeded["solo_team"])
        assert game_storage.game_exists(SOLO_GAME)
        assert sorted(m["userId"] for m in membership_storage.get_team_memberships(
            seeded["solo_team"])) == sorted([SOLO["id"], VIEWER["id"]])
        assert not tombstones.is_team_closed(seeded["solo_team"])

    def test_a_join_under_way_is_finished_before_the_team_is_held(
        self, seeded, monkeypatch
    ):
        """Joining is a look at the team and then a write. Holding the team
        waits for a join that has looked already, and then finds the new
        member."""
        import threading

        import account_deletion
        from storage import invite_storage, membership_storage, tombstones

        code = _invite_code(seeded["solo_team"])
        held, outcome = [], {}

        def _hold():
            try:
                outcome["plan"] = account_deletion._plan_and_hold(SOLO["id"], True, held)
            except account_deletion.AccountDeletionError as refused:
                outcome["refused"] = refused

        holding = threading.Thread(target=_hold, daemon=True)
        real_create = invite_storage.create_membership

        def _a_hold_beside_the_write(**membership):
            holding.start()
            holding.join(0.5)      # as far as it gets while the join is at work
            return real_create(**membership)

        monkeypatch.setattr(invite_storage, "create_membership", _a_hold_beside_the_write)
        try:
            joined = invite_storage.redeem_invite(code, VIEWER["id"])
            holding.join(10)
        finally:
            for team_id in held:
                tombstones.reopen_team(team_id)

        assert joined["success"] is True
        assert not holding.is_alive()
        assert isinstance(outcome.get("refused"), account_deletion.TeamsChanged), outcome
        assert membership_storage.get_user_team_membership(
            VIEWER["id"], seeded["solo_team"]) is not None

    def test_run_by_hand_it_keeps_a_team_somebody_has_joined(self, seeded, monkeypatch):
        """``delete_local_data`` is run after the sign-in is gone, so it can
        refuse nothing any more. A team that has another member by the time
        it gets there is that member's too, and stays."""
        import account_deletion
        from storage import (
            game_storage, invite_storage, membership_storage, team_storage,
            user_storage,
        )

        code = _invite_code(seeded["solo_team"])
        real_plan = account_deletion.plan_account_deletion

        def _a_look_and_then_a_join(user_id):
            plan = real_plan(user_id)
            invite_storage.redeem_invite(code, VIEWER["id"])
            return plan

        monkeypatch.setattr(
            account_deletion, "plan_account_deletion", _a_look_and_then_a_join)

        result = account_deletion.delete_local_data(SOLO["id"], confirm_erase_teams=True)

        assert result["teamsKept"] == [seeded["solo_team"]]
        assert result["erased"]["teams"] == 0
        assert team_storage.team_exists(seeded["solo_team"])
        assert game_storage.game_exists(SOLO_GAME)
        assert [m["userId"] for m in membership_storage.get_team_memberships(
            seeded["solo_team"])] == [VIEWER["id"]]
        assert user_storage.get_user(SOLO["id"]) is None


class TestTwoDeletionsAtOnce:
    def test_two_coaches_of_a_team_cannot_both_leave_it_at_once(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        """Either of two coaches may delete their account while the other is
        there. The second is looked at only once the first is done, and by
        then it is the team's last coach."""
        import asyncio
        import threading

        import account_deletion
        from storage import membership_storage, team_storage

        team = team_storage.save_team({"name": "Team B", "playerIds": []})
        membership_storage.create_membership(team, CO_COACH["id"], "coach")
        membership_storage.create_membership(team, OUTSIDER["id"], "coach")
        membership_storage.create_membership(team, VIEWER["id"], "viewer")
        _signed_in_for_real()
        answers = {}

        def _delete(user):
            answers[user["id"]] = client.request(
                "DELETE", "/api/auth/me", headers=_bearer(user))

        second = threading.Thread(target=_delete, args=(OUTSIDER,), daemon=True)

        async def _sign_in_gone(user_id):
            if user_id == CO_COACH["id"]:
                second.start()
                # Time for the other request to get as far as it can.
                await asyncio.sleep(0.5)

        monkeypatch.setattr(account_deletion, "delete_supabase_auth_user", _sign_in_gone)
        _delete(CO_COACH)
        second.join(15)
        assert not second.is_alive()

        assert answers[CO_COACH["id"]].status_code == 200, answers[CO_COACH["id"]].text
        assert answers[OUTSIDER["id"]].status_code == 409, answers[OUTSIDER["id"]].text
        assert answers[OUTSIDER["id"]].json()["detail"]["reason"] == "team_handover_required"
        assert membership_storage.get_team_coaches(team) == [OUTSIDER["id"]]


    def test_one_that_cannot_get_its_turn_gives_up_and_says_so(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        import account_deletion

        recorder = []
        _allow_auth_delete(monkeypatch, recorder)
        monkeypatch.setattr(account_deletion, "_TURN_WAIT_SECONDS", 0.2)
        before = _snapshot(seeded["data_dir"])
        _as(SOLO)

        assert account_deletion._TURN.acquire(blocking=False)
        try:
            response = client.request("DELETE", "/api/auth/me?confirm_erase_teams=true")
        finally:
            account_deletion._TURN.release()

        assert response.status_code == 503, response.text
        assert response.json()["detail"]["reason"] == "another_deletion_running"
        assert response.json()["detail"]["deletedAnything"] is False
        assert recorder == []
        assert _snapshot(seeded["data_dir"]) == before
        # Nothing of the attempt is left in the way of the next.
        assert client.request(
            "DELETE", "/api/auth/me?confirm_erase_teams=true").status_code == 200


# =============================================================================
# A deletion that does not finish
# =============================================================================

class TestTheSignInServiceCall:
    """What is known afterwards about the sign-in, which decides what the
    person is told."""

    def _call(self, monkeypatch, **service):
        import asyncio

        import account_deletion

        _sign_in_service(monkeypatch, **service)
        with pytest.raises(account_deletion.AuthIdentityDeletionFailed) as caught:
            asyncio.run(account_deletion.delete_supabase_auth_user("user-123"))
        return caught.value

    def test_a_call_that_never_connected_deleted_nothing(self, monkeypatch):
        import httpx

        failed = self._call(monkeypatch, failure=httpx.ConnectError("no route to host"))

        assert failed.outcome_known is True
        assert "Nothing was deleted" in str(failed)

    def test_a_call_that_was_sent_and_not_answered_may_have_gone_through(self, monkeypatch):
        import httpx

        failed = self._call(monkeypatch, failure=httpx.ReadTimeout("timed out"))

        assert failed.outcome_known is False
        assert "Nothing was deleted" not in str(failed)
        assert "may" in str(failed)

    def test_a_refusal_deleted_nothing(self, monkeypatch):
        failed = self._call(monkeypatch, status=403)

        assert failed.outcome_known is True
        assert "Nothing was deleted" in str(failed)

    def test_an_error_at_the_service_may_have_gone_through(self, monkeypatch):
        failed = self._call(monkeypatch, status=500)

        assert failed.outcome_known is False
        assert "Nothing was deleted" not in str(failed)


class TestADeletionThatDoesNotFinish:
    def _run(self, user=SOLO):
        import asyncio

        import account_deletion

        return asyncio.run(account_deletion.execute_account_deletion(
            user["id"], confirm_erase_teams=True))

    def test_a_failure_that_is_no_ordinary_error_is_logged_for_an_operator_too(
        self, seeded, monkeypatch, caplog
    ):
        """A cancelled request and a process told to stop both end the work
        with something that is not an ``Exception``."""
        import account_deletion
        from storage import deleted_accounts

        class Stopped(BaseException):
            pass

        def _stopped(user_id):
            raise Stopped()

        _allow_auth_delete(monkeypatch)
        monkeypatch.setattr(account_deletion, "delete_user", _stopped)
        caplog.set_level(logging.DEBUG)

        with pytest.raises(Stopped):
            self._run()

        assert _operator_lines(caplog, SOLO)
        assert list(deleted_accounts.unfinished()) == [SOLO["id"]]
        # The person can still send the request again.
        assert deleted_accounts.is_deleted(SOLO["id"]) is False

    def test_the_account_is_written_down_only_while_its_deletion_runs(
        self, seeded, monkeypatch
    ):
        import account_deletion
        from storage import deleted_accounts

        during = {}

        async def _sign_in_gone(user_id):
            during["written down"] = list(deleted_accounts.unfinished())

        monkeypatch.setattr(account_deletion, "delete_supabase_auth_user", _sign_in_gone)
        assert deleted_accounts.unfinished() == {}

        self._run()

        assert during == {"written down": [SOLO["id"]]}
        assert deleted_accounts.unfinished() == {}
        assert not (seeded["data_dir"] / deleted_accounts.UNFINISHED_FILE_NAME).exists()

    def test_what_is_written_down_is_kept_per_account(self, seeded, monkeypatch):
        from datetime import datetime

        from storage import deleted_accounts

        deleted_accounts.note_started(SOLO["id"])
        began = deleted_accounts.unfinished()[SOLO["id"]]
        monkeypatch.setattr(deleted_accounts, "datetime", SimpleNamespace(
            now=lambda: datetime(2031, 1, 1)))

        # A second try at the same deletion, and another account's.
        deleted_accounts.note_started(SOLO["id"])
        deleted_accounts.note_started(OUTSIDER["id"])
        assert deleted_accounts.unfinished() == {
            SOLO["id"]: began, OUTSIDER["id"]: "2031-01-01T00:00:00"}

        deleted_accounts.note_finished(SOLO["id"])
        assert list(deleted_accounts.unfinished()) == [OUTSIDER["id"]]

    def test_one_the_server_did_not_live_to_finish_is_reported_when_it_next_starts(
        self, seeded, caplog
    ):
        from main import app
        from storage import deleted_accounts

        # As far as a process got that was then killed.
        deleted_accounts.note_started(SOLO["id"])
        caplog.set_level(logging.DEBUG)

        with TestClient(app):
            pass

        assert _operator_lines(caplog, SOLO)

    def test_a_start_with_nothing_unfinished_reports_nothing(self, seeded, caplog):
        from main import app

        caplog.set_level(logging.DEBUG)
        with TestClient(app):
            pass

        assert "ACCOUNT DELETION INCOMPLETE" not in _log_text(caplog)

    def test_a_failed_one_stays_written_down_until_it_is_finished(
        self, quiet_client, seeded, monkeypatch, no_supabase_calls
    ):
        import account_deletion
        from storage import deleted_accounts

        real_delete_user = account_deletion.delete_user

        def _unwritable(user_id):
            raise OSError("read-only file system")

        _allow_auth_delete(monkeypatch)
        monkeypatch.setattr(account_deletion, "delete_user", _unwritable)
        _as(SOLO)
        failed = quiet_client.request("DELETE", "/api/auth/me?confirm_erase_teams=true")
        assert failed.status_code == 500
        assert list(deleted_accounts.unfinished()) == [SOLO["id"]]

        monkeypatch.setattr(account_deletion, "delete_user", real_delete_user)
        account_deletion.delete_local_data(SOLO["id"], confirm_erase_teams=True)

        assert deleted_accounts.unfinished() == {}

    def test_an_unanswered_sign_in_call_is_told_as_it_is(
        self, client, seeded, monkeypatch, caplog
    ):
        """Nothing on this server was deleted. Whether the sign-in still
        exists, nobody here knows: the person is told so, and so is an
        operator, who is the only one able to look."""
        import httpx

        from storage import deleted_accounts, team_storage, user_storage

        calls = _sign_in_service(monkeypatch, failure=httpx.ReadTimeout("timed out"))
        caplog.set_level(logging.DEBUG)
        _signed_in_for_real()
        headers = _bearer(SOLO)

        response = client.request(
            "DELETE", "/api/auth/me?confirm_erase_teams=true", headers=headers)

        assert len(calls) == 1
        assert response.status_code == 502
        detail = response.json()["detail"]
        assert detail["deletedAnything"] is None
        assert "Nothing was deleted" not in detail["message"]
        assert user_storage.get_user(SOLO["id"]) is not None
        assert team_storage.team_exists(seeded["solo_team"])
        assert _operator_lines(caplog, SOLO)
        assert list(deleted_accounts.unfinished()) == [SOLO["id"]]
        assert client.get("/api/auth/me", headers=headers).status_code == 200

    def test_sending_the_request_again_finishes_it(
        self, client, seeded, monkeypatch
    ):
        import httpx

        from storage import deleted_accounts, user_storage

        _sign_in_service(monkeypatch, failure=httpx.ReadTimeout("timed out"))
        _signed_in_for_real()
        headers = _bearer(SOLO)
        assert client.request(
            "DELETE", "/api/auth/me?confirm_erase_teams=true",
            headers=headers).status_code == 502

        # The first call had gone through after all.
        _sign_in_service(monkeypatch, status=404)
        again = client.request(
            "DELETE", "/api/auth/me?confirm_erase_teams=true", headers=headers)

        assert again.status_code == 200, again.text
        assert user_storage.get_user(SOLO["id"]) is None
        assert deleted_accounts.unfinished() == {}

    def test_a_sign_in_call_that_failed_for_certain_leaves_nothing_written_down(
        self, client, seeded, monkeypatch
    ):
        import httpx

        from storage import deleted_accounts

        _sign_in_service(monkeypatch, failure=httpx.ConnectError("no route to host"))
        before = _snapshot(seeded["data_dir"])
        _as(SOLO)

        response = client.request("DELETE", "/api/auth/me?confirm_erase_teams=true")

        assert response.status_code == 502
        assert response.json()["detail"]["deletedAnything"] is False
        assert deleted_accounts.unfinished() == {}
        assert _snapshot(seeded["data_dir"]) == before


# =============================================================================
# What the account made on teams that carry on
# =============================================================================

class TestLinksAndInvitesTheAccountMade:
    """A share link stays live for the team it was made for, and the preview
    says how many. An invite does not stay: it lets somebody in on the word
    of a person who is no longer there."""

    def _preview(self, client, user):
        _as(user)
        response = client.get("/api/auth/me/delete-preview")
        assert response.status_code == 200, response.text
        return response.json()

    def _warnings(self, client, user):
        return " ".join(self._preview(client, user)["warnings"])

    def test_a_link_to_an_event_is_counted(self, client, seeded):
        from storage import event_storage, share_storage

        event = event_storage.save_event({"name": "Fall Cup", "teamId": seeded["co_team"]})
        share_storage.create_event_share_link(event, seeded["co_team"], SOLO["id"])

        # The link to a game that the account already had, and this one.
        assert "2 public share links you created stay live" in self._warnings(client, SOLO)

    def test_a_link_made_for_a_team_the_account_has_left_is_counted(self, client, seeded):
        from storage import share_storage

        share_storage.create_share_link(CO_GAME, seeded["co_team"], OUTSIDER["id"])

        assert "1 public share link you created stay live" in self._warnings(client, OUTSIDER)

    def test_a_link_that_is_revoked_or_past_its_time_is_not(self, client, seeded):
        from storage import share_storage

        revoked = share_storage.create_share_link(CO_GAME, seeded["co_team"], OUTSIDER["id"])
        share_storage.revoke_share(revoked["id"], SHARED_COACH["id"])
        expired = share_storage.create_share_link(CO_GAME, seeded["co_team"], OUTSIDER["id"])
        path = seeded["data_dir"] / "shares" / f"{expired['id']}.json"
        stored = json.loads(path.read_text())
        stored["expiresAt"] = "2020-01-01T00:00:00Z"
        path.write_text(json.dumps(stored))

        assert "share link" not in self._warnings(client, OUTSIDER)

    def test_a_link_to_what_goes_with_the_account_is_not(self, client, seeded):
        from storage import event_storage, share_storage

        event = event_storage.list_team_events(seeded["solo_team"])[0]["id"]
        share_storage.create_event_share_link(event, seeded["solo_team"], SOLO["id"])
        to_a_game = share_storage.create_share_link(
            SOLO_GAME, seeded["solo_team"], SOLO["id"])
        # An older link does not say whose it is; its game does.
        path = seeded["data_dir"] / "shares" / f"{to_a_game['id']}.json"
        stored = json.loads(path.read_text())
        del stored["teamId"]
        path.write_text(json.dumps(stored))

        # Still only the one on the team that carries on.
        assert "1 public share link you created stay live" in self._warnings(client, SOLO)

    @pytest.mark.parametrize("damage", [
        lambda record: record.chmod(0),
        lambda record: record.write_text('{"id": "share_'),
        lambda record: record.write_bytes(b"\xff\xfe\x00"),
        lambda record: record.write_text("[]"),
    ], ids=["may not be read", "is torn", "is not text", "is no record"])
    def test_a_link_whose_record_is_damaged_stops_neither_look_nor_deletion(
        self, client, seeded, monkeypatch, no_supabase_calls, damage
    ):
        """Whoever made it. The account's other link is counted, stays, and
        no longer names the account."""
        from storage import share_storage

        kept, = share_storage.list_game_shares(CO_GAME)
        broken = share_storage.create_share_link(SHARED_GAME, seeded["shared_team"], VIEWER["id"])
        record = seeded["data_dir"] / "shares" / f"{broken['id']}.json"
        damage(record)

        assert "1 public share link you created stay live" in self._warnings(client, SOLO)

        _allow_auth_delete(monkeypatch)
        response = client.request("DELETE", "/api/auth/me?confirm_erase_teams=true")
        assert response.status_code == 200, response.text
        assert share_storage.get_share(kept["id"])["createdBy"].startswith("deleted-user-")
        assert record.exists()

    def test_a_damaged_link_that_could_be_of_an_erased_team_is_spoken_of_once(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        """However many teams go. Whose account takes no team with it is not
        told: nobody promised that person anything about a team's links."""
        from storage import membership_storage, team_storage

        second = team_storage.save_team({"name": "Second Team", "playerIds": []})
        membership_storage.create_membership(second, SOLO["id"], "coach")
        record = seeded["data_dir"] / "shares" / "share_000000000000.json"
        record.write_text("{ torn")

        def said(answer):
            return [warning for warning in answer["warnings"] if "damaged" in warning]

        assert said(self._preview(client, OUTSIDER)) == []
        [warning] = said(self._preview(client, SOLO))
        assert warning.startswith("1 damaged share link cannot be matched to a team")
        assert "share_0" not in warning

        _allow_auth_delete(monkeypatch)
        response = client.request("DELETE", "/api/auth/me?confirm_erase_teams=true")
        assert response.status_code == 200, response.text
        assert said(response.json()) == [warning]
        assert record.exists()

    def test_an_invite_made_for_a_team_the_account_has_left_goes_with_it(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        from storage import invite_storage

        invite = invite_storage.create_invite(seeded["co_team"], "coach", OUTSIDER["id"])
        others = invite_storage.create_invite(seeded["co_team"], "coach", CO_COACH["id"])
        assert self._preview(client, OUTSIDER)["willErase"]["invites"] == 1

        _allow_auth_delete(monkeypatch)
        response = client.request("DELETE", "/api/auth/me")

        assert response.status_code == 200, response.text
        assert response.json()["erased"]["invites"] == 1
        assert invite_storage.get_invite(invite["id"]) is None
        assert invite_storage.get_invite_by_code(invite["code"]) is None
        assert invite_storage.get_invite(others["id"]) is not None


# =============================================================================
# The list of deleted accounts, as a file
# =============================================================================

class TestTheListOfDeletedAccounts:
    """One small file, read on every request and written at every deletion."""

    def test_two_deleted_accounts_are_both_remembered(self, seeded):
        from storage import deleted_accounts

        deleted_accounts.remember("some-account-id")
        deleted_accounts.remember("another-account-id")

        assert deleted_accounts.is_deleted("some-account-id") is True
        assert deleted_accounts.is_deleted("another-account-id") is True
        assert deleted_accounts.is_deleted("a-third-account-id") is False

    def test_an_entry_past_its_time_leaves_the_file_at_the_next_deletion(
        self, seeded, monkeypatch
    ):
        from storage import deleted_accounts

        deleted_accounts.remember("some-account-id")
        later = time.time() + deleted_accounts.RETENTION_SECONDS + 60
        monkeypatch.setattr(deleted_accounts, "time", SimpleNamespace(time=lambda: later))

        deleted_accounts.remember("another-account-id")

        stored = json.loads(deleted_accounts.list_path().read_text())
        assert len(stored["accounts"]) == 1
        assert deleted_accounts.is_deleted("another-account-id") is True

    def test_it_is_parsed_once_for_as_long_as_the_file_does_not_change(
        self, seeded, monkeypatch
    ):
        from storage import deleted_accounts

        deleted_accounts.remember("some-account-id")
        parsed = []
        real = deleted_accounts._parse
        monkeypatch.setattr(
            deleted_accounts, "_parse", lambda path: parsed.append(path) or real(path))

        for _ in range(5):
            assert deleted_accounts.is_deleted("some-account-id") is True
            assert deleted_accounts.is_deleted("another-account-id") is False

        assert len(parsed) == 1

    def test_a_file_that_another_process_changed_is_read_again(self, seeded):
        """A second server process, or the operator's tool, writes the same
        file. Nothing tells this process; the file's own date and size do."""
        from storage import deleted_accounts

        deleted_accounts.remember("some-account-id")
        assert deleted_accounts.is_deleted("another-account-id") is False

        path = deleted_accounts.list_path()
        stored = json.loads(path.read_text())
        digest = deleted_accounts._digest(stored["salt"], "another-account-id")
        stored["accounts"][digest] = int(time.time()) + 3600
        path.write_text(json.dumps(stored))

        assert deleted_accounts.is_deleted("another-account-id") is True
        assert deleted_accounts.is_deleted("some-account-id") is True

    @pytest.mark.parametrize("damaged", [
        "{ not json",
        "[]",
        '{"salt": 5, "accounts": {}}',
        '{"salt": "abc", "accounts": []}',
    ])
    def test_a_file_that_cannot_be_read_is_kept_under_another_name(
        self, seeded, caplog, damaged
    ):
        """The next deletion has to be written down somewhere. What was
        there is not thrown away to make room: somebody may want to see it."""
        from storage import deleted_accounts

        path = deleted_accounts.list_path()
        path.write_text(damaged)

        deleted_accounts.remember("some-account-id")

        assert deleted_accounts.is_deleted("some-account-id") is True
        kept = list(path.parent.glob(f"{path.name}.unreadable-*"))
        assert [p.read_text() for p in kept] == [damaged]
        assert any("UNREADABLE" in r.getMessage() and r.levelno >= logging.ERROR
                   for r in caplog.records)

    def test_a_first_deletion_puts_nothing_aside(self, seeded, caplog):
        from storage import deleted_accounts

        path = deleted_accounts.list_path()
        assert not path.exists()

        deleted_accounts.remember("some-account-id")

        assert list(path.parent.glob(f"{path.name}.unreadable-*")) == []
        assert not any("UNREADABLE" in r.getMessage() for r in caplog.records)


# =============================================================================
# Two things a deletion does that nobody sees
# =============================================================================

class TestWhatADeletionDoesBesides:

    def test_the_preview_is_worked_out_off_the_event_loop(self, client, seeded, monkeypatch):
        """Working it out reads every stored game. Done on the event loop it
        would hold up every other request for as long as that takes."""
        import asyncio
        import account_deletion

        seen = {}
        real = account_deletion.plan_account_deletion

        def watching(user_id):
            try:
                asyncio.get_running_loop()
                seen["on the event loop"] = True
            except RuntimeError:
                seen["on the event loop"] = False
            return real(user_id)

        monkeypatch.setattr(account_deletion, "plan_account_deletion", watching)
        _as(SOLO)

        assert client.get("/api/auth/me/delete-preview").status_code == 200
        assert seen == {"on the event loop": False}

    def test_the_index_is_built_afresh_when_teams_went_with_the_account(
        self, client, seeded, monkeypatch, no_supabase_calls
    ):
        """The index is a cache of what the stored games say. After teams
        were erased it is built again from the games that are left, so
        nothing in it can still point at what is gone."""
        from storage import index_storage

        index_storage.rebuild_index()
        index = index_storage._load_index()
        stale_game = "2019-05-04_Team-H_vs_Team-I_1556000000009"
        index["teamGames"]["Team-H-0000"] = [stale_game]
        index["gameRoster"][stale_game] = ["Zoe-0000"]
        index["playerGames"]["Zoe-0000"] = [stale_game]
        index_storage._save_index(index)

        _allow_auth_delete(monkeypatch)
        _as(SOLO)
        response = client.request("DELETE", "/api/auth/me?confirm_erase_teams=true")
        assert response.status_code == 200, response.text

        index = index_storage._load_index()
        assert "Team-H-0000" not in index["teamGames"]
        assert stale_game not in index["gameRoster"]
        assert "Zoe-0000" not in index["playerGames"]
