"""The routes under /api/secrets: an Owner manages every secret, and a group's Manage secrets holder the secrets of
that group; platform secrets are for Owners only. No route returns a value, not even in a 422."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request

from app.access.deps import CurrentAccess, require_secret_manager
from app.audit import audited
from app.auth.deps import CurrentUser
from app.core.db import DbSession
from app.core.routes import NoInputRoute
from app.vault import actions, secrets
from app.vault.deps import scope_of_new_secret, secret_in
from app.vault.schemas import SecretIn, SecretOut

router = APIRouter(prefix="/secrets", tags=["secrets"], route_class=NoInputRoute)


@router.get("")
async def list_secrets(db: DbSession, access: CurrentAccess) -> list[SecretOut]:
    # No guard: the list holds only the secrets the person manages.
    return await secrets.list_secrets(db, access)


@router.post(
    "",
    status_code=201,
    dependencies=[Depends(require_secret_manager(scope=scope_of_new_secret)), audited(actions.SECRET_CREATED)],
)
async def create_secret(
    body: Annotated[SecretIn, Depends(secret_in)],
    request: Request,
    db: DbSession,
    user: CurrentUser,
    access: CurrentAccess,
) -> SecretOut:
    return await secrets.create_secret(db, request, user, access, body)
