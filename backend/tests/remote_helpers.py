"""Shared helpers of the terminal tests: a server's terminal accounts, a group's policy, the session rows and the
source of a signed-in browser."""

from uuid import UUID

from conftest import owner_session
from sqlalchemy import select, update

from app.audit import Source
from app.core.db import SessionLocal
from app.inventory.models import Server, ServerGroup
from app.remote.models import RemoteSession
from app.remote.policy import SessionPolicy, apply_policy


async def set_accounts(server_id: UUID, accounts: list[str], username: str = "megoo") -> None:
    """Sets the server's terminal accounts, with `username` as its login account, without events."""
    async with SessionLocal() as db:
        settings = {"username": username, "terminal_accounts": accounts}
        await db.execute(update(Server).where(Server.id == server_id).values(connection_settings=settings))
        await db.commit()


async def set_policy(group_id: UUID, policy: SessionPolicy) -> None:
    """Replaces the group's remote access policy, without events."""
    async with SessionLocal() as db:
        group = await db.get(ServerGroup, group_id)
        apply_policy(group, policy)
        await db.commit()


async def session_rows() -> list[RemoteSession]:
    """Every remote_sessions row, oldest first, read as the owner."""
    async with owner_session() as session:
        query = select(RemoteSession).order_by(RemoteSession.started_at, RemoteSession.id)
        return list((await session.scalars(query)).all())


def a_source() -> Source:
    return Source(ip="127.0.0.1", auth_method="password", mfa=True)
