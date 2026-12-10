"""The executor's HTTP app: the door for executions behind the token, and a health route. It is not part of app.main,
and it serves no documentation."""

import logging
import socket

from fastapi import Depends, FastAPI, HTTPException, Request
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.core.db import SessionLocal
from app.executor.auth import check_token_setting, require_token
from app.executor.basis import NOT_APPROVED
from app.executor.schemas import ExecutionRequest, ExecutionResult
from app.executor.service import ExecutionFailed, Executor
from app.vault.crypto import MasterKey

logger = logging.getLogger("app.executor")


def exec_address(database_url: str) -> str:
    """The executor's own address on the network that reaches the database: the one it listens on. A UDP connect sends
    nothing; it only picks the route."""
    url = make_url(database_url)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect((url.host, url.port or 5432))
        return probe.getsockname()[0]


def vault_address(host: str) -> str:
    """The executor's own address on the vault network, the one the vault door listens on: its alias there resolved,
    as the callers resolve it."""
    return socket.gethostbyname(host)


def create_app(
    settings: Settings | None = None,
    *,
    sessions: async_sessionmaker[AsyncSession] | None = None,
    private_half: MasterKey,
) -> FastAPI:
    settings = settings or get_settings()
    check_token_setting(settings)
    sessions = sessions or SessionLocal

    app = FastAPI(title="MegooITAdmin executor", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.state.sessions = sessions
    app.state.executor = Executor(sessions, private_half, settings)

    @app.post("/internal/executions", dependencies=[Depends(require_token)])
    async def execute(body: ExecutionRequest, request: Request) -> ExecutionResult:
        try:
            return await request.app.state.executor.execute(body)
        except ExecutionFailed as failed:
            if failed.reason == NOT_APPROVED:
                raise HTTPException(failed.status, {"reason": failed.reason, "why": failed.why}) from None
            raise HTTPException(failed.status, failed.reason) from None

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
