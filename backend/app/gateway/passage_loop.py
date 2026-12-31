"""The gateway's loop that keeps the knowledge base's passages ready: it splits each entry's current body, has the
embedding model embed the passages, and stores them. One loop runs per gateway process (__main__).

A model that cannot be reached stops the pass; the reason and the next try are saved for the Settings page. An entry
the model refuses waits by itself and is sent again after the entries that did not fail, so it neither blocks the
others nor is sent again every few seconds. A model that is too slow or answers an error stops the pass too, but the
entry may be the cause, a long one for instance: it waits like a refused one, so the next pass starts with the others.
Nothing here logs a title, a body or an exception's text."""

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import and_, delete, exists, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth import clock
from app.embedding.client import EmbeddingFailed
from app.embedding.models import EmbeddingModelSettings
from app.gateway.embedding import Embedder, EmbeddingModels
from app.kb import service
from app.kb.models import KbEntry, KbPassage, KbVersion
from app.kb.passages import split

logger = logging.getLogger("app.gateway")

EVERY_SECONDS = 5
FIRST_WAIT = timedelta(seconds=30)
LONGEST_WAIT = timedelta(minutes=5)
PASS_ENTRIES = 50
BATCH = 32  # passages of one request
EMBED_SECONDS = 30.0
REFUSALS = 3  # this many entries refused in a row stop the pass
OF_THE_ENTRY = frozenset({"refused", "out_of_shape"})
MAYBE_OF_THE_ENTRY = frozenset({"too_slow", "provider_error"})  # or the model is down: the pass stops as well


@dataclass(frozen=True)
class _Failed:
    """An entry's version the model refused or failed on, why, and when it is sent again."""

    version: int
    reason: str
    wait: timedelta
    until: datetime


class PassageLoop:
    """The loop with its waits, which it keeps in memory: the stopped pass's, and each failed entry's. A settings
    change clears them."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession], models: EmbeddingModels | None = None) -> None:
        self._sessions = sessions
        self._models = models or EmbeddingModels(sessions)
        self._settings_at: datetime | None = None
        self._wait = FIRST_WAIT
        self._failed: dict[UUID, _Failed] = {}

    async def run(self) -> None:
        while True:
            try:
                await self.run_pass()
            except Exception as error:
                logger.warning("the passage loop's pass failed: %s", type(error).__name__)
            await asyncio.sleep(EVERY_SECONDS)

    async def run_pass(self) -> int:
        """Prepares the entries that are not ready, and returns how many became ready."""
        s = EmbeddingModelSettings
        async with self._sessions() as db:
            state = (
                await db.execute(
                    select(s.enabled, s.updated_at, s.generation, s.retry_at, s.last_failure).where(s.id == 1)
                )
            ).one()
        if state.updated_at != self._settings_at:
            self._settings_at, self._wait = state.updated_at, FIRST_WAIT
            self._failed.clear()
        if not state.enabled or (state.retry_at is not None and state.retry_at > clock.now()):
            return 0
        ready, in_a_row, reason = 0, 0, None
        for entry_id, version in await self._waiting(state.generation):
            try:
                model = await self._models.model_now()
                if model is None or model.updated_at != state.updated_at:
                    return ready  # the settings changed: the next pass reads them
                ready += await self._prepare(model, entry_id)
            except EmbeddingFailed as failed:
                reason = failed.reason
                if reason in OF_THE_ENTRY | MAYBE_OF_THE_ENTRY:
                    self._skip(entry_id, version, reason)
                    in_a_row += 1
                if reason not in OF_THE_ENTRY or in_a_row == REFUSALS:
                    await self._save(state.updated_at, reason, clock.now() + self._wait)
                    self._wait = min(self._wait * 2, LONGEST_WAIT)
                    logger.warning("the passage loop stopped its pass reason=%s", reason)
                    return ready
            else:
                in_a_row = 0
                self._failed.pop(entry_id, None)
        if reason is not None:
            await self._save(state.updated_at, reason, None)
        elif state.last_failure is not None and state.last_failure not in {f.reason for f in self._failed.values()}:
            # An entry's failure stays saved while the entry waits; a model that works again clears any other.
            await self._save(state.updated_at, None, None)
        self._wait = FIRST_WAIT
        return ready

    async def _waiting(self, generation: int) -> list[tuple[UUID, int]]:
        """The entries to prepare now with their current versions: oldest update first, then the failed ones whose
        wait is over, longest over first. With the failed ones first, a few of them would stop every pass before the
        others. An entry without a body has nothing to prepare."""
        prepared = exists().where(
            KbPassage.entry_id == KbEntry.id,
            KbPassage.version == KbEntry.current_version,
            KbPassage.generation == generation,
        )
        query = (
            select(KbEntry.id, KbEntry.current_version)
            .where(service.has_notes(), ~prepared)
            .order_by(KbEntry.updated_at, KbEntry.id)
        )
        async with self._sessions() as db:
            rows = [tuple(row) for row in await db.execute(query)]
        current = dict(rows)
        self._failed = {k: f for k, f in self._failed.items() if current.get(k) == f.version}
        now = clock.now()
        due = [row for row in rows if row[0] not in self._failed]
        again = [row for row in rows if row[0] in self._failed and self._failed[row[0]].until <= now]
        again.sort(key=lambda row: self._failed[row[0]].until)
        return (due + again)[:PASS_ENTRIES]

    def _skip(self, entry_id: UUID, version: int, reason: str) -> None:
        before = self._failed.get(entry_id)
        wait = FIRST_WAIT if before is None else min(before.wait * 2, LONGEST_WAIT)
        self._failed[entry_id] = _Failed(version, reason, wait, clock.now() + wait)

    async def _prepare(self, model: Embedder, entry_id: UUID) -> bool:
        """Embeds the entry's current version and stores its passages. No transaction is open while the model works. A
        version or a generation that changed meanwhile throws the result away."""
        current = select(KbVersion.number, KbVersion.title, KbVersion.body).join(
            KbEntry, and_(KbEntry.id == KbVersion.entry_id, KbEntry.current_version == KbVersion.number)
        )
        async with self._sessions() as db:
            version = (await db.execute(current.where(KbEntry.id == entry_id))).one_or_none()
        if version is None:
            return False
        spans = split(version.body)
        texts = [f"{version.title}\n\n{version.body[start:end]}" for start, end in spans]
        numbers: list[list[float]] = []
        for at in range(0, len(texts), BATCH):
            numbers += await model.embed(texts[at : at + BATCH], EMBED_SECONDS)
        if len({len(vector) for vector in numbers}) != 1:
            raise EmbeddingFailed("out_of_shape")
        async with self._sessions() as db:
            locked = select(KbEntry.current_version).where(KbEntry.id == entry_id).with_for_update()
            settings = select(EmbeddingModelSettings.generation).where(EmbeddingModelSettings.id == 1)
            if await db.scalar(locked) != version.number or await db.scalar(settings) != model.generation:
                return False
            await db.execute(delete(KbPassage).where(KbPassage.entry_id == entry_id))
            db.add_all(
                KbPassage(
                    entry_id=entry_id,
                    number=number,
                    version=version.number,
                    generation=model.generation,
                    start_at=start,
                    end_at=end,
                    embedding=vector,
                )
                for number, ((start, end), vector) in enumerate(zip(spans, numbers, strict=True), start=1)
            )
            await db.commit()
        return True

    async def _save(self, settings_at: datetime, reason: str | None, retry_at: datetime | None) -> None:
        """Saves the loop's state, unless the settings changed since the pass read them: a save clears it."""
        s = EmbeddingModelSettings
        at = None if reason is None else clock.now()
        async with self._sessions() as db:
            await db.execute(
                update(s)
                .where(s.id == 1, s.updated_at == settings_at)
                .values(last_failure=reason, last_failure_at=at, retry_at=retry_at)
                .execution_options(synchronize_session=False)
            )
            await db.commit()
