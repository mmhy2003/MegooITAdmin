"""The LiteLLM driver: MegooITAdmin's own agent loop, which asks the model, runs its tool calls on the gateway and feeds
the answers back.

Each answer's tool calls run in order. A proposal waits for a person, and that wait is not active time; a read tool
gets what is left of it. The model's text comes in pieces as it is written, ahead of the
whole answer. The turn ends on a reply with no tool call, on a limit or on a failure. Nothing here logs the
messages, the answers or the key: one info line per turn end names the session, the outcome and the reason."""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import aclosing
from typing import Any, Literal

from app.agents import gateway_client, model_client, prompt
from app.agents.driver import AgentSaid, AgentWriting, ProfileNow, ToolAnswered, Turn, TurnEnded, TurnEvent
from app.agents.limits import MODEL_CALLS_PER_TURN, TurnBudget
from app.agents.model_client import ModelAnswer, ModelFailed, ToolCallAsked
from app.agents.models import PROPOSAL_TOOLS

logger = logging.getLogger(__name__)


class LiteLlmDriver:
    async def run_turn(self, turn: Turn) -> AsyncIterator[TurnEvent]:
        profile = turn.profile
        budget = TurnBudget(
            timeout_seconds=profile.timeout_seconds,
            token_budget=profile.token_budget,
            tokens_used=turn.tokens_used,
            model_calls=turn.max_model_calls or MODEL_CALLS_PER_TURN,
        )
        if budget.tokens_exhausted():
            yield _ended(turn, "limit_reached", "token_budget", end_session=True)
            return
        try:
            async with gateway_client.connect(turn.gateway_url, turn.session_token) as gateway:
                async for event in _loop(turn, budget, gateway):
                    yield event
        except gateway_client.GatewayUnavailable:
            yield _ended(turn, "turn_failed", "gateway_unavailable")


async def _loop(
    turn: Turn, budget: TurnBudget, gateway: gateway_client.GatewaySession
) -> AsyncIterator[TurnEvent]:
    profile = turn.profile
    key = turn.provider_key.reveal().decode() if turn.provider_key is not None else None
    tools = await gateway.tools()
    history: list[tuple[int, str, Any]] = list(turn.transcript)
    seq = max((row[0] for row in history), default=0)
    while True:
        limit = budget.take_model_call()
        if limit is not None:
            yield _ended(turn, "limit_reached", limit)
            return
        remaining = budget.remaining_seconds()
        if remaining == 0:
            yield _ended(turn, "limit_reached", "timeout")
            return
        timeout = turn.model_timeout if remaining is None else min(turn.model_timeout, remaining)
        try:
            async with aclosing(_answer(profile, key, history, tools, timeout)) as items:
                async for item in items:
                    if isinstance(item, AgentWriting):
                        yield item
                    else:
                        answer = item
        except ModelFailed as failed:
            if failed.reason == "too_slow" and remaining is not None and remaining <= turn.model_timeout:
                yield _ended(turn, "limit_reached", "timeout")
            else:
                yield _ended(turn, "turn_failed", failed.reason)
            return
        yield AgentSaid(
            text=answer.text,
            tool_calls=answer.tool_calls,
            input_tokens=answer.input_tokens,
            output_tokens=answer.output_tokens,
            cost_microusd=answer.cost_microusd,
        )
        seq += 1
        history.append((seq, "assistant", {"text": answer.text, "tool_calls": [_asked(c) for c in answer.tool_calls]}))
        budget.add_tokens(answer.input_tokens + answer.output_tokens)
        if budget.tokens_exhausted():
            yield _ended(turn, "limit_reached", "token_budget", end_session=True)
            return
        if not answer.tool_calls:
            _log(turn, "replied", None)
            return
        for call in answer.tool_calls:
            if call.arguments is None:
                is_error, result, tool_call_id = True, {"error": "invalid_arguments"}, None
            elif call.name in PROPOSAL_TOOLS:
                with budget.waiting():
                    told = await gateway.call(call.name, call.arguments)
                is_error, result, tool_call_id = told.is_error, told.answer, told.tool_call_id
            else:
                try:
                    told = await asyncio.wait_for(gateway.call(call.name, call.arguments), budget.remaining_seconds())
                except TimeoutError:
                    yield _ended(turn, "limit_reached", "timeout")
                    return
                is_error, result, tool_call_id = told.is_error, told.answer, told.tool_call_id
            answered = ToolAnswered(
                call_id=call.id,
                tool=call.name,
                is_error=is_error,
                answer=result,
                tool_call_id=tool_call_id,
                nonce=prompt.new_nonce(),
            )
            yield answered
            if answered.is_error and answered.answer == {"error": "max_commands"}:
                yield _ended(turn, "limit_reached", "max_commands")
                return
            seq += 1
            history.append(
                (
                    seq,
                    "tool",
                    {
                        "call_id": answered.call_id,
                        "tool": answered.tool,
                        "is_error": answered.is_error,
                        "answer": answered.answer,
                        "nonce": answered.nonce,
                    },
                )
            )


async def _answer(
    profile: ProfileNow,
    key: str | None,
    history: list[tuple[int, str, Any]],
    tools: list[dict[str, Any]],
    timeout: float,
) -> AsyncIterator[AgentWriting | ModelAnswer]:
    """The pieces of the model's text as they come, then its whole answer; raises ModelFailed. Closing it early cancels
    the call."""
    pieces: asyncio.Queue[str] = asyncio.Queue()
    call = asyncio.ensure_future(
        model_client.complete(
            profile.model or "",
            profile.api_base,
            key,
            prompt.build(profile.system_instructions, history),
            tools,
            timeout,
            on_text=pieces.put_nowait,
        )
    )
    getter: asyncio.Future[str] | None = None
    try:
        while True:
            getter = asyncio.ensure_future(pieces.get())
            done, _ = await asyncio.wait({getter, call}, return_when=asyncio.FIRST_COMPLETED)
            if getter in done:
                yield AgentWriting(getter.result())
                continue
            getter.cancel()
            while not pieces.empty():
                yield AgentWriting(pieces.get_nowait())
            yield call.result()
            return
    finally:
        if getter is not None:
            getter.cancel()
        call.cancel()


def _asked(call: ToolCallAsked) -> dict[str, Any]:
    return {"id": call.id, "name": call.name, "arguments": call.arguments}


def _ended(
    turn: Turn, event: Literal["turn_failed", "limit_reached"], reason: str, *, end_session: bool = False
) -> TurnEnded:
    _log(turn, event, reason)
    return TurnEnded(event, reason, end_session=end_session)


def _log(turn: Turn, outcome: str, reason: str | None) -> None:
    logger.info("agent turn ended session=%s outcome=%s reason=%s", turn.session_id, outcome, reason)
