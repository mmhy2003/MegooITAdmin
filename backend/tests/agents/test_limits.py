"""The turn budget: active time without the time a proposal waits for a person, model calls and the session's tokens.
The command limit is the gateway's."""

from app.agents.limits import LIMITS, MODEL_CALLS_PER_TURN, TurnBudget


class FakeClock:
    """A clock that stands still until a test moves it."""

    def __init__(self) -> None:
        self.now = [0.0]

    def __call__(self) -> float:
        return self.now[0]

    def advance(self, seconds: float) -> None:
        self.now[0] += seconds


def budget(clock: FakeClock, *, timeout_seconds=None, token_budget=None, tokens_used=0):
    return TurnBudget(
        timeout_seconds=timeout_seconds,
        token_budget=token_budget,
        tokens_used=tokens_used,
        clock=clock,
    )


def test_the_limits_are_named():
    assert LIMITS == ("timeout", "max_commands", "token_budget", "model_calls")
    assert MODEL_CALLS_PER_TURN == 50


def test_no_timeout_never_times_out():
    clock = FakeClock()
    b = budget(clock)
    clock.advance(10_000)
    assert b.remaining_seconds() is None
    assert b.timed_out() is False


def test_the_timeout_counts_active_time():
    clock = FakeClock()
    b = budget(clock, timeout_seconds=600)
    clock.advance(100)
    assert b.remaining_seconds() == 500
    assert b.timed_out() is False
    clock.advance(600)
    assert b.remaining_seconds() == 0
    assert b.timed_out() is True


def test_the_time_a_proposal_waits_does_not_count():
    clock = FakeClock()
    b = budget(clock, timeout_seconds=600)
    with b.waiting():
        clock.advance(1_000)
    clock.advance(100)
    assert b.remaining_seconds() == 500
    assert b.timed_out() is False


def test_the_wait_ends_even_when_the_call_raises():
    clock = FakeClock()
    b = budget(clock, timeout_seconds=600)
    try:
        with b.waiting():
            clock.advance(1_000)
            raise RuntimeError
    except RuntimeError:
        pass
    clock.advance(100)
    assert b.remaining_seconds() == 500


def test_set_waiting_stops_the_clock_until_it_is_released():
    clock = FakeClock()
    b = budget(clock, timeout_seconds=10)
    clock.advance(3)
    b.set_waiting(True)
    clock.advance(100)
    assert b.remaining_seconds() == 7
    b.set_waiting(False)
    clock.advance(2)
    assert b.remaining_seconds() == 5


def test_a_wait_still_running_is_left_out():
    clock = FakeClock()
    b = budget(clock, timeout_seconds=10)
    b.set_waiting(True)
    clock.advance(1_000)
    assert b.remaining_seconds() == 10
    assert b.timed_out() is False


def test_set_waiting_twice_starts_one_wait():
    clock = FakeClock()
    b = budget(clock, timeout_seconds=10)
    b.set_waiting(True)
    clock.advance(4)
    b.set_waiting(True)
    clock.advance(4)
    b.set_waiting(False)
    b.set_waiting(False)
    clock.advance(1)
    assert b.remaining_seconds() == 9


def test_the_budget_counts_no_proposals():
    assert not hasattr(TurnBudget, "take_proposal")


def test_model_calls_stop_past_fifty():
    b = budget(FakeClock())
    assert all(b.take_model_call() is None for _ in range(50))
    assert b.take_model_call() == "model_calls"


def test_a_budget_with_its_own_cap_stops_past_it():
    b = TurnBudget(timeout_seconds=None, token_budget=None, tokens_used=0, model_calls=2)
    assert [b.take_model_call() for _ in range(3)] == [None, None, "model_calls"]


def test_the_session_tokens_run_out_at_the_budget():
    b = budget(FakeClock(), token_budget=1000, tokens_used=990)
    assert b.tokens_exhausted() is False
    b.add_tokens(10)
    assert b.tokens_exhausted() is True


def test_no_token_budget_never_runs_out():
    b = budget(FakeClock(), tokens_used=10**12)
    b.add_tokens(10**12)
    assert b.tokens_exhausted() is False
