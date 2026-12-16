"""The ACP driver: one turn of an agent session, run by the profile's ACP agent in a sandbox of its own.

Each turn opens one sandbox for the agent that the profile's launch_command names, and closes it when the turn ends:
the worker keeps nothing between turns. The agent remembers nothing either, so the replay gives it the earlier
transcript as text in its first prompt. The platform's rules and the profile's instructions go as the ACP session's
system prompt when the agent takes one, otherwise at the top of that prompt. The agent's only MCP server is the gateway,
as a sandbox sees it, with the session token.

The agent's message pieces and tool calls become the rows of a LiteLLM turn (acp_events). Beside them runs the platform
watch: before each row, and every watch_seconds, it reads the gateway's tool calls and the relay's usage count. Each
tool row is linked to the gateway's record of its call (acp_watch.match), and each agent row carries the growth of the
usage count since the session's last agent row; cost stays empty. No agent report counts a limit: the gateway counts the
commands and the relay the tokens. The turn's session token and relay token are removed from all it yields.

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

from app.agents import acp_client, replay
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

Sandboxes = Callable[[Settings, str, UUID], AbstractAsyncContextManager[SandboxLike]]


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
        agent = turn.profile.launch_command or ""
        end = _End()
        started = False
        try:
            async with self._sandboxes(self._settings, agent, turn.session_id) as sandbox:
                started = True
                yield SandboxStarted(agent)
                async with aclosing(self._converse(turn, sandbox, end)) as events:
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

    async def _converse(self, turn: Turn, sandbox: SandboxLike, end: _End) -> AsyncIterator[TurnEvent]:
        """The ACP session in the sandbox: its rows as they come. How it ended goes into `end`."""
        session_id = turn.session_id
        async with self._sessions() as db:
            rows_in, rows_out, _ = await store.read_totals(db, session_id)
        key = self._settings.relay_session_key
        secrets = [turn.session_token, relay_tokens.make(key, session_id) if key else ""]
        assembler = Assembler(secrets)
        given = _Tokens(rows_in, rows_out)
        watch = await Watch.start(self._sessions, session_id)
        updates: asyncio.Queue[Update] = asyncio.Queue()
        client = AcpClient(sandbox, updates.put_nowait)
        prompting: asyncio.Task[str] | None = None
        getter: asyncio.Future[Update] | None = None

        async def rows(events: list) -> AsyncIterator[TurnEvent]:
            """The events with the watch read again before the first row: tokens on agent rows, links on tool rows."""
            refreshed = False
            for event in events:
                if isinstance(event, AgentWriting):
                    yield event
                    continue
                if not refreshed:
                    await watch.refresh()
                    refreshed = True
                if isinstance(event, AgentSaid):
                    yield given.give(event, watch.usage)
                elif isinstance(event, ToolAnswered):
                    linked = watch.link(event.tool, assembler.arguments(event.call_id))
                    yield replace(event, tool_call_id=linked)

        try:
            instructions = replay.instructions(turn.profile.system_instructions)
            try:
                took = await client.start(f"{self._gateway_url}/mcp", turn.session_token, instructions)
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
                done, _ = await asyncio.wait(
                    {getter, prompting}, timeout=self._watch_seconds, return_when=asyncio.FIRST_COMPLETED
                )
                if getter in done:
                    update, getter = getter.result(), None
                    async for event in rows(assembler.feed(update)):
                        yield event
                    continue
                if prompting in done:
                    break
                await watch.refresh()
            getter.cancel()
            getter = None
            while not updates.empty():
                async for event in rows(assembler.feed(updates.get_nowait())):
                    yield event
            try:
                stop_reason = prompting.result()
            except AgentFailed as failed:
                end.ended = _ended(turn, "turn_failed", failed.reason)
                return
            if stop_reason == "end_turn":
                async for event in rows(assembler.close()):
                    yield event
                return
            event, reason = STOPPED.get(stop_reason, ("turn_failed", "agent_protocol"))
            end.ended = _ended(turn, event, reason)
        finally:
            if getter is not None:
                getter.cancel()
            if prompting is not None:
                prompting.cancel()
                await asyncio.gather(prompting, return_exceptions=True)
            await client.close()
            end.exit_code = client.exit_code


def _ended(
    turn: Turn, event: Literal["turn_failed", "limit_reached"], reason: str, *, end_session: bool = False
) -> TurnEnded:
    _log(turn, event, reason)
    return TurnEnded(event, reason, end_session=end_session)


def _log(turn: Turn, outcome: str, reason: str | None) -> None:
    logger.info("agent turn ended session=%s outcome=%s reason=%s", turn.session_id, outcome, reason)

