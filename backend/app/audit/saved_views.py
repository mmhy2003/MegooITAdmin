"""The Audit views people save, between the routes and the table: how one is saved, listed, replaced and deleted.

A saved view is the filters of one Audit page view under a name. A private view is its owner's alone; a shared view
is listed to everyone, and never widens anyone's scope: the filters are read through the reader's own scope.
"""

from typing import Any
from uuid import UUID

from fastapi import HTTPException, Request
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.permissions import Access
from app.audit import actions
from app.audit.events import Target, changes
from app.audit.models import AuditSavedView
from app.audit.schemas import SavedViewIn, SavedViewOut
from app.audit.writer import record
from app.auth.models import User
from app.auth.service import actor_of, auth_event
from app.core.db import flush_unique

MAX_VIEWS = 100


def _fields(view: AuditSavedView) -> dict[str, Any]:
    """The fields an event compares, as stored."""
    return {"name": view.name, "shared": view.shared, "view": view.view, "filters": view.filters}


def _out(view: AuditSavedView, owner_name: str, user: User, access: Access) -> SavedViewOut:
    is_mine = view.owner_id == user.id
    return SavedViewOut(
        id=view.id,
        name=view.name,
        shared=view.shared,
        owner_name=owner_name,
        is_mine=is_mine,
        can_edit=is_mine or access.is_owner,
        view=view.view,
        filters=view.filters,
        updated_at=view.updated_at,
    )


async def _check_name(db: AsyncSession, owner_id: UUID, name: str, view_id: UUID | None = None) -> None:
    """Another view of the owner by that name, without regard to case: 409 view_name_taken."""
    clash = select(AuditSavedView.id).where(
        AuditSavedView.owner_id == owner_id, func.lower(AuditSavedView.name) == name.lower()
    )
    if view_id is not None:
        clash = clash.where(AuditSavedView.id != view_id)
    if await db.scalar(clash) is not None:
        raise HTTPException(409, "view_name_taken")


async def _editable(db: AsyncSession, user: User, access: Access, view_id: UUID) -> tuple[AuditSavedView, str]:
    """The view, locked until the commit, and its owner's name. A missing view or another's private one: 404
    not_found; another's shared view, unless the person is the Owner: 403 forbidden."""
    row = (
        await db.execute(
            select(AuditSavedView, User.name)
            .join(User, User.id == AuditSavedView.owner_id)
            .where(AuditSavedView.id == view_id)
            .with_for_update(of=AuditSavedView)
        )
    ).first()
    if row is None:
        raise HTTPException(404, "not_found")
    view, owner_name = row
    if view.owner_id != user.id:
        if not view.shared:
            raise HTTPException(404, "not_found")
        if not access.is_owner:
            raise HTTPException(403, "forbidden")
    return view, owner_name


def _event(request: Request, user: User, action: str, view: AuditSavedView, change: dict[str, Any] | None):
    return auth_event(
        request,
        action,
        actor_of(user),
        mfa=True,
        target=Target(type="audit_view", id=str(view.id), name=view.name),
        change=change,
    )


async def list_views(db: AsyncSession, access: Access, user: User) -> list[SavedViewOut]:
    """The person's own views and every shared view, by name without regard to case."""
    query = (
        select(AuditSavedView, User.name)
        .join(User, User.id == AuditSavedView.owner_id)
        .where(or_(AuditSavedView.owner_id == user.id, AuditSavedView.shared))
        .order_by(func.lower(AuditSavedView.name), AuditSavedView.id)
    )
    return [_out(view, name, user, access) for view, name in (await db.execute(query)).all()]


async def create_view(
    db: AsyncSession, request: Request, user: User, access: Access, body: SavedViewIn
) -> SavedViewOut:
    """Saves a view of the person. MAX_VIEWS already: 409 too_many_views; a name of theirs without regard to case:
    409 view_name_taken."""
    # The person's row, locked until the commit, so two saves cannot pass the count together.
    await db.execute(select(User.id).where(User.id == user.id).with_for_update())
    count = select(func.count()).select_from(AuditSavedView).where(AuditSavedView.owner_id == user.id)
    if await db.scalar(count) >= MAX_VIEWS:
        raise HTTPException(409, "too_many_views")
    await _check_name(db, user.id, body.name)
    view = AuditSavedView(owner_id=user.id, name=body.name, shared=body.shared, view=body.view, filters=body.filters)
    db.add(view)
    await flush_unique(db, "audit_saved_views_owner_id_name_key", "view_name_taken")
    await db.refresh(view)
    # record() last: it holds the audit chain lock until the commit.
    await record(db, _event(request, user, actions.AUDIT_VIEW_CREATED, view, changes({}, _fields(view))))
    return _out(view, user.name, user, access)


async def update_view(
    db: AsyncSession, request: Request, user: User, access: Access, view_id: UUID, body: SavedViewIn
) -> SavedViewOut:
    """Replaces the four fields of a view the person may change. Nothing differs: 409 no_change. The name is unique
    among the views of the view's owner, who may not be the person."""
    view, owner_name = await _editable(db, user, access, view_id)
    after = {"name": body.name, "shared": body.shared, "view": body.view, "filters": body.filters}
    changed = changes(_fields(view), after)
    if changed is None:
        raise HTTPException(409, "no_change")
    await _check_name(db, view.owner_id, body.name, view.id)
    for field, value in after.items():
        setattr(view, field, value)
    view.updated_at = func.now()
    await flush_unique(db, "audit_saved_views_owner_id_name_key", "view_name_taken")
    await db.refresh(view)
    # record() last: it holds the audit chain lock until the commit.
    await record(db, _event(request, user, actions.AUDIT_VIEW_UPDATED, view, changed))
    return _out(view, owner_name, user, access)


async def delete_view(db: AsyncSession, request: Request, user: User, access: Access, view_id: UUID) -> None:
    """Deletes a view the person may change."""
    view, _ = await _editable(db, user, access, view_id)
    change = changes(_fields(view), {})
    await db.delete(view)
    await db.flush()
    # record() last: it holds the audit chain lock until the commit.
    await record(db, _event(request, user, actions.AUDIT_VIEW_DELETED, view, change))
