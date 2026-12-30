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
import pytest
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
    return client.post("/api/teams", json={
        "id": f"Team-{n}-new{n}", "name": f"Team {n}", "playerIds": [], "lines": []})


class TestTeamsAnAccountCoaches:
    def test_one_over_the_count_is_refused_and_nothing_is_created(self, client, monkeypatch):
        from storage import team_storage
        limit(monkeypatch, MAX_TEAMS_PER_USER=3)     # COACH_A coaches one already
        assert new_team(client, 1).status_code == 200
        assert new_team(client, 2).status_code == 200
        refused_for_good(new_team(client, 3), 3)
        assert not team_storage.team_exists("Team-3-new3")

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


# =============================================================================
# Games
# =============================================================================

class TestGamesATeamStarts:
    def test_a_days_allowance_of_new_games(self, client, clock, monkeypatch):
        from storage import game_storage
        limit(monkeypatch, NEW_GAMES_PER_TEAM_PER_DAY=2)
        assert sync(client, 1).status_code == 200
        assert sync(client, 2).status_code == 200
        refused_for_the_day(sync(client, 3))
        # Nothing of the refused game is stored, not even its directory.
        assert not game_storage.game_exists(game_id(3))
        assert not (config.GAMES_DIR / game_id(3)).exists()
        # A game that is stored is synced as before.
        assert sync(client, 1, scores={"team": 3, "opponent": 1}).status_code == 200
        assert game_storage.get_game_current(game_id(1))["scores"]["team"] == 3
        # The next day the team can start games again.
        clock.now += 86400
        assert sync(client, 3).status_code == 200

    def test_the_allowance_is_each_teams_own(self, client, monkeypatch):
        limit(monkeypatch, NEW_GAMES_PER_TEAM_PER_DAY=1)
        assert sync(client, 1).status_code == 200
        refused_for_the_day(sync(client, 2))
        act_as(COACH_B)
        assert sync(client, 3, TEAM_B, "Team-B").status_code == 200

    def test_a_game_the_caller_may_not_record_uses_none_of_the_teams_allowance(self, client, monkeypatch):
        limit(monkeypatch, NEW_GAMES_PER_TEAM_PER_DAY=1)
        act_as(COACH_B)                               # not on Team A
        for n in range(1, 4):
            assert sync(client, n).status_code == 403
        assert quotas.NEW_GAMES.used(TEAM_A) == 0
        act_as(COACH_A)
        assert sync(client, 1).status_code == 200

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
        limit(monkeypatch, MAX_GAMES_PER_TEAM=1, NEW_GAMES_PER_TEAM_PER_DAY=5)
        assert sync(client, 1).status_code == 200
        for n in range(2, 5):
            refused_for_good(sync(client, n), 1)
        assert quotas.NEW_GAMES.used(TEAM_A) == 1


class TestGameDataAnAccountStores:
    def versions(self, n=1):
        return sorted((config.GAMES_DIR / game_id(n) / "versions").glob("*.json"))

    def test_what_is_stored_is_counted_and_the_next_write_after_the_limit_is_refused(
            self, client, clock, monkeypatch):
        from storage import game_storage
        limit(monkeypatch, GAME_BYTES_PER_USER_PER_DAY=1)
        # Nothing stored yet: the first write goes through, though it is more than the day's worth.
        assert sync(client, 1).status_code == 200
        stored = self.versions()
        assert len(stored) == 1
        assert quotas.GAME_BYTES.used(COACH_A["id"]) == stored[0].stat().st_size > 1
        before = game_storage.get_game_current(game_id(1))

        refused_for_the_day(sync(client, 1, scores={"team": 9, "opponent": 9}))
        # The refused write stored nothing: no version, and the game as it was.
        assert self.versions() == stored
        assert game_storage.get_game_current(game_id(1)) == before
        assert quotas.GAME_BYTES.used(COACH_A["id"]) == stored[0].stat().st_size

        # The next day it is stored.
        clock.now += 86400
        assert sync(client, 1, scores={"team": 9, "opponent": 9}).status_code == 200
        assert game_storage.get_game_current(game_id(1))["scores"]["team"] == 9

    def test_every_stored_version_adds_its_own_size(self, client, monkeypatch):
        limit(monkeypatch, GAME_BYTES_PER_USER_PER_DAY=10**9)
        for score in range(3):
            assert sync(client, 1, scores={"team": score, "opponent": 0}).status_code == 200
        sizes = [version.stat().st_size for version in self.versions()]
        assert len(sizes) == 3
        assert quotas.GAME_BYTES.used(COACH_A["id"]) == sum(sizes)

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
        used = quotas.GAME_BYTES.used(COACH_A["id"])
        assert client.post(f"/api/games/{game_id(1)}/restore/{first.stem}").status_code == 200
        stored = self.versions()
        assert len(stored) == 2
        newest = max(stored, key=lambda version: version.stat().st_mtime_ns)
        assert quotas.GAME_BYTES.used(COACH_A["id"]) == used + newest.stat().st_size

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

    def test_the_count_is_each_teams_own(self, client, monkeypatch):
        limit(monkeypatch, MAX_EVENTS_PER_TEAM=1)
        assert new_event(client, "Fall Cup").status_code == 200
        refused_for_good(new_event(client, "Winter Cup"), 1)
        act_as(COACH_B)
        assert new_event(client, "Fall Cup", TEAM_B).status_code == 200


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

    def test_working_links_of_one_game(self, client, game, monkeypatch):
        from storage import share_storage
        from storage.file_utils import atomic_write_json
        limit(monkeypatch, MAX_SHARE_LINKS_PER_TARGET=2)
        first = self.share(client, f"games/{game}")
        assert first.status_code == 200
        assert self.share(client, f"games/{game}").status_code == 200
        refused_for_good(self.share(client, f"games/{game}"), 2)
        assert len(share_storage.list_game_shares(game)) == 2

        # A revoked link no longer counts.
        assert client.delete(f"/api/shares/{first.json()['share']['id']}").status_code == 200
        third = self.share(client, f"games/{game}")
        assert third.status_code == 200
        refused_for_good(self.share(client, f"games/{game}"), 2)

        # Nor does one that has expired.
        share = share_storage.get_share(third.json()["share"]["id"])
        share["expiresAt"] = "2020-01-01T00:00:00+00:00"
        atomic_write_json(share_storage._share_file(share["id"]), share)
        assert self.share(client, f"games/{game}").status_code == 200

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
        clock.now += 86400
        assert invite(client).status_code == 200


# =============================================================================
# Players
# =============================================================================

def player(client, n, **changes):
    body = {"id": f"Player{n}-p{n:03d}", "name": f"Player {n}", "teamId": TEAM_A}
    body.update(changes)
    return client.post("/api/players", json=body)


class TestPlayersAnAccountAdds:
    def test_a_days_allowance_of_new_players(self, client, clock, monkeypatch):
        from storage import player_storage
        limit(monkeypatch, NEW_PLAYERS_PER_USER_PER_DAY=2)
        assert player(client, 1).status_code == 200
        assert player(client, 2).status_code == 200
        refused_for_the_day(player(client, 3))
        assert not player_storage.player_exists("Player3-p003")
        # A player who has a record can still be changed.
        changed = player(client, 1, name="Player One")
        assert changed.status_code == 200
        assert changed.json()["status"] == "updated"
        # Somebody else's day is their own, and the next day starts the count again.
        act_as(COACH_B)
        assert client.post("/api/players", json={
            "id": "Player9-p009", "name": "Player 9", "teamId": TEAM_B}).status_code == 200
        act_as(COACH_A)
        clock.now += 86400
        assert player(client, 3).status_code == 200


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

    def test_a_request_without_an_address_is_not_counted(self, client, fetches, monkeypatch):
        limit(monkeypatch, IMAGE_FETCHES_PER_USER_PER_MINUTE=1)
        for _ in range(3):
            assert client.post("/api/proxy-image", json={}).status_code == 400
        assert self.fetch(client).status_code == 200

    def test_an_address_that_is_refused_is_counted_all_the_same(self, client, monkeypatch):
        """Asking for addresses the server will not fetch is what the brake is for."""
        limit(monkeypatch, IMAGE_FETCHES_PER_USER_PER_MINUTE=2)
        for _ in range(2):
            assert client.post(
                "/api/proxy-image", json={"url": "http://127.0.0.1/x.png"}).status_code == 400
        assert client.post(
            "/api/proxy-image", json={"url": "http://127.0.0.1/x.png"}).status_code == 429


# =============================================================================
# Switching the limits off
# =============================================================================

class TestSwitches:
    def test_a_limit_of_nothing_switches_that_limit_off(self, client, monkeypatch):
        limit(monkeypatch, MAX_TEAMS_PER_USER=0, NEW_TEAMS_PER_USER_PER_DAY=0,
              MAX_EVENTS_PER_TEAM=0, NEW_GAMES_PER_TEAM_PER_DAY=0, MAX_GAMES_PER_TEAM=0,
              GAME_BYTES_PER_USER_PER_DAY=0)
        for n in range(1, 6):
            assert new_team(client, n).status_code == 200
            assert new_event(client, f"Cup {n}").status_code == 200
            assert sync(client, n).status_code == 200
        # And nothing is kept for a limit that is off.
        assert quotas.NEW_TEAMS.used(COACH_A["id"]) == 0
        assert quotas.NEW_GAMES.used(TEAM_A) == 0
        assert quotas.GAME_BYTES.used(COACH_A["id"]) == 0

    def test_nothing_is_counted_on_a_server_without_sign_in(self, client, monkeypatch):
        """Every request there is the same stand-in user."""
        monkeypatch.setenv("BREAKSIDE_AUTH_REQUIRED", "false")
        assert not config.auth_required()
        limit(monkeypatch, MAX_TEAMS_PER_USER=1, NEW_TEAMS_PER_USER_PER_DAY=1,
              MAX_EVENTS_PER_TEAM=1, NEW_GAMES_PER_TEAM_PER_DAY=1, MAX_GAMES_PER_TEAM=1,
              GAME_BYTES_PER_USER_PER_DAY=1, NEW_PLAYERS_PER_USER_PER_DAY=1,
              MAX_SHARE_LINKS_PER_TARGET=1, NEW_SHARE_LINKS_PER_USER_PER_DAY=1,
              MAX_OPEN_INVITES_PER_TEAM=1, NEW_INVITES_PER_USER_PER_DAY=1)
        for n in range(1, 4):
            assert new_team(client, n).status_code == 200
            assert new_event(client, f"Cup {n}").status_code == 200
            assert sync(client, n).status_code == 200
            assert sync(client, n, scores={"team": n, "opponent": 0}).status_code == 200
            assert player(client, n).status_code == 200
            assert client.post(f"/api/games/{game_id(1)}/share").status_code == 200
            assert invite(client).status_code == 200
        for allowance in quotas._ALL:
            assert not allowance._used

    def test_the_real_limits_are_far_above_one_teams_tournament_day(self):
        """A reminder next to the numbers: the app's offline queue gives up
        on a write that keeps being refused, so the routes it writes to
        (games, teams, players, events) must not meet a limit by coaching."""
        assert config.NEW_GAMES_PER_TEAM_PER_DAY >= 50
        assert config.MAX_GAMES_PER_TEAM >= 1000
        assert config.GAME_BYTES_PER_USER_PER_DAY >= 500 * 1024 * 1024
        assert config.NEW_PLAYERS_PER_USER_PER_DAY >= 500
        assert config.MAX_TEAMS_PER_USER >= 20
        assert config.NEW_TEAMS_PER_USER_PER_DAY >= 10
        assert config.MAX_EVENTS_PER_TEAM >= 100
