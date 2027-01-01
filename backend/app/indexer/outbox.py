"""Takes due outbox rows, writes the items they name as they are now, and marks a row done only once Meilisearch has
done it. A failure plans the next try: 2 seconds, doubling to 5 minutes, for as long as it takes."""

import logging
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import Row, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.indexer import documents
from app.search.client import Meili, MeiliRefused, MeiliUnavailable, TaskFailed
from app.search.indexes import INDEX_OF, next_name
from app.search.models import EXPANDING
from app.vault.crypto import VaultError

logger = logging.getLogger("app.indexer")
BATCH = 500
VAULT_UNAVAILABLE = "vault_unavailable"

_DUE = text(
    "SELECT id, entity, entity_id, hide_first FROM search_outbox"
    " WHERE done_at IS NULL AND next_try_at <= now() ORDER BY id LIMIT :limit"
)
_DONE = text("UPDATE search_outbox SET done_at = now(), task_uid = :task, last_error = NULL WHERE id = ANY(:ids)")
_RETRY = text(
    "UPDATE search_outbox SET attempts = attempts + 1, last_error = :error,"
    " next_try_at = now() + make_interval(secs => LEAST(2 * power(2, LEAST(attempts, 8)), 300))"
    " WHERE id = ANY(:ids)"
)
# What an expanding row stands for. INSERT ... SELECT: one statement, however many documents follow.
_EXPAND = {
    "server_and_linked": (
        "SELECT 'server', CAST(:id AS text), CAST(:hide AS boolean)",
        "SELECT 'kb_entry', entry_id::text, false FROM kb_entry_servers WHERE server_id = CAST(:id AS uuid)",
        "SELECT DISTINCT 'proposal', tool_call_id::text, CAST(:hide AS boolean) FROM approvals"
        " WHERE server_id = CAST(:id AS uuid)",
    ),
    "group_and_servers": (
        "SELECT 'server_group', CAST(:id AS text), false",
        "SELECT 'server', id::text, false FROM servers WHERE server_group_id = CAST(:id AS uuid)",
    ),
    "proposal_and_session": (
        "SELECT 'proposal', CAST(:id AS text), false",
        "SELECT 'agent_session', session_id::text, false FROM tool_calls WHERE id = CAST(:id AS uuid)",
    ),
}
Item = tuple[str, str]  # entity, ID


@dataclass(frozen=True)
class _Batch:
    """What one drain works on. An item is written when it has a document and deleted when it has none."""

    rows: dict[Item, list[int]]
    docs: dict[Item, dict]
    hidden: set[Item]  # its change takes rights away: better no document than the old one
    closed: set[Item]  # it should have a document, but the vault door did not answer
    beside: frozenset[str]

    def ids(self, items: Iterable[Item]) -> list[int]:
        return [row for item in items for row in self.rows[item]]


class Outbox:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], meili: Meili) -> None:
        self._sessions = sessions
        self._meili = meili

    async def drain(self, beside: frozenset[str] = frozenset()) -> int:
        """Works off up to BATCH due rows and returns how many it took. `beside` names the indexes that are being built
        beside the live ones now: they get the changes too."""
        async with self._sessions() as db:
            due = (await db.execute(_DUE, {"limit": BATCH})).all()
        if not due:
            return 0
        await self._expand([row for row in due if row.entity in EXPANDING])

        # By the rows read above only: a change made from here on has a row of its own, which stays.
        rows: dict[Item, list[int]] = defaultdict(list)
        hidden = set()
        for row in due:
            if row.entity not in EXPANDING:
                rows[row.entity, row.entity_id].append(row.id)
                if row.hide_first:
                    hidden.add((row.entity, row.entity_id))
        drafts = await self._drafts(list(rows))
        try:
            docs = dict(zip(drafts, await documents.finished(list(drafts.values())), strict=True))
        except VaultError:
            docs = {}
        batch = _Batch(rows, docs, hidden, drafts.keys() - docs.keys(), beside)

        await self._retry(batch, batch.closed - hidden, VAULT_UNAVAILABLE)
        indexes: dict[str, list[Item]] = defaultdict(list)
        for item in rows:
            if item not in batch.closed or item in hidden:
                indexes[INDEX_OF[item[0]]].append(item)
        for index, items in indexes.items():
            await self._work_off(batch, index, items)
        return len(due)

    async def _work_off(self, batch: _Batch, index: str, items: list[Item]) -> None:
        """An index's items together, or one by one when Meilisearch does not take them so: a bad one then holds only
        itself. Without an answer, those not worked off yet wait."""
        try:
            try:
                await self._put(batch, index, items)
            except (TaskFailed, MeiliRefused):
                while items:
                    await self._put_alone(batch, index, items[0])
                    items = items[1:]
        except MeiliUnavailable as error:
            await self._retry(batch, items, error.code)

    async def _put_alone(self, batch: _Batch, index: str, item: Item) -> None:
        try:
            await self._put(batch, index, [item])
        except (TaskFailed, MeiliRefused) as error:
            logger.warning("Not indexed, will be tried again: %s %s", *item)
            if item in batch.hidden and item in batch.docs:
                try:
                    await self._send(index, [], [item[1]], batch.beside)
                except (TaskFailed, MeiliRefused):
                    pass  # the next try deletes it again
            await self._retry(batch, [item], error.code)

    async def _put(self, batch: _Batch, index: str, items: list[Item]) -> None:
        """Writes and deletes the items, and marks their rows. One without its text stays due: it is only hidden."""
        written = [batch.docs[item] for item in items if item in batch.docs]
        gone = [item[1] for item in items if item not in batch.docs]
        task = await self._send(index, written, gone, batch.beside)
        done = [item for item in items if item not in batch.closed]
        async with self._sessions.begin() as db:
            await db.execute(_DONE, {"task": task, "ids": batch.ids(done)})
        await self._retry(batch, [item for item in items if item in batch.closed], VAULT_UNAVAILABLE)

    async def _retry(self, batch: _Batch, items: Iterable[Item], error: str) -> None:
        """Plans the next try of the items' rows."""
        ids = batch.ids(items)
        if ids:
            async with self._sessions.begin() as db:
                await db.execute(_RETRY, {"error": error, "ids": ids})

    async def _expand(self, due: Sequence[Row]) -> None:
        """Adds a row for each document that follows a change. The next drain takes them."""
        if not due:
            return
        async with self._sessions.begin() as db:
            for row in due:
                for followers in _EXPAND[row.entity]:
                    add = text(f"INSERT INTO search_outbox (entity, entity_id, hide_first) {followers}")
                    await db.execute(add, {"id": row.entity_id, "hide": row.hide_first})
            await db.execute(_DONE, {"task": None, "ids": [row.id for row in due]})

    async def _drafts(self, items: Sequence[Item]) -> dict[Item, documents.Draft]:
        """The drafts by item, read in a transaction begun after the rows were: an item that changed in between is
        built as it is now. An item without a draft is gone."""
        ids = defaultdict(list)
        for entity, item_id in items:
            ids[entity].append(item_id)
        now = datetime.now(UTC)
        drafts = {}
        async with self._sessions() as db:
            for entity, wanted in ids.items():
                for item_id, draft in (await documents.build(db, entity, wanted, now)).items():
                    drafts[entity, item_id] = draft
        return drafts

    async def _send(self, index: str, docs: list[dict], gone: list[str], beside: frozenset[str]) -> int:
        """Deletes and writes in the live index, and in the one built beside it, and waits. The last task's uid."""
        tasks = []
        for name in (index, next_name(index)) if index in beside else (index,):
            if gone:
                tasks.append(await self._meili.delete(name, gone))
            if docs:
                tasks.append(await self._meili.write(name, docs))
        for task in tasks:
            await self._meili.wait(task)
        return tasks[-1]
