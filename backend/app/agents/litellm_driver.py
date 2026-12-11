"""The LiteLLM driver: MegooITAdmin's own agent loop, which asks the model, runs its tool calls on the gateway and feeds
the answers back."""

from collections.abc import AsyncIterator

from app.agents.driver import Turn, TurnEvent


class LiteLlmDriver:
    def run_turn(self, turn: Turn) -> AsyncIterator[TurnEvent]:
        raise NotImplementedError
