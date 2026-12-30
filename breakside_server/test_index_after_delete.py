"""
The index files after something is deleted.

Beside what it stores, the server keeps look-up files, among them the index
of games, teams and players (``index.json``). It is a cache of what the
stored files say, and a row must not outlive the thing it points to:

- deleting a game takes it out of the index, whoever deletes it, so that the
  lists made from the index (a team's games, a player's games) stop naming
  it and its roster is no longer on the server;
- those two lists name only games that are stored, whatever the index says.

``test_membership_index_after_delete.py`` is the same for the index of
memberships.

Run: pytest breakside_server/test_index_after_delete.py
"""
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import act_as

COACH_A = {"id": "index-coach-a", "email": "coach-a@test", "role": "authenticated"}
VIEWER_A = {"id": "index-viewer-a", "email": "viewer-a@test", "role": "authenticated"}
COACH_B = {"id": "index-coach-b", "email": "coach-b@test", "role": "authenticated"}
NEWCOMER = {"id": "index-newcomer", "email": "newcomer@test", "role": "authenticated"}
ADMIN = {"id": "index-admin", "email": "admin@test", "role": "authenticated"}

TEAM_A = "Team-A-aaaa"
TEAM_B = "Team-B-bbbb"

ALICE = "Alice-7f3a"
BOB = "Bob-1a2b"
CHARLIE = "Charlie-3c3c"
DANA = "Dana-4d4d"

# Team A's two games and Team B's one. Bob plays in the first only; Charlie
# is on both rosters and plays in all three.
GAME_A1 = "2026-10-03_Team-A_vs_Team-F_1791000000001"
GAME_A2 = "2026-10-04_Team-A_vs_Team-G_1791000000002"
GAME_B1 = "2026-10-05_Team-B_vs_Team-H_1791000000003"

GAME_BUCKETS = ("teamGames", "gameRoster", "playerGames")


def tree(root):
    """Every file's bytes, to prove that something changed nothing."""
    return {str(p.relative_to(root)): p.read_bytes()
            for p in sorted(Path(root).rglob("*")) if p.is_file()}


def files_naming(root, text):
    """The files under ``root`` whose bytes contain ``text``."""
    needle = text.encode("utf-8")
    return sorted(str(p.relative_to(root)) for p in Path(root).rglob("*")
                  if p.is_file() and needle in p.read_bytes())


def game_document(game_id, team_id, team, opponent, player_ids):
    return {
        "id": game_id, "teamId": team_id, "team": team, "opponent": opponent,
        "scores": {"team": 1, "opponent": 0},
        "gameStartTimestamp": "2026-10-03T10:00:00",
        "rosterSnapshot": {"capturedAt": "2026-10-03T09:59:00", "players": [
            {"id": player_id, "name": player_id.split("-")[0]} for player_id in player_ids]},
        "points": [{
            "players": list(player_ids), "winner": "team",
            "possessions": [{"offensive": True, "events": [
                {"type": "Throw", "throwerId": player_ids[0], "receiverId": player_ids[-1]},
            ]}],
        }],
    }


def stored_index(root):
    return json.loads((Path(root) / "index.json").read_text())


def comparable(index):
    """The index without its date and without the order of its lists."""
    return {bucket: {key: sorted(values) for key, values in index.get(bucket, {}).items()}
            for bucket in GAME_BUCKETS + ("playerTeams",)}


def rows_naming(index, game_id):
    """Where the game index still names ``game_id``: ``(bucket, key)`` pairs."""
    found = [("gameRoster", game_id)] if game_id in index.get("gameRoster", {}) else []
    for bucket in ("teamGames", "playerGames"):
        found += [(bucket, key) for key, games in index.get(bucket, {}).items()
                  if game_id in games]
    return found


@pytest.fixture
def world(isolated_data):
    """Team A (Alice, Bob, Charlie) with two games and Team B (Charlie, Dana)
    with one; a coach and a viewer of Team A, a coach of Team B, somebody who
    is on no team, and an administrator."""
    from storage import (
        game_storage, index_storage, membership_storage, player_storage,
        team_storage, user_storage,
    )

    for player_id in (ALICE, BOB, CHARLIE, DANA):
        player_storage.save_player({"name": player_id.split("-")[0]}, player_id)
    team_storage.save_team({"name": "Team A", "playerIds": [ALICE, BOB, CHARLIE], "lines": []}, TEAM_A)
    team_storage.save_team({"name": "Team B", "playerIds": [CHARLIE, DANA], "lines": []}, TEAM_B)

    membership_storage.create_membership(TEAM_A, COACH_A["id"], "coach")
    membership_storage.create_membership(TEAM_A, VIEWER_A["id"], "viewer")
    membership_storage.create_membership(TEAM_B, COACH_B["id"], "coach")
    user_storage.save_user({"id": ADMIN["id"], "email": ADMIN["email"], "isAdmin": True})

    index_storage.rebuild_index()
    game_storage.save_game_version(
        GAME_A1, game_document(GAME_A1, TEAM_A, "Team A", "Team F", [ALICE, BOB, CHARLIE]))
    game_storage.save_game_version(
        GAME_A2, game_document(GAME_A2, TEAM_A, "Team A", "Team G", [ALICE, CHARLIE]))
    game_storage.save_game_version(
        GAME_B1, game_document(GAME_B1, TEAM_B, "Team B", "Team H", [CHARLIE, DANA]))
    return {"root": isolated_data}


@pytest.fixture
def client(world):
    from main import app
    yield TestClient(app)
    app.dependency_overrides.clear()


# =============================================================================
# Deleting a game
# =============================================================================

class TestDeletingAGame:
    def test_the_world_indexes_all_three_games(self, world):
        """What the tests below start from: each game on its team's list,
        with its roster, and on the list of each of its players."""
        index = stored_index(world["root"])
        assert comparable(index)["teamGames"] == {
            TEAM_A: [GAME_A1, GAME_A2], TEAM_B: [GAME_B1]}
        assert sorted(index["gameRoster"][GAME_A1]) == [ALICE, BOB, CHARLIE]
        assert comparable(index)["playerGames"] == {
            ALICE: [GAME_A1, GAME_A2], BOB: [GAME_A1],
            CHARLIE: [GAME_A1, GAME_A2, GAME_B1], DANA: [GAME_B1]}

    def test_it_leaves_every_list_of_the_index(self, client, world):
        act_as(COACH_A)

        response = client.delete(f"/api/games/{GAME_A1}")

        assert response.status_code == 200
        assert not (world["root"] / "games" / GAME_A1).exists()
        assert rows_naming(stored_index(world["root"]), GAME_A1) == []

    def test_the_index_is_then_what_a_rebuild_would_write(self, client, world):
        from storage import index_storage
        act_as(COACH_A)
        assert client.delete(f"/api/games/{GAME_A1}").status_code == 200

        stored = comparable(stored_index(world["root"]))

        assert stored == comparable(index_storage.rebuild_index())

    def test_nothing_on_the_server_names_the_game_afterwards(self, client, world):
        """The game's ID is made of its date and the two teams' names, and
        its row in the index is the list of who played."""
        act_as(COACH_A)
        assert files_naming(world["root"], GAME_A1)

        assert client.delete(f"/api/games/{GAME_A1}").status_code == 200

        assert files_naming(world["root"], GAME_A1) == []

    def test_the_teams_list_of_games_no_longer_names_it(self, client, world):
        act_as(COACH_A)
        assert client.get(f"/api/teams/{TEAM_A}/games").json()["game_ids"] == [GAME_A1, GAME_A2]

        assert client.delete(f"/api/games/{GAME_A1}").status_code == 200

        for user in (COACH_A, VIEWER_A, ADMIN):
            act_as(user)
            listed = client.get(f"/api/teams/{TEAM_A}/games").json()
            assert listed["game_ids"] == [GAME_A2] and listed["count"] == 1

    def test_a_players_list_of_games_no_longer_names_it(self, client, world):
        act_as(COACH_A)
        assert client.delete(f"/api/games/{GAME_A1}").status_code == 200

        assert client.get(f"/api/players/{ALICE}/games").json()["game_ids"] == [GAME_A2]
        bob = client.get(f"/api/players/{BOB}/games").json()
        assert bob["game_ids"] == [] and bob["count"] == 0

    def test_a_player_who_was_in_no_other_game_has_no_row_left(self, client, world):
        act_as(COACH_A)
        assert client.delete(f"/api/games/{GAME_A1}").status_code == 200

        index = stored_index(world["root"])
        assert BOB not in index["playerGames"]
        # Bob is still on Team A's roster: that is not the game's business.
        assert index["playerTeams"][BOB] == [TEAM_A]

    def test_a_team_whose_last_game_goes_has_no_row_left(self, client, world):
        act_as(COACH_B)
        assert client.delete(f"/api/games/{GAME_B1}").status_code == 200

        index = stored_index(world["root"])
        assert TEAM_B not in index["teamGames"]
        assert DANA not in index["playerGames"]
        assert client.get(f"/api/teams/{TEAM_B}/games").json() == {
            "team_id": TEAM_B, "game_ids": [], "count": 0}

    def test_the_other_games_keep_their_rows(self, client, world):
        before = comparable(stored_index(world["root"]))
        act_as(COACH_A)
        assert client.delete(f"/api/games/{GAME_A1}").status_code == 200

        after = comparable(stored_index(world["root"]))
        assert after["gameRoster"] == {
            game: roster for game, roster in before["gameRoster"].items() if game != GAME_A1}
        assert after["teamGames"] == {TEAM_A: [GAME_A2], TEAM_B: [GAME_B1]}
        assert after["playerGames"] == {
            ALICE: [GAME_A2], CHARLIE: [GAME_A2, GAME_B1], DANA: [GAME_B1]}
        assert after["playerTeams"] == before["playerTeams"]

    def test_the_index_status_counts_the_games_that_are_stored(self, client, world):
        act_as(ADMIN)
        assert client.get("/api/index/status").json()["gameCount"] == 3

        act_as(COACH_A)
        assert client.delete(f"/api/games/{GAME_A1}").status_code == 200

        act_as(ADMIN)
        assert client.get("/api/index/status").json()["gameCount"] == 2

    @pytest.mark.parametrize("user", [COACH_A, VIEWER_A], ids=["coach", "viewer"])
    def test_the_index_status_is_for_an_administrator(self, client, world, user):
        """How many teams, players and games the server holds is not for
        everyone who is signed in."""
        act_as(user)
        response = client.get("/api/index/status")
        assert response.status_code == 403
        assert "gameCount" not in response.json()

    def test_a_game_synced_again_under_the_same_id_is_indexed_again(self, client, world):
        """A device that still holds a deleted game stores it anew with its
        next sync; the index then lists it as any new game."""
        act_as(COACH_A)
        assert client.delete(f"/api/games/{GAME_A1}").status_code == 200

        again = client.post(f"/api/games/{GAME_A1}/sync", json=game_document(
            GAME_A1, TEAM_A, "Team A", "Team F", [ALICE, CHARLIE]))

        assert again.status_code == 200
        index = comparable(stored_index(world["root"]))
        assert index["teamGames"][TEAM_A] == [GAME_A1, GAME_A2]
        assert index["gameRoster"][GAME_A1] == [ALICE, CHARLIE]
        assert BOB not in index["playerGames"]

    def test_someone_who_may_not_delete_it_changes_nothing(self, client, world):
        before = tree(world["root"])
        for user in (VIEWER_A, COACH_B, NEWCOMER):
            act_as(user)
            assert client.delete(f"/api/games/{GAME_A1}").status_code == 403
        assert tree(world["root"]) == before


# =============================================================================
# The storage functions under the delete
# =============================================================================

class TestTakingAGameOutOfTheIndex:
    def test_deleting_through_storage_does_it_too(self, world):
        """Whoever deletes a game deletes it through ``delete_game``: the
        route, and a team erase for each of the team's games."""
        from storage import game_storage

        assert game_storage.delete_game(GAME_A1) is True

        assert rows_naming(stored_index(world["root"]), GAME_A1) == []

    def test_a_game_that_is_not_stored_is_not_deleted_and_nothing_is_written(self, world):
        from storage import game_storage
        before = tree(world["root"])

        assert game_storage.delete_game("2026-10-09_Team-A_vs_Team-I_1791000000009") is False

        assert tree(world["root"]) == before

    def test_rows_with_no_folder_go_when_that_game_is_deleted(self, world):
        """A game that has rows and no folder (a folder removed by hand, say)
        is not there to delete, and deleting it still takes the rows out."""
        import shutil
        from storage import game_storage
        shutil.rmtree(world["root"] / "games" / GAME_A1)
        assert rows_naming(stored_index(world["root"]), GAME_A1)

        assert game_storage.delete_game(GAME_A1) is False

        assert rows_naming(stored_index(world["root"]), GAME_A1) == []

    def test_removing_is_idempotent_and_says_whether_it_changed_anything(self, world):
        from storage import index_storage

        assert index_storage.remove_game_from_index(GAME_A1) is True
        once = tree(world["root"])
        assert index_storage.remove_game_from_index(GAME_A1) is False

        assert tree(world["root"]) == once

    def test_with_no_index_yet_there_is_nothing_to_take_out_and_none_is_written(self, world):
        from storage import index_storage
        (world["root"] / "index.json").unlink()

        assert index_storage.remove_game_from_index(GAME_A1) is False

        assert not (world["root"] / "index.json").exists()

    def test_a_delete_that_fails_partway_keeps_the_rows_of_a_game_still_stored(
            self, world, monkeypatch):
        """The index follows the files: a game whose current file is still
        there is still a game, and still listed."""
        from storage import game_storage

        def refuse(path, *args, **kwargs):
            raise PermissionError("a folder the server may not remove")
        monkeypatch.setattr(game_storage.shutil, "rmtree", refuse)
        before = comparable(stored_index(world["root"]))

        with pytest.raises(PermissionError):
            game_storage.delete_game(GAME_A1)

        assert (world["root"] / "games" / GAME_A1 / "current.json").exists()
        assert comparable(stored_index(world["root"])) == before

    def test_a_delete_that_fails_after_the_current_file_went_takes_the_rows_out(
            self, world, monkeypatch):
        """...and one whose current file is gone is no game any more, though
        part of its folder is left: every route answers 404 for it, and a
        rebuild would not list it."""
        from storage import game_storage

        def remove_part_of_it(path, *args, **kwargs):
            (Path(path) / "current.json").unlink()
            raise PermissionError("a folder the server may not remove")
        monkeypatch.setattr(game_storage.shutil, "rmtree", remove_part_of_it)

        with pytest.raises(PermissionError):
            game_storage.delete_game(GAME_A1)

        assert not game_storage.game_exists(GAME_A1)
        assert rows_naming(stored_index(world["root"]), GAME_A1) == []

    def test_a_sync_under_way_finishes_before_the_delete_begins(self, world):
        """A delete waits for a save of a game that is under way, so the
        rows that save writes are taken out with the game and not left
        behind by a delete that ran in the middle of it."""
        import threading
        from storage import game_storage

        gate = game_storage._SAVE_LOCK
        finished = threading.Event()

        def delete():
            game_storage.delete_game(GAME_A1)
            finished.set()

        with gate:
            worker = threading.Thread(target=delete)
            worker.start()
            # The save lock is held here, as a save holds it.
            assert not finished.wait(0.2)
            assert (world["root"] / "games" / GAME_A1 / "current.json").exists()
        worker.join(5)

        assert finished.is_set()
        assert rows_naming(stored_index(world["root"]), GAME_A1) == []


# =============================================================================
# The two lists made from the index
# =============================================================================

class TestListsMadeFromTheIndex:
    """The index is a cache, and a row can be in it for a game that is not
    stored: a folder removed by hand, an older copy of the index put back, a
    server stopped in the middle of a delete. The lists do not pass such a
    row on."""

    @pytest.fixture
    def stale(self, world):
        """Game A1's folder gone and its rows still in the index."""
        import shutil
        shutil.rmtree(world["root"] / "games" / GAME_A1)
        assert len(rows_naming(stored_index(world["root"]), GAME_A1)) == 5
        return world

    @pytest.mark.parametrize("user", [COACH_A, VIEWER_A, ADMIN],
                             ids=["coach", "viewer", "administrator"])
    def test_a_teams_list_names_only_games_that_are_stored(self, client, stale, user):
        act_as(user)

        listed = client.get(f"/api/teams/{TEAM_A}/games").json()

        assert listed == {"team_id": TEAM_A, "game_ids": [GAME_A2], "count": 1}

    @pytest.mark.parametrize("user", [COACH_A, VIEWER_A, ADMIN],
                             ids=["coach", "viewer", "administrator"])
    def test_a_players_list_names_only_games_that_are_stored(self, client, stale, user):
        act_as(user)

        assert client.get(f"/api/players/{ALICE}/games").json() == {
            "player_id": ALICE, "game_ids": [GAME_A2], "count": 1}
        assert client.get(f"/api/players/{BOB}/games").json() == {
            "player_id": BOB, "game_ids": [], "count": 0}

    def test_the_game_itself_is_gone_for_everyone(self, client, stale):
        for user in (COACH_A, VIEWER_A, ADMIN):
            act_as(user)
            assert client.get(f"/api/games/{GAME_A1}").status_code == 404
            assert client.get(f"/api/games/{GAME_A1}/versions").status_code == 404
            assert client.delete(f"/api/games/{GAME_A1}").status_code == 404

    def test_the_active_game_of_a_team_is_never_one_that_is_not_stored(self, client, stale):
        act_as(COACH_A)
        response = client.get(f"/api/teams/{TEAM_A}/active-game")
        assert response.status_code == 404 or response.json()["game_id"] != GAME_A1

    def test_reading_a_list_changes_nothing(self, client, stale):
        before = tree(stale["root"])
        act_as(COACH_A)
        client.get(f"/api/teams/{TEAM_A}/games")
        client.get(f"/api/players/{ALICE}/games")
        assert tree(stale["root"]) == before
