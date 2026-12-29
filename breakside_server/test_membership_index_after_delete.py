"""
The index of memberships after a team or an account is deleted.

Each membership is a file of its own, and ``memberships/_index.json`` files
it twice, under its team and under its user. The index is a cache of those
files. An entry can be left with no file behind it (a file removed behind
the server's back, an index written back from an older copy), and:

- such an entry is nobody's membership: every look-up goes from the entry to
  the file, so it gives no role, no place among a team's members and no claim
  to the team's ID, also once a team is made again under that ID;
- erasing a team, or deleting one, leaves no entry under the team's ID,
  whether or not there is a membership behind it, so the index stops naming
  the team;
- deleting an account leaves no entry under the account's ID.

``test_index_after_delete.py`` is the same for the index of games.

Run: pytest breakside_server/test_membership_index_after_delete.py
"""
import json
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import act_as

COACH_A = {"id": "mindex-coach-a", "email": "coach-a@test", "role": "authenticated"}
VIEWER_A = {"id": "mindex-viewer-a", "email": "viewer-a@test", "role": "authenticated"}
COACH_B = {"id": "mindex-coach-b", "email": "coach-b@test", "role": "authenticated"}
# Has entries in the index with no membership behind them, where a test
# files one.
FORMER = {"id": "mindex-former", "email": "former@test", "role": "authenticated"}
NEWCOMER = {"id": "mindex-newcomer", "email": "newcomer@test", "role": "authenticated"}
ADMIN = {"id": "mindex-admin", "email": "admin@test", "role": "authenticated"}

TEAM_A = "Team-A-aaaa"   # has a game: it can be erased, not deleted
TEAM_B = "Team-B-bbbb"   # has members only: it can be deleted
TEAM_C = "Team-C-cccc"   # nothing happens to it
TEAM_D = "Team-D-dddd"   # has no record

ALICE = "Alice-7f3a"
BOB = "Bob-1a2b"

GAME_A1 = "2026-10-03_Team-A_vs_Team-F_1791000000001"

NEW_TEAM = {"playerIds": [], "lines": []}


def tree(root):
    """Every file's bytes, to prove that something changed nothing."""
    return {str(p.relative_to(root)): p.read_bytes()
            for p in sorted(Path(root).rglob("*")) if p.is_file()}


def files_naming(root, text):
    """The files under ``root`` whose bytes contain ``text``."""
    needle = text.encode("utf-8")
    return sorted(str(p.relative_to(root)) for p in Path(root).rglob("*")
                  if p.is_file() and needle in p.read_bytes())


def membership_index(root):
    return json.loads((Path(root) / "memberships" / "_index.json").read_text())


def where_filed(index, membership_id):
    """Where the index lists ``membership_id``: ``(map, key)`` pairs."""
    return [(name, key) for name in ("byTeam", "byUser")
            for key, entries in sorted(index.get(name, {}).items())
            if membership_id in entries]


def entry_without_a_membership(team_id, user, role="coach"):
    """File a membership of ``team_id`` for ``user`` in the index, under the
    team and under the user, and take its file away. Returns the entry: the
    membership's ID."""
    from storage import membership_storage
    membership = membership_storage.create_membership(team_id, user["id"], role)
    (membership_storage.MEMBERSHIPS_DIR / f"{membership['id']}.json").unlink()
    return membership["id"]


@pytest.fixture
def world(isolated_data):
    """Team A (Alice, Bob, one game) with a coach and a viewer; Team B with
    a coach and nothing else; Team C with the same coach and Team A's viewer;
    an account with no membership, a newcomer and an administrator."""
    from storage import (
        game_storage, index_storage, membership_storage, player_storage,
        team_storage, user_storage,
    )

    for player_id in (ALICE, BOB):
        player_storage.save_player({"name": player_id.split("-")[0]}, player_id)
    team_storage.save_team({"name": "Team A", "playerIds": [ALICE, BOB], "lines": []}, TEAM_A)
    team_storage.save_team({"name": "Team B", "playerIds": [], "lines": []}, TEAM_B)
    team_storage.save_team({"name": "Team C", "playerIds": [], "lines": []}, TEAM_C)

    for user in (COACH_A, VIEWER_A, COACH_B, FORMER, NEWCOMER):
        user_storage.create_or_update_user(user["id"], user["email"])
    user_storage.save_user({"id": ADMIN["id"], "email": ADMIN["email"], "isAdmin": True})

    filed = {}
    for team_id, user, role in (
        (TEAM_A, COACH_A, "coach"), (TEAM_A, VIEWER_A, "viewer"),
        (TEAM_B, COACH_B, "coach"),
        (TEAM_C, COACH_B, "coach"), (TEAM_C, VIEWER_A, "viewer"),
    ):
        filed[(team_id, user["id"])] = membership_storage.create_membership(
            team_id, user["id"], role)["id"]

    index_storage.rebuild_index()
    game_storage.save_game_version(GAME_A1, {
        "id": GAME_A1, "teamId": TEAM_A, "team": "Team A", "opponent": "Team F",
        "scores": {"team": 1, "opponent": 0},
        "points": [{"players": [ALICE, BOB], "winner": "team"}],
    })
    return {"root": isolated_data, "filed": filed}


@pytest.fixture
def client(world):
    from main import app
    yield TestClient(app)
    app.dependency_overrides.clear()


# =============================================================================
# An entry with no membership behind it
# =============================================================================

class TestAnEntryWithNoMembershipBehindIt:
    """It is in the team's list and in the user's, as a coach's would be,
    and it is nobody's membership."""

    def test_the_world_files_each_membership_under_its_team_and_its_user(self, world):
        """What the tests below start from."""
        index = membership_index(world["root"])
        filed = world["filed"]

        assert index["byTeam"] == {
            TEAM_A: [filed[(TEAM_A, COACH_A["id"])], filed[(TEAM_A, VIEWER_A["id"])]],
            TEAM_B: [filed[(TEAM_B, COACH_B["id"])]],
            TEAM_C: [filed[(TEAM_C, COACH_B["id"])], filed[(TEAM_C, VIEWER_A["id"])]],
        }
        assert index["byUser"] == {
            COACH_A["id"]: [filed[(TEAM_A, COACH_A["id"])]],
            VIEWER_A["id"]: [filed[(TEAM_A, VIEWER_A["id"])], filed[(TEAM_C, VIEWER_A["id"])]],
            COACH_B["id"]: [filed[(TEAM_B, COACH_B["id"])], filed[(TEAM_C, COACH_B["id"])]],
        }

    def test_it_is_filed_like_any_other(self, world):
        entry = entry_without_a_membership(TEAM_A, FORMER)

        assert where_filed(membership_index(world["root"]), entry) == [
            ("byTeam", TEAM_A), ("byUser", FORMER["id"])]
        assert not (world["root"] / "memberships" / f"{entry}.json").exists()

    def test_it_gives_its_user_no_role_on_the_team(self, client, world):
        from storage import membership_storage
        entry_without_a_membership(TEAM_A, FORMER)

        assert membership_storage.get_user_team_role(FORMER["id"], TEAM_A) is None
        assert membership_storage.get_user_teams(FORMER["id"]) == []

        act_as(FORMER)
        assert client.get("/api/teams").json() == {"teams": [], "count": 0}
        for path in (f"/api/teams/{TEAM_A}", f"/api/teams/{TEAM_A}/members",
                     f"/api/teams/{TEAM_A}/games", f"/api/teams/{TEAM_A}/players",
                     f"/api/games/{GAME_A1}"):
            assert client.get(path).status_code == 403, path

    def test_it_is_not_one_of_the_teams_members(self, client, world):
        from storage import membership_storage
        entry_without_a_membership(TEAM_A, FORMER)

        act_as(COACH_A)
        members = client.get(f"/api/teams/{TEAM_A}/members").json()

        assert members["count"] == 2
        assert sorted(m["userId"] for m in members["members"]) == sorted(
            [COACH_A["id"], VIEWER_A["id"]])
        assert membership_storage.get_team_coaches(TEAM_A) == [COACH_A["id"]]

    def test_it_does_not_let_its_user_erase_the_team(self, client, world):
        entry_without_a_membership(TEAM_A, FORMER)
        before = tree(world["root"])

        act_as(FORMER)
        assert client.get(f"/api/teams/{TEAM_A}/erase-preview").status_code == 403
        assert client.post(f"/api/teams/{TEAM_A}/erase").status_code == 403
        assert client.delete(f"/api/teams/{TEAM_A}").status_code == 403

        assert tree(world["root"]) == before

    def test_it_does_not_let_its_user_take_the_id_of_a_team_whose_record_is_gone(
            self, client, world):
        """What a team left behind under its ID is for a coach whose
        membership is stored, and for an administrator."""
        from storage import team_storage
        entry_without_a_membership(TEAM_A, FORMER)
        team_storage.delete_team(TEAM_A)
        before = tree(world["root"])

        act_as(FORMER)
        refused = client.post("/api/teams", json={"id": TEAM_A, "name": "Team A", **NEW_TEAM})

        assert refused.status_code == 409
        assert tree(world["root"]) == before

    def test_a_team_made_under_its_id_is_closed_to_its_user(self, client, world):
        """An ID with no record and nothing stored under it is free. Whoever
        makes a team there is its only member, whatever the index lists
        under the ID."""
        entry = entry_without_a_membership(TEAM_D, FORMER)

        act_as(NEWCOMER)
        made = client.post("/api/teams", json={"id": TEAM_D, "name": "Team D", **NEW_TEAM})
        assert made.status_code == 200 and made.json()["status"] == "created"
        members = client.get(f"/api/teams/{TEAM_D}/members").json()
        assert [m["userId"] for m in members["members"]] == [NEWCOMER["id"]]

        act_as(FORMER)
        assert client.get(f"/api/teams/{TEAM_D}").status_code == 403
        assert client.get(f"/api/teams/{TEAM_D}/members").status_code == 403
        assert client.get("/api/teams").json() == {"teams": [], "count": 0}
        assert client.put(f"/api/teams/{TEAM_D}", json={"name": "Team D", **NEW_TEAM}
                          ).status_code == 403
        assert entry in membership_index(world["root"])["byTeam"][TEAM_D]

    def test_looking_with_it_there_changes_nothing(self, client, world):
        entry_without_a_membership(TEAM_A, FORMER)
        before = tree(world["root"])

        for user in (FORMER, COACH_A, VIEWER_A, ADMIN):
            act_as(user)
            client.get("/api/teams")
            client.get(f"/api/teams/{TEAM_A}")
            client.get(f"/api/teams/{TEAM_A}/members")
            client.get(f"/api/teams/{TEAM_A}/erase-preview")

        assert tree(world["root"]) == before


# =============================================================================
# Erasing a team
# =============================================================================

class TestErasingATeam:
    def test_it_leaves_no_entry_for_the_team(self, client, world):
        act_as(COACH_A)

        response = client.post(f"/api/teams/{TEAM_A}/erase")

        assert response.status_code == 200
        index = membership_index(world["root"])
        assert TEAM_A not in index["byTeam"]
        assert COACH_A["id"] not in index["byUser"]
        assert index["byUser"][VIEWER_A["id"]] == [world["filed"][(TEAM_C, VIEWER_A["id"])]]

    def test_an_entry_with_no_membership_behind_it_goes_with_the_team(self, client, world):
        entry = entry_without_a_membership(TEAM_A, FORMER)
        act_as(COACH_A)

        response = client.post(f"/api/teams/{TEAM_A}/erase")

        assert response.status_code == 200
        index = membership_index(world["root"])
        assert TEAM_A not in index["byTeam"]
        assert where_filed(index, entry) == []
        assert FORMER["id"] not in index["byUser"]

    def test_nothing_on_the_server_names_the_team_afterwards(self, client, world):
        """A team's ID is made from its name."""
        entry_without_a_membership(TEAM_A, FORMER)
        assert "memberships/_index.json" in files_naming(world["root"], TEAM_A)
        act_as(COACH_A)

        assert client.post(f"/api/teams/{TEAM_A}/erase").status_code == 200

        assert files_naming(world["root"], TEAM_A) == []

    def test_the_count_of_memberships_is_of_those_that_were_stored(self, client, world):
        entry_without_a_membership(TEAM_A, FORMER)
        act_as(COACH_A)

        promised = client.get(f"/api/teams/{TEAM_A}/erase-preview").json()["willErase"]
        erased = client.post(f"/api/teams/{TEAM_A}/erase").json()["erased"]

        assert promised["memberships"] == erased["memberships"] == 2

    def test_the_entries_of_other_teams_stay_as_they_are(self, client, world):
        """Also one with no membership behind it: it is filed under another
        team, and this erase is not about that team."""
        entry_without_a_membership(TEAM_A, FORMER)
        elsewhere = entry_without_a_membership(TEAM_C, FORMER)
        before = membership_index(world["root"])
        act_as(COACH_A)

        assert client.post(f"/api/teams/{TEAM_A}/erase").status_code == 200

        after = membership_index(world["root"])
        assert after["byTeam"] == {
            team: entries for team, entries in before["byTeam"].items() if team != TEAM_A}
        assert after["byUser"] == {
            COACH_B["id"]: before["byUser"][COACH_B["id"]],
            VIEWER_A["id"]: [world["filed"][(TEAM_C, VIEWER_A["id"])]],
            FORMER["id"]: [elsewhere],
        }

    def test_a_preview_changes_nothing(self, client, world):
        entry_without_a_membership(TEAM_A, FORMER)
        before = tree(world["root"])
        act_as(COACH_A)

        assert client.get(f"/api/teams/{TEAM_A}/erase-preview").status_code == 200

        assert tree(world["root"]) == before

    def test_asking_again_drops_an_entry_filed_since(self, client, world):
        """Whoever had a team erased may ask again, and that finishes
        whatever is still there under the ID: an entry in the index too."""
        act_as(COACH_A)
        assert client.post(f"/api/teams/{TEAM_A}/erase").status_code == 200
        entry = entry_without_a_membership(TEAM_A, FORMER)

        again = client.post(f"/api/teams/{TEAM_A}/erase")

        assert again.status_code == 200
        assert not any(again.json()["erased"].values())
        index = membership_index(world["root"])
        assert TEAM_A not in index["byTeam"] and where_filed(index, entry) == []
        assert files_naming(world["root"], TEAM_A) == []

    def test_an_administrator_can_clear_an_id_that_has_nothing_else(self, client, world):
        entry = entry_without_a_membership(TEAM_D, FORMER)
        act_as(ADMIN)

        response = client.post(f"/api/teams/{TEAM_D}/erase")

        assert response.status_code == 200
        assert not any(response.json()["erased"].values())
        assert where_filed(membership_index(world["root"]), entry) == []
        assert files_naming(world["root"], TEAM_D) == []


# =============================================================================
# Deleting a team that has nothing but members
# =============================================================================

class TestDeletingATeam:
    def test_it_leaves_no_entry_for_the_team(self, client, world):
        act_as(COACH_B)

        response = client.delete(f"/api/teams/{TEAM_B}")

        assert response.status_code == 200
        index = membership_index(world["root"])
        assert TEAM_B not in index["byTeam"]
        assert index["byUser"][COACH_B["id"]] == [world["filed"][(TEAM_C, COACH_B["id"])]]

    def test_an_entry_with_no_membership_behind_it_goes_with_the_team(self, client, world):
        entry = entry_without_a_membership(TEAM_B, FORMER)
        act_as(COACH_B)

        response = client.delete(f"/api/teams/{TEAM_B}")

        assert response.status_code == 200
        index = membership_index(world["root"])
        assert TEAM_B not in index["byTeam"]
        assert where_filed(index, entry) == []
        assert files_naming(world["root"], TEAM_B) == []

    def test_a_team_made_again_under_the_id_starts_with_its_creator_alone(self, client, world):
        """A deleted team's ID can be used again."""
        entry_without_a_membership(TEAM_B, FORMER)
        act_as(COACH_B)
        assert client.delete(f"/api/teams/{TEAM_B}").status_code == 200

        act_as(NEWCOMER)
        made = client.post("/api/teams", json={"id": TEAM_B, "name": "Team B", **NEW_TEAM})

        assert made.status_code == 200 and made.json()["status"] == "created"
        index = membership_index(world["root"])
        assert len(index["byTeam"][TEAM_B]) == 1
        assert index["byUser"][NEWCOMER["id"]] == index["byTeam"][TEAM_B]
        members = client.get(f"/api/teams/{TEAM_B}/members").json()
        assert [m["userId"] for m in members["members"]] == [NEWCOMER["id"]]
        for user in (FORMER, COACH_B):
            act_as(user)
            assert client.get(f"/api/teams/{TEAM_B}").status_code == 403

    def test_a_team_that_is_not_deleted_keeps_what_is_filed_under_it(self, client, world):
        """A team with games is refused, and nothing changes."""
        entry_without_a_membership(TEAM_A, FORMER)
        before = tree(world["root"])
        act_as(COACH_A)

        assert client.delete(f"/api/teams/{TEAM_A}").status_code == 409

        assert tree(world["root"]) == before


# =============================================================================
# Taking a team out of the index
# =============================================================================

class TestTakingATeamOutOfTheMembershipIndex:
    def test_it_drops_what_has_no_membership_behind_it(self, world):
        from storage import membership_storage
        entry = entry_without_a_membership(TEAM_B, FORMER)
        before = membership_index(world["root"])

        dropped = membership_storage.remove_team_from_membership_index(TEAM_B)

        assert dropped == 1
        after = membership_index(world["root"])
        assert after["byTeam"] == {**before["byTeam"], TEAM_B: [world["filed"][(TEAM_B, COACH_B["id"])]]}
        assert after["byUser"] == {
            user: entries for user, entries in before["byUser"].items() if user != FORMER["id"]}
        assert where_filed(after, entry) == []

    def test_a_team_with_nothing_else_filed_has_no_key_left(self, world):
        from storage import membership_storage
        entry_without_a_membership(TEAM_D, FORMER)
        entry_without_a_membership(TEAM_D, NEWCOMER)

        assert membership_storage.remove_team_from_membership_index(TEAM_D) == 2

        index = membership_index(world["root"])
        assert TEAM_D not in index["byTeam"]
        assert FORMER["id"] not in index["byUser"] and NEWCOMER["id"] not in index["byUser"]

    def test_a_membership_that_is_stored_keeps_its_entry(self, world):
        """Deleting a membership is the caller's business. An entry dropped
        alone would hide one that exists."""
        from storage import membership_storage
        before = tree(world["root"])

        assert membership_storage.remove_team_from_membership_index(TEAM_A) == 0

        assert tree(world["root"]) == before
        assert membership_storage.get_user_team_role(COACH_A["id"], TEAM_A) == "coach"

    def test_with_nothing_to_drop_it_writes_nothing(self, world, monkeypatch):
        from storage import membership_storage

        def no_write(index):
            raise AssertionError("the index was written")

        monkeypatch.setattr(membership_storage._index, "save", no_write)

        assert membership_storage.remove_team_from_membership_index(TEAM_A) == 0
        assert membership_storage.remove_team_from_membership_index(TEAM_D) == 0

    def test_with_no_index_file_it_makes_none(self, isolated_data):
        from storage import membership_storage

        assert membership_storage.remove_team_from_membership_index(TEAM_A) == 0

        assert tree(isolated_data) == {}

    def test_doing_it_twice_is_doing_it_once(self, world):
        from storage import membership_storage
        entry_without_a_membership(TEAM_B, FORMER)
        assert membership_storage.remove_team_from_membership_index(TEAM_B) == 1
        once = tree(world["root"])

        assert membership_storage.remove_team_from_membership_index(TEAM_B) == 0

        assert tree(world["root"]) == once

    def test_an_entry_whose_membership_names_another_team_leaves_this_teams_list_only(self, world):
        """The membership is stored and is another team's: it stays under
        that team and under its user."""
        from storage import membership_storage
        index_file = world["root"] / "memberships" / "_index.json"
        another_teams = world["filed"][(TEAM_C, VIEWER_A["id"])]
        index = membership_index(world["root"])
        index["byTeam"][TEAM_B].append(another_teams)
        index_file.write_text(json.dumps(index))

        assert membership_storage.remove_team_from_membership_index(TEAM_B) == 1

        after = membership_index(world["root"])
        assert after["byTeam"][TEAM_B] == [world["filed"][(TEAM_B, COACH_B["id"])]]
        assert where_filed(after, another_teams) == [
            ("byTeam", TEAM_C), ("byUser", VIEWER_A["id"])]
        assert membership_storage.get_user_team_role(VIEWER_A["id"], TEAM_C) == "viewer"

    def test_a_membership_file_that_cannot_be_read_keeps_its_entry(self, world):
        from storage import membership_storage
        entry = entry_without_a_membership(TEAM_D, FORMER)
        (world["root"] / "memberships" / f"{entry}.json").write_text("{ not a membership")
        before = tree(world["root"])

        assert membership_storage.remove_team_from_membership_index(TEAM_D) == 0

        assert tree(world["root"]) == before

    def test_it_waits_for_whoever_is_writing_the_index(self, world):
        """One lock for every change to the index, so that this one cannot
        write back a copy another change has since replaced."""
        from storage import membership_storage
        entry = entry_without_a_membership(TEAM_D, FORMER)
        done = threading.Event()

        def run():
            membership_storage.remove_team_from_membership_index(TEAM_D)
            done.set()

        with membership_storage._index.lock():
            worker = threading.Thread(target=run, daemon=True)
            worker.start()
            assert not done.wait(0.3)
            assert where_filed(membership_index(world["root"]), entry) != []
        worker.join(5)

        assert done.is_set()
        assert where_filed(membership_index(world["root"]), entry) == []

# =============================================================================
# Deleting an account
# =============================================================================

def allow_the_sign_in_identity_to_be_deleted(monkeypatch):
    """Deleting an account starts at the sign-in service; no test calls it."""
    import account_deletion

    async def _deleted(user_id):
        return None

    monkeypatch.setattr(account_deletion, "delete_supabase_auth_user", _deleted)


class TestDeletingAnAccount:
    def test_it_leaves_no_entry_under_the_accounts_id(self, client, world, monkeypatch):
        from storage import membership_storage
        membership_storage.create_membership(TEAM_C, FORMER["id"], "viewer")
        entry = entry_without_a_membership(TEAM_A, FORMER)
        allow_the_sign_in_identity_to_be_deleted(monkeypatch)
        act_as(FORMER)

        response = client.request("DELETE", "/api/auth/me")

        assert response.status_code == 200, response.text
        assert response.json()["erased"]["memberships"] == 1
        index = membership_index(world["root"])
        assert FORMER["id"] not in index["byUser"]
        assert where_filed(index, entry) == []

    def test_nothing_on_the_server_names_the_account_afterwards(self, client, world, monkeypatch):
        entry_without_a_membership(TEAM_A, FORMER)
        entry_without_a_membership(TEAM_D, FORMER)
        allow_the_sign_in_identity_to_be_deleted(monkeypatch)
        act_as(FORMER)

        assert client.request("DELETE", "/api/auth/me").status_code == 200

        assert files_naming(world["root"], FORMER["id"]) == []

    def test_the_entries_of_other_accounts_stay_as_they_are(self, client, world, monkeypatch):
        """Also one with no membership behind it: it is filed under another
        account."""
        entry = entry_without_a_membership(TEAM_A, FORMER)
        someone_elses = entry_without_a_membership(TEAM_A, NEWCOMER)
        before = membership_index(world["root"])
        allow_the_sign_in_identity_to_be_deleted(monkeypatch)
        act_as(FORMER)

        assert client.request("DELETE", "/api/auth/me").status_code == 200

        after = membership_index(world["root"])
        assert after["byUser"] == {
            user: entries for user, entries in before["byUser"].items() if user != FORMER["id"]}
        assert after["byUser"][NEWCOMER["id"]] == [someone_elses]
        assert after["byTeam"] == {
            **before["byTeam"],
            TEAM_A: [e for e in before["byTeam"][TEAM_A] if e != entry],
        }

    def test_a_preview_changes_nothing(self, client, world):
        entry_without_a_membership(TEAM_A, FORMER)
        before = tree(world["root"])
        act_as(FORMER)

        assert client.get("/api/auth/me/delete-preview").status_code == 200

        assert tree(world["root"]) == before


class TestTakingAnAccountOutOfTheMembershipIndex:
    def test_it_drops_what_has_no_membership_behind_it(self, world):
        from storage import membership_storage
        stored = membership_storage.create_membership(TEAM_C, FORMER["id"], "viewer")["id"]
        entry = entry_without_a_membership(TEAM_A, FORMER)
        before = membership_index(world["root"])

        dropped = membership_storage.remove_user_from_membership_index(FORMER["id"])

        assert dropped == 1
        after = membership_index(world["root"])
        assert after["byUser"] == {**before["byUser"], FORMER["id"]: [stored]}
        assert after["byTeam"] == {
            **before["byTeam"],
            TEAM_A: [e for e in before["byTeam"][TEAM_A] if e != entry],
        }

    def test_an_account_with_nothing_else_filed_has_no_key_left(self, world):
        from storage import membership_storage
        entry_without_a_membership(TEAM_A, FORMER)
        entry_without_a_membership(TEAM_D, FORMER)

        assert membership_storage.remove_user_from_membership_index(FORMER["id"]) == 2

        index = membership_index(world["root"])
        assert FORMER["id"] not in index["byUser"]
        assert TEAM_D not in index["byTeam"]
        assert len(index["byTeam"][TEAM_A]) == 2

    def test_a_membership_that_is_stored_keeps_its_entry(self, world):
        from storage import membership_storage
        before = tree(world["root"])

        assert membership_storage.remove_user_from_membership_index(VIEWER_A["id"]) == 0

        assert tree(world["root"]) == before
        assert sorted(membership_storage.get_user_teams(VIEWER_A["id"])) == [TEAM_A, TEAM_C]

    def test_with_nothing_to_drop_it_writes_nothing(self, world, monkeypatch):
        from storage import membership_storage

        def no_write(index):
            raise AssertionError("the index was written")

        monkeypatch.setattr(membership_storage._index, "save", no_write)

        assert membership_storage.remove_user_from_membership_index(COACH_A["id"]) == 0
        assert membership_storage.remove_user_from_membership_index(NEWCOMER["id"]) == 0

    def test_with_no_index_file_it_makes_none(self, isolated_data):
        from storage import membership_storage

        assert membership_storage.remove_user_from_membership_index(COACH_A["id"]) == 0

        assert tree(isolated_data) == {}
