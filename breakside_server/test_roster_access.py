"""
Who may put a player on a roster, and what a roster entry is worth.

Access to a player record follows the rosters: a member of a team that lists
the player may read the record, and a coach of such a team may change it. So
a roster entry is a grant, and the server has to decide who may write one. A
team keeps the entries it already has; a new entry for an existing player is
kept only when the caller could already edit that player; an entry for a
player with no record yet is kept, and stops counting the moment someone who
does not coach that team creates the record.

Run: pytest breakside_server/test_roster_access.py
"""
import json

import pytest
from fastapi.testclient import TestClient

from conftest import act_as

COACH_A = {"id": "roster-coach-a", "email": "coach-a@test", "role": "authenticated"}
COACH_A2 = {"id": "roster-coach-a2", "email": "coach-a2@test", "role": "authenticated"}
COACH_B = {"id": "roster-coach-b", "email": "coach-b@test", "role": "authenticated"}
VIEWER_A = {"id": "roster-viewer-a", "email": "viewer-a@test", "role": "authenticated"}
NEWCOMER = {"id": "roster-newcomer", "email": "newcomer@test", "role": "authenticated"}
ADMIN = {"id": "roster-admin", "email": "admin@test", "role": "authenticated"}


@pytest.fixture
def env(isolated_data):
    """Team A (coaches A and A2, one viewer) with Alice and Bob; Team B
    (coach B) with Charlie; a newcomer with no team; an administrator."""
    from storage import (
        index_storage, membership_storage, player_storage, team_storage,
        user_storage,
    )

    alice = player_storage.save_player(
        {"name": "Alice", "number": "7", "createdBy": COACH_A["id"]}, "Alice-7f3a")
    # A record from before the server noted who created a player.
    bob = player_storage.save_player({"name": "Bob", "number": "12"}, "Bob-1a2b")
    charlie = player_storage.save_player(
        {"name": "Charlie", "createdBy": COACH_B["id"]}, "Charlie-c3c3")

    team_a = team_storage.save_team(
        {"name": "Team A", "playerIds": [alice, bob], "lines": []}, "Team-A-aaaa")
    team_b = team_storage.save_team(
        {"name": "Team B", "playerIds": [charlie], "lines": []}, "Team-B-bbbb")

    membership_storage.create_membership(team_a, COACH_A["id"], "coach")
    membership_storage.create_membership(team_a, COACH_A2["id"], "coach")
    membership_storage.create_membership(team_a, VIEWER_A["id"], "viewer")
    membership_storage.create_membership(team_b, COACH_B["id"], "coach")
    user_storage.save_user({"id": ADMIN["id"], "email": ADMIN["email"], "isAdmin": True})
    index_storage.rebuild_index()

    return {"root": isolated_data, "team_a": team_a, "team_b": team_b,
            "alice": alice, "bob": bob, "charlie": charlie}


@pytest.fixture
def client(env):
    from main import app
    yield TestClient(app)
    app.dependency_overrides.clear()


def _roster(team_id):
    from storage import team_storage
    return team_storage.get_team(team_id)["playerIds"]


def _player_file(env, player_id):
    return json.loads((env["root"] / "players" / f"{player_id}.json").read_text())


def _linked_teams(player_id):
    from storage import index_storage
    return sorted(index_storage.get_player_teams_verified(player_id))


def _own_team(client, user, **body):
    """``user`` creates a team of their own and so becomes its coach."""
    act_as(user)
    response = client.post("/api/teams", json={"name": "Team C", **body})
    assert response.status_code == 200, response.text
    return response.json()["team_id"]


def _assert_no_access_to(client, env, player_id):
    """The acting user can neither read nor change the record."""
    before = _player_file(env, player_id)
    assert client.get(f"/api/players/{player_id}").status_code == 403
    assert client.get(f"/api/players/{player_id}/teams").status_code == 403
    assert client.get(f"/api/players/{player_id}/games").status_code == 403
    assert client.put(f"/api/players/{player_id}",
                      json={"name": "Changed"}).status_code == 403
    assert client.post("/api/players",
                       json={"id": player_id, "name": "Changed"}).status_code == 403
    assert client.delete(f"/api/players/{player_id}").status_code == 403
    assert client.get(f"/api/players/{player_id}/erase-preview").status_code in (403, 404)
    assert client.post(f"/api/players/{player_id}/erase").status_code in (403, 404)
    assert _player_file(env, player_id) == before


# =============================================================================
# A roster entry for someone else's player
# =============================================================================

class TestAnotherTeamsPlayer:
    def test_a_new_team_does_not_keep_another_teams_player(self, client, env):
        own = _own_team(client, NEWCOMER, playerIds=[env["alice"]])

        assert _roster(own) == []
        assert _linked_teams(env["alice"]) == [env["team_a"]]
        _assert_no_access_to(client, env, env["alice"])

    def test_the_whole_of_another_roster_is_refused_not_just_one_entry(self, client, env):
        own = _own_team(client, NEWCOMER, playerIds=[env["alice"], env["bob"]])

        assert _roster(own) == []
        for player in (env["alice"], env["bob"]):
            _assert_no_access_to(client, env, player)

    def test_a_roster_update_cannot_add_another_teams_player(self, client, env):
        own = _own_team(client, COACH_B)

        put = client.put(f"/api/teams/{own}",
                         json={"name": "Team C", "playerIds": [env["alice"]]})
        assert put.status_code == 200
        assert put.json()["team"]["playerIds"] == []

        post = client.post("/api/teams",
                           json={"id": own, "name": "Team C", "playerIds": [env["bob"]]})
        assert post.status_code == 200
        assert post.json()["team"]["playerIds"] == []

        assert _roster(own) == []
        _assert_no_access_to(client, env, env["alice"])
        _assert_no_access_to(client, env, env["bob"])

    def test_an_existing_team_cannot_add_another_teams_player(self, client, env):
        act_as(COACH_B)
        response = client.put(
            f"/api/teams/{env['team_b']}",
            json={"name": "Team B", "playerIds": [env["charlie"], env["alice"]]})

        assert response.status_code == 200
        assert _roster(env["team_b"]) == [env["charlie"]]
        _assert_no_access_to(client, env, env["alice"])

    def test_the_rest_of_the_write_still_lands(self, client, env):
        act_as(COACH_B)
        response = client.put(
            f"/api/teams/{env['team_b']}",
            json={"name": "Team B renamed", "playerIds": [env["alice"], env["charlie"]],
                  "lines": [{"name": "O", "players": ["Charlie"]}]})

        assert response.status_code == 200
        stored = response.json()["team"]
        assert stored["name"] == "Team B renamed"
        assert stored["lines"] == [{"name": "O", "players": ["Charlie"]}]
        assert stored["playerIds"] == [env["charlie"]]

    def test_the_refused_player_is_in_none_of_the_callers_listings(self, client, env):
        own = _own_team(client, NEWCOMER, playerIds=[env["alice"], env["bob"]])

        on_team = client.get(f"/api/teams/{own}/players").json()
        assert on_team["players"] == []
        everyone = client.get("/api/players").json()
        assert everyone["players"] == []

    def test_a_teamless_player_cannot_be_adopted_by_someone_who_did_not_create_it(
            self, client, env):
        """Off every roster, a record belongs to whoever created it."""
        act_as(COACH_A)
        client.put(f"/api/teams/{env['team_a']}",
                   json={"name": "Team A", "playerIds": [env["bob"]]})
        assert _linked_teams(env["alice"]) == []

        own = _own_team(client, NEWCOMER, playerIds=[env["alice"]])
        assert _roster(own) == []
        _assert_no_access_to(client, env, env["alice"])

    def test_a_viewer_of_the_team_gains_nothing_by_starting_a_team(self, client, env):
        """Reading a player does not carry the right to list them elsewhere."""
        own = _own_team(client, VIEWER_A, playerIds=[env["alice"]])

        assert _roster(own) == []
        assert client.put(f"/api/players/{env['alice']}",
                          json={"name": "Changed"}).status_code == 403
        assert _player_file(env, env["alice"])["name"] == "Alice"


# =============================================================================
# A roster entry made before the player's record exists
# =============================================================================

class TestEntryBeforeTheRecord:
    NEW_ID = "Dana-d4d4"

    def test_it_ends_when_a_coach_of_another_team_creates_the_player(self, client, env):
        own = _own_team(client, NEWCOMER, playerIds=[self.NEW_ID])
        assert _roster(own) == [self.NEW_ID]

        act_as(COACH_A)
        created = client.post("/api/players", json={
            "id": self.NEW_ID, "name": "Dana", "teamId": env["team_a"]})
        assert created.status_code == 200
        assert created.json()["status"] == "created"

        assert _roster(own) == []
        assert _linked_teams(self.NEW_ID) == [env["team_a"]]
        act_as(NEWCOMER)
        _assert_no_access_to(client, env, self.NEW_ID)

    def test_it_ends_for_a_client_that_names_no_team(self, client, env):
        """Older clients create the player first and roster them afterwards."""
        own = _own_team(client, NEWCOMER, playerIds=[self.NEW_ID])

        act_as(COACH_A)
        created = client.post("/api/players", json={"id": self.NEW_ID, "name": "Dana"})
        assert created.status_code == 200

        assert _roster(own) == []
        assert _linked_teams(self.NEW_ID) == []
        act_as(NEWCOMER)
        _assert_no_access_to(client, env, self.NEW_ID)

        # ... and the creator can still roster the player.
        act_as(COACH_A)
        client.put(f"/api/teams/{env['team_a']}", json={
            "name": "Team A", "playerIds": [env["alice"], env["bob"], self.NEW_ID]})
        assert self.NEW_ID in _roster(env["team_a"])

    @pytest.mark.parametrize("role", ["viewer", "statkeeper"])
    def test_it_ends_on_a_team_where_the_creator_is_no_coach(self, client, env, role):
        from storage import membership_storage
        own = _own_team(client, NEWCOMER, playerIds=[self.NEW_ID])
        membership_storage.create_membership(own, COACH_A["id"], role)

        act_as(COACH_A)
        assert client.post("/api/players",
                           json={"id": self.NEW_ID, "name": "Dana"}).status_code == 200

        assert _roster(own) == []
        assert _linked_teams(self.NEW_ID) == []

    def test_what_a_team_remembers_of_it_ends_too_unless_the_creator_coaches_it(self, client, env):
        """...of a player of that ID, who was on the roster once and whose
        record is gone."""
        from storage import team_storage
        own = _own_team(client, NEWCOMER)
        for team in (own, env["team_a"]):
            team_storage.set_former_player_ids(team, [self.NEW_ID])

        act_as(COACH_A)
        assert client.post("/api/players",
                           json={"id": self.NEW_ID, "name": "Dana"}).status_code == 200

        assert team_storage.former_player_ids(own) == []
        assert team_storage.former_player_ids(env["team_a"]) == [self.NEW_ID]

    def test_a_link_left_in_the_index_does_not_survive_the_creation(self, client, env):
        """The index is a cache; a stale row must not outlive the check."""
        from storage import index_storage
        own = _own_team(client, NEWCOMER)
        index_storage.link_player_to_team(self.NEW_ID, own)

        act_as(COACH_A)
        client.post("/api/players", json={
            "id": self.NEW_ID, "name": "Dana", "teamId": env["team_a"]})

        assert _linked_teams(self.NEW_ID) == [env["team_a"]]
        act_as(NEWCOMER)
        assert client.get(f"/api/players/{self.NEW_ID}").status_code == 403

    def test_the_creators_own_entry_stays(self, client, env):
        """A team sync that lands before the player sync loses nothing."""
        act_as(COACH_A)
        client.put(f"/api/teams/{env['team_a']}", json={
            "name": "Team A", "playerIds": [env["alice"], env["bob"], self.NEW_ID]})
        assert self.NEW_ID in _roster(env["team_a"])

        created = client.post("/api/players", json={
            "id": self.NEW_ID, "name": "Dana", "teamId": env["team_a"]})
        assert created.status_code == 200

        assert _roster(env["team_a"]) == [env["alice"], env["bob"], self.NEW_ID]
        listed = client.get(f"/api/teams/{env['team_a']}/players").json()["players"]
        assert self.NEW_ID in [p["id"] for p in listed]

    def test_a_co_coach_creating_the_record_keeps_the_teams_entry(self, client, env):
        act_as(COACH_A)
        client.put(f"/api/teams/{env['team_a']}", json={
            "name": "Team A", "playerIds": [env["alice"], env["bob"], self.NEW_ID]})

        act_as(COACH_A2)
        assert client.post("/api/players",
                           json={"id": self.NEW_ID, "name": "Dana"}).status_code == 200

        assert self.NEW_ID in _roster(env["team_a"])

    def test_first_run_team_and_players_made_offline(self, client, env):
        """The order the app's queue produces for a brand-new coach: the
        player is refused while the team is unknown, the team arrives listing
        the player, and the retry of the player then succeeds."""
        team_id, player_id = "Team-D-dddd", "Eve-e5e5"
        act_as(NEWCOMER)

        early = client.post("/api/players", json={
            "id": player_id, "name": "Eve", "teamId": team_id})
        assert early.status_code == 403

        team = client.post("/api/teams", json={
            "id": team_id, "name": "Team D", "playerIds": [player_id], "lines": []})
        assert team.status_code == 200 and team.json()["status"] == "created"

        retry = client.post("/api/players", json={
            "id": player_id, "name": "Eve", "teamId": team_id})
        assert retry.status_code == 200 and retry.json()["status"] == "created"

        assert _roster(team_id) == [player_id]
        listed = client.get(f"/api/teams/{team_id}/players").json()["players"]
        assert [p["id"] for p in listed] == [player_id]
        assert client.get(f"/api/players/{player_id}").status_code == 200


# =============================================================================
# The writes a coach makes every day still work
# =============================================================================

class TestOrdinaryRosterWrites:
    def test_a_coach_adds_a_player_they_just_created(self, client, env):
        act_as(COACH_A)
        created = client.post("/api/players", json={
            "id": "Dana-d4d4", "name": "Dana", "teamId": env["team_a"]})
        assert created.status_code == 200

        response = client.post("/api/teams", json={
            "id": env["team_a"], "name": "Team A",
            "playerIds": [env["alice"], env["bob"], "Dana-d4d4"]})
        assert response.status_code == 200
        assert _roster(env["team_a"]) == [env["alice"], env["bob"], "Dana-d4d4"]

    @pytest.mark.parametrize("role", ["viewer", "statkeeper"])
    def test_only_its_coach_creates_a_player_for_a_team(self, client, env, role):
        """Somebody who is on it as something else does not, whatever team
        they coach themselves."""
        from storage import membership_storage, player_storage
        _own_team(client, NEWCOMER)
        membership_storage.create_membership(env["team_a"], NEWCOMER["id"], role)

        created = client.post("/api/players", json={
            "id": "Dana-d4d4", "name": "Dana", "teamId": env["team_a"]})

        assert created.status_code == 403
        assert not player_storage.player_exists("Dana-d4d4")

    def test_a_player_created_without_a_team_can_be_rostered_by_its_creator(
            self, client, env):
        act_as(COACH_A)
        client.post("/api/players", json={"id": "Dana-d4d4", "name": "Dana"})

        client.put(f"/api/teams/{env['team_a']}", json={
            "name": "Team A", "playerIds": [env["alice"], env["bob"], "Dana-d4d4"]})
        assert "Dana-d4d4" in _roster(env["team_a"])

    def test_resending_a_roster_keeps_every_entry_it_already_had(self, client, env):
        """Bob's record names no creator, and the roster is sent by the co-coach."""
        act_as(COACH_A2)
        response = client.put(f"/api/teams/{env['team_a']}", json={
            "name": "Team A", "playerIds": [env["bob"], env["alice"]]})

        assert response.status_code == 200
        assert _roster(env["team_a"]) == [env["bob"], env["alice"]]

    def test_a_coach_of_two_teams_lists_one_player_on_both(self, client, env):
        second = _own_team(client, COACH_A, playerIds=[env["alice"]])

        assert _roster(second) == [env["alice"]]
        assert _linked_teams(env["alice"]) == sorted([env["team_a"], second])

    def test_the_creator_puts_a_removed_player_back(self, client, env):
        act_as(COACH_A)
        client.put(f"/api/teams/{env['team_a']}",
                   json={"name": "Team A", "playerIds": [env["bob"]]})
        assert _roster(env["team_a"]) == [env["bob"]]

        client.put(f"/api/teams/{env['team_a']}",
                   json={"name": "Team A", "playerIds": [env["bob"], env["alice"]]})
        assert _roster(env["team_a"]) == [env["bob"], env["alice"]]

    def test_an_administrator_may_list_any_player(self, client, env):
        own = _own_team(client, ADMIN, playerIds=[env["alice"], env["charlie"]])
        assert _roster(own) == [env["alice"], env["charlie"]]

    def test_with_sign_in_switched_off_rosters_are_stored_as_sent(
            self, client, env, monkeypatch):
        """A development backend has no memberships to check against."""
        monkeypatch.setenv("BREAKSIDE_AUTH_REQUIRED", "false")
        act_as(NEWCOMER)
        response = client.post("/api/teams", json={
            "name": "Team C", "playerIds": [env["alice"], "Dana-d4d4"]})

        assert response.status_code == 200
        assert response.json()["team"]["playerIds"] == [env["alice"], "Dana-d4d4"]

    def test_removing_players_needs_nothing_special(self, client, env):
        act_as(COACH_A)
        response = client.put(f"/api/teams/{env['team_a']}",
                              json={"name": "Team A", "playerIds": []})
        assert response.status_code == 200
        assert _roster(env["team_a"]) == []
        assert _linked_teams(env["alice"]) == []


# =============================================================================
# What a roster may be
# =============================================================================

NOT_A_LIST = [{"Alice-7f3a": 1}, "Alice-7f3a", 5, True, 1.5]


def _team_file(env, team_id):
    return env["root"] / "teams" / f"{team_id}.json"


class TestTheShapeOfARoster:
    """A roster is a list of player IDs. The rule about who may add a player
    is applied entry by entry, so anything else is refused before it is
    looked at."""

    @pytest.mark.parametrize("roster", NOT_A_LIST, ids=repr)
    def test_an_update_with_a_roster_that_is_not_a_list_is_refused(self, client, env, roster):
        own = _own_team(client, NEWCOMER)
        before = _team_file(env, own).read_bytes()

        response = client.put(f"/api/teams/{own}", json={"name": "Team C", "playerIds": roster})

        assert response.status_code == 400
        assert _team_file(env, own).read_bytes() == before
        _assert_no_access_to(client, env, env["alice"])
        assert client.get(f"/api/teams/{own}/players").json()["players"] == []

    @pytest.mark.parametrize("roster", NOT_A_LIST, ids=repr)
    def test_the_sync_upsert_refuses_it_too(self, client, env, roster):
        own = _own_team(client, NEWCOMER)
        before = _team_file(env, own).read_bytes()

        response = client.post("/api/teams", json={
            "id": own, "name": "Team C", "playerIds": roster})

        assert response.status_code == 400
        assert _team_file(env, own).read_bytes() == before

    @pytest.mark.parametrize("roster", NOT_A_LIST, ids=repr)
    @pytest.mark.parametrize("team_id", [None, "Team-C-cccc"])
    def test_no_team_is_created_with_one(self, client, env, roster, team_id):
        before = sorted(path.name for path in (env["root"] / "teams").iterdir())
        body = {"name": "Team C", "playerIds": roster}
        if team_id:
            body["id"] = team_id

        act_as(NEWCOMER)
        response = client.post("/api/teams", json=body)

        assert response.status_code == 400
        assert sorted(path.name for path in (env["root"] / "teams").iterdir()) == before

    @pytest.mark.parametrize("roster", NOT_A_LIST, ids=repr)
    def test_an_administrator_is_refused_as_well(self, client, env, roster):
        act_as(ADMIN)
        before = _team_file(env, env["team_a"]).read_bytes()
        response = client.put(f"/api/teams/{env['team_a']}",
                              json={"name": "Team A", "playerIds": roster})
        assert response.status_code == 400
        assert _team_file(env, env["team_a"]).read_bytes() == before

    def test_no_roster_in_the_request_is_an_empty_one(self, client, env):
        act_as(COACH_A)
        response = client.put(f"/api/teams/{env['team_a']}",
                              json={"name": "Team A", "playerIds": None})
        assert response.status_code == 200
        assert _roster(env["team_a"]) == []

    def test_entries_that_are_not_player_ids_are_left_out(self, client, env):
        act_as(COACH_A)
        response = client.put(f"/api/teams/{env['team_a']}", json={
            "name": "Team A",
            "playerIds": [env["alice"], "./Dana-d4d4", "", 7, None, {"a": 1}, ["x"],
                          "a/b", "Dana d4d4", "..", env["bob"]]})

        assert response.status_code == 200
        assert _roster(env["team_a"]) == [env["alice"], env["bob"]]
        assert response.json()["team"]["playerIds"] == [env["alice"], env["bob"]]

    def test_another_spelling_of_an_id_gives_no_way_to_a_record_made_later(self, client, env):
        """An entry that only resembles an ID is not kept until the ID has a
        record."""
        own = _own_team(client, NEWCOMER, playerIds=["./Dana-d4d4", "Dana-d4d4/"])
        assert _roster(own) == []

        act_as(COACH_A)
        assert client.post("/api/players", json={
            "id": "Dana-d4d4", "name": "Dana", "teamId": env["team_a"]}).status_code == 200

        act_as(NEWCOMER)
        _assert_no_access_to(client, env, "Dana-d4d4")
        assert client.get(f"/api/teams/{own}/players").json()["players"] == []

    def test_a_player_listed_twice_is_stored_once(self, client, env):
        act_as(COACH_A)
        client.put(f"/api/teams/{env['team_a']}", json={
            "name": "Team A", "playerIds": [env["alice"], env["bob"], env["alice"]]})
        assert _roster(env["team_a"]) == [env["alice"], env["bob"]]

    def test_a_roster_has_a_longest_length(self, client, env):
        from routers import teams as teams_router

        longest = teams_router.MAX_ROSTER_ENTRIES
        assert 100 <= longest <= 1000
        act_as(COACH_A)
        full = [env["alice"], env["bob"]] + [f"Nobody-{n:04x}" for n in range(longest - 2)]

        response = client.put(f"/api/teams/{env['team_a']}",
                              json={"name": "Team A", "playerIds": full})
        assert response.status_code == 200
        assert len(_roster(env["team_a"])) == longest

        before = _team_file(env, env["team_a"]).read_bytes()
        response = client.put(f"/api/teams/{env['team_a']}",
                              json={"name": "Team A", "playerIds": full + ["Nobody-ffff"]})
        assert response.status_code == 400
        assert _team_file(env, env["team_a"]).read_bytes() == before

    def test_the_answer_names_what_was_left_off(self, client, env):
        own = _own_team(client, NEWCOMER)
        response = client.put(f"/api/teams/{own}", json={
            "name": "Team C", "playerIds": [env["alice"], "Dana-d4d4"]})

        assert response.status_code == 200
        assert response.json()["droppedPlayerIds"] == [env["alice"]]

    def test_an_answer_with_nothing_left_off_says_nothing_of_it(self, client, env):
        act_as(COACH_A)
        response = client.put(f"/api/teams/{env['team_a']}", json={
            "name": "Team A", "playerIds": [env["alice"], env["bob"]]})
        assert "droppedPlayerIds" not in response.json()


ODD_STORED_ROSTERS = [5, True, 1.5, "Alice-7f3a", {"Alice-7f3a": 1}, [["x"]],
                      [1, None, {}], [["Alice-7f3a"]], None]


class TestAStoredRosterOfAnyShape:
    """A team file whose roster is not a list of IDs (written by an older
    server, or by hand) is read as a team with no players. It must not stop
    anybody else's work."""

    @pytest.fixture
    def odd(self, env, request):
        from storage import membership_storage

        path = env["root"] / "teams" / "Odd-0dd0.json"
        path.write_text(json.dumps({
            "id": "Odd-0dd0", "name": "Odd", "playerIds": request.param, "lines": []}))
        membership_storage.create_membership("Odd-0dd0", NEWCOMER["id"], "coach")
        return "Odd-0dd0"

    @pytest.mark.parametrize("odd", ODD_STORED_ROSTERS, ids=repr, indirect=True)
    def test_players_can_still_be_created(self, client, env, odd):
        act_as(COACH_A)
        response = client.post("/api/players", json={
            "id": "Dana-d4d4", "name": "Dana", "teamId": env["team_a"]})
        assert response.status_code == 200, response.text
        assert client.post("/api/players", json={"name": "Eve"}).status_code == 200

    @pytest.mark.parametrize("odd", ODD_STORED_ROSTERS, ids=repr, indirect=True)
    def test_the_index_can_still_be_rebuilt(self, client, env, odd):
        from storage import index_storage

        index = index_storage.rebuild_index()
        assert all(isinstance(player, str) for player in index["playerTeams"])
        assert "Odd-0dd0" not in {team for teams in index["playerTeams"].values()
                                  for team in teams}
        assert _linked_teams(env["alice"]) == [env["team_a"]]

    @pytest.mark.parametrize("odd", ODD_STORED_ROSTERS, ids=repr, indirect=True)
    def test_it_gives_its_members_nobody(self, client, env, odd):
        act_as(NEWCOMER)
        assert client.get(f"/api/teams/{odd}/players").json()["players"] == []
        _assert_no_access_to(client, env, env["alice"])
        assert client.get("/api/players").json()["players"] == []

    @pytest.mark.parametrize("odd", ODD_STORED_ROSTERS, ids=repr, indirect=True)
    def test_its_coach_can_send_a_proper_roster(self, client, env, odd):
        """...and what the odd one named is not taken for a roster the team
        already had."""
        act_as(NEWCOMER)
        response = client.put(f"/api/teams/{odd}", json={
            "name": "Odd", "playerIds": [env["alice"], "Dana-d4d4"]})
        assert response.status_code == 200
        assert _roster(odd) == ["Dana-d4d4"]

    @pytest.mark.parametrize("odd", ODD_STORED_ROSTERS, ids=repr, indirect=True)
    def test_another_teams_write_goes_through(self, client, env, odd):
        act_as(COACH_A)
        response = client.put(f"/api/teams/{env['team_a']}",
                              json={"name": "Team A", "playerIds": [env["alice"]]})
        assert response.status_code == 200
        assert _linked_teams(env["bob"]) == []

    @pytest.mark.parametrize("roster", [5, "Alice-7f3a", {"Alice-7f3a": 1}, [["x"]], [1, None]],
                             ids=repr)
    def test_storage_itself_never_writes_such_a_roster(self, env, roster):
        from storage import team_storage

        created = team_storage.save_team({"name": "Team D", "playerIds": roster})
        assert json.loads(_team_file(env, created).read_text())["playerIds"] == []

        team_storage.update_team(env["team_a"], {"name": "Team A", "playerIds": roster})
        assert json.loads(_team_file(env, env["team_a"]).read_text())["playerIds"] == []


# =============================================================================
# Putting a player back
# =============================================================================

class TestPuttingAPlayerBack:
    """Two coaches, two devices: one sends a roster without a player the
    other still has. Whoever coaches the team can put that player back, not
    only the coach who first created the record."""

    def _drop(self, client, env, *kept):
        act_as(COACH_A)
        assert client.put(f"/api/teams/{env['team_a']}", json={
            "name": "Team A", "playerIds": list(kept)}).status_code == 200
        assert _roster(env["team_a"]) == list(kept)

    def test_a_co_coach_puts_back_a_player_another_device_dropped(self, client, env):
        self._drop(client, env, env["bob"])

        act_as(COACH_A2)
        response = client.put(f"/api/teams/{env['team_a']}", json={
            "name": "Team A", "playerIds": [env["bob"], env["alice"]]})

        assert response.status_code == 200
        assert "droppedPlayerIds" not in response.json()
        assert _roster(env["team_a"]) == [env["bob"], env["alice"]]
        assert client.get(f"/api/players/{env['alice']}").status_code == 200

    def test_the_same_for_a_record_that_names_no_creator(self, client, env):
        self._drop(client, env, env["alice"])

        act_as(COACH_A2)
        client.put(f"/api/teams/{env['team_a']}", json={
            "name": "Team A", "playerIds": [env["alice"], env["bob"]]})
        assert _roster(env["team_a"]) == [env["alice"], env["bob"]]

    def test_and_through_the_sync_upsert(self, client, env):
        self._drop(client, env)

        act_as(COACH_A2)
        client.post("/api/teams", json={
            "id": env["team_a"], "name": "Team A", "playerIds": [env["alice"], env["bob"]]})
        assert _roster(env["team_a"]) == [env["alice"], env["bob"]]

    def test_it_still_works_many_writes_later(self, client, env):
        self._drop(client, env, env["bob"])
        for name in ("Team A", "Team A!", "Team A"):
            act_as(COACH_A)
            client.put(f"/api/teams/{env['team_a']}",
                       json={"name": name, "playerIds": [env["bob"]]})

        act_as(COACH_A2)
        client.put(f"/api/teams/{env['team_a']}", json={
            "name": "Team A", "playerIds": [env["bob"], env["alice"]]})
        assert _roster(env["team_a"]) == [env["bob"], env["alice"]]

    def test_what_a_team_once_listed_is_the_servers_to_say(self, client, env):
        """A request cannot claim that its team once listed a player."""
        own = _own_team(client, NEWCOMER, formerPlayerIds=[env["alice"]])
        for _ in range(2):
            response = client.put(f"/api/teams/{own}", json={
                "name": "Team C", "playerIds": [env["alice"]],
                "formerPlayerIds": [env["alice"]]})
            assert response.status_code == 200
            assert _roster(own) == []
        client.post("/api/teams", json={
            "id": own, "name": "Team C", "playerIds": [env["alice"]],
            "formerPlayerIds": [env["alice"]]})
        assert _roster(own) == []
        _assert_no_access_to(client, env, env["alice"])

    def test_the_list_is_not_part_of_what_the_api_returns(self, client, env):
        self._drop(client, env, env["bob"])

        act_as(VIEWER_A)
        assert env["alice"] not in client.get(f"/api/teams/{env['team_a']}").text
        assert env["alice"] not in client.get("/api/teams").text
        act_as(COACH_A)
        response = client.put(f"/api/teams/{env['team_a']}",
                              json={"name": "Team A", "playerIds": [env["bob"]]})
        assert env["alice"] not in response.text

    def test_an_entry_made_before_the_record_is_not_remembered(self, client, env):
        """Listed while the ID had no record, taken off again, and then the
        record is created by another team's coach: nothing of the entry is
        left to come back through."""
        own = _own_team(client, NEWCOMER, playerIds=["Dana-d4d4"])
        assert _roster(own) == ["Dana-d4d4"]
        client.put(f"/api/teams/{own}", json={"name": "Team C", "playerIds": []})

        act_as(COACH_A)
        client.post("/api/players", json={
            "id": "Dana-d4d4", "name": "Dana", "teamId": env["team_a"]})

        act_as(NEWCOMER)
        response = client.put(f"/api/teams/{own}",
                              json={"name": "Team C", "playerIds": ["Dana-d4d4"]})
        assert response.status_code == 200
        assert _roster(own) == []
        _assert_no_access_to(client, env, "Dana-d4d4")

    def test_nor_one_that_ended_when_the_record_was_created(self, client, env):
        own = _own_team(client, NEWCOMER, playerIds=["Dana-d4d4"])
        act_as(COACH_A)
        client.post("/api/players", json={
            "id": "Dana-d4d4", "name": "Dana", "teamId": env["team_a"]})
        assert _roster(own) == []

        act_as(NEWCOMER)
        client.put(f"/api/teams/{own}", json={"name": "Team C", "playerIds": ["Dana-d4d4"]})
        assert _roster(own) == []

    def test_a_record_made_again_under_an_old_id_owes_nothing_to_the_old_team(
            self, client, env):
        """Charlie leaves Team B's roster and the record is deleted. The ID is
        free again; whoever creates a player under it next has a new record,
        and Team B's memory of the old one is not a way in."""
        act_as(COACH_B)
        client.put(f"/api/teams/{env['team_b']}", json={"name": "Team B", "playerIds": []})
        assert client.delete(f"/api/players/{env['charlie']}").status_code == 200

        act_as(COACH_A)
        assert client.post("/api/players", json={
            "id": env["charlie"], "name": "Charlie", "teamId": env["team_a"]}).status_code == 200

        act_as(COACH_B)
        client.put(f"/api/teams/{env['team_b']}",
                   json={"name": "Team B", "playerIds": [env["charlie"]]})
        assert _roster(env["team_b"]) == []
        _assert_no_access_to(client, env, env["charlie"])

    def test_an_erased_player_is_not_remembered(self, client, env):
        self._drop(client, env, env["bob"])
        act_as(COACH_A)
        assert client.post(f"/api/players/{env['alice']}/erase").status_code == 200

        assert env["alice"] not in _team_file(env, env["team_a"]).read_text()

    def test_a_player_back_on_the_roster_is_no_longer_a_former_one(self, client, env):
        from storage import team_storage

        self._drop(client, env, env["bob"])
        assert team_storage.former_player_ids(env["team_a"]) == [env["alice"]]

        act_as(COACH_A2)
        client.put(f"/api/teams/{env['team_a']}", json={
            "name": "Team A", "playerIds": [env["bob"], env["alice"]]})
        assert team_storage.former_player_ids(env["team_a"]) == []

    def test_only_so_many_are_remembered(self, client, env):
        from storage import player_storage, team_storage

        limit = team_storage.MAX_FORMER_PLAYERS
        made = [player_storage.save_player({"name": "Nora", "createdBy": COACH_A["id"]},
                                           f"Nora-{n:04x}") for n in range(limit + 5)]
        act_as(COACH_A)
        for start in range(0, len(made), 100):
            client.put(f"/api/teams/{env['team_a']}",
                       json={"name": "Team A", "playerIds": made[start:start + 100]})
        client.put(f"/api/teams/{env['team_a']}", json={"name": "Team A", "playerIds": []})

        remembered = team_storage.former_player_ids(env["team_a"])
        assert len(remembered) == limit
        assert remembered[-1] == made[-1]          # the latest are the ones kept


class TestARecordCreatedByAnAdministrator:
    def test_ends_an_earlier_entry_on_a_team_they_do_not_coach(self, client, env):
        """Who creates the record makes no difference to a roster that listed
        the ID before there was one."""
        own = _own_team(client, NEWCOMER, playerIds=["Dana-d4d4"])

        act_as(ADMIN)
        assert client.post("/api/players", json={"id": "Dana-d4d4", "name": "Dana"}).status_code == 200

        assert _roster(own) == []
        act_as(NEWCOMER)
        _assert_no_access_to(client, env, "Dana-d4d4")

    def test_keeps_the_entry_on_the_team_the_record_is_made_for(self, client, env):
        act_as(COACH_A)
        client.put(f"/api/teams/{env['team_a']}", json={
            "name": "Team A", "playerIds": [env["alice"], env["bob"], "Dana-d4d4"]})

        act_as(ADMIN)
        assert client.post("/api/players", json={
            "id": "Dana-d4d4", "name": "Dana", "teamId": env["team_a"]}).status_code == 200

        assert "Dana-d4d4" in _roster(env["team_a"])
        assert _linked_teams("Dana-d4d4") == [env["team_a"]]


# =============================================================================
# Writes to the player record itself
# =============================================================================

class TestPlayerRecordWrites:
    def test_an_update_cannot_change_who_created_the_record(self, client, env):
        act_as(COACH_A2)
        response = client.put(f"/api/players/{env['alice']}", json={
            "name": "Alice", "createdBy": COACH_A2["id"]})

        assert response.status_code == 200
        assert _player_file(env, env["alice"])["createdBy"] == COACH_A["id"]
        assert response.json()["player"]["createdBy"] == COACH_A["id"]

    def test_an_update_that_names_no_creator_keeps_the_stored_one(self, client, env):
        act_as(COACH_A2)
        client.put(f"/api/players/{env['alice']}", json={"name": "Alice", "number": "8"})

        stored = _player_file(env, env["alice"])
        assert stored["number"] == "8"
        assert stored["createdBy"] == COACH_A["id"]

    def test_an_update_cannot_give_an_old_record_a_creator(self, client, env):
        act_as(COACH_A2)
        client.put(f"/api/players/{env['bob']}", json={
            "name": "Bob", "createdBy": COACH_A2["id"]})

        assert "createdBy" not in _player_file(env, env["bob"])

    def test_the_sync_upsert_cannot_change_the_creator_either(self, client, env):
        act_as(COACH_A2)
        client.post("/api/players", json={
            "id": env["alice"], "name": "Alice", "createdBy": COACH_A2["id"]})

        assert _player_file(env, env["alice"])["createdBy"] == COACH_A["id"]

    def test_the_sync_upsert_cannot_link_a_player_to_a_team_the_caller_does_not_coach(
            self, client, env):
        act_as(COACH_A)
        response = client.post("/api/players", json={
            "id": env["alice"], "name": "Alice", "teamId": env["team_b"]})

        assert response.status_code == 403
        assert _linked_teams(env["alice"]) == [env["team_a"]]
        act_as(COACH_B)
        assert client.get(f"/api/players/{env['alice']}").status_code == 403

    def test_the_sync_upsert_still_links_to_a_team_the_caller_coaches(self, client, env):
        act_as(COACH_A)
        response = client.post("/api/players", json={
            "id": env["alice"], "name": "Alice", "teamId": env["team_a"]})

        assert response.status_code == 200
        assert response.json()["status"] == "updated"
        assert _linked_teams(env["alice"]) == [env["team_a"]]


# =============================================================================
# GET /api/players/{id}/teams
# =============================================================================

class TestPlayerTeamsListing:
    @pytest.fixture
    def shared(self, client, env):
        """Alice is on Team A and on a second team that coach A also runs."""
        second = _own_team(client, COACH_A, playerIds=[env["alice"]])
        return second

    def test_a_member_sees_only_the_teams_they_belong_to(self, client, env, shared):
        act_as(VIEWER_A)
        body = client.get(f"/api/players/{env['alice']}/teams").json()

        assert [t["id"] for t in body["teams"]] == [env["team_a"]]
        assert body["count"] == 1

    def test_a_coach_of_both_sees_both(self, client, env, shared):
        act_as(COACH_A)
        body = client.get(f"/api/players/{env['alice']}/teams").json()

        assert sorted(t["id"] for t in body["teams"]) == sorted([env["team_a"], shared])

    def test_an_administrator_sees_both(self, client, env, shared):
        act_as(ADMIN)
        body = client.get(f"/api/players/{env['alice']}/teams").json()

        assert sorted(t["id"] for t in body["teams"]) == sorted([env["team_a"], shared])
