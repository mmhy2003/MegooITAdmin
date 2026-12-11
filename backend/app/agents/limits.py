"""The budget of one turn: the profile's active time, its proposals and the session's tokens, plus a fixed cap on model
calls. The time a proposal waits for a person is not active time."""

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
        max_commands: int | None,
        token_budget: int | None,
        tokens_used: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._timeout = timeout_seconds
        self._max_commands = max_commands
        self._token_budget = token_budget
        self._tokens_used = tokens_used
        self._clock = clock
        self._started = clock()
        self._waited = 0.0
        self._model_calls = 0
        self._proposals = 0

    def remaining_seconds(self) -> float | None:
        """None without a timeout; never below 0."""
        if self._timeout is None:
            return None
        active = self._clock() - self._started - self._waited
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

    def take_model_call(self) -> str | None:
        """Gives "model_calls" once the turn has made MODEL_CALLS_PER_TURN calls; else None, and the call is counted."""
        if self._model_calls >= MODEL_CALLS_PER_TURN:
            return "model_calls"
        self._model_calls += 1
        return None

    def take_proposal(self) -> str | None:
        """Gives "max_commands" once max_commands proposals are taken; else None, and the proposal is counted."""
        if self._max_commands is not None and self._proposals >= self._max_commands:
            return "max_commands"
        self._proposals += 1
        return None

    def add_tokens(self, n: int) -> None:
        self._tokens_used += n

    def tokens_exhausted(self) -> bool:
        return self._token_budget is not None and self._tokens_used >= self._token_budget
