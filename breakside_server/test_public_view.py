"""
The form of what a share link shows (public_view.py).

A stored game is whatever a client sent. These tests pin that a page shown
to anyone holding a link carries each field only in the form it is meant to
have, whatever the stored game looks like, and that a game in a regular form
comes out exactly as before.

Run: cd breakside_server && python -m pytest test_public_view.py -v
"""
import copy
import itertools
import json

import pytest

import config
import public_view
from public_view import (
    count, moment, number, position, public_event, public_game_view, public_point,
    public_possession, public_tournament_view, referenced_player_keys, text,
)

# Values in a form no field of a game is meant to have (and some that one
# field or another is).
ODD = [
    None, True, False, 0, 7, -3, 2.5, float("1e300"), 10 ** 40, "", "text", "x" * 5000,
    [], ["a"], [1, [2]], {}, {"a": 1}, {"l": 0.5, "w": "x"}, [{"a": []}],
]


def regular_game():
    return {
        "id": "2026-10-03_Team-A_vs_Team-B_1700000000000",
        "teamId": "Team-A-aaaa",
        "team": "Team A",
        "opponent": "Team B",
        "scores": {"team": 2, "opponent": 1},
        "gameStartTimestamp": "2026-10-03T14:00:00.000Z",
        "gameEndTimestamp": None,
        "gameTo": 13,
        "fieldName": " 4 ",
        "pendingNextLine": {"oLine": ["Alice-1a2b"]},
        "rosterSnapshot": {"players": [
            {"id": "Alice-1a2b", "name": "Alice", "nickname": "", "number": "7", "gender": "FMP"},
            {"id": "Bob-3c4d", "name": "Bob", "nickname": None, "number": None, "gender": "MMP"},
            {"id": "Hank-5e6f", "name": "Hank", "nickname": "H", "gender": "MMP"},
        ]},
        "points": [{
            "players": ["Alice-1a2b", "Bob-3c4d"],
            "winner": "team",
            "totalPointTime": 42000,
            "startingPosition": "offense",
            "startTimestamp": "2026-10-03T14:01:00.000Z",
            "endTimestamp": None,
            "clockStopped": "timeout",
            "lastPauseTime": 12,
            "possessions": [{
                "offensive": True,
                "set": "vert stack",
                "startedAt": 1790000000000,
                "events": [
                    {"type": "Pull", "puller": "Bob", "pullerId": "Bob-3c4d", "pullerGender": "MMP",
                     "quality": "good", "io_flag": True, "hang": 1500.5, "at": 1790000000000,
                     "from": {"l": 0, "w": 0.5}, "to": {"l": 0.8, "w": 0.4}},
                    {"type": "Throw", "thrower": "Alice", "throwerId": "Alice-1a2b",
                     "receiver": "Bob", "receiverId": "Bob-3c4d", "defender": None,
                     "score_flag": True, "huck_flag": False, "from": None, "to": None,
                     "description": "a note", "calledByName": "Morgan Vale"},
                ],
            }],
        }],
    }


REGULAR_VIEW = {
    "team": "Team A",
    "opponent": "Team B",
    "scores": {"team": 2, "opponent": 1},
    "gameStartTimestamp": "2026-10-03T14:00:00.000Z",
    "gameEndTimestamp": None,
    "gameTo": 13,
    "fieldName": "4",
    "points": [{
        "players": ["Alice-1a2b", "Bob-3c4d"],
        "winner": "team",
        "totalPointTime": 42000,
        "startingPosition": "offense",
        "startTimestamp": "2026-10-03T14:01:00.000Z",
        "endTimestamp": None,
        "clockStopped": "timeout",
        "possessions": [{
            "offensive": True,
            "set": "vert stack",
            "startedAt": 1790000000000,
            "events": [
                {"type": "Pull", "puller": "Bob", "pullerId": "Bob-3c4d", "quality": "good",
                 "io_flag": True, "hang": 1500.5, "at": 1790000000000,
                 "from": {"l": 0, "w": 0.5}, "to": {"l": 0.8, "w": 0.4}},
                {"type": "Throw", "thrower": "Alice", "throwerId": "Alice-1a2b",
                 "receiver": "Bob", "receiverId": "Bob-3c4d", "defender": None,
                 "score_flag": True, "huck_flag": False, "from": None, "to": None},
            ],
        }],
    }],
    "rosterSnapshot": {"players": [
        {"id": "Alice-1a2b", "name": "Alice", "nickname": ""},
        {"id": "Bob-3c4d", "name": "Bob", "nickname": None},
    ]},
}

GAME_KEYS = {"team", "opponent", "scores", "gameStartTimestamp", "gameEndTimestamp",
             "gameTo", "softCapMinutes", "hardCapMinutes", "scheduledStart", "fieldName",
             "points", "rosterSnapshot"}
POINT_KEYS = {"players", "winner", "totalPointTime", "startingPosition", "startTimestamp",
              "endTimestamp", "clockStopped", "possessions"}
POSSESSION_KEYS = {"offensive", "set", "startedAt", "events"}
EVENT_KEYS = {"type", "quality", "thrower", "receiver", "defender", "puller",
              "throwerId", "receiverId", "defenderId", "pullerId", "from", "to", "at", "hang"}
ROSTER_KEYS = {"id", "name", "nickname"}


def assert_in_form(view):
    """Every value of a public game view is in the form its field has."""
    def line(value, limit):
        assert value is None or (isinstance(value, str) and len(value) <= limit), value

    def a_number(value):
        assert value is None or (type(value) in (int, float) and abs(value) < 1e15), value

    def a_time(value):
        if isinstance(value, str):
            assert len(value) <= 40
        else:
            a_number(value)

    def a_spot(value):
        assert value is None or isinstance(value, dict)
        for key, n in (value or {}).items():
            assert key in ("l", "w", "x", "y") and type(n) in (int, float)

    assert set(view) <= GAME_KEYS
    for key in ("team", "opponent"):
        if key in view:
            assert isinstance(view[key], str) and len(view[key]) <= 100
    if "scores" in view:
        assert set(view["scores"]) == {"team", "opponent"}
        assert all(type(v) is int and 0 <= v < 10 ** 6 for v in view["scores"].values())
    for key in ("gameStartTimestamp", "gameEndTimestamp"):
        if key in view:
            a_time(view[key])
    for key in ("gameTo", "softCapMinutes", "hardCapMinutes"):
        assert key not in view or (type(view[key]) is int and 0 < view[key] < 1000)
    for key in ("scheduledStart", "fieldName"):
        assert key not in view or (isinstance(view[key], str) and 0 < len(view[key]) <= 40)

    assert isinstance(view["points"], list)
    for point in view["points"]:
        assert set(point) <= POINT_KEYS
        if "players" in point:
            assert point["players"] is None or all(
                isinstance(p, str) and len(p) <= 200 for p in point["players"])
        for key in ("winner", "startingPosition"):
            if key in point:
                line(point[key], 40)
        if "totalPointTime" in point:
            a_number(point["totalPointTime"])
        for key in ("startTimestamp", "endTimestamp"):
            if key in point:
                a_time(point[key])
        assert point["clockStopped"] in (None, "timeout", "injury", "manual")
        assert isinstance(point["possessions"], list)
        for possession in point["possessions"]:
            assert set(possession) <= POSSESSION_KEYS
            assert possession.get("offensive") in (None, True, False)
            line(possession.get("set"), 100)
            a_time(possession.get("startedAt"))
            assert isinstance(possession["events"], list)
            for event in possession["events"]:
                for key, value in event.items():
                    if key.endswith("_flag"):
                        assert isinstance(value, bool)
                    elif key in ("from", "to"):
                        a_spot(value)
                    elif key in ("at", "hang"):
                        a_number(value)
                    elif key in ("throwerId", "receiverId", "defenderId", "pullerId"):
                        line(value, 200)
                    elif key in ("thrower", "receiver", "defender", "puller"):
                        line(value, 100)
                    else:
                        assert key in ("type", "quality"), key
                        line(value, 40)

    if "rosterSnapshot" in view:
        assert set(view["rosterSnapshot"]) == {"players"}
        for player in view["rosterSnapshot"]["players"]:
            assert set(player) <= ROSTER_KEYS
            for key, value in player.items():
                line(value, 200 if key == "id" else 100)
    json.dumps(view, allow_nan=False)   # and it can be sent


class TestForms:
    def test_text(self):
        assert text("abc", 2) == "ab"
        assert text("", 5) == ""
        assert text(None, 5) is None and text(7, 5) is None and text(["a"], 5) is None
        assert text({"a": 1}, 5, "Unknown") == "Unknown"

    def test_number(self):
        assert number(7) == 7 and number(-2.5) == -2.5 and number(0) == 0
        for value in (True, False, None, "7", [7], {"n": 7}, float("inf"), float("nan"),
                      10 ** 15, -10 ** 15, 1e15, 10 ** 400):
            assert number(value) is None

    def test_count(self):
        assert count(0) == 0 and count(15) == 15
        for value in (True, -1, 2.0, 2.5, "3", None, [3], {"n": 3}, 10 ** 6, 10 ** 40):
            assert count(value) == 0

    def test_moment(self):
        assert moment("2026-10-03T14:00:00.000Z") == "2026-10-03T14:00:00.000Z"
        assert moment(1790000000000) == 1790000000000
        assert moment("x" * 500) == "x" * 40
        for value in (None, True, [1], {"t": 1}, float("inf")):
            assert moment(value) is None

    def test_position(self):
        assert position({"l": 0.5, "w": 1}) == {"l": 0.5, "w": 1}
        assert position({"x": 0, "y": 0.25}) == {"x": 0, "y": 0.25}
        assert position({"l": 0.5, "w": "wide", "note": "x", "x": True, "y": None}) == {"l": 0.5}
        assert position({}) == {}
        for value in (None, 7, "here", [0.5, 0.5], True):
            assert position(value) is None


class TestARegularGame:
    def test_comes_out_as_it_always_did(self):
        assert public_game_view(regular_game()) == REGULAR_VIEW

    def test_the_stored_game_is_not_changed(self):
        game = regular_game()
        before = copy.deepcopy(game)
        public_game_view(game)
        assert game == before

    def test_is_in_form(self):
        assert_in_form(public_game_view(regular_game()))

    def test_a_legacy_game_stays_legacy(self):
        view = public_game_view({"team": "Team A", "opponent": "Team B", "points": []})
        assert view == {"team": "Team A", "opponent": "Team B", "points": []}

    def test_players_named_by_name_in_an_older_game_are_on_the_roster(self):
        game = regular_game()
        game["points"][0]["players"] = ["Hank"]
        names = [p["name"] for p in public_game_view(game)["rosterSnapshot"]["players"]]
        assert names == ["Alice", "Bob", "Hank"]


class TestOddValues:
    @pytest.mark.parametrize("field", ["team", "opponent"])
    @pytest.mark.parametrize("value", ODD, ids=repr)
    def test_a_team_name_is_text(self, field, value):
        view = public_game_view({**regular_game(), field: value})
        assert view[field] == (value[:100] if isinstance(value, str) else "Unknown")

    @pytest.mark.parametrize("value", ODD, ids=repr)
    def test_scores_are_whole_numbers(self, value):
        view = public_game_view({**regular_game(), "scores": value})
        assert view["scores"] == {"team": 0, "opponent": 0}
        view = public_game_view({**regular_game(), "scores": {"team": value, "opponent": 3, "note": "x"}})
        expected = value if type(value) is int and 0 <= value < 10 ** 6 else 0
        assert view["scores"] == {"team": expected, "opponent": 3}

    @pytest.mark.parametrize("value", ODD, ids=repr)
    def test_every_field_of_a_game_takes_any_value(self, value):
        for field in ("gameStartTimestamp", "gameEndTimestamp", "gameTo", "softCapMinutes",
                      "hardCapMinutes", "scheduledStart", "fieldName", "points", "rosterSnapshot"):
            assert_in_form(public_game_view({**regular_game(), field: value}))

    @pytest.mark.parametrize("value", ODD, ids=repr)
    def test_every_field_of_a_point_takes_any_value(self, value):
        for field in sorted(POINT_KEYS):
            game = regular_game()
            game["points"][0][field] = value
            assert_in_form(public_game_view(game))
        game = regular_game()
        game["points"] = [value, regular_game()["points"][0]]
        view = public_game_view(game)
        assert_in_form(view)
        assert len(view["points"]) == (2 if isinstance(value, dict) else 1)

    @pytest.mark.parametrize("value", ODD, ids=repr)
    def test_every_field_of_a_possession_takes_any_value(self, value):
        for field in sorted(POSSESSION_KEYS):
            game = regular_game()
            game["points"][0]["possessions"][0][field] = value
            assert_in_form(public_game_view(game))
        game = regular_game()
        game["points"][0]["possessions"].append(value)
        assert_in_form(public_game_view(game))

    @pytest.mark.parametrize("value", ODD, ids=repr)
    def test_every_field_of_a_play_takes_any_value(self, value):
        for field in sorted(EVENT_KEYS) + ["score_flag", "note_flag"]:
            game = regular_game()
            game["points"][0]["possessions"][0]["events"][0][field] = value
            view = public_game_view(game)
            assert_in_form(view)
            play = view["points"][0]["possessions"][0]["events"][0]
            if field.endswith("_flag"):
                assert (field in play) == isinstance(value, bool)
        game = regular_game()
        game["points"][0]["possessions"][0]["events"].append(value)
        assert_in_form(public_game_view(game))

    @pytest.mark.parametrize("value", ODD, ids=repr)
    def test_every_field_of_a_roster_entry_takes_any_value(self, value):
        for field in sorted(ROSTER_KEYS):
            game = regular_game()
            game["rosterSnapshot"]["players"][0][field] = value
            assert_in_form(public_game_view(game))
        game = regular_game()
        game["rosterSnapshot"]["players"].insert(0, value)
        assert_in_form(public_game_view(game))
        game = regular_game()
        game["rosterSnapshot"]["players"] = value
        assert_in_form(public_game_view(game))

    @pytest.mark.parametrize("value", ODD, ids=repr)
    def test_what_is_not_a_game_gives_an_empty_page(self, value):
        if isinstance(value, dict):
            return
        assert public_game_view(value) == {"points": []}

    def test_two_odd_values_at_once(self):
        """Pairs of fields, so that one odd value does not hide another's fault."""
        places = [
            lambda g, v: g.__setitem__("points", [v, g["points"][0]]),
            lambda g, v: g["points"][0].__setitem__("players", v),
            lambda g, v: g["points"][0].__setitem__("possessions", v),
            lambda g, v: g["points"][0]["possessions"][0].__setitem__("events", v),
            lambda g, v: g["points"][0]["possessions"][0]["events"][0].__setitem__("puller", v),
            lambda g, v: g["points"][0]["possessions"][0]["events"][1].__setitem__("throwerId", v),
            lambda g, v: g["rosterSnapshot"].__setitem__("players", v),
            lambda g, v: g["rosterSnapshot"]["players"][0].__setitem__("id", v),
            lambda g, v: g.__setitem__("rosterSnapshot", v),
        ]
        values = [None, 7, "x", ["a", {"b": 1}], {"a": [1]}, [[1]]]
        for (first, second), (a, b) in itertools.product(
                itertools.combinations(places, 2), itertools.product(values, repeat=2)):
            game = regular_game()
            try:
                first(game, a)
                second(game, b)
            except (TypeError, KeyError, IndexError, AttributeError):
                continue   # the first change took away the place of the second
            assert_in_form(public_game_view(game))

    def test_a_name_no_one_can_hash_names_nobody(self):
        game = regular_game()
        game["points"][0]["players"] = [["Alice-1a2b"], {"id": "Bob-3c4d"}, 7, "Hank-5e6f"]
        game["points"][0]["possessions"] = []
        assert referenced_player_keys(game["points"]) == {"Hank-5e6f"}
        view = public_game_view(game)
        assert view["points"][0]["players"] == ["Hank-5e6f"]
        assert [p["id"] for p in view["rosterSnapshot"]["players"]] == ["Hank-5e6f"]

    def test_long_text_is_cut(self):
        game = regular_game()
        game["team"] = "T" * 5000
        game["points"][0]["players"] = ["P" * 5000]
        game["points"][0]["winner"] = "W" * 5000
        game["points"][0]["possessions"][0]["set"] = "S" * 5000
        game["points"][0]["possessions"][0]["events"][0].update(
            {"type": "Y" * 5000, "puller": "N" * 5000, "pullerId": "I" * 5000})
        view = public_game_view(game)
        assert_in_form(view)
        assert view["team"] == "T" * config.MAX_NAME_CHARS
        play = view["points"][0]["possessions"][0]["events"][0]
        assert play["type"] == "Y" * 40 and play["puller"] == "N" * 100 and play["pullerId"] == "I" * 200

    def test_the_parts_take_what_is_not_an_object_inside_them(self):
        assert public_point({"possessions": [7, "x", None, {"events": "none"}]})["possessions"] == [{"events": []}]
        assert public_possession({"events": [7, None, {"type": "Throw"}]})["events"] == [{"type": "Throw"}]
        assert public_event({"type": 7, "note_flag": "yes", 7: True}) == {"type": None}


class TestTournaments:
    def test_a_regular_event_comes_out_as_it_always_did(self):
        event = {"id": "Fall-Cup-1a2b", "name": "Fall Cup", "teamId": "Team-A-aaaa",
                 "phases": ["Pool", "Bracket"], "status": "open", "gameIds": ["g"],
                 "roster": {"playerIds": ["Alice-1a2b"]}}
        assert public_tournament_view(event) == {
            "name": "Fall Cup", "phases": ["Pool", "Bracket"], "status": "open"}

    def test_an_event_without_phases_has_an_empty_list(self):
        assert public_tournament_view({"name": "Fall Cup"}) == {"name": "Fall Cup", "phases": []}

    @pytest.mark.parametrize("value", ODD, ids=repr)
    def test_every_field_takes_any_value(self, value):
        for field in ("name", "phases", "status"):
            view = public_tournament_view({"name": "Fall Cup", "phases": ["Pool"], "status": "open",
                                           field: value})
            assert set(view) <= {"name", "phases", "status"}
            assert isinstance(view["name"], str) and len(view["name"]) <= 100
            assert isinstance(view["phases"], list)
            assert all(isinstance(p, str) and len(p) <= 40 for p in view["phases"])
            assert len(view["phases"]) <= config.MAX_EVENT_PHASES
            assert view["status"] is None or (isinstance(view["status"], str) and len(view["status"]) <= 40)
            json.dumps(view, allow_nan=False)
        assert public_tournament_view(value if not isinstance(value, dict) else 7) == {"phases": []}

    def test_many_long_phases_are_cut(self):
        view = public_tournament_view({"name": "Fall Cup", "phases": ["P" * 90] * 500 + [7, None]})
        assert view["phases"] == ["P" * config.MAX_PHASE_CHARS] * config.MAX_EVENT_PHASES


def test_the_module_is_pure():
    """No storage and no web framework: the rules can be run anywhere."""
    import ast
    tree = ast.parse(open(public_view.__file__).read())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module)
    assert imported == {"math", "typing", "config", "breakside_server"}
