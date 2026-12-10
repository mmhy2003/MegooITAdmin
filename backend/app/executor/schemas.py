"""What a caller asks the executor for, and what it answers. The upper bounds that come from settings (the timeout and
the cap) are checked by the executor, which answers 422 before anything is recorded."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

NAME = r"^[A-Za-z0-9_.-]{1,64}$"  # secrets_name_check in app/vault/models.py
TOOL = r"^[a-z][a-z0-9_]{0,63}$"  # secret_grants_tool_check
MAX_COMMAND = 16384
MAX_SECRETS = 16


class ExecutionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    server_id: UUID
    command: str = Field(min_length=1, max_length=MAX_COMMAND)
    # Matched without regard to case; the stored spelling is used.
    secrets: list[Annotated[str, StringConstraints(pattern=NAME)]] = Field(
        default_factory=list, max_length=MAX_SECRETS
    )
    tool: str | None = Field(default=None, pattern=TOOL)
    timeout_seconds: int | None = Field(default=None, ge=1)
    max_output_bytes: int | None = Field(default=None, ge=1)
    kind: Literal["command", "file_write"] = "command"
    # The tool call it is done for, and its basis: exactly one of an approval and an allowlist entry. The database's
    # trigger decides whether the basis lets the execution in.
    tool_call_id: UUID
    approval_id: UUID | None = None
    allowlist_id: UUID | None = None

    @field_validator("command")
    @classmethod
    def _no_nul(cls, command: str) -> str:
        if "\x00" in command:
            raise ValueError("the command holds a NUL byte")
        return command

    @field_validator("secrets")
    @classmethod
    def _distinct(cls, secrets: list[str]) -> list[str]:
        if len({name.lower() for name in secrets}) != len(secrets):
            raise ValueError("a secret is named twice, without regard to case")
        return secrets

    @model_validator(mode="after")
    def _one_basis(self) -> "ExecutionRequest":
        if (self.approval_id is None) == (self.allowlist_id is None):
            raise ValueError("exactly one of approval_id and allowlist_id is given")
        if self.kind == "file_write" and self.secrets:
            raise ValueError("a file write names no secret")
        return self

    @property
    def basis(self) -> dict[str, str]:
        """The basis as the events name it."""
        if self.approval_id is not None:
            return {"approval_id": str(self.approval_id)}
        return {"allowlist_id": str(self.allowlist_id)}


class ExecutionResult(BaseModel):
    execution_id: UUID
    kind: Literal["command", "file_write"]
    # Set when the execution ended without a result of its command: then exit_status and shell may be null.
    error: str | None = None
    exit_status: int | None
    output: str
    output_bytes: int
    truncated: bool
    timed_out: bool
    shell: Literal["bash", "sh"] | None
    duration_ms: int
