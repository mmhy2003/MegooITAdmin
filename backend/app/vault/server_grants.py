"""The secrets a server stops being allowed on when it moves to another group or is deleted, with their events."""

from fastapi import Request
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import Event
from app.auth.models import User
from app.auth.service import actor_of, auth_event
from app.inventory.models import Server
from app.vault import actions
from app.vault.models import Secret, SecretGrant
from app.vault.secrets import _context, _server_names, _target


async def release_server(
    db: AsyncSession, request: Request, user: User, server: Server, *, group_secrets_only: bool
) -> list[Event]:
    """Removes the server's secret_grants rows, of its group's secrets only on a move or of every secret on a
    deletion, and gives one secret.grants_changed per secret for the caller to record before its own events.
    Call it before the move or the deletion is flushed. The trigger of migration 0020 stays as the backstop."""
    query = select(SecretGrant, Secret).join(Secret, Secret.id == SecretGrant.secret_id)
    query = query.where(SecretGrant.server_id == server.id)
    if group_secrets_only:
        query = query.where(Secret.server_group_id.is_not(None))
    # The secrets are locked, as set_servers locks them: the API role may not lock secret_grants rows.
    rows = (await db.execute(query.with_for_update(of=Secret).order_by(func.lower(Secret.name)))).all()
    befores = [(await _server_names(db, secret.id))[1] for _, secret in rows]
    if rows:
        await db.execute(delete(SecretGrant).where(SecretGrant.id.in_([grant.id for grant, _ in rows])))
    reason = "server_moved" if group_secrets_only else "server_deleted"
    events = []
    for (_, secret), before in zip(rows, befores, strict=True):
        after = list(before)
        after.remove(server.name)
        events.append(
            auth_event(
                request,
                actions.SECRET_GRANTS_CHANGED,
                actor_of(user),
                mfa=True,
                target=_target(secret),
                change={"servers": {"before": before, "after": after}},
                detail={"added": [], "removed": [str(server.id)], "reason": reason},
                context=_context(secret),
            )
        )
    return events
