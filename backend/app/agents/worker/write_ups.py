"""The write-ups: after a session that changed something, the platform asks its agent once more, for a resolution. The
profile's own driver runs on the transcript with the platform's request at its end and a token that opens only the
knowledge base's tools, within limits of its own, under the session's turn lock.

How it ended is a state of the write-up's own row, with its audit event: nothing goes to the transcript, no text is
published, and the session is never ended. Without a model to ask it is skipped. Its tokens are kept as they are spent.
Nothing here logs a message, an answer or a key."""

import asyncio
import logging
from collections.abc import Callable
from contextlib import aclosing
from dataclasses import replace
from datetime import timedelta
from uuid import UUID

from sqlalchemy import Select, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.changed import write_up_owed
from app.agents.driver import (
    AgentDriver,
    AgentSaid,
    ProfileNow,
    SandboxEnded,
    SandboxStarted,
    Turn,
    TurnEnded,
    driver_for,
)
from app.agents.live import Live
from app.agents.models import AgentMessage, AgentSession, AgentWriteUp
from app.agents.transcript import owed_condition
from app.agents.worker import store
from app.agents.worker.lock import turn_lock
from app.agents.worker.runner import Transcript, provider_key
from app.agents.worker.store import SessionNow
from app.agents.write_up_request import with_request
from app.core.config import Settings
from app.gateway import tokens
from app.vault.crypto import VaultError
from app.vault.door import VaultDoor, door

logger = logging.getLogger(__name__)

# How long an open session must be quiet, and how long a failed write-up waits for its second attempt.
QUIET = timedelta(minutes=10)
RETRY_AFTER = timedelta(minutes=10)
MODEL_CALLS = 8
SECONDS = 300


def _due(session_id: UUID) -> Select:
    """Selects the session's ID when its write-up is due: owed, with no turn owed and none running, on a session that
    ended or is quiet, and not right after a failure. A session that ended before the upgrade gets none."""
    newest = select(func.max(AgentMessage.created_at)).where(AgentMessage.session_id == AgentSession.id)
    last = func.coalesce(newest.scalar_subquery(), AgentSession.started_at)
    in_the_way = exists().where(
        AgentWriteUp.session_id == AgentSession.id,
        or_(
            AgentWriteUp.state == "running",
            (AgentWriteUp.state == "failed") & (AgentWriteUp.finished_at > func.now() - RETRY_AFTER),
        ),
    )
    return select(AgentSession.id).where(
        AgentSession.id == session_id,
        AgentSession.summary_state != "none",
        or_(AgentSession.ended_at.is_not(None), last < func.now() - QUIET),
        write_up_owed(AgentSession.id),
        ~in_the_way,
        ~owed_condition(AgentSession.id),
    )


def _no_model(s: SessionNow, profile: ProfileNow | None, driver: AgentDriver | None, tokens_used: int) -> str | None:
    """Why there is no model to ask, or None when there is one."""
    if s.person_disabled:
        return "person_disabled"
    if profile is None:
        return "profile_deleted"
    if driver is None:
        return "backend_unavailable"
    if not profile.model:
        return "no_model"
    if profile.token_budget is not None and tokens_used >= profile.token_budget:
        return "token_budget"
    return None


class WriteUps:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        settings: Settings,
        *,
        vault: Callable[[], VaultDoor] = door,
        drivers: Callable[[str], AgentDriver | None] | None = None,
        live: Live | None = None,
    ) -> None:
        self.sessions = sessions
        self.settings = settings
        self._vault = vault
        self._drivers = drivers or (lambda backend: driver_for(backend, settings, sessions))
        self._live = live
        self._stopped: set[UUID] = set()

    async def write_up(self, session_id: UUID) -> None:
        """Runs the session's write-up when it is due. Returns at once when another holds the session's turn lock."""
        async with turn_lock(self.sessions, session_id) as taken:
            if taken:
                await self._write_up(session_id)

    async def _write_up(self, session_id: UUID) -> None:
        """Under the session's turn lock. Anything but a write is a state of the row; nothing goes to the
        transcript."""
        async with self.sessions() as db:
            if not await db.scalar(_due(session_id)):
                return  # a turn began, or another worker did it
            s = await store.read_session(db, session_id)
            profile = None if s.profile_id is None else await store.read_profile(db, s.profile_id)
            transcript = await store.read_transcript(db, session_id)
            input_tokens, output_tokens, _ = await store.read_totals(db, session_id)
            attempt = await store.next_attempt(db, session_id)
        tokens_used = input_tokens + output_tokens
        driver = None if profile is None else self._drivers(profile.backend)
        skipped = _no_model(s, profile, driver, tokens_used)
        async with self.sessions() as db:
            write_up = await store.begin_write_up(db, s, attempt)
        if skipped is not None:
            await self._finish(s, write_up, "skipped", skipped)
            return
        state, reason = "failed", "error"
        try:
            await self._changed(s)
            ended = await self._drive(s, profile, driver, transcript, tokens_used, write_up)
            state, reason = ("nothing_written", None) if ended is None else ("failed", ended.reason)
        except TimeoutError:
            reason = "timeout"
        except asyncio.CancelledError:
            state, reason = ("stopped", None) if session_id in self._stopped else ("failed", "interrupted")
            raise
        except Exception as error:
            logger.error("write-up failed session=%s (%s)", session_id, type(error).__name__)
        finally:
            # The row says done when a write was recorded, whatever ended the write-up afterwards.
            await asyncio.shield(self._finish(s, write_up, state, reason))

    async def _drive(
        self,
        s: SessionNow,
        profile: ProfileNow,
        driver: AgentDriver,
        transcript: Transcript,
        tokens_used: int,
        write_up: UUID,
    ) -> TurnEnded | None:
        """Runs the driver to its end and answers the note it ended with, if any. Its usage is added as it comes, so a
        write-up that is cut short keeps its tokens. Raises TimeoutError after SECONDS."""
        try:
            key = await provider_key(self._vault, profile)
        except VaultError:
            return TurnEnded("turn_failed", "vault_unavailable")
        turn = Turn(
            session_id=s.id,
            profile=replace(profile, timeout_seconds=SECONDS),
            provider_key=key,
            transcript=with_request(transcript),
            gateway_url=self.settings.gateway_url,
            session_token=tokens.make(self.settings.gateway_session_key or "", s.id, "write_up"),
            tokens_used=tokens_used,
            model_timeout=float(self.settings.agent_model_timeout_seconds),
            max_model_calls=MODEL_CALLS,
        )
        ended: TurnEnded | None = None
        open_agent: str | None = None
        cut = "error"  # the sandbox's end when the driver stops short of it
        try:
            async with asyncio.timeout(SECONDS), aclosing(driver.run_turn(turn)) as items:
                async for event in items:
                    if isinstance(event, AgentSaid):
                        async with self.sessions() as db:
                            await store.add_write_up_usage(db, write_up, event)
                    elif isinstance(event, (SandboxStarted, SandboxEnded)):
                        open_agent = event.agent if isinstance(event, SandboxStarted) else None
                        await self._write_sandbox_event(s, event)
                    elif isinstance(event, TurnEnded):
                        ended = event
        except TimeoutError:
            cut = "timeout"
            raise
        except asyncio.CancelledError:
            cut = "stopped"
            raise
        finally:
            if open_agent is not None:
                await asyncio.shield(self._write_sandbox_event(s, SandboxEnded(open_agent, None, cut)))
        return ended

    async def _write_sandbox_event(self, s: SessionNow, event: SandboxStarted | SandboxEnded) -> None:
        async with self.sessions() as db:
            await store.write_sandbox_event(db, s, event)

    async def _finish(self, s: SessionNow, write_up: UUID, state: str, reason: str | None) -> None:
        async with self.sessions() as db:
            await store.finish_write_up(db, s, write_up, state, reason)
        await self._changed(s)

    async def _changed(self, s: SessionNow) -> None:
        if self._live is not None:
            await self._live.changed(s.id)
