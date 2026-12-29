"""
The rules of document_checks.py, as the API applies them.

- A game sync with a wrong type where the server reads is a 400 and leaves
  the stored game as it was. A sync that is only long, or odd in a field the
  server can do without, is stored, cut or without that field.
- A stored version that does not have the shape of a game cannot be restored.
- A stored game in an odd shape (older data, a file edited by hand) does not
  take the list of games, the index or anyone else's game down with it.
- The list of games reads a game again only after it changed, and reads
  nothing for someone who is on no team.

Run: pytest breakside_server/test_input_checks.py
"""
import json

import pytest
from fastapi.testclient import TestClient

import config
from conftest import act_as

COACH_A = {"id": "inp-coach-a", "email": "coach-a@test", "role": "authenticated"}
COACH_B = {"id": "inp-coach-b", "email": "coach-b@test", "role": "authenticated"}
NOBODY = {"id": "inp-nobody", "email": "nobody@test", "role": "authenticated"}
ADMIN = {"id": "inp-admin", "email": "admin@test", "role": "authenticated"}

TEAM_A = "Team-A-aaaa"
TEAM_B = "Team-B-bbbb"
GAME_A1 = "2026-10-03_Team-A_vs_Team-F_1791000000001"
GAME_A2 = "2026-10-04_Team-A_vs_Team-G_1791000000002"
GAME_B1 = "2026-10-03_Team-B_vs_Team-H_1791000000003"
NEW_GAME = "2026-10-05_Team-A_vs_Team-I_1791000000009"


def game_body(team_id=TEAM_A, team_name="Team A", opponent="Team F", **changes):
    body = {
        "teamId": team_id, "team": team_name, "opponent": opponent,
        "scores": {"team": 2, "opponent": 1},
        "gameStartTimestamp": "2026-10-03T10:00:00Z",
        "rosterSnapshot": {"players": [
            {"id": "Alice-7f3a", "name": "Alice", "number": "7", "gender": "FMP"}]},
        "points": [{"players": ["Alice-7f3a"], "winner": "team", "possessions": [
            {"offensive": True, "events": [
                {"type": "Throw", "thrower": "Alice", "throwerId": "Alice-7f3a"}]}]}],
    }
    body.update(changes)
    return body


@pytest.fixture
def world(isolated_data):
    from storage import (
        event_storage, game_storage, index_storage, membership_storage,
        team_storage, user_storage,
    )

    team_storage.save_team({"name": "Team A", "playerIds": [], "lines": []}, TEAM_A)
    team_storage.save_team({"name": "Team B", "playerIds": [], "lines": []}, TEAM_B)
    membership_storage.create_membership(TEAM_A, COACH_A["id"], "coach")
    membership_storage.create_membership(TEAM_B, COACH_B["id"], "coach")
    user_storage.save_user({"id": ADMIN["id"], "email": ADMIN["email"], "isAdmin": True})

    event_a = event_storage.save_event({"name": "Fall Cup", "teamId": TEAM_A})
    event_b = event_storage.save_event({"name": "Spring Cup", "teamId": TEAM_B})

    game_storage.save_game_version(GAME_A1, {"id": GAME_A1, **game_body()})
    game_storage.save_game_version(GAME_A2, {"id": GAME_A2, **game_body(opponent="Team G")})
    game_storage.save_game_version(GAME_B1, {
        "id": GAME_B1, **game_body(TEAM_B, "Team B", "Team H")})
    index_storage.rebuild_index()
    return {"root": isolated_data, "event_a": event_a, "event_b": event_b}


@pytest.fixture
def client(world):
    from main import app
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


def stored(game_id):
    from storage import game_storage
    return game_storage.get_game_current(game_id)


def write_current(game_id, document):
    """Put ``document`` where a game's current state is kept, without asking
    the API: older data, or a file somebody edited."""
    from storage import game_storage
    folder = game_storage.GAMES_DIR / game_id
    folder.mkdir(parents=True, exist_ok=True)
    text = document if isinstance(document, str) else json.dumps(document)
    (folder / "current.json").write_text(text)


def nested(levels, leaf=1):
    value = leaf
    for _ in range(levels):
        value = [value]
    return value


# =============================================================================
# Game sync
# =============================================================================

class TestSyncRefusesWhatItCannotRead:
    @pytest.mark.parametrize("change", [
        {"team": 7}, {"opponent": {"name": "Team F"}},
        {"teamId": ["Team-A-aaaa"]}, {"teamId": {"a": 1}}, {"teamId": 7}, {"teamId": "../x"},
        {"points": None}, {"points": 5}, {"points": [5]}, {"points": "x"},
        {"points": [{"players": 5}]}, {"points": [{"players": [{"id": "Alice-7f3a"}]}]},
        {"points": [{"possessions": [7]}]}, {"points": [{"possessions": [{"events": [[]]}]}]},
        {"points": [{"possessions": [{"events": [{"throwerId": ["Alice-7f3a"]}]}]}]},
        {"rosterSnapshot": "x"}, {"rosterSnapshot": {"players": ["Alice"]}},
        {"rosterSnapshot": {"players": [{"id": {"a": 1}}]}},
        {"scores": [2, 1]}, {"pendingNextLine": "oLine"},
    ], ids=lambda value: None)
    @pytest.mark.parametrize("game_id", [GAME_A1, NEW_GAME], ids=["stored game", "new game"])
    def test_a_400_and_nothing_is_written(self, client, world, change, game_id):
        from storage import game_storage, index_storage
        act_as(COACH_A)
        before = stored(GAME_A1)
        index_before = index_storage.get_index()

        response = client.post(f"/api/games/{game_id}/sync", json=game_body(**change))

        assert response.status_code == 400, response.text
        assert stored(GAME_A1) == before
        assert not game_storage.game_exists(NEW_GAME)
        assert index_storage.get_index() == index_before

    def test_a_game_nested_too_deeply_is_a_400(self, client, world):
        act_as(COACH_A)
        too_deep = game_body(lastLineUsed=nested(config.MAX_JSON_DEPTH))
        response = client.post(f"/api/games/{NEW_GAME}/sync", json=too_deep)
        assert response.status_code == 400
        assert "nested too deeply" in response.json()["detail"]

        fine = game_body(lastLineUsed=nested(config.MAX_JSON_DEPTH - 1))
        assert client.post(f"/api/games/{NEW_GAME}/sync", json=fine).status_code == 200

    def test_the_reason_names_the_field_and_not_the_value(self, client, world):
        act_as(COACH_A)
        response = client.post(f"/api/games/{NEW_GAME}/sync",
                               json=game_body(opponent={"name": "Morgan Vale"}))
        assert response.json() == {"detail": "A game's opponent must be text"}

    def test_a_body_that_is_not_an_object_is_not_a_500(self, client, world):
        act_as(COACH_A)
        for body in ([game_body()], "game", 7, None):
            response = client.post(f"/api/games/{NEW_GAME}/sync", json=body)
            assert response.status_code in (400, 422), response.text


class TestSyncKeepsWhatIsOnlyLongOrOdd:
    def test_long_names_are_cut_and_the_game_is_stored(self, client, world, caplog):
        act_as(COACH_A)
        body = game_body(opponent="O" * 300, team="T" * 150)
        with caplog.at_level("WARNING"):
            response = client.post(f"/api/games/{NEW_GAME}/sync", json=body)

        assert response.status_code == 200, response.text
        game = stored(NEW_GAME)
        assert game["opponent"] == "O" * config.MAX_NAME_CHARS
        assert game["team"] == "T" * config.MAX_NAME_CHARS
        assert game["points"] == body["points"]
        notes = [r.getMessage() for r in caplog.records if "stored with repairs" in r.getMessage()]
        assert len(notes) == 1 and NEW_GAME in notes[0]
        assert "opponent cut from 300 to 100 characters" in notes[0]
        assert "OOOO" not in notes[0] and "TTTT" not in notes[0]

    def test_an_ordinary_sync_logs_no_repair(self, client, world, caplog):
        act_as(COACH_A)
        with caplog.at_level("WARNING"):
            assert client.post(f"/api/games/{NEW_GAME}/sync", json=game_body()).status_code == 200
        assert not [r for r in caplog.records if "repairs" in r.getMessage()]

    @pytest.mark.parametrize("event_id", [7, ["x"], {"id": "x"}, "not an id", "../Fall-Cup"])
    def test_an_event_id_that_is_not_an_id_is_left_out(self, client, world, event_id):
        act_as(COACH_A)
        response = client.post(f"/api/games/{NEW_GAME}/sync", json=game_body(eventId=event_id))
        assert response.status_code == 200, response.text
        assert "eventId" not in stored(NEW_GAME)
        assert "eventListed" not in response.json()

    def test_an_event_of_another_team_is_left_out(self, client, world):
        from storage import event_storage
        act_as(COACH_A)
        response = client.post(f"/api/games/{NEW_GAME}/sync",
                               json=game_body(eventId=world["event_b"]))
        assert response.status_code == 200, response.text
        assert "eventId" not in stored(NEW_GAME)
        assert response.json()["eventListed"] is False
        assert NEW_GAME not in event_storage.get_event(world["event_b"])["gameIds"]

    def test_an_event_of_its_own_team_stays(self, client, world):
        from storage import event_storage
        act_as(COACH_A)
        response = client.post(f"/api/games/{NEW_GAME}/sync",
                               json=game_body(eventId=world["event_a"]))
        assert response.status_code == 200, response.text
        assert stored(NEW_GAME)["eventId"] == world["event_a"]
        assert response.json()["eventListed"] is True
        assert NEW_GAME in event_storage.get_event(world["event_a"])["gameIds"]

    def test_an_event_that_is_not_stored_yet_stays(self, client, world):
        """An event made off line can reach the server after its games. The
        game keeps naming it; it is on no list until the event exists."""
        act_as(COACH_A)
        response = client.post(f"/api/games/{NEW_GAME}/sync",
                               json=game_body(eventId="Winter-Cup-9z9z"))
        assert response.status_code == 200, response.text
        assert stored(NEW_GAME)["eventId"] == "Winter-Cup-9z9z"

    def test_a_phase_that_is_not_text_is_left_out(self, client, world):
        act_as(COACH_A)
        response = client.post(f"/api/games/{NEW_GAME}/sync", json=game_body(phase=["Pool"]))
        assert response.status_code == 200
        assert "phase" not in stored(NEW_GAME)

    def test_inherited_keys_do_not_reach_the_stored_game(self, client, world):
        act_as(COACH_A)
        body = game_body()
        body["constructor"] = {"prototype": {"isAdmin": True}}
        body["points"][0]["possessions"][0]["events"][0]["__proto__"] = {"x": 1}
        assert client.post(f"/api/games/{NEW_GAME}/sync", json=body).status_code == 200
        text = json.dumps(stored(NEW_GAME))
        assert "constructor" not in text and "__proto__" not in text

    def test_values_the_server_does_not_read_are_stored_as_sent(self, client, world):
        act_as(COACH_A)
        body = game_body(lastLineUsed={"o": ["Alice-7f3a"], "meta": {"a": [1, 2, {"b": None}]}},
                         gameDurationMinutes="ninety", alternateGenderPulls=[True])
        assert client.post(f"/api/games/{NEW_GAME}/sync", json=body).status_code == 200
        game = stored(NEW_GAME)
        for key in ("lastLineUsed", "gameDurationMinutes", "alternateGenderPulls"):
            assert game[key] == body[key]

    @pytest.mark.parametrize("team_id", [None, ""])
    def test_a_stored_game_keeps_its_team_when_a_sync_names_none(self, client, world, team_id):
        act_as(COACH_A)
        response = client.post(f"/api/games/{GAME_A1}/sync", json=game_body(teamId=team_id))
        assert response.status_code == 200, response.text
        assert stored(GAME_A1)["teamId"] == TEAM_A


class TestWhatIsWrittenIsCompact:
    def test_a_synced_game_is_one_line(self, client, world):
        from storage import game_storage
        act_as(COACH_A)
        assert client.post(f"/api/games/{NEW_GAME}/sync", json=game_body()).status_code == 200
        folder = game_storage.GAMES_DIR / NEW_GAME
        files = [folder / "current.json", *sorted((folder / "versions").glob("*.json"))]
        assert len(files) >= 2
        for path in files:
            text = path.read_text()
            assert "\n" not in text and '": ' not in text and '", "' not in text
            assert json.loads(text)["opponent"] == "Team F"

    def test_nesting_inside_the_limit_costs_no_more_than_its_brackets(self, client, world):
        from storage import game_storage
        act_as(COACH_A)
        flat = game_body(lastLineUsed=[1] * 500)
        deep = game_body(lastLineUsed=nested(config.MAX_JSON_DEPTH - 2, [1] * 500))
        sizes = []
        for body in (flat, deep):
            assert client.post(f"/api/games/{NEW_GAME}/sync", json=body).status_code == 200
            sizes.append((game_storage.GAMES_DIR / NEW_GAME / "current.json").stat().st_size)
        assert sizes[1] - sizes[0] == 2 * (config.MAX_JSON_DEPTH - 2)


# =============================================================================
# Restoring a version
# =============================================================================

class TestRestore:
    def _versions(self, client):
        return client.get(f"/api/games/{GAME_A1}/versions").json()["versions"]

    def test_a_version_in_the_shape_of_a_game_is_restored(self, client, world):
        act_as(COACH_A)
        assert client.post(f"/api/games/{GAME_A1}/sync",
                           json=game_body(opponent="Team I")).status_code == 200
        first = sorted(self._versions(client))[0]
        response = client.post(f"/api/games/{GAME_A1}/restore/{first}")
        assert response.status_code == 200, response.text
        assert stored(GAME_A1)["opponent"] == "Team F"

    @pytest.mark.parametrize("change", [{"points": None}, {"points": [5]}, {"rosterSnapshot": "x"}],
                             ids=lambda value: None)
    def test_a_version_that_is_not_cannot_be_restored(self, client, world, change):
        from storage import game_storage
        act_as(COACH_A)
        versions = game_storage.GAMES_DIR / GAME_A1 / "versions"
        odd = versions / "2020-01-01T00-00-00.json"
        odd.write_text(json.dumps({"id": GAME_A1, **game_body(**change)}))
        before = stored(GAME_A1)

        response = client.post(f"/api/games/{GAME_A1}/restore/2020-01-01T00-00-00")

        assert response.status_code == 400, response.text
        assert stored(GAME_A1) == before


# =============================================================================
# The list of games
# =============================================================================

ODD_CURRENT_FILES = {
    "points is null": {"teamId": TEAM_A, "team": "Team A", "opponent": "Team I", "points": None},
    "points is a number": {"teamId": TEAM_A, "team": "Team A", "opponent": "Team I", "points": 5},
    "scores is text": {"teamId": TEAM_A, "team": "Team A", "opponent": "Team I", "scores": "2-1"},
    "names are objects": {"teamId": TEAM_A, "team": {"a": 1}, "opponent": ["x"], "points": []},
    "no fields at all": {"teamId": TEAM_A},
    "a list": [1, 2, 3],
    "a number": 7,
    "null": None,
    "not JSON": "{\"teamId\": \"Team-A-aaaa\", \"points\": [",
    "an empty file": "",
}


class TestTheListOfGames:
    def _listed(self, client):
        response = client.get("/api/games")
        assert response.status_code == 200, response.text
        return {g["game_id"]: g for g in response.json()["games"]}

    @pytest.mark.parametrize("name", sorted(ODD_CURRENT_FILES))
    def test_one_odd_file_does_not_break_the_list(self, client, world, name):
        write_current(NEW_GAME, ODD_CURRENT_FILES[name])

        act_as(COACH_A)
        listed = self._listed(client)
        assert {GAME_A1, GAME_A2} <= set(listed)
        assert GAME_B1 not in listed
        if NEW_GAME in listed:
            line = listed[NEW_GAME]
            assert isinstance(line["points_count"], int)
            assert line["scores"] == {"team": 0, "opponent": 0}
            assert isinstance(line["team"], str) and isinstance(line["opponent"], str)

        act_as(COACH_B)
        assert set(self._listed(client)) == {GAME_B1}
        act_as(ADMIN)
        assert {GAME_A1, GAME_A2, GAME_B1} <= set(self._listed(client))

    @pytest.mark.parametrize("name", sorted(ODD_CURRENT_FILES))
    def test_an_odd_file_does_not_break_the_previews_or_the_active_game(self, client, world, name):
        write_current(NEW_GAME, ODD_CURRENT_FILES[name])
        for coach, team in ((COACH_A, TEAM_A), (COACH_B, TEAM_B)):
            act_as(coach)
            assert client.get("/api/auth/me/delete-preview").status_code == 200
            assert client.get(f"/api/teams/{team}/erase-preview").status_code == 200
            assert client.get(f"/api/teams/{team}/active-game").status_code in (200, 404)
            assert client.get(f"/api/teams/{team}/games").status_code == 200

    def test_the_active_game_is_the_one_in_play(self, client, world):
        from datetime import datetime, timedelta
        act_as(COACH_A)
        assert client.get(f"/api/teams/{TEAM_A}/active-game").status_code == 404   # started long ago

        started = (datetime.now() - timedelta(minutes=20)).isoformat()
        body = game_body(opponent="Team I", gameStartTimestamp=started)
        assert client.post(f"/api/games/{NEW_GAME}/sync", json=body).status_code == 200
        active = client.get(f"/api/teams/{TEAM_A}/active-game")
        assert active.status_code == 200, active.text
        assert active.json()["game_id"] == NEW_GAME
        assert active.json()["scores"] == {"team": 2, "opponent": 1}
        assert active.json()["points_count"] == 1

        ended = dict(body, gameEndTimestamp=datetime.now().isoformat())
        assert client.post(f"/api/games/{NEW_GAME}/sync", json=ended).status_code == 200
        assert client.get(f"/api/teams/{TEAM_A}/active-game").status_code == 404

    def test_a_line_has_the_fields_the_app_reads(self, client, world):
        act_as(COACH_A)
        line = self._listed(client)[GAME_A1]
        assert line["team"] == "Team A" and line["opponent"] == "Team F"
        assert line["teamId"] == TEAM_A
        assert line["scores"] == {"team": 2, "opponent": 1}
        assert line["points_count"] == 1
        assert line["game_start_timestamp"] == "2026-10-03T10:00:00Z"
        assert line["game_end_timestamp"] is None
        assert {"eventId", "phase", "scrimmageId", "scrimmageSquad", "scrimmageName",
                "lastActivity", "activeCoaches"} <= set(line)

    def test_scores_that_are_not_whole_numbers_read_as_zero(self, client, world):
        write_current(NEW_GAME, {"teamId": TEAM_A, "team": "Team A", "opponent": "Team I",
                                 "scores": {"team": "<b>9</b>", "opponent": 2.5}, "points": []})
        act_as(COACH_A)
        assert self._listed(client)[NEW_GAME]["scores"] == {"team": 0, "opponent": 0}

    def test_someone_on_no_team_gets_an_empty_list_and_nothing_is_read(self, client, world, monkeypatch):
        from routers import games as games_router

        def must_not_run(*args, **kwargs):
            raise AssertionError("the stored games were read")

        monkeypatch.setattr(games_router, "list_all_games", must_not_run)
        act_as(NOBODY)
        assert client.get("/api/games").json() == {"games": [], "count": 0}
        act_as(None)
        assert client.get("/api/games").json() == {"games": [], "count": 0}

    def test_a_game_is_read_again_only_after_it_changed(self, client, world, monkeypatch):
        from storage import game_storage
        act_as(COACH_A)
        assert self._listed(client)[GAME_A1]["points_count"] == 1

        opened = []
        real_summarize = game_storage._summarize_game

        def counting(game_id, document):
            opened.append(game_id)
            return real_summarize(game_id, document)

        monkeypatch.setattr(game_storage, "_summarize_game", counting)
        for _ in range(3):
            self._listed(client)
        assert opened == []

        body = game_body()
        body["points"] = body["points"] * 2
        assert client.post(f"/api/games/{GAME_A1}/sync", json=body).status_code == 200
        assert self._listed(client)[GAME_A1]["points_count"] == 2
        assert opened == [GAME_A1]

    def test_what_a_caller_adds_to_a_line_does_not_stay_in_it(self, client, world):
        from storage import game_storage
        first = game_storage.list_all_games()
        first[0]["scores"]["team"] = 99
        first[0]["added"] = True
        again = {g["game_id"]: g for g in game_storage.list_all_games()}[first[0]["game_id"]]
        assert again["scores"]["team"] == 2 and "added" not in again

    def test_a_deleted_game_leaves_the_list(self, client, world):
        act_as(COACH_A)
        assert GAME_A2 in self._listed(client)
        assert client.delete(f"/api/games/{GAME_A2}").status_code == 200
        assert GAME_A2 not in self._listed(client)

    def test_only_the_wanted_teams_games(self, world):
        from storage import game_storage
        assert {g["game_id"] for g in game_storage.list_all_games([TEAM_B])} == {GAME_B1}
        assert game_storage.list_all_games([]) == []
        assert len(game_storage.list_all_games()) == 3


# =============================================================================
# The index
# =============================================================================

class TestTheIndex:
    @pytest.mark.parametrize("name", sorted(ODD_CURRENT_FILES))
    def test_a_rebuild_passes_over_an_odd_file(self, world, name):
        from storage import index_storage
        write_current(NEW_GAME, ODD_CURRENT_FILES[name])
        index = index_storage.rebuild_index()
        assert set(index["teamGames"][TEAM_A]) >= {GAME_A1, GAME_A2}
        assert index["teamGames"][TEAM_B] == [GAME_B1]
        assert sorted(index["playerGames"]["Alice-7f3a"]) == sorted([GAME_A1, GAME_A2, GAME_B1])

    @pytest.mark.parametrize("document", [
        {"teamId": TEAM_A, "points": 5},
        {"teamId": TEAM_A, "points": [5, None, "x", []]},
        {"teamId": TEAM_A, "points": [{"players": 5, "possessions": "x"}]},
        {"teamId": TEAM_A, "points": [{"possessions": [5, {"events": 5}, {"events": [5, None]}]}]},
        {"teamId": TEAM_A, "rosterSnapshot": "x"},
        {"teamId": TEAM_A, "rosterSnapshot": {"players": "x"}},
        {"teamId": TEAM_A, "rosterSnapshot": {"players": ["Alice-7f3a", 5, None, {"id": ["x"]}, {"id": {"a": 1}}]}},
        {"teamId": ["Team-A-aaaa"]}, {"teamId": {"a": 1}}, [], None, 7,
    ], ids=lambda value: None)
    def test_an_odd_game_is_indexed_as_far_as_it_can_be(self, world, document):
        from storage import index_storage
        before = index_storage.get_index()["playerGames"]
        index_storage.update_index_for_game(NEW_GAME, document)
        index = index_storage.get_index()
        assert index["gameRoster"][NEW_GAME] == []
        assert index["playerGames"] == before

    def test_only_what_could_be_an_id_is_indexed(self, world):
        from storage import index_storage
        game = {"teamId": TEAM_A, "rosterSnapshot": {"players": [
            {"id": "Alice-7f3a"}, {"id": "../etc"}, {"id": "a" * (config.MAX_ID_CHARS + 1)},
            {"id": "__proto__"}, {"id": "_index"}, {"id": ""}, {"id": 7}]},
            "points": [{"players": ["Bob-11aa", "Mary Jane-Smith", "Bob", "constructor"],
                        "possessions": [{"events": [
                            {"throwerId": "Charlie-3c3c", "receiverId": "x y", "defenderId": ["d"],
                             "pullerId": "toString"}]}]}]}
        index_storage.update_index_for_game(NEW_GAME, game)
        assert sorted(index_storage.get_index()["gameRoster"][NEW_GAME]) == [
            "Alice-7f3a", "Bob-11aa", "Charlie-3c3c"]

    def test_a_game_puts_a_limited_number_of_ids_into_the_index(self, world, monkeypatch):
        from storage import index_storage
        monkeypatch.setattr(config, "MAX_GAME_PLAYER_IDS", 5)
        game = {"teamId": TEAM_A,
                "rosterSnapshot": {"players": [{"id": f"Roster-{n:04d}"} for n in range(4)]},
                "points": [{"players": [f"Lineup-{n:04d}" for n in range(50)]}]}
        index_storage.update_index_for_game(NEW_GAME, game)
        kept = index_storage.get_index()["gameRoster"][NEW_GAME]
        assert sorted(kept) == ["Lineup-0000", "Roster-0000", "Roster-0001", "Roster-0002", "Roster-0003"]

    @pytest.mark.parametrize("content", ["[]", "7", "null", "{\"playerGames\": []}", "{", ""])
    def test_a_file_that_is_not_an_index_is_rebuilt(self, world, content):
        from storage import index_storage
        index_storage.INDEX_FILE.write_text(content)
        index = index_storage.get_index()
        assert index["teamGames"][TEAM_B] == [GAME_B1]
        assert json.loads(index_storage.INDEX_FILE.read_text())["lastRebuilt"]

    def test_the_index_file_is_compact(self, world):
        from storage import index_storage
        index_storage.rebuild_index()
        assert "\n" not in index_storage.INDEX_FILE.read_text()
