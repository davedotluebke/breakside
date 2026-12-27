"""
Tests for the invite redemption lifecycle and the /join short-link route.

POST /api/invites/{code}/redeem had no coverage before the 2026-07-22 invite-
URL fix; these pin the full lifecycle (single-use coach invites, already-
member, revoked/expired/unknown codes, case-insensitivity, multi-use viewer
invites) plus the /join/{code} redirect to the invite link on the app's site
(the API host has no copy of the join page).

Run: cd breakside_server && python -m pytest test_invite_redeem.py -v
"""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient


OWNER = {"id": "redeem-owner", "email": "owner@test", "role": "authenticated"}
JOINER_A = {"id": "redeem-joiner-a", "email": "a@test", "role": "authenticated"}
JOINER_B = {"id": "redeem-joiner-b", "email": "b@test", "role": "authenticated"}
VIEWER_1 = {"id": "redeem-viewer-1", "email": "v1@test", "role": "authenticated"}
VIEWER_2 = {"id": "redeem-viewer-2", "email": "v2@test", "role": "authenticated"}


@pytest.fixture(scope="module")
def seeded(tmp_path_factory):
    """Temp data dir with one team whose coach is OWNER.
    Restores patched config/storage dirs on teardown."""
    data_dir = tmp_path_factory.mktemp("invite_redeem_data")

    import config
    from storage import (
        team_storage, player_storage, membership_storage, index_storage,
        invite_storage,
    )

    patches = [
        (config, "TEAMS_DIR", data_dir / "teams"),
        (config, "PLAYERS_DIR", data_dir / "players"),
        (config, "USERS_DIR", data_dir / "users"),
        (config, "MEMBERSHIPS_DIR", data_dir / "memberships"),
        (config, "INVITES_DIR", data_dir / "invites"),
        (config, "INDEX_FILE", data_dir / "index.json"),
        (team_storage, "TEAMS_DIR", data_dir / "teams"),
        (player_storage, "PLAYERS_DIR", data_dir / "players"),
        (membership_storage, "MEMBERSHIPS_DIR", data_dir / "memberships"),
        (membership_storage, "INDEX_FILE", data_dir / "memberships" / "_index.json"),
        (invite_storage, "INVITES_DIR", data_dir / "invites"),
        (invite_storage, "INDEX_FILE", data_dir / "invites" / "_index.json"),
        (index_storage, "INDEX_FILE", data_dir / "index.json"),
        (index_storage, "TEAMS_DIR", data_dir / "teams"),
        (index_storage, "PLAYERS_DIR", data_dir / "players"),
    ]
    saved = [(mod, name, getattr(mod, name)) for mod, name, _ in patches]
    for mod, name, value in patches:
        if name.endswith("_DIR"):
            value.mkdir(parents=True, exist_ok=True)
        setattr(mod, name, value)

    team_id = team_storage.save_team({"name": "Redeem Test Team", "playerIds": []})
    membership_storage.create_membership(
        team_id=team_id, user_id=OWNER["id"], role="coach")
    index_storage.rebuild_index()

    yield {"data_dir": data_dir, "team_id": team_id}

    for mod, name, original in saved:
        setattr(mod, name, original)


@pytest.fixture
def client(seeded, monkeypatch):
    monkeypatch.setenv("BREAKSIDE_AUTH_REQUIRED", "true")
    from main import app
    c = TestClient(app)
    yield c
    app.dependency_overrides.clear()


def _as(user):
    from main import app
    from auth.jwt_validation import get_current_user, get_optional_user
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_optional_user] = lambda: user


def _mint(seeded, role="coach", **kwargs):
    from storage import invite_storage
    return invite_storage.create_invite(
        team_id=seeded["team_id"], role=role, created_by=OWNER["id"], **kwargs)


class TestCreateInviteUrl:
    def test_coach_invite_minted_with_short_url(self, client, seeded):
        _as(OWNER)
        r = client.post(f"/api/teams/{seeded['team_id']}/invites",
                        json={"role": "coach"})
        assert r.status_code == 200
        body = r.json()
        assert body["url"] == f"https://www.breakside.pro/join/{body['code']}"
        assert len(body["code"]) == 8
        assert body["invite"]["maxUses"] == 1  # coach invites are single-use


class TestRedeem:
    def test_redeem_creates_coach_membership(self, client, seeded):
        from storage.membership_storage import get_user_team_role
        invite = _mint(seeded)
        _as(JOINER_A)
        r = client.post(f"/api/invites/{invite['code']}/redeem")
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "joined"
        assert body["membership"]["role"] == "coach"
        assert body["team"]["name"] == "Redeem Test Team"
        assert get_user_team_role(JOINER_A["id"], seeded["team_id"]) == "coach"

    def test_single_use_invite_rejects_second_redeem(self, client, seeded):
        invite = _mint(seeded)
        _as(JOINER_B)
        assert client.post(f"/api/invites/{invite['code']}/redeem").status_code == 200
        _as(VIEWER_1)
        r = client.post(f"/api/invites/{invite['code']}/redeem")
        assert r.status_code == 410
        assert "already been used" in r.json()["detail"]

    def test_existing_member_gets_409(self, client, seeded):
        invite = _mint(seeded)
        _as(OWNER)
        r = client.post(f"/api/invites/{invite['code']}/redeem")
        assert r.status_code == 409
        assert "already a member" in r.json()["detail"].lower()

    def test_unknown_code_404(self, client, seeded):
        _as(JOINER_A)
        assert client.post("/api/invites/QQQQQQQQ/redeem").status_code == 404

    def test_code_is_case_insensitive(self, client, seeded):
        from storage.membership_storage import get_user_team_membership
        invite = _mint(seeded)
        # Fresh user so the redeem isn't rejected as already-member.
        joiner = {"id": "redeem-lowercase", "email": "lc@test", "role": "authenticated"}
        _as(joiner)
        r = client.post(f"/api/invites/{invite['code'].lower()}/redeem")
        assert r.status_code == 200
        assert get_user_team_membership(joiner["id"], seeded["team_id"]) is not None

    def test_revoked_invite_410(self, client, seeded):
        from storage import invite_storage
        invite = _mint(seeded)
        invite_storage.revoke_invite(invite["id"], OWNER["id"])
        _as(VIEWER_1)
        r = client.post(f"/api/invites/{invite['code']}/redeem")
        assert r.status_code == 410
        assert "revoked" in r.json()["detail"]

    def test_expired_invite_410(self, client, seeded):
        from storage import invite_storage
        from storage.file_utils import atomic_write_json
        invite = _mint(seeded)
        invite["expiresAt"] = (
            datetime.now(timezone.utc) - timedelta(days=1)
        ).isoformat().replace("+00:00", "Z")
        atomic_write_json(invite_storage._invite_file(invite["id"]), invite)
        _as(VIEWER_1)
        r = client.post(f"/api/invites/{invite['code']}/redeem")
        assert r.status_code == 410
        assert "expired" in r.json()["detail"]

    def test_viewer_invite_is_multi_use(self, client, seeded):
        from storage import invite_storage
        invite = _mint(seeded, role="viewer")
        for user in (VIEWER_1, VIEWER_2):
            _as(user)
            r = client.post(f"/api/invites/{invite['code']}/redeem")
            assert r.status_code == 200
            assert r.json()["membership"]["role"] == "viewer"
        assert invite_storage.is_invite_valid(
            invite_storage.get_invite(invite["id"]))


class TestJoinShortLink:
    """/join/{code} on the API host must REDIRECT to the invite link on the
    app's site, never serve a page: this host has no copy of the join page.
    """

    def test_redirects_to_the_join_link_on_the_apps_site(self, client, seeded):
        r = client.get("/join/ABC12", follow_redirects=False)
        assert r.status_code == 302
        assert r.headers["location"] == "https://www.breakside.pro/join/ABC12"

    def test_it_is_the_link_the_invite_was_handed_out_with(self, client, seeded):
        _as(OWNER)
        made = client.post(f"/api/teams/{seeded['team_id']}/invites",
                           json={"role": "viewer"}).json()
        r = client.get(f"/join/{made['code']}", follow_redirects=False)
        assert r.headers["location"] == made["url"]

    def test_asset_like_paths_are_not_answered_with_html(self, client, seeded):
        # join.js / landing.css style requests must not get a document back.
        for path in ("/join/join.js", "/join/landing.css", "/join/supabaseInit.js"):
            r = client.get(path, follow_redirects=False)
            assert r.status_code == 404, path

    def test_the_join_page_itself_is_on_the_apps_site(self, client, seeded):
        r = client.get("/landing/join.html?code=ABC12", follow_redirects=False)
        assert r.status_code == 301
        assert r.headers["location"] == (
            "https://www.breakside.pro/landing/join.html?code=ABC12")


class TestCodeLength:
    """Codes went from 5 characters to 8 (32^5 = 33.5M -> 32^8 = 1.1e12).

    GET /api/invites/{code}/info is an unauthenticated, unthrottled oracle
    that says whether a code is real, so the old keyspace was walkable and a
    hit joins the attacker to a stranger's team. Length is the fix.

    Nothing validates length on the way *in*: lookup is a dict hit on the
    byCode index and the routers only run validate_id (a charset regex with no
    length bound). Codes minted at the old length therefore keep redeeming
    until they expire, which these tests pin — a length check added later
    would silently strand every invite already in circulation.
    """

    def test_generated_code_is_eight_chars_from_the_safe_alphabet(self):
        from storage import invite_storage
        for _ in range(20):
            code = invite_storage.generate_invite_code()
            assert len(code) == 8
            assert set(code) <= set(invite_storage.INVITE_ALPHABET)

    def test_eight_char_code_round_trips_create_info_redeem(self, client, seeded):
        invite = _mint(seeded, role="viewer")
        assert len(invite["code"]) == 8

        joiner = {"id": "len-joiner-8", "email": "8@test", "role": "authenticated"}
        _as(joiner)

        info = client.get(f"/api/invites/{invite['code']}/info")
        assert info.status_code == 200
        assert info.json()["teamName"] == "Redeem Test Team"

        r = client.post(f"/api/invites/{invite['code']}/redeem")
        assert r.status_code == 200
        assert r.json()["membership"]["role"] == "viewer"

    def test_legacy_five_char_code_still_redeems(self, client, seeded):
        """Backward compatibility: invites minted before the lengthening are
        live in people's inboxes and text messages."""
        from storage import invite_storage

        legacy = invite_storage.create_invite(
            team_id=seeded["team_id"], role="viewer", created_by=OWNER["id"])
        # Re-mint the record under a 5-character code, the way it would have
        # been stored before the change.
        invite_storage._update_index_remove(legacy)
        legacy["code"] = "X7K2M"
        invite_storage.atomic_write_json(
            invite_storage._invite_file(legacy["id"]), legacy)
        invite_storage._update_index_add(legacy)

        joiner = {"id": "len-joiner-5", "email": "5@test", "role": "authenticated"}
        _as(joiner)

        assert client.get("/api/invites/X7K2M/info").status_code == 200
        r = client.post("/api/invites/X7K2M/redeem")
        assert r.status_code == 200
        assert r.json()["membership"]["role"] == "viewer"
