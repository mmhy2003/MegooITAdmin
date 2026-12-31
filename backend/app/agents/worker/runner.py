"""The runner: one owed turn of an agent session at a time per session, under its advisory lock, so a second worker
leaves it alone. It checks the session, its person and its profile, gives a LiteLLM agent what the knowledge base knows
about the message, opens the provider key through the vault door, runs the driver of the profile's backend and writes
each event to the transcript with its audit event. A check that fails, a stop, a limit or an error ends the turn with a
note. An ACP turn's sandbox start and end are audit events with no row; when a stop or an error cuts the driver short,
the runner writes the end itself. With a live channel, the answer being written is published in pieces, and "changed"
after each row or note. Nothing here logs a message, an answer or a key."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.driver import (
    AgentDriver,
    AgentSaid,
    AgentWriting,
    ProfileNow,
    SandboxEnded,
    SandboxStarted,
    ToolAnswered,
    Turn,
    TurnEnded,
    TurnEvent,
    driver_for,
)
from app.agents.live import Live, TextGatherer
from app.agents.models import KNOWLEDGE_GIVEN
from app.agents.transcript import turn_state
from app.agents.worker import knowledge, store
from app.agents.worker.lock import turn_lock
from app.agents.worker.store import SessionNow
from app.core.config import Settings
from app.gateway import tokens
from app.vault.crypto import VaultError
from app.vault.door import OpeningNotFound, VaultDoor, door
from app.vault.value import SecretValue

logger = logging.getLogger(__name__)

Transcript = tuple[tuple[int, str, Any], ...]
Recall = Callable[[Settings, UUID, Transcript], Awaitable[list[dict[str, Any]] | None]]


async def provider_key(vault: Callable[[], VaultDoor], profile: ProfileNow) -> SecretValue | None:
    """The profile's provider key, opened through the vault door, or None when it has none. The relay opens an ACP
    profile's key: the worker never holds it. Raises VaultError when the door does not give it."""
    if not profile.key_set or profile.backend == "acp":
        return None
    try:
        return await vault().agent_key(profile.id)
    except OpeningNotFound:
        return None


class Runner:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        settings: Settings,
        *,
        vault: Callable[[], VaultDoor] = door,
        drivers: Callable[[str], AgentDriver | None] | None = None,
        live: Live | None = None,
        recall: Recall = knowledge.ask,
    ) -> None:
        self.sessions = sessions
        self.settings = settings
        self._vault = vault
        self._drivers = drivers or (lambda backend: driver_for(backend, settings, sessions))
        self._live = live
        self._recall = recall
        self._slots = asyncio.Semaphore(settings.agent_max_turns)
        self._stopped: set[UUID] = set()
        self.running: dict[UUID, asyncio.Task] = {}
        # Awaited before a turn waits for its slot: the worker stops the session's write-up with it.
        self.before_turn: Callable[[UUID], Awaitable[None]] | None = None

    async def offer(self, session_id: UUID) -> None:
        """Starts the session's turn in a task of its own, which waits for one of agent_max_turns slots. A turn that
        runs here already is stopped when a stop_requested note follows the person's last message, and otherwise left
        alone."""
        if session_id in self.running:
            if session_id not in self._stopped and await self._stop_requested(session_id):
                await self.stop(session_id)
            return
        task = asyncio.create_task(self._run(session_id))
        self.running[session_id] = task
        task.add_done_callback(lambda done: self._forget(session_id, done))

    async def _stop_requested(self, session_id: UUID) -> bool:
        async with self.sessions() as db:
            return turn_state(await store.read_transcript(db, session_id)).stop_requested

    async def _run(self, session_id: UUID) -> None:
        if self.before_turn is not None:
            await self.before_turn(session_id)
        async with self._slots:
            await self.run_turn(session_id)

    def _forget(self, session_id: UUID, task: asyncio.Task) -> None:
        if self.running.get(session_id) is task:
            del self.running[session_id]
            self._stopped.discard(session_id)

    async def stop(self, session_id: UUID) -> None:
        """Marks the session stopped and cancels its turn, which ends with a turn_stopped note; returns once it has."""
        task = self.running.get(session_id)
        if task is None:
            return
        self._stopped.add(session_id)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def close(self) -> None:
        """Cancels every turn and writes nothing: the next start finds them interrupted."""
        tasks = list(self.running.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def run_turn(self, session_id: UUID) -> None:
        """Runs the session's owed turn under its advisory lock, held on a connection of its own for the whole turn.
        Returns at once when another worker holds it."""
        async with turn_lock(self.sessions, session_id) as taken:
            if taken:
                await self._turn(session_id)

    async def _turn(self, session_id: UUID) -> None:
        s: SessionNow | None = None
        try:
            async with self.sessions() as db:
                s = await store.read_session(db, session_id)
                if s is None or s.ended_at is not None:
                    return
                transcript = await store.read_transcript(db, session_id)
                state = turn_state(transcript)
                if not state.owed:
                    return
                profile = None if s.profile_id is None else await store.read_profile(db, s.profile_id)
                input_tokens, output_tokens, _ = await store.read_totals(db, session_id)
            driver = None if profile is None else self._drivers(profile.backend)
            if state.stop_requested:
                await self._note(s, "turn_stopped")
            elif state.started:
                await self._note(s, "turn_failed", "interrupted")
            elif s.person_disabled:
                await self._note(s, "session_ended", "person_disabled", end_session=True)
            elif profile is None:
                await self._note(s, "session_ended", "profile_deleted", end_session=True)
            elif driver is None:
                await self._note(s, "turn_failed", "backend_unavailable")
            else:
                if profile.backend == "litellm":
                    transcript = await self._given(s, transcript, state.last_user_seq)
                await self._drive(s, profile, driver, transcript, input_tokens + output_tokens)
        except asyncio.CancelledError:
            if s is None or session_id not in self._stopped:
                raise
            await asyncio.shield(self._note(s, "turn_stopped"))
        except Exception as error:
            logger.error("agent turn failed session=%s (%s)", session_id, type(error).__name__)
            if s is not None:
                await self._note(s, "turn_failed", "error")

    async def _given(self, s: SessionNow, transcript: Transcript, last_user_seq: int | None) -> Transcript:
        """The transcript with what the knowledge base knows about the person's last message, looked up once and stored
        as a row when there is any."""
        asked = last_user_seq or 0
        if any(
            seq > asked and role == "system" and content.get("event") == KNOWLEDGE_GIVEN
            for seq, role, content in transcript
        ):
            return transcript
        entries = await self._recall(self.settings, s.id, transcript)
        if not entries:
            return transcript
        async with self.sessions() as db:
            await store.write_given(db, s, entries)
            transcript = await store.read_transcript(db, s.id)
        await self._changed(s)
        return transcript

    async def _drive(
        self, s: SessionNow, profile: ProfileNow, driver: AgentDriver, transcript: Transcript, tokens_used: int
    ) -> None:
        try:
            key = await provider_key(self._vault, profile)
        except VaultError:
            await self._note(s, "turn_failed", "vault_unavailable")
            return
        turn = Turn(
            session_id=s.id,
            profile=profile,
            provider_key=key,
            transcript=transcript,
            gateway_url=self.settings.gateway_url,
            session_token=tokens.make(self.settings.gateway_session_key or "", s.id),
            tokens_used=tokens_used,
            model_timeout=float(self.settings.agent_model_timeout_seconds),
        )
        gatherer = TextGatherer(self._live, s.id)
        open_agent: str | None = None
        cut = "error"  # the sandbox's end when the driver stops short of it, unless a stop cut the turn
        try:
            async for event in driver.run_turn(turn):
                if isinstance(event, SandboxStarted):
                    open_agent = event.agent
                elif isinstance(event, SandboxEnded):
                    open_agent = None
                await self._write(s, event, gatherer)
        except asyncio.CancelledError:
            cut = "stopped"
            raise
        finally:
            if open_agent is not None:
                await asyncio.shield(self._write_sandbox_event(s, SandboxEnded(open_agent, None, cut)))
            await gatherer.close()

    async def _write(self, s: SessionNow, event: TurnEvent, gatherer: TextGatherer) -> None:
        """A piece of the answer is published, never stored; any other event first publishes the pieces that wait."""
        if isinstance(event, AgentWriting):
            await gatherer.add(event.text)
            return
        await gatherer.flush()
        if isinstance(event, (SandboxStarted, SandboxEnded)):
            await self._write_sandbox_event(s, event)
            return
        if isinstance(event, TurnEnded):
            await self._note(s, event.event, event.reason, end_session=event.end_session)
            return
        async with self.sessions() as db:
            if isinstance(event, AgentSaid):
                await store.write_said(db, s, event)
            elif isinstance(event, ToolAnswered):
                await store.write_answered(db, s, event)
        await self._changed(s)

    async def _write_sandbox_event(self, s: SessionNow, event: SandboxStarted | SandboxEnded) -> None:
        async with self.sessions() as db:
            await store.write_sandbox_event(db, s, event)

    async def _note(self, s: SessionNow, event: str, reason: str | None = None, *, end_session: bool = False) -> None:
        async with self.sessions() as db:
            await store.write_note(db, s, event, reason, end_session=end_session)
        await self._changed(s)

    async def _changed(self, s: SessionNow) -> None:
        if self._live is not None:
            await self._live.changed(s.id)
