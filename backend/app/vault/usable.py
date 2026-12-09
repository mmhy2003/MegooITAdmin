"""Whether named secrets may be injected on one server. Opens nothing: the executor and the gateway call it."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.vault.models import Secret, SecretGrant


async def usable_secrets(db: AsyncSession, server_id: UUID, asked: Sequence[str]) -> tuple[str | None, list[Secret]]:
    """The secrets asked for, in request order, or the reason one of them may not be used here."""
    rows = await db.scalars(select(Secret).where(func.lower(Secret.name).in_([n.lower() for n in asked])))
    by_key = {secret.name.lower(): secret for secret in rows}
    if any(name.lower() not in by_key for name in asked):
        return "unknown_secret", []
    secrets = [by_key[name.lower()] for name in asked]
    if any(secret.env_var is None for secret in secrets):
        return "secret_not_exportable", []
    if len({secret.env_var for secret in secrets}) != len(secrets):
        return "duplicate_env_var", []
    allowed = set(
        await db.scalars(
            select(SecretGrant.secret_id).where(
                SecretGrant.server_id == server_id, SecretGrant.secret_id.in_([s.id for s in secrets])
            )
        )
    )
    if any(secret.id not in allowed for secret in secrets):
        return "secret_not_allowed", []
    return None, secrets
