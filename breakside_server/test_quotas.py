"""
The two kinds of limit in quotas.py: a count (403) and an allowance over a
window of the clock (429 with Retry-After). The rules themselves are tested
where they are asked, route by route, in test_quota_routes.py.
"""
import pytest
from fastapi import HTTPException

import quotas


@pytest.fixture(autouse=True)
def fresh_counts():
    quotas.clear_all()
    yield
    quotas.clear_all()


class Clock:
    """Stands in for time.time() inside quotas."""

    def __init__(self, now=1_800_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(quotas.time, "time", clock)
    return clock


class TestACount:
    def test_under_the_limit_passes(self):
        quotas.check_count(0, 3, "Too many")
        quotas.check_count(2, 3, "Too many")

    def test_at_the_limit_is_refused_with_a_sentence_and_the_number(self):
        with pytest.raises(HTTPException) as refused:
            quotas.check_count(3, 3, "This team has as many events as a team can have")
        assert refused.value.status_code == 403
        assert refused.value.detail == "This team has as many events as a team can have (the limit is 3)"
        # Waiting does not help, so nothing says when to come back.
        assert not refused.value.headers

    def test_over_the_limit_is_refused_too(self):
        with pytest.raises(HTTPException):
            quotas.check_count(10, 3, "Too many")

    @pytest.mark.parametrize("limit", [0, -1])
    def test_a_limit_of_nothing_means_no_limit(self, limit):
        quotas.check_count(10**9, limit, "Too many")


class TestAnAllowance:
    def test_counts_up_to_the_limit_and_refuses_the_next(self, clock):
        allowance = quotas.Allowance(quotas.MINUTE, "Slow down")
        for _ in range(5):
            allowance.take("alice", 5)
        assert allowance.used("alice") == 5
        with pytest.raises(HTTPException) as refused:
            allowance.take("alice", 5)
        assert refused.value.status_code == 429
        assert refused.value.detail == "Slow down"
        # A refusal counts nothing.
        assert allowance.used("alice") == 5

    def test_each_key_has_its_own_count(self, clock):
        allowance = quotas.Allowance(quotas.MINUTE, "Slow down")
        for _ in range(5):
            allowance.take("alice", 5)
        allowance.take("bob", 5)
        assert allowance.used("bob") == 1

    def test_the_answer_says_how_long_to_wait_in_whole_seconds(self, clock):
        allowance = quotas.Allowance(quotas.MINUTE, "Slow down")
        clock.now = 1_800_000_000.0 - (1_800_000_000.0 % 60) + 18.4      # 18.4 s into a minute
        allowance.take("alice", 1)
        with pytest.raises(HTTPException) as refused:
            allowance.take("alice", 1)
        wait = refused.value.headers["Retry-After"]
        assert wait.isdigit()
        # 41.6 s are left; told to wait until the window is surely over.
        assert int(wait) == 42

    def test_the_wait_is_never_nothing_and_never_more_than_the_window(self, clock):
        allowance = quotas.Allowance(quotas.DAY, "Tomorrow")
        start_of_day = 1_800_000_000.0 - (1_800_000_000.0 % 86400)
        for into_the_day in (0.0, 1.0, 43200.0, 86399.0, 86399.99):
            clock.now = start_of_day + into_the_day
            allowance.clear()
            allowance.take("alice", 1)
            with pytest.raises(HTTPException) as refused:
                allowance.take("alice", 1)
            assert 1 <= int(refused.value.headers["Retry-After"]) <= 86400

    def test_a_new_window_starts_the_count_again(self, clock):
        allowance = quotas.Allowance(quotas.MINUTE, "Slow down")
        allowance.take("alice", 1)
        with pytest.raises(HTTPException):
            allowance.take("alice", 1)
        clock.now += 60
        allowance.take("alice", 1)
        assert allowance.used("alice") == 1

    def test_only_the_current_window_is_kept(self, clock):
        allowance = quotas.Allowance(quotas.MINUTE, "Slow down")
        for n in range(1000):
            allowance.take(f"user-{n}", 5)
        assert len(allowance._used) == 1000
        clock.now += 60
        allowance.take("alice", 5)
        assert list(allowance._used) == ["alice"]

    def test_an_amount_that_does_not_fit_is_refused_whole(self, clock):
        allowance = quotas.Allowance(quotas.DAY, "Tomorrow")
        allowance.take("alice", 100, amount=60)
        with pytest.raises(HTTPException):
            allowance.take("alice", 100, amount=41)
        allowance.take("alice", 100, amount=40)
        assert allowance.used("alice") == 100

    @pytest.mark.parametrize("limit", [0, -1])
    def test_a_limit_of_nothing_means_no_limit_and_no_count(self, clock, limit):
        allowance = quotas.Allowance(quotas.MINUTE, "Slow down")
        for _ in range(100):
            allowance.take("alice", limit)
            allowance.check("alice", limit)
        assert allowance.used("alice") == 0

    def test_counted_afterwards_the_last_piece_may_pass_the_limit_and_the_next_is_refused(self, clock):
        allowance = quotas.Allowance(quotas.DAY, "Tomorrow")
        allowance.check("alice", 100)
        allowance.add("alice", 90)
        allowance.check("alice", 100)          # 90 of 100 used: still allowed
        # Asking counts nothing.
        assert allowance.used("alice") == 90
        allowance.add("alice", 90)             # and this piece goes past the limit
        assert allowance.used("alice") == 180
        with pytest.raises(HTTPException) as refused:
            allowance.check("alice", 100)
        assert refused.value.status_code == 429
        assert refused.value.headers["Retry-After"].isdigit()

    def test_exactly_the_limit_is_used_up(self, clock):
        allowance = quotas.Allowance(quotas.DAY, "Tomorrow")
        allowance.add("alice", 99)
        allowance.check("alice", 100)
        allowance.add("alice", 1)
        with pytest.raises(HTTPException):
            allowance.check("alice", 100)

    def test_adding_nothing_counts_nothing(self, clock):
        allowance = quotas.Allowance(quotas.DAY, "Tomorrow")
        allowance.add("alice", 0)
        allowance.add("alice", -5)
        assert allowance.used("alice") == 0


class TestTheAllowancesOfTheServer:
    def test_each_is_for_a_day_except_the_minute_of_pictures(self):
        for allowance in quotas._ALL:
            minute = allowance is quotas.IMAGE_FETCHES_A_MINUTE
            assert allowance.seconds == (60 if minute else 86400), allowance.sentence
            # The sentence tells the user when it is over.
            assert ("in a minute" if minute else "midnight UTC") in allowance.sentence

    def test_every_one_of_them_is_in_the_list_that_clears_them(self):
        assert {id(a) for a in vars(quotas).values() if isinstance(a, quotas.Allowance)} \
            == {id(a) for a in quotas._ALL}


class TestClearing:
    def test_clear_all_starts_every_count_again(self, clock):
        quotas.NEW_GAMES.take("alice", 5)
        quotas.GAME_BYTES.add("alice", 1000)
        quotas.clear_all()
        assert quotas.NEW_GAMES.used("alice") == 0
        assert quotas.GAME_BYTES.used("alice") == 0
