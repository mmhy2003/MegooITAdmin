"""The routes under /api/decision-model: the Owner reads and changes the decision model's settings, and tests the
model with a sample command."""

from fastapi import APIRouter, Depends, Request

from app.access.deps import require_owner
from app.audit import audited
from app.auth.deps import CurrentUser
from app.core.db import DbSession
from app.decision import actions, service
from app.decision.schemas import DecisionModelIn, DecisionModelOut, DecisionTestOut

router = APIRouter(prefix="/decision-model")


@router.get("", dependencies=[Depends(require_owner)])
async def get_decision_model(db: DbSession) -> DecisionModelOut:
    return await service.get_settings(db)


@router.put("", dependencies=[Depends(require_owner), audited(actions.DECISION_MODEL_CHANGED)])
async def put_decision_model(
    body: DecisionModelIn, request: Request, db: DbSession, user: CurrentUser
) -> DecisionModelOut:
    # `user` is the Owner who changes the settings.
    return await service.put_settings(db, request, user, body)


@router.post("/test", dependencies=[Depends(require_owner), audited(actions.DECISION_MODEL_TESTED)])
async def test_decision_model(request: Request, db: DbSession, user: CurrentUser) -> DecisionTestOut:
    return await service.test_model(db, request, user)
