"""GET /api/search: one ranked list of what the person may open. Nothing about a search is stored, and a failure logs
Meilisearch's code alone, never the text."""

import asyncio
import logging
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request

from app.access.deps import CurrentAccess
from app.core.config import get_settings
from app.core.db import DbSession
from app.core.routes import NoInputRoute
from app.search.client import Meili, MeiliError, MeiliUnavailable
from app.search.query import request_of
from app.search.results import answer_of, fresh_marks, nothing
from app.search.schemas import SearchIn, SearchOut

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/search", tags=["search"], route_class=NoInputRoute)
SECONDS = 3.0  # the longest a search waits for Meilisearch


def search_client(request: Request) -> Meili | None:
    """The app's one client, made at the first search: a new one each time would load the TLS certificates again. None
    without Meilisearch's settings."""
    state, settings = request.app.state, get_settings()
    if getattr(state, "meili", None) is None:
        if not settings.meili_url or not settings.meili_key:
            return None
        state.meili = Meili(settings.meili_url, settings.meili_key, timeout=SECONDS)
    return state.meili


async def close_search_client(app: FastAPI) -> None:
    meili = getattr(app.state, "meili", None)
    if meili is not None:
        await meili.close()


@router.get("")
async def search(
    db: DbSession,
    access: CurrentAccess,
    asked: Annotated[SearchIn, Query()],
    meili: Annotated[Meili | None, Depends(search_client)],
) -> SearchOut:
    # No guard: the grant filter leaves only what the person may open.
    await db.commit()  # the rights are read: no connection is held while Meilisearch works
    marks = fresh_marks()
    request = request_of(access, asked, marks)
    if request is None:
        return nothing(asked)
    try:
        if meili is None:
            raise MeiliUnavailable("not_configured")
        async with asyncio.timeout(SECONDS):
            found = await meili.multi_search(request)
    except (MeiliError, TimeoutError) as error:
        code = error.code if isinstance(error, MeiliError) else "timeout"
        logger.warning("Meilisearch did not answer a search: %s", code)
        raise HTTPException(503, "search_unavailable") from None
    return answer_of(found, asked, marks)
