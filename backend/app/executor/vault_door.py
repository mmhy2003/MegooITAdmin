"""The executor's vault door: openings for the backend, the collector, the logs worker, the gateway and the agent
worker, each behind its own token, the backend's try of a server's command account with the commands key, which never
leaves, the backend's redaction of texts with the secrets allowed on a server, of a server group (which the gateway may
ask too) or of the whole vault, the backend's signature of an audit export manifest with the signing key, which never
leaves either, and a health route. A second app of the executor's process, on the vault network. It serves no
documentation, every answer carries Cache-Control: no-store, and its logs name the caller, the kind and the outcome,
never a value."""

import base64
import binascii
import logging
from typing import Annotated, Literal
from uuid import UUID

import asyncssh
from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.core.db import SessionLocal
from app.executor import audit
from app.executor.openings import GROUP_REDACTION, REDACTION, SIGNATURE, VAULT_REDACTION, OpeningFailed, Openings
from app.executor.vault_auth import caller_of, check_vault_tokens
from app.inventory.connection import ConnectionRefused, open_connection
from app.inventory.models import Server
from app.ssh import client
from app.ssh import keys as ssh_keys
from app.vault.crypto import MasterKey

logger = logging.getLogger("app.executor.vault")


class SshKeyOpened(BaseModel):
    model_config = ConfigDict(extra="forbid")

    private_key: str
    public_key: str


class DesktopPasswordAsked(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_id: UUID


class ChannelSecretAsked(BaseModel):
    model_config = ConfigDict(extra="forbid")

    channel_id: UUID


class RecordingKeyAsked(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: UUID


class AgentKeyAsked(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_profile_id: UUID


class TotpCheckAsked(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: UUID
    code: str = Field(min_length=1, max_length=16)
    pending: bool
    last_step: int | None


class CommandAccountCheckAsked(BaseModel):
    model_config = ConfigDict(extra="forbid")

    server_id: UUID


class RedactionAsked(BaseModel):
    """Texts to redact with the secrets of exactly one scope: a server, a server group or the whole vault."""

    model_config = ConfigDict(extra="forbid")

    server_id: UUID | None = None
    server_group_id: UUID | None = None
    vault: bool = False
    texts: list[Annotated[str, Field(max_length=65536)]] = Field(min_length=1, max_length=5)

    @model_validator(mode="after")
    def one_scope(self) -> "RedactionAsked":
        if [self.server_id is not None, self.server_group_id is not None, self.vault].count(True) != 1:
            raise ValueError("exactly one of server_id, server_group_id and vault")
        return self


class SignatureAsked(BaseModel):
    model_config = ConfigDict(extra="forbid")

    manifest: str = Field(max_length=87384)  # base64 of at most 64 KiB and one byte: parse refuses the byte


class PasswordOpened(BaseModel):
    model_config = ConfigDict(extra="forbid")

    password: str


class ChannelSecretOpened(BaseModel):
    model_config = ConfigDict(extra="forbid")

    secret: str  # the channel's secret parts, as the JSON text they were sealed as


class RecordingKeyOpened(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str  # base64


class KeyOpened(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str


class TotpChecked(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step: int | None


class Redacted(BaseModel):
    model_config = ConfigDict(extra="forbid")

    texts: list[str]
    markers: list[int]  # the markers written in each text


class Signed(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key_id: UUID
    signature: str  # base64 of the 64-byte Ed25519 signature


class CommandAccountChecked(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["not_run", "passed", "failed"]
    # Why it failed or did not run: key_refused, unreachable, host_key_changed, no_sudo, ssh_error, or what refused
    # the connection before it was tried.
    reason: str | None


async def _try_command_account(sessions: async_sessionmaker[AsyncSession], server_id: UUID) -> CommandAccountChecked:
    """Signs in as the server's command account with the commands key and runs `sudo -n true`. Nothing the server
    printed leaves: only the status and a fixed reason. 404 not_found for no such server."""
    async with sessions() as session:
        server = await session.scalar(select(Server).where(Server.id == server_id))
    if server is None:
        raise HTTPException(404, "not_found")
    account = server.connection_settings.get("command_account")
    if account is None:
        return CommandAccountChecked(status="not_run", reason=None)
    try:
        key = ssh_keys.commands_key()
        async with open_connection(server, actor=audit.EXECUTOR, source=None, username=account, key=key) as conn:
            result = await client.run_command(
                conn, ["sudo", "-n", "true"], timeout=client.COMMAND_TIMEOUT, max_output=1024
            )
    except ssh_keys.KeyNotReady:
        raise HTTPException(503, "commands_key_not_ready") from None
    except ConnectionRefused as refused:
        status = "failed" if refused.detail == "host_key_changed" else "not_run"
        return CommandAccountChecked(status=status, reason=refused.detail)
    except client.SshFailure as failure:
        return CommandAccountChecked(status="failed", reason=failure.reason)
    if result.exit_status != 0:
        return CommandAccountChecked(status="failed", reason="no_sudo")
    return CommandAccountChecked(status="passed", reason=None)


async def _open(request: Request, caller: str, kind: str, target_id: UUID | None = None) -> bytes:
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

    @app.post("/internal/openings/desktop-password")
    async def desktop_password(
        body: DesktopPasswordAsked, request: Request, caller: str = Depends(caller_of)
    ) -> PasswordOpened:
        password = await _open(request, caller, "desktop-password", body.account_id)
        return PasswordOpened(password=password.decode())

    @app.post("/internal/openings/channel-secret")
    async def channel_secret(
        body: ChannelSecretAsked, request: Request, caller: str = Depends(caller_of)
    ) -> ChannelSecretOpened:
        secret = await _open(request, caller, "channel-secret", body.channel_id)
        return ChannelSecretOpened(secret=secret.decode())

    @app.post("/internal/openings/email-password")
    async def email_password(request: Request, caller: str = Depends(caller_of)) -> PasswordOpened:
        password = await _open(request, caller, "email-password")
        return PasswordOpened(password=password.decode())

    @app.post("/internal/openings/recording-key")
    async def recording_key(
        body: RecordingKeyAsked, request: Request, caller: str = Depends(caller_of)
    ) -> RecordingKeyOpened:
        key = await _open(request, caller, "recording-key", body.session_id)
        return RecordingKeyOpened(key=base64.b64encode(key).decode())

    @app.post("/internal/openings/model-key")
    async def model_key(request: Request, caller: str = Depends(caller_of)) -> KeyOpened:
        return KeyOpened(key=(await _open(request, caller, "model-key")).decode())

    @app.post("/internal/openings/embedding-key")
    async def embedding_key(request: Request, caller: str = Depends(caller_of)) -> KeyOpened:
        return KeyOpened(key=(await _open(request, caller, "embedding-key")).decode())

    @app.post("/internal/openings/agent-key")
    async def agent_key(body: AgentKeyAsked, request: Request, caller: str = Depends(caller_of)) -> KeyOpened:
        return KeyOpened(key=(await _open(request, caller, "agent-key", body.agent_profile_id)).decode())

    @app.post("/internal/openings/totp-check")
    async def totp_check(body: TotpCheckAsked, request: Request, caller: str = Depends(caller_of)) -> TotpChecked:
        openings: Openings = request.app.state.openings
        try:
            await openings.require(request, caller, "totp-check")
            step = await openings.totp_check(body.user_id, body.code, body.pending, body.last_step)
        except OpeningFailed as failed:
            raise HTTPException(failed.status, failed.detail) from None
        return TotpChecked(step=step)

    @app.post("/internal/command-account-check")
    async def command_account_check(
        body: CommandAccountCheckAsked, request: Request, caller: str = Depends(caller_of)
    ) -> CommandAccountChecked:
        openings: Openings = request.app.state.openings
        kind = "command-account-check"
        try:
            await openings.require(request, caller, kind)
        except OpeningFailed as failed:
            raise HTTPException(failed.status, failed.detail) from None
        checked = await _try_command_account(request.app.state.sessions, body.server_id)
        logger.info("vault door: %s %s %s", caller, kind, checked.reason or checked.status)
        return checked

    @app.post("/internal/redactions")
    async def redactions(body: RedactionAsked, request: Request, caller: str = Depends(caller_of)) -> Redacted:
        openings: Openings = request.app.state.openings
        try:
            if body.server_id is not None:
                await openings.require(request, caller, REDACTION)
                texts, markers = await openings.redact(caller, body.server_id, body.texts)
            elif body.server_group_id is not None:
                await openings.require(request, caller, GROUP_REDACTION)
                texts, markers = await openings.redact_group(caller, body.server_group_id, body.texts)
            else:
                await openings.require(request, caller, VAULT_REDACTION)
                texts, markers = await openings.redact_vault(caller, body.texts)
        except OpeningFailed as failed:
            raise HTTPException(failed.status, failed.detail) from None
        return Redacted(texts=texts, markers=markers)

    @app.post("/internal/signatures/audit-export")
    async def audit_export_signature(
        body: SignatureAsked, request: Request, caller: str = Depends(caller_of)
    ) -> Signed:
        openings: Openings = request.app.state.openings
        try:
            await openings.require(request, caller, SIGNATURE)
            try:
                data = base64.b64decode(body.manifest, validate=True)
            except binascii.Error:
                logger.info("vault door: %s %s %s", caller, SIGNATURE, "not_a_manifest")
                raise OpeningFailed(422, "not_a_manifest") from None
            key_id, signature = await openings.sign_export(caller, data)
        except OpeningFailed as failed:
            raise HTTPException(failed.status, failed.detail) from None
        return Signed(key_id=key_id, signature=base64.b64encode(signature).decode())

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
