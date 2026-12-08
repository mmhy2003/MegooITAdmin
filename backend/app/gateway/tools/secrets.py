"""list_secrets: the secrets allowed on at least one server the person sees, each with those servers. A secret without
an environment variable is left out: it cannot be injected. The tool rows of secret_grants are not read yet.

Only names, descriptions, types and environment variables: the gateway's role cannot read secret_values, and nothing
here asks for them. An Operator, or an Admin without Manage secrets, so learns names and descriptions that the Secrets
page does not show them (accepted in the design)."""

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import RiskClass
from app.gateway.dispatch import ToolResult, ToolSpec
from app.gateway.identity import Identity
from app.gateway.tools.servers import Args, ServerRef, resolve_server
from app.inventory.models import Server
from app.vault.models import Secret, SecretGrant


class ListSecretsArgs(Args):
    server: ServerRef | None = None


async def list_secrets(db: AsyncSession, identity: Identity, args: ListSecretsArgs, now: datetime) -> ToolResult:
    server = None if args.server is None else await resolve_server(db, identity.access, args.server)
    servers = func.array_agg(aggregate_order_by(Server.name, func.lower(Server.name), Server.name))
    query = (
        select(Secret.name, Secret.description, Secret.type, Secret.env_var, servers)
        .join(SecretGrant, SecretGrant.secret_id == Secret.id)
        .join(Server, Server.id == SecretGrant.server_id)
        .where(Secret.env_var.is_not(None))
        .group_by(Secret.id)
        .order_by(func.lower(Secret.name))
    )
    visible = identity.access.visible_group_ids()
    if visible is not None:
        query = query.where(Server.server_group_id.in_(visible))
    if server is not None:
        query = query.where(Server.id == server.id)
    secrets = [
        {"name": name, "description": description, "type": type_, "env_var": env_var, "servers": list(names)}
        for name, description, type_, env_var, names in (await db.execute(query)).all()
    ]
    return ToolResult(answer={"secrets": secrets}, counts={"secrets": len(secrets)}, server=server)


LIST_SECRETS = ToolSpec(
    name="list_secrets",
    description=(
        "Lists the secrets you may name in a command, never their values: each with its type, the environment "
        "variable to write and the servers it is allowed on, optionally for one server named by its name or ID."
    ),
    arguments=ListSecretsArgs,
    risk_class=RiskClass.PLATFORM_READ,
    run=list_secrets,
)
