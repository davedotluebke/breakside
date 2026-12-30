"""
The rules of document_checks.py, as the API applies them.

- A game sync with a wrong type where the server reads is a 400 and leaves
  the stored game as it was. A sync that is only long, or odd in a field the
  server can do without, is stored, cut or without that field.
- A stored version that does not have the shape of a game cannot be restored.
- The routes that change one part of a stored game give that part the form a
  sync gives it.
- A value JSON cannot carry (a number that is not finite, half of a character
  pair) is replaced on the way in, and an answer is written even when a
  stored document holds one.
- A stored game in an odd shape (older data, a file edited by hand) does not
  take the list of games, the index or anyone else's game down with it.
- The list of games reads a game again only after it changed, and reads
  nothing for someone who is on no team.

Run: pytest breakside_server/test_input_checks.py
"""
import json
import os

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


def sent_by_hand(body):
    """A request body with what the test client's own writer refuses: half of
    a character pair, escaped as a browser escapes it, and ``NaN`` and
    ``Infinity``."""
    return {"content": json.dumps(body).encode("ascii"),
            "headers": {"Content-Type": "application/json"}}


def strictly(response):
    """The body of an answer, read the way a browser reads it: ``NaN`` and
    ``Infinity`` are not JSON."""
    def not_json(literal):
        raise AssertionError(f"{literal} in an answer")
    return json.loads(response.content, parse_constant=not_json)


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

    def test_an_event_that_names_no_team_is_nobodys_and_its_game_stays_in_it(self, client, world):
        """Older data: an event stored without a team, with a game on its
        list. A sync of that game takes it out of nothing."""
        from storage import event_storage, game_storage
        old_event = event_storage.save_event({"name": "Old Cup"})
        assert event_storage.add_game_to_event(old_event, GAME_A1)
        game_storage.update_game_metadata(GAME_A1, {"eventId": old_event})
        act_as(COACH_A)
        response = client.post(f"/api/games/{GAME_A1}/sync", json=game_body(eventId=old_event))
        assert response.status_code == 200, response.text
        assert stored(GAME_A1)["eventId"] == old_event
        assert GAME_A1 in event_storage.get_event(old_event)["gameIds"]

    def test_a_game_of_no_team_keeps_its_event(self, client, world, monkeypatch):
        """A development or test server, which knows no users, takes a game
        that names no team. No event is another team's for such a game."""
        monkeypatch.setenv("BREAKSIDE_AUTH_REQUIRED", "false")
        body = game_body(eventId=world["event_b"])
        del body["teamId"]
        response = client.post(f"/api/games/{NEW_GAME}/sync", json=body)
        assert response.status_code == 200, response.text
        assert stored(NEW_GAME)["eventId"] == world["event_b"]

    def test_a_long_phase_label_has_the_form_its_event_gives_it(self, client, world):
        label = "Championship bracket and Sunday morning games"
        act_as(COACH_A)
        response = client.post(f"/api/games/{NEW_GAME}/sync", json=game_body(phase=label))
        assert response.status_code == 200, response.text
        assert stored(NEW_GAME)["phase"] == "Championship bracket and Sunday morning"

    def test_a_number_that_is_not_finite_is_stored_as_null(self, client, world):
        act_as(COACH_A)
        body = game_body(gameStartTimestamp=float("nan"), gameDurationMinutes=float("inf"))
        body["points"][0]["possessions"][0]["events"][0]["hang"] = float("-inf")
        response = client.post(f"/api/games/{NEW_GAME}/sync", **sent_by_hand(body))
        assert response.status_code == 200, response.text
        game = stored(NEW_GAME)
        assert game["gameStartTimestamp"] is None and game["gameDurationMinutes"] is None
        assert game["points"][0]["possessions"][0]["events"][0]["hang"] is None
        assert strictly(client.get(f"/api/games/{NEW_GAME}"))["gameStartTimestamp"] is None
        listed = {g["game_id"]: g for g in strictly(client.get("/api/games"))["games"]}
        assert listed[NEW_GAME]["game_start_timestamp"] is None

    def test_text_cut_in_the_middle_of_an_emoji_is_stored_whole(self, client, world):
        """What a browser sends when it cuts text by a count that splits an
        emoji. It is stored in a form that can be sent on again."""
        act_as(COACH_A)
        body = game_body(opponent="Team F \ud83e", fieldName="Field 3 \ud83c")
        response = client.post(f"/api/games/{NEW_GAME}/sync", **sent_by_hand(body))
        assert response.status_code == 200, response.text
        game = stored(NEW_GAME)
        assert game["opponent"] == "Team F \ufffd" and game["fieldName"] == "Field 3 \ufffd"
        assert client.get(f"/api/games/{NEW_GAME}").json()["opponent"] == "Team F \ufffd"
        assert client.get("/api/games").status_code == 200

    @pytest.mark.parametrize("base", ["the one it was given", "an older one", None],
                             ids=["with its base", "with an older base", "with no base"])
    def test_a_game_stored_with_text_cut_in_an_emoji_goes_on(self, client, world, base):
        """Points stored before text was made whole on the way in: a label
        for a set, cut after 20 units. The game can be opened, and the
        coach's next save of it, cut label and all, is taken."""
        cut = "Zone three two one \ud83d"
        body = game_body()
        body["points"][0]["possessions"][0]["set"] = cut
        write_current(GAME_A1, json.dumps(body))
        act_as(COACH_A)
        opened = client.get(f"/api/games/{GAME_A1}")
        assert opened.status_code == 200, opened.text
        assert opened.json()["points"][0]["possessions"][0]["set"] == cut

        body["points"].append(json.loads(json.dumps(body["points"][0])))
        sent = sent_by_hand(body)
        if base:
            given = opened.headers["X-Game-Play"]
            sent["headers"]["X-Base-Play"] = given if base == "the one it was given" else "0" * len(given)
        for _ in range(2):
            response = client.post(f"/api/games/{GAME_A1}/sync", **sent)
            assert response.status_code == 200, response.text
            assert "conflict" not in response.json()
            points = stored(GAME_A1)["points"]
            assert [p["possessions"][0]["set"] for p in points] == ["Zone three two one \ufffd"] * 2

    def test_a_marker_no_clock_holds_does_not_fail_the_sync(self, client, world):
        """The lines for the next point are merged by their time markers. One
        that is a number too large for any clock counts as the oldest."""
        act_as(COACH_A)
        chosen = {"odLine": ["Alice-7f3a"], "odLineModifiedAt": "2026-10-03T10:05:00.000Z"}
        assert client.post(f"/api/games/{GAME_A1}/sync",
                           json=game_body(pendingNextLine=chosen)).status_code == 200
        body = game_body(pendingNextLine={"odLine": [], "odLineModifiedAt": 10 ** 400})
        response = client.post(f"/api/games/{GAME_A1}/sync", **sent_by_hand(body))
        assert response.status_code == 200, response.text
        assert stored(GAME_A1)["pendingNextLine"]["odLine"] == ["Alice-7f3a"]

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


    def test_a_version_nested_too_deeply_cannot_be_restored(self, client, world):
        from storage import game_storage
        act_as(COACH_A)
        versions = game_storage.GAMES_DIR / GAME_A1 / "versions"
        (versions / "2020-01-01T00-00-00.json").write_text(
            json.dumps({"id": GAME_A1, **game_body(lastLineUsed=nested(600))}))
        before = stored(GAME_A1)

        response = client.post(f"/api/games/{GAME_A1}/restore/2020-01-01T00-00-00")

        assert response.status_code == 400, response.text
        assert stored(GAME_A1) == before


# =============================================================================
# The routes that change one part of a stored game
# =============================================================================

SCRIMMAGE = "2026-10-06_Dark_vs_Light_1791000000010"


class TestRoutesThatChangeOnePartOfAGame:
    @pytest.fixture
    def scrimmage(self, world):
        from storage import game_storage, index_storage
        game_storage.save_game_version(SCRIMMAGE, {
            "id": SCRIMMAGE, **game_body(team_name="Dark", opponent="Light",
                                         scrimmageId="scrimmage-1a2b", scrimmageSquad="X")})
        index_storage.rebuild_index()
        return SCRIMMAGE

    @staticmethod
    def _squad(**player):
        return {"capturedAt": "2026-10-06T18:00:00.000Z",
                "players": [{"id": "Alice-7f3a", "name": "Alice", **player}]}

    @pytest.mark.parametrize("label,kept", [
        ("Pool play", "Pool play"), ("  Day\t1 ", "Day 1"), ("P" * 5000, "P" * 40),
        ("Championship bracket and Sunday morning games", "Championship bracket and Sunday morning"),
        (None, None),
    ], ids=lambda value: None)
    def test_a_phase_label_gets_the_form_a_sync_gives_it(self, client, world, label, kept):
        import document_checks
        act_as(COACH_A)
        response = client.patch(f"/api/games/{GAME_A1}/phase", json={"phase": label})
        assert response.status_code == 200, response.text
        assert response.json()["phase"] == kept and stored(GAME_A1)["phase"] == kept
        if label is not None:
            # The same label through an event, where the game looks it up.
            event = {"name": "Fall Cup", "phases": [label]}
            document_checks.check_event(event)
            assert event["phases"] == [kept]

    def test_squad_names_are_one_line_and_no_longer_than_a_name(self, client, world, scrimmage):
        act_as(COACH_A)
        response = client.patch(f"/api/games/{scrimmage}/scrimmage", json={
            "team": "D" * 300, "opponent": "  Light\tside ", "scrimmageName": "S" * 300})
        assert response.status_code == 200, response.text
        game = stored(scrimmage)
        assert game["team"] == "D" * config.MAX_NAME_CHARS
        assert game["opponent"] == "Light side"
        assert game["scrimmageName"] == "S" * config.MAX_NAME_CHARS

    @pytest.mark.parametrize("name", ["", "   ", "\n\t", 7, None, ["Dark"]], ids=lambda value: None)
    def test_a_squad_still_needs_a_name(self, client, world, scrimmage, name):
        act_as(COACH_A)
        response = client.patch(f"/api/games/{scrimmage}/scrimmage", json={"team": name})
        assert response.status_code == 400, response.text
        assert stored(scrimmage)["team"] == "Dark"

    def test_a_squad_nested_too_deeply_is_a_400(self, client, world, scrimmage):
        act_as(COACH_A)
        before = stored(scrimmage)
        response = client.patch(f"/api/games/{scrimmage}/scrimmage", json={
            "rosterSnapshot": self._squad(extra=nested(config.MAX_JSON_DEPTH + 1))})
        assert response.status_code == 400, response.text
        assert "nested too deeply" in response.json()["detail"]
        assert stored(scrimmage) == before

    def test_a_squad_is_settled_like_a_synced_game(self, client, world, scrimmage):
        act_as(COACH_A)
        squad = self._squad(nickname="Al \ud83e", rating=float("nan"))
        squad["players"][0]["__proto__"] = {"isAdmin": True}
        squad["constructor"] = {"prototype": {}}
        response = client.patch(f"/api/games/{scrimmage}/scrimmage",
                                **sent_by_hand({"rosterSnapshot": squad}))
        assert response.status_code == 200, response.text
        kept = stored(scrimmage)["rosterSnapshot"]
        assert kept["players"] == [{"id": "Alice-7f3a", "name": "Alice",
                                    "nickname": "Al \ufffd", "rating": None}]
        assert "constructor" not in kept
        assert strictly(client.get(f"/api/games/{scrimmage}"))["rosterSnapshot"]["players"] == kept["players"]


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

    def test_a_field_in_a_form_or_at_a_length_the_list_has_no_use_for_stays_out(self, client, world):
        write_current(NEW_GAME, json.dumps({
            "teamId": TEAM_A, "team": "T" * 5000, "opponent": "O" * 5000, "points": [],
            "gameStartTimestamp": float("nan"), "gameEndTimestamp": {"at": 1},
            "eventId": "E" * 5000, "phase": "P" * 5000,
            "scrimmageId": ["x"], "scrimmageSquad": 7, "scrimmageName": "S" * 5000}))
        act_as(COACH_A)
        line = {g["game_id"]: g for g in strictly(client.get("/api/games"))["games"]}[NEW_GAME]
        assert line["game_start_timestamp"] is None and line["game_end_timestamp"] is None
        assert line["scrimmageId"] is None and line["scrimmageSquad"] is None
        assert (len(line["team"]), len(line["opponent"]), len(line["scrimmageName"])) == (
            config.MAX_NAME_CHARS,) * 3
        assert len(line["phase"]) == config.MAX_PHASE_CHARS
        assert len(line["eventId"]) == config.MAX_ID_CHARS
        # In the line itself, before an answer is made of it (which would
        # write null for this number in any case).
        from storage import game_storage
        [remembered] = [g for g in game_storage.list_all_games([TEAM_A]) if g["game_id"] == NEW_GAME]
        assert remembered["game_start_timestamp"] is None

    @pytest.mark.parametrize("stored_time,listed", [
        ("2026-10-03T10:00:00.000Z", "2026-10-03T10:00:00.000Z"), (1791000000001, 1791000000001),
        (1791000000001.5, 1791000000001.5), ("x" * 100, "x" * 40), (10 ** 30, None), (True, None),
    ], ids=lambda value: None)
    def test_a_time_is_text_or_a_number_a_clock_could_hold(self, client, world, stored_time, listed):
        write_current(NEW_GAME, {"teamId": TEAM_A, "team": "Team A", "opponent": "Team I",
                                 "points": [], "gameStartTimestamp": stored_time})
        act_as(COACH_A)
        assert self._listed(client)[NEW_GAME]["game_start_timestamp"] == listed

    def test_a_game_replaced_within_one_tick_of_the_clock_is_read_again(self, client, world):
        """Two writes can share a time and a size. Each puts a new file in
        place, and that is part of what the list remembers a game by."""
        from storage import game_storage
        act_as(COACH_A)
        current = game_storage.GAMES_DIR / GAME_A1 / "current.json"
        assert self._listed(client)[GAME_A1]["opponent"] == "Team F"
        before = current.stat()
        document = json.loads(current.read_text())
        document["opponent"] = "Team G"
        replacement = current.with_name("replacement.json")
        replacement.write_text(json.dumps(document, separators=(",", ":")))
        os.replace(replacement, current)
        os.utime(current, ns=(before.st_atime_ns, before.st_mtime_ns))
        after = current.stat()
        assert (after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns)
        assert self._listed(client)[GAME_A1]["opponent"] == "Team G"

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


# =============================================================================
# Teams
# =============================================================================

PNG = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="

BAD_IDS = ["__proto__", "constructor", "prototype", "toString", "valueOf", "hasOwnProperty",
           "_index", "_x", "a" * 300, "a b", "../x", ["Team-X-1a2b"], {"id": "x"}, 7, True]


def stored_team(team_id):
    from storage import team_storage
    return team_storage.get_team(team_id)


def write_record(folder, record_id, document):
    """Put ``document`` where a team, player, event or user record is kept,
    without asking the API."""
    from storage import team_storage
    path = team_storage.TEAMS_DIR.parent / folder / f"{record_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(document if isinstance(document, str) else json.dumps(document))


class TestTeams:
    @pytest.mark.parametrize("change", [
        {"name": 7}, {"name": ["Team C"]}, {"name": {"en": "Team C"}}, {"name": None},
        {"name": ""}, {"name": "  \n"},
        {"teamSymbol": 7}, {"teamSymbol": ["TMC"]}, {"teamSymbol": {"s": 1}},
    ], ids=lambda value: None)
    def test_a_new_team_with_a_wrong_type_or_no_name_is_a_400(self, client, world, change):
        from storage import team_storage
        act_as(COACH_A)
        before = len(team_storage.list_teams())
        response = client.post("/api/teams", json={"name": "Team C", "playerIds": [], **change})
        assert response.status_code == 400, response.text
        assert len(team_storage.list_teams()) == before

    @pytest.mark.parametrize("bad_id", BAD_IDS, ids=lambda value: None)
    def test_what_is_not_an_id_cannot_become_a_teams_id(self, client, world, bad_id):
        from storage import team_storage
        act_as(COACH_A)
        before = len(team_storage.list_teams())
        response = client.post("/api/teams", json={"id": bad_id, "name": "Team C", "playerIds": []})
        assert response.status_code == 400, response.text
        assert len(team_storage.list_teams()) == before

    def test_long_text_is_cut_and_the_team_is_saved(self, client, world, caplog):
        act_as(COACH_A)
        with caplog.at_level("WARNING"):
            response = client.post("/api/teams", json={
                "id": "Team-C-cccc", "name": "  " + "C" * 250,
                "teamSymbol": "ABCDEFGHIJKLMNOP", "playerIds": []})
        assert response.status_code == 200, response.text
        team = response.json()["team"]
        assert team["name"] == "C" * config.MAX_NAME_CHARS
        assert team["teamSymbol"] == "ABCDEFGH"
        assert stored_team(response.json()["team_id"])["name"] == "C" * config.MAX_NAME_CHARS
        notes = [r.getMessage() for r in caplog.records if "stored with repairs" in r.getMessage()]
        assert len(notes) == 1 and "name cut from 250 to 100" in notes[0] and "CCCC" not in notes[0]

    @pytest.mark.parametrize("icon,kept", [
        (PNG, True), (None, True), ("", False),
        ("https://example.com/logo.png", False), ("javascript:alert(1)", False),
        ("data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=", False), (["x"], False), (7, False),
    ], ids=lambda value: None)
    def test_an_icon_is_an_inline_image_or_nothing_and_the_team_is_saved_either_way(
            self, client, world, icon, kept):
        act_as(COACH_A)
        response = client.put(f"/api/teams/{TEAM_A}", json={
            "name": "Team A", "playerIds": [], "lines": [], "iconUrl": icon})
        assert response.status_code == 200, response.text
        assert stored_team(TEAM_A)["iconUrl"] == (icon if kept else None)
        assert stored_team(TEAM_A)["name"] == "Team A"

    @pytest.mark.parametrize("method,body", [
        ("put", {"playerIds": []}),
        ("put", {"name": None, "playerIds": []}), ("post", {"name": None, "playerIds": []}),
        ("put", {"name": "", "playerIds": []}), ("post", {"name": "", "playerIds": []}),
        ("put", {"name": " \t ", "playerIds": []}), ("post", {"name": " \t ", "playerIds": []}),
    ], ids=lambda value: None)
    def test_an_edit_without_a_name_keeps_the_name_the_team_has(self, client, world, body, method):
        act_as(COACH_A)
        edit = {**body, "lines": [{"name": "O", "players": []}]}
        if method == "put":
            response = client.put(f"/api/teams/{TEAM_A}", json=edit)
        else:
            response = client.post("/api/teams", json={**edit, "id": TEAM_A})
        assert response.status_code == 200, response.text
        team = stored_team(TEAM_A)
        assert team["name"] == "Team A"
        assert team["lines"] == [{"name": "O", "players": []}]

    @pytest.mark.parametrize("change", [{"name": 7}, {"name": ["x"]}, {"teamSymbol": {"a": 1}}],
                             ids=lambda value: None)
    def test_an_edit_with_a_wrong_type_is_a_400_and_the_team_stays(self, client, world, change):
        act_as(COACH_A)
        before = stored_team(TEAM_A)
        response = client.put(f"/api/teams/{TEAM_A}", json={"name": "Team A", "playerIds": [], **change})
        assert response.status_code == 400, response.text
        assert stored_team(TEAM_A) == before

    def test_a_team_nested_too_deeply_is_a_400(self, client, world):
        act_as(COACH_A)
        response = client.put(f"/api/teams/{TEAM_A}", json={
            "name": "Team A", "playerIds": [], "lines": nested(config.MAX_JSON_DEPTH)})
        assert response.status_code == 400 and "nested too deeply" in response.json()["detail"]

    def test_inherited_keys_do_not_reach_the_stored_team(self, client, world):
        act_as(COACH_A)
        response = client.put(f"/api/teams/{TEAM_A}", json={
            "name": "Team A", "playerIds": [], "__proto__": {"isAdmin": True},
            "lines": [{"name": "O", "players": [], "constructor": {"x": 1}}]})
        assert response.status_code == 200, response.text
        text = json.dumps(stored_team(TEAM_A))
        assert "__proto__" not in text and "constructor" not in text


ODD_RECORDS = {
    "the name is a number": {"id": "Odd-0000", "name": 7, "playerIds": []},
    "the name is an object": {"id": "Odd-0000", "name": {"a": 1}, "playerIds": []},
    "the name is null": {"id": "Odd-0000", "name": None, "playerIds": []},
    "no name": {"id": "Odd-0000", "playerIds": []},
    "a list": [1, 2],
    "a number": 7,
    "not JSON": "{\"id\": \"Odd-0000\", ",
}


class TestTheListOfTeams:
    def _listed(self, client):
        response = client.get("/api/teams")
        assert response.status_code == 200, response.text
        return [t.get("id") for t in response.json()["teams"]]

    @pytest.mark.parametrize("name", sorted(ODD_RECORDS))
    def test_one_odd_file_does_not_break_the_list(self, client, world, name):
        from storage import membership_storage
        write_record("teams", "Odd-0000", ODD_RECORDS[name])
        membership_storage.create_membership("Odd-0000", COACH_A["id"], "coach")

        act_as(COACH_A)
        assert TEAM_A in self._listed(client) and TEAM_B not in self._listed(client)
        act_as(COACH_B)
        assert self._listed(client) == [TEAM_B]
        act_as(ADMIN)
        assert {TEAM_A, TEAM_B} <= set(self._listed(client))

    def test_someone_on_no_team_gets_an_empty_list_and_no_file_is_opened(self, client, world, monkeypatch):
        from routers import teams as teams_router

        def must_not_run(*args, **kwargs):
            raise AssertionError("a team file was opened")

        monkeypatch.setattr(teams_router, "list_teams", must_not_run)
        monkeypatch.setattr(teams_router, "get_team", must_not_run)
        act_as(NOBODY)
        assert client.get("/api/teams").json() == {"teams": [], "count": 0}

    def test_a_member_gets_their_teams_sorted_by_name_and_only_those_are_opened(
            self, client, world, monkeypatch):
        from routers import teams as teams_router
        from storage import membership_storage, team_storage
        team_storage.save_team({"name": "alpha squad", "playerIds": []}, "Team-C-cccc")
        membership_storage.create_membership("Team-C-cccc", COACH_A["id"], "viewer")

        opened = []
        real_get = teams_router.get_team
        monkeypatch.setattr(teams_router, "get_team", lambda team_id: opened.append(team_id) or real_get(team_id))
        monkeypatch.setattr(teams_router, "list_teams", lambda: (_ for _ in ()).throw(AssertionError("every team was read")))

        act_as(COACH_A)
        response = client.get("/api/teams")
        assert [t["name"] for t in response.json()["teams"]] == ["alpha squad", "Team A"]
        assert sorted(opened) == ["Team-A-aaaa", "Team-C-cccc"]
        assert response.json()["count"] == 2


# =============================================================================
# Players
# =============================================================================

class TestPlayers:
    def _create(self, client, **fields):
        return client.post("/api/players", json={"name": "Nora", "teamId": TEAM_A, **fields})

    @pytest.mark.parametrize("change", [
        {"name": 7}, {"name": ["Nora"]}, {"name": {"first": "Nora"}}, {"name": None}, {"name": " "},
        {"nickname": 7}, {"nickname": ["N"]}, {"number": ["7"]}, {"number": {"n": 7}}, {"number": True},
    ], ids=lambda value: None)
    def test_a_new_player_with_a_wrong_type_or_no_name_is_a_400(self, client, world, change):
        from storage import player_storage
        act_as(COACH_A)
        response = self._create(client, **change)
        assert response.status_code == 400, response.text
        assert player_storage.list_players() == []

    @pytest.mark.parametrize("bad_id", BAD_IDS, ids=lambda value: None)
    def test_what_is_not_an_id_cannot_become_a_players_id(self, client, world, bad_id):
        from storage import player_storage
        act_as(COACH_A)
        response = self._create(client, id=bad_id)
        assert response.status_code == 400, response.text
        assert player_storage.list_players() == []

    def test_a_player_as_the_app_sends_one_is_stored_as_sent(self, client, world):
        act_as(COACH_A)
        sent = {"id": "Nora-1a2b", "name": "Nora", "nickname": "", "gender": "FMP", "number": "14",
                "position": "cutter", "defaultLine": "O"}
        response = self._create(client, **sent)
        assert response.status_code == 200, response.text
        player = response.json()["player"]
        for key, value in sent.items():
            assert player[key] == value

    def test_long_text_is_cut_and_an_unknown_gender_is_left_out(self, client, world, caplog):
        act_as(COACH_A)
        with caplog.at_level("WARNING"):
            response = self._create(client, id="Nora-1a2b", name="N" * 300, nickname="K" * 150,
                                    number="1234567890123456789012345", gender="unsure")
        assert response.status_code == 200, response.text
        player = response.json()["player"]
        assert player["name"] == "N" * 100 and player["nickname"] == "K" * 100
        assert player["number"] == "12345678901234567890" and "gender" not in player
        notes = [r.getMessage() for r in caplog.records if "stored with repairs" in r.getMessage()]
        assert len(notes) == 1 and "Nora-1a2b" in notes[0] and "NNNN" not in notes[0]

    def test_an_edit_without_a_name_keeps_the_name_the_player_has(self, client, world):
        act_as(COACH_A)
        assert self._create(client, id="Nora-1a2b", number="14").status_code == 200
        response = client.put("/api/players/Nora-1a2b", json={"name": "", "number": "15"})
        assert response.status_code == 200, response.text
        assert response.json()["player"]["name"] == "Nora"
        assert response.json()["player"]["number"] == "15"

    @pytest.mark.parametrize("change", [{"name": 7}, {"nickname": {"a": 1}}, {"number": [1]}],
                             ids=lambda value: None)
    def test_an_edit_with_a_wrong_type_is_a_400_and_the_player_stays(self, client, world, change):
        from storage import player_storage
        act_as(COACH_A)
        assert self._create(client, id="Nora-1a2b", number="14").status_code == 200
        before = player_storage.get_player("Nora-1a2b")
        for send in (lambda body: client.put("/api/players/Nora-1a2b", json=body),
                     lambda body: client.post("/api/players", json={**body, "id": "Nora-1a2b"})):
            assert send({"name": "Nora", **change}).status_code == 400
            assert player_storage.get_player("Nora-1a2b") == before

    @pytest.mark.parametrize("name", sorted(ODD_RECORDS))
    def test_one_odd_file_does_not_break_the_list_of_players(self, client, world, name):
        from storage import team_storage
        act_as(COACH_A)
        assert self._create(client, id="Nora-1a2b").status_code == 200
        write_record("players", "Odd-0000", ODD_RECORDS[name])
        team = team_storage.get_team(TEAM_A)
        team["playerIds"] = ["Nora-1a2b", "Odd-0000", "_index", "no such player"]
        team_storage.update_team(TEAM_A, team)

        for user in (COACH_A, ADMIN):
            act_as(user)
            response = client.get("/api/players")
            assert response.status_code == 200, response.text
            assert "Nora-1a2b" in [p.get("id") for p in response.json()["players"]]
        act_as(COACH_A)
        assert client.get(f"/api/teams/{TEAM_A}/players").status_code == 200

    @pytest.mark.parametrize("player_id", ["a" * 300, "_index", "__proto__", "constructor"])
    @pytest.mark.parametrize("call", [
        lambda c, p: c.get(f"/api/players/{p}"),
        lambda c, p: c.put(f"/api/players/{p}", json={"name": "Nora"}),
        lambda c, p: c.delete(f"/api/players/{p}"),
        lambda c, p: c.get(f"/api/players/{p}/erase-preview"),
        lambda c, p: c.post(f"/api/players/{p}/erase"),
    ], ids=["get", "put", "delete", "erase-preview", "erase"])
    def test_a_player_route_given_what_is_not_an_id_answers_400(self, client, world, player_id, call):
        for user in (COACH_A, ADMIN):
            act_as(user)
            assert call(client, player_id).status_code == 400


# =============================================================================
# Events
# =============================================================================

class TestEvents:
    def _create(self, client, **fields):
        return client.post("/api/events", json={"name": "Winter Cup", "teamId": TEAM_A, **fields})

    @pytest.mark.parametrize("change", [
        {"name": {"toString": "x"}}, {"name": 7}, {"name": ["Winter Cup"]}, {"name": None}, {"name": " "},
        {"phases": "Pool"}, {"phases": 3}, {"phases": {"0": "Pool"}}, {"phases": ["Pool", 7]},
        {"teamId": ["Team-A-aaaa"]}, {"teamId": {"a": 1}}, {"teamId": "constructor"},
    ], ids=lambda value: None)
    def test_a_new_event_with_a_wrong_type_or_no_name_is_a_400(self, client, world, change):
        from storage import event_storage
        act_as(COACH_A)
        before = len(event_storage.list_events())
        response = self._create(client, **change)
        assert response.status_code == 400, response.text
        assert len(event_storage.list_events()) == before

    def test_long_text_is_cut_and_the_event_is_saved(self, client, world):
        act_as(COACH_A)
        response = self._create(client, name="W" * 400, phases=[" Pool ", "", "B" * 90])
        assert response.status_code == 200, response.text
        event = response.json()["event"]
        assert event["name"] == "W" * config.MAX_NAME_CHARS
        assert event["phases"] == ["Pool", "B" * config.MAX_PHASE_CHARS]
        assert event["gameIds"] == [] and event["teamId"] == TEAM_A

    def test_an_edit_without_a_name_keeps_the_name_the_event_has(self, client, world):
        act_as(COACH_A)
        response = client.put(f"/api/events/{world['event_a']}", json={"name": "", "phases": ["Pool"]})
        assert response.status_code == 200, response.text
        assert response.json()["event"]["name"] == "Fall Cup"
        assert response.json()["event"]["phases"] == ["Pool"]

    @pytest.mark.parametrize("change", [{"name": {"a": 1}}, {"phases": "Pool"}, {"phases": [1]}],
                             ids=lambda value: None)
    def test_an_edit_with_a_wrong_type_is_a_400_and_the_event_stays(self, client, world, change):
        from storage import event_storage
        act_as(COACH_A)
        before = event_storage.get_event(world["event_a"])
        response = client.put(f"/api/events/{world['event_a']}", json={"name": "Fall Cup", **change})
        assert response.status_code == 400, response.text
        assert event_storage.get_event(world["event_a"]) == before

    @pytest.mark.parametrize("game_id", ["../x", "a b", "_index", "__proto__", "a" * 300, "", None, 7, ["x"]])
    def test_only_an_id_gets_onto_an_events_list(self, world, game_id):
        from storage import event_storage
        assert event_storage.add_game_to_event(world["event_a"], game_id) is False
        assert event_storage.get_event(world["event_a"])["gameIds"] == []

    @pytest.mark.parametrize("name", sorted(ODD_RECORDS))
    def test_one_odd_file_does_not_break_a_teams_list_of_events(self, client, world, name):
        write_record("events", "Odd-0000", ODD_RECORDS[name])
        act_as(COACH_A)
        response = client.get(f"/api/teams/{TEAM_A}/events")
        assert response.status_code == 200, response.text
        assert world["event_a"] in [e.get("id") for e in response.json()["events"]]

    @pytest.mark.parametrize("record", [
        {}, {"id": None}, {"id": 7}, {"id": ["Odd-0000"]}, {"id": ""}, {"id": "Other-0000"},
    ])
    def test_a_record_is_listed_under_the_name_of_its_file(self, world, record):
        """The name is what it is read, written and deleted by, whatever ID
        the file itself gives."""
        from storage import event_storage
        write_record("events", "Odd-0000", {"teamId": TEAM_A, **record})

        listed = [event["id"] for event in event_storage.list_team_events(TEAM_A)]

        assert sorted(listed) == sorted(["Odd-0000", world["event_a"]])
        assert event_storage.delete_event("Odd-0000") is True


class TestGameFolders:
    @pytest.mark.parametrize("game_id", ["_index", "__proto__", "constructor", "a" * 300, "a b", "", "x/../y"])
    def test_only_an_id_names_a_game_folder(self, world, game_id):
        from storage import game_storage
        before = sorted(path.name for path in game_storage.GAMES_DIR.iterdir())
        with pytest.raises(FileNotFoundError):
            game_storage.save_game_version(game_id, game_body())
        assert sorted(path.name for path in game_storage.GAMES_DIR.iterdir()) == before
        assert game_storage.game_exists(game_id) is False

    @pytest.mark.parametrize("game_id", ["_index", "__proto__", "a" * 300])
    @pytest.mark.parametrize("call", [
        lambda c, g: c.post(f"/api/games/{g}/sync", json=game_body()),
        lambda c, g: c.get(f"/api/games/{g}"),
        lambda c, g: c.get(f"/api/games/{g}/poll"),
        lambda c, g: c.delete(f"/api/games/{g}"),
        lambda c, g: c.get(f"/api/games/{g}/versions"),
    ], ids=["sync", "get", "poll", "delete", "versions"])
    def test_a_game_route_given_what_is_not_an_id_answers_400(self, client, world, game_id, call):
        for user in (COACH_A, ADMIN):
            act_as(user)
            assert call(client, game_id).status_code == 400


# =============================================================================
# Display names
# =============================================================================

class TestDisplayNames:
    def _me(self, client):
        response = client.get("/api/auth/me")
        assert response.status_code == 200, response.text
        return response.json()

    @pytest.mark.parametrize("name", [7, ["Morgan"], {"name": "Morgan"}, None, True, "", "   ", "\x00\n"],
                             ids=lambda value: None)
    def test_a_display_name_that_is_not_a_line_of_text_is_a_400(self, client, world, name):
        act_as(COACH_A)
        before = self._me(client)["displayName"]
        response = client.patch("/api/auth/me", json={"displayName": name})
        assert response.status_code == 400, response.text
        assert self._me(client)["displayName"] == before

    def test_a_display_name_is_cleaned_and_cut(self, client, world):
        act_as(COACH_A)
        self._me(client)
        response = client.patch("/api/auth/me", json={"displayName": "  Morgan\r\n\x1b[2JVale  "})
        assert response.status_code == 200, response.text
        assert response.json()["user"]["displayName"] == "Morgan [2JVale"
        response = client.patch("/api/auth/me", json={"displayName": "M" * 5000})
        assert response.json()["user"]["displayName"] == "M" * config.MAX_NAME_CHARS
        assert self._me(client)["displayName"] == "M" * config.MAX_NAME_CHARS

    @pytest.mark.parametrize("metadata,expected", [
        ({"full_name": "Morgan Vale"}, "Morgan Vale"),
        ({"full_name": "  Morgan\nVale "}, "Morgan Vale"),
        ({"full_name": "M" * 5000}, "M" * 100),
        ({"full_name": ["Morgan"]}, "new-user"),
        ({"full_name": {"a": 1}}, "new-user"),
        ({"full_name": 7}, "new-user"),
        ({"full_name": ""}, "new-user"),
        ({}, "new-user"), (None, "new-user"), ("text", "new-user"), ([1], "new-user"),
    ], ids=lambda value: None)
    def test_the_name_from_the_sign_in_service_is_cleaned_and_never_refused(
            self, client, world, metadata, expected):
        act_as({"id": "inp-new-user", "email": "new-user@test", "role": "authenticated",
                "user_metadata": metadata})
        assert self._me(client)["displayName"] == expected

    @pytest.mark.parametrize("stored_name,expected", [
        ("M" * 5000, "M" * 100), (["x"], "coach-a"), ({"a": 1}, "coach-a"), (7, "coach-a"),
        (None, "coach-a"), ("", "coach-a"), ("Morgan\nVale", "Morgan Vale"),
    ], ids=lambda value: None)
    def test_a_stored_display_name_is_read_in_a_usable_form(self, client, world, stored_name, expected):
        write_record("users", COACH_A["id"], {
            "id": COACH_A["id"], "email": COACH_A["email"], "displayName": stored_name,
            "isAdmin": False, "createdAt": "2026-10-01T00:00:00"})
        act_as(COACH_A)
        assert self._me(client)["displayName"] == expected
        members = client.get(f"/api/teams/{TEAM_A}/members")
        assert members.status_code == 200, members.text
        assert expected in json.dumps(members.json())

    def test_an_email_address_with_nothing_before_the_at_still_gives_a_name(self, world):
        from storage import user_storage
        assert user_storage.display_name_for(None, "@test") == "Unknown"
        assert user_storage.display_name_for(None, None) == "Unknown"
        assert user_storage.display_name_for("", 7) == "Unknown"


# =============================================================================
# Answers made from what is stored
# =============================================================================

class TestAFileThatCouldNotBeRead:
    """A failed read says nothing about the game. (Too many files open at
    once, for one.)"""

    @staticmethod
    def _fail(monkeypatch, times):
        from storage import game_storage
        left = [times]

        def failing(*args, **kwargs):
            if left[0]:
                left[0] -= 1
                raise OSError(24, "Too many open files")
            return open(*args, **kwargs)
        monkeypatch.setattr(game_storage, "open", failing, raising=False)

    def test_a_game_that_was_listed_stays_as_it_was(self, client, world, monkeypatch, caplog):
        act_as(COACH_A)
        before = client.get("/api/games").json()["games"]
        write_current(GAME_A1, game_body(opponent="Team H"))
        self._fail(monkeypatch, 1)
        with caplog.at_level("WARNING"):
            assert client.get("/api/games").json()["games"] == before
        assert f"Game {GAME_A1} could not be read for the list (OSError)" in caplog.text
        after = {g["game_id"]: g for g in client.get("/api/games").json()["games"]}
        assert after[GAME_A1]["opponent"] == "Team H", "looked at again the next time"

    def test_a_game_that_was_not_is_there_the_next_time(self, client, world, monkeypatch):
        act_as(COACH_A)
        write_current(NEW_GAME, game_body())
        self._fail(monkeypatch, 5)
        assert NEW_GAME not in {g["game_id"] for g in client.get("/api/games").json()["games"]}
        self._fail(monkeypatch, 0)
        assert NEW_GAME in {g["game_id"] for g in client.get("/api/games").json()["games"]}


class TestAnAnswerIsWrittenWhateverIsStored:
    """A stored document can hold a number that is not finite or half of a
    character pair: older data, or a route that stores without the walk. The
    answer is written all the same (json_response.py)."""

    ODD_GAME = ('{"teamId": "Team-A-aaaa", "team": "Team A", "opponent": "Team I \\ud83e",'
                ' "gameDurationMinutes": NaN, "scores": {"team": 1, "opponent": Infinity},'
                ' "points": [{"possessions": [{"set": "Zone \\ud83d", "events": []}]}],'
                ' "rosterSnapshot": {"players": [{"id": "Alice-7f3a", "name": "Alice \\udc00"}]}}')

    def test_a_game(self, client, world):
        write_current(NEW_GAME, self.ODD_GAME)
        act_as(COACH_A)
        response = client.get(f"/api/games/{NEW_GAME}")
        assert response.status_code == 200, response.text
        game = strictly(response)
        assert game["gameDurationMinutes"] is None and game["scores"]["opponent"] is None
        # The half comes back as it is stored; nothing is lost on the way out.
        assert game["opponent"] == "Team I \ud83e"
        assert game["rosterSnapshot"]["players"][0]["name"] == "Alice \udc00"
        assert game["points"][0]["possessions"][0]["set"] == "Zone \ud83d"
        assert response.headers["X-Game-Stamp"] and response.headers["X-Game-Play"]

    def test_the_list_of_games(self, client, world):
        write_current(NEW_GAME, self.ODD_GAME)
        act_as(COACH_A)
        response = client.get("/api/games")
        assert response.status_code == 200, response.text
        listed = {g["game_id"]: g for g in strictly(response)["games"]}
        assert listed[NEW_GAME]["opponent"] == "Team I \ud83e" and GAME_A1 in listed

    def test_a_team_and_the_list_of_teams(self, client, world):
        write_record("teams", TEAM_A, '{"id": "Team-A-aaaa", "name": "Team A", "teamSymbol": "BRK\\ud83e",'
                                      ' "playerIds": [], "lines": [], "rating": NaN}')
        act_as(COACH_A)
        response = client.get("/api/teams")
        assert response.status_code == 200, response.text
        team = strictly(response)["teams"][0]
        assert team["teamSymbol"] == "BRK\ud83e" and team["rating"] is None
        assert client.get(f"/api/teams/{TEAM_A}").status_code == 200

    def test_the_usual_answer_is_written_the_usual_way(self):
        from fastapi.responses import JSONResponse
        from json_response import SafeJSONResponse
        content = {"name": "Zo\u00eb \U0001F3C6", "scores": [1, 2.5, None, True], "nested": {"a": []}}
        assert SafeJSONResponse(content).body == JSONResponse(content).body

    def test_the_second_way_changes_only_what_it_must(self):
        from json_response import SafeJSONResponse
        content = {"name": "Zo\u00eb \ud83e", "at": [float("nan"), float("inf"), 2.5, 7],
                   "inner": ({"x": float("-inf")},)}
        body = SafeJSONResponse(content).body
        assert body.isascii()
        assert json.loads(body) == {"name": "Zo\u00eb \ud83e", "at": [None, None, 2.5, 7],
                                    "inner": [{"x": None}]}

    def test_the_log_says_so_once_in_a_while(self, monkeypatch, caplog):
        """Such an answer is usually asked for again every few seconds."""
        import json_response
        now = [5000.0]
        monkeypatch.setattr(json_response, "_last_said", 0.0)
        monkeypatch.setattr(json_response.time, "monotonic", lambda: now[0])
        with caplog.at_level("WARNING"):
            for at, said in ((5000.0, 1), (5599.0, 1), (5600.0, 2), (5601.0, 2)):
                now[0] = at
                json_response.SafeJSONResponse({"at": float("nan"), "name": "Alice"})
                assert len(caplog.records) == said
            json_response.SafeJSONResponse({"name": "Alice"})
        assert len(caplog.records) == 2 and "Alice" not in caplog.text

    @pytest.mark.parametrize("body", [[float("nan")], ["\ud83e"], "\ud83e"], ids=["a number", "text", "alone"])
    def test_a_refusal_that_repeats_what_was_wrong(self, client, world, body):
        """A body in the wrong form is a 422 that quotes it, also when what it
        quotes has no form of its own."""
        act_as(COACH_A)
        response = client.post("/api/players", **sent_by_hand(body))
        assert response.status_code == 422, response.text
        [wrong] = strictly(response)["detail"]
        assert wrong["loc"] == ["body"] and "dictionary" in wrong["msg"]


class TestANameStoredWithHalfAPair:
    """A player whose name was stored before text was made whole on the way
    in. Erasing them, and saving games after somebody was erased, both look
    names up."""

    CUT = "Zoe \ud83e"

    @pytest.fixture
    def zoe(self, client, world):
        from storage import team_storage
        write_record("players", "Zoe-7f3a", {"id": "Zoe-7f3a", "name": self.CUT})
        team = team_storage.get_team(TEAM_A)
        team_storage.save_team({**team, "playerIds": [*team["playerIds"], "Zoe-7f3a"]}, TEAM_A)
        self.game = game_body()
        self.game["rosterSnapshot"] = {"players": [{"id": "Zoe-7f3a", "name": self.CUT},
                                                   {"id": "Alice-7f3a", "name": "Alice"}]}
        # A line that has only the name, as games had them once.
        self.game["points"][0]["players"] = [self.CUT, "Alice"]
        write_current(GAME_A1, json.dumps(self.game))
        act_as(COACH_A)

    def test_they_can_be_erased_and_stay_erased(self, client, world, zoe):
        from storage import erasure, player_storage
        erasure.erase_player("Zoe-7f3a", allowed_teams=[TEAM_A], requested_by=COACH_A["id"])
        assert not player_storage.player_exists("Zoe-7f3a")
        assert "Zoe" not in json.dumps(stored(GAME_A1))
        # A device that had the game from before sends it again, cut name and
        # all: once as it was, once with the name alone and no ID to go by.
        nameless = {**self.game, "rosterSnapshot": {"players": self.game["rosterSnapshot"]["players"][1:]}}
        for game in (self.game, nameless):
            response = client.post(f"/api/games/{GAME_A1}/sync", **sent_by_hand(game))
            assert response.status_code == 200, response.text
            kept = json.dumps(stored(GAME_A1))
            assert "Zoe" not in kept and "Alice" in kept

    def test_a_line_written_since_has_the_whole_form_and_is_found_too(self, client, world, zoe):
        """The record is from before, and the team was saved after: a line
        that has only the name has it whole, and nothing there gives the ID
        with that form."""
        from storage import erasure, team_storage
        team = team_storage.get_team(TEAM_A)
        lines = [{"name": "O line", "players": [self.CUT, "Alice"]}]
        response = client.put(f"/api/teams/{TEAM_A}", **sent_by_hand({**team, "lines": lines}))
        assert response.status_code == 200, response.text
        assert team_storage.get_team(TEAM_A)["lines"][0]["players"] == ["Zoe \ufffd", "Alice"]
        erasure.erase_player("Zoe-7f3a", allowed_teams=[TEAM_A], requested_by=COACH_A["id"])
        assert team_storage.get_team(TEAM_A)["lines"][0]["players"] == ["Alice"]

    def test_their_games_can_be_saved_after_somebody_else_was_erased(self, client, world, zoe):
        from storage import erasure
        erasure.erase_player("Alice-7f3a", allowed_teams=[TEAM_A], requested_by=COACH_A["id"])
        response = client.post(f"/api/games/{GAME_A1}/sync", **sent_by_hand(self.game))
        assert response.status_code == 200, response.text
        players = stored(GAME_A1)["rosterSnapshot"]["players"]
        assert players[0] == {"id": "Zoe-7f3a", "name": "Zoe \ufffd"} and players[1]["id"] != "Alice-7f3a"


class TestWhatAPageMayRead:
    def test_the_time_to_wait_is_a_header_the_page_may_read(self, client, world):
        """An answer that says "not now" says when in ``Retry-After``; a page
        on another origin can read that only if the server names it."""
        response = client.get("/health", headers={"Origin": config.ALLOWED_ORIGINS[0]})
        exposed = response.headers.get("access-control-expose-headers", "").lower()
        assert "retry-after" in exposed and "x-game-stamp" in exposed and "x-game-play" in exposed
