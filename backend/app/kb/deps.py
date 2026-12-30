"""The request dependencies of /api/kb: the body of a new entry, read once for the guard and the handler, and the scope
a request acts in, for require_kb_manager and require_kb_reader.

A guard dependency and a handler that both declared `body: EntryIn` would make FastAPI merge them into
{"body": {...}}; taking the body through entry_in keeps it flat, and the dependency cache reads it once."""

from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException
from sqlalchemy import select

from app.access.deps import NOT_FOUND, KbScope
from app.core.db import DbSession
from app.kb.models import KbEntry
from app.kb.schemas import EntryIn
from app.kb.service import SUMMARY


async def entry_in(body: EntryIn) -> EntryIn:
    """The body of POST /api/kb/entries, read once for the guard and the handler."""
    return body


async def scope_of_entry(entry_id: UUID, db: DbSession) -> KbScope:
    """The group of the path's entry, and who reads it when it is an interaction summary. An entry that does not exist
    answers 404."""
    query = select(KbEntry.server_group_id, KbEntry.type, KbEntry.reader_user_id).where(KbEntry.id == entry_id)
    row = (await db.execute(query)).first()
    if row is None:
        raise HTTPException(404, NOT_FOUND)
    return KbScope(
        group_id=row.server_group_id, existing=True, summary=row.type == SUMMARY, reader_id=row.reader_user_id
    )


async def scope_of_new_entry(body: Annotated[EntryIn, Depends(entry_in)]) -> KbScope:
    """The group an entry is created in: none for a platform entry."""
    return KbScope(group_id=body.group_id, existing=False)
