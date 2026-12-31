"""The routes under /api/kb: a group's Owner and Admins write its entries, Owners alone write platform entries, and
everyone who sees a group reads its entries. A 422 never echoes what was sent: a body may hold a secret before it is
redacted."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.deps import CurrentAccess, require_kb_manager, require_kb_reader
from app.access.permissions import Access
from app.audit import audited, source_of
from app.auth.deps import CurrentUser
from app.auth.models import User
from app.core.db import DbSession
from app.core.routes import NoInputRoute
from app.kb import actions, service
from app.kb.deps import entry_in, scope_of_entry, scope_of_new_entry
from app.kb.schemas import (
    EntryChange,
    EntryDetailOut,
    EntryIn,
    EntryOut,
    EntryPageOut,
    EntryType,
    RestoreIn,
    ReviewOut,
    SavedOut,
    VerifyIn,
    VersionDetailOut,
    VersionOut,
)

router = APIRouter(prefix="/kb", tags=["knowledge base"], route_class=NoInputRoute)

reader = Depends(require_kb_reader(scope=scope_of_entry))
manager = Depends(require_kb_manager(scope=scope_of_entry))

DETAIL_ALONE = set(EntryDetailOut.model_fields) - set(EntryOut.model_fields)


def author_of(request: Request, user: User, access: Access) -> service.PersonAuthor:
    return service.PersonAuthor(user=user, access=access, source=source_of(request, auth_method="password", mfa=True))


async def saved_out(db: AsyncSession, access: Access, saved: service.Saved) -> SavedOut:
    detail = await service.read_entry(db, access, saved.entry.id)
    return SavedOut(**detail.model_dump(), markers=saved.markers)


@router.get("/entries")
async def list_entries(
    db: DbSession,
    access: CurrentAccess,
    q: Annotated[str | None, Query(max_length=200)] = None,
    type: EntryType | None = None,
    state: Literal["verified", "unreviewed", "stale"] | None = None,
    group: UUID | None = None,
    server: UUID | None = None,
    tag: Annotated[str | None, Query(max_length=200)] = None,
    page: Annotated[int, Query(ge=1)] = 1,
) -> EntryPageOut:
    # No guard: the list holds only the entries the person reads.
    filters = service.EntryFilters(q=q, type=type, state=state, group=group, server=server, tag=tag)
    return await service.list_entries(db, access, filters, page)


@router.get("/review")
async def review_queue(db: DbSession, access: CurrentAccess) -> ReviewOut:
    # No guard: the queue holds only the entries of the groups the person manages.
    return await service.review_queue(db, access)


@router.post(
    "/entries",
    status_code=201,
    dependencies=[Depends(require_kb_manager(scope=scope_of_new_entry)), audited(actions.KB_ENTRY_CREATED)],
)
async def create_entry(
    body: Annotated[EntryIn, Depends(entry_in)],
    request: Request,
    db: DbSession,
    user: CurrentUser,
    access: CurrentAccess,
) -> SavedOut:
    draft = service.Draft(title=body.title, body=body.body, tags=body.tags, server_ids=body.server_ids)
    author = author_of(request, user, access)
    saved = await service.create(db, author, body.group_id, body.type, draft, promoted_from=body.promoted_from)
    return await saved_out(db, access, saved)


@router.get("/entries/{entry_id}", dependencies=[reader])
async def read_entry(entry_id: UUID, db: DbSession, access: CurrentAccess) -> EntryDetailOut:
    return await service.read_entry(db, access, entry_id)


@router.put("/entries/{entry_id}", dependencies=[manager, audited(actions.KB_ENTRY_CHANGED)])
async def change_entry(
    entry_id: UUID, body: EntryChange, request: Request, db: DbSession, user: CurrentUser, access: CurrentAccess
) -> SavedOut:
    draft = service.Draft(title=body.title, body=body.body, tags=body.tags, server_ids=body.server_ids)
    saved = await service.change(db, author_of(request, user, access), entry_id, draft, body.base_version)
    return await saved_out(db, access, saved)


@router.post("/entries/{entry_id}/verify", dependencies=[manager, audited(actions.KB_ENTRY_VERIFIED)])
async def verify_entry(
    entry_id: UUID, body: VerifyIn, request: Request, db: DbSession, user: CurrentUser, access: CurrentAccess
) -> EntryOut:
    await service.verify(db, author_of(request, user, access), entry_id, body.version)
    detail = await service.read_entry(db, access, entry_id)
    return EntryOut(**detail.model_dump(exclude=DETAIL_ALONE))


@router.post("/entries/{entry_id}/restore", dependencies=[manager, audited(actions.KB_ENTRY_RESTORED)])
async def restore_entry(
    entry_id: UUID, body: RestoreIn, request: Request, db: DbSession, user: CurrentUser, access: CurrentAccess
) -> SavedOut:
    author = author_of(request, user, access)
    saved = await service.restore(db, author, entry_id, body.version, body.base_version)
    return await saved_out(db, access, saved)


@router.delete(
    "/entries/{entry_id}", status_code=204, dependencies=[manager, audited(actions.KB_ENTRY_DELETED)]
)
async def delete_entry(
    entry_id: UUID, request: Request, db: DbSession, user: CurrentUser, access: CurrentAccess
) -> Response:
    await service.delete(db, author_of(request, user, access), entry_id)
    return Response(status_code=204)


@router.get("/entries/{entry_id}/versions", dependencies=[reader])
async def list_versions(entry_id: UUID, db: DbSession, access: CurrentAccess) -> list[VersionOut]:
    return await service.list_versions(db, access, entry_id)


@router.get("/entries/{entry_id}/versions/{number}", dependencies=[reader])
async def read_version(entry_id: UUID, number: int, db: DbSession, access: CurrentAccess) -> VersionDetailOut:
    return await service.read_version(db, access, entry_id, number)
