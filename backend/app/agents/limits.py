"""The budget of one turn: the profile's active time and the session's tokens, plus a cap on model calls. The
command limit is the gateway's. The time a proposal waits for a person is not active time: the ACP driver stops the
clock while the gateway holds a pending proposal of the session."""

import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager

MODEL_CALLS_PER_TURN = 50
LIMITS = ("timeout", "max_commands", "token_budget", "model_calls")


class TurnBudget:
    def __init__(
        self,
        *,
        timeout_seconds: int | None,
        token_budget: int | None,
        tokens_used: int,
        model_calls: int = MODEL_CALLS_PER_TURN,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._timeout = timeout_seconds
        self._token_budget = token_budget
        self._tokens_used = tokens_used
        self._clock = clock
        self._started = clock()
        self._waited = 0.0
        self._wait_started: float | None = None
        self._max_model_calls = model_calls
        self._model_calls = 0

    def remaining_seconds(self) -> float | None:
        """None without a timeout; never below 0."""
        if self._timeout is None:
            return None
        now = self._clock()
        running = 0.0 if self._wait_started is None else now - self._wait_started
        active = now - self._started - self._waited - running
        return max(0.0, self._timeout - active)

    def timed_out(self) -> bool:
        return self.remaining_seconds() == 0

    @contextmanager
    def waiting(self) -> Iterator[None]:
        """A proposal waiting for a person: the time inside does not count."""
        start = self._clock()
        try:
            yield
        finally:
            self._waited += self._clock() - start

    def set_waiting(self, waiting: bool) -> None:
        """True starts a wait unless one runs; False ends the running one, and its time does not count."""
        if waiting and self._wait_started is None:
            self._wait_started = self._clock()
        elif not waiting and self._wait_started is not None:
            self._waited += self._clock() - self._wait_started
            self._wait_started = None

    def take_model_call(self) -> str | None:
        """Gives "model_calls" once the turn has made as many calls as it may; else None, and the call is counted."""
        if self._model_calls >= self._max_model_calls:
            return "model_calls"
        self._model_calls += 1
        return None

    def add_tokens(self, n: int) -> None:
        self._tokens_used += n

    def tokens_exhausted(self) -> bool:
        return self._token_budget is not None and self._tokens_used >= self._token_budget
