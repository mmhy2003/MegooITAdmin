"""The platform watch: what the ACP driver reads from the database during a turn, so that no agent report decides a
limit or a link. Every WATCH_SECONDS, and before each row the driver writes, it reads the session's tool calls as the
gateway recorded them and its usage count as the relay counted it, in one database session. The turn's rows are those
made after the watch started; a pending row of the session, from this turn or an earlier one, means a proposal waits
for a person. Each tool call the agent reports takes one of the turn's rows that no call took yet: the oldest with the
same tool and the same arguments, else the oldest of the same tool, else none. A call under a name that maps to no
gateway tool (an agent's intent or title) takes the one such row with the same arguments, else none."""

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents import acp_names
from app.agents.models import PROPOSAL_TOOLS
from app.agents.worker import store
from app.agents.worker.store import ToolCallSeen

WATCH_SECONDS = 2.0


def match(rows: Sequence[ToolCallSeen], linked: set[UUID], tool: str, arguments: Any) -> UUID | None:
    """The oldest unlinked row with the same tool and the same arguments, else the oldest unlinked row of the same
    tool, else None. For a tool that is not the gateway's: the one unlinked row with the same arguments, else None."""
    if tool not in acp_names.GATEWAY_TOOLS:
        # A name that maps to no gateway tool (an intent, a title): the one unlinked row with these arguments, if one.
        same = [row for row in rows if row.id not in linked and row.arguments == arguments]
        return same[0].id if len(same) == 1 else None
    free = [row for row in rows if row.tool == tool and row.id not in linked]
    same = [row for row in free if row.arguments == arguments]
    chosen = same or free
    return chosen[0].id if chosen else None


class Watch:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], session_id: UUID, before: frozenset[UUID]) -> None:
        self._sessions = sessions
        self._session_id = session_id
        self._before = before
        self._linked: set[UUID] = set()
        self.rows: tuple[ToolCallSeen, ...] = ()
        self.pending = False
        self.proposals = 0
        self.usage = (0, 0)

    @classmethod
    async def start(cls, sessions: async_sessionmaker[AsyncSession], session_id: UUID) -> "Watch":
        """Reads and notes the rows the session already has: they belong to earlier turns."""
        async with sessions() as db:
            seen = await store.read_tool_calls(db, session_id)
            usage = await store.read_usage(db, session_id)
        watch = cls(sessions, session_id, frozenset(row.id for row in seen))
        watch._take(seen, usage)
        return watch

    async def refresh(self) -> None:
        """Reads the rows and the usage count again."""
        async with self._sessions() as db:
            seen = await store.read_tool_calls(db, self._session_id)
            usage = await store.read_usage(db, self._session_id)
        self._take(seen, usage)

    def link(self, tool: str, arguments: Any) -> UUID | None:
        """The turn's row for a tool call the agent reports, by match(); the row is not given again."""
        row_id = match(self.rows, self._linked, tool, arguments)
        if row_id is not None:
            self._linked.add(row_id)
        return row_id

    def _take(self, seen: tuple[ToolCallSeen, ...], usage: tuple[int, int]) -> None:
        self.rows = tuple(row for row in seen if row.id not in self._before)
        self.pending = any(row.state == "pending" for row in seen)
        self.proposals = sum(1 for row in self.rows if row.tool in PROPOSAL_TOOLS)
        self.usage = usage
