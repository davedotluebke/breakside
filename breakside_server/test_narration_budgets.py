"""
Tests for narration's budgets: how many requests reach a provider
(narration_limits.py; the limits are settings in config.py).

Three counts, each pinned here on the budget itself and again at the routes:
per user and minute, per user and day, and the day's ceiling for all users
together, which fails closed. Around them: what is counted and what is not,
which reason a caller is given, and that the defaults leave a full
tournament day of two narrating coaches far inside.

No test here reaches a provider or waits for a clock. The model calls are
replaced by a recorder (``model``), and the time is whatever ``clock`` says.

Run with: cd breakside_server && python -m pytest test_narration_budgets.py -v
"""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import config
import narration
import narration_limits
import narration_lineup
import narration_squads
from narration_limits import (
    CLOSED_FOR_THE_DAY, DAY, DAY_REACHED, MINUTE, PROMPT_TOO_LARGE, TOO_FAST, TURNED_OFF,
    model_calls,
)

from conftest import (
    NARRATION_COACH,
    NARRATION_OUTSIDER,
    act_as,
)

# A second coach of the same team: the seeded data has only one.
SECOND_COACH = {"id": "narr-second-coach", "email": "narr-second@test", "role": "authenticated"}

# 09:00 UTC on some day: a UTC midnight plus nine hours.
MIDNIGHT = 20_000 * DAY
NINE = MIDNIGHT + 9 * 3600


@pytest.fixture()
def clock(monkeypatch):
    """The time the budgets see. ``clock.t`` is seconds since the epoch;
    nothing moves it but the test."""
    clock = SimpleNamespace(t=float(NINE))
    monkeypatch.setattr(narration_limits, "_now", lambda: clock.t)
    return clock


@pytest.fixture()
def allow(monkeypatch):
    """Set the model-call limits: ``allow(minute=2, day=5, everyone=9)``.
    What is not named is set far out of the way."""
    def set_limits(minute=10 ** 6, day=10 ** 6, everyone=10 ** 6):
        monkeypatch.setattr(config, "NARRATION_MODEL_CALLS_PER_USER_PER_MINUTE", minute)
        monkeypatch.setattr(config, "NARRATION_MODEL_CALLS_PER_USER_PER_DAY", day)
        monkeypatch.setattr(config, "NARRATION_MODEL_CALLS_PER_DAY", everyone)
    set_limits()
    return set_limits


def take(user_id="alice", times=1):
    """Take ``times`` model calls for a user; the refusals, in order."""
    return [model_calls.take(user_id) for _ in range(times)]


# =============================================================================
# The budget itself
# =============================================================================

class TestPerUserPerMinute:
    def test_the_limit_then_a_refusal(self, clock, allow):
        allow(minute=3)
        assert take(times=3) == [None, None, None]
        refusal = model_calls.take("alice")
        assert refusal.limit == "user-minute"
        assert refusal.detail == TOO_FAST

    def test_each_user_has_their_own(self, clock, allow):
        allow(minute=2)
        take("alice", times=2)
        assert model_calls.take("alice") is not None
        assert take("bob", times=2) == [None, None]

    def test_the_next_minute_starts_from_nothing(self, clock, allow):
        allow(minute=2)
        take(times=2)
        assert model_calls.take("alice") is not None
        clock.t += MINUTE
        assert take(times=2) == [None, None]

    def test_retry_after_is_the_rest_of_the_clock_minute(self, clock, allow):
        allow(minute=1)
        clock.t = NINE + 12.5
        take()
        assert model_calls.take("alice").retry_after == 48
        clock.t = NINE + 59.99
        assert model_calls.take("alice").retry_after == 1

    def test_a_minute_is_a_clock_minute(self, clock, allow):
        """The end of one window and the start of the next are counted
        apart, so a stretch across the boundary holds up to twice the limit.
        Stated here so nobody is surprised by it."""
        allow(minute=3)
        clock.t = NINE + 59
        assert take(times=3) == [None, None, None]
        clock.t = NINE + 60
        assert take(times=3) == [None, None, None]
        assert model_calls.take("alice") is not None


class TestPerUserPerDay:
    def test_the_limit_then_a_refusal(self, clock, allow):
        allow(minute=2, day=5)
        for _ in range(2):
            assert take(times=2) == [None, None]
            clock.t += MINUTE
        assert take() == [None]
        refusal = model_calls.take("alice")
        assert refusal.limit == "user-day"
        assert refusal.detail == DAY_REACHED

    def test_each_user_has_their_own(self, clock, allow):
        allow(day=2)
        take("alice", times=2)
        assert model_calls.take("alice").limit == "user-day"
        assert take("bob", times=2) == [None, None]

    def test_a_day_is_a_utc_day(self, clock, allow):
        allow(day=1)
        clock.t = MIDNIGHT + DAY - 1          # 23:59:59 UTC
        take()
        refusal = model_calls.take("alice")
        assert refusal.limit == "user-day"
        assert refusal.retry_after == 1
        clock.t = MIDNIGHT + DAY              # 00:00:00 UTC, the next day
        assert take() == [None]

    def test_retry_after_is_the_rest_of_the_day(self, clock, allow):
        allow(day=1)
        take()
        assert model_calls.take("alice").retry_after == 15 * 3600

    def test_the_daily_refusals_say_when_the_day_ends(self):
        """The day is a UTC day. For a coach it ends at some hour of the
        afternoon or the night, so the sentence names it."""
        for sentence in (DAY_REACHED, CLOSED_FOR_THE_DAY):
            assert "00:00 UTC" in sentence
            assert "today" not in sentence


class TestTheCeiling:
    def test_all_users_together_then_closed_for_everyone(self, clock, allow):
        allow(everyone=5)
        assert take("alice", times=2) == [None, None]
        assert take("bob", times=2) == [None, None]
        assert take("charlie") == [None]
        # Dana has asked for nothing yet today.
        refusal = model_calls.take("dana")
        assert refusal.limit == "all-day"
        assert refusal.detail == CLOSED_FOR_THE_DAY
        assert refusal.retry_after == 15 * 3600
        assert model_calls.take("alice").limit == "all-day"

    def test_it_stays_closed_until_the_next_utc_day(self, clock, allow):
        allow(everyone=1)
        take("alice")
        for later in (MINUTE, 3600, 14 * 3600):
            clock.t = NINE + later
            assert model_calls.take("bob").limit == "all-day"
        clock.t = MIDNIGHT + DAY
        assert take("bob") == [None]

    @pytest.mark.parametrize("limit", ["minute", "day", "everyone"])
    def test_a_limit_of_zero_turns_narration_off(self, clock, allow, limit):
        """Nothing was used up and no hour ends it, so the sentence promises
        none and there is no time to come back at."""
        allow(**{limit: 0})
        for user in ("alice", "bob"):
            refusal = model_calls.take(user)
            assert (refusal.limit, refusal.detail) == ("off", TURNED_OFF)
            assert refusal.retry_after is None
        assert "UTC" not in TURNED_OFF
        clock.t = MIDNIGHT + DAY
        assert model_calls.take("alice").limit == "off"

    def test_the_most_lasting_reason_is_the_one_given(self, clock, allow):
        """Closed for everyone outlasts this account's day, which outlasts
        its minute: the caller is told the one that decides when it works
        again."""
        allow(minute=1, day=1, everyone=1)
        take()
        assert model_calls.take("alice").limit == "all-day"
        allow(minute=1, day=1)
        assert model_calls.take("alice").limit == "user-day"
        allow(minute=1)
        assert model_calls.take("alice").limit == "user-minute"


class TestWhatIsCounted:
    def test_a_refused_request_is_not_counted(self, clock, allow):
        """Two a minute, three a day: the refused third of the first minute
        must not use up the day."""
        allow(minute=2, day=3)
        take(times=2)
        assert model_calls.take("alice").limit == "user-minute"
        assert model_calls.take("alice").limit == "user-minute"
        clock.t += MINUTE
        assert take() == [None]
        assert model_calls.take("alice").limit == "user-day"

    def test_a_refused_request_does_not_use_the_ceiling(self, clock, allow):
        allow(minute=1, everyone=2)
        take("alice")
        assert model_calls.take("alice").limit == "user-minute"
        assert take("bob") == [None]
        assert model_calls.take("charlie").limit == "all-day"

    def test_asking_counts_nothing(self, clock, allow):
        allow(minute=1)
        for _ in range(5):
            assert model_calls.refusal("alice") is None
        assert take() == [None]
        assert model_calls.refusal("alice").limit == "user-minute"

    def test_a_limit_is_read_on_every_request(self, clock, allow):
        allow(minute=1)
        take()
        assert model_calls.take("alice") is not None
        allow(minute=2)
        assert take() == [None]

    def test_reset_forgets_every_count(self, clock, allow):
        allow(minute=1, day=1, everyone=1)
        take()
        narration_limits.reset()
        assert take() == [None]

    def test_a_user_without_an_id_shares_one_count(self, clock, allow):
        """No route lets such a caller through; if one ever did, they would
        all draw on a single allowance and not on one each."""
        allow(minute=1)
        narration_limits.spend(model_calls, {"email": "nobody@test"})
        with pytest.raises(HTTPException) as refused:
            narration_limits.spend(model_calls, None)
        assert refused.value.status_code == 429
        assert refused.value.detail == TOO_FAST
        assert refused.value.headers == {"Retry-After": "60"}


class TestTheLog:
    def test_a_refusal_is_said_once_per_window(self, clock, allow, caplog):
        allow(minute=1)
        take()
        with caplog.at_level("INFO", logger="narration_limits"):
            for _ in range(20):
                model_calls.take("alice")
        assert len([r for r in caplog.records if "per-minute" in r.getMessage()]) == 1

    def test_the_ceiling_is_announced_before_and_when_it_closes(self, clock, allow, caplog):
        allow(everyone=10)
        with caplog.at_level("WARNING", logger="narration_limits"):
            for i in range(10):
                assert take(f"user-{i}") == [None]
            for i in range(5):
                model_calls.take(f"user-{i}")
        messages = [r.getMessage() for r in caplog.records]
        assert len([m for m in messages if "8 of the 10 allowed" in m]) == 1
        assert len([m for m in messages if "reached the daily limit for all users" in m]) == 1


    def test_a_limit_of_zero_is_said_once_a_day_with_its_setting(self, clock, allow, caplog):
        allow(everyone=0)
        with caplog.at_level("INFO", logger="narration_limits"):
            for i in range(5):
                model_calls.take(f"user-{i}")
        assert [r.getMessage() for r in caplog.records] == [
            "narration: model calls are turned off: NARRATION_MODEL_CALLS_PER_DAY is 0"]


class TestTheDefaults:
    """The defaults against the day they were sized for: every line (two
    recordings a point) and every point (four more) narrated, a hundred
    points, by two coaches of one team. One model call a recording."""

    POINTS = 100
    RECORDINGS_PER_POINT = 6
    COACHES = ("alice", "bob")

    def test_a_full_tournament_day_of_two_coaches_is_never_refused(self, clock):
        for point in range(self.POINTS):
            # A point every five minutes from 09:00, its recordings a few
            # seconds apart.
            for recording in range(self.RECORDINGS_PER_POINT):
                clock.t = NINE + point * 5 * MINUTE + recording * 8
                for coach in self.COACHES:
                    assert model_calls.take(coach) is None

    def test_that_day_leaves_a_third_to_spare(self):
        """For one account; and the team's day is less than half of what
        all users may do together."""
        coach_day = self.POINTS * self.RECORDINGS_PER_POINT
        team_day = coach_day * len(self.COACHES)
        assert coach_day * 4 <= config.NARRATION_MODEL_CALLS_PER_USER_PER_DAY * 3
        assert team_day * 2 <= config.NARRATION_MODEL_CALLS_PER_DAY

    def test_it_takes_four_accounts_to_reach_the_ceiling(self):
        assert config.NARRATION_MODEL_CALLS_PER_USER_PER_DAY == 800
        assert config.NARRATION_MODEL_CALLS_PER_DAY == 3000
        assert 3 * 800 < 3000 <= 4 * 800

    def test_the_busiest_minute_is_far_inside_the_limit(self, clock):
        """Some ten recordings is as many as a person starts and stops in a
        minute."""
        assert 10 * 2 <= config.NARRATION_MODEL_CALLS_PER_USER_PER_MINUTE
        for second in range(0, 60, 3):
            clock.t = NINE + second
            assert model_calls.take("alice") is None


# =============================================================================
# At the routes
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
        "provisional_events": [],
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


@pytest.fixture()
def client(narration_data):
    """A client acting as a coach of the seeded team, with a second coach of
    the same team to switch to (``act_as(SECOND_COACH)``)."""
    from main import app
    from storage import membership_storage

    membership_storage.create_membership(narration_data["team_id"], SECOND_COACH["id"], "coach")
    act_as(NARRATION_COACH)
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture()
def model(monkeypatch):
    """The three model calls, replaced by one recorder: ``model.prompts`` is
    every prompt a route handed over. ``model.fail = True`` makes the next
    calls fail the way a provider's error does."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    recorder = SimpleNamespace(prompts=[], fail=False)

    def record(prompt, reply):
        recorder.prompts.append(prompt)
        if recorder.fail:
            raise RuntimeError("the provider said no")
        return reply

    async def finalize(api_key, prompt):
        return record(prompt, [])

    async def lineup(api_key, prompt):
        return record(prompt, {"in": [], "out": [], "unmatched": [], "note": ""})

    async def squads(api_key, prompt):
        return record(prompt, {"phrases": [], "clear": False, "clear_said": "", "assign": [],
                               "groups": [], "rest": "", "rest_said": "", "out": [],
                               "unmatched": [], "note": ""})

    monkeypatch.setattr(narration, "_call_claude_finalize", finalize)
    monkeypatch.setattr(narration_lineup, "_call_claude_lineup", lineup)
    monkeypatch.setattr(narration_squads, "_call_claude_squads", squads)
    return recorder


def send(client, data, route, change=None):
    path, build = ROUTES[route]
    body = build(data)
    if change:
        change(body)
    return client.post(path, json=body)


class TestRoutesRefuse:
    @pytest.mark.parametrize("route", ROUTES)
    def test_past_the_minute_is_429_and_nothing_is_sent(self, client, narration_data, model,
                                                        clock, allow, route):
        allow(minute=2)
        clock.t = NINE + 20
        assert send(client, narration_data, route).status_code == 200
        assert send(client, narration_data, route).status_code == 200
        resp = send(client, narration_data, route)
        assert resp.status_code == 429
        assert resp.json() == {"detail": TOO_FAST}
        assert resp.headers["retry-after"] == "40"
        assert len(model.prompts) == 2

    @pytest.mark.parametrize("route", ROUTES)
    def test_past_the_day_is_429_and_nothing_is_sent(self, client, narration_data, model,
                                                     clock, allow, route):
        allow(day=1)
        assert send(client, narration_data, route).status_code == 200
        resp = send(client, narration_data, route)
        assert resp.status_code == 429
        assert resp.json() == {"detail": DAY_REACHED}
        assert resp.headers["retry-after"] == str(15 * 3600)
        assert len(model.prompts) == 1

    def test_the_three_routes_draw_on_one_budget(self, client, narration_data, model,
                                                 clock, allow):
        allow(minute=3)
        for route in ROUTES:
            assert send(client, narration_data, route).status_code == 200
        for route in ROUTES:
            assert send(client, narration_data, route).status_code == 429
        assert len(model.prompts) == 3

    def test_a_second_coach_of_the_team_has_a_budget_of_their_own(self, client, narration_data,
                                                                  model, clock, allow):
        allow(minute=1)
        assert send(client, narration_data, "lineup").status_code == 200
        assert send(client, narration_data, "lineup").status_code == 429
        act_as(SECOND_COACH)
        assert send(client, narration_data, "lineup").status_code == 200


class TestTheCeilingFailsClosed:
    @pytest.mark.parametrize("route", ROUTES)
    def test_once_reached_every_caller_is_refused_and_nothing_is_sent(
            self, client, narration_data, model, clock, allow, route):
        allow(everyone=2)
        assert send(client, narration_data, "lineup").status_code == 200
        assert send(client, narration_data, "finalize").status_code == 200
        # A coach who has asked for nothing today is refused all the same.
        act_as(SECOND_COACH)
        resp = send(client, narration_data, route)
        assert resp.status_code == 429
        assert resp.json() == {"detail": CLOSED_FOR_THE_DAY}
        assert resp.headers["retry-after"] == str(15 * 3600)
        assert len(model.prompts) == 2

    @pytest.mark.parametrize("route", ROUTES)
    def test_a_ceiling_of_zero_sends_nothing_at_all(self, client, narration_data, model,
                                                    clock, allow, route):
        allow(everyone=0)
        resp = send(client, narration_data, route)
        assert resp.status_code == 429
        assert resp.json() == {"detail": TURNED_OFF}
        assert "retry-after" not in resp.headers
        assert model.prompts == []

    def test_it_opens_again_with_the_next_utc_day(self, client, narration_data, model,
                                                  clock, allow):
        allow(everyone=1)
        assert send(client, narration_data, "lineup").status_code == 200
        assert send(client, narration_data, "lineup").status_code == 429
        clock.t = MIDNIGHT + DAY + 1
        assert send(client, narration_data, "lineup").status_code == 200

    def test_a_caller_the_route_does_not_admit_learns_nothing_of_it(self, client, narration_data,
                                                                    model, clock, allow):
        """Authorization comes first: somebody who may not narrate this game
        gets the same 403 whether narration is closed or not."""
        allow(everyone=0)
        act_as(NARRATION_OUTSIDER)
        for route in ROUTES:
            assert send(client, narration_data, route).status_code == 403


class TestWhatTheRoutesCount:
    """One model call a minute is allowed in each of these. Whatever was
    done first, the ordinary request that follows goes through only if the
    first was not counted."""

    def then_one_goes_through(self, client, data, model, route="lineup"):
        sent = len(model.prompts)
        assert send(client, data, route).status_code == 200
        assert len(model.prompts) == sent + 1

    def test_a_request_with_a_field_over_its_bound_is_not_counted(self, client, narration_data,
                                                                  model, clock, allow):
        allow(minute=1)
        too_long = "x" * (config.NARRATION_MAX_TRANSCRIPT_CHARS + 1)
        resp = send(client, narration_data, "lineup",
                    lambda body: body.update(transcript=too_long))
        assert resp.status_code == 422
        self.then_one_goes_through(client, narration_data, model)

    def test_a_prompt_over_its_bound_is_not_counted(self, client, narration_data, model,
                                                    clock, allow, monkeypatch):
        allow(minute=1)
        usual = config.NARRATION_MAX_PROMPT_BYTES
        monkeypatch.setattr(config, "NARRATION_MAX_PROMPT_BYTES", 1000)
        resp = send(client, narration_data, "lineup")
        assert resp.status_code == 413
        assert resp.json() == {"detail": PROMPT_TOO_LARGE}
        monkeypatch.setattr(config, "NARRATION_MAX_PROMPT_BYTES", usual)
        self.then_one_goes_through(client, narration_data, model)

    @pytest.mark.parametrize("route", ["lineup", "squads"])
    def test_a_request_with_nothing_to_work_out_is_not_counted(self, client, narration_data,
                                                               model, clock, allow, route):
        allow(minute=1)
        resp = send(client, narration_data, route, lambda body: body.update(transcript="  "))
        assert resp.status_code == 200
        assert resp.json()["error"] == "Empty transcript"
        assert model.prompts == []
        self.then_one_goes_through(client, narration_data, model, route)

    def test_a_request_that_is_not_allowed_is_not_counted(self, client, narration_data, model,
                                                          clock, allow):
        allow(minute=1, everyone=1)
        act_as(NARRATION_OUTSIDER)
        assert send(client, narration_data, "lineup").status_code == 403
        act_as(NARRATION_COACH)
        self.then_one_goes_through(client, narration_data, model)

    def test_a_server_without_a_key_counts_nothing(self, client, narration_data, model,
                                                   clock, allow, monkeypatch):
        allow(minute=1)
        monkeypatch.delenv("ANTHROPIC_API_KEY")
        assert send(client, narration_data, "lineup").status_code == 503
        assert send(client, narration_data, "squads").status_code == 503
        # /finalize answers without a model when there is no key.
        assert send(client, narration_data, "finalize").status_code == 200
        assert model.prompts == []
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        self.then_one_goes_through(client, narration_data, model)

    @pytest.mark.parametrize("route", ROUTES)
    def test_a_call_the_provider_failed_is_counted(self, client, narration_data, model,
                                                   clock, allow, route):
        """It was sent. Whether the provider charged for it is not something
        the server can tell, and giving it back would let a failing request
        be repeated without end."""
        allow(minute=1)
        model.fail = True
        resp = send(client, narration_data, route)
        assert resp.status_code == 200
        assert resp.json()["error"]
        model.fail = False
        assert send(client, narration_data, route).status_code == 429
        assert len(model.prompts) == 1

    def test_a_refused_request_is_not_counted(self, client, narration_data, model, clock, allow):
        allow(minute=1, day=2)
        assert send(client, narration_data, "lineup").status_code == 200
        for _ in range(5):
            assert send(client, narration_data, "lineup").status_code == 429
        clock.t += MINUTE
        assert send(client, narration_data, "lineup").status_code == 200
        clock.t += MINUTE
        assert send(client, narration_data, "lineup").json() == {"detail": DAY_REACHED}


class TestBetweenTests:
    """``conftest.fresh_narration_budgets`` empties the counts around every
    test: the suite is one process acting as the same few users."""

    def test_one_uses_the_whole_allowance(self, clock, allow):
        allow(minute=1)
        assert take("narr-coach") == [None]
        assert model_calls.take("narr-coach") is not None

    def test_two_starts_from_nothing(self, clock, allow):
        allow(minute=1)
        assert take("narr-coach") == [None]
