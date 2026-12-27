"""
A team ID that still has data stored under it, and who may use that ID.

Deleting a team used to remove its record and nothing else: the games, the
memberships, the invites, the tournament events, the share links and the email
lists stayed, all still keyed to the team's ID. Everything keyed to an ID
belongs to whoever holds that ID, so the server has to decide who that is when
the record itself is gone:

- creating a team under such an ID is for a coach of what is left (their
  membership is still there), or an administrator;
- so is erasing what is left, and looking at what is left;
- and a team is no longer deleted out from under its games.

Run: pytest breakside_server/test_team_leftovers.py
"""
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import act_as

COACH_A = {"id": "left-coach-a", "email": "coach-a@test", "role": "authenticated"}
VIEWER_A = {"id": "left-viewer-a", "email": "viewer-a@test", "role": "authenticated"}
COACH_B = {"id": "left-coach-b", "email": "coach-b@test", "role": "authenticated"}
NEWCOMER = {"id": "left-newcomer", "email": "newcomer@test", "role": "authenticated"}
ADMIN = {"id": "left-admin", "email": "admin@test", "role": "authenticated"}

TEAM_A = "Team-A-aaaa"
TEAM_B = "Team-B-bbbb"
GAME_A = "2026-10-03_Team-A_vs_Team-F_1791000000001"
EVENT_A = "Fall-Cup-e1e1"
UNUSED_ID = "Team-D-dddd"
OLD_ID = "Team-E-eeee"


def tree(root):
    """Every file's bytes, to prove a refused request changed nothing."""
    return {str(p.relative_to(root)): p.read_bytes()
            for p in sorted(Path(root).rglob("*")) if p.is_file()}


def game_document(game_id, team_id):
    return {
        "id": game_id, "teamId": team_id, "team": "Team A", "opponent": "Team F",
        "scores": {"team": 1, "opponent": 0},
        "gameStartTimestamp": "2026-10-03T10:00:00",
        "rosterSnapshot": {"capturedAt": "2026-10-03T09:59:00", "players": [
            {"id": "Alice-7f3a", "name": "Alice", "number": "7", "gender": "FMP"},
        ]},
        "points": [{"players": ["Alice"], "winner": "team", "possessions": []}],
    }


def leave(kind, team_id, user=COACH_A):
    """Store one thing of ``kind`` under ``team_id``, as if a team had it."""
    from storage import (
        event_storage, game_storage, invite_storage, mail_storage,
        membership_storage, share_storage,
    )
    slug = team_id.split("-")[-1]
    if kind == "membership":
        membership_storage.create_membership(team_id, user["id"], "coach")
    elif kind == "game":
        game_id = f"2026-10-01_Old_vs_Team-G_{slug}"
        game_storage.save_game_version(game_id, game_document(game_id, team_id))
    elif kind == "invite":
        invite_storage.create_invite(team_id, "viewer", user["id"])
    elif kind == "event":
        event_storage.save_event({"name": "Old Cup", "teamId": team_id,
                                  "roster": {"playerIds": []}})
    elif kind == "share":
        share_storage.create_share_link(f"2026-10-01_Gone_vs_Team-G_{slug}",
                                        team_id, user["id"])
    elif kind == "mail":
        mail_storage.create_mail_directory(team_id, f"old{slug}", "Old Team")
    else:  # pragma: no cover
        raise ValueError(kind)


LEFTOVER_KINDS = ["membership", "game", "invite", "event", "share", "mail"]
# What a plain delete takes with the team, and what it must not strand.
DATA_KINDS = ["game", "event", "share", "mail"]


@pytest.fixture
def world(isolated_data):
    """Team A with everything a team can have (a coach, a viewer, a player, a
    game with a share link, an invite, a tournament event, an email list);
    Team B beside it; a newcomer who coaches nothing; an administrator."""
    from storage import (
        event_storage, game_storage, index_storage, invite_storage,
        mail_storage, membership_storage, player_storage, share_storage,
        team_storage, user_storage,
    )

    player_storage.save_player({"name": "Alice", "createdBy": COACH_A["id"]}, "Alice-7f3a")
    player_storage.save_player({"name": "Bob", "createdBy": COACH_B["id"]}, "Bob-1a2b")
    team_storage.save_team({"name": "Team A", "playerIds": ["Alice-7f3a"], "lines": []}, TEAM_A)
    team_storage.save_team({"name": "Team B", "playerIds": ["Bob-1a2b"], "lines": []}, TEAM_B)

    membership_storage.create_membership(TEAM_A, COACH_A["id"], "coach")
    membership_storage.create_membership(TEAM_A, VIEWER_A["id"], "viewer")
    membership_storage.create_membership(TEAM_B, COACH_B["id"], "coach")
    user_storage.save_user({"id": ADMIN["id"], "email": ADMIN["email"], "isAdmin": True})

    game_storage.save_game_version(GAME_A, game_document(GAME_A, TEAM_A))
    share = share_storage.create_share_link(GAME_A, TEAM_A, COACH_A["id"])
    invite = invite_storage.create_invite(TEAM_A, "viewer", COACH_A["id"])
    event_storage.save_event({"name": "Fall Cup", "teamId": TEAM_A,
                              "roster": {"playerIds": ["Alice-7f3a"]}}, EVENT_A)
    mail_storage.create_mail_directory(TEAM_A, "teama", "Team A")
    mail_storage.add_mail_contact(TEAM_A, {
        "kind": "guardian", "name": "Parent of Alice",
        "emails": ["alices.parent@example.test"], "playerIds": ["Alice-7f3a"]})
    index_storage.rebuild_index()
    return {"root": isolated_data, "share": share, "invite": invite}


@pytest.fixture
def gone(world):
    """Team A's record removed and nothing else: what a deleted team used to
    leave on the server."""
    from storage import team_storage
    team_storage.delete_team(TEAM_A)
    return world


@pytest.fixture
def client(world):
    from main import app
    yield TestClient(app)
    app.dependency_overrides.clear()


def members_of(team_id):
    from storage import membership_storage
    return sorted((m["userId"], m["role"])
                  for m in membership_storage.get_team_memberships(team_id))


def team_stored(team_id):
    from storage import team_storage
    return team_storage.team_exists(team_id)


# =============================================================================
# Creating a team under an ID that still has data
# =============================================================================

class TestCreatingUnderAnIdWithData:
    @pytest.mark.parametrize("user", [NEWCOMER, COACH_B, VIEWER_A],
                             ids=["no-team", "another-teams-coach", "its-viewer"])
    def test_it_is_refused_to_anyone_but_its_coaches(self, client, gone, user):
        before = tree(gone["root"])
        act_as(user)

        response = client.post("/api/teams", json={"id": TEAM_A, "name": "Anything"})

        assert response.status_code == 409
        assert set(response.json()) == {"detail"}
        assert not team_stored(TEAM_A)
        assert tree(gone["root"]) == before
        # ...and so the team's game stays closed to them.
        if user is not VIEWER_A:
            assert client.get(f"/api/games/{GAME_A}").status_code == 403

    def test_one_of_its_coaches_brings_it_back(self, client, gone):
        act_as(COACH_A)

        response = client.post("/api/teams", json={
            "id": TEAM_A, "name": "Team A", "playerIds": ["Alice-7f3a"]})

        assert response.status_code == 200
        assert response.json()["status"] == "created"
        assert team_stored(TEAM_A)
        # The memberships that were there are the memberships: nobody new,
        # nobody twice.
        assert members_of(TEAM_A) == [(COACH_A["id"], "coach"), (VIEWER_A["id"], "viewer")]
        assert client.get(f"/api/games/{GAME_A}").status_code == 200

    def test_an_administrator_may(self, client, gone):
        act_as(ADMIN)
        assert client.post("/api/teams", json={"id": TEAM_A, "name": "Team A"}).status_code == 200
        assert team_stored(TEAM_A)

    @pytest.mark.parametrize("kind", LEFTOVER_KINDS)
    def test_any_one_kind_of_data_is_enough(self, client, world, kind):
        leave(kind, OLD_ID)
        act_as(NEWCOMER)

        response = client.post("/api/teams", json={"id": OLD_ID, "name": "Mine Now"})

        assert response.status_code == 409
        assert not team_stored(OLD_ID)
        assert (NEWCOMER["id"], "coach") not in members_of(OLD_ID)

    def test_an_id_with_nothing_under_it_is_free(self, client, world):
        act_as(NEWCOMER)

        response = client.post("/api/teams", json={"id": UNUSED_ID, "name": "Team D"})

        assert response.status_code == 200
        assert members_of(UNUSED_ID) == [(NEWCOMER["id"], "coach")]

    def test_a_team_made_without_an_id_is_unaffected(self, client, gone):
        act_as(NEWCOMER)
        response = client.post("/api/teams", json={"name": "Team A"})
        assert response.status_code == 200
        assert response.json()["team_id"] != TEAM_A

    def test_updating_a_team_one_coaches_is_unaffected(self, client, world):
        act_as(COACH_A)
        response = client.post("/api/teams", json={
            "id": TEAM_A, "name": "Team A renamed", "playerIds": ["Alice-7f3a"]})
        assert response.status_code == 200
        assert response.json()["status"] == "updated"


# =============================================================================
# Erasing what a deleted team left
# =============================================================================

class TestErasingWhatIsLeft:
    @pytest.mark.parametrize("user", [NEWCOMER, COACH_B, VIEWER_A],
                             ids=["no-team", "another-teams-coach", "its-viewer"])
    def test_it_is_refused_to_anyone_but_its_coaches(self, client, gone, user):
        before = tree(gone["root"])
        act_as(user)

        preview = client.get(f"/api/teams/{TEAM_A}/erase-preview")
        erase = client.post(f"/api/teams/{TEAM_A}/erase")

        assert preview.status_code == 403 and erase.status_code == 403
        assert set(preview.json()) == {"detail"} and set(erase.json()) == {"detail"}
        assert tree(gone["root"]) == before

    def test_the_answer_is_the_same_whether_or_not_anything_is_there(self, client, gone):
        """Someone with no say over an ID gets one answer for a team that is
        live, one that is gone and one that never was."""
        act_as(COACH_B)
        answers = set()
        for team_id in (TEAM_A, UNUSED_ID):
            for response in (client.get(f"/api/teams/{team_id}/erase-preview"),
                             client.post(f"/api/teams/{team_id}/erase")):
                answers.add((response.status_code, json.dumps(response.json(), sort_keys=True)))
        act_as(COACH_A)
        for response in (client.get(f"/api/teams/{TEAM_B}/erase-preview"),
                         client.post(f"/api/teams/{TEAM_B}/erase")):
            answers.add((response.status_code, json.dumps(response.json(), sort_keys=True)))

        assert len(answers) == 1 and next(iter(answers))[0] == 403
        assert not (gone["root"] / "erased.json").exists()

    def test_one_of_its_coaches_sees_and_clears_what_is_left(self, client, gone):
        act_as(COACH_A)
        link = f"/api/share/{gone['share']['hash']}"
        assert client.get(link).status_code == 200

        preview = client.get(f"/api/teams/{TEAM_A}/erase-preview")
        assert preview.status_code == 200
        counts = preview.json()["willErase"]
        assert (counts["teams"], counts["games"], counts["memberships"],
                counts["invites"], counts["events"], counts["shares"],
                counts["mailContacts"]) == (0, 1, 2, 1, 1, 1, 1)

        erased = client.post(f"/api/teams/{TEAM_A}/erase")
        assert erased.status_code == 200
        assert erased.json()["erased"] == counts

        root = gone["root"]
        assert not (root / "games" / GAME_A).exists()
        assert not (root / "events" / f"{EVENT_A}.json").exists()
        assert not (root / "mail" / TEAM_A).exists()
        assert members_of(TEAM_A) == []
        assert client.get(link).status_code == 404
        # The ID is retired with the data.
        assert client.post("/api/teams", json={"id": TEAM_A, "name": "Team A"}).status_code == 410

    def test_the_coach_who_cleared_it_may_ask_again(self, client, gone):
        act_as(COACH_A)
        assert client.post(f"/api/teams/{TEAM_A}/erase").status_code == 200
        before = tree(gone["root"])

        again = client.post(f"/api/teams/{TEAM_A}/erase")
        preview = client.get(f"/api/teams/{TEAM_A}/erase-preview")

        assert again.status_code == 200 and preview.status_code == 200
        assert not any(again.json()["erased"].values())
        assert not any(preview.json()["willErase"].values())
        assert tree(gone["root"]) == before

    def test_nobody_else_may_ask_about_it_afterwards(self, client, gone):
        act_as(COACH_A)
        assert client.post(f"/api/teams/{TEAM_A}/erase").status_code == 200

        for user in (COACH_B, VIEWER_A, NEWCOMER):
            act_as(user)
            assert client.get(f"/api/teams/{TEAM_A}/erase-preview").status_code == 403
            assert client.post(f"/api/teams/{TEAM_A}/erase").status_code == 403

    def test_an_administrator_may(self, client, gone):
        act_as(ADMIN)
        response = client.post(f"/api/teams/{TEAM_A}/erase")
        assert response.status_code == 200
        assert response.json()["erased"]["games"] == 1
        assert not (gone["root"] / "games" / GAME_A).exists()

    def test_an_id_nobody_ever_used_is_not_retired(self, client, world):
        """Erasing nothing records nothing: the ID stays free."""
        before = tree(world["root"])
        act_as(ADMIN)

        response = client.post(f"/api/teams/{UNUSED_ID}/erase")

        assert response.status_code == 200
        assert not any(response.json()["erased"].values())
        assert tree(world["root"]) == before
        act_as(NEWCOMER)
        assert client.post("/api/teams", json={"id": UNUSED_ID, "name": "Team D"}).status_code == 200

    def test_a_live_team_is_erased_by_its_coach_as_before(self, client, world):
        act_as(COACH_A)
        response = client.post(f"/api/teams/{TEAM_A}/erase")
        assert response.status_code == 200
        assert response.json()["erased"]["teams"] == 1
        assert not team_stored(TEAM_A)
        # ...and asking again is answered, not refused.
        assert client.post(f"/api/teams/{TEAM_A}/erase").status_code == 200


# =============================================================================
# Deleting a team
# =============================================================================

class TestDeletingATeam:
    def test_a_team_with_nothing_but_members_goes_and_frees_its_id(self, client, world):
        from storage import invite_storage
        act_as(COACH_B)
        invite = client.post(f"/api/teams/{TEAM_B}/invites", json={"role": "viewer"})
        assert invite.status_code in (200, 201), invite.text
        assert invite_storage.list_team_invites(TEAM_B)

        response = client.delete(f"/api/teams/{TEAM_B}")

        assert response.status_code == 200
        assert response.json()["status"] == "deleted"
        assert not team_stored(TEAM_B)
        # Nothing is left under the ID, so it is anyone's to use again and
        # comes with nothing.
        assert members_of(TEAM_B) == []
        assert invite_storage.list_team_invites(TEAM_B) == []
        act_as(NEWCOMER)
        assert client.post("/api/teams", json={"id": TEAM_B, "name": "Team B"}).status_code == 200
        assert members_of(TEAM_B) == [(NEWCOMER["id"], "coach")]

    @pytest.mark.parametrize("kind", DATA_KINDS)
    def test_a_team_that_still_has_data_is_not_deleted(self, client, world, kind):
        leave(kind, TEAM_B, COACH_B)
        before = tree(world["root"])
        act_as(COACH_B)

        response = client.delete(f"/api/teams/{TEAM_B}")

        assert response.status_code == 409
        assert "erase" in response.json()["detail"].lower()
        assert team_stored(TEAM_B)
        assert tree(world["root"]) == before

    def test_the_players_keep_their_records(self, client, world):
        act_as(COACH_B)
        assert client.delete(f"/api/teams/{TEAM_B}").status_code == 200
        assert (world["root"] / "players" / "Bob-1a2b.json").exists()

    def test_someone_who_does_not_coach_it_cannot(self, client, world):
        for user in (COACH_A, NEWCOMER):
            act_as(user)
            assert client.delete(f"/api/teams/{TEAM_B}").status_code == 403
        assert team_stored(TEAM_B)
