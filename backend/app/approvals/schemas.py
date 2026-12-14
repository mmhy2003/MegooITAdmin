"""The shapes the approvals API reads and answers."""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ApprovalPolicy(BaseModel):
    """A group's approval policy: what approving a destructive proposal needs, and whether an approval given by the
    person whose agent session made the proposal counts."""

    model_config = ConfigDict(extra="forbid")

    destructive_approval: Literal["one_with_code", "two_approvers", "two_approvers_with_codes"]
    own_session_approvals: bool


class ApproveIn(BaseModel):
    """An approval of a whole proposal, with a current authenticator code when the group's rule asks for one."""

    model_config = ConfigDict(extra="forbid")

    code: str | None = Field(default=None, min_length=1, max_length=64)


class EditCommandIn(BaseModel):
    """A step's new command, exactly as it will run."""

    model_config = ConfigDict(extra="forbid")

    command: str = Field(min_length=1, max_length=16384)

    @field_validator("command")
    @classmethod
    def _no_nul(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("a command holds no NUL character")
        return value


class AllowlistIn(BaseModel):
    """An exact command to pre-approve on a server, as it will run."""

    model_config = ConfigDict(extra="forbid")

    command: str = Field(min_length=1, max_length=16384)

    @field_validator("command")
    @classmethod
    def _no_nul(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("a command holds no NUL character")
        return value


class AllowlistEntryOut(BaseModel):
    """A live allowlist entry and who added it."""

    id: UUID
    command: str
    created_by: str | None
    created_at: datetime


class RejectIn(BaseModel):
    """Why the person rejects a proposal; the agent is told."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    reason: str = Field(min_length=1, max_length=500)


BlockedBy = Literal["not_an_approver", "own_session_not_allowed", "second_approver_needed", "server_removed"]


class ReaderOut(BaseModel):
    """What the reader may do with the proposal now, and if they may not approve it, why."""

    may_approve: bool
    may_edit: bool
    may_reject: bool
    blocked_by: BlockedBy | None
    approvals_needed: int
    approvals_given: int
    code_needed: bool


ProposalState = Literal["waiting", "approved", "run", "rejected", "expired", "withdrawn"]


class ProposalSummary(BaseModel):
    """One proposal in the list: what the agent asked for, where, for whom, how far it got, and what the reader may do
    with it now."""

    id: UUID
    tool: str
    risk_class: str
    # The group of the approvals' servers; None once every one of them was removed.
    server_group_id: UUID | None
    server_group_name: str | None
    servers: list[str]
    step_count: int
    state: ProposalState
    created_at: datetime
    approvers: list[str]
    reader: ReaderOut
    expires_at: datetime | None  # the earliest of its live rows'
    session_person: str | None  # the name of the person whose agent session made it


class ProposalPage(BaseModel):
    """A page of proposals, newest first; `next_before` is the cursor of the next page, None on the last."""

    items: list[ProposalSummary]
    next_before: datetime | None


class FileEdit(BaseModel):
    old: str
    new: str


class FileWriteOut(BaseModel):
    """A file write step: the path and its exact edits, or the whole content of a new file."""

    path: str
    as_root: bool
    edits: list[FileEdit] | None
    content: str | None


class ExecutionOut(BaseModel):
    id: UUID
    exit_status: int | None
    timed_out: bool | None
    error: str | None
    output: str | None
    truncated: bool | None
    duration_ms: int | None


class PastCommand(BaseModel):
    """A row an edited command replaced: its command, and who edited it in when it was an edit itself."""

    approval_id: UUID
    command: str
    edited_by: str | None
    created_at: datetime


class ServerApprovalOut(BaseModel):
    """A step's approval on one server, its decision, its edits (newest first) and its execution."""

    approval_id: UUID
    server_id: UUID | None
    server_name: str
    state: str
    approver: str | None
    second_approver: str | None
    rejected_by: str | None
    reason: str | None
    edited_by: str | None
    expires_at: datetime
    history: list[PastCommand]
    execution: ExecutionOut | None


class SecretRef(BaseModel):
    """A secret a step names, and the environment variable its value is put in."""

    name: str
    env_var: str | None  # None when the secret is gone or has none


class StepOut(BaseModel):
    """One step: a command, or a file write shown as its path and edits."""

    number: int
    kind: str
    command: str | None
    file_write: FileWriteOut | None
    risk_class: str
    classification: dict[str, Any] | None
    flags: list[str]
    secret_names: list[str]
    secrets: list[SecretRef]  # in secret_names order
    editable: bool
    servers: list[ServerApprovalOut]


class ProposalOut(ProposalSummary):
    """One proposal with its steps, the agent's reason, expected effect and undo, and whether the reader's own agent
    session made it."""

    steps: list[StepOut]
    reason: str | None
    expected_effect: str | None
    undo: str | None
    agent_session_id: UUID
    own_session: bool
