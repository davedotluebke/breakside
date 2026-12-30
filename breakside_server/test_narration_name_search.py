"""
Tests for the bound on the closest-name search (narration_limits.py; the
bound is the setting NARRATION_MAX_NAME_SEARCH_WORK in config.py).

A name in the model's reply that is not on the roster as written is compared
with every name on the roster. How many names a reply holds, and how long
they are, is the model's doing, so that work is measured per request and
stopped at a bound. Pinned here:

  - the measure: a comparison counts as its two lengths multiplied, each
    taken as eight at least, and getting a player's names ready counts too;
  - that the search really is measured, one request at a time;
  - what a route answers when a reply asks for more than the bound: what it
    answers for a failed model call, with nothing applied;
  - that honest requests, the heaviest included, are inside the default;
  - that the derivation does not run on the event loop;
  - the other thing a long reply can repeat: looking a word up in the
    reply's worksheet prepares the transcript once, however many phrases
    the reply lists.

No test here reaches a provider: the model calls are replaced by functions.

Run with: cd breakside_server && python -m pytest test_narration_name_search.py -v
"""
import os
import random
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import config
import narration_common
import narration_limits
import narration_lineup
import narration_squads
from narration import MODEL_FAILED
from narration_common import (
    RosterPlayer, _closest_roster_name, _evidence_in_transcript, _light_normalize,
    _resolve_roster_name, _worksheet_phrase,
)
from narration_limits import NameSearchTooLarge, count_name_search, name_search

from conftest import NARRATION_COACH, act_as

DEFAULT = 3_000_000


def players(*names):
    return [RosterPlayer(name=n, nickname=None, number=None, gender=None) for n in names]


# =============================================================================
# The measure
# =============================================================================

class TestTheMeasure:
    def test_a_comparison_counts_as_its_two_lengths_multiplied(self):
        with name_search() as search:
            count_name_search({"x" * 10}, {"y" * 12})
        assert search.work == 64 + 10 * 12

    def test_a_short_side_counts_as_eight(self):
        """A comparison of two short words has a cost of its own."""
        with name_search() as search:
            count_name_search({"abc"}, {"de"})
        assert search.work == 64 + 8 * 8

    def test_every_form_is_compared_with_every_candidate(self):
        with name_search() as search:
            count_name_search({"a" * 10, "b" * 20}, {"c" * 8, "d" * 16, "e" * 24})
        assert search.work == 64 + (10 + 20) * (8 + 16 + 24)

    def test_a_player_with_nothing_to_compare_still_counts(self):
        """Getting a player's names ready costs something whatever they are."""
        with name_search() as search:
            count_name_search({"abcdef"}, set())
        assert search.work == 64

    def test_past_the_bound_it_stops(self, monkeypatch):
        monkeypatch.setattr(config, "NARRATION_MAX_NAME_SEARCH_WORK", 1000)
        with name_search() as search:
            for _ in range(7):                       # 7 * 128 = 896
                count_name_search({"abc"}, {"de"})
            with pytest.raises(NameSearchTooLarge):
                count_name_search({"abc"}, {"de"})   # 1024
        assert search.work == 1024

    def test_each_block_starts_from_nothing(self, monkeypatch):
        monkeypatch.setattr(config, "NARRATION_MAX_NAME_SEARCH_WORK", 1000)
        for _ in range(5):
            with name_search() as search:
                for _ in range(7):
                    count_name_search({"abc"}, {"de"})
            assert search.work == 896

    def test_outside_a_block_nothing_is_counted(self, monkeypatch):
        """A test of one helper, or a tool, is not a request."""
        monkeypatch.setattr(config, "NARRATION_MAX_NAME_SEARCH_WORK", 1)
        for _ in range(10):
            count_name_search({"x" * 80}, {"y" * 80})
        assert _closest_roster_name("Dayna", players("Dana", "Bob")) == "Dana"

    def test_a_block_inside_a_block_is_its_own_request(self):
        with name_search() as outer:
            count_name_search({"abc"}, {"de"})
            with name_search() as inner:
                count_name_search({"abc"}, {"de"})
                count_name_search({"abc"}, {"de"})
            count_name_search({"abc"}, {"de"})
        assert (outer.work, inner.work) == (256, 256)


class TestTheSearchIsMeasured:
    def test_a_search_counts_each_player_once(self):
        """One count for each player: the forms of the heard name against
        that player's name, its words and the nickname."""
        roster = [
            RosterPlayer(name="Dana", nickname=None, number=None, gender=None),
            RosterPlayer(name="Morgan Vale", nickname="MV", number=None, gender=None),
        ]
        with name_search() as search:
            assert _closest_roster_name("Dayna", roster) == "Dana"
        dana = 64 + 8 * 8                                # "dayna" against "dana"
        morgan = 64 + 8 * (11 + 8 + 8 + 8)               # "morgan vale", "morgan", "vale", "mv"
        assert search.work == dana + morgan

    def test_a_name_on_the_roster_as_written_costs_nothing(self):
        roster = players("Alice", "Bob", "Charlie")
        with name_search() as search:
            assert _resolve_roster_name("Alice", roster) == ("Alice", False)
            assert _resolve_roster_name("bob", roster) == ("Bob", False)
        assert search.work == 0

    def test_a_word_longer_than_any_name_can_be_is_not_compared(self):
        """A roster name is at most NARRATION_MAX_NAME_CHARS long, so a
        longer word is nobody's name; and the length keeps one comparison
        small."""
        longest = config.NARRATION_MAX_NAME_CHARS
        roster = players("a" * longest, "Bob")
        with name_search() as search:
            assert _closest_roster_name("a" * (longest + 1), roster) is None
        assert search.work == 0
        with name_search() as search:
            assert _closest_roster_name("a" * longest, roster) == "a" * longest
        assert search.work > 0

    def test_a_derivation_is_one_request(self, monkeypatch):
        """Each derivation measures its own searching, from nothing: the
        bound is set so that one fits and two together would not."""
        req = narration_lineup.LineupRequest(
            game_id="g", transcript="Dayna in", current_selection=[],
            roster=[{"name": n} for n in ("Dana", "Bob", "Charlie")])
        reply = narration_lineup._parse_lineup_reply({"in": ["Dayna"], "out": []})
        with name_search() as search:
            narration_lineup._derive_players.__wrapped__(dict(reply), req)
        one = search.work
        assert one > 0
        monkeypatch.setattr(config, "NARRATION_MAX_NAME_SEARCH_WORK", one + one // 2)
        for _ in range(4):
            assert narration_lineup._derive_players(dict(reply), req).players == ["Dana"]


# =============================================================================
# The worksheet
# =============================================================================

TRANSCRIPT = "OK the line is Alice and Bob, then Dana in for seven. Seven stays on after that."


def phrase_by_checking_each(heard, phrases, transcript):
    """What _worksheet_phrase has to find, the long way round: the first
    phrase that holds the word and is itself a quote from the transcript,
    each phrase checked on its own."""
    word = _light_normalize(heard)
    if not word:
        return None
    for ph in phrases or []:
        if not isinstance(ph, dict):
            continue
        words = _light_normalize(ph.get("words", ""))
        if (words and f" {word} " in f" {words} "
                and _evidence_in_transcript(ph.get("words", ""), transcript)):
            return ph
    return None


class TestTheWorksheet:
    """A reply lists the phrases it cut the transcript into, and a word the
    model gave up on is looked for in each. A reply can list many, and the
    transcript is the longest text a request carries: it is prepared for the
    looking once for all of them, not once for each."""

    @pytest.fixture()
    def prepared(self, monkeypatch):
        """How often the transcript was prepared for the looking."""
        seen = []
        real = narration_common._light_normalize

        def counting(text):
            if text is TRANSCRIPT:
                seen.append(text)
            return real(text)

        monkeypatch.setattr(narration_common, "_light_normalize", counting)
        return seen

    def test_the_transcript_is_prepared_once_for_all_the_phrases(self, prepared):
        """Fifty phrases hold the word and none of them was spoken: every
        one has to be looked for, and the transcript is prepared once."""
        phrases = [{"words": f"seven and then {i}", "does": "in"} for i in range(50)]
        assert _worksheet_phrase("seven", phrases, TRANSCRIPT) is None
        assert len(prepared) == 1

    def test_it_is_not_prepared_when_no_phrase_holds_the_word(self, prepared):
        phrases = [{"words": f"the usual line {i}", "does": "in"} for i in range(50)]
        assert _worksheet_phrase("seven", phrases, TRANSCRIPT) is None
        assert prepared == []

    def test_the_phrase_that_was_spoken_is_the_one_found(self, prepared):
        phrases = [
            {"words": "seven sits this one", "does": "out"},     # holds the word, never said
            {"words": "Alice and Bob", "does": "in"},            # said, without the word
            {"words": "Dana in for SEVEN,", "does": "in"},       # said, with the word
            {"words": "seven stays on", "does": "in"},           # said too, but later in the list
        ]
        assert _worksheet_phrase("Seven", phrases, TRANSCRIPT) is phrases[2]
        assert len(prepared) == 1

    def test_it_finds_what_checking_each_phrase_would_find(self):
        """Against the long way round, on replies of every awkward shape: a
        phrase that is no object, one without words, words that are not
        text, punctuation and capitals the looking has to see through."""
        rng = random.Random(11)
        vocabulary = ["alice", "bob", "dana", "seven", "in", "for", "and", "the", "line", "is",
                      "comes", "off", "stays", "on", "7", "12"]
        found = 0
        for _ in range(400):
            spoken = [rng.choice(vocabulary) for _ in range(rng.randint(0, 30))]
            transcript = rng.choice([" ", ", ", " - ", ".  "]).join(spoken)
            phrases = []
            for _ in range(rng.randint(0, 8)):
                kind = rng.random()
                if kind < 0.1:
                    phrases.append(rng.choice([None, "seven in", 7, ["seven"]]))
                elif kind < 0.2:
                    phrases.append({"does": "in"})
                elif kind < 0.3:
                    phrases.append({"words": rng.choice([None, 7, "", "  ", "?!"]), "does": "in"})
                elif kind < 0.65 and spoken:
                    start = rng.randrange(len(spoken))
                    cut = spoken[start:start + rng.randint(1, 5)]
                    words = rng.choice([" ", ", ", "  "]).join(cut)
                    phrases.append({"words": rng.choice([words, words.upper(), words + "!"]), "does": "in"})
                else:
                    made_up = [rng.choice(vocabulary) for _ in range(rng.randint(1, 4))]
                    phrases.append({"words": " ".join(made_up), "does": "out"})
            if spoken and rng.random() < 0.6:
                heard = rng.choice(spoken)
                heard = rng.choice([heard, heard.upper(), heard + "."])
            else:
                heard = rng.choice(vocabulary + ["", "  ", "nobody", "?"])
            expected = phrase_by_checking_each(heard, phrases, transcript)
            assert _worksheet_phrase(heard, phrases, transcript) is expected
            found += expected is not None
        # The cases are not all of one kind.
        assert 50 < found < 350


# =============================================================================
# At the routes
# =============================================================================

FIRST = ["Alice", "Bob", "Charlie", "Dana", "Eve", "Hank", "Iris", "Jake", "Kris", "Mia",
         "Nora", "Omar", "Sam", "Tara", "Wes", "Zoe"]
LAST = ["Vale", "Stone", "Rivers", "Marsh", "Fields", "Brook", "Woods", "Hill", "Lake", "Dale"]


def full_roster(count):
    """``count`` players with two-word names, every other one with a
    nickname: as heavy as a real roster gets."""
    return [{"name": f"{FIRST[i % len(FIRST)]}{'' if i < len(FIRST) else i} {LAST[i % len(LAST)]}",
             "nickname": f"{FIRST[i % len(FIRST)][:2]}ster{i}" if i % 2 else None,
             "number": str(i), "gender": "FMP" if i % 2 else "MMP"} for i in range(count)]


def misheard(name, rng):
    """A recognizer's spelling of a name: a vowel slipped into each word."""
    words = []
    for word in name.split():
        at = rng.randrange(1, max(2, len(word) - 1))
        words.append(word[:at] + rng.choice("aeiouy") + word[at:])
    return " ".join(words)


def strangers(count, length=8, alphabet="qx", seed=5):
    """``count`` different words that are nobody's name. The default letters
    are in no name of ``full_roster``, so none of them resolves to a player."""
    rng = random.Random(seed)
    words = set()
    while len(words) < count:
        words.add("".join(rng.choice(alphabet) for _ in range(length)))
    return sorted(words)


def lineup_request(data, roster, transcript="the line"):
    return {"game_id": data["game_id"], "transcript": transcript, "roster": roster,
            "expected_count": 7, "previous_lineup": [], "current_selection": [roster[0]["name"]]}


def squads_request(data, roster, transcript="the squads"):
    return {"teamId": data["team_id"], "transcript": transcript,
            "roster": [dict(p, here=True, pinned=False) for p in roster],
            "squad_names": {"X": "Orange", "Y": "Black"},
            "current_squads": {"X": [roster[0]["name"]], "Y": [roster[1]["name"]]}}


# For each route: its path, how to build a request, a reply of the model
# that names these people, and how to tell that nothing was applied.
ROUTES = {
    "lineup": SimpleNamespace(
        path="/api/narration/lineup", request=lineup_request,
        reply=lambda names: narration_lineup._parse_lineup_reply({"in": list(names), "out": []}),
        nothing_applied=lambda data, roster: data["players"] == [],
        module=narration_lineup, call="_call_claude_lineup", derive="_derive_players",
    ),
    "squads": SimpleNamespace(
        path="/api/narration/squads", request=squads_request,
        reply=lambda names: narration_squads._parse_squads_reply(
            {"assign": [{"name": n, "squad": "Orange"} for n in names]}),
        nothing_applied=lambda data, roster: data["squads"] == {
            "X": [roster[0]["name"]], "Y": [roster[1]["name"]]},
        module=narration_squads, call="_call_claude_squads", derive="_derive_squads",
    ),
}


@pytest.fixture()
def client(narration_data):
    """A client acting as a coach of the seeded team."""
    from main import app

    act_as(NARRATION_COACH)
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture()
def answer(monkeypatch):
    """Make the model answer a route with a reply that names these people:
    ``answer("lineup", ["Dayna", ...])``."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")

    def with_names(route, names):
        spec = ROUTES[route]

        async def call(api_key, prompt):
            return spec.reply(names)
        monkeypatch.setattr(spec.module, spec.call, call)
    return with_names


@pytest.fixture()
def searches(monkeypatch):
    """Every request's measure, in order: ``searches[-1].work``."""
    made = []

    class Recorded(narration_limits.NameSearch):
        def __init__(self):
            super().__init__()
            made.append(self)

    monkeypatch.setattr(narration_limits, "NameSearch", Recorded)
    return made


class TestTheRoutes:
    @pytest.mark.parametrize("route", ROUTES)
    def test_a_reply_that_asks_for_too_much_is_answered_as_a_failed_call(
            self, client, narration_data, answer, searches, monkeypatch, caplog, route):
        monkeypatch.setattr(config, "NARRATION_MAX_NAME_SEARCH_WORK", 20_000)
        roster = full_roster(16)
        answer(route, strangers(50))
        with caplog.at_level("WARNING"):
            resp = client.post(ROUTES[route].path, json=ROUTES[route].request(narration_data, roster))
        assert resp.status_code == 200
        data = resp.json()
        assert data["error"] == MODEL_FAILED
        assert ROUTES[route].nothing_applied(data, roster)
        assert "more name searching than one request may do" in caplog.text
        # It stopped at the bound, not after all fifty.
        assert 20_000 < searches[-1].work < 22_000

    @pytest.mark.parametrize("route", ROUTES)
    def test_the_same_reply_inside_the_bound_is_worked_out(self, client, narration_data, answer,
                                                           searches, route):
        roster = full_roster(16)
        answer(route, strangers(50))
        resp = client.post(ROUTES[route].path, json=ROUTES[route].request(narration_data, roster))
        assert resp.status_code == 200
        data = resp.json()
        assert data["error"] is None
        assert len(data["unmatched"]) == 50
        assert 20_000 < searches[-1].work < DEFAULT

    @pytest.mark.parametrize("route", ROUTES)
    def test_each_request_is_measured_from_nothing(self, client, narration_data, answer,
                                                   searches, monkeypatch, route):
        roster = full_roster(16)
        answer(route, strangers(10))
        body = ROUTES[route].request(narration_data, roster)
        assert client.post(ROUTES[route].path, json=body).json()["error"] is None
        one = searches[-1].work
        assert one > 0
        # Room for one such request and not for two.
        monkeypatch.setattr(config, "NARRATION_MAX_NAME_SEARCH_WORK", one + one // 2)
        for _ in range(3):
            assert client.post(ROUTES[route].path, json=body).json()["error"] is None
            assert searches[-1].work == one

    @pytest.mark.parametrize("route", ROUTES)
    def test_an_ordinary_request_is_far_inside_the_default(self, client, narration_data, answer,
                                                           searches, route):
        """Seven names on a roster of sixteen, two of them misheard."""
        rng = random.Random(3)
        roster = full_roster(16)
        named = [p["name"].split()[0] for p in roster[2:9]]
        named[1], named[4] = misheard(named[1], rng), misheard(named[4], rng)
        answer(route, named)
        data = client.post(ROUTES[route].path,
                           json=ROUTES[route].request(narration_data, roster)).json()
        assert data["error"] is None and data["unmatched"] == []
        assert 0 < searches[-1].work * 50 < DEFAULT

    def test_the_heaviest_honest_request_fits_the_default(self, client, narration_data, answer,
                                                          searches):
        """Twenty people called by both names on the largest roster a
        request may carry, and the recognizer got every one of them wrong."""
        rng = random.Random(3)
        roster = full_roster(config.NARRATION_MAX_SQUAD_ROSTER_PLAYERS)
        named = [misheard(p["name"], rng) for p in rng.sample(roster, 20)]
        answer("squads", named)
        data = client.post("/api/narration/squads",
                           json=squads_request(narration_data, roster)).json()
        assert data["error"] is None
        assert DEFAULT // 3 < searches[-1].work < DEFAULT

    @pytest.mark.parametrize("route", ROUTES)
    def test_names_built_to_be_slow_stop_at_the_default(self, client, narration_data, answer,
                                                        searches, route):
        """Every name and nickname as long as a name may be and made of two
        letters, which is the slowest thing to compare, and a reply with
        three hundred more of the kind."""
        longest = config.NARRATION_MAX_NAME_CHARS
        count = (config.NARRATION_MAX_SQUAD_ROSTER_PLAYERS if route == "squads"
                 else config.NARRATION_MAX_ROSTER_PLAYERS)
        names = strangers(2 * count, length=longest, alphabet="ab", seed=9)
        roster = [{"name": names[2 * i], "nickname": names[2 * i + 1], "number": str(i),
                   "gender": "FMP"} for i in range(count)]
        answer(route, strangers(300, length=longest, alphabet="ab", seed=10))
        resp = client.post(ROUTES[route].path, json=ROUTES[route].request(narration_data, roster))
        assert resp.status_code == 200
        data = resp.json()
        assert data["error"] == MODEL_FAILED
        assert ROUTES[route].nothing_applied(data, roster)
        # One player's worth past the bound at most.
        assert DEFAULT < searches[-1].work <= DEFAULT + 64 + longest * 2 * longest

    @pytest.mark.parametrize("route", ROUTES)
    def test_the_derivation_does_not_run_on_the_event_loop(self, client, narration_data,
                                                           monkeypatch, route):
        """How long it takes follows the model's reply, so it runs in a
        worker thread and the loop serves every other request meanwhile."""
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        spec = ROUTES[route]
        threads = {}
        derive = getattr(spec.module, spec.derive)

        async def call(api_key, prompt):
            threads["loop"] = threading.get_ident()
            return spec.reply(["Dayna"])

        def watched(result, req):
            threads["derive"] = threading.get_ident()
            return derive(result, req)

        monkeypatch.setattr(spec.module, spec.call, call)
        monkeypatch.setattr(spec.module, spec.derive, watched)
        roster = full_roster(16)
        resp = client.post(spec.path, json=spec.request(narration_data, roster))
        assert resp.status_code == 200 and resp.json()["error"] is None
        assert threads["derive"] != threads["loop"]


class TestTheSetting:
    def test_the_default(self):
        assert config.NARRATION_MAX_NAME_SEARCH_WORK == DEFAULT

    def test_the_environment_sets_it(self, tmp_path):
        env = dict(os.environ, NARRATION_MAX_NAME_SEARCH_WORK="1234",
                   BREAKSIDE_DATA_DIR=str(tmp_path))
        done = subprocess.run(
            [sys.executable, "-B", "-c",
             "import config; print(config.NARRATION_MAX_NAME_SEARCH_WORK)"],
            env=env, cwd=Path(__file__).parent, capture_output=True, text=True)
        assert done.returncode == 0, done.stderr
        assert done.stdout.strip() == "1234"

    def test_zero_refuses_the_start(self, tmp_path):
        """A bound of nothing would fail every reply with a misheard name."""
        env = dict(os.environ, NARRATION_MAX_NAME_SEARCH_WORK="0",
                   BREAKSIDE_DATA_DIR=str(tmp_path))
        done = subprocess.run([sys.executable, "-B", "-c", "import config"], env=env,
                              cwd=Path(__file__).parent, capture_output=True, text=True)
        assert done.returncode != 0
        assert "NARRATION_MAX_NAME_SEARCH_WORK must be a whole number of at least 1" in done.stderr
