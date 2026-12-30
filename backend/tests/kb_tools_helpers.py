"""Shared helpers of the knowledge base tools' tests: the gateway served with a small inventory, the vault door as the
gateway may use it and a stub embedding model, off until model_on(), and entries written as the backend writes them."""

from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import pytest
from conftest import owner_session
from embedding_stub import EmbeddingStub
from gateway_helpers import Inventory, call, gateway_settings, make_inventory, mcp_client, running
from kb_helpers import agent_author, draft, make_summary, person_author, save_as
from sqlalchemy import func, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from vault_door_helpers import GATEWAY_TOKEN, caller_door, vault_app

from app.auth.models import User
from app.core.db import SessionLocal
from app.embedding.models import EmbeddingModelSettings
from app.gateway.main import create_app
from app.gateway.passage_loop import PassageLoop
from app.kb import service
from app.kb.models import KbEntry
from app.vault.door import VaultDoor, use_door
from app.vault.sealing import EMBEDDING_MODEL_ROW, seal_value

EMBEDDING_KEY = b"embedding-key-of-the-kb-tools"  # a throwaway


@dataclass(frozen=True)
class KbWorld:
    url: str
    inventory: Inventory
    stub: EmbeddingStub
    gateway_door: VaultDoor
    backend_door: VaultDoor
    sessions: async_sessionmaker[AsyncSession]  # as the gateway's role

    async def write_entry(
        self, group_id: UUID | None, *, type: str = "runbook", by_agent: bool = False, **over: Any
    ) -> KbEntry:
        """A new entry of the group (a platform entry when None), saved by the Owner, or by an agent of theirs and so
        unreviewed. `over` replaces fields of the draft."""
        async with SessionLocal() as db:
            owner = await db.get(User, self.inventory.owner)
        author = await (agent_author(owner) if by_agent else person_author(owner))
        use_door(self.backend_door)
        try:
            return (await save_as(author, service.create, group_id, type, draft(**over))).entry
        finally:
            use_door(self.gateway_door)

    async def write_summary(self, person: UUID, touched: Iterable[UUID] = (), **over: Any) -> KbEntry:
        """The interaction summary of a new session of the person, which touched the groups, as the backend writes it.
        `over` replaces fields of the draft."""
        async with SessionLocal() as db:
            user = await db.get(User, person)
        use_door(self.backend_door)
        try:
            return await make_summary(user, touched, **over)
        finally:
            use_door(self.gateway_door)

    async def fill(self) -> int:
        """One pass of the gateway's loop: makes the entries ready, and returns how many became so."""
        return await PassageLoop(self.sessions).run_pass()

    async def call(self, token: str, name: str, arguments: dict[str, Any]) -> tuple[bool, Any]:
        """Calls the tool over MCP with the session token."""
        async with mcp_client(self.url, token) as session:
            return await call(session, name, arguments)


async def model_on(stub: EmbeddingStub) -> None:
    """Switches the embedding model on at the stub, with a sealed key, as the Owner's save does."""
    async with owner_session() as session:
        await session.execute(
            update(EmbeddingModelSettings)
            .where(EmbeddingModelSettings.id == 1)
            .values(
                enabled=True,
                model="openai/embed-stub",
                api_base=stub.url,
                api_key=await seal_value(session, "embedding-key", EMBEDDING_MODEL_ROW, EMBEDDING_KEY),
                key_changed_at=func.now(),
                updated_at=func.now(),
            )
        )
        await session.commit()


@pytest.fixture
async def kb_world(vault_door, clean_embedding_model, executor_sessions, gateway_sessions) -> AsyncIterator[KbWorld]:
    inventory = await make_inventory()
    app = vault_app(executor_sessions)
    backend, gateway = caller_door(app), caller_door(app, GATEWAY_TOKEN)
    async with EmbeddingStub() as stub, running(create_app(gateway_settings(), sessions=gateway_sessions)) as url:
        use_door(gateway)  # vault_door puts the settings' door back
        yield KbWorld(url, inventory, stub, gateway, backend, gateway_sessions)
