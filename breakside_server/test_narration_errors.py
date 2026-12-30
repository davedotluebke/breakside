"""
Tests for what narration tells a caller when a provider fails: a fixed
sentence, and nothing of what the provider said (narration.py:
``SPEECH_FAILED`` for the token route, ``MODEL_FAILED`` for the three model
routes).

Pinned here, for each route:

  - whatever the provider answers, and whatever goes wrong on the way to
    it, the caller gets the same fixed text, and the provider's own words
    (a marker planted in its answer) are nowhere in the response;
  - the token route answers 502 whatever status the provider gave;
  - the model routes keep their contract: a 200 that changes nothing and
    carries ``error``;
  - the server's log does have what the provider said, except the body of
    a successful mint, which is where the secret is.

No test here reaches a provider. Both are faked at the transport, so each
test runs the server's real request and its real reading of the answer.

Run with: cd breakside_server && python -m pytest test_narration_errors.py -v
"""
import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

import narration
import narration_common
import narration_limits
from narration import MODEL_FAILED, SPEECH_FAILED

from conftest import NARRATION_COACH, act_as

# Planted in what a fake provider answers; must never come back to a caller.
MARKER = "provider-words-xyzzy"

OPENAI_KEY = "test-openai-key"
ANTHROPIC_KEY = "test-anthropic-key"
SECRET = "ek_test_secret"


class FakeProvider:
    """A provider at the transport. ``reply`` is what it does with the next
    requests: an ``httpx.Response`` to give, or an exception to raise.
    ``requests`` is every request it was sent."""

    def __init__(self):
        self.reply = httpx.Response(500, text="no reply was set for this test")
        self.requests = []

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            if isinstance(self.reply, Exception):
                raise self.reply
            # A Response is read once; give each request a copy.
            return httpx.Response(self.reply.status_code, content=self.reply.content,
                                  headers={"content-type": self.reply.headers.get(
                                      "content-type", "application/json")})
        return httpx.MockTransport(handle)


@pytest.fixture()
def speech(monkeypatch):
    """The speech provider, faked."""
    monkeypatch.setenv("OPENAI_API_KEY", OPENAI_KEY)
    monkeypatch.delenv("NARRATION_USE_LEGACY_SESSIONS", raising=False)
    provider = FakeProvider()
    monkeypatch.setattr(narration, "_transport", provider.transport())
    return provider


@pytest.fixture()
def model(monkeypatch):
    """The model provider, faked, for all three model routes."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", ANTHROPIC_KEY)
    provider = FakeProvider()
    monkeypatch.setattr(narration, "_transport", provider.transport())
    monkeypatch.setattr(narration_common, "_transport", provider.transport())
    return provider


@pytest.fixture()
def client(narration_data):
    """A client acting as a coach of the seeded team."""
    from main import app

    act_as(NARRATION_COACH)
    yield TestClient(app)
    app.dependency_overrides.clear()


def mint(client):
    return client.post("/api/narration/token", json={})


def provider_error(status):
    """An error answer in the shape both providers use, with the marker in
    its message."""
    return httpx.Response(status, json={
        "error": {"type": "some_error", "message": f"the provider's own words: {MARKER}"}})


def said(text):
    """A model provider's 200 answer whose one text block is ``text``."""
    return httpx.Response(200, json={"content": [{"type": "text", "text": text}]})


# =============================================================================
# POST /api/narration/token
# =============================================================================

class TestTheTokenRoute:
    def assert_fixed_refusal(self, resp):
        assert resp.status_code == 502
        assert resp.json() == {"detail": SPEECH_FAILED}
        assert MARKER not in resp.text
        assert OPENAI_KEY not in resp.text

    @pytest.mark.parametrize("status", [400, 401, 403, 404, 429, 500, 503])
    def test_whatever_status_the_provider_gives_is_a_502_with_the_fixed_sentence(
            self, client, speech, status):
        """The provider's status is not passed on either: the app would read
        a 401 as its own sign-in having run out, and a 429 as a limit of
        this server's."""
        speech.reply = provider_error(status)
        self.assert_fixed_refusal(mint(client))
        # A 400 is asked once more, without the token's lifetime
        # (test_narration_token.py); nothing else is.
        assert len(speech.requests) == (2 if status == 400 else 1)

    @pytest.mark.parametrize("error", [
        httpx.ConnectError(f"cannot connect: {MARKER}"),
        httpx.ReadTimeout(f"timed out: {MARKER}"),
        httpx.RemoteProtocolError(f"hung up: {MARKER}"),
    ], ids=lambda e: type(e).__name__)
    def test_a_provider_that_cannot_be_reached(self, client, speech, error):
        speech.reply = error
        self.assert_fixed_refusal(mint(client))

    @pytest.mark.parametrize("reply", [
        httpx.Response(200, text=f"<html>{MARKER}</html>"),
        httpx.Response(200, json=[MARKER]),
        httpx.Response(200, json=MARKER),
        httpx.Response(200, json={"session": {"note": MARKER}}),
        httpx.Response(200, json={"value": "", "note": MARKER}),
        httpx.Response(200, json={"value": {"nested": MARKER}}),
        httpx.Response(200, json={"client_secret": MARKER}),
        httpx.Response(200, json={"client_secret": {"note": MARKER}}),
    ], ids=["not-json", "a-list", "a-string", "no-secret", "empty-secret",
            "secret-not-text", "nested-not-an-object", "nested-without-secret"])
    def test_a_200_that_holds_no_secret(self, client, speech, reply):
        speech.reply = reply
        self.assert_fixed_refusal(mint(client))

    def test_the_conversational_session_answers_the_same(self, client, speech, monkeypatch):
        monkeypatch.setenv("NARRATION_USE_LEGACY_SESSIONS", "1")
        speech.reply = provider_error(401)
        self.assert_fixed_refusal(mint(client))
        speech.reply = httpx.ConnectError(f"cannot connect: {MARKER}")
        self.assert_fixed_refusal(mint(client))
        speech.reply = httpx.Response(200, json={"session": {"note": MARKER}})
        self.assert_fixed_refusal(mint(client))

    def test_only_the_secret_and_its_expiry_are_passed_on(self, client, speech):
        speech.reply = httpx.Response(200, json={
            "value": SECRET, "expires_at": 1_700_000_030,
            "session": {"id": MARKER, "type": "transcription"}, "more": MARKER,
        })
        resp = mint(client)
        assert resp.status_code == 200
        assert resp.json() == {"token": SECRET, "expires_at": 1_700_000_030,
                               "mode": "transcription", "model": "gpt-4o-mini-transcribe"}

    def test_the_older_shape_of_the_answer_is_still_read(self, client, speech):
        speech.reply = httpx.Response(200, json={
            "client_secret": {"value": SECRET, "expires_at": 1_700_000_030}})
        resp = mint(client)
        assert resp.status_code == 200
        assert resp.json()["token"] == SECRET
        assert resp.json()["expires_at"] == 1_700_000_030

    @pytest.mark.parametrize("expires_at", [MARKER, {"at": MARKER}, True, 1.5, None])
    def test_an_expiry_that_is_not_a_whole_number_is_left_out(self, client, speech, expires_at):
        speech.reply = httpx.Response(200, json={"value": SECRET, "expires_at": expires_at})
        resp = mint(client)
        assert resp.status_code == 200
        assert resp.json()["token"] == SECRET
        assert resp.json()["expires_at"] is None
        assert MARKER not in resp.text


class TestTheTokenRouteLog:
    def test_a_refusal_by_the_provider_is_in_the_log_for_the_operator(self, client, speech,
                                                                      caplog):
        """The fixed sentence tells a coach nothing about the cause. The log
        has to: the provider's status and what it said."""
        speech.reply = provider_error(401)
        with caplog.at_level("WARNING", logger="narration"):
            mint(client)
        assert "401" in caplog.text
        assert MARKER in caplog.text

    def test_a_provider_that_cannot_be_reached_is_in_the_log(self, client, speech, caplog):
        speech.reply = httpx.ConnectError(f"cannot connect: {MARKER}")
        with caplog.at_level("WARNING", logger="narration"):
            mint(client)
        assert "could not be reached" in caplog.text
        assert MARKER in caplog.text

    def test_the_body_of_a_200_answer_is_never_logged(self, client, speech, caplog):
        """An answer of a shape the server does not know may still hold a
        live secret somewhere. The log names its fields and leaves out
        their values."""
        speech.reply = httpx.Response(200, json={
            "secret_under_a_new_name": SECRET, "session": {"client_secret": SECRET}})
        with caplog.at_level("DEBUG"):
            resp = mint(client)
        assert resp.status_code == 502
        assert SECRET not in caplog.text
        assert "secret_under_a_new_name" in caplog.text

    def test_an_unreadable_200_answer_is_not_logged_either(self, client, speech, caplog):
        speech.reply = httpx.Response(200, text=f"value={SECRET}")
        with caplog.at_level("DEBUG"):
            resp = mint(client)
        assert resp.status_code == 502
        assert SECRET not in caplog.text

    def test_a_minted_secret_and_the_servers_key_are_never_logged(self, client, speech, caplog):
        speech.reply = httpx.Response(200, json={"value": SECRET, "expires_at": 1_700_000_030})
        with caplog.at_level("DEBUG"):
            assert mint(client).status_code == 200
        assert SECRET not in caplog.text
        assert OPENAI_KEY not in caplog.text


# =============================================================================
# POST /api/narration/finalize, /lineup, /squads
# =============================================================================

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
            {"id": "prov-1", "type": "throw", "summary": "Alice to Bob"},
            {"id": "prov-2", "type": "score", "summary": "Bob scores"},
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


# For each model route: its path, an ordinary request, what the response
# looks like when nothing was applied, and a reply of the model's that the
# route accepts.
ROUTES = {
    "finalize": SimpleNamespace(
        path="/api/narration/finalize", body=finalize_body,
        nothing_applied=lambda data: data["operations"] == [
            {"op": "CONFIRM", "provisional_id": "prov-1"},
            {"op": "CONFIRM", "provisional_id": "prov-2"},
        ],
        good_reply=json.dumps({"operations": []}),
    ),
    "lineup": SimpleNamespace(
        path="/api/narration/lineup", body=lineup_body,
        nothing_applied=lambda data: data["players"] == [] and data["unmatched"] == [],
        good_reply=json.dumps({"in": ["Alice"], "out": []}),
    ),
    "squads": SimpleNamespace(
        path="/api/narration/squads", body=squads_body,
        nothing_applied=lambda data: data["squads"] == {"X": ["Morgan Vale"], "Y": ["Bob"]},
        good_reply=json.dumps({"assign": [{"name": "Alice", "squad": "X"}]}),
    ),
}

# Everything a model provider can do wrong, each with the marker in it.
FAILURES = {
    "overloaded": provider_error(529),
    "key-refused": provider_error(401),
    "server-error": provider_error(500),
    "cannot-connect": httpx.ConnectError(f"cannot connect: {MARKER}"),
    "timed-out": httpx.ReadTimeout(f"timed out: {MARKER}"),
    "not-json": httpx.Response(200, text=f"<html>{MARKER}</html>"),
    "prose-instead-of-json": said(f"I would rather not. {MARKER}"),
    "json-of-another-shape": said(json.dumps({"answer": MARKER})),
    "wrong-types": said(json.dumps(
        {"operations": MARKER, "in": MARKER, "assign": MARKER, "out": MARKER})),
}


def send(client, data, route):
    return client.post(ROUTES[route].path, json=ROUTES[route].body(data))


class TestTheModelRoutes:
    @pytest.mark.parametrize("failure", FAILURES)
    @pytest.mark.parametrize("route", ROUTES)
    def test_whatever_fails_the_caller_gets_the_fixed_sentence(self, client, narration_data,
                                                               model, route, failure):
        model.reply = FAILURES[failure]
        resp = send(client, narration_data, route)
        assert resp.status_code == 200
        data = resp.json()
        assert data["error"] == MODEL_FAILED
        assert MARKER not in resp.text
        assert ANTHROPIC_KEY not in resp.text
        # The contract the app relies on: with an error, nothing to apply.
        assert ROUTES[route].nothing_applied(data)
        assert len(model.requests) == 1

    @pytest.mark.parametrize("route", ROUTES)
    def test_a_good_reply_through_the_same_fake_is_answered(self, client, narration_data,
                                                            model, route):
        """So that the failures above are failures of the provider and not
        of the fake."""
        model.reply = said(ROUTES[route].good_reply)
        resp = send(client, narration_data, route)
        assert resp.status_code == 200
        assert not resp.json().get("error")
        (request,) = model.requests
        assert str(request.url) == "https://api.anthropic.com/v1/messages"
        assert request.headers["x-api-key"] == ANTHROPIC_KEY

    @pytest.mark.parametrize("route", ROUTES)
    def test_the_model_asked_when_no_setting_names_one(self, client, narration_data, model,
                                                       monkeypatch, route):
        for setting in ("NARRATION_SLOW_MODEL", "NARRATION_LINEUP_MODEL"):
            monkeypatch.delenv(setting, raising=False)
        model.reply = said(ROUTES[route].good_reply)
        send(client, narration_data, route)
        (request,) = model.requests
        assert json.loads(request.content)["model"] == "claude-haiku-4-5"

    @pytest.mark.parametrize("unmatched", [None, "Zork", 7, True, {"name": "Zork"}, [None], [[], {}]],
                             ids=json.dumps)
    @pytest.mark.parametrize("route", ["lineup", "squads"])
    def test_an_unmatched_that_is_not_a_list_of_names_holds_none(self, client, narration_data,
                                                                 model, route, unmatched):
        """A model with nothing to report may write null. The rest of its
        reply is applied."""
        model.reply = said(json.dumps(
            dict(json.loads(ROUTES[route].good_reply), unmatched=unmatched)))
        resp = send(client, narration_data, route)
        assert resp.status_code == 200
        data = resp.json()
        assert not data["error"]
        assert data["unmatched"] == []
        assert "Alice" in (data["players"] if route == "lineup" else data["squads"]["X"])

    @pytest.mark.parametrize("route", ["lineup", "squads"])
    def test_the_names_in_an_unmatched_list_are_reported(self, client, narration_data, model,
                                                         route):
        """A jersey number may come as a number."""
        model.reply = said(json.dumps(
            dict(json.loads(ROUTES[route].good_reply), unmatched=["Zork", None, 42])))
        data = send(client, narration_data, route).json()
        assert not data["error"]
        assert data["unmatched"] == ["Zork", "42"]

    @pytest.mark.parametrize("route", ROUTES)
    def test_what_the_provider_said_is_in_the_log_for_the_operator(self, client, narration_data,
                                                                   model, route, caplog):
        model.reply = provider_error(529)
        with caplog.at_level("ERROR"):
            send(client, narration_data, route)
        assert "529" in caplog.text
        assert MARKER in caplog.text
        assert ANTHROPIC_KEY not in caplog.text

    def test_the_sentences_are_fixed_text(self):
        """Nothing is filled into them, and the app takes each for a sentence
        it can show: 300 characters at most, on one line, with none of the
        brackets of JSON or markup (narration/refusalWords.js)."""
        for sentence in (MODEL_FAILED, SPEECH_FAILED, narration_limits.PROMPT_TOO_LARGE,
                         narration_limits.TOO_FAST, narration_limits.DAY_REACHED,
                         narration_limits.CLOSED_FOR_THE_DAY, narration_limits.TURNED_OFF):
            assert not set("%{}<>") & set(sentence)
            assert sentence.isprintable() and len(sentence) <= 300
            assert sentence == sentence.strip() and sentence.endswith(".")
