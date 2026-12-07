"""The request dependencies of /api/secrets: the body, read once for the guard and the handler, and the scope a
request acts in, for require_secret_manager.

A guard dependency and a handler that both declared `body: SecretIn` would make FastAPI merge them into
{"body": {...}}; taking the body through secret_in keeps it flat, and the dependency cache reads it once."""

from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException
from sqlalchemy import select

from app.access.deps import NOT_FOUND, SecretScope
from app.core.db import DbSession
from app.vault.models import Secret
from app.vault.schemas import SecretIn


async def secret_in(body: SecretIn) -> SecretIn:
    """The body of POST /api/secrets, read once for the guard and the handler."""
    return body


async def scope_of_secret(secret_id: UUID, db: DbSession) -> SecretScope:
    """The group of the path's secret. A secret that does not exist answers 404."""
    row = (await db.execute(select(Secret.server_group_id).where(Secret.id == secret_id))).first()
    if row is None:
        raise HTTPException(404, NOT_FOUND)
    return SecretScope(group_id=row.server_group_id, existing=True)


async def scope_of_new_secret(body: Annotated[SecretIn, Depends(secret_in)]) -> SecretScope:
    """The group a secret is created in: none for a platform secret."""
    return SecretScope(group_id=body.group_id, existing=False)
