"""The routes under /api/embedding-model: the Owner reads and changes the embedding model's settings, and tests the
model with a sample text."""

from fastapi import APIRouter, Depends, Request

from app.access.deps import require_owner
from app.audit import audited
from app.auth.deps import CurrentUser
from app.core.db import DbSession
from app.embedding import actions, service
from app.embedding.schemas import EmbeddingModelIn, EmbeddingModelOut, EmbeddingTestOut

router = APIRouter(prefix="/embedding-model")


@router.get("", dependencies=[Depends(require_owner)])
async def get_embedding_model(db: DbSession) -> EmbeddingModelOut:
    return await service.get_settings(db)


@router.put("", dependencies=[Depends(require_owner), audited(actions.EMBEDDING_MODEL_CHANGED)])
async def put_embedding_model(
    body: EmbeddingModelIn, request: Request, db: DbSession, user: CurrentUser
) -> EmbeddingModelOut:
    # `user` is the Owner who changes the settings.
    return await service.put_settings(db, request, user, body)


@router.post("/test", dependencies=[Depends(require_owner), audited(actions.EMBEDDING_MODEL_TESTED)])
async def test_embedding_model(request: Request, db: DbSession, user: CurrentUser) -> EmbeddingTestOut:
    return await service.test_model(db, request, user)
