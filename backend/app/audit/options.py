"""What the Audit page's filter pickers offer, cut to the reader: the people, servers, groups and tags they may see,
and the actions, agent profiles and models of the events they may see. It reads names, not events, so it is not a
search and records nothing."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import ColumnElement, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.models import RoleGrant
from app.access.permissions import Access, GroupRole
from app.audit import reading
from app.audit.catalog import CATEGORIES, OTHER, SYSTEM_COMPONENTS
from app.audit.models import AuditEvent
from app.audit.schemas import AuditOptions, CategoryOption, NamedOption, ServerOption
from app.auth.models import User
from app.inventory.models import Server, ServerGroup, ServerTag

RECENT = timedelta(days=90)


async def options(db: AsyncSession, access: Access) -> AuditOptions:
    since = datetime.now(UTC) - RECENT
    seen = (reading.scope(access), AuditEvent.time >= since)

    async def distinct(column: ColumnElement[str | None], *where: ColumnElement[bool]) -> list[str]:
        query = select(column).where(*seen, *where, column.is_not(None)).distinct().order_by(column)
        return list((await db.execute(query)).scalars())

    agent = AuditEvent.actor_type == "agent"
    groups = access.visible_group_ids()
    in_groups = true() if groups is None else ServerGroup.id.in_(groups)
    on_servers = true() if groups is None else Server.server_group_id.in_(groups)

    people = select(User.id, User.name)
    if access.platform_role is None:
        admin_groups = [gid for gid, grant in access.groups.items() if grant.role == GroupRole.ADMIN]
        granted = select(RoleGrant.user_id).where(RoleGrant.server_group_id.in_(admin_groups))
        people = people.where((User.id == access.user_id) | User.id.in_(granted))
    servers = select(Server.id, Server.name, Server.server_group_id).where(on_servers)
    tags = (
        select(ServerTag.tag).join(Server, Server.id == ServerTag.server_id).where(on_servers).distinct()
    ).order_by(ServerTag.tag)

    return AuditOptions(
        people=[
            NamedOption(id=str(id), name=name) for id, name in await db.execute(people.order_by(User.name, User.id))
        ],
        profiles=await distinct(AuditEvent.actor_details["profile"].astext, agent),
        models=await distinct(AuditEvent.actor_details["model"].astext, agent),
        systems=list(SYSTEM_COMPONENTS),
        categories=[CategoryOption(key=c.key, label=c.label) for c in (*CATEGORIES, OTHER)],
        actions=await distinct(AuditEvent.action),
        servers=[
            ServerOption(id=str(id), name=name, group_id=str(group_id))
            for id, name, group_id in await db.execute(servers.order_by(Server.name, Server.id))
        ],
        groups=[
            NamedOption(id=str(id), name=name)
            for id, name in await db.execute(
                select(ServerGroup.id, ServerGroup.name).where(in_groups).order_by(ServerGroup.name, ServerGroup.id)
            )
        ],
        tags=list((await db.execute(tags)).scalars()),
    )
