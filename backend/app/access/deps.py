"""The route dependencies that say who may call a route: require_owner, require_owner_or_auditor, require_grant,
require_any_grant, require_group_visible, require_group_admin, require_secret_manager, require_kb_manager and
require_kb_reader.

Each refusal is recorded as access.denied in a transaction of its own, then raised, so the request's rollback
keeps the event. Each guard carries an `access_requirement` attribute, read by tests/security/routes.py."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from types import MappingProxyType
from typing import Annotated, NoReturn
from uuid import UUID

from fastapi import Depends, HTTPException, Request
from fastapi.routing import iter_route_contexts
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.actions import ACCESS_DENIED
from app.access.models import RoleGrant
from app.access.permissions import Access, GroupGrant, GroupRole, Permission, PlatformRole
from app.audit import Event, Result, Target, record_alone, source_of
from app.auth.deps import CurrentUser
from app.auth.models import User
from app.auth.service import actor_of
from app.core.db import DbSession

FORBIDDEN = "forbidden"
NOT_FOUND = "not_found"


async def access_of(db: AsyncSession, user_id: UUID, platform_role: str | None) -> Access:
    """One query for the person's group roles (none for an Owner or an Auditor). The gateway calls it with the two
    columns it reads, never the whole users row."""
    groups: dict[UUID, GroupGrant] = {}
    if platform_role is None:
        for grant in await db.scalars(select(RoleGrant).where(RoleGrant.user_id == user_id)):
            permissions = frozenset(p for p in Permission if getattr(grant, p.value))
            groups[grant.server_group_id] = GroupGrant(role=GroupRole(grant.role), permissions=permissions)
    role = None if platform_role is None else PlatformRole(platform_role)
    return Access(user_id=user_id, platform_role=role, groups=MappingProxyType(groups))


async def load_access(db: AsyncSession, user: User) -> Access:
    return await access_of(db, user.id, user.platform_role)


async def current_access(db: DbSession, user: CurrentUser) -> Access:
    return await load_access(db, user)


CurrentAccess = Annotated[Access, Depends(current_access)]


def route_of(request: Request) -> str:
    """'POST /api/users': the method and the route's path template, never the address with IDs filled in.

    Since FastAPI 0.165 scope["route"] holds the route as declared in its router, without the prefixes of the
    routers it was included through, so the full template comes from the app's route contexts."""
    route = request.scope["route"]
    path = next(
        (context.path for context in iter_route_contexts(request.app.routes) if context.original_route is route),
        route.path_format,
    )
    return f"{request.method} {path}"


async def deny(
    request: Request, user: User, *, required: str, status: int, detail: str, group_id: UUID | None = None
) -> NoReturn:
    """Records access.denied with record_alone, so the request's rollback keeps it, then raises HTTPException.
    AuditChainBusy is not caught: a refusal without its event answers 500."""
    await record_alone(
        Event(
            action=ACCESS_DENIED,
            actor=actor_of(user),
            result=Result.FAILURE,
            target=Target(type="server_group", id=str(group_id)) if group_id is not None else None,
            result_detail={"required": required, "route": route_of(request)},
            source=source_of(request, auth_method="password", mfa=True),
        )
    )
    raise HTTPException(status, detail)


async def require_owner(request: Request, user: CurrentUser, access: CurrentAccess) -> Access:
    if not access.is_owner:
        await deny(request, user, required="owner", status=403, detail=FORBIDDEN)
    return access


require_owner.access_requirement = "owner"


async def require_owner_or_auditor(request: Request, user: CurrentUser, access: CurrentAccess) -> Access:
    """The person must hold a platform role: Owner or Auditor, who read across every group."""
    if access.platform_role is None:
        await deny(request, user, required="owner_or_auditor", status=403, detail=FORBIDDEN)
    return access


require_owner_or_auditor.access_requirement = "owner_or_auditor"


async def group_from_path(group_id: UUID) -> UUID:
    return group_id


GroupOf = Callable[..., Awaitable[UUID]]


def require_grant(permission: Permission, *, group: GroupOf = group_from_path):
    """A dependency: the person must see the request's group (else 404) and hold `permission` in it (else 403).
    `group` is a dependency that returns the group of the request's target; by default the path's group_id."""
    return require_any_grant(permission, group=group)


def require_any_grant(*permissions: Permission, group: GroupOf = group_from_path):
    """A dependency: the person must see the request's group (else 404) and hold one of `permissions` in it (else
    403). Its requirement names them joined by "|"."""
    required = "|".join(permission.value for permission in permissions)

    async def grant_guard(
        request: Request, user: CurrentUser, access: CurrentAccess, group_id: Annotated[UUID, Depends(group)]
    ) -> Access:
        if not access.sees(group_id):
            await deny(request, user, required=required, status=404, detail=NOT_FOUND, group_id=group_id)
        if not any(access.allows(permission, group_id) for permission in permissions):
            await deny(request, user, required=required, status=403, detail=FORBIDDEN, group_id=group_id)
        return access

    grant_guard.access_requirement = required
    return grant_guard


def require_group_visible(*, group: GroupOf = group_from_path):
    """A dependency: the person must see the request's group, else 404."""

    async def group_guard(
        request: Request, user: CurrentUser, access: CurrentAccess, group_id: Annotated[UUID, Depends(group)]
    ) -> Access:
        if not access.sees(group_id):
            await deny(request, user, required="group", status=404, detail=NOT_FOUND, group_id=group_id)
        return access

    group_guard.access_requirement = "group"
    return group_guard


def require_group_admin(*, group: GroupOf = group_from_path):
    """A dependency: the person must see the request's group (else 404) and manage it (else 403)."""

    async def admin_guard(
        request: Request, user: CurrentUser, access: CurrentAccess, group_id: Annotated[UUID, Depends(group)]
    ) -> Access:
        if not access.sees(group_id):
            await deny(request, user, required="admin", status=404, detail=NOT_FOUND, group_id=group_id)
        if not access.manages(group_id):
            await deny(request, user, required="admin", status=403, detail=FORBIDDEN, group_id=group_id)
        return access

    admin_guard.access_requirement = "admin"
    return admin_guard


@dataclass(frozen=True)
class SecretScope:
    """The group a secrets request acts in (None: a platform secret), and whether it names an existing secret."""

    group_id: UUID | None
    existing: bool


def require_secret_manager(*, scope: Callable[..., Awaitable[SecretScope]]):
    """A dependency: a group secret needs the group seen (else 404) and Manage secrets in it (else 403); a platform
    secret needs an Owner: anyone else gets 404 for an existing one, which they do not see, and 403 to create one."""
    required = Permission.MANAGE_SECRETS.value

    async def secret_guard(
        request: Request, user: CurrentUser, access: CurrentAccess, target: Annotated[SecretScope, Depends(scope)]
    ) -> Access:
        if target.group_id is None:
            if not access.is_owner:
                status, detail = (404, NOT_FOUND) if target.existing else (403, FORBIDDEN)
                await deny(request, user, required=required, status=status, detail=detail)
            return access
        if not access.sees(target.group_id):
            await deny(request, user, required=required, status=404, detail=NOT_FOUND, group_id=target.group_id)
        if not access.allows(Permission.MANAGE_SECRETS, target.group_id):
            await deny(request, user, required=required, status=403, detail=FORBIDDEN, group_id=target.group_id)
        return access

    secret_guard.access_requirement = required
    return secret_guard


@dataclass(frozen=True)
class KbScope:
    """The group a knowledge base request acts in (None: a platform entry), and whether it names an existing entry. An
    interaction summary has no group either: `reader_id` is the person who reads it beside Owners and Auditors."""

    group_id: UUID | None
    existing: bool
    summary: bool = False
    reader_id: UUID | None = None


def require_kb_manager(*, scope: Callable[..., Awaitable[KbScope]]):
    """A dependency: a group's entry needs the group seen (else 404) and managed (else 403); a platform entry needs an
    Owner: anyone else gets 404 for an existing one, which they read but may not write, and 403 to create one."""
    required = "kb_manager"

    async def kb_manager_guard(
        request: Request, user: CurrentUser, access: CurrentAccess, target: Annotated[KbScope, Depends(scope)]
    ) -> Access:
        if target.group_id is None:
            if not access.is_owner:
                status, detail = (404, NOT_FOUND) if target.existing else (403, FORBIDDEN)
                await deny(request, user, required=required, status=status, detail=detail)
            return access
        if not access.sees(target.group_id):
            await deny(request, user, required=required, status=404, detail=NOT_FOUND, group_id=target.group_id)
        if not access.manages(target.group_id):
            await deny(request, user, required=required, status=403, detail=FORBIDDEN, group_id=target.group_id)
        return access

    kb_manager_guard.access_requirement = required
    return kb_manager_guard


def require_kb_reader(*, scope: Callable[..., Awaitable[KbScope]]):
    """A dependency: a group's entry needs the group seen, else 404; everyone signed in reads a platform entry. An
    interaction summary needs its reader or a platform role, else 404."""
    required = "kb_reader"

    async def kb_reader_guard(
        request: Request, user: CurrentUser, access: CurrentAccess, target: Annotated[KbScope, Depends(scope)]
    ) -> Access:
        if target.summary:
            if access.platform_role is None and target.reader_id != access.user_id:
                await deny(request, user, required=required, status=404, detail=NOT_FOUND)
            return access
        if target.group_id is not None and not access.sees(target.group_id):
            await deny(request, user, required=required, status=404, detail=NOT_FOUND, group_id=target.group_id)
        return access

    kb_reader_guard.access_requirement = required
    return kb_reader_guard
