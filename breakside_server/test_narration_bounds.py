"""
Tests for the size of one narration request (narration_limits.py; every
number is a setting in config.py).

Three things are pinned:

  - Every field of every request model has a bound. The models' own JSON
    schema is walked, so a field added later without one fails here.
  - Each bound holds at the route: one past it is a 422 and nothing is sent
    to the model; exactly at it is accepted.
  - The prompt as a whole has a bound: fields that are each inside their own
    can still add up to too much, and that request is a 413 with nothing
    sent either.

No test here reaches a provider. The three model calls are replaced by a
recorder (the ``model`` fixture) that keeps the prompts it was handed; only
``get_current_user`` is overridden, so the routes' real authorization runs
against the seeded storage of the ``narration_data`` fixture.

Run with: cd breakside_server && python -m pytest test_narration_bounds.py -v
"""
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import config
import narration
import narration_limits
import narration_lineup
import narration_squads
from narration import FinalizeRequest
from narration_lineup import LineupRequest
from narration_squads import SquadsRequest

from conftest import NARRATION_COACH, NARRATION_GAME_ID


# =============================================================================
# Requests
# =============================================================================

# The canonical fictional roster (ARCHITECTURE.md § Names in examples).
ROSTER = [
    {"name": "Alice", "nickname": "Ace", "number": "7", "gender": "FMP"},
    {"name": "Bob", "nickname": None, "number": "11", "gender": "MMP"},
    {"name": "Morgan Vale", "nickname": "MV", "number": None, "gender": None},
]


def finalize_body(data):
    return {
        "game_id": data["game_id"],
        "transcript": "Alice throws to Bob for the score",
        "roster": [{k: p[k] for k in ("name", "nickname", "number")} for p in ROSTER],
        "provisional_events": [
            {"id": "prov-1-1", "type": "Throw", "summary": "Alice throws to Bob"},
        ],
        "game_context": {"offense": True, "our_score": 3, "their_score": 2, "point": 6},
    }


def lineup_body(data):
    return {
        "game_id": data["game_id"],
        "transcript": "Alice goes in for Bob",
        "roster": [dict(p) for p in ROSTER],
        "expected_count": 7,
        "previous_lineup": ["Bob", "Morgan Vale"],
        "current_selection": ["Bob"],
    }


def squads_body(data):
    return {
        "teamId": data["team_id"],
        "transcript": "Alice on Orange, Bob on Black",
        "roster": [dict(p, here=True, pinned=False) for p in ROSTER],
        "squad_names": {"X": "Orange", "Y": "Black"},
        "current_squads": {"X": ["Morgan Vale"], "Y": ["Bob"]},
    }


ROUTES = {
    "finalize": ("/api/narration/finalize", finalize_body),
    "lineup": ("/api/narration/lineup", lineup_body),
    "squads": ("/api/narration/squads", squads_body),
}


def send(client, data, route, change=None):
    """POST the route's ordinary request, after ``change`` has had its way
    with the body."""
    path, build = ROUTES[route]
    body = build(data)
    if change:
        change(body)
    return client.post(path, json=body)


@pytest.fixture()
def client(narration_data):
    """TestClient authenticated as a real coach of the seeded game's team."""
    from main import app
    from auth.jwt_validation import get_current_user

    app.dependency_overrides[get_current_user] = lambda: NARRATION_COACH
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture()
def model(monkeypatch):
    """The three model calls, replaced by one recorder. ``model.prompts`` is
    every prompt a route handed to "the model"; each call answers with an
    empty, well-formed reply."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    recorder = SimpleNamespace(prompts=[])

    async def finalize(api_key, prompt):
        recorder.prompts.append(prompt)
        return []

    async def lineup(api_key, prompt):
        recorder.prompts.append(prompt)
        return {"in": [], "out": [], "unmatched": [], "note": ""}

    async def squads(api_key, prompt):
        recorder.prompts.append(prompt)
        return {"phrases": [], "clear": False, "clear_said": "", "assign": [],
                "groups": [], "rest": "", "rest_said": "", "out": [],
                "unmatched": [], "note": ""}

    monkeypatch.setattr(narration, "_call_claude_finalize", finalize)
    monkeypatch.setattr(narration_lineup, "_call_claude_lineup", lineup)
    monkeypatch.setattr(narration_squads, "_call_claude_squads", squads)
    return recorder


# =============================================================================
# Every field has a bound
# =============================================================================

# Identifiers. The authorization dependency checks their shape before the
# model sees them (validation.py), and no prompt contains one.
IDS = {"game_id", "teamId"}


def unbounded(schema):
    """Paths of the values in a model's JSON schema that carry no bound: a
    string without a maximum length, a list without a maximum size, a number
    without a range, an object that takes any key (shown as ``{*}``), and a
    value of no stated type, which can be anything."""
    defs = schema.get("$defs", {})
    found = []

    def walk(node, path):
        if "$ref" in node:
            return walk(defs[node["$ref"].rsplit("/", 1)[1]], path)
        if "enum" in node or "const" in node:
            return
        if "anyOf" in node:
            for option in node["anyOf"]:
                walk(option, path)
            return
        kind = node.get("type")
        if kind == "object":
            for name, prop in node.get("properties", {}).items():
                if path or name not in IDS:
                    walk(prop, f"{path}.{name}" if path else name)
            # The keys a model does not name: refused or dropped unless the
            # schema lets them in, and an object with no fields lets in all.
            extra = node.get("additionalProperties", "properties" not in node)
            if extra and "enum" not in node.get("propertyNames", {}):
                found.append(path + "{*}")
            if isinstance(extra, dict):
                walk(extra, path + "{}")
        elif kind == "array":
            if "maxItems" not in node:
                found.append(path)
            walk(node.get("items", {}), path + "[]")
        elif not (kind in ("null", "boolean")
                  or kind == "string" and "maxLength" in node
                  or kind in ("integer", "number") and "minimum" in node and "maximum" in node):
            found.append(path)

    walk(schema, "")
    return found


class TestEveryFieldIsBounded:
    @pytest.mark.parametrize("request_model", [FinalizeRequest, LineupRequest, SquadsRequest])
    def test_no_field_is_without_a_bound(self, request_model):
        assert unbounded(request_model.model_json_schema()) == []

    def test_the_walk_sees_an_unbounded_field(self):
        """The check above is only worth something if it can fail."""
        from typing import Any, Dict, List, Literal, Optional
        from pydantic import BaseModel, Field

        class Inner(BaseModel):
            label: str

        class Loose(BaseModel):
            game_id: str
            words: Optional[str] = None
            names: List[narration_limits.PlayerName] = []
            size: int = 0
            inner: Inner
            squads: Dict[str, List[str]] = {}
            ratio: float = 0.0
            anything: Any = None
            few: List[Any] = Field(default=[], max_length=5)
            blob: Optional[dict] = None
            by_name: Dict[str, narration_limits.PlayerName] = {}

        assert sorted(unbounded(Loose.model_json_schema())) == [
            "anything", "blob{*}", "by_name{*}", "few[]", "inner.label", "names", "ratio", "size",
            "squads{*}", "squads{}", "squads{}[]", "words",
        ]

        class Tight(BaseModel):
            teamId: str
            words: Optional[narration_limits.PlayerName] = None
            share: float = Field(default=0.0, ge=0, le=1)
            here: bool = True
            side: Literal["X", "Y"] = "X"
            kind: Literal["line"] = "line"
            squads: Dict[narration_limits.SquadKey, narration_limits.SquadNames] = {}

        assert unbounded(Tight.model_json_schema()) == []


# =============================================================================
# Each bound, at the route
# =============================================================================

def set_path(body, path, value):
    """Set ``body[a][b]...`` for a path like ("roster", 0, "name")."""
    target = body
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value


# (route, the field, the setting that bounds it)
TEXT_BOUNDS = [
    ("finalize", ("transcript",), "NARRATION_MAX_TRANSCRIPT_CHARS"),
    ("finalize", ("roster", 0, "name"), "NARRATION_MAX_NAME_CHARS"),
    ("finalize", ("roster", 0, "nickname"), "NARRATION_MAX_NAME_CHARS"),
    ("finalize", ("roster", 0, "number"), "NARRATION_MAX_NUMBER_CHARS"),
    ("finalize", ("provisional_events", 0, "id"), "NARRATION_MAX_EVENT_REF_CHARS"),
    ("finalize", ("provisional_events", 0, "type"), "NARRATION_MAX_EVENT_REF_CHARS"),
    ("finalize", ("provisional_events", 0, "summary"), "NARRATION_MAX_EVENT_SUMMARY_CHARS"),
    ("lineup", ("transcript",), "NARRATION_MAX_TRANSCRIPT_CHARS"),
    ("lineup", ("roster", 0, "name"), "NARRATION_MAX_NAME_CHARS"),
    ("lineup", ("roster", 0, "nickname"), "NARRATION_MAX_NAME_CHARS"),
    ("lineup", ("roster", 0, "number"), "NARRATION_MAX_NUMBER_CHARS"),
    ("lineup", ("previous_lineup", 0), "NARRATION_MAX_NAME_CHARS"),
    ("lineup", ("current_selection", 0), "NARRATION_MAX_NAME_CHARS"),
    ("squads", ("transcript",), "NARRATION_MAX_TRANSCRIPT_CHARS"),
    ("squads", ("roster", 0, "name"), "NARRATION_MAX_NAME_CHARS"),
    ("squads", ("roster", 0, "nickname"), "NARRATION_MAX_NAME_CHARS"),
    ("squads", ("roster", 0, "number"), "NARRATION_MAX_NUMBER_CHARS"),
    ("squads", ("squad_names", "X"), "NARRATION_MAX_SQUAD_NAME_CHARS"),
    ("squads", ("squad_names", "Y"), "NARRATION_MAX_SQUAD_NAME_CHARS"),
    ("squads", ("current_squads", "X", 0), "NARRATION_MAX_NAME_CHARS"),
    ("squads", ("current_squads", "Y", 0), "NARRATION_MAX_NAME_CHARS"),
]

# (route, the list, the setting that bounds it, one entry of it)
LIST_BOUNDS = [
    ("finalize", ("roster",), "NARRATION_MAX_ROSTER_PLAYERS",
     lambda i: {"name": f"P{i}", "nickname": None, "number": None}),
    ("finalize", ("provisional_events",), "NARRATION_MAX_PROVISIONAL_EVENTS",
     lambda i: {"id": f"prov-1-{i}", "type": "Throw", "summary": ""}),
    ("lineup", ("roster",), "NARRATION_MAX_ROSTER_PLAYERS",
     lambda i: {"name": f"P{i}", "nickname": None, "number": None}),
    ("lineup", ("previous_lineup",), "NARRATION_MAX_ROSTER_PLAYERS", lambda i: f"P{i}"),
    ("lineup", ("current_selection",), "NARRATION_MAX_ROSTER_PLAYERS", lambda i: f"P{i}"),
    ("squads", ("roster",), "NARRATION_MAX_SQUAD_ROSTER_PLAYERS",
     lambda i: {"name": f"P{i}", "nickname": None, "number": None}),
    ("squads", ("current_squads", "X"), "NARRATION_MAX_SQUAD_ROSTER_PLAYERS", lambda i: f"P{i}"),
    ("squads", ("current_squads", "Y"), "NARRATION_MAX_SQUAD_ROSTER_PLAYERS", lambda i: f"P{i}"),
]

# (route, the number)
COUNT_FIELDS = [
    ("finalize", ("game_context", "our_score")),
    ("finalize", ("game_context", "their_score")),
    ("finalize", ("game_context", "point")),
    ("lineup", ("expected_count",)),
]


def _case_id(value):
    if isinstance(value, tuple):
        return ".".join(str(part) for part in value)
    return value if isinstance(value, str) else ""


class TestFieldBounds:
    """Oversize input is refused, not cut to fit, and refused before any of
    it is sent anywhere."""

    def test_a_name_and_a_number_have_room_for_a_remark(self):
        """A lineup or squads request carries the whole roster, so a player
        over one of these bounds stops both for the team."""
        assert config.NARRATION_MAX_NAME_CHARS == 100
        assert config.NARRATION_MAX_NUMBER_CHARS == 20

    @pytest.mark.parametrize("route,path,setting", TEXT_BOUNDS, ids=_case_id)
    def test_text_one_past_its_bound_is_422(self, client, narration_data, model,
                                            route, path, setting):
        bound = getattr(config, setting)
        resp = send(client, narration_data, route,
                    lambda body: set_path(body, path, "x" * (bound + 1)))
        assert resp.status_code == 422
        assert model.prompts == []

    @pytest.mark.parametrize("route,path,setting", TEXT_BOUNDS, ids=_case_id)
    def test_text_at_its_bound_is_accepted(self, client, narration_data, model,
                                           route, path, setting):
        bound = getattr(config, setting)
        resp = send(client, narration_data, route,
                    lambda body: set_path(body, path, "x" * bound))
        assert resp.status_code == 200
        assert len(model.prompts) == 1

    @pytest.mark.parametrize("route,path,setting,entry", LIST_BOUNDS, ids=_case_id)
    def test_list_one_past_its_bound_is_422(self, client, narration_data, model,
                                            route, path, setting, entry):
        bound = getattr(config, setting)
        resp = send(client, narration_data, route,
                    lambda body: set_path(body, path, [entry(i) for i in range(bound + 1)]))
        assert resp.status_code == 422
        assert model.prompts == []

    @pytest.mark.parametrize("route,path,setting,entry", LIST_BOUNDS, ids=_case_id)
    def test_list_at_its_bound_is_accepted(self, client, narration_data, model,
                                           route, path, setting, entry):
        bound = getattr(config, setting)
        resp = send(client, narration_data, route,
                    lambda body: set_path(body, path, [entry(i) for i in range(bound)]))
        assert resp.status_code == 200
        assert len(model.prompts) == 1

    @pytest.mark.parametrize("route,path", COUNT_FIELDS, ids=_case_id)
    @pytest.mark.parametrize("value,status", [(0, 200), (999, 200), (1000, 422), (-1, 422),
                                              (10 ** 40, 422)])
    def test_a_count_is_small_and_not_negative(self, client, narration_data, model,
                                               route, path, value, status):
        resp = send(client, narration_data, route, lambda body: set_path(body, path, value))
        assert resp.status_code == status
        assert len(model.prompts) == (1 if status == 200 else 0)

    @pytest.mark.parametrize("route", ["lineup", "squads"])
    def test_a_gender_group_is_a_short_word(self, client, narration_data, model, route):
        resp = send(client, narration_data, route,
                    lambda body: set_path(body, ("roster", 0, "gender"), "x" * 17))
        assert resp.status_code == 422
        assert model.prompts == []
        # The longest value a client sends for a player of neither group.
        resp = send(client, narration_data, route,
                    lambda body: set_path(body, ("roster", 0, "gender"), "Unknown"))
        assert resp.status_code == 200

    @pytest.mark.parametrize("field", ["squad_names", "current_squads"])
    def test_squads_names_no_squad_but_the_two(self, client, narration_data, model, field):
        """A scrimmage has two squads. A third key would be a way to carry
        more than the two bounded entries."""
        extra = "Green" if field == "squad_names" else ["Alice"]
        resp = send(client, narration_data, "squads",
                    lambda body: body[field].update({"Z": extra}))
        assert resp.status_code == 422
        assert model.prompts == []

    def test_a_missing_squad_name_is_still_answered_in_words(self, client, narration_data, model):
        """Bounding the keys did not turn the picker's "name both squads"
        answer into a validation error."""
        resp = send(client, narration_data, "squads",
                    lambda body: body["squad_names"].pop("Y"))
        assert resp.status_code == 200
        assert resp.json()["error"] == "Both squad names are required"
        assert model.prompts == []


# =============================================================================
# The prompt as a whole
# =============================================================================

# One character, four bytes of UTF-8: a transcript of these is inside its
# bound in characters and far outside the prompt's in bytes.
DISC = "\U0001F94F"


def every_field_at_its_bound(route):
    """A change that fills every field of the route's request to its bound."""
    name = "n" * config.NARRATION_MAX_NAME_CHARS
    number = "9" * config.NARRATION_MAX_NUMBER_CHARS
    transcript = "t" * config.NARRATION_MAX_TRANSCRIPT_CHARS

    def players(count, **extra):
        return [dict(name=name, nickname=name, number=number, **extra) for _ in range(count)]

    def finalize(body):
        body["transcript"] = transcript
        body["roster"] = players(config.NARRATION_MAX_ROSTER_PLAYERS)
        body["provisional_events"] = [
            {"id": "i" * config.NARRATION_MAX_EVENT_REF_CHARS,
             "type": "y" * config.NARRATION_MAX_EVENT_REF_CHARS,
             "summary": "s" * config.NARRATION_MAX_EVENT_SUMMARY_CHARS}
        ] * config.NARRATION_MAX_PROVISIONAL_EVENTS
        body["game_context"] = {"offense": True, "our_score": 999, "their_score": 999,
                                "point": 999}

    def lineup(body):
        body["transcript"] = transcript
        body["roster"] = players(config.NARRATION_MAX_ROSTER_PLAYERS, gender="FMP")
        body["expected_count"] = 999
        body["previous_lineup"] = [name] * config.NARRATION_MAX_ROSTER_PLAYERS
        body["current_selection"] = [name] * config.NARRATION_MAX_ROSTER_PLAYERS

    def squads(body):
        body["transcript"] = transcript
        body["roster"] = players(config.NARRATION_MAX_SQUAD_ROSTER_PLAYERS, gender="FMP",
                                 here=True, pinned=False)
        body["squad_names"] = {"X": "x" * config.NARRATION_MAX_SQUAD_NAME_CHARS,
                               "Y": "y" * config.NARRATION_MAX_SQUAD_NAME_CHARS}
        body["current_squads"] = {"X": [name] * config.NARRATION_MAX_SQUAD_ROSTER_PLAYERS,
                                  "Y": [name] * config.NARRATION_MAX_SQUAD_ROSTER_PLAYERS}

    return {"finalize": finalize, "lineup": lineup, "squads": squads}[route]


class TestPromptBound:
    def test_the_bound_counts_bytes(self):
        limit = config.NARRATION_MAX_PROMPT_BYTES
        narration_limits.check_prompt("x" * limit)
        with pytest.raises(HTTPException) as refused:
            narration_limits.check_prompt("x" * (limit + 1))
        assert refused.value.status_code == 413
        assert refused.value.detail == narration_limits.PROMPT_TOO_LARGE
        # Fewer characters than the bound, more bytes than it.
        with pytest.raises(HTTPException):
            narration_limits.check_prompt(DISC * (limit // 4 + 1))

    @pytest.mark.parametrize("route", ROUTES)
    def test_a_prompt_over_the_bound_is_413_and_never_sent(self, client, narration_data,
                                                          model, route):
        """Every field inside its own bound, and still too much: the
        transcript is at its bound in characters, each of them four bytes."""
        transcript = DISC * config.NARRATION_MAX_TRANSCRIPT_CHARS
        resp = send(client, narration_data, route,
                    lambda body: body.update(transcript=transcript))
        assert resp.status_code == 413
        assert resp.json() == {"detail": narration_limits.PROMPT_TOO_LARGE}
        assert model.prompts == []

    def test_many_fields_inside_their_bounds_add_up_to_413(self, client, narration_data, model):
        """Plain ASCII, no field over its bound: a hundred events with a
        full-length summary each are more than one prompt may hold."""
        resp = send(client, narration_data, "finalize", every_field_at_its_bound("finalize"))
        assert resp.status_code == 413
        assert model.prompts == []

    @pytest.mark.parametrize("route", ROUTES)
    def test_the_largest_request_never_sends_more_than_the_bound(self, client, narration_data,
                                                                 model, route):
        """Whatever the fields' bounds allow, what reaches the model is no
        larger than the prompt's bound: the request is either refused or
        sent within it."""
        resp = send(client, narration_data, route, every_field_at_its_bound(route))
        assert resp.status_code in (200, 413)
        assert len(model.prompts) == (1 if resp.status_code == 200 else 0)
        for prompt in model.prompts:
            assert len(prompt.encode("utf-8")) <= config.NARRATION_MAX_PROMPT_BYTES

    @pytest.mark.parametrize("route", ROUTES)
    def test_an_ordinary_request_is_far_inside_the_bound(self, client, narration_data,
                                                         model, route):
        resp = send(client, narration_data, route)
        assert resp.status_code == 200
        (prompt,) = model.prompts
        assert len(prompt.encode("utf-8")) < config.NARRATION_MAX_PROMPT_BYTES / 2

    def test_the_setting_is_read_when_the_request_arrives(self, client, narration_data,
                                                          model, monkeypatch):
        monkeypatch.setattr(config, "NARRATION_MAX_PROMPT_BYTES", 1000)
        resp = send(client, narration_data, "lineup")
        assert resp.status_code == 413
        assert model.prompts == []


# =============================================================================
# The settings
# =============================================================================

class TestIntSetting:
    def test_unset_or_blank_is_the_default(self, monkeypatch):
        monkeypatch.delenv("NARRATION_TEST_SETTING", raising=False)
        assert config._int_setting("NARRATION_TEST_SETTING", 40) == 40
        monkeypatch.setenv("NARRATION_TEST_SETTING", "  ")
        assert config._int_setting("NARRATION_TEST_SETTING", 40) == 40

    def test_the_environment_overrides_the_default(self, monkeypatch):
        monkeypatch.setenv("NARRATION_TEST_SETTING", " 12 ")
        assert config._int_setting("NARRATION_TEST_SETTING", 40) == 12

    @pytest.mark.parametrize("value", ["forty", "4.5", "1e3", "-1", "0", "101"])
    def test_a_value_it_cannot_use_refuses_the_start(self, monkeypatch, value):
        """A mistyped limit must not quietly become some other limit. The
        message names the variable and the range, not the value."""
        monkeypatch.setenv("NARRATION_TEST_SETTING", value)
        with pytest.raises(RuntimeError) as refused:
            config._int_setting("NARRATION_TEST_SETTING", 40, minimum=1, maximum=100)
        assert "NARRATION_TEST_SETTING" in str(refused.value)
        assert "1 to 100" in str(refused.value)
        assert value not in str(refused.value).replace("1 to 100", "")

    def test_zero_is_a_value_when_the_range_allows_it(self, monkeypatch):
        monkeypatch.setenv("NARRATION_TEST_SETTING", "0")
        assert config._int_setting("NARRATION_TEST_SETTING", 40) == 0

    def test_the_request_models_follow_the_environment(self, tmp_path):
        """The bounds are read when the server starts. A fresh interpreter
        with two of them set differently refuses what this one accepts."""
        script = (
            "import config, narration_limits\n"
            "from pydantic import TypeAdapter, ValidationError\n"
            "assert config.NARRATION_MAX_NAME_CHARS == 5\n"
            "assert narration_limits.MAX_ROSTER_PLAYERS == 3\n"
            "name = TypeAdapter(narration_limits.PlayerName)\n"
            "name.validate_python('Alice')\n"
            "try:\n"
            "    name.validate_python('Morgan Vale')\n"
            "except ValidationError:\n"
            "    print('refused')\n"
        )
        env = dict(os.environ, NARRATION_MAX_NAME_CHARS="5", NARRATION_MAX_ROSTER_PLAYERS="3",
                   BREAKSIDE_DATA_DIR=str(tmp_path))
        done = subprocess.run([sys.executable, "-B", "-c", script], env=env,
                              cwd=Path(__file__).parent, capture_output=True, text=True)
        assert done.returncode == 0, done.stderr
        assert done.stdout.strip() == "refused"
