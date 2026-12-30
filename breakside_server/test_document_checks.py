"""
What the server takes in the documents a client sends (document_checks.py),
and what can be an ID (validation.py).

Two rules, tested from both sides: a wrong type where the server reads is
refused, and nothing is refused for being long or for a field the server can
do without. Those are cut or left out, with a note that names the field and
never the value.

Run: pytest breakside_server/test_document_checks.py
"""
import copy
import importlib.util
import json
import os
import subprocess
import sys

import pytest

import config
import document_checks
from document_checks import (
    Refused, check_depth, check_event, check_game, check_player, check_team,
    clean_display_name, clean_icon, clean_line, clean_phase, depth_of, settle, whole_text,
)
from validation import INHERITED_NAMES, is_valid_id


def nested(levels, leaf=1):
    value = leaf
    for _ in range(levels):
        value = [value]
    return value


def a_game(**changes):
    game = {
        "id": "2026-10-03_Team-A_vs_Team-F_1791000000001",
        "teamId": "Team-A-aaaa", "team": "Team A", "opponent": "Team F",
        "eventId": None, "phase": None,
        "scores": {"team": 2, "opponent": 1},
        "gameStartTimestamp": "2026-10-03T10:00:00Z", "gameEndTimestamp": None,
        "rosterSnapshot": {"capturedAt": "2026-10-03T09:55:00Z", "players": [
            {"id": "Alice-7f3a", "name": "Alice", "nickname": "", "number": "7", "gender": "FMP"},
            {"id": "Bob-11aa", "name": "Bob", "nickname": None, "number": None, "gender": "MMP"}]},
        "pendingNextLine": {"oLine": ["Alice-7f3a"], "oLineModifiedAt": "2026-10-03T10:01:00Z"},
        "points": [{
            "players": ["Alice-7f3a", "Bob-11aa"], "winner": "team",
            "startTimestamp": "2026-10-03T10:00:05Z", "endTimestamp": "2026-10-03T10:02:00Z",
            "possessions": [{"offensive": True, "events": [
                {"type": "Throw", "thrower": "Alice", "throwerId": "Alice-7f3a",
                 "receiver": "Bob", "receiverId": "Bob-11aa",
                 "from": {"x": 10.5, "y": 20}, "to": {"x": 30, "y": 22}, "score_flag": True},
            ]}],
        }],
    }
    game.update(changes)
    return game


# =============================================================================
# IDs
# =============================================================================

class TestIds:
    @pytest.mark.parametrize("value", [
        "Alice-7f3a", "Team-A-aaaa", "2025-11-15_Team-D_vs_Team-F_1763235977720",
        "2025-11-15T10-23-45", "a", "A_b-9", "Removed-0123abcd",
    ])
    def test_what_the_app_generates_is_an_id(self, value):
        assert is_valid_id(value)

    @pytest.mark.parametrize("value", [
        "", "../x", "a/b", "a.b", "a b", "Zo\u00eb-1a2b", "abc\n", "\nabc", None, 7, ["a"], {"a": 1},
    ])
    def test_what_could_not_be_a_file_name_is_not(self, value):
        assert not is_valid_id(value)

    @pytest.mark.parametrize("value", ["_index", "_", "_erased-players", "__proto__"])
    def test_a_leading_underscore_is_kept_for_the_servers_own_files(self, value):
        assert not is_valid_id(value)

    @pytest.mark.parametrize("value", sorted(INHERITED_NAMES))
    def test_a_name_every_object_has_is_not_an_id(self, value):
        assert not is_valid_id(value)
        # ...while an ID that merely starts with one is an ordinary ID.
        assert is_valid_id(f"x{value.strip('_')}-1a2b")

    def test_an_id_has_a_longest_length(self, monkeypatch):
        assert is_valid_id("a" * config.MAX_ID_CHARS)
        assert not is_valid_id("a" * (config.MAX_ID_CHARS + 1))
        monkeypatch.setattr(config, "MAX_ID_CHARS", 10)
        assert is_valid_id("a" * 10) and not is_valid_id("a" * 11)

    def test_the_limit_leaves_room_for_the_longest_game_id_the_app_makes(self):
        """A game's ID is its date, both names and a timestamp. Names at the
        limit the server cuts them to would not fit, and no real name is
        that long; names of 80 characters each still do."""
        game_id = f"2026-10-03_{'A' * 80}_vs_{'B' * 80}_1791000000001"
        assert len(game_id) <= config.MAX_ID_CHARS and is_valid_id(game_id)


# =============================================================================
# Nesting, and keys no document needs
# =============================================================================

class TestDepth:
    @pytest.mark.parametrize("value,depth", [
        (1, 0), ("text", 0), (None, 0), ([], 1), ({}, 1), ({"a": 1}, 1), ([1, 2], 1),
        ({"a": [1]}, 2), ([{"a": {"b": []}}, [1]], 4),
    ])
    def test_depth_of(self, value, depth):
        assert depth_of(value) == depth

    def test_a_game_as_the_app_writes_it_is_far_inside_the_limit(self):
        assert depth_of(a_game()) == 8
        check_depth(a_game())

    def test_the_limit_is_the_setting(self, monkeypatch):
        check_depth(nested(config.MAX_JSON_DEPTH))
        with pytest.raises(Refused) as refused:
            check_depth(nested(config.MAX_JSON_DEPTH + 1), "The game")
        assert "The game is nested too deeply" in refused.value.detail
        monkeypatch.setattr(config, "MAX_JSON_DEPTH", 3)
        check_depth(nested(3))
        with pytest.raises(Refused):
            check_depth(nested(4))

    def test_a_document_nested_far_deeper_than_python_recurses_is_measured(self):
        deep = nested(50_000)
        assert depth_of(deep) == 50_000
        assert depth_of(deep, stop_after=32) == 33
        with pytest.raises(Refused):
            check_depth(deep)

    def test_a_wide_document_is_not_deep(self):
        check_depth({"points": [{"n": i, "tags": [i, i]} for i in range(5000)]})


class TestSettle:
    """One walk over a parsed document: keys no document needs, text that is
    not whole, numbers that are not finite."""

    def test_inherited_keys_are_removed_wherever_they_are(self):
        document = {
            "team": "Team A", "constructor": {"prototype": 1},
            "points": [{"__proto__": {"admin": True}, "possessions": [
                {"events": [{"type": "Throw", "toString": "x", "valueOf": 1, "score_flag": True}]}]}],
        }
        assert settle(document) == ["4 key(s) with an inherited name removed"]
        assert document == {"team": "Team A", "points": [{"possessions": [
            {"events": [{"type": "Throw", "score_flag": True}]}]}]}

    def test_values_and_ordinary_keys_stay(self):
        document = {"name": "constructor", "list": ["__proto__", "toString"], "prototypes": 2,
                    "score": 1.5, "big": 10 ** 30, "none": None, "flag": True,
                    "text": "Zo\u00eb \U0001F3C6"}
        before = copy.deepcopy(document)
        assert settle(document) == []
        assert document == before

    def test_a_very_deep_document_is_walked_without_recursion(self):
        deep = nested(50_000, {"__proto__": 1, "a": float("nan")})
        assert settle(deep) == ["1 key(s) with an inherited name removed",
                                "1 number(s) that are not finite replaced by null"]

    def test_half_a_character_pair_becomes_the_replacement_character(self):
        # What a browser sends for a symbol cut in the middle of an emoji.
        document = json.loads('{"teamSymbol": "BRK\\ud83e", "lines": [{"name": "Vertical \\ud83d"}],'
                              ' "whole": "BRK\\ud83e\\udd4f"}')
        assert settle(document) == ["2 text(s) with half a character pair mended"]
        assert document == {"teamSymbol": "BRK\ufffd", "lines": [{"name": "Vertical \ufffd"}],
                            "whole": "BRK\U0001F94F"}
        json.dumps(document, ensure_ascii=False).encode("utf-8")

    def test_a_key_with_half_a_pair_is_mended_too(self):
        document = json.loads('{"a\\ud83e": 1, "b": {"c\\udc00d": [2]}}')
        assert settle(document) == ["2 text(s) with half a character pair mended"]
        assert document == {"a\ufffd": 1, "b": {"c\ufffdd": [2]}}

    def test_a_mended_key_does_not_replace_one_that_is_there(self):
        document = json.loads('{"a\\ud83e": "odd", "a\\ufffd": "kept"}')
        settle(document)
        assert document == {"a\ufffd": "kept"}

    @pytest.mark.parametrize("literal", ["NaN", "Infinity", "-Infinity", "1e999", "-1e999"])
    def test_a_number_that_is_not_finite_becomes_null(self, literal):
        document = json.loads('{"gameStartTimestamp": %s, "points": [{"at": [%s, 2.5]}]}'
                              % (literal, literal))
        assert settle(document) == ["2 number(s) that are not finite replaced by null"]
        assert document == {"gameStartTimestamp": None, "points": [{"at": [None, 2.5]}]}
        json.dumps(document, allow_nan=False)

    def test_notes_are_added_to_the_list_given(self):
        notes = ["before"]
        assert settle({"__proto__": 1}, notes) is notes
        assert notes == ["before", "1 key(s) with an inherited name removed"]


class TestWholeText:
    @pytest.mark.parametrize("raw,whole", [
        ("", ""), ("Alice", "Alice"), ("Zo\u00eb \U0001F3C6", "Zo\u00eb \U0001F3C6"),
        ("BRK\ud83e", "BRK\ufffd"), ("a\ud83eb", "a\ufffdb"), ("\udc00", "\ufffd"),
        ("\udc00\ud83e", "\ufffd\ufffd"),
    ])
    def test_whole_text(self, raw, whole):
        assert whole_text(raw) == whole
        whole_text(raw).encode("utf-8")

    def test_text_that_is_whole_comes_back_as_it_is(self):
        text = "Zo\u00eb \U0001F3C6"
        assert whole_text(text) is text


# =============================================================================
# Text
# =============================================================================

class TestText:
    @pytest.mark.parametrize("raw,cleaned", [
        ("Alice", "Alice"), ("  Alice  ", "Alice"), ("Al\tice\n", "Al ice"),
        ("\x00\x1b[31mAlice\x7f", "[31mAlice"), ("Zo\u00eb \U0001F3C6", "Zo\u00eb \U0001F3C6"),
        ("a\u200db", "a\u200db"), ("\u0085x\u009f", "x"), ("   ", ""), ("", ""),
        # A name pasted from a spreadsheet cell keeps its words apart.
        ("Sam\tvan\nDyke", "Sam van Dyke"), ("Sam \r\n Dyke", "Sam Dyke"),
        ("Sam\u2028Dyke", "Sam Dyke"), ("Sam\u2029\u2029Dyke", "Sam Dyke"),
        # White space a coach typed is theirs.
        ("Sam  Dyke", "Sam  Dyke"), ("Sam\u00a0Dyke", "Sam\u00a0Dyke"),
        # Marks that turn the direction of the text show as nothing.
        ("Sam\u202eekyD", "SamekyD"), ("\u2066Sam\u2069", "Sam"), ("\u200eSam", "\u200eSam"),
        # Half an emoji.
        ("BRK\ud83e", "BRK\ufffd"),
    ])
    def test_clean_line(self, raw, cleaned):
        assert clean_line(raw) == cleaned
        assert clean_line(cleaned) == cleaned

    @pytest.mark.parametrize("raw,cleaned", [
        ('" " * 1_000_000 + "x\\x00"', "x"), ('"\\n " * 500_000', ""), ('"x" + "\\t" * 1_000_000 + "y"', "x y"),
    ], ids=["spaces", "line breaks", "tabs between"])
    def test_a_megabyte_of_white_space_is_cleaned_in_one_pass(self, raw, cleaned):
        """No step of the cleaning looks back over what it has passed. In a
        process of its own, which can be ended: one that did would take
        hours."""
        script = f"from document_checks import clean_line; assert clean_line({raw}) == {cleaned!r}"
        subprocess.run([sys.executable, "-c", script], check=True, timeout=60,
                       cwd=os.path.dirname(os.path.abspath(document_checks.__file__)),
                       env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})

    @pytest.mark.parametrize("raw,label", [
        ("Pool play", "Pool play"), ("  Day 1 ", "Day 1"), ("Day\t1", "Day 1"),
        ("P" * 90, "P" * 40),
        # The cut lands after a space: the label is the same on the next save.
        ("Championship bracket and Sunday morning games", "Championship bracket and Sunday morning"),
    ])
    def test_a_phase_label_has_one_form(self, raw, label):
        assert clean_phase(raw) == label
        assert clean_phase(label) == label

    @pytest.mark.parametrize("raw,name", [
        ("Morgan Vale", "Morgan Vale"), ("  Morgan\nVale ", "Morgan Vale"),
        ("", None), ("   ", None), ("\x00\x01", None),
        (None, None), (7, None), (["Morgan"], None), ({"name": "Morgan"}, None), (True, None),
    ])
    def test_clean_display_name(self, raw, name):
        assert clean_display_name(raw) == name

    def test_a_display_name_is_cut_to_the_limit(self):
        assert clean_display_name("M" * 500) == "M" * config.MAX_NAME_CHARS
        assert clean_display_name("M" * 99 + " " + "V" * 50) == "M" * 99


# =============================================================================
# Games
# =============================================================================

class TestGames:
    def test_a_game_as_the_app_writes_it_passes_unchanged(self):
        game = a_game()
        before = copy.deepcopy(game)
        assert check_game(game) == []
        assert game == before

    @pytest.mark.parametrize("game", [
        {"team": "Team A", "opponent": "Team F"},
        a_game(points=[]),
        a_game(rosterSnapshot=None),
        a_game(scores=None, pendingNextLine=None),
        a_game(teamId=None), a_game(teamId=""),
        a_game(points=[{"winner": "team"}]),
        a_game(points=[{"players": None, "possessions": None}]),
        a_game(points=[{"players": [], "possessions": [{"events": None}, {}]}]),
        a_game(rosterSnapshot={"players": None}),
        a_game(rosterSnapshot={"players": [{"name": "Alice"}]}),
        # Values the server does not read may be anything.
        a_game(points=[{"winner": ["team"], "startTimestamp": {"x": 1},
                        "possessions": [{"offensive": "yes", "events": [{"at": "soon", "hang": [1]}]}]}]),
        a_game(gameStartTimestamp=1791000000001, lastLineUsed={"a": [1, {"b": 2}]}),
    ], ids=lambda g: None)
    def test_what_is_taken(self, game):
        before = copy.deepcopy(game)
        assert check_game(game) == []
        assert game == before

    @pytest.mark.parametrize("change,reason", [
        ({"team": None}, "team must be text"),
        ({"team": 7}, "team must be text"),
        ({"opponent": ["Team F"]}, "opponent must be text"),
        ({"opponent": {"name": "Team F"}}, "opponent must be text"),
        ({"teamId": 7}, "Invalid teamId"),
        ({"teamId": ["Team-A-aaaa"]}, "Invalid teamId"),
        ({"teamId": {"$ne": None}}, "Invalid teamId"),
        ({"teamId": "../Team-B-bbbb"}, "Invalid teamId"),
        ({"teamId": "constructor"}, "Invalid teamId"),
        ({"points": None}, "points must be a list"),
        ({"points": 5}, "points must be a list"),
        ({"points": "many"}, "points must be a list"),
        ({"points": {"0": {}}}, "points must be a list"),
        ({"points": [5]}, "Each point must be an object"),
        ({"points": [{}, None]}, "Each point must be an object"),
        ({"points": [[]]}, "Each point must be an object"),
        ({"points": [{"players": "Alice"}]}, "players must be a list"),
        ({"points": [{"players": 5}]}, "players must be a list"),
        ({"points": [{"players": ["Alice", {"id": "Bob-11aa"}]}]}, "players must be a list"),
        ({"points": [{"players": [["Alice"]]}]}, "players must be a list"),
        ({"points": [{"possessions": 5}]}, "possessions must be a list"),
        ({"points": [{"possessions": {"0": {}}}]}, "possessions must be a list"),
        ({"points": [{"possessions": ["junk"]}]}, "possessions must be a list"),
        ({"points": [{"possessions": [{"events": 5}]}]}, "events must be a list"),
        ({"points": [{"possessions": [{"events": [7]}]}]}, "events must be a list"),
        ({"points": [{"possessions": [{"events": [{"throwerId": ["Alice-7f3a"]}]}]}]}, "throwerId must be text"),
        ({"points": [{"possessions": [{"events": [{"receiver": {"name": "Bob"}}]}]}]}, "receiver must be text"),
        ({"points": [{"possessions": [{"events": [{"pullerId": 7}]}]}]}, "pullerId must be text"),
        ({"rosterSnapshot": "x"}, "rosterSnapshot must be an object"),
        ({"rosterSnapshot": ["Alice"]}, "rosterSnapshot must be an object"),
        ({"rosterSnapshot": {"players": "Alice"}}, "rosterSnapshot.players must be a list"),
        ({"rosterSnapshot": {"players": ["Alice"]}}, "rosterSnapshot.players must be a list"),
        ({"rosterSnapshot": {"players": [{"id": ["Alice-7f3a"]}]}}, "id must be text"),
        ({"rosterSnapshot": {"players": [{"id": "Alice-7f3a", "name": {"a": 1}}]}}, "name must be text"),
        ({"scores": [2, 1]}, "scores must be an object"),
        ({"scores": "2-1"}, "scores must be an object"),
        ({"pendingNextLine": "oLine"}, "pendingNextLine must be an object"),
        ({"pendingNextLine": [1]}, "pendingNextLine must be an object"),
    ], ids=lambda value: None)
    def test_what_is_refused(self, change, reason):
        with pytest.raises(Refused) as refused:
            check_game(a_game(**change))
        assert reason in refused.value.detail

    @pytest.mark.parametrize("game", [None, [], "game", 7, [a_game()]])
    def test_a_game_is_an_object(self, game):
        with pytest.raises(Refused):
            check_game(game)

    def test_a_game_nested_too_deeply_is_refused(self):
        with pytest.raises(Refused) as refused:
            check_game(a_game(lastLineUsed=nested(config.MAX_JSON_DEPTH)))
        assert "nested too deeply" in refused.value.detail
        check_game(a_game(lastLineUsed=nested(config.MAX_JSON_DEPTH - 1)))

    def test_long_names_are_cut_and_never_refused(self):
        game = a_game(team="T" * 250, opponent="O" * 101)
        notes = check_game(game)
        assert game["team"] == "T" * config.MAX_NAME_CHARS
        assert game["opponent"] == "O" * config.MAX_NAME_CHARS
        assert notes == ["team cut from 250 to 100 characters",
                         "opponent cut from 101 to 100 characters"]

    def test_a_name_at_the_limit_is_left_alone(self):
        game = a_game(opponent="O" * config.MAX_NAME_CHARS)
        assert check_game(game) == [] and len(game["opponent"]) == config.MAX_NAME_CHARS

    @pytest.mark.parametrize("event_id", [7, ["Fall-Cup-1a2b"], {"id": "x"}, "../Fall-Cup", "Fall Cup", True])
    def test_an_event_id_that_is_not_an_id_is_left_out(self, event_id):
        game = a_game(eventId=event_id)
        assert check_game(game) == ["eventId was not an ID and was left out"]
        assert "eventId" not in game

    @pytest.mark.parametrize("event_id", [None, ""])
    def test_no_event_is_no_event(self, event_id):
        game = a_game(eventId=event_id)
        assert check_game(game) == [] and game["eventId"] == event_id

    def test_an_event_id_that_is_one_stays(self):
        game = a_game(eventId="Fall-Cup-1a2b")
        assert check_game(game) == [] and game["eventId"] == "Fall-Cup-1a2b"

    @pytest.mark.parametrize("phase", [7, ["Pool"], {"name": "Pool"}, False])
    def test_a_phase_that_is_not_text_is_left_out(self, phase):
        game = a_game(phase=phase)
        assert check_game(game) == ["phase was not text and was left out"]
        assert "phase" not in game

    def test_a_long_phase_is_cut(self):
        game = a_game(phase="P" * 90)
        assert check_game(game) == [f"phase cut from 90 to {config.MAX_PHASE_CHARS} characters"]
        assert game["phase"] == "P" * config.MAX_PHASE_CHARS

    def test_a_phase_is_one_line_and_stays_the_same_on_the_next_sync(self):
        game = a_game(phase="Championship bracket and Sunday morning games")
        check_game(game)
        assert game["phase"] == "Championship bracket and Sunday morning"
        assert check_game(game) == [] and game["phase"] == "Championship bracket and Sunday morning"
        game = a_game(phase=" Day\t1 ")
        assert check_game(game) == [] and game["phase"] == "Day 1"

    def test_a_long_scrimmage_label_is_cut_and_one_that_is_not_text_is_left_out(self):
        game = a_game(scrimmageName="S" * 150)
        assert check_game(game) == [
            f"scrimmageName cut from 150 to {config.MAX_NAME_CHARS} characters"]
        assert game["scrimmageName"] == "S" * config.MAX_NAME_CHARS
        game = a_game(scrimmageName=["Tuesday"])
        assert check_game(game) == ["scrimmageName was not text and was left out"]
        assert "scrimmageName" not in game
        game = a_game(scrimmageName=None)
        assert check_game(game) == [] and game["scrimmageName"] is None

    def test_what_could_not_be_sent_on_again_is_replaced(self):
        game = a_game(gameStartTimestamp=float("nan"), opponent="Team F \ud83e")
        game["points"][0]["possessions"][0]["events"][0]["hang"] = float("inf")
        notes = check_game(game)
        assert notes == ["1 text(s) with half a character pair mended",
                         "2 number(s) that are not finite replaced by null"]
        assert game["gameStartTimestamp"] is None and game["opponent"] == "Team F \ufffd"
        assert game["points"][0]["possessions"][0]["events"][0]["hang"] is None
        json.dumps(game, allow_nan=False, ensure_ascii=False).encode("utf-8")

    def test_inherited_keys_are_removed_from_a_game(self):
        game = a_game()
        game["__proto__"] = {"isAdmin": True}
        game["points"][0]["possessions"][0]["events"][0]["constructor"] = {"prototype": {}}
        game["rosterSnapshot"]["players"][0]["toString"] = "x"
        notes = check_game(game)
        assert notes == ["3 key(s) with an inherited name removed"]
        assert game == a_game()

    def test_notes_never_carry_a_value(self):
        secret = "Morgan Vale " * 20
        game = a_game(team=secret, opponent=secret, phase=secret, eventId=secret)
        for note in check_game(game):
            assert "Morgan" not in note


# =============================================================================
# Teams
# =============================================================================

PNG = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="


class TestTeams:
    def test_a_team_as_the_app_writes_it_passes_unchanged(self):
        team = {"id": "Team-A-aaaa", "name": "Team A", "teamSymbol": "TMA", "iconUrl": PNG,
                "playerIds": ["Alice-7f3a"], "lines": [{"name": "O", "players": ["Alice"]}],
                "sets": [], "setsEnabled": False, "viewerStatsLevel": "fun"}
        before = copy.deepcopy(team)
        assert check_team(team) == []
        assert team == before

    @pytest.mark.parametrize("name", [7, ["Team A"], {"en": "Team A"}, True])
    def test_a_name_that_is_not_text_is_refused(self, name):
        with pytest.raises(Refused) as refused:
            check_team({"name": name})
        assert "Team name must be text" in refused.value.detail
        with pytest.raises(Refused):
            check_team({"name": name}, stored={"name": "Team A"})

    @pytest.mark.parametrize("team", [{}, {"name": None}, {"name": ""}, {"name": "  \n "}])
    def test_a_new_team_needs_a_name(self, team):
        with pytest.raises(Refused) as refused:
            check_team(team)
        assert "Team name is required" in refused.value.detail

    @pytest.mark.parametrize("team", [{}, {"name": None}, {"name": ""}, {"name": "  \n "}])
    def test_an_existing_team_keeps_its_name_when_the_edit_has_none(self, team):
        notes = check_team(team, stored={"name": "Team A", "playerIds": []})
        assert team["name"] == "Team A"
        assert notes == ["name was empty; the stored one is kept"]

    def test_a_name_is_cleaned_and_cut(self):
        team = {"name": "  Team\tA  "}
        assert check_team(team) == [] and team["name"] == "Team A"
        team = {"name": "T" * 300}
        assert check_team(team) == ["name cut from 300 to 100 characters"]
        assert team["name"] == "T" * 100

    @pytest.mark.parametrize("symbol", [7, ["TMA"], {"s": 1}, False])
    def test_a_symbol_that_is_not_text_is_refused(self, symbol):
        with pytest.raises(Refused):
            check_team({"name": "Team A", "teamSymbol": symbol})

    def test_a_symbol_is_cut(self):
        team = {"name": "Team A", "teamSymbol": " ABCDEFGHIJKL "}
        assert check_team(team) == [f"teamSymbol cut from 12 to {config.MAX_SYMBOL_CHARS} characters"]
        assert team["teamSymbol"] == "ABCDEFGH"
        team = {"name": "Team A", "teamSymbol": None}
        assert check_team(team) == [] and team["teamSymbol"] is None

    @pytest.mark.parametrize("icon", [
        PNG,
        "data:image/jpeg;base64,/9j/4AAQSkZJRg==",
        "data:image/gif;base64,R0lGODlhAQABAAAAACw=",
        "data:image/webp;base64,UklGRg==",
    ])
    def test_an_inline_image_is_kept(self, icon):
        notes = []
        assert clean_icon(icon, notes) == icon and notes == []

    @pytest.mark.parametrize("icon", [
        "https://example.com/logo.png", "http://example.com/logo.png", "javascript:alert(1)",
        "data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=", "data:text/html;base64,PGI+", "data:image/png,rawbytes",
        "data:image/png;base64,", "data:image/png;base64,abc def", PNG + "\n", " " + PNG,
        "data:image/png;base64,AAAA\" onerror=\"x", 7, ["x"], {"url": PNG}, True,
    ], ids=lambda value: None)
    def test_anything_else_is_stored_as_no_icon_and_the_team_is_still_saved(self, icon):
        team = {"name": "Team A", "iconUrl": icon}
        notes = check_team(team)
        assert team == {"name": "Team A", "iconUrl": None}
        assert len(notes) == 1 and "iconUrl" in notes[0]
        assert "example.com" not in notes[0] and "base64" not in notes[0]

    @pytest.mark.parametrize("icon", [None, ""])
    def test_no_icon_is_no_icon(self, icon):
        team = {"name": "Team A", "iconUrl": icon}
        assert check_team(team) == [] and team["iconUrl"] is None

    def test_an_icon_over_the_limit_is_left_out(self, monkeypatch):
        monkeypatch.setattr(config, "MAX_ICON_CHARS", len(PNG) - 1)
        team = {"name": "Team A", "iconUrl": PNG}
        notes = check_team(team)
        assert team["iconUrl"] is None
        assert notes == [f"iconUrl of {len(PNG)} characters is over the limit and was left out"]

    def test_the_limit_holds_the_largest_icon_the_app_makes(self):
        """The app keeps icons under 256 KB of image; in base64 that is
        349,528 characters after the prefix."""
        largest = "data:image/png;base64," + "A" * 349_528
        assert clean_icon(largest, []) == largest

    def test_a_team_is_an_object_and_not_too_deep(self):
        for team in (None, [], "Team A"):
            with pytest.raises(Refused):
                check_team(team)
        with pytest.raises(Refused):
            check_team({"name": "Team A", "lines": nested(config.MAX_JSON_DEPTH)})

    def test_a_symbol_cut_in_the_middle_of_an_emoji_can_be_stored_and_sent_on(self):
        team = json.loads('{"name": "Team A", "teamSymbol": "BRK\\ud83e",'
                          ' "sets": [{"label": "Vertical stack \\ud83d"}]}')
        assert check_team(team) == ["2 text(s) with half a character pair mended"]
        assert team["teamSymbol"] == "BRK\ufffd" and team["sets"] == [{"label": "Vertical stack \ufffd"}]
        json.dumps(team, ensure_ascii=False).encode("utf-8")

    def test_inherited_keys_are_removed_from_a_team(self):
        team = {"name": "Team A", "__proto__": {"x": 1}, "lines": [{"constructor": 1, "name": "O"}]}
        assert check_team(team) == ["2 key(s) with an inherited name removed"]
        assert team == {"name": "Team A", "lines": [{"name": "O"}]}


# =============================================================================
# Players
# =============================================================================

class TestPlayers:
    @pytest.mark.parametrize("player", [
        {"id": "Alice-7f3a", "name": "Alice", "nickname": "", "gender": "FMP", "number": "7"},
        {"name": "Bob", "nickname": None, "gender": "MMP", "number": None},
        {"name": "Kris", "gender": "Unknown", "number": 2, "position": "handler", "defaultLine": "O"},
        {"name": "Morgan Vale", "number": 17.0},
        {"name": "Zo\u00eb"},
    ], ids=lambda value: None)
    def test_a_player_as_the_app_writes_it_passes_unchanged(self, player):
        before = copy.deepcopy(player)
        assert check_player(player) == []
        assert player == before

    @pytest.mark.parametrize("change", [
        {"name": 7}, {"name": ["Alice"]}, {"name": {"first": "Alice"}},
        {"nickname": 7}, {"nickname": ["Al"]}, {"nickname": {"n": "Al"}},
        {"number": ["7"]}, {"number": {"n": 7}}, {"number": True},
    ], ids=lambda value: None)
    def test_a_wrong_type_is_refused(self, change):
        with pytest.raises(Refused):
            check_player({"name": "Alice", **change})

    @pytest.mark.parametrize("player", [{}, {"name": None}, {"name": " "}])
    def test_a_new_player_needs_a_name_and_an_existing_one_keeps_theirs(self, player):
        with pytest.raises(Refused) as refused:
            check_player(dict(player))
        assert "Player name is required" in refused.value.detail
        edited = dict(player)
        assert check_player(edited, stored={"name": "Alice"}) == ["name was empty; the stored one is kept"]
        assert edited["name"] == "Alice"

    def test_long_text_is_cut(self):
        player = {"name": "A" * 150, "nickname": "N" * 101, "number": "1234567890" * 3}
        assert check_player(player) == [
            "name cut from 150 to 100 characters",
            "nickname cut from 101 to 100 characters",
            f"number cut from 30 to {config.MAX_JERSEY_CHARS} characters",
        ]
        assert (len(player["name"]), len(player["nickname"]), player["number"]) == (
            100, 100, "12345678901234567890")

    def test_a_jersey_number_in_words_is_kept(self):
        player = {"name": "Alice", "number": "Number 23"}
        assert check_player(player) == [] and player["number"] == "Number 23"

    def test_text_cut_just_after_a_space_is_the_same_on_the_next_save(self):
        player = {"name": "Alice", "nickname": "N" * 99 + " " + "x" * 20,
                  "number": "1234567890123456789 0"}
        check_player(player)
        assert player["nickname"] == "N" * 99 and player["number"] == "1234567890123456789"
        again = copy.deepcopy(player)
        assert check_player(again) == [] and again == player

    @pytest.mark.parametrize("gender", ["female", "", None, 7, ["FMP"], {"g": "FMP"}, "fmp"])
    def test_a_gender_the_app_does_not_write_is_left_out(self, gender):
        player = {"name": "Alice", "gender": gender}
        assert check_player(player) == ["gender was not a known value and was left out"]
        assert player == {"name": "Alice"}

    def test_inherited_keys_are_removed_from_a_player(self):
        player = {"name": "Alice", "__proto__": {"isAdmin": True}}
        assert check_player(player) == ["1 key(s) with an inherited name removed"]
        assert player == {"name": "Alice"}


# =============================================================================
# Events
# =============================================================================

class TestEvents:
    def test_an_event_as_the_app_writes_it_passes_unchanged(self):
        event = {"id": "Fall-Cup-1a2b", "name": "Fall Cup", "teamId": "Team-A-aaaa",
                 "phases": ["Pool play", "Bracket"], "status": "open", "defaults": {"gameTo": 13},
                 "roster": {"playerIds": ["Alice-7f3a"], "pickupPlayers": [], "overrides": {}}}
        before = copy.deepcopy(event)
        assert check_event(event) == []
        assert event == before

    @pytest.mark.parametrize("change", [
        {"name": 7}, {"name": {"toString": "x"}}, {"name": ["Fall Cup"]},
        {"phases": "Pool"}, {"phases": {"0": "Pool"}}, {"phases": 3},
        {"phases": ["Pool", 7]}, {"phases": [["Pool"]]}, {"phases": [{"name": "Pool"}]},
    ], ids=lambda value: None)
    def test_a_wrong_type_is_refused(self, change):
        with pytest.raises(Refused):
            check_event({"name": "Fall Cup", **change})

    def test_a_new_event_needs_a_name_and_an_existing_one_keeps_its_own(self):
        with pytest.raises(Refused) as refused:
            check_event({"teamId": "Team-A-aaaa"})
        assert "Event name is required" in refused.value.detail
        event = {"name": ""}
        check_event(event, stored={"name": "Fall Cup"})
        assert event["name"] == "Fall Cup"

    def test_it_is_settled_like_every_document(self):
        """Wherever in it: here in the parts this module does not read."""
        event = {"name": "Fall Cup", "defaults": {"gameTo": float("inf"), "note": "Field 3 \ud83c"},
                 "roster": {"playerIds": [], "overrides": {"constructor": 1}}}
        assert len(check_event(event)) == 3
        assert event == {"name": "Fall Cup", "defaults": {"gameTo": None, "note": "Field 3 \ufffd"},
                         "roster": {"playerIds": [], "overrides": {}}}

    def test_phases_are_cleaned_cut_and_counted(self):
        event = {"name": "Fall Cup", "phases": [" Pool ", "", "B" * 60, "\n"]}
        assert check_event(event) == [f"a phase cut from 60 to {config.MAX_PHASE_CHARS} characters"]
        assert event["phases"] == ["Pool", "B" * config.MAX_PHASE_CHARS]

        event = {"name": "Fall Cup", "phases": [f"Round {n}" for n in range(config.MAX_EVENT_PHASES + 5)]}
        assert check_event(event) == [
            f"phases cut from {config.MAX_EVENT_PHASES + 5} to {config.MAX_EVENT_PHASES} entries"]
        assert len(event["phases"]) == config.MAX_EVENT_PHASES and event["phases"][0] == "Round 0"

    def test_a_long_phase_is_the_same_on_the_next_save_of_the_event(self):
        event = {"name": "Fall Cup", "phases": ["Championship bracket and Sunday morning games"]}
        check_event(event)
        assert event["phases"] == ["Championship bracket and Sunday morning"]
        again = copy.deepcopy(event)
        assert check_event(again, stored=event) == [] and again == event

    def test_a_phase_listed_twice_is_kept_once(self):
        event = {"name": "Fall Cup", "phases": ["Pool", " Pool ", "Bracket", "B" * 50, "B" * 60]}
        notes = check_event(event)
        assert event["phases"] == ["Pool", "Bracket", "B" * config.MAX_PHASE_CHARS]
        assert "a phase listed more than once is kept once" in notes

    def test_no_phases_is_fine(self):
        for phases in (None, []):
            event = {"name": "Fall Cup", "phases": phases}
            assert check_event(event) == [] and event["phases"] == phases


def test_the_module_needs_nothing_but_the_limits_and_the_id_rule():
    """So that it can be run over documents that are already stored."""
    imported = {name for name in vars(document_checks)
                if getattr(vars(document_checks)[name], "__name__", "") in ("fastapi", "storage", "starlette")}
    assert imported == set()


# =============================================================================
# Settings
# =============================================================================

class TestSettings:
    """Each limit is one setting. One that is mistyped stops the server from
    starting; it does not quietly become some other limit."""

    def test_unset_or_blank_is_the_default(self, monkeypatch):
        monkeypatch.delenv("BREAKSIDE_TEST_LIMIT", raising=False)
        assert config._int_setting("BREAKSIDE_TEST_LIMIT", 40, minimum=1) == 40
        monkeypatch.setenv("BREAKSIDE_TEST_LIMIT", "  ")
        assert config._int_setting("BREAKSIDE_TEST_LIMIT", 40, minimum=1) == 40

    def test_a_whole_number_in_range_is_taken(self, monkeypatch):
        monkeypatch.setenv("BREAKSIDE_TEST_LIMIT", " 12 ")
        assert config._int_setting("BREAKSIDE_TEST_LIMIT", 40, minimum=1) == 12

    @pytest.mark.parametrize("value", ["abc", "1.5", "0", "-3", "12 teams"])
    def test_anything_else_refuses_and_does_not_repeat_the_value(self, monkeypatch, value):
        monkeypatch.setenv("BREAKSIDE_TEST_LIMIT", value)
        with pytest.raises(RuntimeError) as refused:
            config._int_setting("BREAKSIDE_TEST_LIMIT", 40, minimum=1)
        assert "BREAKSIDE_TEST_LIMIT" in str(refused.value)
        assert value not in str(refused.value)

    @pytest.mark.parametrize("name", [
        "MAX_JSON_DEPTH", "MAX_ID_CHARS", "MAX_NAME_CHARS", "MAX_SYMBOL_CHARS", "MAX_JERSEY_CHARS",
        "MAX_ICON_CHARS", "MAX_EVENT_PHASES", "MAX_PHASE_CHARS", "MAX_GAME_PLAYER_IDS",
        "IMAGE_FETCH_MAX_BYTES", "IMAGE_MAX_PIXELS", "IMAGE_FETCH_SECONDS", "IMAGE_FETCH_CONCURRENCY",
    ])
    def test_a_limit_on_a_document_or_a_picture_is_at_least_one(self, monkeypatch, name):
        """The settings read afresh, as at a start: with the variable that
        ARCHITECTURE.md names for this limit, once with 1 and once with 0."""
        def read():
            spec = importlib.util.spec_from_file_location("settings_read_afresh", config.__file__)
            settings = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(settings)
            return getattr(settings, name)

        monkeypatch.setenv(f"BREAKSIDE_{name}", "1")
        assert read() == 1
        monkeypatch.setenv(f"BREAKSIDE_{name}", "0")
        with pytest.raises(RuntimeError, match=f"BREAKSIDE_{name} must be a whole number of at least 1"):
            read()
