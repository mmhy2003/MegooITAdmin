"""The ACP driver: one turn of an agent session, run by the profile's ACP agent in a sandbox of its own.

Each turn opens one sandbox for the profile's agent (its name on the launcher's list), with the profile's model (a
profile without one fails no_model), and closes it when the turn ends: the worker keeps nothing between turns. The agent
remembers nothing either, so the replay gives it the earlier transcript as text in its first prompt. The platform's
rules and the profile's instructions go as the ACP session's system prompt when the agent takes one, otherwise at the
top of that prompt. The agent's only MCP server is the gateway, as a sandbox sees it, with the session token; an agent
the ACP agent table marks http_mcp_unsaid is trusted to take it although its initialize does not say so. An agent has
start_timeout seconds to answer initialize and session/new, or the time its table entry gives it.

The agent's message pieces and tool calls become the rows of a LiteLLM turn (acp_events). Beside them runs the platform
watch: before each row, and every watch_seconds, it reads the gateway's tool calls and the relay's usage count. Each
tool row is linked to the gateway's record of its call (acp_watch.match), and each agent row carries the growth of the
usage count since the session's last agent row; cost stays empty. No agent report counts a limit: the gateway counts the
commands and the relay the tokens. A reached token budget ends the turn when the prompt ends, so the reply that went
past it is kept. The one exception is a turn with its own cap on model calls: the relay counts no calls per turn, so the
driver counts the agent rows, and ends the turn once the calls of the last one it may have are answered. The turn's
session token and relay token are removed from all it yields.

Nothing here logs a message, an answer, the instructions or a token: one info line per turn end names the session, the
outcome and the reason."""

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, aclosing
from dataclasses import dataclass, replace
from typing import Literal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents import acp_agents, acp_client, replay
from app.agents.acp_client import AcpClient, AgentFailed, SandboxLike
from app.agents.acp_events import Assembler, Update
from app.agents.acp_watch import WATCH_SECONDS, Watch
from app.agents.driver import (
    AgentSaid,
    AgentWriting,
    SandboxEnded,
    SandboxStarted,
    ToolAnswered,
    Turn,
    TurnEnded,
    TurnEvent,
)
from app.agents.limits import TurnBudget
from app.agents.models import PROPOSAL_TOOLS
from app.agents.sandbox_client import SandboxRefused, open_sandbox
from app.agents.worker import store
from app.core.config import Settings
from app.launcher import shape
from app.relay import tokens as relay_tokens

logger = logging.getLogger(__name__)

# The agent's stop reasons other than end_turn, and the note each one ends the turn with.
STOPPED: dict[str, tuple[Literal["turn_failed", "limit_reached"], str]] = {
    "max_turn_requests": ("limit_reached", "model_calls"),
    "max_tokens": ("turn_failed", "agent_max_tokens"),
    "refusal": ("turn_failed", "agent_refused"),
    "cancelled": ("turn_failed", "agent_cancelled"),
}

Sandboxes = Callable[[Settings, str, UUID, str], AbstractAsyncContextManager[SandboxLike]]


class _Tokens:
    """The tokens given to agent rows: each gets the growth of the usage count over the session's rows so far."""

    def __init__(self, rows_in: int, rows_out: int) -> None:
        self._given = [rows_in, rows_out]

    def give(self, said: AgentSaid, usage: tuple[int, int]) -> AgentSaid:
        grown = [max(0, used - given) for used, given in zip(usage, self._given, strict=True)]
        self._given = [given + more for given, more in zip(self._given, grown, strict=True)]
        return replace(said, input_tokens=grown[0], output_tokens=grown[1])


@dataclass
class _End:
    """How the turn inside the sandbox ended: the sandbox's exit code, and the note, when any."""

    exit_code: int | None = None
    ended: TurnEnded | None = None


class AcpDriver:
    def __init__(
        self,
        settings: Settings,
        sessions: async_sessionmaker[AsyncSession] | None,
        *,
        sandboxes: Sandboxes = open_sandbox,
        gateway_url: str = shape.GATEWAY_URL,
        watch_seconds: float = WATCH_SECONDS,
        start_timeout: float = acp_client.START_TIMEOUT,
    ) -> None:
        self._settings = settings
        self._sessions = sessions
        self._sandboxes = sandboxes
        self._gateway_url = gateway_url
        self._watch_seconds = watch_seconds
        self._start_timeout = start_timeout

    async def run_turn(self, turn: Turn) -> AsyncIterator[TurnEvent]:
        if not turn.profile.model:
            yield _ended(turn, "turn_failed", "no_model")
            return
        async with self._sessions() as db:
            rows_in, rows_out, _ = await store.read_totals(db, turn.session_id)
            usage = await store.read_usage(db, turn.session_id)
        if _spent(turn, usage):
            yield _ended(turn, "limit_reached", "token_budget", end_session=True)
            return
        agent = turn.profile.agent or ""
        end = _End()
        started = False
        try:
            async with self._sandboxes(self._settings, agent, turn.session_id, turn.profile.model) as sandbox:
                started = True
                yield SandboxStarted(agent)
                async with aclosing(self._converse(turn, sandbox, end, _Tokens(rows_in, rows_out))) as events:
                    async for event in events:
                        yield event
        except SandboxRefused as refused:
            if started:
                raise
            yield _ended(turn, "turn_failed", refused.reason)
            return
        yield SandboxEnded(agent, end.exit_code, end.ended.reason if end.ended else "closed")
        if end.ended is None:
            _log(turn, "replied", None)
        else:
            yield end.ended

    async def _converse(self, turn: Turn, sandbox: SandboxLike, end: _End, given: _Tokens) -> AsyncIterator[TurnEvent]:
        """The ACP session in the sandbox: its rows as they come. How it ended goes into `end`. A limit or a failure
        ends it with the calls the agent reported no result for, as a last row of calls."""
        session_id = turn.session_id
        profile = turn.profile
        key = self._settings.relay_session_key
        secrets = [turn.session_token, relay_tokens.make(key, session_id) if key else ""]
        assembler = Assembler(secrets)
        watch = await Watch.start(self._sessions, session_id)
        budget = TurnBudget(timeout_seconds=profile.timeout_seconds, token_budget=None, tokens_used=0)
        linked: set[UUID] = set()
        said = 0  # the agent rows so far
        unanswered: set[str] | None = None  # the last agent row's calls with no tool row yet; None when it had no call
        updates: asyncio.Queue[Update] = asyncio.Queue()
        client = AcpClient(sandbox, updates.put_nowait)
        prompting: asyncio.Task[str] | None = None
        getter: asyncio.Future[Update] | None = None

        async def refresh() -> None:
            await watch.refresh()
            budget.set_waiting(watch.pending)

        async def rows(events: list) -> AsyncIterator[TurnEvent]:
            """The events with the watch read again before the first row: tokens on agent rows, links on tool rows."""
            nonlocal said, unanswered
            refreshed = False
            for event in events:
                if isinstance(event, AgentWriting):
                    yield event
                    continue
                if not refreshed:
                    await refresh()
                    refreshed = True
                if isinstance(event, AgentSaid):
                    said += 1
                    unanswered = {call.id for call in event.tool_calls} or None
                    yield given.give(event, watch.usage)
                elif isinstance(event, ToolAnswered):
                    row_id = watch.link(event.tool, assembler.arguments(event.call_id))
                    if row_id is not None:
                        linked.add(row_id)
                    if unanswered is not None:
                        unanswered.discard(event.call_id)
                    yield replace(event, tool_call_id=row_id)

        def reached(*, settled: bool, answering: bool = False) -> TurnEnded | None:
            """The first limit the watch and the clock show reached, in the order token budget, command limit,
            timeout, the turn's own cap on model calls. The command limit waits until the agent has reported each of
            the turn's proposals, so the gateway's refusal is in the transcript before the note, unless `settled`: the
            agent went quiet or ended. The cap waits for the answers to the last agent row's calls; a row without calls
            is the reply, and ends the turn by itself.
            The token budget waits for the prompt's end while the agent is `answering`: the relay counts an answer
            before its last bytes, so the agent may still be writing the reply it brought, and the relay refuses the
            agent's next model call."""
            if not answering and _spent(turn, watch.usage):
                return _ended(turn, "limit_reached", "token_budget", end_session=True)
            if profile.max_commands is not None and watch.proposals > profile.max_commands:
                proposals = [row.id for row in watch.rows if row.tool in PROPOSAL_TOOLS]
                if settled or linked.issuperset(proposals):
                    return _ended(turn, "limit_reached", "max_commands")
            if budget.timed_out():
                return _ended(turn, "limit_reached", "timeout")
            if turn.max_model_calls is not None and said >= turn.max_model_calls and unanswered == set():
                return _ended(turn, "limit_reached", "model_calls")
            return None

        try:
            instructions = replay.instructions(profile.system_instructions)
            entry = acp_agents.entry(profile.agent)
            start_timeout = (entry and entry.start_timeout) or self._start_timeout
            try:
                async with asyncio.timeout(start_timeout):
                    took = await client.start(
                        f"{self._gateway_url}/mcp",
                        turn.session_token,
                        instructions,
                        http_mcp_unsaid=bool(entry and entry.http_mcp_unsaid),
                        timeout=start_timeout,
                    )
            except TimeoutError:
                end.ended = _ended(turn, "turn_failed", "agent_too_slow")
                return
            except AgentFailed as failed:
                end.ended = _ended(turn, "turn_failed", failed.reason)
                return
            text = replay.first_prompt(turn.transcript)
            if not took:
                text = instructions + "\n\n" + text
            prompting = asyncio.create_task(client.prompt(text))
            while True:
                if getter is None:
                    getter = asyncio.ensure_future(updates.get())
                remaining = budget.remaining_seconds()
                wait = self._watch_seconds if remaining is None else min(self._watch_seconds, remaining)
                done, _ = await asyncio.wait({getter, prompting}, timeout=wait, return_when=asyncio.FIRST_COMPLETED)
                if getter in done:
                    update, getter = getter.result(), None
                    async for event in rows(assembler.feed(update)):
                        yield event
                    limit = reached(settled=False, answering=True)
                elif prompting in done:
                    break
                else:
                    await refresh()
                    limit = reached(settled=True, answering=True)
                if limit is not None:
                    async for event in rows(assembler.abandon()):
                        yield event
                    end.ended = limit
                    return
            getter.cancel()
            getter = None
            while not updates.empty():
                async for event in rows(assembler.feed(updates.get_nowait())):
                    yield event
            try:
                stop_reason, failure = prompting.result(), None
            except AgentFailed as failed:
                stop_reason, failure = None, failed.reason
            if stop_reason == "end_turn":
                async for event in rows(assembler.close()):
                    yield event
                # The reply is kept; a limit its last model call or proposal reached still ends the turn after it.
                end.ended = reached(settled=True)
                return
            await refresh()
            limit = reached(settled=True)
            if limit is None:
                note, reason = (
                    ("turn_failed", failure)
                    if failure is not None
                    else STOPPED.get(stop_reason, ("turn_failed", "agent_protocol"))
                )
                limit = _ended(turn, note, reason)
            async for event in rows(assembler.abandon()):
                yield event
            end.ended = limit
        finally:
            if getter is not None:
                getter.cancel()
            if prompting is not None:
                prompting.cancel()
                await asyncio.gather(prompting, return_exceptions=True)
            await client.close()
            end.exit_code = client.exit_code


def _spent(turn: Turn, usage: tuple[int, int]) -> bool:
    """Whether the relay's usage count has reached the profile's token budget."""
    return turn.profile.token_budget is not None and sum(usage) >= turn.profile.token_budget


def _ended(
    turn: Turn, event: Literal["turn_failed", "limit_reached"], reason: str, *, end_session: bool = False
) -> TurnEnded:
    _log(turn, event, reason)
    return TurnEnded(event, reason, end_session=end_session)


def _log(turn: Turn, outcome: str, reason: str | None) -> None:
    logger.info("agent turn ended session=%s outcome=%s reason=%s", turn.session_id, outcome, reason)

