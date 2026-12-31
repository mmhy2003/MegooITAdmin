"""Takes due outbox rows, writes the items they name as they are now, and marks a row done only once Meilisearch has
done it."""

from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import Row, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.indexer import documents
from app.search.client import Meili
from app.search.indexes import next_name
from app.search.models import EXPANDING

BATCH = 500

_DUE = text(
    "SELECT id, entity, entity_id, hide_first FROM search_outbox"
    " WHERE done_at IS NULL AND next_try_at <= now() ORDER BY id LIMIT :limit"
)
_DONE = text("UPDATE search_outbox SET done_at = now(), task_uid = :task, last_error = NULL WHERE id = ANY(:ids)")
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
        for row in due:
            if row.entity not in EXPANDING:
                rows[row.entity, row.entity_id].append(row.id)
        drafts = await self._drafts(list(rows))
        docs = dict(zip(drafts, await documents.finished(list(drafts.values())), strict=True))

        indexes: dict[str, list[Item]] = defaultdict(list)
        for item in rows:
            indexes[documents.INDEX_OF[item[0]]].append(item)
        for index, items in indexes.items():
            written = [docs[item] for item in items if item in docs]
            gone = [item[1] for item in items if item not in docs]
            task = await self._send(index, written, gone, beside)
            async with self._sessions.begin() as db:
                await db.execute(_DONE, {"task": task, "ids": [i for item in items for i in rows[item]]})
        return len(due)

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
