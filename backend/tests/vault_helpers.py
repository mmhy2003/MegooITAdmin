"""Shared helpers of the vault tests: server groups, servers, secrets and master keys, inserted as the owner."""

from uuid import UUID

from conftest import owner_session
from sqlalchemy import text

from app.vault.crypto import ALGORITHM, MasterKey, generate_master_key


async def make_group(name: str) -> UUID:
    """Inserts a server group as the owner and returns its ID."""
    async with owner_session() as session:
        group = (
            await session.execute(
                text("INSERT INTO server_groups (id, name) VALUES (gen_random_uuid(), :name) RETURNING id"),
                {"name": name},
            )
        ).scalar_one()
        await session.commit()
    return group


async def make_server(group_id: UUID, name: str) -> UUID:
    """Inserts a server of the group as the owner and returns its ID."""
    async with owner_session() as session:
        server = (
            await session.execute(
                text(
                    "INSERT INTO servers (id, server_group_id, name, address, port, os)"
                    " VALUES (gen_random_uuid(), :group, :name, '10.0.0.40', 22, 'linux') RETURNING id"
                ),
                {"group": group_id, "name": name},
            )
        ).scalar_one()
        await session.commit()
    return server


async def make_secret(
    name: str, group_id: UUID | None = None, type: str = "password", env_var: str | None = None
) -> UUID:
    """Inserts a secret without a value as the owner and returns its ID: a platform secret when group_id is None."""
    async with owner_session() as session:
        secret = (
            await session.execute(
                text(
                    "INSERT INTO secrets (id, server_group_id, name, type, env_var)"
                    " VALUES (gen_random_uuid(), :group, :name, :type, :env_var) RETURNING id"
                ),
                {"group": group_id, "name": name, "type": type, "env_var": env_var},
            )
        ).scalar_one()
        await session.commit()
    return secret


async def register_test_key() -> MasterKey:
    """Generates a master key, inserts its public half as the active vault_keys row as the owner, and returns it. A key
    already active (the vault_door fixture's) is retired first."""
    key = generate_master_key()
    async with owner_session() as session:
        await session.execute(text("UPDATE vault_keys SET retired_at = now() WHERE retired_at IS NULL"))
        await session.execute(
            text("INSERT INTO vault_keys (id, algorithm, public_key) VALUES (gen_random_uuid(), :alg, :key)"),
            {"alg": ALGORITHM, "key": key.public_half()},
        )
        await session.commit()
    return key
