"""
The rules of quotas.py, where each is asked: route by route.

- A count (how many may exist at once) is answered 403 with a sentence that
  names the limit; a day's or a minute's allowance is answered 429 with
  Retry-After.
- A refusal stores nothing.
- What already exists can still be written at the limit: only something new
  is counted.
- Each limit is one setting, 0 switches it off, and nothing is counted on a
  server that runs with authentication off.

The numbers here are small on purpose; the real ones are in config.py.

Run: pytest breakside_server/test_quota_routes.py
"""
import functools
import json
import time
from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import config
import quotas
from conftest import act_as

COACH_A = {"id": "quota-coach-a", "email": "coach-a@test", "role": "authenticated"}
COACH_B = {"id": "quota-coach-b", "email": "coach-b@test", "role": "authenticated"}
VIEWER = {"id": "quota-viewer", "email": "viewer@test", "role": "authenticated"}

TEAM_A = "Team-A-aaaa"
TEAM_B = "Team-B-bbbb"
START_OF_A_DAY = 1_800_000_000.0 - (1_800_000_000.0 % 86400)


def game_id(n, team="Team-A"):
    return f"2026-10-03_{team}_vs_Team-F_17910000000{n:02d}"


def game_body(team_id=TEAM_A, team_name="Team A", **changes):
    body = {
        "teamId": team_id, "team": team_name, "opponent": "Team F",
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


class Clock:
    """Stands in for time.time() inside quotas."""

    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def clock(monkeypatch):
    clock = Clock(START_OF_A_DAY + 3600)          # 01:00 UTC
    monkeypatch.setattr(quotas.time, "time", clock)
    return clock


@pytest.fixture
def world(isolated_data, clock):
    """Two teams, each with its coach; COACH_A is the one who asks."""
    from storage import membership_storage, team_storage

    team_storage.save_team({"name": "Team A", "playerIds": [], "lines": []}, TEAM_A)
    team_storage.save_team({"name": "Team B", "playerIds": [], "lines": []}, TEAM_B)
    membership_storage.create_membership(TEAM_A, COACH_A["id"], "coach")
    membership_storage.create_membership(TEAM_B, COACH_B["id"], "coach")
    return isolated_data


@pytest.fixture
def client(world):
    from main import app
    act_as(COACH_A)
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


def limit(monkeypatch, **settings):
    for name, value in settings.items():
        assert hasattr(config, name), name
        monkeypatch.setattr(config, name, value)


def sync(client, n, team_id=TEAM_A, team="Team-A", **changes):
    return client.post(f"/api/games/{game_id(n, team)}/sync",
                       json=game_body(team_id, team.replace("-", " "), **changes))


def refused_for_the_day(response):
    """A 429 that says, in whole seconds, when the day is over."""
    assert response.status_code == 429, response.text
    wait = response.headers["Retry-After"]
    assert wait.isdigit() and 1 <= int(wait) <= 86400
    assert "midnight UTC" in response.json()["detail"]
    return int(wait)


def refused_for_good(response, number):
    """A 403 that names the limit and does not say when to come back."""
    assert response.status_code == 403, response.text
    assert f"(the limit is {number})" in response.json()["detail"]
    assert "Retry-After" not in response.headers


# =============================================================================
# Teams
# =============================================================================

def new_team(client, n):
    """The n-th new team: Team C, Team D and so on."""
    letter = "CDEFGHI"[n - 1]
    return client.post("/api/teams", json={
        "id": f"Team-{letter}-new{n}", "name": f"Team {letter}", "playerIds": [], "lines": []})


class TestTeamsAnAccountCoaches:
    def test_one_over_the_count_is_refused_and_nothing_is_created(self, client, monkeypatch):
        from storage import team_storage
        limit(monkeypatch, MAX_TEAMS_PER_USER=3)     # COACH_A coaches one already
        assert new_team(client, 1).status_code == 200
        assert new_team(client, 2).status_code == 200
        refused_for_good(new_team(client, 3), 3)
        assert not team_storage.team_exists("Team-E-new3")

    def test_a_team_that_exists_can_still_be_written_at_the_limit(self, client, monkeypatch):
        limit(monkeypatch, MAX_TEAMS_PER_USER=1)
        refused_for_good(new_team(client, 1), 1)
        again = client.post("/api/teams", json={
            "id": TEAM_A, "name": "Team A renamed", "playerIds": [], "lines": []})
        assert again.status_code == 200
        assert again.json()["status"] == "updated"

    def test_only_teams_the_account_coaches_count(self, client, monkeypatch):
        from storage import membership_storage
        membership_storage.create_membership(TEAM_B, COACH_A["id"], "viewer")
        limit(monkeypatch, MAX_TEAMS_PER_USER=2)
        assert new_team(client, 1).status_code == 200
        refused_for_good(new_team(client, 2), 2)

    def test_the_count_is_each_accounts_own(self, client, monkeypatch):
        limit(monkeypatch, MAX_TEAMS_PER_USER=2)
        assert new_team(client, 1).status_code == 200
        refused_for_good(new_team(client, 2), 2)
        act_as(COACH_B)
        assert new_team(client, 3).status_code == 200

    def test_a_days_allowance_of_new_teams(self, client, clock, monkeypatch):
        limit(monkeypatch, NEW_TEAMS_PER_USER_PER_DAY=2)
        assert new_team(client, 1).status_code == 200
        assert new_team(client, 2).status_code == 200
        wait = refused_for_the_day(new_team(client, 3))
        assert wait == 86400 - 3600 + 1              # 23 hours are left of the day
        # Writing a team that exists is not creating one.
        assert new_team(client, 1).json()["status"] == "updated"
        # Somebody else's day is their own.
        act_as(COACH_B)
        assert new_team(client, 4).status_code == 200
        # And the next day starts the count again.
        act_as(COACH_A)
        clock.now += 86400
        assert new_team(client, 3).status_code == 200

    def test_a_request_the_count_refuses_uses_none_of_the_days_allowance(self, client, monkeypatch):
        limit(monkeypatch, MAX_TEAMS_PER_USER=1, NEW_TEAMS_PER_USER_PER_DAY=5)
        for n in range(1, 4):
            refused_for_good(new_team(client, n), 1)
        assert quotas.NEW_TEAMS.used(COACH_A["id"]) == 0

    def test_an_id_that_may_not_be_used_is_answered_as_that_and_counts_nothing(
            self, client, monkeypatch):
        """What is wrong with the ID is said first: that the team was erased,
        or that somebody else's games are still stored under it."""
        from storage import tombstones
        limit(monkeypatch, NEW_TEAMS_PER_USER_PER_DAY=1)
        tombstones.record_team_erasure("Team-H-gone")
        erased = client.post("/api/teams", json={"id": "Team-H-gone", "name": "Team H"})
        assert erased.status_code == 410

        act_as(COACH_B)
        assert sync(client, 1, TEAM_B, "Team-B").status_code == 200
        (config.TEAMS_DIR / f"{TEAM_B}.json").unlink()
        act_as(COACH_A)
        taken = client.post("/api/teams", json={"id": TEAM_B, "name": "Team B"})
        assert taken.status_code == 409

        assert quotas.NEW_TEAMS.used(COACH_A["id"]) == 0
        assert new_team(client, 1).status_code == 200
        # The same at the limit: neither becomes "come back tomorrow".
        assert client.post("/api/teams", json={"id": "Team-H-gone", "name": "Team H"}).status_code == 410
        assert client.post("/api/teams", json={"id": TEAM_B, "name": "Team B"}).status_code == 409


# =============================================================================
# Games
# =============================================================================

class TestGamesThatAreStarted:
    def test_a_days_allowance_of_new_games(self, client, clock, monkeypatch):
        from storage import game_storage
        limit(monkeypatch, NEW_GAMES_PER_USER_PER_DAY=2)
        assert sync(client, 1).status_code == 200
        assert sync(client, 2).status_code == 200
        refused_for_the_day(sync(client, 3))
        # Nothing of the refused game is stored, not even its directory.
        assert not game_storage.game_exists(game_id(3))
        assert not (config.GAMES_DIR / game_id(3)).exists()
        # A game that is stored is synced as before.
        assert sync(client, 1, scores={"team": 3, "opponent": 1}).status_code == 200
        assert game_storage.get_game_current(game_id(1))["scores"]["team"] == 3
        # The next day the account can start games again.
        clock.now += 86400
        assert sync(client, 3).status_code == 200

    def test_the_allowance_is_each_accounts_own_whatever_the_team(self, client, monkeypatch):
        """Nobody can use up what the others who record for the team need."""
        from storage import membership_storage
        membership_storage.create_membership(TEAM_A, COACH_B["id"], "coach")
        membership_storage.create_membership(TEAM_B, COACH_A["id"], "coach")
        limit(monkeypatch, NEW_GAMES_PER_USER_PER_DAY=1)
        assert sync(client, 1).status_code == 200
        refused_for_the_day(sync(client, 2))
        refused_for_the_day(sync(client, 3, TEAM_B, "Team-B"))
        act_as(COACH_B)
        assert sync(client, 2).status_code == 200

    def test_a_game_the_caller_may_not_record_counts_nothing(self, client, monkeypatch):
        limit(monkeypatch, NEW_GAMES_PER_USER_PER_DAY=1)
        act_as(COACH_B)                               # not on Team A
        for n in range(1, 4):
            assert sync(client, n).status_code == 403
        assert quotas.NEW_GAMES.used(COACH_B["id"]) == 0
        assert sync(client, 4, TEAM_B, "Team-B").status_code == 200

    def test_nor_does_one_that_is_refused_only_at_the_write(self, client, monkeypatch):
        """Somebody who was taken off the team while the request was under way."""
        from routers import games

        def no_longer_on_the_team(user, team_id):
            raise HTTPException(status_code=403, detail="Not on this team")

        monkeypatch.setattr(games, "recheck_game_recorder", no_longer_on_the_team)
        assert sync(client, 1).status_code == 403
        assert quotas.NEW_GAMES.used(COACH_A["id"]) == 0

    def test_first_syncs_that_arrive_together_do_not_pass_on_the_same_count(
            self, client, monkeypatch):
        from routers import games
        limit(monkeypatch, MAX_GAMES_PER_TEAM=3)
        real = games.get_team_games

        def slowly(team_id):
            found = real(team_id)
            time.sleep(0.03)
            return found

        monkeypatch.setattr(games, "get_team_games", slowly)
        with ThreadPoolExecutor(8) as pool:
            answers = list(pool.map(lambda n: sync(client, n).status_code, range(1, 9)))
        assert sorted(answers) == [200] * 3 + [403] * 5
        assert len(real(TEAM_A)) == 3

    def test_how_many_games_a_team_can_have(self, client, monkeypatch):
        from storage import game_storage
        limit(monkeypatch, MAX_GAMES_PER_TEAM=2)
        assert sync(client, 1).status_code == 200
        assert sync(client, 2).status_code == 200
        refused_for_good(sync(client, 3), 2)
        assert not game_storage.game_exists(game_id(3))
        # The games it has are synced as before, and the other team is not held to this one's count.
        assert sync(client, 2, scores={"team": 5, "opponent": 4}).status_code == 200
        act_as(COACH_B)
        assert sync(client, 4, TEAM_B, "Team-B").status_code == 200
        # A deleted game makes room.
        act_as(COACH_A)
        assert client.delete(f"/api/games/{game_id(1)}").status_code == 200
        assert sync(client, 3).status_code == 200

    def test_a_game_the_count_refuses_uses_none_of_the_days_allowance(self, client, monkeypatch):
        limit(monkeypatch, MAX_GAMES_PER_TEAM=1, NEW_GAMES_PER_USER_PER_DAY=5)
        assert sync(client, 1).status_code == 200
        for n in range(2, 5):
            refused_for_good(sync(client, n), 1)
        assert quotas.NEW_GAMES.used(COACH_A["id"]) == 1


def on_the_disk(n=1):
    """The bytes a game's folder holds: the game, its versions, its conflict backups."""
    return sum(f.stat().st_size for f in (config.GAMES_DIR / game_id(n)).rglob("*") if f.is_file())


def used():
    return quotas.GAME_BYTES.used(COACH_A["id"])


def point_at(minute):
    return {"players": ["Alice-7f3a"], "winner": "team",
            "startTimestamp": f"2026-10-03T10:{minute:02d}:00Z",
            "endTimestamp": f"2026-10-03T10:{minute + 1:02d}:00Z", "possessions": []}


def sync_a_copy_that_diverged(client, base, *minutes):
    """A sync from a device that had ``base`` when it went off line."""
    return client.post(f"/api/games/{game_id(1)}/sync", headers={"X-Base-Play": base},
                       json=game_body(points=[point_at(minute) for minute in minutes]))


class TestGameDataAnAccountAdds:
    def versions(self, n=1):
        return sorted((config.GAMES_DIR / game_id(n) / "versions").glob("*.json"))

    def backups(self):
        return list((config.GAMES_DIR / game_id(1) / "conflicts").glob("*.json"))

    def test_what_is_stored_is_counted_and_the_next_write_after_the_limit_is_refused(
            self, client, clock, monkeypatch):
        from storage import game_storage
        limit(monkeypatch, GAME_BYTES_PER_USER_PER_DAY=1)
        # Nothing stored yet: the first write goes through, though it is more than the day's worth.
        assert sync(client, 1).status_code == 200
        stored = self.versions()
        assert len(stored) == 1
        assert used() == on_the_disk() > stored[0].stat().st_size
        counted = used()
        before = game_storage.get_game_current(game_id(1))

        refused_for_the_day(sync(client, 1, scores={"team": 9, "opponent": 9}))
        # The refused write stored nothing: no version, and the game as it was.
        assert self.versions() == stored
        assert game_storage.get_game_current(game_id(1)) == before
        assert used() == counted

        # The next day it is stored.
        clock.now += 86400
        assert sync(client, 1, scores={"team": 9, "opponent": 9}).status_code == 200
        assert game_storage.get_game_current(game_id(1))["scores"]["team"] == 9

    def test_what_counts_is_what_the_games_folder_grew_by(self, client, monkeypatch):
        for score in range(3):
            assert sync(client, 1, scores={"team": score, "opponent": 0}).status_code == 200
            assert used() == on_the_disk()
        assert len(self.versions()) == 3
        assert sync(client, 2).status_code == 200
        assert used() == on_the_disk(1) + on_the_disk(2)

    def test_a_save_that_adds_no_more_than_pruning_removes_counts_nothing(self, client, monkeypatch):
        """A game keeps its newest versions and one a day of the older ones:
        from there on a long game's saves replace, and do not add."""
        from storage import game_storage
        monkeypatch.setattr(game_storage, "_prune_versions", functools.partial(
            game_storage._prune_versions, max_versions=3))
        for _ in range(12):
            assert sync(client, 1).status_code == 200
        assert len(self.versions()) == 4                 # three, and one for the day
        assert used() == on_the_disk()
        # A longer game replaces a shorter version: the difference counts.
        before = used()
        assert sync(client, 1, note="x" * 1000).status_code == 200
        assert 1000 < used() - before < 3000
        # And one that shrank again gives nothing back.
        before = used()
        for _ in range(4):
            assert sync(client, 1).status_code == 200
        assert used() == before > on_the_disk()

    def test_the_backup_of_a_losing_copy_counts_too(self, client):
        base = sync(client, 1, points=[point_at(0)]).json()["play"]
        assert sync(client, 1, points=[point_at(0), point_at(10)]).status_code == 200
        answer = sync_a_copy_that_diverged(client, base, 0, 11).json()
        assert answer["kept"] == "incoming"
        assert len(self.backups()) == 1
        assert used() == on_the_disk()
        # What was counted is the server's business and not in the answer.
        assert "grew" not in answer

    def test_and_one_that_replaces_an_older_backup_counts_the_difference(self, client, monkeypatch):
        from storage import game_storage
        monkeypatch.setattr(game_storage, "MAX_CONFLICT_BACKUPS", 1)
        base = sync(client, 1, points=[point_at(0)]).json()["play"]
        assert sync(client, 1, points=[point_at(0), point_at(10)]).status_code == 200
        for minute in range(11, 16):
            assert sync_a_copy_that_diverged(client, base, 0, minute).json()["kept"] == "incoming"
        assert len(self.backups()) == 1
        assert used() == on_the_disk()

    def test_the_allowance_is_each_accounts_own(self, client, monkeypatch):
        from storage import membership_storage
        membership_storage.create_membership(TEAM_A, COACH_B["id"], "coach")
        limit(monkeypatch, GAME_BYTES_PER_USER_PER_DAY=1)
        assert sync(client, 1).status_code == 200
        refused_for_the_day(sync(client, 1))
        act_as(COACH_B)
        assert sync(client, 1).status_code == 200

    def test_a_restore_stores_a_version_and_counts_like_a_sync(self, client, monkeypatch):
        limit(monkeypatch, GAME_BYTES_PER_USER_PER_DAY=10**9)
        assert sync(client, 1).status_code == 200
        first = self.versions()[0]
        assert client.post(f"/api/games/{game_id(1)}/restore/{first.stem}").status_code == 200
        stored = self.versions()
        assert len(stored) == 2
        assert used() == on_the_disk()

        limit(monkeypatch, GAME_BYTES_PER_USER_PER_DAY=1)
        refused_for_the_day(client.post(f"/api/games/{game_id(1)}/restore/{first.stem}"))
        assert self.versions() == stored

    def test_changes_that_store_no_version_are_not_held_to_it(self, client, monkeypatch):
        from storage import game_storage
        assert sync(client, 1).status_code == 200
        limit(monkeypatch, GAME_BYTES_PER_USER_PER_DAY=1)
        refused_for_the_day(sync(client, 1))
        # Ending a game and labelling it rewrite the game in place.
        ended = client.patch(f"/api/games/{game_id(1)}/end", json={})
        assert ended.status_code == 200
        labelled = client.patch(f"/api/games/{game_id(1)}/phase", json={"phase": "Pool A"})
        assert labelled.status_code == 200
        assert game_storage.get_game_current(game_id(1))["phase"] == "Pool A"
        assert len(self.versions()) == 1

    def test_a_squad_edit_counts_what_it_adds_and_is_never_refused(self, client, monkeypatch):
        """It stores no version either, but a squad can be long."""
        def edit(hour, players):
            squad = {"players": [{"id": f"Bob-p{n:03d}", "name": "Bob"} for n in range(players)],
                     "capturedAt": f"2026-10-03T{hour}:00:00Z"}
            return client.patch(f"/api/games/{game_id(1)}/scrimmage", json={"rosterSnapshot": squad})

        assert sync(client, 1, scrimmageId="Practice-1a2b").status_code == 200
        before = used()
        assert edit(11, players=60).status_code == 200
        assert used() == on_the_disk() > before + 1500
        # One that makes the game smaller gives nothing back.
        most = used()
        assert edit(12, players=1).status_code == 200
        assert used() == most > on_the_disk()
        limit(monkeypatch, GAME_BYTES_PER_USER_PER_DAY=1)
        assert edit(13, players=60).status_code == 200
        refused_for_the_day(sync(client, 1))


# =============================================================================
# Events
# =============================================================================

def new_event(client, name, team_id=TEAM_A):
    return client.post("/api/events", json={"name": name, "teamId": team_id})


class TestEventsOfATeam:
    def test_one_over_the_count_is_refused_and_nothing_is_created(self, client, monkeypatch):
        from storage import event_storage
        limit(monkeypatch, MAX_EVENTS_PER_TEAM=2)
        first = new_event(client, "Fall Cup")
        assert first.status_code == 200
        assert new_event(client, "Winter Cup").status_code == 200
        refused_for_good(new_event(client, "Spring Cup"), 2)
        assert len(event_storage.list_team_events(TEAM_A)) == 2

        # An event the team has can still be changed, and deleting one makes room.
        event_id = first.json()["event_id"]
        changed = client.put(f"/api/events/{event_id}", json={"name": "Fall Cup 2026", "teamId": TEAM_A})
        assert changed.status_code == 200
        assert client.delete(f"/api/events/{event_id}").status_code == 200
        assert new_event(client, "Spring Cup").status_code == 200

    def test_an_event_record_has_a_size(self, client, monkeypatch):
        """When it is created and when it is changed."""
        from storage import event_storage
        limit(monkeypatch, MAX_EVENT_BYTES=2000)
        def event(notes):
            return {"name": "Fall Cup", "teamId": TEAM_A, "notes": "x" * notes}
        too_large = client.post("/api/events", json=event(2000))
        assert too_large.status_code == 400 and "2000 bytes" in too_large.json()["detail"]
        assert event_storage.list_team_events(TEAM_A) == []
        made = client.post("/api/events", json=event(1000))
        assert made.status_code == 200
        made = f"/api/events/{made.json()['event_id']}"
        assert client.put(made, json=event(2000)).status_code == 400
        assert len(client.get(made).json()["notes"]) == 1000

    def test_the_count_is_each_teams_own(self, client, monkeypatch):
        limit(monkeypatch, MAX_EVENTS_PER_TEAM=1)
        assert new_event(client, "Fall Cup").status_code == 200
        refused_for_good(new_event(client, "Winter Cup"), 1)
        act_as(COACH_B)
        assert new_event(client, "Fall Cup", TEAM_B).status_code == 200

    def test_a_days_allowance_of_new_events_whatever_became_of_them(self, client, clock, monkeypatch):
        limit(monkeypatch, NEW_EVENTS_PER_USER_PER_DAY=2)
        made = new_event(client, "Fall Cup").json()["event_id"]
        assert client.delete(f"/api/events/{made}").status_code == 200
        second = new_event(client, "Winter Cup").json()["event_id"]
        refused_for_the_day(new_event(client, "Spring Cup"))
        # Changing one is not creating one, and somebody else's day is their own.
        assert client.put(f"/api/events/{second}",
                          json={"name": "Winter Cup 2026", "teamId": TEAM_A}).status_code == 200
        act_as(COACH_B)
        assert new_event(client, "Fall Cup", TEAM_B).status_code == 200
        act_as(COACH_A)
        clock.now += 86400
        assert new_event(client, "Spring Cup").status_code == 200

    def test_an_event_that_is_refused_for_another_reason_uses_none_of_the_days_allowance(
            self, client, monkeypatch):
        limit(monkeypatch, MAX_EVENTS_PER_TEAM=1, NEW_EVENTS_PER_USER_PER_DAY=5)
        assert new_event(client, "Fall Cup", TEAM_B).status_code == 403    # not their team
        assert quotas.NEW_EVENTS.used(COACH_A["id"]) == 0
        assert new_event(client, "Fall Cup").status_code == 200
        for _ in range(3):
            refused_for_good(new_event(client, "Winter Cup"), 1)
        assert quotas.NEW_EVENTS.used(COACH_A["id"]) == 1


# =============================================================================
# Share links
# =============================================================================

class TestShareLinks:
    @pytest.fixture
    def game(self, client):
        assert sync(client, 1).status_code == 200
        return game_id(1)

    @pytest.fixture
    def event(self, client):
        return new_event(client, "Fall Cup").json()["event_id"]

    def share(self, client, target):
        return client.post(f"/api/{target}/share")

    @pytest.mark.parametrize("kind", ["games", "events"])
    def test_only_links_that_work_count(self, client, game, event, kind, monkeypatch):
        from storage import share_storage
        from storage.file_utils import atomic_write_json
        target = f"games/{game}" if kind == "games" else f"events/{event}"
        links = share_storage.list_game_shares if kind == "games" else share_storage.list_event_shares
        limit(monkeypatch, MAX_SHARE_LINKS_PER_TARGET=2)
        first = self.share(client, target)
        assert first.status_code == 200
        assert self.share(client, target).status_code == 200
        refused_for_good(self.share(client, target), 2)
        assert len(links(target.split("/")[1])) == 2

        # A revoked link no longer counts.
        assert client.delete(f"/api/shares/{first.json()['share']['id']}").status_code == 200
        third = self.share(client, target)
        assert third.status_code == 200
        refused_for_good(self.share(client, target), 2)

        # Nor does one that has expired.
        share = share_storage.get_share(third.json()["share"]["id"])
        share["expiresAt"] = "2020-01-01T00:00:00+00:00"
        atomic_write_json(share_storage._share_file(share["id"]), share)
        assert self.share(client, target).status_code == 200

    def test_each_game_and_each_event_has_its_own_count(self, client, game, event, monkeypatch):
        limit(monkeypatch, MAX_SHARE_LINKS_PER_TARGET=1)
        assert self.share(client, f"games/{game}").status_code == 200
        refused_for_good(self.share(client, f"games/{game}"), 1)
        assert sync(client, 2).status_code == 200
        assert self.share(client, f"games/{game_id(2)}").status_code == 200
        assert self.share(client, f"events/{event}").status_code == 200
        refused_for_good(self.share(client, f"events/{event}"), 1)

    def test_a_days_allowance_of_new_links_whatever_became_of_them(
            self, client, game, event, clock, monkeypatch):
        limit(monkeypatch, NEW_SHARE_LINKS_PER_USER_PER_DAY=3)
        made = self.share(client, f"games/{game}")
        assert client.delete(f"/api/shares/{made.json()['share']['id']}").status_code == 200
        assert self.share(client, f"games/{game}").status_code == 200
        assert self.share(client, f"events/{event}").status_code == 200
        refused_for_the_day(self.share(client, f"games/{game}"))
        refused_for_the_day(self.share(client, f"events/{event}"))
        clock.now += 86400
        assert self.share(client, f"games/{game}").status_code == 200

    def test_a_link_the_count_refuses_uses_none_of_the_days_allowance(self, client, game, monkeypatch):
        limit(monkeypatch, MAX_SHARE_LINKS_PER_TARGET=1, NEW_SHARE_LINKS_PER_USER_PER_DAY=5)
        assert self.share(client, f"games/{game}").status_code == 200
        for _ in range(3):
            refused_for_good(self.share(client, f"games/{game}"), 1)
        assert quotas.NEW_SHARE_LINKS.used(COACH_A["id"]) == 1


# =============================================================================
# Invites
# =============================================================================

def invite(client, role="viewer", team_id=TEAM_A):
    return client.post(f"/api/teams/{team_id}/invites", json={"role": role})


class TestInvites:
    def test_invites_of_a_team_that_can_still_be_used(self, client, monkeypatch):
        from storage import invite_storage
        limit(monkeypatch, MAX_OPEN_INVITES_PER_TEAM=2)
        first = invite(client)
        assert first.status_code == 200
        second = invite(client, "coach")
        assert second.status_code == 200
        refused_for_good(invite(client), 2)
        assert len(invite_storage.list_team_invites(TEAM_A)) == 2

        # A revoked invite no longer counts.
        assert client.delete(f"/api/invites/{first.json()['invite']['id']}").status_code == 200
        assert invite(client).status_code == 200
        refused_for_good(invite(client), 2)

        # Nor does one that was used up: a coach invite is for one person.
        act_as(VIEWER)
        assert client.post(f"/api/invites/{second.json()['code']}/redeem").status_code == 200
        act_as(COACH_A)
        assert invite(client).status_code == 200

    def test_the_count_is_each_teams_own(self, client, monkeypatch):
        limit(monkeypatch, MAX_OPEN_INVITES_PER_TEAM=1)
        assert invite(client).status_code == 200
        refused_for_good(invite(client), 1)
        act_as(COACH_B)
        assert invite(client, team_id=TEAM_B).status_code == 200

    def test_a_days_allowance_of_new_invites_whatever_became_of_them(self, client, clock, monkeypatch):
        limit(monkeypatch, NEW_INVITES_PER_USER_PER_DAY=2)
        made = invite(client)
        assert client.delete(f"/api/invites/{made.json()['invite']['id']}").status_code == 200
        assert invite(client).status_code == 200
        refused_for_the_day(invite(client))
        # Somebody else's day is their own.
        act_as(COACH_B)
        assert invite(client, team_id=TEAM_B).status_code == 200
        act_as(COACH_A)
        clock.now += 86400
        assert invite(client).status_code == 200

    def test_an_invite_the_count_refuses_uses_none_of_the_days_allowance(self, client, monkeypatch):
        limit(monkeypatch, MAX_OPEN_INVITES_PER_TEAM=1, NEW_INVITES_PER_USER_PER_DAY=5)
        assert invite(client).status_code == 200
        for _ in range(3):
            refused_for_good(invite(client), 1)
        assert quotas.NEW_INVITES.used(COACH_A["id"]) == 1


# =============================================================================
# Players
# =============================================================================

def player(client, n, **changes):
    """The n-th new player: Bob, Charlie and so on."""
    name = ["Bob", "Charlie", "Dana", "Eve", "Hank", "Iris"][n - 1]
    body = {"id": f"{name}-p{n:03d}", "name": name, "teamId": TEAM_A}
    body.update(changes)
    return client.post("/api/players", json=body)


class TestPlayersAnAccountAdds:
    def test_a_days_allowance_of_new_players(self, client, clock, monkeypatch):
        from storage import player_storage
        limit(monkeypatch, NEW_PLAYERS_PER_USER_PER_DAY=2)
        assert player(client, 1).status_code == 200
        assert player(client, 2).status_code == 200
        refused_for_the_day(player(client, 3))
        assert not player_storage.player_exists("Dana-p003")
        # A player who has a record can still be changed.
        changed = player(client, 1, name="Zoe")
        assert changed.status_code == 200
        assert changed.json()["status"] == "updated"
        # Somebody else's day is their own, and the next day starts the count again.
        act_as(COACH_B)
        assert player(client, 4, teamId=TEAM_B).status_code == 200
        act_as(COACH_A)
        clock.now += 86400
        assert player(client, 3).status_code == 200

    def test_a_player_the_caller_may_not_add_counts_nothing(self, client, monkeypatch):
        limit(monkeypatch, NEW_PLAYERS_PER_USER_PER_DAY=1)
        act_as(COACH_B)                               # not on Team A
        for n in range(1, 4):
            assert player(client, n).status_code == 403
        assert quotas.NEW_PLAYERS.used(COACH_B["id"]) == 0
        assert player(client, 1, teamId=TEAM_B).status_code == 200

    def test_a_player_record_has_a_size(self, client, monkeypatch):
        """Counting records bounds what they take up only if one is bounded."""
        from storage import player_storage
        limit(monkeypatch, MAX_PLAYER_BYTES=2000)
        too_large = player(client, 1, position="x" * 2000)
        assert too_large.status_code == 400
        assert "2000 bytes" in too_large.json()["detail"]
        assert not player_storage.player_exists("Bob-p001")
        # The record is measured as it would be stored: a long name is cut, not refused.
        assert player(client, 1, name="Bob" * 1000).status_code == 200
        # Changing a record is held to the same.
        grown = {"name": "Bob", "position": "x" * 2000}
        assert player(client, 1, position="x" * 2000).status_code == 400
        assert client.put("/api/players/Bob-p001", json=grown).status_code == 400
        assert "position" not in player_storage.get_player("Bob-p001")


# =============================================================================
# Pictures for a team icon
# =============================================================================

class TestPicturesFetched:
    @pytest.fixture
    def fetches(self, monkeypatch):
        """The errand itself, replaced: the addresses it was sent to."""
        from routers import misc
        asked = []

        async def icon_from(url, who):
            asked.append(url)
            return "data:image/png;base64,AAAA"

        monkeypatch.setattr(misc.image_errand, "icon_from", icon_from)
        return asked

    def fetch(self, client, n=1):
        return client.post("/api/proxy-image", json={"url": f"https://example.org/{n}.png"})

    def test_so_many_a_minute(self, client, fetches, clock, monkeypatch):
        limit(monkeypatch, IMAGE_FETCHES_PER_USER_PER_MINUTE=2)
        clock.now = START_OF_A_DAY + 3600 + 20           # 20 s into a minute
        assert self.fetch(client, 1).status_code == 200
        assert self.fetch(client, 2).status_code == 200
        refused = self.fetch(client, 3)
        assert refused.status_code == 429
        assert int(refused.headers["Retry-After"]) == 41  # until the minute is surely over
        assert "minute" in refused.json()["detail"]
        # Nothing was fetched for the refused request.
        assert fetches == ["https://example.org/1.png", "https://example.org/2.png"]
        # Somebody else's minute is their own.
        act_as(COACH_B)
        assert self.fetch(client, 3).status_code == 200
        act_as(COACH_A)
        clock.now += 41
        assert self.fetch(client, 3).status_code == 200

    def test_so_many_a_day(self, client, fetches, clock, monkeypatch):
        limit(monkeypatch, IMAGE_FETCHES_PER_USER_PER_MINUTE=100, IMAGE_FETCHES_PER_USER_PER_DAY=3)
        for n in range(3):
            assert self.fetch(client, n).status_code == 200
        refused_for_the_day(self.fetch(client, 9))
        assert len(fetches) == 3
        act_as(COACH_B)
        assert self.fetch(client, 9).status_code == 200
        act_as(COACH_A)
        clock.now += 86400
        assert self.fetch(client, 9).status_code == 200

    def test_a_request_that_one_of_them_refuses_uses_none_of_the_other(
            self, client, fetches, clock, monkeypatch):
        limit(monkeypatch, IMAGE_FETCHES_PER_USER_PER_MINUTE=2, IMAGE_FETCHES_PER_USER_PER_DAY=3)
        assert self.fetch(client, 1).status_code == 200
        assert self.fetch(client, 2).status_code == 200
        for n in range(4):
            assert "minute" in self.fetch(client, n).json()["detail"]
        assert quotas.IMAGE_FETCHES_A_DAY.used(COACH_A["id"]) == 2
        clock.now += 60
        assert self.fetch(client, 3).status_code == 200
        # The day is used up, and the answer keeps saying so.
        for n in range(4):
            refused_for_the_day(self.fetch(client, n))
        assert quotas.IMAGE_FETCHES_A_MINUTE.used(COACH_A["id"]) == 1
        assert len(fetches) == 3

    def test_a_request_without_an_address_is_not_counted(self, client, fetches, monkeypatch):
        limit(monkeypatch, IMAGE_FETCHES_PER_USER_PER_MINUTE=1)
        for _ in range(3):
            assert client.post("/api/proxy-image", json={}).status_code == 400
        assert self.fetch(client).status_code == 200

    def test_an_address_that_gives_no_picture_counts_all_the_same(self, client, monkeypatch):
        limit(monkeypatch, IMAGE_FETCHES_PER_USER_PER_MINUTE=2)
        for _ in range(2):
            assert client.post("/api/proxy-image", json={"url": "not an address"}).status_code == 400
        assert client.post("/api/proxy-image", json={"url": "not an address"}).status_code == 429


# =============================================================================
# Room on the disk
# =============================================================================

class TestRoomOnTheDisk:
    """Backups of a game stop before the disk is full, so that the games
    themselves can still be saved."""

    @pytest.fixture
    def free(self, monkeypatch):
        """Say how much is free, for the check alone."""
        from storage import game_storage
        usage = namedtuple("usage", "total used free")
        room = {"free": 10**12}
        monkeypatch.setattr(game_storage.shutil, "disk_usage",
                            lambda path: usage(10**12, 0, room["free"]))
        return room

    def folder(self, kind):
        return sorted((config.GAMES_DIR / game_id(1) / kind).glob("*.json"))

    def test_with_little_room_a_game_is_saved_without_a_version(
            self, client, free, monkeypatch, caplog):
        from storage import game_storage
        limit(monkeypatch, KEEP_FREE_DISK_BYTES=1000)
        assert sync(client, 1).status_code == 200
        assert len(self.folder("versions")) == 1
        free["free"] = 999
        saved = sync(client, 1, scores={"team": 7, "opponent": 1})
        assert saved.status_code == 200
        assert game_storage.get_game_current(game_id(1))["scores"]["team"] == 7
        assert len(self.folder("versions")) == 1
        # Whoever runs the server can read why, and is not sent looking for
        # a folder with the wrong owner.
        [said] = [r.getMessage() for r in caplog.records if "VERSION BACKUP FAILED" in r.getMessage()]
        assert "the disk is nearly full" in said and "when 1000 bytes are free" in said
        assert "permissions" not in said
        assert used() == on_the_disk()
        # With room again, the next save stores a version again.
        free["free"] = 1000
        assert sync(client, 1).status_code == 200
        assert len(self.folder("versions")) == 2

    @pytest.mark.parametrize("minutes,kept,lost", [((0, 11), "incoming", 10), ((0, 9), "server", 9)],
                             ids=["the server's copy loses", "the device's copy loses"])
    def test_a_losing_copy_is_backed_up_all_the_same(
            self, client, free, monkeypatch, minutes, kept, lost):
        """It is nowhere else: the server's copy may have been saved without
        a version, and the device takes over the copy that was kept."""
        limit(monkeypatch, KEEP_FREE_DISK_BYTES=1000)
        base = sync(client, 1, points=[point_at(0)]).json()["play"]
        free["free"] = 999
        assert sync(client, 1, points=[point_at(0), point_at(10)]).status_code == 200
        answer = sync_a_copy_that_diverged(client, base, *minutes)
        assert answer.status_code == 200, answer.text
        assert answer.json()["kept"] == kept
        [backup] = self.folder("conflicts")
        assert answer.json()["conflict"]["backup"] == backup.name
        assert json.loads(backup.read_text())["points"] == [point_at(0), point_at(lost)]
        assert used() == on_the_disk()

    def goals(self):
        """The team's goals in the stored game, and in each of its versions."""
        def of(path):
            return json.loads(path.read_text())["scores"]["team"]
        return of(config.GAMES_DIR / game_id(1) / "current.json"), [of(v) for v in self.folder("versions")]

    def restore(self, client, version):
        return client.post(f"/api/games/{game_id(1)}/restore/{version.stem}")

    def test_a_restore_loses_nothing_that_was_saved_with_little_room(
            self, client, free, monkeypatch, caplog):
        """What it replaces has no version of its own then: it gets one, or
        there is no restore."""
        limit(monkeypatch, KEEP_FREE_DISK_BYTES=1000)
        assert sync(client, 1).status_code == 200
        [first] = self.folder("versions")
        free["free"] = 999
        assert sync(client, 1, scores={"team": 7, "opponent": 1}).status_code == 200
        assert self.goals() == (7, [2])

        counted = used()
        refused = self.restore(client, first)
        assert refused.status_code == 503 and "nothing was restored" in refused.json()["detail"]
        assert self.goals() == (7, [2]) and used() == counted
        assert "No version of game" in caplog.text and "nearly full" in caplog.text

        free["free"] = 1000
        assert self.restore(client, first).status_code == 200
        assert self.goals() == (2, [2, 7, 2])
        assert used() == on_the_disk()
        # And so the restore can be undone.
        assert self.restore(client, self.folder("versions")[1]).status_code == 200
        assert self.goals() == (7, [2, 7, 2, 7])

    def test_one_that_would_lose_nothing_goes_through_with_little_room(self, client, free, monkeypatch):
        """The state it replaces has a version, and so has the one it brings back."""
        limit(monkeypatch, KEEP_FREE_DISK_BYTES=1000)
        assert sync(client, 1).status_code == 200
        assert sync(client, 1, scores={"team": 7, "opponent": 1}).status_code == 200
        free["free"] = 999
        first, second = self.folder("versions")
        for version, goals in ((first, 2), (second, 7), (first, 2)):
            assert self.restore(client, version).status_code == 200
            assert self.goals() == (goals, [2, 7])

    def test_a_restore_does_not_count_on_a_version_that_it_prunes(self, client, free, monkeypatch):
        """Brought back with little room, a game is held by an old version
        alone. The next restore has room, so it writes one of its own and
        thins out the old ones."""
        from storage import game_storage
        limit(monkeypatch, KEEP_FREE_DISK_BYTES=1000)
        # The three newest are kept, and the last of a day before them.
        monkeypatch.setattr(game_storage, "_prune_versions", functools.partial(
            game_storage._prune_versions, max_versions=3))
        for goals in range(1, 7):
            assert sync(client, 1, scores={"team": goals, "opponent": 1}).status_code == 200
        assert self.goals() == (6, [3, 4, 5, 6])
        oldest, _, five, _ = self.folder("versions")
        free["free"] = 999
        assert self.restore(client, oldest).status_code == 200
        assert self.goals() == (3, [3, 4, 5, 6])
        free["free"] = 1000
        assert self.restore(client, five).status_code == 200
        assert self.goals() == (5, [5, 6, 3, 5])

    def test_a_version_that_does_not_exist_is_not_found_with_little_room_either(
            self, client, free, monkeypatch):
        limit(monkeypatch, KEEP_FREE_DISK_BYTES=1000)
        assert sync(client, 1).status_code == 200
        free["free"] = 999
        assert client.post(f"/api/games/{game_id(1)}/restore/2020-01-01T00-00-00").status_code == 404

    def test_a_disk_that_cannot_be_asked_is_written_to(self, client, monkeypatch):
        from storage import game_storage
        def no_answer(path):
            raise OSError("no such device")
        monkeypatch.setattr(game_storage.shutil, "disk_usage", no_answer)
        limit(monkeypatch, KEEP_FREE_DISK_BYTES=1000)
        assert sync(client, 1).status_code == 200
        assert len(self.folder("versions")) == 1

    def test_nothing_switches_it_off(self, client, free, monkeypatch):
        limit(monkeypatch, KEEP_FREE_DISK_BYTES=0)
        free["free"] = 0
        assert sync(client, 1).status_code == 200
        [version] = self.folder("versions")
        assert client.post(f"/api/games/{game_id(1)}/restore/{version.stem}").status_code == 200

    def test_a_test_does_not_depend_on_the_machines_own_disk(self, client):
        assert config.KEEP_FREE_DISK_BYTES == 0


# =============================================================================
# Switching the limits off
# =============================================================================

class TestSwitches:
    def test_a_limit_of_nothing_switches_that_limit_off(self, client, monkeypatch):
        limit(monkeypatch, MAX_TEAMS_PER_USER=0, NEW_TEAMS_PER_USER_PER_DAY=0,
              MAX_EVENTS_PER_TEAM=0, NEW_EVENTS_PER_USER_PER_DAY=0,
              NEW_GAMES_PER_USER_PER_DAY=0, MAX_GAMES_PER_TEAM=0,
              GAME_BYTES_PER_USER_PER_DAY=0)
        for n in range(1, 6):
            assert new_team(client, n).status_code == 200
            assert new_event(client, f"Cup {n}").status_code == 200
            assert sync(client, n).status_code == 200
        # And nothing is kept for a limit that is off.
        for allowance in quotas._ALL:
            assert not allowance._used

    def test_nothing_is_counted_on_a_server_without_sign_in(self, client, monkeypatch):
        """Every request there is the same stand-in user."""
        from routers import misc

        async def icon_from(url, who):
            return "data:image/png;base64,AAAA"

        monkeypatch.setattr(misc.image_errand, "icon_from", icon_from)
        monkeypatch.setenv("BREAKSIDE_AUTH_REQUIRED", "false")
        assert not config.auth_required()
        limit(monkeypatch, MAX_TEAMS_PER_USER=1, NEW_TEAMS_PER_USER_PER_DAY=1,
              MAX_EVENTS_PER_TEAM=1, NEW_EVENTS_PER_USER_PER_DAY=1,
              NEW_GAMES_PER_USER_PER_DAY=1, MAX_GAMES_PER_TEAM=1,
              GAME_BYTES_PER_USER_PER_DAY=1, NEW_PLAYERS_PER_USER_PER_DAY=1,
              MAX_SHARE_LINKS_PER_TARGET=1, NEW_SHARE_LINKS_PER_USER_PER_DAY=1,
              MAX_OPEN_INVITES_PER_TEAM=1, NEW_INVITES_PER_USER_PER_DAY=1,
              IMAGE_FETCHES_PER_USER_PER_MINUTE=1, IMAGE_FETCHES_PER_USER_PER_DAY=1)
        for n in range(1, 4):
            assert new_team(client, n).status_code == 200
            assert new_event(client, f"Cup {n}").status_code == 200
            assert sync(client, n).status_code == 200
            assert sync(client, n, scores={"team": n, "opponent": 0}).status_code == 200
            assert player(client, n).status_code == 200
            assert client.post(f"/api/games/{game_id(1)}/share").status_code == 200
            assert invite(client).status_code == 200
            assert client.post("/api/proxy-image",
                               json={"url": f"https://example.org/{n}.png"}).status_code == 200
        for allowance in quotas._ALL:
            assert not allowance._used

    def test_the_real_limits_are_far_above_what_coaching_does(self):
        """A reminder next to the numbers: the app's offline queue gives up
        on a write that keeps being refused, so the routes it writes to
        (games, teams, players) must not meet a limit by coaching. Each
        figure is the most that one account could honestly come to: one that
        sets up, or keeps the statistics of, a whole league."""
        league = 60                                   # teams
        long_game = 35 * 1024 * 1024                  # what one leaves on the disk
        assert config.MAX_TEAMS_PER_USER >= 2 * league
        assert config.NEW_TEAMS_PER_USER_PER_DAY > league
        assert config.NEW_PLAYERS_PER_USER_PER_DAY >= league * 25
        assert config.NEW_EVENTS_PER_USER_PER_DAY > league
        assert config.NEW_INVITES_PER_USER_PER_DAY >= 4 * league
        assert config.IMAGE_FETCHES_PER_USER_PER_DAY >= 3 * league
        assert config.NEW_GAMES_PER_USER_PER_DAY >= 200
        assert config.GAME_BYTES_PER_USER_PER_DAY >= 100 * long_game
        assert config.MAX_GAMES_PER_TEAM >= 1000
        assert config.MAX_EVENTS_PER_TEAM >= 100
