"""Builds indexes beside the live ones, a page at a time, and swaps them in, so search goes on meanwhile. One step does
one piece of work. Between two steps the outbox writes each change to both indexes (`beside`), so a page, read and
written within one step, never replaces a newer document."""

import asyncio
import logging
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from time import monotonic
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.audit import record
from app.indexer import documents
from app.indexer.outbox import VAULT_UNAVAILABLE
from app.search.actions import reindexed
from app.search.client import Meili, MeiliError, MeiliMissing, MeiliRefused, MeiliUnavailable, TaskFailed
from app.search.indexes import INDEXES, Index, next_name
from app.search.models import SearchIndex, SearchOutbox, SearchRebuild
from app.vault.crypto import VaultError

logger = logging.getLogger("app.indexer")
PAGE = 500
GIVE_UP = 600.0  # seconds without Meilisearch or the vault door
SWAP_WITHIN = 60.0  # seconds a swap may take to show
SWAP_NOT_APPLIED = "swap_not_applied"


@dataclass
class Build:
    id: UUID
    reason: str
    asked_by: str
    indexes: tuple[str, ...]
    began: datetime  # built_at of the finished indexes
    queue: list[tuple[str, str | None]]  # (entity, the last ID written)
    answered: float  # monotonic() of the last step that got through
    created: dict[str, str] = field(default_factory=dict)  # index -> createdAt of its _next, once all are prepared
    progress: dict[str, list[int]] = field(default_factory=dict)  # index -> [written, total]
    swap_sent: bool = False


class _NotApplied(Exception):
    """The live indexes are not the ones that were built."""


class Rebuilder:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], meili: Meili) -> None:
        self._sessions = sessions
        self._meili = meili
        self._build: Build | None = None

    @property
    def beside(self) -> frozenset[str]:
        """The indexes being built now: the outbox writes each change to them too."""
        return frozenset(self._build.indexes) if self._build else frozenset()

    async def resume(self) -> None:
        """At the start: a rebuild that was cut short begins again, as nothing knows which pages it had written."""
        async with self._sessions.begin() as db:
            await db.execute(
                update(SearchRebuild)
                .where(SearchRebuild.state == "running")
                .values(state="waiting", started_at=None, progress={})
            )

    async def ensure_live(self) -> None:
        """Creates each live index that is missing. It has to run before the outbox writes: Meilisearch would create
        an unknown index by itself, without settings, and searches with a filter would then fail."""
        await self._create({name: index for name, index in INDEXES.items() if await self._meili.index(name) is None})

    async def check(self) -> None:
        """Asks for a rebuild of each live index that is not the one the indexer built with today's settings."""
        await self.ensure_live()
        created = dict(zip(INDEXES, await self._created_at(INDEXES), strict=True))
        async with self._sessions() as db:
            kept = {row.name: row for row in await db.scalars(select(SearchIndex))}
        needed: dict[str, list[str]] = {}
        for name, index in INDEXES.items():
            row = kept.get(name)
            if row is None:
                needed.setdefault("first_start", []).append(name)
            elif row.settings_version != index.version:
                needed.setdefault("settings_changed", []).append(name)
            elif row.index_created_at != created[name]:  # a wiped volume, or a swap that was undone
                needed.setdefault("drift", []).append(name)
        for reason, names in needed.items():
            await self.ask(reason, names)

    async def ask(self, reason: str, indexes: Iterable[str]) -> None:
        """Asks for a rebuild of those indexes that no waiting or running request covers."""
        async with self._sessions.begin() as db:
            covered = set()
            for names in await db.scalars(
                select(SearchRebuild.indexes).where(SearchRebuild.state.in_(("waiting", "running")))
            ):
                covered.update(names)
            wanted = set(indexes) - covered
            if wanted:
                names = [name for name in INDEXES if name in wanted]
                db.add(SearchRebuild(asked_by="indexer", reason=reason, indexes=names))

    async def step(self) -> bool:
        """One piece of work. False when there is nothing to do, or when nothing answers: the build then waits."""
        if self._build is None:
            self._build = await self._take()
        build = self._build
        if build is None:
            return False
        try:
            if not build.created:
                await self._prepare(build)
            elif build.queue:
                await self._write_page(build)
            else:
                await self._finish(build)
        except (MeiliUnavailable, VaultError) as error:
            if monotonic() - build.answered < GIVE_UP:
                return False
            await self._fail(build, error.code if isinstance(error, MeiliUnavailable) else VAULT_UNAVAILABLE)
        except (TaskFailed, MeiliRefused, MeiliMissing) as error:
            await self._fail(build, error.code)
        except _NotApplied:
            await self._fail(build, SWAP_NOT_APPLIED)
        build.answered = monotonic()
        return True

    async def _take(self) -> Build | None:
        """The oldest waiting request, now running."""
        oldest = (
            select(SearchRebuild.id)
            .where(SearchRebuild.state == "waiting")
            .order_by(SearchRebuild.asked_at, SearchRebuild.id)
            .limit(1)
            .scalar_subquery()
        )
        async with self._sessions.begin() as db:
            row = (
                await db.execute(
                    update(SearchRebuild)
                    .where(SearchRebuild.id == oldest)
                    .values(state="running", started_at=func.now())
                    .returning(
                        SearchRebuild.id, SearchRebuild.reason, SearchRebuild.asked_by, SearchRebuild.indexes,
                        SearchRebuild.started_at,
                    )
                )
            ).one_or_none()
        if row is None:
            return None
        queue = [(entity, None) for entity, index in documents.INDEX_OF.items() if index in row.indexes]
        return Build(row.id, row.reason, row.asked_by, tuple(row.indexes), row.started_at, queue, monotonic())

    async def _prepare(self, build: Build) -> None:
        """Empty _next indexes with the settings from code. What an earlier build left behind goes first."""
        await self._drop(build)
        await self._create({next_name(name): INDEXES[name] for name in build.indexes})
        created = await self._created_at([next_name(name) for name in build.indexes])
        async with self._sessions.begin() as db:
            progress = {name: [0, await documents.count(db, name, build.began)] for name in build.indexes}
            await self._save(db, build, progress=progress)
        build.progress = progress
        build.created = dict(zip(build.indexes, created, strict=True))

    async def _create(self, wanted: dict[str, Index]) -> None:
        """Creates an empty index under each name, with its settings from code."""
        tasks = []
        for name, index in wanted.items():
            tasks.append(await self._meili.create_index(name))
            tasks.append(await self._meili.set_settings(name, index.settings()))
        for task in tasks:
            await self._meili.wait(task)

    async def _write_page(self, build: Build) -> None:
        """The next page of the first entity in the queue."""
        entity, after = build.queue[0]
        index = documents.INDEX_OF[entity]
        async with self._sessions() as db:
            ids = await documents.page(db, entity, after, PAGE, build.began)
            drafts = await documents.build(db, entity, ids, build.began) if ids else {}
        docs = await documents.finished(list(drafts.values()))
        refused = await self._write(next_name(index), docs) if docs else []

        written, total = build.progress[index]
        progress = {**build.progress, index: [written + len(docs) - len(refused), total]}
        async with self._sessions.begin() as db:
            db.add_all(SearchOutbox(entity=entity, entity_id=item) for item in refused)
            await self._save(db, build, progress=progress)
        for item in refused:
            logger.warning("Left out of the rebuild, will be tried again: %s %s", entity, item)
        build.progress = progress
        if len(ids) < PAGE:
            build.queue.pop(0)
        else:
            build.queue[0] = (entity, ids[-1])

    async def _write(self, name: str, docs: list[dict]) -> list[str]:
        """Writes the documents together, or one by one when Meilisearch does not take them so. The IDs it refused."""
        try:
            await self._meili.wait(await self._meili.write(name, docs))
            return []
        except (TaskFailed, MeiliRefused):
            pass
        refused = []
        for doc in docs:
            try:
                await self._meili.wait(await self._meili.write(name, [doc]))
            except (TaskFailed, MeiliRefused):
                refused.append(doc["id"])
        return refused

    async def _finish(self, build: Build) -> None:
        """Swaps every pair in one request, and keeps the new state once the live indexes are the ones built here."""
        if not build.swap_sent:
            # Sent twice, it would swap the old indexes back: when the answer is lost, the creation times tell.
            build.swap_sent = True
            try:
                await self._meili.swap([(name, next_name(name)) for name in build.indexes])
            except MeiliUnavailable:
                logger.warning("The answer to a swap of indexes was lost")
        await self._swapped(build)

        counts = {name: await self._meili.count(name) for name in build.indexes}
        async with self._sessions.begin() as db:
            for name in build.indexes:
                state = {
                    "settings_version": INDEXES[name].version,
                    "built_at": build.began,
                    "documents": counts[name],
                    "index_created_at": build.created[name],
                }
                await db.execute(
                    insert(SearchIndex)
                    .values(name=name, **state)
                    .on_conflict_do_update(index_elements=[SearchIndex.name], set_=state)
                )
            await self._save(db, build, state="done", finished_at=func.now())
            await record(db, reindexed(build.reason, build.asked_by, counts))
        await self._end(build)

    async def _swapped(self, build: Build) -> None:
        """Waits until the live indexes have the creation times of the ones built here. Meilisearch does not show the
        task of a swap to a key of named indexes, so it cannot be waited for."""
        deadline = monotonic() + SWAP_WITHIN
        while await self._created_at(build.indexes) != list(build.created.values()):
            if monotonic() > deadline:
                raise _NotApplied
            await asyncio.sleep(0.05)

    async def _created_at(self, names: Iterable[str]) -> list[str | None]:
        return [(await self._meili.index(name) or {}).get("createdAt") for name in names]

    async def _fail(self, build: Build, error: str) -> None:
        """Ends the build. The live indexes stay as they are."""
        counts = {name: written for name, (written, _) in build.progress.items()}
        async with self._sessions.begin() as db:
            await self._save(db, build, state="failed", error=error, finished_at=func.now())
            await record(db, reindexed(build.reason, build.asked_by, counts, error))
        logger.warning("The rebuild of the search indexes failed: %s", error)
        await self._end(build)

    async def _end(self, build: Build) -> None:
        """Forgets the build and deletes its _next indexes: the old ones after a swap, unfinished ones otherwise."""
        self._build = None
        try:
            await self._drop(build)
        except MeiliError:  # whatever it is, the build has ended
            logger.warning("The indexes beside the live ones could not be deleted, the next rebuild does it")

    async def _drop(self, build: Build) -> None:
        """Deletes the _next indexes there are."""
        tasks = [
            await self._meili.delete_index(next_name(name))
            for name in build.indexes
            if await self._meili.index(next_name(name)) is not None
        ]
        for task in tasks:
            await self._meili.wait(task)

    async def _save(self, db: AsyncSession, build: Build, **values) -> None:
        await db.execute(update(SearchRebuild).where(SearchRebuild.id == build.id).values(**values))
