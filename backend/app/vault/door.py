"""The callers' client of the executor's vault door (MITA-44): the backend, the collector, the logs worker, the gateway
and the agent worker ask it, each with its own token (VAULT_TOKEN), to open one sealed blob or check one code. Every
value comes back as a SecretValue, and every way the door can fail is one of four VaultErrors. Its logs name the kind
and the outcome, never a value or the token.

It also holds the re-seal flag: until the backend's re-seal has run, a blob that is not sealed yet means the vault is
not ready, not that the value is lost."""

import base64
import binascii
import logging
from typing import Any
from uuid import UUID

import httpx

from app.core.config import get_settings
from app.vault.crypto import VaultError
from app.vault.value import SecretValue

logger = logging.getLogger(__name__)

TIMEOUT = 5.0


class VaultUnavailable(VaultError):
    """The door did not answer, refused this caller or its token, or failed. Also raised without a VAULT_TOKEN."""


class OpeningNotFound(VaultError):
    """There is no such row, or it holds no value."""


class NotResealed(VaultError):
    """The value is still an old blob, under AUTH_SECRET_KEY."""


class OpeningUndecryptable(VaultError):
    """The sealed blob does not open with the vault's master key."""


class VaultDoor:
    def __init__(
        self,
        url: str,
        token: str | None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = TIMEOUT,
    ) -> None:
        self.url = url
        self._token = token
        self._transport = transport
        self._timeout = timeout

    async def _ask(self, kind: str, body: dict[str, Any] | None = None, *, path: str | None = None) -> dict[str, Any]:
        if not self._token:
            logger.error("VAULT_TOKEN is not set: the vault door cannot be asked")
            raise VaultUnavailable("VAULT_TOKEN is not set")
        try:
            async with httpx.AsyncClient(
                base_url=self.url, transport=self._transport, timeout=self._timeout
            ) as client:
                response = await client.post(
                    path or f"/internal/openings/{kind}",
                    json=body,
                    headers={"Authorization": f"Bearer {self._token}"},
                )
        except httpx.TransportError as exc:
            logger.debug("vault door: %s unreachable (%s)", kind, type(exc).__name__)
            raise VaultUnavailable(f"the vault door did not answer for {kind}") from None
        error = self._error(kind, response)
        if error is not None:
            raise error
        try:
            answer = response.json()
        except ValueError:
            answer = None
        if not isinstance(answer, dict):
            raise _unreadable(kind)
        logger.debug("vault door: %s opened", kind)
        return answer

    @staticmethod
    def _error(kind: str, response: httpx.Response) -> VaultError | None:
        status = response.status_code
        if status == 200:
            return None
        try:
            detail = response.json().get("detail")
        except (ValueError, AttributeError):
            detail = None
        logger.debug("vault door: %s answered %s %s", kind, status, detail)
        if status == 401:
            logger.error("the vault door refused this caller's token")
        elif status == 403:
            logger.error("the vault door does not allow this caller to open %s", kind)
        elif status == 404:
            return OpeningNotFound(f"{kind}: not found")
        elif status == 409 and detail == "not_resealed":
            return NotResealed(f"{kind}: not resealed yet")
        elif status == 409 and detail == "undecryptable":
            return OpeningUndecryptable(f"{kind}: undecryptable")
        return VaultUnavailable(f"the vault door answered {status} for {kind}")

    async def ssh_key(self) -> tuple[SecretValue, str]:
        """The platform's private key (OpenSSH bytes) and its public line."""
        answer = await self._ask("ssh-key")
        return SecretValue(_text(answer, "ssh-key", "private_key").encode()), _text(answer, "ssh-key", "public_key")

    async def desktop_password(self, account_id: UUID) -> SecretValue:
        answer = await self._ask("desktop-password", {"account_id": str(account_id)})
        return SecretValue(_text(answer, "desktop-password", "password").encode())

    async def channel_secret(self, channel_id: UUID) -> SecretValue:
        """The channel's secret parts, as the JSON text they were sealed as."""
        answer = await self._ask("channel-secret", {"channel_id": str(channel_id)})
        return SecretValue(_text(answer, "channel-secret", "secret").encode())

    async def email_password(self) -> SecretValue:
        answer = await self._ask("email-password")
        return SecretValue(_text(answer, "email-password", "password").encode())

    async def model_key(self) -> SecretValue:
        """The decision model's key."""
        answer = await self._ask("model-key")
        return SecretValue(_text(answer, "model-key", "key").encode())

    async def embedding_key(self) -> SecretValue:
        """The embedding model's key."""
        answer = await self._ask("embedding-key")
        return SecretValue(_text(answer, "embedding-key", "key").encode())

    async def agent_key(self, profile_id: UUID) -> SecretValue:
        """An agent profile's provider key."""
        answer = await self._ask("agent-key", {"agent_profile_id": str(profile_id)})
        return SecretValue(_text(answer, "agent-key", "key").encode())

    async def recording_key(self, session_id: UUID) -> SecretValue:
        """The recording's raw 32-byte key."""
        answer = await self._ask("recording-key", {"session_id": str(session_id)})
        try:
            return SecretValue(base64.b64decode(_text(answer, "recording-key", "key"), validate=True))
        except binascii.Error:
            raise _unreadable("recording-key") from None

    async def totp_check(self, user_id: UUID, code: str, *, pending: bool, last_step: int | None) -> int | None:
        """The code's time step if it is right and newer than last_step, else None."""
        answer = await self._ask(
            "totp-check", {"user_id": str(user_id), "code": code, "pending": pending, "last_step": last_step}
        )
        step = answer.get("step", False)
        if step is not None and (not isinstance(step, int) or isinstance(step, bool)):
            raise _unreadable("totp-check")
        return step

    async def command_account_check(self, server_id: UUID) -> tuple[str, str | None]:
        """Whether the server's command account signs in with the commands key and has sudo: the status (not_run,
        passed or failed) and, when it failed, why. The executor tries it: only it holds the commands key."""
        kind = "command-account-check"
        answer = await self._ask(kind, {"server_id": str(server_id)}, path="/internal/command-account-check")
        status, reason = answer.get("status"), answer.get("reason")
        if status not in ("not_run", "passed", "failed") or not (reason is None or isinstance(reason, str)):
            raise _unreadable(kind)
        return status, reason

    async def redact(self, server_id: UUID, texts: list[str]) -> tuple[list[str], list[int]]:
        """Each text with the secrets allowed on the server replaced by their markers, and the number of markers
        written in each. The executor redacts them: only it opens the values."""
        return await self._redacted("redaction", {"server_id": str(server_id)}, texts)

    async def redact_group(self, group_id: UUID, texts: list[str]) -> tuple[list[str], list[int]]:
        """The same with the group's own secrets and those allowed on any of its servers."""
        return await self._redacted("group-redaction", {"server_group_id": str(group_id)}, texts)

    async def redact_vault(self, texts: list[str]) -> tuple[list[str], list[int]]:
        """The same with every secret of the vault."""
        return await self._redacted("vault-redaction", {"vault": True}, texts)

    async def _redacted(self, kind: str, scope: dict[str, Any], texts: list[str]) -> tuple[list[str], list[int]]:
        """The door's redaction of texts in a scope, or VaultUnavailable when its answer does not fit them."""
        answer = await self._ask(kind, {**scope, "texts": texts}, path="/internal/redactions")
        redacted, markers = answer.get("texts"), answer.get("markers")
        if not (
            isinstance(redacted, list)
            and isinstance(markers, list)
            and len(redacted) == len(markers) == len(texts)
            and all(isinstance(text, str) for text in redacted)
            and all(isinstance(count, int) and not isinstance(count, bool) for count in markers)
        ):
            raise _unreadable(kind)
        return redacted, markers

    async def sign_export(self, manifest: bytes) -> tuple[UUID, bytes]:
        """The executor's signature of an audit export manifest's exact bytes, and the ID of the key that made it."""
        kind = "audit-export-signature"
        answer = await self._ask(
            kind, {"manifest": base64.b64encode(manifest).decode()}, path="/internal/signatures/audit-export"
        )
        try:
            key_id = UUID(_text(answer, kind, "key_id"))
            signature = base64.b64decode(_text(answer, kind, "signature"), validate=True)
        except (ValueError, binascii.Error):
            raise _unreadable(kind) from None
        if len(signature) != 64:
            raise _unreadable(kind)
        return key_id, signature


def _unreadable(kind: str) -> VaultUnavailable:
    logger.debug("vault door: %s answered a body that does not fit", kind)
    return VaultUnavailable(f"the vault door's answer for {kind} could not be read")


def _text(answer: dict[str, Any], kind: str, field: str) -> str:
    """The answer's text field, or VaultUnavailable when it is missing or not text."""
    value = answer.get(field)
    if not isinstance(value, str):
        raise _unreadable(kind)
    return value


_door: VaultDoor | None = None
_resealed = False


def door() -> VaultDoor:
    """This process's door: the one use_door() set, else one built once from the settings."""
    global _door
    if _door is None:
        settings = get_settings()
        _door = VaultDoor(settings.vault_door_url, settings.vault_token)
    return _door


def use_door(door: VaultDoor | None) -> None:
    """Sets the door every caller asks; None builds it from the settings again on the next call."""
    global _door
    _door = door


def mark_resealed() -> None:
    global _resealed
    _resealed = True


def resealed() -> bool:
    return _resealed


def unmark_resealed() -> None:
    """For tests."""
    global _resealed
    _resealed = False


def reason_of(error: VaultError) -> str:
    """The reason an answer gives for a failed opening. Before the re-seal, an old blob means the vault is not ready;
    after it, an old blob left over could not be re-sealed."""
    if isinstance(error, OpeningNotFound):
        return "not_found"
    if isinstance(error, OpeningUndecryptable):
        return "undecryptable"
    if isinstance(error, NotResealed) and resealed():
        return "undecryptable"
    return "vault_unavailable"
