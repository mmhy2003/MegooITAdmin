"""The routes under /api/secrets: an Owner manages every secret, and a group's Manage secrets holder the secrets of
that group; platform secrets are for Owners only. No route returns a value, not even in a 422."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response

from app.access.deps import CurrentAccess, require_secret_manager
from app.audit import audited
from app.auth.deps import CurrentUser
from app.core.db import DbSession
from app.core.routes import NoInputRoute
from app.vault import actions, secrets
from app.vault.deps import scope_of_new_secret, scope_of_secret, secret_in
from app.vault.schemas import SecretIn, SecretOut, SecretPatch, ServersIn, UsagePageOut, ValueIn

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


@router.patch(
    "/{secret_id}",
    dependencies=[Depends(require_secret_manager(scope=scope_of_secret)), audited(actions.SECRET_CHANGED)],
)
async def update_secret(
    secret_id: UUID, body: SecretPatch, request: Request, db: DbSession, user: CurrentUser
) -> SecretOut:
    return await secrets.update_secret(db, request, user, secret_id, body)


@router.put(
    "/{secret_id}/value",
    dependencies=[Depends(require_secret_manager(scope=scope_of_secret)), audited(actions.SECRET_ROTATED)],
)
async def rotate_secret(
    secret_id: UUID, body: ValueIn, request: Request, db: DbSession, user: CurrentUser
) -> SecretOut:
    return await secrets.rotate_secret(db, request, user, secret_id, body)


@router.put(
    "/{secret_id}/servers",
    dependencies=[Depends(require_secret_manager(scope=scope_of_secret)), audited(actions.SECRET_GRANTS_CHANGED)],
)
async def set_servers(
    secret_id: UUID, body: ServersIn, request: Request, db: DbSession, user: CurrentUser, access: CurrentAccess
) -> SecretOut:
    return await secrets.set_servers(db, request, user, access, secret_id, body)


@router.delete(
    "/{secret_id}",
    status_code=204,
    dependencies=[Depends(require_secret_manager(scope=scope_of_secret)), audited(actions.SECRET_DELETED)],
)
async def delete_secret(secret_id: UUID, request: Request, db: DbSession, user: CurrentUser) -> Response:
    await secrets.delete_secret(db, request, user, secret_id)
    return Response(status_code=204)


@router.get("/{secret_id}/usage", dependencies=[Depends(require_secret_manager(scope=scope_of_secret))])
async def usage(secret_id: UUID, db: DbSession, page: int = Query(1, ge=1)) -> UsagePageOut:
    return await secrets.usage_page(db, secret_id, page)
