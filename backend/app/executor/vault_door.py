"""The executor's vault door: openings for the backend, the collector and the logs worker, each behind its own token,
and a health route. A second app of the executor's process, on the vault network. It serves no documentation, every
answer carries Cache-Control: no-store, and its logs name the caller, the kind and the outcome, never a value."""

import logging

import asyncssh
from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.core.db import SessionLocal
from app.executor.openings import OpeningFailed, Openings
from app.executor.vault_auth import caller_of, check_vault_tokens
from app.vault.crypto import MasterKey

logger = logging.getLogger("app.executor.vault")


class SshKeyOpened(BaseModel):
    model_config = ConfigDict(extra="forbid")

    private_key: str
    public_key: str


async def _open(request: Request, caller: str, kind: str, target_id=None) -> bytes:
    openings: Openings = request.app.state.openings
    try:
        await openings.require(request, caller, kind)
        return await openings.open(caller, kind, target_id)
    except OpeningFailed as failed:
        raise HTTPException(failed.status, failed.detail) from None


def create_vault_app(
    settings: Settings | None = None,
    *,
    sessions: async_sessionmaker[AsyncSession] | None = None,
    private_half: MasterKey,
) -> FastAPI:
    settings = settings or get_settings()
    check_vault_tokens(settings)
    sessions = sessions or SessionLocal

    app = FastAPI(title="MegooITAdmin vault door", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.state.sessions = sessions
    app.state.openings = Openings(sessions, private_half)

    @app.middleware("http")
    async def no_store(request: Request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.post("/internal/openings/ssh-key")
    async def ssh_key(request: Request, caller: str = Depends(caller_of)) -> SshKeyOpened:
        private = await _open(request, caller, "ssh-key")
        public = asyncssh.import_private_key(private).export_public_key("openssh").decode().strip()
        return SshKeyOpened(private_key=private.decode(), public_key=public)

    @app.get("/internal/health")
    async def health(request: Request) -> dict[str, str]:
        try:
            async with request.app.state.sessions() as session:
                await session.execute(text("SELECT 1"))
        except (SQLAlchemyError, OSError):
            logger.exception("health: the database could not be reached")
            raise HTTPException(503, "database_unavailable") from None
        return {"status": "ok"}

    return app
