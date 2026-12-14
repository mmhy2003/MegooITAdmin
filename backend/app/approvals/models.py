"""The approval gate's tables: approvals of one command on one server, the executions the executor records, and the
per-server allowlist of exact commands a person pre-approved. The database refuses an execution without an approved
approval or a live allowlist entry (migrations 0024 and 0025)."""

import uuid
from datetime import datetime

from sqlalchemy import (
    ARRAY,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    PrimaryKeyConstraint,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

# The classes a person approves: a platform read runs nothing on a server, and a forbidden call is never approved.
APPROVAL_RISK_CLASSES = ("server_read", "change", "destructive")
APPROVAL_STATES = ("pending", "approved", "rejected", "expired", "replaced")
SHELLS = ("bash", "sh")
# What an approval and its execution hold: a shell command, or a file write's JSON text (a path and its edits).
APPROVAL_KINDS = ("command", "file_write")
APPROVAL_FLAGS = ("secret_path",)


def _in(values) -> str:
    return ", ".join(f"'{v}'" for v in values)


class AllowlistEntry(Base):
    """An exact command a person pre-approved for one server, run without secrets. A removed entry is kept as the
    record; a command is live on a server's allowlist once."""

    __tablename__ = "command_allowlist"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="command_allowlist_pkey"),
        ForeignKeyConstraint(
            ["server_id"], ["servers.id"], ondelete="SET NULL", name="command_allowlist_server_id_fkey"
        ),
        ForeignKeyConstraint(["created_by_id"], ["users.id"], name="command_allowlist_created_by_id_fkey"),
        ForeignKeyConstraint(["removed_by_id"], ["users.id"], name="command_allowlist_removed_by_id_fkey"),
        CheckConstraint("char_length(command) BETWEEN 1 AND 16384", name="command_allowlist_command_check"),
        CheckConstraint("(removed_at IS NULL) = (removed_by_id IS NULL)", name="command_allowlist_removed_check"),
        Index(
            "command_allowlist_live_key",
            "server_id",
            text("md5(command)"),
            unique=True,
            postgresql_where=text("removed_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, default=uuid.uuid4)
    server_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    server_name: Mapped[str] = mapped_column(Text)
    command: Mapped[str] = mapped_column(Text)
    created_by_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    removed_by_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)


class Approval(Base):
    """A request to run one exact command on one server with its secret names, which a person decides. The several
    approvals of one tool call (servers, or the steps of a plan) share it. The database fills in `request_hash`, and
    an edited command is a new approval that replaces this one. A `file_write` approval holds a file write's JSON text
    as its command."""

    __tablename__ = "approvals"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="approvals_pkey"),
        ForeignKeyConstraint(["tool_call_id"], ["tool_calls.id"], name="approvals_tool_call_id_fkey"),
        ForeignKeyConstraint(["server_id"], ["servers.id"], ondelete="SET NULL", name="approvals_server_id_fkey"),
        ForeignKeyConstraint(["replaces_id"], ["approvals.id"], name="approvals_replaces_id_fkey"),
        ForeignKeyConstraint(["edited_by_id"], ["users.id"], name="approvals_edited_by_id_fkey"),
        ForeignKeyConstraint(["approver_id"], ["users.id"], name="approvals_approver_id_fkey"),
        ForeignKeyConstraint(["second_approver_id"], ["users.id"], name="approvals_second_approver_id_fkey"),
        ForeignKeyConstraint(["rejected_by_id"], ["users.id"], name="approvals_rejected_by_id_fkey"),
        CheckConstraint("step >= 1", name="approvals_step_check"),
        CheckConstraint(f"risk_class IN ({_in(APPROVAL_RISK_CLASSES)})", name="approvals_risk_class_check"),
        CheckConstraint(f"state IN ({_in(APPROVAL_STATES)})", name="approvals_state_value_check"),
        CheckConstraint("char_length(command) BETWEEN 1 AND 16384", name="approvals_command_check"),
        CheckConstraint("cardinality(secret_names) <= 16", name="approvals_secret_names_check"),
        CheckConstraint("octet_length(request_hash) = 32", name="approvals_request_hash_check"),
        CheckConstraint(
            "state <> 'approved' OR (approver_id IS NOT NULL AND approved_at IS NOT NULL)",
            name="approvals_approved_check",
        ),
        CheckConstraint(
            "state <> 'approved' OR risk_class <> 'destructive' OR second_approver_id IS NOT NULL"
            " OR second_factor_at IS NOT NULL",
            name="approvals_destructive_check",
        ),
        CheckConstraint(
            "(second_approver_id IS NULL) = (second_approved_at IS NULL) AND (second_approver_id IS NULL"
            " OR (approver_id IS NOT NULL AND second_approver_id <> approver_id))",
            name="approvals_second_approver_check",
        ),
        CheckConstraint(
            "state <> 'rejected' OR (rejected_by_id IS NOT NULL AND reason IS NOT NULL AND reason <> '')",
            name="approvals_rejected_check",
        ),
        CheckConstraint("(state = 'pending') = (decided_at IS NULL)", name="approvals_decided_check"),
        CheckConstraint("(replaces_id IS NULL) = (edited_by_id IS NULL)", name="approvals_edit_check"),
        CheckConstraint(f"kind IN ({_in(APPROVAL_KINDS)})", name="approvals_kind_check"),
        CheckConstraint(f"flags <@ ARRAY[{_in(APPROVAL_FLAGS)}]::text[]", name="approvals_flags_check"),
        UniqueConstraint("replaces_id", name="approvals_replaces_id_key"),
        Index("approvals_tool_call_id_idx", "tool_call_id"),
        Index("approvals_pending_idx", "expires_at", postgresql_where=text("state = 'pending'")),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, default=uuid.uuid4)
    tool_call_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    step: Mapped[int] = mapped_column(Integer, server_default=text("1"))
    server_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    server_name: Mapped[str] = mapped_column(Text)
    command: Mapped[str] = mapped_column(Text)
    secret_names: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    risk_class: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text, server_default=text("'command'"))
    # How the class was found: {"rule", "model_asked", "model", "steered", "silent", "probabilities"}.
    classification: Mapped[dict | None] = mapped_column(JSONB)
    # Marks for the approver, such as a known secret path. Like the command, they never change.
    flags: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    request_hash: Mapped[bytes] = mapped_column(LargeBinary)
    state: Mapped[str] = mapped_column(Text, server_default=text("'pending'"))
    replaces_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    edited_by_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    approver_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    second_approver_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    second_approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    second_factor_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rejected_by_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    reason: Mapped[str | None] = mapped_column(Text)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now() + interval '15 minutes'")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Execution(Base):
    """One command (or file write) run on one server by the executor for a tool call, on exactly one basis: an
    approval of the same kind and tool call, used once, or an allowlist entry of a command. The output is redacted
    and cut to the size cap; no result is set before the execution ends."""

    __tablename__ = "executions"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="executions_pkey"),
        ForeignKeyConstraint(["approval_id"], ["approvals.id"], name="executions_approval_id_fkey"),
        ForeignKeyConstraint(["allowlist_id"], ["command_allowlist.id"], name="executions_allowlist_id_fkey"),
        ForeignKeyConstraint(["server_id"], ["servers.id"], ondelete="SET NULL", name="executions_server_id_fkey"),
        ForeignKeyConstraint(["tool_call_id"], ["tool_calls.id"], name="executions_tool_call_id_fkey"),
        CheckConstraint("(approval_id IS NULL) <> (allowlist_id IS NULL)", name="executions_basis_check"),
        CheckConstraint("char_length(command) BETWEEN 1 AND 16384", name="executions_command_check"),
        CheckConstraint("cardinality(secret_names) <= 16", name="executions_secret_names_check"),
        CheckConstraint(f"shell IN ({_in(SHELLS)})", name="executions_shell_check"),
        CheckConstraint(f"kind IN ({_in(APPROVAL_KINDS)})", name="executions_kind_check"),
        CheckConstraint(
            "finished_at IS NOT NULL OR (exit_status IS NULL AND timed_out IS NULL AND error IS NULL"
            " AND output IS NULL AND output_bytes IS NULL AND truncated IS NULL AND duration_ms IS NULL"
            " AND shell IS NULL)",
            name="executions_result_check",
        ),
        UniqueConstraint("approval_id", name="executions_approval_id_key"),
        Index("executions_allowlist_id_idx", "allowlist_id"),
        Index("executions_started_idx", "started_at"),
        Index("executions_tool_call_id_idx", "tool_call_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, default=uuid.uuid4)
    approval_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    allowlist_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    # The tool call it runs for; with an approval, the approval's own.
    tool_call_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    kind: Mapped[str] = mapped_column(Text, server_default=text("'command'"))
    server_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    server_name: Mapped[str] = mapped_column(Text)
    command: Mapped[str] = mapped_column(Text)
    secret_names: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    exit_status: Mapped[int | None] = mapped_column(Integer)
    timed_out: Mapped[bool | None] = mapped_column(Boolean)
    error: Mapped[str | None] = mapped_column(Text)
    output: Mapped[str | None] = mapped_column(Text)
    output_bytes: Mapped[int | None] = mapped_column(Integer)
    truncated: Mapped[bool | None] = mapped_column(Boolean)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    shell: Mapped[str | None] = mapped_column(Text)


class ProposalView(Base):
    """The first time a person had a waiting proposal's approval card on screen. One row per person and proposal: a
    second look adds nothing."""

    __tablename__ = "proposal_views"
    __table_args__ = (
        PrimaryKeyConstraint("tool_call_id", "user_id", name="proposal_views_pkey"),
        ForeignKeyConstraint(
            ["tool_call_id"], ["tool_calls.id"], ondelete="CASCADE", name="proposal_views_tool_call_id_fkey"
        ),
        ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE", name="proposal_views_user_id_fkey"),
    )

    tool_call_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    viewed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
