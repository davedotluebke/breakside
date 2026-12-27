"""
Who may erase a player, how far an erasure reaches, and what it remembers.

Erasing a player rewrites every stored document that mentions them, backups
included, and cannot be undone. So it asks more than editing does: the caller
has to coach every team whose roster, games, events or email lists hold the
player. A player with no record of their own (a pickup player, or one whose
record was deleted) belongs to the teams whose documents mention them, and a
coach erases them from their own teams only.

What an erasure remembers is scoped the same way. The ID is refused everywhere
afterwards; the display names are matched only in the documents of the teams
the player was on, and never where a document holds an ID.

Run: pytest breakside_server/test_erasure_scope.py
"""
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import act_as

COACH_A = {"id": "scope-coach-a", "email": "coach-a@test", "role": "authenticated"}
COACH_B = {"id": "scope-coach-b", "email": "coach-b@test", "role": "authenticated"}
COACH_BOTH = {"id": "scope-coach-both", "email": "coach-both@test", "role": "authenticated"}
VIEWER_A = {"id": "scope-viewer-a", "email": "viewer-a@test", "role": "authenticated"}
NEWCOMER = {"id": "scope-newcomer", "email": "newcomer@test", "role": "authenticated"}
NOBODY = {"id": "scope-nobody", "email": "nobody@test", "role": "authenticated"}
ADMIN = {"id": "scope-admin", "email": "admin@test", "role": "authenticated"}

TEAM_A = "Team-A-aaaa"
TEAM_B = "Team-B-bbbb"
GAME_A = "2026-10-03_Team-A_vs_Team-F_1791000000001"
GAME_B = "2026-10-04_Team-B_vs_Team-G_1791000000002"
EVENT_A = "Fall-Cup-e1e1"

ALICE = {"id": "Alice-7f3a", "name": "Alice Example", "nickname": "Ace"}
BOB = {"id": "Bob-1a2b", "name": "Bob", "nickname": ""}
CHARLIE = {"id": "Charlie-c3c3", "name": "Charlie", "nickname": "Chaz"}   # on both teams
DANA = {"id": "Dana-d4d4", "name": "Dana", "nickname": ""}                # team B
HANK = {"id": "Hank-h4h4", "name": "Hank", "nickname": "Hawk"}           # record deleted, team B
PAT = {"id": "Pat-p1p1", "name": "Pat", "nickname": ""}                  # pickup, team A
GUARDIAN_EMAIL = "pats.parent@example.test"


# =============================================================================
# Looking at the disk
# =============================================================================

def _forms(value):
    raw = value.encode("utf-8")
    return {raw, json.dumps(value)[1:-1].encode("utf-8")}


def files_mentioning(root, value, under=None):
    """Stored files whose bytes contain ``value`` (the deny-list holds only
    digests, so it never counts)."""
    base = Path(root) / under if under else Path(root)
    hits = []
    for path in sorted(base.rglob("*")):
        if path.is_file() and path.name != "erased.json":
            blob = path.read_bytes()
            if any(form in blob for form in _forms(value)):
                hits.append(str(path.relative_to(root)))
    return hits


def tree(root):
    """Every file's bytes, to prove a refused request changed nothing."""
    return {str(p.relative_to(root)): p.read_bytes()
            for p in sorted(Path(root).rglob("*")) if p.is_file()}


def stored_game(game_id):
    from storage import get_game_current
    return get_game_current(game_id)


def stored_team(team_id):
    from storage import get_team
    return get_team(team_id)


def deny_list(root):
    path = Path(root) / "erased.json"
    return json.loads(path.read_text()) if path.exists() else None


# =============================================================================
# Documents
# =============================================================================

def snapshot_entry(player, number="1"):
    return {"id": player["id"], "name": player["name"],
            "nickname": player.get("nickname", ""), "number": number, "gender": "FMP"}


def shown_as(player):
    """What the app writes where it stores a display name."""
    return player.get("nickname") or player["name"]


def game_document(game_id, team_id, players, *, with_snapshot=True, id_lineups=False):
    """A game the way the app stores one: a roster snapshot with IDs, events
    that carry an ID and a name, and lineups that hold display names (or IDs,
    as older data does, with ``id_lineups``)."""
    lineup = [p["id"] if id_lineups else shown_as(p) for p in players]
    first, second = players[0], players[1]
    document = {
        "id": game_id,
        "teamId": team_id,
        "team": team_id,
        "opponent": "Team F",
        "scores": {"team": 1, "opponent": 0},
        "gameStartTimestamp": "2026-10-03T10:00:00",
        "gameEndTimestamp": None,
        "pendingNextLine": {
            "oLine": list(lineup), "dLine": [], "odLine": [], "odOnDeckLine": [],
            "lineupReadyBy": None, "lineCoachViewing": "od",
        },
        "points": [{
            "players": list(lineup),
            "substitutedOutPlayers": [], "substitutedInPlayers": [],
            "startingPosition": "offense", "winner": "team",
            "possessions": [{"offensive": True, "events": [
                {"type": "Throw", "thrower": shown_as(first), "throwerId": first["id"],
                 "receiver": shown_as(second), "receiverId": second["id"],
                 "score_flag": True},
            ]}],
        }],
    }
    if with_snapshot:
        document["rosterSnapshot"] = {
            "capturedAt": "2026-10-03T09:59:00",
            "players": [snapshot_entry(p, str(i + 1)) for i, p in enumerate(players)],
        }
    return document


def save_game(document, versions=2):
    from storage import game_storage
    for _ in range(versions):
        game_storage.save_game_version(document["id"], json.loads(json.dumps(document)))


@pytest.fixture
def world(isolated_data):
    """Two teams that share one player.

    Team A (coach A; one viewer): Alice, Bob, Charlie. Its game credits all
    three and a pickup player, Pat, who is on its event roster and its event
    email list (with a guardian) and has no player record.

    Team B (coach B): Charlie and Dana, and in its game Hank, whose record
    was deleted while the roster and the game still name him.

    COACH_BOTH coaches both teams. NEWCOMER and NOBODY belong to nothing.
    """
    from storage import (
        event_storage, index_storage, mail_storage, membership_storage,
        player_storage, team_storage, user_storage,
    )

    for player, creator in ((ALICE, COACH_A), (BOB, COACH_A), (CHARLIE, COACH_BOTH),
                            (DANA, COACH_B), (HANK, COACH_B)):
        player_storage.save_player(
            {"name": player["name"], "nickname": player["nickname"], "number": "9",
             "createdBy": creator["id"]}, player["id"])

    team_storage.save_team({
        "name": "Team A", "playerIds": [ALICE["id"], BOB["id"], CHARLIE["id"]],
        "lines": [{"name": "O", "players": ["Ace", "Bob", "Chaz"]}],
    }, TEAM_A)
    team_storage.save_team({
        "name": "Team B", "playerIds": [CHARLIE["id"], DANA["id"], HANK["id"]],
        "lines": [{"name": "D", "players": ["Chaz", "Dana", "Hawk"]}],
    }, TEAM_B)

    event_storage.save_event({
        "name": "Fall Cup", "teamId": TEAM_A,
        "roster": {
            "playerIds": [ALICE["id"], BOB["id"], CHARLIE["id"]],
            "pickupPlayers": [{"id": PAT["id"], "name": PAT["name"],
                               "gender": "MMP", "number": "44"}],
        },
    }, EVENT_A)

    save_game(game_document(GAME_A, TEAM_A, [ALICE, BOB, CHARLIE, PAT]))
    save_game(game_document(GAME_B, TEAM_B, [CHARLIE, DANA, HANK]))
    player_storage.delete_player(HANK["id"])

    mail_storage.create_mail_directory(TEAM_A, "teama", "Team A")
    mail_event = mail_storage.add_mail_event(
        TEAM_A, {"slug": "fallcup", "name": "Fall Cup", "eventId": EVENT_A,
                 "playerIds": [ALICE["id"], PAT["id"]]})
    mail_storage.add_mail_event_contact(TEAM_A, mail_event["id"], {
        "kind": "player", "name": PAT["name"], "playerIds": [PAT["id"]]})
    mail_storage.add_mail_event_contact(TEAM_A, mail_event["id"], {
        "kind": "guardian", "name": "Parents of Pat", "emails": [GUARDIAN_EMAIL],
        "playerIds": [PAT["id"]]})
    mail_storage.create_mail_directory(TEAM_B, "teamb", "Team B")
    mail_storage.add_mail_contact(TEAM_B, {
        "kind": "player", "name": CHARLIE["name"], "playerIds": [CHARLIE["id"]],
        "alias": "charlie"})
    mail_storage.add_mail_contact(TEAM_B, {
        "kind": "guardian", "name": "Parent of Charlie",
        "emails": ["charlies.parent@example.test"], "playerIds": [CHARLIE["id"]]})

    membership_storage.create_membership(TEAM_A, COACH_A["id"], "coach")
    membership_storage.create_membership(TEAM_A, VIEWER_A["id"], "viewer")
    membership_storage.create_membership(TEAM_B, COACH_B["id"], "coach")
    membership_storage.create_membership(TEAM_A, COACH_BOTH["id"], "coach")
    membership_storage.create_membership(TEAM_B, COACH_BOTH["id"], "coach")
    user_storage.save_user({"id": ADMIN["id"], "email": ADMIN["email"], "isAdmin": True})
    index_storage.rebuild_index()
    return {"root": isolated_data, "mail_event": mail_event["id"]}


@pytest.fixture
def client(world):
    from main import app
    yield TestClient(app)
    app.dependency_overrides.clear()


def own_team(client, user, name="Team C", **body):
    """``user`` starts a team of their own and so becomes a coach."""
    act_as(user)
    response = client.post("/api/teams", json={"name": name, **body})
    assert response.status_code == 200, response.text
    return response.json()["team_id"]


def own_player(client, user, team_id, player_id, name, nickname=""):
    """``user`` creates a player on their own team and rosters them."""
    act_as(user)
    created = client.post("/api/players", json={
        "id": player_id, "name": name, "nickname": nickname, "teamId": team_id})
    assert created.status_code == 200, created.text
    roster = stored_team(team_id)["playerIds"] + [player_id]
    listed = client.put(f"/api/teams/{team_id}",
                        json={"name": stored_team(team_id)["name"], "playerIds": roster})
    assert listed.status_code == 200, listed.text
    assert player_id in stored_team(team_id)["playerIds"]


# =============================================================================
# A player on more than one team
# =============================================================================

class TestPlayerOnSeveralTeams:
    def test_a_coach_of_one_team_cannot_erase_them(self, client, world):
        before = tree(world["root"])
        act_as(COACH_A)

        response = client.post(f"/api/players/{CHARLIE['id']}/erase")

        assert response.status_code == 409
        assert tree(world["root"]) == before

    def test_the_preview_refuses_the_same_way_and_counts_nothing(self, client, world):
        before = tree(world["root"])
        act_as(COACH_A)

        response = client.get(f"/api/players/{CHARLIE['id']}/erase-preview")

        assert response.status_code == 409
        body = response.json()
        assert set(body) == {"detail"}
        assert "1 other team" in body["detail"]
        assert TEAM_B not in body["detail"]
        assert tree(world["root"]) == before

    def test_the_other_teams_coach_is_refused_too(self, client, world):
        act_as(COACH_B)
        assert client.post(f"/api/players/{CHARLIE['id']}/erase").status_code == 409

    def test_a_coach_of_every_team_may(self, client, world):
        act_as(COACH_BOTH)
        response = client.post(f"/api/players/{CHARLIE['id']}/erase")

        assert response.status_code == 200
        counts = response.json()["erased"]
        assert counts["players"] == 1 and counts["rosters"] == 2 and counts["games"] == 2
        for value in (CHARLIE["id"], CHARLIE["name"], CHARLIE["nickname"]):
            assert files_mentioning(world["root"], value) == []

    def test_an_administrator_may(self, client, world):
        act_as(ADMIN)
        assert client.post(f"/api/players/{CHARLIE['id']}/erase").status_code == 200
        assert files_mentioning(world["root"], CHARLIE["id"]) == []

    def test_a_game_of_another_team_counts_even_without_a_roster_entry(self, client, world):
        """Off team B's roster, Charlie is still in team B's game history."""
        act_as(COACH_B)
        client.put(f"/api/teams/{TEAM_B}",
                   json={"name": "Team B", "playerIds": [DANA["id"], HANK["id"]]})
        before = tree(world["root"])

        act_as(COACH_A)
        assert client.get(f"/api/players/{CHARLIE['id']}/erase-preview").status_code == 409
        assert client.post(f"/api/players/{CHARLIE['id']}/erase").status_code == 409
        assert tree(world["root"]) == before

    def test_an_email_list_of_another_team_counts(self, client, world):
        """Team B has dropped Charlie everywhere but its email lists."""
        from storage import game_storage
        act_as(COACH_B)
        client.put(f"/api/teams/{TEAM_B}",
                   json={"name": "Team B", "playerIds": [DANA["id"], HANK["id"]]})
        game_storage.delete_game(GAME_B)

        act_as(COACH_A)
        assert client.post(f"/api/players/{CHARLIE['id']}/erase").status_code == 409
        assert files_mentioning(world["root"], "charlies.parent@example.test") != []

    def test_a_player_on_one_team_is_erased_by_that_teams_coach(self, client, world):
        act_as(COACH_A)
        response = client.post(f"/api/players/{ALICE['id']}/erase")

        assert response.status_code == 200
        assert response.json()["erased"]["players"] == 1
        for value in (ALICE["id"], ALICE["name"]):
            assert files_mentioning(world["root"], value) == []
        # The nickname is gone from team A's documents; nobody else had it.
        assert files_mentioning(world["root"], ALICE["nickname"]) == []

    def test_a_viewer_is_refused(self, client, world):
        act_as(VIEWER_A)
        assert client.post(f"/api/players/{ALICE['id']}/erase").status_code == 403
        assert client.get(f"/api/players/{ALICE['id']}/erase-preview").status_code == 403


# =============================================================================
# A player with no record of their own
# =============================================================================

class TestPlayerWithoutARecord:
    @pytest.mark.parametrize("player", [PAT, HANK], ids=["pickup", "record-deleted"])
    def test_a_coach_of_some_other_team_finds_nothing_to_erase(self, client, world, player):
        own_team(client, NEWCOMER)
        before = tree(world["root"])

        preview = client.get(f"/api/players/{player['id']}/erase-preview")
        erase = client.post(f"/api/players/{player['id']}/erase")

        assert preview.status_code == 404
        assert erase.status_code == 404
        assert tree(world["root"]) == before
        assert deny_list(world["root"]) is None

    def test_someone_who_coaches_nothing_is_refused(self, client, world):
        act_as(NOBODY)
        assert client.post(f"/api/players/{PAT['id']}/erase").status_code == 403
        assert client.get(f"/api/players/{PAT['id']}/erase-preview").status_code == 403

    def test_an_id_nobody_ever_used_leaves_no_trace(self, client, world):
        own_team(client, NEWCOMER)
        before = tree(world["root"])

        for _ in range(3):
            assert client.post("/api/players/Nobody-0000/erase").status_code == 404
            assert client.get("/api/players/Nobody-0000/erase-preview").status_code == 404

        assert tree(world["root"]) == before
        assert deny_list(world["root"]) is None
        # ... so the ID is still free for whoever needs it.
        act_as(COACH_A)
        created = client.post("/api/players", json={
            "id": "Nobody-0000", "name": "Nora", "teamId": TEAM_A})
        assert created.status_code == 200

    def test_the_teams_own_coach_erases_a_pickup_player_completely(self, client, world):
        act_as(COACH_A)
        preview = client.get(f"/api/players/{PAT['id']}/erase-preview")
        assert preview.status_code == 200

        response = client.post(f"/api/players/{PAT['id']}/erase")

        assert response.status_code == 200
        assert response.json()["erased"] == preview.json()["willErase"]
        assert response.json()["erased"]["games"] == 1
        assert response.json()["erased"]["mailContacts"] == 2
        # The name was never in a player record: it is read from the roster
        # entries that carry it, so lineups that hold only the name go too.
        for value in (PAT["id"], GUARDIAN_EMAIL, "Parents of Pat"):
            assert files_mentioning(world["root"], value) == []
        game = stored_game(GAME_A)
        assert PAT["name"] not in game["points"][0]["players"]
        assert PAT["name"] not in game["pendingNextLine"]["oLine"]
        assert len(game["points"][0]["players"]) == 4
        for version in (world["root"] / "games" / GAME_A / "versions").glob("*.json"):
            assert PAT["name"] not in json.loads(version.read_text())["points"][0]["players"]

    def test_a_pickup_erase_is_remembered_for_that_team(self, client, world):
        """A device that missed the erasure sends the game again."""
        stale = game_document(GAME_A, TEAM_A, [ALICE, BOB, CHARLIE, PAT])
        act_as(COACH_A)
        tombstone = client.post(f"/api/players/{PAT['id']}/erase").json()["tombstoneId"]

        assert client.post(f"/api/games/{GAME_A}/sync", json=stale).status_code == 200

        game = stored_game(GAME_A)
        assert PAT["id"] not in json.dumps(game)
        assert PAT["name"] not in game["points"][0]["players"]
        assert tombstone in [p["id"] for p in game["rosterSnapshot"]["players"]]

    def test_the_teams_own_coach_erases_a_player_whose_record_was_deleted(
            self, client, world):
        act_as(COACH_B)
        response = client.post(f"/api/players/{HANK['id']}/erase")

        assert response.status_code == 200
        counts = response.json()["erased"]
        assert counts["players"] == 0 and counts["games"] == 1 and counts["rosters"] == 1
        for value in (HANK["id"], HANK["name"], HANK["nickname"]):
            assert files_mentioning(world["root"], value) == []

    def test_only_the_callers_own_teams_are_searched(self, client, world):
        """Team A's game mentions Hank's ID as well; team B's coach erasing
        him from team B leaves team A's history alone, and says so."""
        save_game(game_document(GAME_A, TEAM_A, [ALICE, BOB, HANK]))
        team_a_game = tree(world["root"] / "games" / GAME_A)

        act_as(COACH_B)
        response = client.post(f"/api/players/{HANK['id']}/erase")

        assert response.status_code == 200
        assert tree(world["root"] / "games" / GAME_A) == team_a_game
        assert files_mentioning(world["root"], HANK["id"], under="games/" + GAME_B) == []
        assert any("own team" in warning for warning in response.json()["warnings"])

    def test_a_removed_player_cannot_be_erased_again(self, client, world):
        """The placeholder that replaces an erased player is shown wherever the
        game is; it is not a player anyone may erase."""
        act_as(COACH_A)
        tombstone = client.post(f"/api/players/{ALICE['id']}/erase").json()["tombstoneId"]
        own_team(client, NEWCOMER)
        before = tree(world["root"])

        for user in (COACH_A, ADMIN, NEWCOMER):
            act_as(user)
            assert client.get(f"/api/players/{tombstone}/erase-preview").status_code == 404
            assert client.post(f"/api/players/{tombstone}/erase").status_code == 404

        assert tree(world["root"]) == before


# =============================================================================
# Asking twice
# =============================================================================

class TestRepeatedErase:
    def test_the_same_coach_gets_the_same_answer_with_nothing_left_to_do(self, client, world):
        act_as(COACH_A)
        first = client.post(f"/api/players/{ALICE['id']}/erase")
        again = client.post(f"/api/players/{ALICE['id']}/erase")

        assert again.status_code == 200
        assert again.json()["tombstoneId"] == first.json()["tombstoneId"]
        assert all(value == 0 for value in again.json()["erased"].values())
        assert client.get(f"/api/players/{ALICE['id']}/erase-preview").status_code == 200

    def test_someone_else_learns_nothing_about_an_erased_player(self, client, world):
        act_as(COACH_A)
        client.post(f"/api/players/{ALICE['id']}/erase")

        own_team(client, NEWCOMER)
        for response in (client.get(f"/api/players/{ALICE['id']}/erase-preview"),
                         client.post(f"/api/players/{ALICE['id']}/erase")):
            assert response.status_code == 404
            assert "tombstoneId" not in response.json()

    def test_a_coach_who_then_erased_their_only_team_can_still_repeat_it(self, client, world):
        team = own_team(client, NEWCOMER)
        own_player(client, NEWCOMER, team, "Eve-e5e5", "Eve")
        first = client.post("/api/players/Eve-e5e5/erase")
        assert first.status_code == 200
        assert client.post(f"/api/teams/{team}/erase").status_code == 200

        again = client.post("/api/players/Eve-e5e5/erase")

        assert again.status_code == 200
        assert again.json()["tombstoneId"] == first.json()["tombstoneId"]

    def test_a_co_coach_of_the_same_team_may_repeat_it(self, client, world):
        act_as(COACH_A)
        first = client.post(f"/api/players/{ALICE['id']}/erase")

        act_as(COACH_BOTH)
        again = client.post(f"/api/players/{ALICE['id']}/erase")

        assert again.status_code == 200
        assert again.json()["tombstoneId"] == first.json()["tombstoneId"]


# =============================================================================
# What the erasure list records
# =============================================================================

class TestWhatIsRecorded:
    def test_who_asked_and_when_but_not_whom(self, client, world):
        act_as(COACH_A)
        client.post(f"/api/players/{ALICE['id']}/erase")

        recorded = deny_list(world["root"])
        entries = list(recorded["players"].values())
        assert len(entries) == 1
        assert entries[0]["requestedBy"] == COACH_A["id"]
        assert entries[0]["erasedAt"]
        text = json.dumps(recorded)
        for value in (ALICE["id"], ALICE["name"], ALICE["nickname"], TEAM_A):
            assert value not in text

    def test_a_team_erasure_records_who_asked(self, client, world):
        act_as(COACH_B)
        assert client.post(f"/api/teams/{TEAM_B}/erase").status_code == 200

        entries = list(deny_list(world["root"])["teams"].values())
        assert len(entries) == 1
        assert entries[0]["requestedBy"] == COACH_B["id"]

    def test_the_erased_id_cannot_be_created_again_by_anyone(self, client, world):
        act_as(COACH_A)
        client.post(f"/api/players/{ALICE['id']}/erase")

        for user in (COACH_A, COACH_B):
            act_as(user)
            response = client.post("/api/players", json={
                "id": ALICE["id"], "name": "Alice Example"})
            assert response.status_code == 410

    def test_an_unreadable_list_is_set_aside_not_overwritten(self, client, world):
        path = world["root"] / "erased.json"
        path.write_text("{ this is not json")

        act_as(COACH_A)
        assert client.post(f"/api/players/{ALICE['id']}/erase").status_code == 200

        kept = list(world["root"].glob("erased.json.unreadable-*"))
        assert len(kept) == 1
        assert kept[0].read_text() == "{ this is not json"
        assert len(deny_list(world["root"])["players"]) == 1


# =============================================================================
# Display names stay inside the erased player's teams
# =============================================================================

class TestNamesStayInTheTeam:
    """Everything here is done by someone with a team of their own and no
    connection to teams A and B: they create a player, give it a name, and
    erase it. Teams A and B must not notice."""

    def _erase_own_player(self, client, name, nickname="", player_id="Zed-0001"):
        team = own_team(client, NEWCOMER)
        own_player(client, NEWCOMER, team, player_id, name, nickname)
        response = client.post(f"/api/players/{player_id}/erase")
        assert response.status_code == 200, response.text
        return team

    def test_a_name_spelled_like_another_teams_player_id(self, client, world):
        save_game(game_document(GAME_B, TEAM_B, [CHARLIE, DANA], id_lineups=True))
        before = tree(world["root"])

        self._erase_own_player(client, name=DANA["id"])

        after = tree(world["root"])
        for path, blob in before.items():
            if path.startswith(("teams/" + TEAM_B, "games/" + GAME_B, "players/" + DANA["id"])):
                assert after[path] == blob, path
        assert DANA["id"] in stored_team(TEAM_B)["playerIds"]

        # ... and nothing is stripped from team B's later writes either.
        act_as(COACH_B)
        client.put(f"/api/teams/{TEAM_B}", json={
            "name": "Team B", "playerIds": [CHARLIE["id"], DANA["id"], HANK["id"]]})
        assert DANA["id"] in stored_team(TEAM_B)["playerIds"]
        body = game_document(GAME_B, TEAM_B, [CHARLIE, DANA], id_lineups=True)
        assert client.post(f"/api/games/{GAME_B}/sync", json=body).status_code == 200
        assert "Removed" not in json.dumps(stored_game(GAME_B))

    def test_a_name_spelled_like_a_line_type_or_a_coachs_name(self, client, world):
        before = tree(world["root"])

        self._erase_own_player(client, name="od", nickname="Coach Carol")

        from storage import scrub_erased_from_game
        assert {k: v for k, v in tree(world["root"]).items() if k in before
                and k.startswith("games/")} == \
               {k: v for k, v in before.items() if k.startswith("games/")}

        # What the sync route runs on a body before storing it. (The route
        # keeps a stored game's pending line, so the stored copy would not
        # show what happened to this one.)
        body = game_document(GAME_B, TEAM_B, [CHARLIE, DANA])
        body["pendingNextLine"]["lineCoachViewing"] = "od"
        body["pendingNextLine"]["lineupReadyBy"] = "Coach Carol"
        sent = json.loads(json.dumps(body))
        assert scrub_erased_from_game(body, TEAM_B) == 0
        assert body == sent
        act_as(COACH_B)
        assert client.post(f"/api/games/{GAME_B}/sync", json=sent).status_code == 200

    def test_a_common_first_name_in_a_game_without_a_roster_snapshot(self, client, world):
        sam = {"id": "Sam-b0b0", "name": "Sam", "nickname": ""}
        legacy = game_document("2025-05-04_Team-B_vs_Team-H_1746000000000", TEAM_B,
                               [sam, DANA], with_snapshot=False)
        for event in legacy["points"][0]["possessions"][0]["events"]:
            event.pop("throwerId"), event.pop("receiverId")
        save_game(legacy)
        before = tree(world["root"] / "games" / legacy["id"])

        self._erase_own_player(client, name="Sam")

        assert tree(world["root"] / "games" / legacy["id"]) == before
        act_as(COACH_B)
        assert client.post(f"/api/games/{legacy['id']}/sync", json=legacy).status_code == 200
        assert stored_game(legacy["id"])["points"][0]["players"] == ["Sam", "Dana"]

    def test_the_placeholder_for_an_uncredited_throw(self, client, world):
        legacy = game_document("2025-05-05_Team-B_vs_Team-I_1746100000000", TEAM_B,
                               [CHARLIE, DANA])
        legacy["points"][0]["possessions"][0]["events"].append(
            {"type": "Throw", "thrower": "Unknown Player", "receiver": "Dana"})
        save_game(legacy)

        self._erase_own_player(client, name="Unknown Player")

        events = stored_game(legacy["id"])["points"][0]["possessions"][0]["events"]
        assert events[-1]["thrower"] == "Unknown Player"
        act_as(COACH_B)
        client.post(f"/api/games/{legacy['id']}/sync", json=legacy)
        events = stored_game(legacy["id"])["points"][0]["possessions"][0]["events"]
        assert events[-1]["thrower"] == "Unknown Player"

    def test_a_game_on_ones_own_team_does_not_reveal_who_was_erased_elsewhere(
            self, client, world):
        """Listing another team's erased player in a game of your own tells
        you nothing: the names and IDs come back as they were sent."""
        act_as(COACH_A)
        client.post(f"/api/players/{ALICE['id']}/erase")

        team = own_team(client, NEWCOMER)
        probe = game_document("2026-10-05_Team-C_vs_Team-F_1791000000003", team,
                              [ALICE, BOB], id_lineups=True)
        probe["points"][0]["substitutedInPlayers"] = [ALICE["name"], ALICE["nickname"]]
        assert client.post(f"/api/games/{probe['id']}/sync", json=probe).status_code == 200

        stored = stored_game(probe["id"])
        assert "Removed" not in json.dumps(stored)
        assert stored["points"][0]["players"] == [ALICE["id"], BOB["id"]]


class TestNamesInsideTheTeam:
    def test_a_stale_device_of_the_same_team_is_still_scrubbed(self, client, world):
        stale = game_document(GAME_A, TEAM_A, [ALICE, BOB, CHARLIE, PAT])
        act_as(COACH_A)
        tombstone = client.post(f"/api/players/{ALICE['id']}/erase").json()["tombstoneId"]

        assert client.post(f"/api/games/{GAME_A}/sync", json=stale).status_code == 200
        client.put(f"/api/teams/{TEAM_A}", json={
            "name": "Team A", "playerIds": [ALICE["id"], BOB["id"], CHARLIE["id"]],
            "lines": [{"name": "O", "players": ["Ace", "Bob", "Chaz"]}]})

        game = json.dumps(stored_game(GAME_A))
        for value in (ALICE["id"], ALICE["name"], '"Ace"'):
            assert value not in game
        assert tombstone in game
        team = stored_team(TEAM_A)
        assert ALICE["id"] not in team["playerIds"]
        assert team["lines"][0]["players"] == ["Bob", "Chaz"]

    def test_a_name_equal_to_a_teammates_id_does_not_take_the_teammate(self, client, world):
        """Lineups in older data hold IDs. A player whose *name* is spelled
        like a teammate's ID must not drag that teammate out with them."""
        older = "2025-06-01_Team-A_vs_Team-H_1748700000000"
        zed = {"id": "Zed-0001", "name": BOB["id"], "nickname": ""}
        own_player(client, COACH_A, TEAM_A, zed["id"], name=zed["name"])
        save_game(game_document(older, TEAM_A, [ALICE, BOB, zed], id_lineups=True))

        assert client.post("/api/players/Zed-0001/erase").status_code == 200

        assert BOB["id"] in stored_team(TEAM_A)["playerIds"]
        game = stored_game(older)
        assert "Zed-0001" not in json.dumps(game)
        assert BOB["id"] in game["points"][0]["players"]
        assert BOB["id"] in game["pendingNextLine"]["oLine"]
        assert BOB["id"] in [p["id"] for p in game["rosterSnapshot"]["players"]]
        events = game["points"][0]["possessions"][0]["events"]
        assert events[0]["receiverId"] == BOB["id"] and events[0]["receiver"] == "Bob"

    def test_nor_does_it_without_a_roster_snapshot_to_say_who_is_who(self, client, world):
        """The same, in a game old enough to have no roster snapshot: the
        team's roster still says that ID is a teammate's."""
        older = "2025-06-02_Team-A_vs_Team-H_1748800000000"
        own_player(client, COACH_A, TEAM_A, "Zed-0001", name=BOB["id"])
        save_game(game_document(older, TEAM_A, [ALICE, BOB], id_lineups=True,
                                with_snapshot=False))

        assert client.post("/api/players/Zed-0001/erase").status_code == 200

        game = stored_game(older)
        assert game["points"][0]["players"] == [ALICE["id"], BOB["id"]]
        assert game["pendingNextLine"]["oLine"] == [ALICE["id"], BOB["id"]]

    def test_a_line_type_is_never_read_as_a_name(self, client, world):
        from storage import scrub_erased_from_game
        own_player(client, COACH_A, TEAM_A, "Zed-0001", name="od", nickname="Coach Carol")
        assert client.post("/api/players/Zed-0001/erase").status_code == 200

        assert stored_game(GAME_A)["pendingNextLine"]["lineCoachViewing"] == "od"
        body = game_document(GAME_A, TEAM_A, [ALICE, BOB])
        body["pendingNextLine"]["lineCoachViewing"] = "od"
        body["pendingNextLine"]["lineupReadyBy"] = "Coach Carol"
        scrub_erased_from_game(body, TEAM_A)
        # The line type stays. The ready-by name is this team's erased
        # player's, so in this team's game it goes.
        assert body["pendingNextLine"]["lineCoachViewing"] == "od"
        assert body["pendingNextLine"]["lineupReadyBy"] is None

    def test_a_two_letter_nickname_is_remembered_like_any_other(self, client, world):
        """Plenty of players go by two letters. A device that missed the
        erasure sends a saved line that still has them."""
        own_player(client, COACH_A, TEAM_A, "Abigail-a1a1", name="Abigail", nickname="AJ")
        assert client.post("/api/players/Abigail-a1a1/erase").status_code == 200

        client.put(f"/api/teams/{TEAM_A}", json={
            "name": "Team A",
            "playerIds": [ALICE["id"], BOB["id"], CHARLIE["id"], "Abigail-a1a1"],
            "lines": [{"name": "O", "players": ["Ace", "AJ", "Bob"]}]})

        team = stored_team(TEAM_A)
        assert "Abigail-a1a1" not in team["playerIds"]
        assert team["lines"][0]["players"] == ["Ace", "Bob"]

    def test_a_name_shaped_like_an_id_is_erased_now_and_not_remembered(self, client, world):
        """A name of that shape could be somebody's ID in a later write, so
        it is taken out of the team's documents and then forgotten."""
        from storage import tombstones
        own_player(client, COACH_A, TEAM_A, "Zed-0001", name="Mary-kate")
        save_game(game_document(GAME_A, TEAM_A, [ALICE, {
            "id": "Zed-0001", "name": "Mary-kate", "nickname": ""}]))

        assert client.post("/api/players/Zed-0001/erase").status_code == 200

        assert files_mentioning(world["root"], "Mary-kate") == []
        ids, names = tombstones.lookup_for_team(TEAM_A, ["Zed-0001"], ["Mary-kate"])
        assert list(ids) == ["Zed-0001"] and names == {}

    def test_a_stale_game_is_scrubbed_by_what_it_calls_the_erased_id(self, client, world):
        """...which loses little: a game that still lists the erased ID says
        itself what that player was called."""
        zed = {"id": "Zed-0001", "name": "Mary-kate", "nickname": ""}
        own_player(client, COACH_A, TEAM_A, zed["id"], name=zed["name"])
        assert client.post("/api/players/Zed-0001/erase").status_code == 200

        newer = "2026-10-06_Team-A_vs_Team-H_1791000000006"
        stale = game_document(newer, TEAM_A, [ALICE, zed])
        assert client.post(f"/api/games/{newer}/sync", json=stale).status_code == 200

        assert "Mary-kate" not in json.dumps(stored_game(newer))
        assert stored_game(newer)["points"][0]["players"] == ["Ace", "Removed Player"]


# =============================================================================
# Entries written before names were scoped
# =============================================================================

class TestEarlierEntries:
    """The list as an earlier release wrote it: an ID and a bare name, with
    no team beside either."""

    TOMBSTONE = "Removed-0a1b2c3d"

    @pytest.fixture
    def earlier(self, world):
        from storage import tombstones
        data = tombstones._empty()
        data["version"] = 1
        data.pop("teamNames", None)
        data["players"][tombstones._digest(data, "player", "Sam-b0b0")] = {
            "tombstoneId": self.TOMBSTONE, "erasedAt": "2026-10-02T17:39:00"}
        data["playerNames"][tombstones._digest(data, "name", "Sam")] = self.TOMBSTONE
        (world["root"] / "erased.json").write_text(json.dumps(data))
        return world

    def test_the_id_still_cannot_be_created(self, client, earlier):
        act_as(COACH_A)
        response = client.post("/api/players", json={"id": "Sam-b0b0", "name": "Sam"})
        assert response.status_code == 410

    def test_the_name_alone_changes_nothing(self, client, earlier):
        sam = {"id": "Sam-9z9z", "name": "Sam", "nickname": ""}
        body = game_document(GAME_B, TEAM_B, [sam, DANA], with_snapshot=False)
        act_as(COACH_B)
        assert client.post(f"/api/games/{GAME_B}/sync", json=body).status_code == 200

        assert stored_game(GAME_B)["points"][0]["players"] == ["Sam", "Dana"]
        assert "Removed" not in json.dumps(stored_game(GAME_B))

    def test_the_name_beside_its_id_is_scrubbed(self, client, earlier):
        sam = {"id": "Sam-b0b0", "name": "Sam", "nickname": ""}
        body = game_document(GAME_B, TEAM_B, [sam, DANA])
        act_as(COACH_B)
        assert client.post(f"/api/games/{GAME_B}/sync", json=body).status_code == 200

        game = stored_game(GAME_B)
        assert "Sam" not in json.dumps(game)
        assert self.TOMBSTONE in [p["id"] for p in game["rosterSnapshot"]["players"]]
        assert game["points"][0]["players"] == ["Removed Player", "Dana"]

    def test_a_new_erasure_keeps_the_earlier_entries(self, client, earlier):
        act_as(COACH_A)
        assert client.post(f"/api/players/{ALICE['id']}/erase").status_code == 200

        recorded = deny_list(earlier["root"])
        assert len(recorded["players"]) == 2
        assert self.TOMBSTONE in recorded["playerNames"].values()


# =============================================================================
# Taking an entry off the list
# =============================================================================

class TestClearingAnEntry:
    def test_only_an_administrator_may(self, client, world):
        act_as(COACH_A)
        client.post(f"/api/players/{ALICE['id']}/erase")

        response = client.post("/api/erased/clear", json={"playerId": ALICE["id"]})

        assert response.status_code == 403
        assert len(deny_list(world["root"])["players"]) == 1

    def test_a_cleared_player_id_can_be_used_again(self, client, world):
        act_as(COACH_A)
        client.post(f"/api/players/{ALICE['id']}/erase")

        act_as(ADMIN)
        cleared = client.post("/api/erased/clear", json={"playerId": ALICE["id"]})
        assert cleared.status_code == 200
        assert cleared.json()["cleared"] is True

        recorded = deny_list(world["root"])
        assert recorded["players"] == {} and recorded["teamNames"] == {}
        act_as(COACH_A)
        created = client.post("/api/players", json={
            "id": ALICE["id"], "name": ALICE["name"], "nickname": ALICE["nickname"],
            "teamId": TEAM_A})
        assert created.status_code == 200
        stale = game_document(GAME_A, TEAM_A, [ALICE, BOB])
        client.post(f"/api/games/{GAME_A}/sync", json=stale)
        assert stored_game(GAME_A)["points"][0]["players"] == ["Ace", "Bob"]

    def test_a_cleared_team_id_can_be_used_again(self, client, world):
        act_as(COACH_B)
        client.post(f"/api/teams/{TEAM_B}/erase")
        assert client.post("/api/teams", json={"id": TEAM_B, "name": "Team B"}).status_code == 410

        act_as(ADMIN)
        assert client.post("/api/erased/clear", json={"teamId": TEAM_B}).json()["cleared"] is True

        act_as(COACH_B)
        assert client.post("/api/teams", json={"id": TEAM_B, "name": "Team B"}).status_code == 200

    def test_clearing_what_is_not_there_says_so(self, client, world):
        act_as(ADMIN)
        response = client.post("/api/erased/clear", json={"playerId": "Nobody-0000"})
        assert response.status_code == 200
        assert response.json()["cleared"] is False

    def test_it_needs_exactly_one_id(self, client, world):
        act_as(ADMIN)
        assert client.post("/api/erased/clear", json={}).status_code == 400
        assert client.post("/api/erased/clear", json={
            "playerId": "Alice-7f3a", "teamId": TEAM_A}).status_code == 400
        assert client.post("/api/erased/clear", json={"playerId": "../x"}).status_code == 400
