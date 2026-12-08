"""Every named secret against every target server, before a command is proposed.

The gateway's role cannot read secret_values, so this opens nothing. run_command (the next task) is its first caller.
The tool rows of secret_grants are not read yet."""

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.vault.usable import usable_secrets


@dataclass(frozen=True)
class SecretRefusal:
    reason: str
    server_id: UUID


async def check_secrets(db: AsyncSession, names: Sequence[str], server_ids: Sequence[UUID]) -> SecretRefusal | None:
    """The first reason a named secret may not be used, with its server, in the servers' order; None when all may."""
    if not names:
        return None
    for server_id in server_ids:
        reason, _ = await usable_secrets(db, server_id, names)
        if reason is not None:
            return SecretRefusal(reason, server_id)
    return None
