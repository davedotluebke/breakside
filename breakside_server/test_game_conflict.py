"""
Diverged copies of one game (storage/game_conflict.py, save_game_version,
POST /api/games/{id}/sync).

The case this exists for (phone test, 2026-12): a coach resumes a synced
game on a phone in airplane mode and records into it, while the same game
moves on elsewhere. When the phone reconnects, its copy grew from an older
server state. The copy with the most recent recorded play is kept, the
other is backed up to the game's conflicts/ folder when it held play of its
own, and the sync response says what happened.

What must NOT be a conflict: an ordinary continuation, an undo (the copy
holds *less* play than the server, from the server's own current state), a
client that sends no base (older than this feature), a Line Coach's sync.

Run: cd breakside_server && python -m pytest test_game_conflict.py -v
"""
import copy
import json

import pytest
from fastapi.testclient import TestClient

from storage.game_conflict import (
    newest_recorded_ms, play_token, resolve_divergence, unique_play,
)

T0 = 1_766_400_000_000  # 2025-12-22T10:40:00Z, epoch ms
MIN = 60_000


def iso(ms):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def point(start_ms, throws=(), winner="team", end_ms=None):
    """A point started at start_ms, with one throw per entry of `throws`
    (each an (at_ms, thrower, receiver)), ended at end_ms when it has a winner."""
    events = [{"type": "Throw", "thrower": t, "receiver": r, "at": at} for at, t, r in throws]
    p = {
        "players": ["Alice", "Bob"], "startingPosition": "offense",
        "startTimestamp": iso(start_ms), "winner": winner or "",
        "endTimestamp": iso(end_ms) if (winner and end_ms) else None,
        "totalPointTime": 0, "possessions": [{"offensive": True, "events": events}],
    }
    return p


def game(*points, **extra):
    g = {"id": "g", "team": "Conflict Test Team", "opponent": "Rivals",
         "scores": {"team": 0, "opponent": 0}, "points": list(points)}
    g.update(extra)
    return g


# Base: one finished point, recorded at T0..T0+2min.
P1 = point(T0, [(T0 + MIN, "Alice", "Bob")], end_ms=T0 + 2 * MIN)


# ── The pure rule ──────────────────────────────────────────────────────────

class TestPlayToken:
    def test_equal_play_equal_token_after_a_json_round_trip(self):
        g = game(P1)
        assert play_token(g) == play_token(json.loads(json.dumps(g)))

    def test_lines_scores_squads_and_the_end_stamp_do_not_move_it(self):
        g = game(P1)
        h = game(P1, scores={"team": 9}, pendingNextLine={"oLine": ["Bob"]},
                 rosterSnapshot={"players": []}, gameEndTimestamp=iso(T0))
        assert play_token(g) == play_token(h)

    def test_any_change_to_the_points_moves_it(self):
        g = game(P1)
        h = copy.deepcopy(g)
        h["points"][0]["possessions"][0]["events"][0]["huck_flag"] = True
        assert play_token(g) != play_token(h)


class TestNewestRecorded:
    def test_reads_event_stamps_and_point_stamps(self):
        assert newest_recorded_ms(game(P1)) == T0 + 2 * MIN
        live = point(T0, [(T0 + 5 * MIN, "Alice", "Bob")], winner="")
        assert newest_recorded_ms(game(live)) == T0 + 5 * MIN

    def test_simple_mode_points_count_without_events(self):
        simple = point(T0 + 9 * MIN, [], end_ms=T0 + 10 * MIN)
        assert newest_recorded_ms(game(P1, simple)) == T0 + 10 * MIN

    def test_empty_and_malformed_read_as_zero(self):
        assert newest_recorded_ms(game()) == 0
        assert newest_recorded_ms({"points": [None, {"startTimestamp": "garbage"}]}) == 0
        assert newest_recorded_ms(None) == 0


class TestResolveDivergence:
    base = game(P1)
    base_token = play_token(game(P1))
    # The server moved on: a second point, recorded at +10 min.
    server = game(P1, point(T0 + 9 * MIN, [(T0 + 10 * MIN, "Bob", "Alice")], end_ms=T0 + 10 * MIN))

    def test_no_base_is_the_old_last_write_wins(self):
        assert resolve_divergence(self.server, game(P1), None) is None

    def test_a_continuation_from_the_current_state_is_not_a_divergence(self):
        more = copy.deepcopy(self.server)
        more["points"].append(point(T0 + 20 * MIN, [(T0 + 21 * MIN, "Alice", "Bob")], winner=""))
        assert resolve_divergence(self.server, more, play_token(self.server)) is None

    def test_an_undo_from_the_current_state_is_not_a_divergence(self):
        # Less play than the server, but grown from the server's own state.
        assert resolve_divergence(self.server, game(P1), play_token(self.server)) is None

    def test_identical_play_is_not_a_divergence_whatever_the_base(self):
        assert resolve_divergence(self.server, copy.deepcopy(self.server), "stale") is None

    def test_the_newer_offline_copy_wins_and_the_servers_play_is_a_conflict(self):
        phone = game(P1, point(T0 + 14 * MIN, [(T0 + 15 * MIN, "Alice", "Bob")], end_ms=T0 + 16 * MIN))
        d = resolve_divergence(self.server, phone, self.base_token)
        assert d["kept"] == "incoming"
        assert d["conflict"] is True
        assert d["lostItems"] == 3  # the server's 2nd point: its start, its throw, its result
        assert d["keptNewestMs"] == T0 + 16 * MIN and d["otherNewestMs"] == T0 + 10 * MIN

    def test_the_older_offline_copy_loses_and_is_a_conflict(self):
        phone = game(P1, point(T0 + 4 * MIN, [(T0 + 5 * MIN, "Alice", "Bob")], end_ms=T0 + 6 * MIN))
        d = resolve_divergence(self.server, phone, self.base_token)
        assert d["kept"] == "server"
        assert d["conflict"] is True
        assert d["lostItems"] == 3

    def test_a_stale_copy_with_nothing_new_loses_silently(self):
        d = resolve_divergence(self.server, game(P1), self.base_token)
        assert d == {**d, "kept": "server", "conflict": False, "lostItems": 0}

    def test_a_copy_that_already_holds_all_the_servers_play_wins_silently(self):
        # A stale base, but the copy caught up and went on: nothing to lose.
        ahead = copy.deepcopy(self.server)
        ahead["points"].append(point(T0 + 30 * MIN, [(T0 + 31 * MIN, "Alice", "Bob")], winner=""))
        d = resolve_divergence(self.server, ahead, self.base_token)
        assert d["kept"] == "incoming" and d["conflict"] is False

    def test_a_tie_keeps_the_incoming_copy(self):
        a = game(P1, point(T0 + 9 * MIN, [(T0 + 10 * MIN, "Eve", "Bob")], end_ms=T0 + 10 * MIN))
        d = resolve_divergence(self.server, a, self.base_token)
        assert d["kept"] == "incoming" and d["conflict"] is True

    def test_simple_mode_points_conflict_too(self):
        server = game(P1, point(T0 + 9 * MIN, [], winner="team", end_ms=T0 + 10 * MIN))
        phone = game(P1, point(T0 + 11 * MIN, [], winner="opponent", end_ms=T0 + 12 * MIN))
        d = resolve_divergence(server, phone, self.base_token)
        assert d["kept"] == "incoming" and d["conflict"] is True

    def test_a_running_point_clock_is_not_play(self):
        live = point(T0 + 9 * MIN, [(T0 + 10 * MIN, "Bob", "Alice")], winner="")
        ticking = copy.deepcopy(live)
        ticking["totalPointTime"] = 45_000
        assert unique_play(game(P1, ticking), game(P1, live)) == 0


class TestImplausibleInput:
    """A sync body is client JSON. A stamp from a wildly wrong clock or a
    crafted body must neither win every later divergence nor crash the
    decision, and no shape of points may raise."""

    NOW = T0 + 30 * 24 * 60 * MIN   # a month after T0

    def test_stamps_outside_the_window_are_ignored(self):
        for absurd in (1e300, float("inf"), float("nan"), -5, 0, 1_000_000_000_000,
                       self.NOW + 2 * 24 * 60 * MIN):
            g = game(point(T0, [(absurd, "Alice", "Bob")], winner=""))
            assert newest_recorded_ms(g, now_ms=self.NOW) == T0, absurd

    def test_a_clock_running_a_little_fast_still_counts(self):
        ahead = self.NOW + 60 * MIN
        g = game(point(T0, [(ahead, "Alice", "Bob")], winner=""))
        assert newest_recorded_ms(g, now_ms=self.NOW) == ahead

    def test_absurd_point_stamps_are_ignored_too(self):
        p = point(T0, [], winner="team", end_ms=T0 + MIN)
        p["startTimestamp"] = "9999-12-31T23:59:59Z"
        p["endTimestamp"] = "0001-01-01T00:00:00Z"
        assert newest_recorded_ms(game(p), now_ms=self.NOW) == 0

    def test_malformed_shapes_never_raise(self):
        bad = [
            {"points": 5},
            {"points": "abc"},
            {"points": [{"possessions": 7}]},
            {"points": [{"possessions": ["x", {"events": 3}]}]},
            {"points": [{"startTimestamp": {"a": 1}, "winner": [1], "endTimestamp": [2],
                         "possessions": [{"events": [{"at": {}}, "str", 4]}]}]},
            {"points": [None, True, 1.5]},
        ]
        good = game(P1)
        for b in bad:
            newest_recorded_ms(b)
            unique_play(b, good)
            unique_play(good, b)
            play_token(b)
            assert resolve_divergence(good, b, "stale") is not None
            assert resolve_divergence(b, good, "stale") is not None


# ── Through the sync endpoint ──────────────────────────────────────────────

COACH = {"id": "conflict-coach", "email": "coach@test", "role": "authenticated"}
LINE = {"id": "conflict-line", "email": "line@test", "role": "authenticated"}
GAME_ID = "2025-12-22_Conflict-Test-Team_vs_Rivals_cf01"


@pytest.fixture(scope="module")
def seeded(tmp_path_factory):
    data_dir = tmp_path_factory.mktemp("game_conflict_test_data")

    import config
    from storage import (
        game_storage, team_storage, player_storage, membership_storage,
        index_storage, event_storage,
    )

    patches = [
        (config, "DATA_DIR", data_dir),
        (config, "GAMES_DIR", data_dir / "games"),
        (config, "TEAMS_DIR", data_dir / "teams"),
        (config, "PLAYERS_DIR", data_dir / "players"),
        (config, "USERS_DIR", data_dir / "users"),
        (config, "MEMBERSHIPS_DIR", data_dir / "memberships"),
        (config, "EVENTS_DIR", data_dir / "events"),
        (config, "INDEX_FILE", data_dir / "index.json"),
        (event_storage, "EVENTS_DIR", data_dir / "events"),
        (game_storage, "GAMES_DIR", data_dir / "games"),
        (team_storage, "TEAMS_DIR", data_dir / "teams"),
        (player_storage, "PLAYERS_DIR", data_dir / "players"),
        (membership_storage, "MEMBERSHIPS_DIR", data_dir / "memberships"),
        (membership_storage, "INDEX_FILE", data_dir / "memberships" / "_index.json"),
        (index_storage, "INDEX_FILE", data_dir / "index.json"),
        (index_storage, "GAMES_DIR", data_dir / "games"),
        (index_storage, "TEAMS_DIR", data_dir / "teams"),
        (index_storage, "PLAYERS_DIR", data_dir / "players"),
    ]
    saved = [(mod, name, getattr(mod, name)) for mod, name, _ in patches]
    for mod, name, value in patches:
        if name.endswith("_DIR"):
            value.mkdir(parents=True, exist_ok=True)
        setattr(mod, name, value)

    team_id = team_storage.save_team({"name": "Conflict Test Team", "playerIds": []})
    for user in (COACH, LINE):
        membership_storage.create_membership(team_id=team_id, user_id=user["id"], role="coach")
    index_storage.rebuild_index()

    yield {"data_dir": data_dir, "team_id": team_id}

    for mod, name, original in saved:
        setattr(mod, name, original)


@pytest.fixture
def client(seeded, monkeypatch):
    monkeypatch.setenv("BREAKSIDE_AUTH_REQUIRED", "true")
    from main import app
    c = TestClient(app)
    yield c
    app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def fresh_game(seeded):
    """Each test starts from the same stored game: one finished point."""
    import shutil
    from storage import game_storage
    from storage.controller_storage import _controller_states, _connected_coaches, _lock
    with _lock:
        _controller_states.clear()
        _connected_coaches.clear()
    shutil.rmtree(game_storage.GAMES_DIR / GAME_ID, ignore_errors=True)
    game_storage.save_game_version(GAME_ID, game(P1, id=GAME_ID, teamId=seeded["team_id"]))
    yield


def _as(user):
    from main import app
    from auth.jwt_validation import get_current_user, get_optional_user
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_optional_user] = lambda: user


def _sync(client, seeded, body, base=None):
    body = {**body, "id": GAME_ID, "teamId": seeded["team_id"]}
    headers = {"X-Base-Play": base} if base else {}
    r = client.post(f"/api/games/{GAME_ID}/sync", json=body, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def _stored(seeded):
    from storage import game_storage
    return game_storage.get_game_current(GAME_ID)


def _conflict_files(seeded):
    from storage import game_storage
    d = game_storage.GAMES_DIR / GAME_ID / "conflicts"
    return sorted(d.iterdir()) if d.exists() else []


SERVER_P2 = point(T0 + 9 * MIN, [(T0 + 10 * MIN, "Bob", "Alice")], end_ms=T0 + 10 * MIN)


class TestSyncEndpoint:
    def test_get_carries_the_play_token_and_it_is_exposed_to_the_browser(self, client, seeded):
        _as(COACH)
        r = client.get(f"/api/games/{GAME_ID}", headers={"Origin": "https://www.breakside.pro"})
        assert r.headers["X-Game-Play"] == play_token(_stored(seeded))
        assert "x-game-play" in r.headers.get("access-control-expose-headers", "").lower()

    def test_a_sync_returns_the_stored_play_token(self, client, seeded):
        _as(COACH)
        body = game(P1, SERVER_P2)
        res = _sync(client, seeded, body, base=play_token(game(P1)))
        assert res["play"] == play_token(_stored(seeded)) == play_token(body)
        assert "kept" not in res and "conflict" not in res

    def test_an_undo_from_the_current_state_is_stored(self, client, seeded):
        _as(COACH)
        first = _sync(client, seeded, game(P1, SERVER_P2), base=play_token(game(P1)))
        res = _sync(client, seeded, game(P1), base=first["play"])
        assert len(_stored(seeded)["points"]) == 1
        assert "kept" not in res and _conflict_files(seeded) == []

    def test_no_base_header_keeps_last_write_wins(self, client, seeded):
        _as(COACH)
        _sync(client, seeded, game(P1, SERVER_P2), base=play_token(game(P1)))
        stale = game(P1, point(T0 + 4 * MIN, [(T0 + 5 * MIN, "Alice", "Bob")], end_ms=T0 + 6 * MIN))
        res = _sync(client, seeded, stale)  # an old client: no X-Base-Play
        assert _stored(seeded)["points"][1]["startTimestamp"] == iso(T0 + 4 * MIN)
        assert "kept" not in res

    def test_the_newer_offline_copy_is_kept_and_the_servers_is_backed_up(self, client, seeded):
        _as(COACH)
        base = play_token(_stored(seeded))  # what the phone held when it went offline
        _sync(client, seeded, game(P1, SERVER_P2), base=base)  # the game moves on elsewhere
        phone = game(P1, point(T0 + 14 * MIN, [(T0 + 15 * MIN, "Alice", "Bob")], end_ms=T0 + 16 * MIN),
                     scores={"team": 2, "opponent": 0})
        res = _sync(client, seeded, phone, base=base)

        assert res["kept"] == "incoming"
        assert res["play"] == play_token(phone)
        assert res["conflict"]["kept"] == "incoming"
        assert res["conflict"]["lostItems"] == 3
        assert _stored(seeded)["points"] == phone["points"]
        assert _stored(seeded)["scores"] == {"team": 2, "opponent": 0}
        files = _conflict_files(seeded)
        assert [f.name for f in files] == [res["conflict"]["backup"]]
        assert files[0].name.endswith("-server.json")
        assert json.loads(files[0].read_text())["points"] == game(P1, SERVER_P2)["points"]

    def test_the_older_offline_copy_loses_and_is_backed_up(self, client, seeded):
        _as(COACH)
        base = play_token(_stored(seeded))
        _sync(client, seeded, game(P1, SERVER_P2, scores={"team": 2, "opponent": 0}), base=base)
        phone = game(P1, point(T0 + 4 * MIN, [(T0 + 5 * MIN, "Alice", "Bob")], end_ms=T0 + 6 * MIN),
                     pendingNextLine={"oLine": ["Alice"], "oLineModifiedAt": iso(T0 + 20 * MIN)})
        res = _sync(client, seeded, phone, base=base)

        assert res["kept"] == "server"
        assert "play" not in res  # the client must pull before it syncs again
        assert res["conflict"]["kept"] == "server"
        stored = _stored(seeded)
        assert stored["points"] == game(P1, SERVER_P2)["points"]
        assert stored["scores"] == {"team": 2, "opponent": 0}
        assert stored["pendingNextLine"]["oLine"] == ["Alice"]  # lines still merge
        files = _conflict_files(seeded)
        assert len(files) == 1 and files[0].name.endswith("-incoming.json")
        assert json.loads(files[0].read_text())["points"] == phone["points"]

    def test_a_stale_copy_with_nothing_new_is_dropped_without_a_backup(self, client, seeded):
        _as(COACH)
        base = play_token(_stored(seeded))
        _sync(client, seeded, game(P1, SERVER_P2), base=base)
        res = _sync(client, seeded, game(P1), base=base)
        assert res["kept"] == "server" and "conflict" not in res and "play" not in res
        assert len(_stored(seeded)["points"]) == 2
        assert _conflict_files(seeded) == []

    def test_a_line_coachs_sync_is_never_a_divergence(self, client, seeded):
        from storage.controller_storage import claim_role
        claim_role(GAME_ID, "activeCoach", COACH["id"], "Coach")
        _as(LINE)
        stale = game(P1, point(T0 + 40 * MIN, [(T0 + 41 * MIN, "Alice", "Bob")], end_ms=T0 + 42 * MIN))
        res = _sync(client, seeded, stale, base="stale-base")
        assert "kept" not in res and "play" not in res
        assert len(_stored(seeded)["points"]) == 1
        assert _conflict_files(seeded) == []

    def test_conflict_backups_survive_version_pruning(self, client, seeded):
        from storage import game_storage
        _as(COACH)
        base = play_token(_stored(seeded))
        _sync(client, seeded, game(P1, SERVER_P2), base=base)
        phone = game(P1, point(T0 + 14 * MIN, [(T0 + 15 * MIN, "Alice", "Bob")], end_ms=T0 + 16 * MIN))
        _sync(client, seeded, phone, base=base)
        versions = game_storage.GAMES_DIR / GAME_ID / "versions"
        before = len(list(versions.iterdir()))
        game_storage._prune_versions(versions, max_versions=1)
        assert len(list(versions.iterdir())) < before
        assert len(_conflict_files(seeded)) == 1

    def test_a_base_sent_in_the_body_is_never_stored(self, client, seeded):
        _as(COACH)
        _sync(client, seeded, {**game(P1, SERVER_P2), "basePlay": "abc"}, base=play_token(game(P1)))
        assert "basePlay" not in _stored(seeded)

    def test_conflict_backups_are_capped_oldest_first(self, client, seeded):
        """Kept apart from version pruning, but bounded: a coach account
        crafting divergent syncs must not be able to fill the disk."""
        from storage import game_storage
        d = game_storage.GAMES_DIR / GAME_ID / "conflicts"
        d.mkdir()
        for i in range(5):
            (d / f"2026-01-0{i + 1}T00-00-00-000000-server.json").write_text("{}")
        game_storage._prune_conflict_backups(d, keep=3)
        assert sorted(p.name[:10] for p in d.iterdir()) == ["2026-01-03", "2026-01-04", "2026-01-05"]

    def test_the_cap_is_applied_when_a_conflict_is_written(self, client, seeded, monkeypatch):
        from storage import game_storage
        monkeypatch.setattr(game_storage, "MAX_CONFLICT_BACKUPS", 1)
        _as(COACH)
        base = play_token(_stored(seeded))
        _sync(client, seeded, game(P1, SERVER_P2), base=base)
        for minute in (14, 24):
            phone = game(P1, point(T0 + minute * MIN, [(T0 + (minute + 1) * MIN, "Alice", "Bob")],
                                   end_ms=T0 + (minute + 2) * MIN))
            res = _sync(client, seeded, phone, base=base)
            assert res["conflict"]["backup"]
        assert [f.name for f in _conflict_files(seeded)] == [res["conflict"]["backup"]]

    def test_an_absurd_stored_stamp_neither_crashes_nor_wins_later_syncs(self, client, seeded):
        """A copy stored with an event stamped at 1e300 used to make every
        later diverged sync of the game a 500, and would have won every
        divergence after it."""
        _as(COACH)
        base = play_token(_stored(seeded))
        absurd = point(T0 + 9 * MIN, [(1e300, "Bob", "Alice")], end_ms=T0 + 10 * MIN)
        absurd["startTimestamp"] = "9999-12-31T23:59:59Z"
        absurd["endTimestamp"] = "9999-12-31T23:59:59Z"
        _sync(client, seeded, game(P1, absurd), base=base)

        phone = game(P1, point(T0 + 14 * MIN, [(T0 + 15 * MIN, "Alice", "Bob")], end_ms=T0 + 16 * MIN))
        res = _sync(client, seeded, phone, base=base)   # asserts a 200
        assert res["kept"] == "incoming"
        assert res["conflict"]["otherNewestAt"].startswith("2025-12-22T10:42")   # P1's end, not 1e300
        assert _stored(seeded)["points"] == phone["points"]

    def test_odd_readings_from_a_stale_base_are_not_a_500(self, client, seeded):
        """Values of the wrong kind inside a point, in a body whose lists and
        objects are where they belong, are compared without an error."""
        _as(COACH)
        base = play_token(_stored(seeded))
        _sync(client, seeded, game(P1, SERVER_P2), base=base)
        crafted = game(P1, {"startTimestamp": {"x": 1}, "winner": ["team"], "endTimestamp": [1],
                            "possessions": [{"events": [{"at": "soon"}]}]})
        _sync(client, seeded, crafted, base=base)   # asserts a 200

    @pytest.mark.parametrize("possessions", [
        [{"events": [{"at": "soon"}, 7]}],
        [{"events": [{"at": "soon"}]}, "junk"],
    ], ids=["an event that is a number", "a possession that is text"])
    def test_a_malformed_body_from_a_stale_base_is_refused(self, client, seeded, possessions):
        """A body whose possessions or events are not objects is turned away
        before it is compared with anything, and the stored game stays."""
        _as(COACH)
        base = play_token(_stored(seeded))
        _sync(client, seeded, game(P1, SERVER_P2), base=base)
        before = _stored(seeded)
        crafted = {**game(P1, {"possessions": possessions}),
                   "id": GAME_ID, "teamId": seeded["team_id"]}
        r = client.post(f"/api/games/{GAME_ID}/sync", json=crafted, headers={"X-Base-Play": base})
        assert r.status_code == 400, r.text
        assert _stored(seeded) == before

    def test_the_conflict_report_tolerates_any_reading(self, seeded):
        """Belt and braces: the report's date conversion can never raise,
        even if an implausible reading got past game_conflict."""
        from storage import game_storage
        game_dir = game_storage.GAMES_DIR / GAME_ID
        decision = {"kept": "incoming", "conflict": True, "lostItems": 1,
                    "keptNewestMs": 1e300, "otherNewestMs": float("nan")}
        game_storage._record_divergence(game_dir, GAME_ID, game(P1), game(P1), decision)
        assert decision["record"]["keptNewestAt"] is None
        assert decision["record"]["otherNewestAt"] is None
