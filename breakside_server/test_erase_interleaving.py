"""
What another request does while a team is being erased or deleted.

The app is offline-first and several devices write to one team, so an erase
or a delete does not get the server to itself: a game syncs, a coach saves
the roster, a tournament event is created, all while the team's files are
going. Whatever order those land in, the outcome has to be one of two: the
team is still there with what was written, or the team is gone and nothing
is stored under its ID.

Each test forces one order, by having a second request run at a chosen step
of the first.

Run: pytest breakside_server/test_erase_interleaving.py
"""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import act_as

COACH = {"id": "il-coach", "email": "coach@test", "role": "authenticated"}
CO_COACH = {"id": "il-co-coach", "email": "co-coach@test", "role": "authenticated"}
STAT_KEEPER = {"id": "il-stats", "email": "stats@test", "role": "authenticated"}
NEWCOMER = {"id": "il-newcomer", "email": "newcomer@test", "role": "authenticated"}

TEAM = "Team-A-aaaa"
SMALL_TEAM = "Team-B-bbbb"        # members and nothing else
GAME = "2026-10-03_Team-A_vs_Team-F_1791000000001"
NEW_GAME = "2026-10-04_Team-A_vs_Team-G_1791000000002"
SMALL_GAME = "2026-10-04_Team-B_vs_Team-G_1791000000003"
EVENT = "Fall-Cup-e1e1"
ALICE = "Alice-7f3a"


def game_document(game_id, team_id, team_name="Team A"):
    return {
        "id": game_id, "teamId": team_id, "team": team_name, "opponent": "Team F",
        "scores": {"team": 1, "opponent": 0},
        "gameStartTimestamp": "2026-10-03T10:00:00",
        "rosterSnapshot": {"capturedAt": "2026-10-03T09:59:00", "players": [
            {"id": ALICE, "name": "Alice", "number": "7", "gender": "FMP"},
        ]},
        "points": [{"players": ["Alice"], "winner": "team", "possessions": []}],
    }


def stored_under(root, team_id):
    """The files that still say ``team_id``, the list of erased IDs aside
    (it holds digests) and the index aside (checked on its own)."""
    needle = team_id.encode()
    return sorted(
        str(path.relative_to(root)) for path in Path(root).rglob("*")
        if path.is_file() and path.name not in ("erased.json", "index.json")
        and needle in path.read_bytes()
    )


def index_rows(team_id, *game_ids):
    from storage import index_storage
    index = index_storage.get_index()
    rows = []
    if team_id in (index.get("teamGames") or {}):
        rows.append(f"teamGames[{team_id}]")
    for game_id in game_ids:
        if game_id in (index.get("gameRoster") or {}):
            rows.append(f"gameRoster[{game_id}]")
    return rows


def first_time(monkeypatch, target, name, action):
    """Run ``action`` just before the first call of ``target.name``."""
    original = getattr(target, name)
    seen = []

    def stepped(*args, **kwargs):
        if not seen:
            seen.append(True)
            action()
        return original(*args, **kwargs)

    monkeypatch.setattr(target, name, stepped)


@pytest.fixture
def world(isolated_data):
    """Team A with two coaches, a stat keeper, a player, a game, an invite,
    a tournament event and an email list. Team B with two coaches and
    nothing else."""
    from storage import (
        controller_storage, event_storage, game_storage, index_storage,
        invite_storage, mail_storage, membership_storage, player_storage,
        team_storage,
    )
    # Who holds a game's play is kept in memory, not in the data directory.
    controller_storage._controller_states.clear()

    player_storage.save_player({"name": "Alice", "createdBy": COACH["id"]}, ALICE)
    team_storage.save_team({"name": "Team A", "playerIds": [ALICE], "lines": []}, TEAM)
    team_storage.save_team({"name": "Team B", "playerIds": [], "lines": []}, SMALL_TEAM)
    for team in (TEAM, SMALL_TEAM):
        membership_storage.create_membership(team, COACH["id"], "coach")
        membership_storage.create_membership(team, CO_COACH["id"], "coach")
    membership_storage.create_membership(TEAM, STAT_KEEPER["id"], "statkeeper")

    game_storage.save_game_version(GAME, game_document(GAME, TEAM))
    invite_storage.create_invite(TEAM, "viewer", COACH["id"])
    event_storage.save_event({"name": "Fall Cup", "teamId": TEAM,
                              "roster": {"playerIds": [ALICE]}}, EVENT)
    mail_storage.create_mail_directory(TEAM, "teama", "Team A")
    index_storage.rebuild_index()
    yield {"root": isolated_data}
    controller_storage._controller_states.clear()


@pytest.fixture
def client(world):
    from main import app
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


def erase(team_id=TEAM, by=COACH):
    from storage import erasure
    return erasure.erase_team(team_id, allowed_teams={team_id}, requested_by=by["id"])


def nothing_left(root, team_id=TEAM, *game_ids):
    from storage import membership_storage, team_storage
    assert not team_storage.team_exists(team_id)
    assert membership_storage.get_team_memberships(team_id) == []
    assert stored_under(root, team_id) == []
    assert index_rows(team_id, *game_ids) == []


# =============================================================================
# A request that arrives in the middle of a team erase
# =============================================================================

class TestARequestInTheMiddleOfATeamErase:
    """The second request arrives after the erase has begun and before it has
    finished: here, as it reaches the team's email lists."""

    def _in_the_middle(self, monkeypatch, action):
        from storage import mail_storage
        first_time(monkeypatch, mail_storage, "delete_mail_directory", action)

    @pytest.mark.parametrize("game_id", [NEW_GAME, GAME], ids=["a-new-game", "a-game-already-erased"])
    @pytest.mark.parametrize("who", [CO_COACH, STAT_KEEPER], ids=["coach", "stat-keeper"])
    def test_a_game_sync_is_refused_and_leaves_nothing(self, client, world, monkeypatch, game_id, who):
        answers = []

        def sync():
            act_as(who)
            answers.append(client.post(f"/api/games/{game_id}/sync",
                                       json=game_document(game_id, TEAM)))

        self._in_the_middle(monkeypatch, sync)
        erase()

        assert [a.status_code for a in answers] == [410]
        assert not (world["root"] / "games" / game_id).exists()
        nothing_left(world["root"], TEAM, GAME, NEW_GAME)

    def test_a_team_write_is_refused_and_the_record_does_not_come_back(
            self, client, world, monkeypatch):
        answers = []

        def save_the_roster():
            act_as(CO_COACH)
            answers.append(client.put(f"/api/teams/{TEAM}", json={
                "name": "Team A", "playerIds": [ALICE], "lines": []}))
            answers.append(client.post("/api/teams", json={
                "id": TEAM, "name": "Team A", "playerIds": [ALICE], "lines": []}))

        self._in_the_middle(monkeypatch, save_the_roster)
        erase()

        assert [a.status_code for a in answers] == [410, 410]
        nothing_left(world["root"])

    def test_a_tournament_event_an_invite_and_an_email_list_are_refused(
            self, client, world, monkeypatch):
        answers = {}

        def write():
            act_as(CO_COACH)
            answers["event"] = client.post("/api/events", json={
                "name": "Winter Cup", "teamId": TEAM, "roster": {"playerIds": []}})
            answers["event update"] = client.put(f"/api/events/{EVENT}", json={
                "name": "Fall Cup", "teamId": TEAM, "roster": {"playerIds": []}})
            answers["invite"] = client.post(f"/api/teams/{TEAM}/invites", json={"role": "viewer"})
            answers["email contact"] = client.post(f"/api/teams/{TEAM}/mail/contacts", json={
                "kind": "guardian", "name": "Somebody", "emails": ["somebody@example.test"]})

        self._in_the_middle(monkeypatch, write)
        erase()

        # (The event itself has been deleted by then.)
        assert {what: a.status_code for what, a in answers.items()} == {
            "event": 410, "event update": 404, "invite": 410, "email contact": 410}
        nothing_left(world["root"])

    def test_the_erase_itself_can_be_asked_for_again_meanwhile(self, client, world, monkeypatch):
        answers = []

        def preview():
            act_as(CO_COACH)
            answers.append(client.get(f"/api/teams/{TEAM}/erase-preview"))

        self._in_the_middle(monkeypatch, preview)
        erase()

        assert [a.status_code for a in answers] == [200]
        nothing_left(world["root"])


class TestWhatALetInRequestWritesDuringATeamErase:
    """A request that passed its checks before the erase began and reaches
    storage only once the erase is under way, or over."""

    @pytest.mark.parametrize("game_id", [NEW_GAME, GAME], ids=["a-new-game", "a-game-it-deleted"])
    def test_a_game_sync_that_reaches_storage_after_the_erase_writes_nothing(
            self, client, world, monkeypatch, game_id):
        from routers import games as games_router
        first_time(monkeypatch, games_router, "save_game_version", erase)

        act_as(CO_COACH)
        response = client.post(f"/api/games/{game_id}/sync", json=game_document(game_id, TEAM))

        # No longer a member of anything by then: what the next sync is told too.
        assert response.status_code == 403
        assert not (world["root"] / "games" / game_id).exists()
        nothing_left(world["root"], TEAM, GAME, NEW_GAME)

    @pytest.mark.parametrize("game_id", [NEW_GAME, GAME], ids=["a-new-game", "a-stored-game"])
    def test_nor_one_that_reaches_it_just_after_the_erase_began(
            self, client, world, monkeypatch, game_id):
        from routers import games as games_router
        from storage import game_storage, tombstones
        before = game_storage.get_game_current(GAME)

        def begin():
            tombstones.record_team_erasure(TEAM, requested_by=COACH["id"])

        first_time(monkeypatch, games_router, "save_game_version", begin)
        act_as(CO_COACH)
        document = game_document(game_id, TEAM)
        document["scores"] = {"team": 9, "opponent": 9}
        response = client.post(f"/api/games/{game_id}/sync", json=document)

        assert response.status_code == 410
        assert not (world["root"] / "games" / NEW_GAME).exists()
        assert game_storage.get_game_current(GAME) == before

    def test_it_is_not_added_to_a_tournament_event_either(self, client, world, monkeypatch):
        """A game that is refused joins no event's list."""
        from routers import games as games_router
        from storage import event_storage, tombstones

        def close():
            tombstones.record_team_erasure(TEAM, requested_by=COACH["id"])

        first_time(monkeypatch, games_router, "save_game_version", close)
        act_as(CO_COACH)
        document = dict(game_document(NEW_GAME, TEAM), eventId=EVENT)
        response = client.post(f"/api/games/{NEW_GAME}/sync", json=document)

        assert response.status_code == 410
        assert NEW_GAME not in event_storage.get_event(EVENT)["gameIds"]

    def test_creating_the_team_while_what_is_left_of_it_is_erased(self, client, world, monkeypatch):
        """The record is gone and its data is not. A coach of it creates the
        team again; the erase of what was left finishes while the server is
        still looking at what the ID holds."""
        from routers import teams as teams_router
        from storage import team_storage
        team_storage.delete_team(TEAM)
        first_time(monkeypatch, teams_router, "team_dependants", lambda: erase(by=CO_COACH))

        act_as(COACH)
        response = client.post("/api/teams", json={"id": TEAM, "name": "Team A"})

        assert response.status_code == 410
        nothing_left(world["root"])

    def test_a_game_synced_just_before_the_erase_begins_goes_with_the_team(
            self, client, world, monkeypatch):
        """Stored a moment before the ID was retired, and after the erase
        had looked at what the team has."""
        from storage import tombstones
        answers = []

        def sync():
            act_as(CO_COACH)
            answers.append(client.post(f"/api/games/{NEW_GAME}/sync",
                                       json=game_document(NEW_GAME, TEAM)))

        first_time(monkeypatch, tombstones, "record_team_erasure", sync)
        result = erase()

        assert [a.status_code for a in answers] == [200]
        assert result["counts"]["games"] == 2
        assert not (world["root"] / "games" / NEW_GAME).exists()
        nothing_left(world["root"], TEAM, GAME, NEW_GAME)

    @pytest.mark.parametrize("state", ["erased", "being deleted"])
    def test_storage_itself_takes_no_game_for_a_closed_team(self, world, state):
        """Whoever calls it: a route, a restore, a tool."""
        from storage import game_storage, tombstones
        if state == "erased":
            tombstones.record_team_erasure(TEAM, requested_by=COACH["id"])
        else:
            tombstones.close_team_for_delete(TEAM)
        try:
            for game_id in (NEW_GAME, GAME):
                before = (game_storage.get_game_current(GAME)
                          if game_storage.game_exists(GAME) else None)
                with pytest.raises(tombstones.TeamClosed) as refused:
                    game_storage.save_game_version(game_id, game_document(game_id, TEAM))
                assert refused.value.erased is (state == "erased")
                assert not (world["root"] / "games" / NEW_GAME).exists()
                assert game_storage.get_game_current(GAME) == before
            # A stored game of that team is not moved out from under it either.
            with pytest.raises(tombstones.TeamClosed):
                game_storage.save_game_version(GAME, game_document(GAME, SMALL_TEAM))
        finally:
            tombstones.reopen_team(TEAM)

    @pytest.mark.parametrize("state", ["erased", "being deleted"])
    @pytest.mark.parametrize("change", ["a label", "an end stamp", "a squad"])
    def test_nor_a_smaller_change_to_one_of_its_games(self, world, state, change):
        from storage import game_storage, tombstones
        changes = {
            "a label": lambda: game_storage.update_game_metadata(GAME, {"phase": "Day 1"}),
            "an end stamp": lambda: game_storage.end_game(GAME, "2026-10-03T12:00:00.000Z"),
            "a squad": lambda: game_storage.update_squad_definition(GAME, {"team": "Dark"}),
        }
        before = game_storage.get_game_current(GAME)
        if state == "erased":
            tombstones.record_team_erasure(TEAM, requested_by=COACH["id"])
        else:
            tombstones.close_team_for_delete(TEAM)
        try:
            with pytest.raises(tombstones.TeamClosed):
                changes[change]()
        finally:
            tombstones.reopen_team(TEAM)
        assert game_storage.get_game_current(GAME) == before

    @pytest.mark.parametrize("route, body", [
        ("phase", {"phase": "Day 1"}),
        ("end", {}),
    ])
    def test_a_smaller_change_let_in_before_the_erase_writes_nothing(
            self, client, world, monkeypatch, route, body):
        from routers import games as games_router
        name = {"phase": "update_game_metadata", "end": "end_game"}[route]
        first_time(monkeypatch, games_router, name, erase)

        act_as(CO_COACH)
        answer = client.patch(f"/api/games/{GAME}/{route}", json=body)

        assert answer.status_code == 404        # the game went with its team
        nothing_left(world["root"], TEAM, GAME)

    def test_the_list_of_games_does_not_get_the_team_back_from_a_sync_just_before(
            self, client, world, monkeypatch):
        """The sync is stored, and is still writing the game into the list
        of games, when the erase begins."""
        from storage import game_storage
        erasing = Beside(erase)
        first_time(monkeypatch, game_storage, "update_index_for_game", erasing.start)

        act_as(CO_COACH)
        answer = client.post(f"/api/games/{NEW_GAME}/sync", json=game_document(NEW_GAME, TEAM))
        erasing.finish()

        assert answer.status_code == 200
        nothing_left(world["root"], TEAM, GAME, NEW_GAME)

    def test_a_game_joining_an_event_as_the_event_is_deleted_does_not_bring_it_back(
            self, client, world, monkeypatch):
        from storage import event_storage
        original = event_storage.get_event
        erasing = Beside(erase)

        def reading(event_id):
            event = original(event_id)
            erasing.start()
            return event

        monkeypatch.setattr(event_storage, "get_event", reading)
        event_storage.add_game_to_event(EVENT, GAME)
        monkeypatch.setattr(event_storage, "get_event", original)
        erasing.finish()

        nothing_left(world["root"], TEAM, GAME)

    def test_things_stored_by_a_let_in_request_go_with_the_team(self, client, world, monkeypatch):
        """An event, an invite and a membership written past the checks while
        the erase was at work are not left under the ID."""
        from storage import event_storage, invite_storage, mail_storage, membership_storage

        def write():
            event_storage.save_event({"name": "Late Cup", "teamId": TEAM,
                                      "roster": {"playerIds": [ALICE]}})
            invite_storage.create_invite(TEAM, "coach", CO_COACH["id"])
            membership_storage.create_membership(TEAM, NEWCOMER["id"], "viewer")

        first_time(monkeypatch, mail_storage, "delete_mail_directory", write)
        erase()

        nothing_left(world["root"])
        assert membership_storage.get_user_memberships(NEWCOMER["id"]) == []


# =============================================================================
# A team erase that stops partway
# =============================================================================

class TestATeamEraseThatStopsPartway:
    """Whatever step fails, somebody who could ask for the erase can ask
    again, and asking again finishes it."""

    def _fails_once(self, monkeypatch, target, name):
        original = getattr(target, name)
        calls = []

        def failing(*args, **kwargs):
            calls.append(True)
            if len(calls) == 1:
                raise OSError("no space left on device")
            return original(*args, **kwargs)

        monkeypatch.setattr(target, name, failing)

    def _steps(self):
        from storage import (
            event_storage, game_storage, invite_storage, mail_storage,
            membership_storage, team_storage, tombstones,
        )
        return {
            "writing it down": (tombstones, "record_team_erasure"),
            "a game": (game_storage, "delete_game"),
            "an invite": (invite_storage, "delete_invites"),
            "an event": (event_storage, "delete_event"),
            "the email lists": (mail_storage, "delete_mail_directory"),
            "the team record": (team_storage, "delete_team"),
            "a membership": (membership_storage, "delete_memberships"),
        }

    STEPS = ["writing it down", "a game", "an invite", "an event", "the email lists",
             "the team record", "a membership"]

    @pytest.mark.parametrize("step", STEPS)
    @pytest.mark.parametrize("who", [COACH, CO_COACH], ids=["who-asked", "another-coach"])
    def test_a_coach_can_finish_it(self, client, world, monkeypatch, step, who):
        self._fails_once(monkeypatch, *self._steps()[step])
        act_as(COACH)
        assert client.post(f"/api/teams/{TEAM}/erase").status_code == 500

        act_as(who)
        preview = client.get(f"/api/teams/{TEAM}/erase-preview")
        again = client.post(f"/api/teams/{TEAM}/erase")

        assert (preview.status_code, again.status_code) == (200, 200), (preview.text, again.text)
        nothing_left(world["root"], TEAM, GAME)

    def test_whoever_asked_can_finish_it_without_being_a_coach_any_more(
            self, client, world, monkeypatch):
        from storage import membership_storage, team_storage
        self._fails_once(monkeypatch, team_storage, "delete_team")
        act_as(COACH)
        assert client.post(f"/api/teams/{TEAM}/erase").status_code == 500
        mine = membership_storage.get_user_team_membership(COACH["id"], TEAM)
        membership_storage.delete_membership(mine["id"])

        assert client.get(f"/api/teams/{TEAM}/erase-preview").status_code == 200
        assert client.post(f"/api/teams/{TEAM}/erase").status_code == 200
        nothing_left(world["root"], TEAM, GAME)

    def test_a_failure_before_anything_is_deleted_leaves_the_team_as_it_was(
            self, client, world, monkeypatch):
        from storage import game_storage, tombstones
        self._fails_once(monkeypatch, tombstones, "record_team_erasure")
        act_as(COACH)
        assert client.post(f"/api/teams/{TEAM}/erase").status_code == 500

        assert game_storage.game_exists(GAME)
        assert client.get(f"/api/teams/{TEAM}").status_code == 200
        assert client.post(f"/api/games/{NEW_GAME}/sync",
                           json=game_document(NEW_GAME, TEAM)).status_code == 200

    def test_until_it_is_finished_the_team_takes_no_writes(self, client, world, monkeypatch):
        from storage import team_storage
        self._fails_once(monkeypatch, team_storage, "delete_team")
        act_as(COACH)
        assert client.post(f"/api/teams/{TEAM}/erase").status_code == 500

        act_as(CO_COACH)
        assert client.post(f"/api/games/{NEW_GAME}/sync",
                           json=game_document(NEW_GAME, TEAM)).status_code == 410
        assert client.put(f"/api/teams/{TEAM}", json={"name": "Team A"}).status_code == 410
        assert client.delete(f"/api/teams/{TEAM}").status_code == 410

    def test_somebody_else_is_still_refused(self, client, world, monkeypatch):
        from storage import team_storage
        self._fails_once(monkeypatch, team_storage, "delete_team")
        act_as(COACH)
        assert client.post(f"/api/teams/{TEAM}/erase").status_code == 500

        for user in (STAT_KEEPER, NEWCOMER):
            act_as(user)
            assert client.get(f"/api/teams/{TEAM}/erase-preview").status_code == 403
            assert client.post(f"/api/teams/{TEAM}/erase").status_code == 403


# =============================================================================
# A request that arrives while a team is being deleted
# =============================================================================

class TestAGameSyncedWhileItsTeamIsDeleted:
    """A delete is for a team with nothing but members. A game that syncs
    while the server is making sure of that must not be left with no team."""

    def _outcome(self, root):
        from storage import game_storage, team_storage
        return {"team": team_storage.team_exists(SMALL_TEAM),
                "game": game_storage.game_exists(SMALL_GAME)}

    @pytest.mark.parametrize("moment", ["before", "after"])
    def test_a_sync_around_the_look_at_what_the_team_has(self, client, world, monkeypatch, moment):
        """Just before the server reads what the team has, and just after."""
        from storage import erasure
        answers = []
        original = erasure.team_dependants

        def sync():
            act_as(CO_COACH)
            answers.append(client.post(
                f"/api/games/{SMALL_GAME}/sync",
                json=game_document(SMALL_GAME, SMALL_TEAM, "Team B")))
            act_as(COACH)

        def looked(team_id):
            if moment == "before" and not answers:
                sync()
            found = original(team_id)
            if moment == "after" and not answers:
                sync()
            return found

        monkeypatch.setattr(erasure, "team_dependants", looked)
        act_as(COACH)
        deleted = client.delete(f"/api/teams/{SMALL_TEAM}")

        outcome = self._outcome(world["root"])
        assert outcome in ({"team": False, "game": False}, {"team": True, "game": True}), (
            deleted.status_code, [a.status_code for a in answers])
        if not outcome["team"]:
            assert deleted.status_code == 200
            assert answers[0].status_code in (403, 409)
            nothing_left(world["root"], SMALL_TEAM, SMALL_GAME)
        else:
            assert (deleted.status_code, answers[0].status_code) == (409, 200)

    def test_a_sync_let_in_before_the_delete_writes_nothing(self, client, world, monkeypatch):
        from routers import games as games_router
        answers = []

        def delete():
            act_as(COACH)
            answers.append(client.delete(f"/api/teams/{SMALL_TEAM}"))
            act_as(CO_COACH)

        first_time(monkeypatch, games_router, "save_game_version", delete)
        act_as(CO_COACH)
        response = client.post(f"/api/games/{SMALL_GAME}/sync",
                               json=game_document(SMALL_GAME, SMALL_TEAM, "Team B"))

        assert [a.status_code for a in answers] == [200]
        assert response.status_code == 403
        nothing_left(world["root"], SMALL_TEAM, SMALL_GAME)

    def test_a_delete_that_finds_a_game_after_all_leaves_the_team_open(
            self, client, world, monkeypatch):
        """...and the team takes writes again straight away."""
        from storage import game_storage
        game_storage.save_game_version(
            SMALL_GAME, game_document(SMALL_GAME, SMALL_TEAM, "Team B"))

        act_as(COACH)
        assert client.delete(f"/api/teams/{SMALL_TEAM}").status_code == 409
        assert client.put(f"/api/teams/{SMALL_TEAM}", json={"name": "Team B"}).status_code == 200
        assert client.post(f"/api/games/{SMALL_GAME}/sync",
                           json=game_document(SMALL_GAME, SMALL_TEAM, "Team B")).status_code == 200

    def test_a_deleted_team_can_be_created_again_and_written_to(self, client, world):
        act_as(COACH)
        assert client.delete(f"/api/teams/{SMALL_TEAM}").status_code == 200
        assert client.post("/api/teams", json={"id": SMALL_TEAM, "name": "Team B"}).status_code == 200
        assert client.post(f"/api/games/{SMALL_GAME}/sync",
                           json=game_document(SMALL_GAME, SMALL_TEAM, "Team B")).status_code == 200


# =============================================================================
# A game sync that names no team
# =============================================================================

class TestAGameSyncedWithoutItsTeam:
    """A stored game keeps its team, whatever a later sync leaves out."""

    @pytest.mark.parametrize("who", [COACH, STAT_KEEPER], ids=["coach", "stat-keeper"])
    @pytest.mark.parametrize("team_field", ["missing", None, ""], ids=["missing", "null", "empty"])
    def test_the_stored_team_stays(self, client, world, who, team_field):
        from storage import game_storage
        document = game_document(GAME, TEAM)
        if team_field == "missing":
            del document["teamId"]
        else:
            document["teamId"] = team_field

        act_as(who)
        response = client.post(f"/api/games/{GAME}/sync", json=document)

        assert response.status_code == 200
        assert game_storage.get_game_current(GAME)["teamId"] == TEAM
        act_as(COACH)
        assert client.get(f"/api/games/{GAME}").status_code == 200

    def test_a_new_game_still_has_to_name_one(self, client, world):
        document = game_document(NEW_GAME, TEAM)
        del document["teamId"]
        act_as(COACH)
        assert client.post(f"/api/games/{NEW_GAME}/sync", json=document).status_code == 400


# =============================================================================
# A write that overlaps a player erase
# =============================================================================

def mentions(root, *needles):
    """The files that still hold one of ``needles``, the erased list aside."""
    wanted = [needle.encode() for needle in needles]
    return sorted(
        str(path.relative_to(root)) for path in Path(root).rglob("*")
        if path.is_file() and path.name != "erased.json"
        and any(needle in path.read_bytes() for needle in wanted)
    )


def erase_alice():
    from storage import erasure
    return erasure.erase_player(ALICE, allowed_teams={TEAM}, requested_by=COACH["id"])


class Beside:
    """Runs one action beside the caller, once: ``start`` gives it ``wait``
    seconds to finish, which it does unless it has to wait for the caller,
    and ``finish`` waits for it once the caller is done."""

    def __init__(self, action, wait=0.4):
        self.action, self.wait, self.thread, self.failure = action, wait, None, None

    @property
    def started(self):
        return self.thread is not None

    def _run(self):
        try:
            self.action()
        except BaseException as failure:   # reported by finish()
            self.failure = failure

    def start(self):
        import threading
        if self.started:
            return
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        self.thread.join(self.wait)

    def finish(self):
        assert self.started, "the step it was to run beside was never reached"
        self.thread.join(10)
        assert not self.thread.is_alive()
        if self.failure is not None:
            raise self.failure


class TestAGameSyncedWhileAPlayerIsErased:
    """The body of a sync was put together on a device that knew nothing of
    the erase. Whenever it lands, what it leaves in the game's files does not
    name the player."""

    def _sync(self, client, who=CO_COACH, score=5):
        document = game_document(GAME, TEAM)
        document["scores"] = {"team": score, "opponent": 0}
        act_as(who)
        return client.post(f"/api/games/{GAME}/sync", json=document)

    def test_a_sync_that_reaches_storage_after_the_erase(self, client, world, monkeypatch):
        from routers import games as games_router
        from storage import game_storage
        first_time(monkeypatch, games_router, "save_game_version", erase_alice)

        assert self._sync(client).status_code == 200

        assert mentions(world["root"], "Alice", ALICE) == []
        assert game_storage.get_game_current(GAME)["scores"]["team"] == 5

    def test_a_sync_that_lands_just_before_the_erase_is_written_down(
            self, client, world, monkeypatch):
        """Too early to be cleaned as it is stored, so the erase has to find
        what it wrote."""
        from storage import game_storage, tombstones
        answers = []
        first_time(monkeypatch, tombstones, "record_player_erasure",
                   lambda: answers.append(self._sync(client)))

        erase_alice()

        assert [a.status_code for a in answers] == [200]
        assert mentions(world["root"], "Alice", ALICE) == []
        assert game_storage.get_game_current(GAME)["scores"]["team"] == 5

    def test_a_sync_that_is_being_stored_when_the_erase_is_written_down(
            self, client, world, monkeypatch):
        """It was checked before the erase was on record and writes its
        files after: the erase waits for it, and then finds them."""
        from storage import game_storage
        erase = Beside(erase_alice)
        first_time(monkeypatch, game_storage, "_unique_version_file", erase.start)

        assert self._sync(client).status_code == 200
        erase.finish()

        assert mentions(world["root"], "Alice", ALICE) == []
        assert game_storage.get_game_current(GAME)["scores"]["team"] == 5

    def test_the_list_of_games_does_not_get_the_player_back_from_a_sync_just_before(
            self, client, world, monkeypatch):
        """The sync is stored, and is still writing its players into the
        list of games, when the erase begins."""
        from storage import game_storage
        erasing = Beside(erase_alice)
        first_time(monkeypatch, game_storage, "update_index_for_game", erasing.start)

        assert self._sync(client).status_code == 200
        erasing.finish()

        assert mentions(world["root"], "Alice", ALICE) == []

    @pytest.mark.parametrize("change", ["a label", "an end stamp", "a squad"])
    def test_nor_from_a_smaller_change_to_the_game_just_before(
            self, world, monkeypatch, change):
        from storage import game_storage
        changes = {
            "a label": lambda: game_storage.update_game_metadata(GAME, {"phase": "Day 1"}),
            "an end stamp": lambda: game_storage.end_game(GAME, "2026-10-03T12:00:00.000Z"),
            "a squad": lambda: game_storage.update_squad_definition(GAME, {"team": "Dark"}),
        }
        kept = {"a label": ("phase", "Day 1"),
                "an end stamp": ("gameEndTimestamp", "2026-10-03T12:00:00.000Z"),
                "a squad": ("team", "Dark")}[change]
        erasing = Beside(erase_alice)
        first_time(monkeypatch, game_storage, "update_index_for_game", erasing.start)

        changes[change]()
        erasing.finish()

        assert mentions(world["root"], "Alice", ALICE) == []
        assert game_storage.get_game_current(GAME)[kept[0]] == kept[1]

    def test_a_squad_that_is_stored_after_the_erase(self, client, world, monkeypatch):
        """A scrimmage squad is saved on its own, not by a sync, and was put
        together from a roster that still had the player."""
        from routers import games as games_router
        from storage import game_storage
        game_storage.update_game_metadata(GAME, {"scrimmageId": "scrim-1"})
        first_time(monkeypatch, games_router, "update_squad_definition", erase_alice)

        act_as(CO_COACH)
        answer = client.patch(f"/api/games/{GAME}/scrimmage", json={
            "team": "Dark",
            "rosterSnapshot": {"capturedAt": "2026-10-03T11:00:00.000Z", "players": [
                {"id": ALICE, "name": "Alice", "number": "7", "gender": "FMP"}]}})

        assert answer.status_code == 200
        assert mentions(world["root"], "Alice", ALICE) == []
        assert game_storage.get_game_current(GAME)["team"] == "Dark"

    def test_a_sync_that_lands_while_the_files_are_being_rewritten(
            self, client, world, monkeypatch):
        from storage import erasure, game_storage
        answers = []
        first_time(monkeypatch, erasure._PlayerErasure, "scrub",
                   lambda: answers.append(self._sync(client)))

        erase_alice()

        assert [a.status_code for a in answers] == [200]
        assert mentions(world["root"], "Alice", ALICE) == []
        assert game_storage.get_game_current(GAME)["scores"]["team"] == 5

    def test_a_sync_from_somebody_who_does_not_hold_the_play(self, client, world, monkeypatch):
        """Their sync keeps the stored play and writes it out again as a new
        backup: a copy of what was stored a moment ago."""
        from storage import controller_storage, erasure
        controller_storage.claim_role(GAME, "activeCoach", COACH["id"], "Coach")
        answers = []
        first_time(monkeypatch, erasure._PlayerErasure, "scrub",
                   lambda: answers.append(self._sync(client, who=STAT_KEEPER)))

        erase_alice()

        assert [a.status_code for a in answers] == [200]
        assert mentions(world["root"], "Alice", ALICE) == []

    def test_a_sync_is_not_lost_under_the_rewrite_of_its_game(self, client, world, monkeypatch):
        """The erase reads the game, a sync stores a newer one, the erase
        writes back what it read: the sync would be gone."""
        from storage import erasure, game_storage, tombstones
        original = erasure._load_json
        answers, rewriting = [], []
        sync = Beside(lambda: answers.append(self._sync(client)))
        record = tombstones.record_player_erasure

        def recorded(*args, **kwargs):
            # The files are rewritten after the erase is written down.
            record(*args, **kwargs)
            rewriting.append(True)

        def loading(path):
            document = original(path)
            if rewriting and path.name == "current.json":
                sync.start()
            return document

        monkeypatch.setattr(tombstones, "record_player_erasure", recorded)
        monkeypatch.setattr(erasure, "_load_json", loading)
        erase_alice()
        sync.finish()

        assert [a.status_code for a in answers] == [200]
        assert game_storage.get_game_current(GAME)["scores"]["team"] == 5
        assert mentions(world["root"], "Alice", ALICE) == []


class TestAGameSyncedWhileSeveralPlayersAreErased:
    """Several players are erased one after another, and the stored games
    are searched once for all of them at the start. A game that named none
    of them then, and is synced with one of them while an earlier player is
    being erased, is still found when that one's turn comes."""

    BOB = "Bob-1a2b"

    def test_a_game_that_named_none_of_them_when_the_erase_began(
            self, client, world, monkeypatch):
        import time
        from storage import erasure, game_storage, player_storage, tombstones
        player_storage.save_player({"name": "Bob", "createdBy": COACH["id"]}, self.BOB)
        quiet = game_document(SMALL_GAME, SMALL_TEAM, "Team B")
        quiet["rosterSnapshot"]["players"] = []
        quiet["points"] = []
        game_storage.save_game_version(SMALL_GAME, quiet)
        # File times and the clock agree closely enough here for a short
        # allowance, which keeps the wait below short as well.
        monkeypatch.setattr(erasure, "_CLOCK_SLACK", 0.05)
        answers = []

        def sync_naming_bob():
            document = game_document(SMALL_GAME, SMALL_TEAM, "Team B")
            document["rosterSnapshot"]["players"] = [
                {"id": self.BOB, "name": "Bob", "number": "9", "gender": "MMP"}]
            document["points"] = [{"players": ["Bob"], "winner": "team", "possessions": []}]
            act_as(CO_COACH)
            answers.append(client.post(f"/api/games/{SMALL_GAME}/sync", json=document))
            time.sleep(0.25)        # Bob's own turn begins well after this

        first_time(monkeypatch, tombstones, "record_player_erasure", sync_naming_bob)
        erased, held = erasure.erase_players(
            [ALICE, self.BOB], allowed_teams={TEAM, SMALL_TEAM}, requested_by=COACH["id"])

        assert [a.status_code for a in answers] == [200]
        assert (erased, held) == ([ALICE, self.BOB], [])
        assert mentions(world["root"], "Bob", self.BOB, "Alice", ALICE) == []


class TestAnEventWrittenWhileAPlayerIsErased:
    def test_a_game_joining_the_event_does_not_put_the_player_back(
            self, client, world, monkeypatch):
        """Joining reads the event, adds the game and writes the event back.
        An erase that rewrote the event in between would be undone."""
        from storage import event_storage
        original = event_storage.get_event
        erase = Beside(erase_alice)

        def reading(event_id):
            event = original(event_id)
            erase.start()
            return event

        monkeypatch.setattr(event_storage, "get_event", reading)
        assert event_storage.add_game_to_event(EVENT, GAME) is True
        monkeypatch.setattr(event_storage, "get_event", original)
        erase.finish()

        event = event_storage.get_event(EVENT)
        assert event["gameIds"] == [GAME]
        assert ALICE not in event["roster"]["playerIds"]
        assert mentions(world["root"], "Alice", ALICE) == []

    def test_a_roster_saved_by_another_coach_does_not_put_the_player_back_among_those_it_remembers(
            self, client, world, monkeypatch):
        """A team write keeps the stored list of who the team used to have,
        read a moment before it writes."""
        from storage import entity_store, team_storage
        team_storage.set_former_player_ids(TEAM, [ALICE])
        original = entity_store.JsonEntityStore.get
        erase = Beside(erase_alice)

        def reading(self, entity_id):
            found = original(self, entity_id)
            if entity_id == TEAM:
                erase.start()
            return found

        monkeypatch.setattr(entity_store.JsonEntityStore, "get", reading)
        team_storage.update_team(TEAM, {"name": "Team A", "playerIds": [], "lines": []})
        monkeypatch.setattr(entity_store.JsonEntityStore, "get", original)
        erase.finish()

        assert team_storage.former_player_ids(TEAM) == []
        assert mentions(world["root"], "Alice", ALICE) == []


# =============================================================================
# A delivery report that arrives after an erase
# =============================================================================

PARENT = "alices.parent@example.test"
OTHER_PARENT = "bobs.parent@example.test"
SEND = "send-0001"


class TestADeliveryReportThatArrivesAfterAnErase:
    """The mail provider reports on a message for days after it went out:
    delivered, delayed, bounced. A report names the address it is about, so
    one that comes in after that address was erased must not write it back."""

    @pytest.fixture
    def sent(self, world):
        """One message to two parents, on record as sent."""
        from storage import mail_storage
        mail_storage.add_mail_contact(TEAM, {
            "kind": "guardian", "name": "Parent of Alice",
            "emails": [PARENT], "playerIds": [ALICE]})
        mail_storage.add_mail_contact(TEAM, {
            "kind": "guardian", "name": "Parent of Bob",
            "emails": [OTHER_PARENT], "playerIds": ["Bob-1a2b"]})
        assert mail_storage.record_mail_sends(
            TEAM, [{"id": SEND, "recipients": [PARENT, OTHER_PARENT]}]) == 1
        return world

    @pytest.fixture(params=["same process", "after a restart"])
    def memory(self, request):
        """Which team a send belongs to is remembered in memory and found in
        the files again after a restart."""
        def settle():
            if request.param == "after a restart":
                from storage import mail_storage
                mail_storage._send_teams.clear()
                getattr(mail_storage, "_send_to", {}).clear()
        return settle

    def test_before_any_erase_a_report_is_recorded(self, sent, memory):
        from storage import mail_storage
        memory()
        assert mail_storage.record_mail_delivery(SEND, PARENT, "delivered") == TEAM
        assert mentions(sent["root"] / "mail" / TEAM / "delivery", PARENT) != []

    def test_after_the_team_is_erased(self, sent, memory):
        from storage import mail_storage
        erase()
        memory()

        assert mail_storage.find_mail_send_team(SEND) is None
        assert mail_storage.record_mail_delivery(SEND, PARENT, "bounced") is None

        assert not (sent["root"] / "mail" / TEAM).exists()
        assert mentions(sent["root"], PARENT, OTHER_PARENT) == []

    def test_after_the_player_is_erased(self, sent, memory):
        from storage import mail_storage
        erase_alice()
        assert mentions(sent["root"], PARENT) == []
        memory()

        assert mail_storage.record_mail_delivery(SEND, PARENT, "bounced") is None
        assert mentions(sent["root"], PARENT) == []
        # The other parent's reports still count.
        assert mail_storage.record_mail_delivery(SEND, OTHER_PARENT, "delivered") == TEAM
        assert mentions(sent["root"] / "mail" / TEAM / "delivery", OTHER_PARENT) != []

    def test_a_report_about_somebody_the_message_never_went_to(self, sent, memory):
        from storage import mail_storage
        memory()
        assert mail_storage.record_mail_delivery(SEND, "stranger@example.test", "bounced") is None
        assert mentions(sent["root"], "stranger@example.test") == []

    def test_a_send_recorded_for_a_team_with_no_email_lists_writes_nothing(self, world):
        from storage import mail_storage
        assert mail_storage.record_mail_sends(
            SMALL_TEAM, [{"id": "send-0002", "recipients": [PARENT]}]) == 0
        assert not (world["root"] / "mail" / SMALL_TEAM).exists()


# =============================================================================
# A message on its way through the relay while its team is erased
# =============================================================================

def _log_line(mail_storage):
    return mail_storage.append_mail_log(TEAM, {
        "action": "relayed", "list": "team", "from": PARENT, "subject": "Practice"})


def _held_message(mail_storage):
    return mail_storage.add_mail_quarantine(
        TEAM, {"list": "team", "from": PARENT, "subject": "Practice"}, b"Subject: Practice\r\n\r\nHi")


def _sent_record(mail_storage):
    return mail_storage.record_mail_sends(TEAM, [{"id": "send-0003", "recipients": [PARENT]}])


MAIL_WRITES = {"a log line": (_log_line, "log"),
               "a held message": (_held_message, "quarantine"),
               "a record of who it went to": (_sent_record, "delivery")}


class TestAMessageOnItsWayWhileItsTeamIsErased:
    """The relay read the team's lists a moment ago and is still sending:
    what it writes down afterwards (the log line, who the message went to,
    a message held for a coach) has nowhere to go once the team is erased,
    and must not make the team's folder again."""

    @pytest.fixture(params=sorted(MAIL_WRITES))
    def write(self, request):
        return MAIL_WRITES[request.param]

    def test_before_the_erase_it_is_kept(self, world, write):
        from storage import mail_storage
        action, folder = write
        action(mail_storage)
        assert mentions(world["root"] / "mail" / TEAM / folder, PARENT) != []

    def test_after_the_erase_nothing_is_written(self, world, write):
        from storage import mail_storage
        action, _ = write
        erase()

        action(mail_storage)                     # and it does not fail either

        assert not (world["root"] / "mail" / TEAM).exists()
        assert mentions(world["root"], PARENT) == []

    def test_one_that_is_being_written_as_the_erase_begins(self, world, write, monkeypatch):
        """The erase waits for it, and takes it along."""
        from storage import mail_storage
        action, folder = write
        target = world["root"] / "mail" / TEAM / folder
        erasing = Beside(erase)
        real_mkdir = Path.mkdir

        def making(path, *args, **kwargs):
            if path == target:
                erasing.start()
            return real_mkdir(path, *args, **kwargs)

        monkeypatch.setattr(Path, "mkdir", making)
        action(mail_storage)
        monkeypatch.setattr(Path, "mkdir", real_mkdir)
        erasing.finish()

        assert not (world["root"] / "mail" / TEAM).exists()
        assert mentions(world["root"], PARENT) == []
        nothing_left(world["root"], TEAM, GAME)
