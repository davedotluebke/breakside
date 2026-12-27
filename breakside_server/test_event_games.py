"""
Which games belong to an event, and what watching a shared event costs.

An event is one team's, and so are its games. The list of games an event
holds (``gameIds``) is kept by the server: a game joins when it is synced with
the event's ID and leaves when it is deleted. A share link to the event shows
every game on that list to anyone who has the link, so the server decides
what gets onto the list, and checks again when it reads it:

- a new event starts with no games, whatever the request says;
- a synced game joins an event only if the event is its own team's;
- an event share shows only the games that belong to the event's team;
- an event holds a limited number of games;
- polling a shared event reads no game, and the full view reads a game again
  only after it changed.

Run: pytest breakside_server/test_event_games.py
"""
import json

import pytest
from fastapi.testclient import TestClient

from conftest import act_as

COACH_A = {"id": "evg-coach-a", "email": "coach-a@test", "role": "authenticated"}
COACH_B = {"id": "evg-coach-b", "email": "coach-b@test", "role": "authenticated"}

TEAM_A = "Team-A-aaaa"
TEAM_B = "Team-B-bbbb"
GAME_A1 = "2026-10-03_Team-A_vs_Team-F_1791000000001"
GAME_A2 = "2026-10-04_Team-A_vs_Team-G_1791000000002"
GAME_B1 = "2026-10-03_Team-B_vs_Team-H_1791000000003"
NO_SUCH_GAME = "2026-10-05_Team-A_vs_Team-I_1791000000009"


def game_body(team_id, team_name, opponent, event_id=None, started="2026-10-03T10:00:00Z"):
    return {
        "teamId": team_id, "team": team_name, "opponent": opponent,
        "eventId": event_id,
        "scores": {"team": 2, "opponent": 1},
        "gameStartTimestamp": started,
        "rosterSnapshot": {"players": [
            {"id": "Alice-7f3a", "name": "Alice", "number": "7", "gender": "FMP"}]},
        "points": [{"players": ["Alice"], "winner": "team", "possessions": []}],
    }


@pytest.fixture
def world(isolated_data):
    """Team A with an event holding its two games; Team B with a game and an
    event of its own."""
    from storage import (
        event_storage, game_storage, index_storage, membership_storage,
        team_storage,
    )

    team_storage.save_team({"name": "Team A", "playerIds": [], "lines": []}, TEAM_A)
    team_storage.save_team({"name": "Team B", "playerIds": [], "lines": []}, TEAM_B)
    membership_storage.create_membership(TEAM_A, COACH_A["id"], "coach")
    membership_storage.create_membership(TEAM_B, COACH_B["id"], "coach")

    event_a = event_storage.save_event({"name": "Fall Cup", "teamId": TEAM_A,
                                        "phases": ["Pool"]})
    event_b = event_storage.save_event({"name": "Spring Cup", "teamId": TEAM_B})

    game_storage.save_game_version(GAME_A1, {
        "id": GAME_A1, **game_body(TEAM_A, "Team A", "Team F", event_a)})
    game_storage.save_game_version(GAME_A2, {
        "id": GAME_A2, **game_body(TEAM_A, "Team A", "Team G", event_a,
                                   started="2026-10-04T10:00:00Z")})
    game_storage.save_game_version(GAME_B1, {
        "id": GAME_B1, **game_body(TEAM_B, "Team B", "Team H")})
    event_storage.add_game_to_event(event_a, GAME_A1)
    event_storage.add_game_to_event(event_a, GAME_A2)
    index_storage.rebuild_index()
    return {"root": isolated_data, "event_a": event_a, "event_b": event_b}


@pytest.fixture
def client(world):
    from main import app
    yield TestClient(app)
    app.dependency_overrides.clear()


def game_ids(event_id):
    from storage import event_storage
    return event_storage.get_event(event_id)["gameIds"]


def share_of(client, user, event_id):
    """``user`` shares ``event_id``; returns the link's hash. Later requests
    are signed out, as a guest's are."""
    act_as(user)
    response = client.post(f"/api/events/{event_id}/share")
    assert response.status_code == 200, response.text
    act_as(None)
    return response.json()["share"]["hash"]


def list_directly(event_id, *ids):
    """Put game IDs on an event's list without asking the API: older data, or
    a game that changed teams after it joined."""
    from storage import event_storage
    event = event_storage.get_event(event_id)
    event["gameIds"] = list(event.get("gameIds") or []) + list(ids)
    event_storage.save_event(event, event_id)


# =============================================================================
# How a game gets onto an event's list
# =============================================================================

class TestJoiningAnEvent:
    def test_a_new_event_starts_with_no_games(self, client, world):
        act_as(COACH_B)

        response = client.post("/api/events", json={
            "name": "Winter Cup", "teamId": TEAM_B,
            "gameIds": [GAME_A1, GAME_B1, NO_SUCH_GAME]})

        assert response.status_code == 200
        assert response.json()["event"]["gameIds"] == []
        assert game_ids(response.json()["event_id"]) == []

    def test_a_synced_game_joins_its_own_teams_event(self, client, world):
        act_as(COACH_B)
        body = game_body(TEAM_B, "Team B", "Team H", world["event_b"])

        assert client.post(f"/api/games/{GAME_B1}/sync", json=body).status_code == 200

        assert game_ids(world["event_b"]) == [GAME_B1]

    def test_a_synced_game_does_not_join_another_teams_event(self, client, world):
        act_as(COACH_B)
        body = game_body(TEAM_B, "Team B", "Team H", world["event_a"])

        response = client.post(f"/api/games/{GAME_B1}/sync", json=body)

        # The game itself is the caller's own and is stored as usual.
        assert response.status_code == 200
        assert game_ids(world["event_a"]) == [GAME_A1, GAME_A2]

    def test_a_new_game_does_not_either(self, client, world):
        act_as(COACH_B)
        new_game = "2026-10-06_Team-B_vs_Team-I_1791000000004"
        body = game_body(TEAM_B, "Team B", "Team I", world["event_a"])

        assert client.post(f"/api/games/{new_game}/sync", json=body).status_code == 200

        assert game_ids(world["event_a"]) == [GAME_A1, GAME_A2]

    @pytest.mark.parametrize("event_id", [{"x": 1}, ["Fall-Cup"], 7, "../x", "No-Such-e0e0"])
    def test_an_event_id_that_names_nothing_is_ignored(self, client, world, event_id):
        act_as(COACH_B)
        body = game_body(TEAM_B, "Team B", "Team H", event_id)
        assert client.post(f"/api/games/{GAME_B1}/sync", json=body).status_code == 200

    def test_an_event_holds_a_limited_number_of_games(self, client, world, monkeypatch):
        from storage import event_storage
        monkeypatch.setattr(event_storage, "MAX_EVENT_GAMES", 3)
        act_as(COACH_A)

        for n in range(3):
            extra = f"2026-10-0{5 + n}_Team-A_vs_Team-I_179100000001{n}"
            body = game_body(TEAM_A, "Team A", "Team I", world["event_a"])
            assert client.post(f"/api/games/{extra}/sync", json=body).status_code == 200

        listed = game_ids(world["event_a"])
        assert len(listed) == 3 and listed[:2] == [GAME_A1, GAME_A2]
        # A game already on the list stays on it and syncs as before.
        body = game_body(TEAM_A, "Team A", "Team F", world["event_a"])
        assert client.post(f"/api/games/{GAME_A1}/sync", json=body).status_code == 200
        assert game_ids(world["event_a"]) == listed


# =============================================================================
# What a share link to an event shows
# =============================================================================

class TestWhatAnEventShareShows:
    def test_the_events_own_games(self, client, world):
        link = share_of(client, COACH_A, world["event_a"])

        payload = client.get(f"/api/share/{link}").json()

        assert [card["id"] for card in payload["games"]] == [GAME_A1, GAME_A2]
        game = client.get(f"/api/share/{link}/games/{GAME_A1}")
        assert game.status_code == 200
        assert game.json()["game"]["team"] == "Team A"

    def test_not_a_game_of_another_team_that_is_on_its_list(self, client, world):
        list_directly(world["event_b"], GAME_A1, GAME_B1)
        link = share_of(client, COACH_B, world["event_b"])

        payload = client.get(f"/api/share/{link}")
        assert payload.status_code == 200
        assert [card["id"] for card in payload.json()["games"]] == [GAME_B1]
        assert "Team A" not in payload.text and "Team F" not in payload.text

        own = client.get(f"/api/share/{link}/games/{GAME_B1}")
        other = client.get(f"/api/share/{link}/games/{GAME_A1}")
        other_poll = client.get(f"/api/share/{link}/games/{GAME_A1}/poll")
        assert own.status_code == 200
        assert other.status_code == 404 and other_poll.status_code == 404
        assert "Alice" not in other.text

    def test_a_listed_game_of_another_team_reads_like_one_that_does_not_exist(
            self, client, world):
        list_directly(world["event_b"], GAME_A1, NO_SUCH_GAME)
        link = share_of(client, COACH_B, world["event_b"])

        for suffix in ("", "/poll"):
            there = client.get(f"/api/share/{link}/games/{GAME_A1}{suffix}")
            missing = client.get(f"/api/share/{link}/games/{NO_SUCH_GAME}{suffix}")
            assert (there.status_code, there.json()) == (missing.status_code, missing.json())
            assert there.status_code == 404

    def test_a_game_without_a_team_is_not_shown(self, client, world):
        from storage import game_storage
        orphan = "2019-05-04_Team-C_vs_Team-I_1556000000000"
        game_storage.save_game_version(orphan, {
            "id": orphan, "team": "Team C", "opponent": "Team I", "points": []})
        list_directly(world["event_a"], orphan)
        link = share_of(client, COACH_A, world["event_a"])

        cards = client.get(f"/api/share/{link}").json()["games"]

        assert [card["id"] for card in cards] == [GAME_A1, GAME_A2]
        assert client.get(f"/api/share/{link}/games/{orphan}").status_code == 404


# =============================================================================
# What watching a shared event costs the server
# =============================================================================

@pytest.fixture
def reads(monkeypatch):
    """Counts how often a game document is loaded on behalf of a share."""
    from routers import shares
    loaded = []
    real = shares.get_game_current

    def counting(game_id):
        loaded.append(game_id)
        return real(game_id)

    monkeypatch.setattr(shares, "get_game_current", counting)
    return loaded


class TestWatchingASharedEvent:
    def test_the_poll_loads_no_game_and_agrees_with_the_full_view(self, client, world, reads):
        link = share_of(client, COACH_A, world["event_a"])
        version = client.get(f"/api/share/{link}").json()["version"]
        reads.clear()

        for _ in range(3):
            poll = client.get(f"/api/share/{link}/poll")
            assert poll.status_code == 200
            assert poll.json() == {"version": version}

        assert reads == []

    def test_the_full_view_loads_a_game_again_only_after_it_changed(self, client, world, reads):
        link = share_of(client, COACH_A, world["event_a"])
        first = client.get(f"/api/share/{link}").json()
        reads.clear()

        again = client.get(f"/api/share/{link}").json()
        assert again == first
        assert reads == []

        act_as(COACH_A)
        body = game_body(TEAM_A, "Team A", "Team F", world["event_a"])
        body["scores"] = {"team": 5, "opponent": 1}
        assert client.post(f"/api/games/{GAME_A1}/sync", json=body).status_code == 200
        act_as(None)
        reads.clear()

        changed = client.get(f"/api/share/{link}").json()
        assert reads == [GAME_A1]
        assert changed["version"] != first["version"]
        card = next(c for c in changed["games"] if c["id"] == GAME_A1)
        assert card["scores"] == {"team": 5, "opponent": 1}
        assert client.get(f"/api/share/{link}/poll").json() == {"version": changed["version"]}

    def test_the_version_moves_when_a_game_joins_or_leaves(self, client, world):
        link = share_of(client, COACH_A, world["event_a"])
        before = client.get(f"/api/share/{link}/poll").json()["version"]

        act_as(COACH_A)
        joined = "2026-10-05_Team-A_vs_Team-I_1791000000005"
        body = game_body(TEAM_A, "Team A", "Team I", world["event_a"],
                         started="2026-10-05T10:00:00Z")
        assert client.post(f"/api/games/{joined}/sync", json=body).status_code == 200
        act_as(None)
        with_it = client.get(f"/api/share/{link}/poll").json()["version"]
        assert with_it != before
        assert client.get(f"/api/share/{link}").json()["version"] == with_it

        act_as(COACH_A)
        assert client.delete(f"/api/games/{joined}").status_code == 200
        act_as(None)
        without_it = client.get(f"/api/share/{link}/poll").json()["version"]
        assert without_it != with_it
        cards = client.get(f"/api/share/{link}").json()["games"]
        assert [card["id"] for card in cards] == [GAME_A1, GAME_A2]

    def test_a_game_that_moves_to_another_team_drops_off_the_link(self, client, world):
        """The remembered card of a game is not shown once the game is no
        longer the event's team's."""
        from storage import game_storage
        link = share_of(client, COACH_A, world["event_a"])
        assert len(client.get(f"/api/share/{link}").json()["games"]) == 2

        moved = game_storage.get_game_current(GAME_A2)
        moved["teamId"] = TEAM_B
        game_storage.save_game_version(GAME_A2, moved)

        cards = client.get(f"/api/share/{link}").json()["games"]
        assert [card["id"] for card in cards] == [GAME_A1]
        assert client.get(f"/api/share/{link}/games/{GAME_A2}").status_code == 404
