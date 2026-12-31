"""
Tests for POST /api/narration/token: what is asked of the speech provider,
and how often (narration.py, narration_limits.py; the numbers are settings
in config.py).

Pinned here:

  - the minted token's lifetime: the request to the provider carries
    ``expires_after`` beside ``session``, with the configured seconds, and
    no such field when the setting is 0;
  - a provider that refuses the field: the same request goes out once more
    without it, and if that is taken the field is left out from then on;
  - the budget for speech tokens: per user and minute, per user and day,
    and a ceiling for all users that fails closed;
  - that the route also refuses when the caller could not make the model
    call a recording ends in;
  - what is counted and what is not.

No test here reaches a provider. The provider is a fake transport (the
``speech`` fixture) that keeps what it was sent and answers as told; the
suite's own fixture refuses any request that does not go through one.

Run with: cd breakside_server && python -m pytest test_narration_token.py -v
"""
import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

import config
import narration
import narration_limits
import narration_lineup
from narration import SPEECH_FAILED
from narration_limits import (
    CLOSED_FOR_THE_DAY, DAY, DAY_REACHED, MINUTE, TOO_FAST, TURNED_OFF, model_calls,
    speech_tokens,
)

from conftest import (
    NARRATION_COACH,
    NARRATION_OTHER_COACH,
    NARRATION_OUTSIDER,
    NARRATION_VIEWER,
    act_as,
)

# 09:00 UTC on some day: a UTC midnight plus nine hours.
MIDNIGHT = 20_000 * DAY
NINE = MIDNIGHT + 9 * 3600

OPENAI_KEY = "test-openai-key"
SECRET = "ek_test_secret"


@pytest.fixture()
def clock(monkeypatch):
    """The time the budgets see; nothing moves it but the test."""
    clock = SimpleNamespace(t=float(NINE))
    monkeypatch.setattr(narration_limits, "_now", lambda: clock.t)
    return clock


@pytest.fixture()
def allow(monkeypatch):
    """Set the speech-token limits: ``allow(minute=2, day=5, everyone=9)``.
    What is not named is set far out of the way."""
    def set_limits(minute=10 ** 6, day=10 ** 6, everyone=10 ** 6):
        monkeypatch.setattr(config, "NARRATION_SPEECH_TOKENS_PER_USER_PER_MINUTE", minute)
        monkeypatch.setattr(config, "NARRATION_SPEECH_TOKENS_PER_USER_PER_DAY", day)
        monkeypatch.setattr(config, "NARRATION_SPEECH_TOKENS_PER_DAY", everyone)
    set_limits()
    return set_limits


@pytest.fixture()
def allow_model_calls(monkeypatch):
    """Set the model-call limits the token route looks at before it mints."""
    def set_limits(minute=10 ** 6, day=10 ** 6, everyone=10 ** 6):
        monkeypatch.setattr(config, "NARRATION_MODEL_CALLS_PER_USER_PER_MINUTE", minute)
        monkeypatch.setattr(config, "NARRATION_MODEL_CALLS_PER_USER_PER_DAY", day)
        monkeypatch.setattr(config, "NARRATION_MODEL_CALLS_PER_DAY", everyone)
    set_limits()
    return set_limits


@pytest.fixture()
def speech(monkeypatch):
    """The speech provider, faked at the transport: ``speech.requests`` is
    every request the server sent it (url, headers, json), and
    ``speech.answer`` is what it replies (status, json), or a function that
    gives the reply (or an exception to raise) for a request's json."""
    monkeypatch.setenv("OPENAI_API_KEY", OPENAI_KEY)
    monkeypatch.delenv("NARRATION_USE_LEGACY_SESSIONS", raising=False)
    provider = SimpleNamespace(
        requests=[],
        answer=(200, {"value": SECRET, "expires_at": 1_700_000_030,
                      "session": {"type": "transcription"}}),
    )

    def handle(request: httpx.Request) -> httpx.Response:
        provider.requests.append(SimpleNamespace(
            url=str(request.url), headers=request.headers,
            json=json.loads(request.content)))
        answer = provider.answer
        if callable(answer):
            answer = answer(provider.requests[-1].json)
        if isinstance(answer, Exception):
            raise answer
        status, body = answer
        return httpx.Response(status, json=body)

    monkeypatch.setattr(narration, "_transport", httpx.MockTransport(handle))
    return provider


@pytest.fixture()
def client(narration_data):
    """A client acting as a coach of the seeded team."""
    from main import app

    act_as(NARRATION_COACH)
    yield TestClient(app)
    app.dependency_overrides.clear()


def mint(client, **body):
    return client.post("/api/narration/token", json=body)


# =============================================================================
# What is asked of the provider
# =============================================================================

class TestTheMintedToken:
    def test_it_can_open_a_session_for_thirty_seconds(self, client, speech):
        resp = mint(client)
        assert resp.status_code == 200
        (sent,) = speech.requests
        assert sent.url == "https://api.openai.com/v1/realtime/client_secrets"
        assert sent.headers["authorization"] == f"Bearer {OPENAI_KEY}"
        assert sent.json == {
            "expires_after": {"anchor": "created_at", "seconds": 30},
            "session": {
                "type": "transcription",
                "audio": {"input": {"transcription": {"model": "gpt-live-transcribe"}}},
            },
        }

    def test_the_default_is_inside_what_the_provider_takes(self):
        assert config.NARRATION_SPEECH_TOKEN_SECONDS == 30
        assert narration_limits.speech_token_lifetime() == {
            "anchor": "created_at", "seconds": 30}

    def test_the_lifetime_is_the_setting(self, client, speech, monkeypatch):
        monkeypatch.setattr(config, "NARRATION_SPEECH_TOKEN_SECONDS", 45)
        assert mint(client).status_code == 200
        assert speech.requests[0].json["expires_after"] == {
            "anchor": "created_at", "seconds": 45}

    @pytest.mark.parametrize("model", [
        "gpt-live-transcribe", "gpt-transcribe",
        # Copies of the app in the field ask for these two until OpenAI
        # shuts them down (2027-02-26).
        "gpt-4o-transcribe", "gpt-4o-mini-transcribe",
    ])
    def test_every_model_the_app_can_ask_for_gets_the_same_body(self, client, speech, model):
        resp = mint(client, transcription_model=model)
        assert resp.status_code == 200
        assert resp.json()["model"] == model
        (sent,) = speech.requests
        assert sent.json == {
            "expires_after": {"anchor": "created_at", "seconds": 30},
            "session": {
                "type": "transcription",
                # No turn_detection: gpt-live-transcribe must not be sent any.
                "audio": {"input": {"transcription": {"model": model}}},
            },
        }

    @pytest.mark.parametrize("model", [
        "gpt-4o-transcribe-diarize", "gpt-realtime-whisper", "whisper-1",
        "gpt-live-transcribe-2", "GPT-Live-Transcribe", "gpt-realtime", "", None,
    ])
    def test_a_model_that_is_not_on_the_list_is_refused_unasked(self, client, speech, model):
        assert mint(client, transcription_model=model).status_code == 422
        assert speech.requests == []

    def test_the_conversational_session_gets_the_same_lifetime(self, client, speech, monkeypatch):
        """The session kind an operator can switch back to by environment
        flag is minted the same way."""
        monkeypatch.setenv("NARRATION_USE_LEGACY_SESSIONS", "1")
        assert mint(client).status_code == 200
        assert speech.requests[0].json == {
            "expires_after": {"anchor": "created_at", "seconds": 30},
            "session": {"type": "realtime", "model": "gpt-realtime",
                        "output_modalities": ["text"]},
        }

    def test_the_app_gets_the_token_and_when_it_runs_out(self, client, speech):
        resp = mint(client)
        assert resp.json() == {
            "token": SECRET, "expires_at": 1_700_000_030,
            "mode": "transcription", "model": "gpt-live-transcribe",
        }
        assert OPENAI_KEY not in resp.text

    @pytest.mark.parametrize("seconds", ["9", "1", "-1", "7201", "soon"])
    def test_a_lifetime_the_provider_would_not_take_refuses_the_start(self, tmp_path, seconds):
        env = dict(os.environ, NARRATION_SPEECH_TOKEN_SECONDS=seconds,
                   BREAKSIDE_DATA_DIR=str(tmp_path))
        done = subprocess.run([sys.executable, "-B", "-c", "import config"], env=env,
                              cwd=Path(__file__).parent, capture_output=True, text=True)
        assert done.returncode != 0
        assert "NARRATION_SPEECH_TOKEN_SECONDS must be 0 or a whole number from 10 to 7200" \
            in done.stderr

    @pytest.mark.parametrize("given,seconds", [("0", 0), ("10", 10), ("7200", 7200), (" ", 30)])
    def test_the_environment_sets_it(self, tmp_path, given, seconds):
        env = dict(os.environ, NARRATION_SPEECH_TOKEN_SECONDS=given,
                   BREAKSIDE_DATA_DIR=str(tmp_path))
        done = subprocess.run(
            [sys.executable, "-B", "-c",
             "import config; print(config.NARRATION_SPEECH_TOKEN_SECONDS)"], env=env,
            cwd=Path(__file__).parent, capture_output=True, text=True)
        assert done.returncode == 0, done.stderr
        assert done.stdout.strip() == str(seconds)

    @pytest.mark.parametrize("legacy", ["", "1"])
    def test_zero_sends_no_lifetime(self, client, speech, monkeypatch, legacy):
        monkeypatch.setenv("NARRATION_USE_LEGACY_SESSIONS", legacy)
        monkeypatch.setattr(config, "NARRATION_SPEECH_TOKEN_SECONDS", 0)
        assert mint(client).status_code == 200
        (sent,) = speech.requests
        assert list(sent.json) == ["session"]


# What the provider says when it will not have the field, and an answer of
# its own for the second try. The words must not reach a caller.
WORDS = "Unknown parameter: 'expires_after'."
MINTED = (200, {"value": SECRET, "expires_at": 1_700_000_600})


def no_lifetimes(then=MINTED):
    """A provider that answers 400 to a request with ``expires_after``, and
    ``then`` to one without."""
    def answer(sent):
        if "expires_after" in sent:
            return 400, {"error": {"message": WORDS}}
        return then
    return answer


class TestAProviderThatRefusesTheLifetime:
    """The lifetime is a precaution, and narration must not stop over it."""

    def warnings(self, caplog):
        return [r.getMessage() for r in caplog.records
                if r.name == "narration" and r.levelname == "WARNING"]

    @pytest.mark.parametrize("legacy", ["", "1"])
    def test_the_same_request_is_sent_once_more_without_it(self, client, speech, monkeypatch,
                                                           legacy):
        monkeypatch.setenv("NARRATION_USE_LEGACY_SESSIONS", legacy)
        speech.answer = no_lifetimes()
        resp = mint(client)
        assert resp.status_code == 200
        assert resp.json()["token"] == SECRET
        assert resp.json()["expires_at"] == 1_700_000_600
        first, second = speech.requests
        assert first.json == {"expires_after": {"anchor": "created_at", "seconds": 30},
                              "session": second.json["session"]}
        assert list(second.json) == ["session"]
        assert second.url == first.url
        assert second.headers["authorization"] == f"Bearer {OPENAI_KEY}"

    def test_later_mints_leave_it_out_and_the_log_says_so_once(self, client, speech, caplog):
        speech.answer = no_lifetimes()
        with caplog.at_level("DEBUG"):
            for _ in range(3):
                assert mint(client).status_code == 200
        assert ["expires_after" in r.json for r in speech.requests] == [True, False, False, False]
        assert self.warnings(caplog) == [
            "Speech token: the provider refused expires_after (NARRATION_SPEECH_TOKEN_SECONDS is "
            "30) and minted a token without it. Until the next restart no token has a lifetime of "
            "ours; set NARRATION_SPEECH_TOKEN_SECONDS=0 to stop sending one. The provider "
            "answered 400: " + json.dumps({"error": {"message": WORDS}}, separators=(",", ":"))]
        assert SECRET not in caplog.text
        assert OPENAI_KEY not in caplog.text

    def test_two_at_once_are_both_served_and_the_log_says_it_once(self, client, speech, caplog):
        speech.answer = no_lifetimes()

        async def main():
            transport = httpx.ASGITransport(app=client.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
                return await asyncio.gather(
                    *[c.post("/api/narration/token", json={}) for _ in range(4)])

        with caplog.at_level("DEBUG"):
            assert [r.status_code for r in asyncio.run(main())] == [200] * 4
        assert len(self.warnings(caplog)) == 1

    def test_such_a_mint_is_counted_once(self, client, speech, clock, allow):
        allow(minute=2)
        speech.answer = no_lifetimes()
        assert mint(client).status_code == 200
        assert mint(client).status_code == 200
        assert mint(client).status_code == 429
        assert len(speech.requests) == 3

    @pytest.mark.parametrize("second", [
        (400, {"error": {"message": "second-words"}}),
        (401, {"error": {"message": "second-words"}}),
        (500, {"error": {"message": "second-words"}}),
        (200, {"session": {"type": "transcription"}}),
        httpx.ConnectError("second-words"),
    ], ids=["400", "401", "500", "200-without-a-secret", "cannot-connect"])
    def test_when_that_fails_too_nothing_is_remembered(self, client, speech, caplog, second):
        """The lifetime was not what was wrong, or not all of it: the answer
        is the one every failure gets, and the next mint asks for a lifetime
        again."""
        speech.answer = no_lifetimes(then=second)
        with caplog.at_level("WARNING"):
            resp = mint(client)
        assert resp.status_code == 502
        assert resp.json() == {"detail": SPEECH_FAILED}
        assert len(speech.requests) == 2
        # Both answers are in the log for the operator.
        assert WORDS in caplog.text
        assert "minted a token without it" not in caplog.text
        if second != (200, {"session": {"type": "transcription"}}):
            assert "second-words" in caplog.text

        speech.answer = MINTED
        assert mint(client).status_code == 200
        assert "expires_after" in speech.requests[-1].json

    def test_a_mint_that_failed_twice_is_counted_once(self, client, speech, clock, allow):
        allow(minute=2)
        speech.answer = no_lifetimes(then=(400, {}))
        assert mint(client).status_code == 502
        assert mint(client).status_code == 502
        assert mint(client).status_code == 429
        assert len(speech.requests) == 4

    @pytest.mark.parametrize("status", [401, 403, 404, 422, 429, 500, 503])
    def test_no_other_answer_is_asked_again(self, client, speech, status):
        speech.answer = (status, {"error": {"message": WORDS}})
        assert mint(client).status_code == 502
        assert len(speech.requests) == 1

    def test_a_request_without_a_lifetime_is_not_asked_again(self, client, speech, monkeypatch):
        monkeypatch.setattr(config, "NARRATION_SPEECH_TOKEN_SECONDS", 0)
        speech.answer = (400, {"error": {"message": "some other parameter"}})
        assert mint(client).status_code == 502
        assert len(speech.requests) == 1

    def test_a_restart_asks_again(self, client, speech):
        speech.answer = no_lifetimes()
        assert mint(client).status_code == 200
        assert narration_limits.speech_token_lifetime() is None
        narration_limits.reset()
        assert mint(client).status_code == 200
        assert ["expires_after" in r.json for r in speech.requests] == [True, False, True, False]


class TestNoTestReachesAProvider:
    def test_a_mint_without_a_fake_provider_is_stopped(self, client, monkeypatch):
        """The suite's own net (conftest.no_narration_provider_network): a
        test that forgets to fake the provider fails, it does not spend a
        real key. It holds in a run that asks for the live evaluations too:
        only the tests marked live_llm are let through."""
        # Not left to the net alone: without it this test would be the one
        # that sends something.
        assert narration._transport is not None
        monkeypatch.setenv("OPENAI_API_KEY", OPENAI_KEY)
        with pytest.raises(RuntimeError, match="do not contact a narration provider"):
            mint(client)


# =============================================================================
# How often
# =============================================================================

class TestTheMintBudget:
    def test_past_the_minute_is_429_and_nothing_is_minted(self, client, speech, clock, allow):
        allow(minute=2)
        clock.t = NINE + 20
        assert mint(client).status_code == 200
        assert mint(client).status_code == 200
        resp = mint(client)
        assert resp.status_code == 429
        assert resp.json() == {"detail": TOO_FAST}
        assert resp.headers["retry-after"] == "40"
        assert len(speech.requests) == 2
        clock.t = NINE + MINUTE
        assert mint(client).status_code == 200

    def test_past_the_day_is_429_and_nothing_is_minted(self, client, speech, clock, allow):
        allow(day=2)
        assert mint(client).status_code == 200
        clock.t += MINUTE
        assert mint(client).status_code == 200
        clock.t += MINUTE
        resp = mint(client)
        assert resp.status_code == 429
        assert resp.json() == {"detail": DAY_REACHED}
        assert len(speech.requests) == 2
        clock.t = MIDNIGHT + DAY
        assert mint(client).status_code == 200

    def test_each_user_has_their_own(self, client, speech, clock, allow):
        allow(minute=1)
        assert mint(client).status_code == 200
        assert mint(client).status_code == 429
        act_as(NARRATION_OTHER_COACH)
        assert mint(client).status_code == 200

    def test_the_ceiling_for_all_users_fails_closed(self, client, speech, clock, allow):
        allow(everyone=2)
        assert mint(client).status_code == 200
        assert mint(client).status_code == 200
        # A coach who has minted nothing today is refused all the same.
        act_as(NARRATION_OTHER_COACH)
        resp = mint(client)
        assert resp.status_code == 429
        assert resp.json() == {"detail": CLOSED_FOR_THE_DAY}
        assert resp.headers["retry-after"] == str(15 * 3600)
        assert len(speech.requests) == 2
        clock.t = MIDNIGHT + DAY
        assert mint(client).status_code == 200

    def test_a_ceiling_of_zero_mints_nothing_at_all(self, client, speech, clock, allow):
        allow(everyone=0)
        resp = mint(client)
        assert resp.status_code == 429
        assert resp.json() == {"detail": TURNED_OFF}
        assert "retry-after" not in resp.headers
        assert speech.requests == []

    def test_tokens_and_model_calls_are_counted_apart(self, client, speech, clock, allow,
                                                      allow_model_calls, narration_data,
                                                      monkeypatch):
        """Minting uses none of the model-call budget, and a model call none
        of the tokens'."""
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")

        async def answer(api_key, prompt):
            return {"in": [], "out": [], "unmatched": [], "note": ""}
        monkeypatch.setattr(narration_lineup, "_call_claude_lineup", answer)

        def lineup():
            return client.post("/api/narration/lineup", json={
                "game_id": narration_data["game_id"], "transcript": "Alice goes in",
                "roster": [{"name": "Alice", "nickname": None, "number": "7"}],
            })

        allow(minute=2)
        allow_model_calls(minute=2)
        # Both tokens of the minute are taken; both model calls are still there.
        assert mint(client).status_code == 200
        assert mint(client).status_code == 200
        assert lineup().status_code == 200
        assert lineup().status_code == 200
        assert lineup().status_code == 429
        # The next minute the other way round: a model call first, and both
        # tokens are still there.
        clock.t += MINUTE
        assert lineup().status_code == 200
        assert mint(client).status_code == 200
        assert mint(client).status_code == 200
        assert mint(client).status_code == 429
        assert len(speech.requests) == 4


class TestNoTokenWithoutAModelCallToFollow:
    """A recording ends in a model call. When the caller could not make one
    now, the token route says so before the microphone opens."""

    def test_narration_closed_for_the_day_mints_nothing(self, client, speech, clock, allow,
                                                        allow_model_calls):
        allow_model_calls(everyone=1)
        assert model_calls.take(NARRATION_OTHER_COACH["id"]) is None
        resp = mint(client)
        assert resp.status_code == 429
        assert resp.json() == {"detail": CLOSED_FOR_THE_DAY}
        assert resp.headers["retry-after"] == str(15 * 3600)
        assert speech.requests == []

    def test_a_model_side_that_is_turned_off_mints_nothing(self, client, speech, clock, allow,
                                                           allow_model_calls):
        allow_model_calls(everyone=0)
        resp = mint(client)
        assert resp.status_code == 429
        assert resp.json() == {"detail": TURNED_OFF}
        assert "retry-after" not in resp.headers
        assert speech.requests == []

    def test_the_callers_own_day_of_model_calls_mints_nothing(self, client, speech, clock,
                                                              allow, allow_model_calls):
        allow_model_calls(day=1)
        assert model_calls.take(NARRATION_COACH["id"]) is None
        resp = mint(client)
        assert resp.status_code == 429
        assert resp.json() == {"detail": DAY_REACHED}
        assert speech.requests == []
        # Somebody else's day is their own.
        act_as(NARRATION_OTHER_COACH)
        assert mint(client).status_code == 200

    def test_such_a_refusal_counts_no_token(self, client, speech, clock, allow,
                                            allow_model_calls):
        allow(minute=1)
        allow_model_calls(everyone=0)
        assert mint(client).status_code == 429
        allow_model_calls()
        assert mint(client).status_code == 200

    def test_asking_uses_none_of_the_model_calls(self, client, speech, clock, allow,
                                                 allow_model_calls):
        allow_model_calls(minute=1)
        for _ in range(5):
            assert mint(client).status_code == 200
        assert model_calls.take(NARRATION_COACH["id"]) is None


class TestWhatTheMintCounts:
    """One token a minute is allowed in each of these. Whatever was done
    first, the ordinary request that follows goes through only if the first
    was not counted."""

    def test_a_caller_who_records_for_no_team_is_not_counted(self, client, speech, clock, allow):
        allow(minute=1, everyone=1)
        for user in (NARRATION_OUTSIDER, NARRATION_VIEWER):
            act_as(user)
            assert mint(client).status_code == 403
        act_as(NARRATION_COACH)
        assert mint(client).status_code == 200
        assert len(speech.requests) == 1

    def test_a_caller_the_route_does_not_admit_learns_nothing_of_the_budget(
            self, client, speech, clock, allow):
        allow(everyone=0)
        act_as(NARRATION_OUTSIDER)
        assert mint(client).status_code == 403

    def test_a_request_it_cannot_read_is_not_counted(self, client, speech, clock, allow):
        allow(minute=1)
        assert mint(client, mode="conversation").status_code == 422
        assert mint(client, transcription_model="some-other-model").status_code == 422
        assert mint(client).status_code == 200

    def test_a_server_without_a_key_counts_nothing(self, client, speech, clock, allow,
                                                   monkeypatch):
        allow(minute=1)
        monkeypatch.delenv("OPENAI_API_KEY")
        assert mint(client).status_code == 503
        monkeypatch.setenv("OPENAI_API_KEY", OPENAI_KEY)
        assert mint(client).status_code == 200

    def test_a_mint_the_provider_refused_is_counted(self, client, speech, clock, allow):
        """It was sent, and giving it back would let a failing request be
        repeated without end."""
        allow(minute=1)
        speech.answer = (500, {"error": {"message": "the provider is having a bad day"}})
        assert mint(client).status_code >= 400
        speech.answer = (200, {"value": SECRET, "expires_at": 1_700_000_030})
        assert mint(client).status_code == 429
        assert len(speech.requests) == 1


class TestTheDefaults:
    """The defaults against the day they were sized for: every line (two
    recordings a point) and every point (four more) narrated, a hundred
    points, by two coaches of one team; one token a recording, and one more
    a point for a recording that was stopped at once."""

    POINTS = 100
    TOKENS_PER_POINT = 7
    COACHES = ("alice", "bob")

    def test_a_full_tournament_day_of_two_coaches_is_never_refused(self, clock):
        for point in range(self.POINTS):
            for recording in range(self.TOKENS_PER_POINT):
                clock.t = NINE + point * 5 * MINUTE + recording * 8
                for coach in self.COACHES:
                    assert speech_tokens.take(coach) is None

    def test_that_day_leaves_a_quarter_to_spare(self):
        """For one account; and the team's day is less than half of what
        all users may do together."""
        coach_day = self.POINTS * self.TOKENS_PER_POINT
        team_day = coach_day * len(self.COACHES)
        assert coach_day * 5 <= config.NARRATION_SPEECH_TOKENS_PER_USER_PER_DAY * 4
        assert team_day * 2 <= config.NARRATION_SPEECH_TOKENS_PER_DAY
        assert 10 * 2 <= config.NARRATION_SPEECH_TOKENS_PER_USER_PER_MINUTE

    def test_it_takes_five_accounts_to_reach_the_ceiling(self):
        assert config.NARRATION_SPEECH_TOKENS_PER_USER_PER_DAY == 900
        assert config.NARRATION_SPEECH_TOKENS_PER_DAY == 4000
        assert 4 * 900 < 4000 <= 5 * 900

    def test_tokens_are_no_tighter_than_the_model_calls_they_lead_to(self):
        """A recording takes its token first. Were tokens the tighter
        limit, the model-call limits could never be reached."""
        assert (config.NARRATION_SPEECH_TOKENS_PER_USER_PER_MINUTE
                >= config.NARRATION_MODEL_CALLS_PER_USER_PER_MINUTE)
        assert (config.NARRATION_SPEECH_TOKENS_PER_USER_PER_DAY
                >= config.NARRATION_MODEL_CALLS_PER_USER_PER_DAY)
        assert config.NARRATION_SPEECH_TOKENS_PER_DAY >= config.NARRATION_MODEL_CALLS_PER_DAY
