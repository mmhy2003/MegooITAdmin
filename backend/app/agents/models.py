"""The agent core's tables: agent profiles, conversations with an agent, their transcripts, and the tool calls an agent
makes. The worker writes the transcript; the gateway writes the tool calls with their risk class (migration 0024)."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Identity,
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

from app.audit.events import RiskClass
from app.core.db import Base

BACKENDS = ("litellm", "acp")
TOOL_CALL_STATES = ("pending", "run", "rejected", "blocked", "failed")
MESSAGE_ROLES = ("user", "assistant", "tool", "system")
# The tools that ask to touch a server and wait for a person.
PROPOSAL_TOOLS = frozenset({"run_command", "read_file", "write_file", "read_logs", "list_processes"})
# The events of the notes the platform writes into a transcript, and those of them that end a turn.
NOTE_EVENTS = ("stop_requested", "turn_stopped", "turn_failed", "limit_reached", "session_ended")
TURN_END_EVENTS = frozenset({"turn_stopped", "turn_failed", "limit_reached", "session_ended"})


def _in(values) -> str:
    return ", ".join(f"'{v}'" for v in values)


class AgentProfile(Base):
    """How an agent is run: through LiteLLM with a model, its API base and provider key, or an ACP agent with its
    launch command, and its limits. An empty limit means none. The provider key is sealed with the purpose agent-key,
    bound to the profile's ID; the worker cannot read it, and learns from key_changed_at whether one is saved."""

    __tablename__ = "agent_profiles"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="agent_profiles_pkey"),
        CheckConstraint("char_length(name) BETWEEN 1 AND 100", name="agent_profiles_name_check"),
        CheckConstraint(f"backend IN ({_in(BACKENDS)})", name="agent_profiles_backend_check"),
        CheckConstraint(
            "(backend = 'litellm' AND model IS NOT NULL AND launch_command IS NULL)"
            " OR (backend = 'acp' AND launch_command IS NOT NULL)",
            name="agent_profiles_fields_check",
        ),
        CheckConstraint(
            "(timeout_seconds IS NULL OR timeout_seconds > 0) AND (max_commands IS NULL OR max_commands > 0)"
            " AND (token_budget IS NULL OR token_budget > 0)",
            name="agent_profiles_limits_check",
        ),
        CheckConstraint("(api_key IS NULL) = (key_changed_at IS NULL)", name="agent_profiles_key_check"),
        Index("agent_profiles_name_key", text("lower(name)"), unique=True),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(Text)
    backend: Mapped[str] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(Text)
    launch_command: Mapped[str | None] = mapped_column(Text)
    api_base: Mapped[str | None] = mapped_column(Text)
    api_key: Mapped[bytes | None] = mapped_column(LargeBinary)
    key_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    system_instructions: Mapped[str | None] = mapped_column(Text)
    timeout_seconds: Mapped[int | None] = mapped_column(Integer)
    max_commands: Mapped[int | None] = mapped_column(Integer)
    token_budget: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AgentSession(Base):
    """One conversation of a person with an agent. The profile's name, backend and model are kept as they were at the
    start, after the profile is deleted too."""

    __tablename__ = "agent_sessions"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="agent_sessions_pkey"),
        ForeignKeyConstraint(["user_id"], ["users.id"], name="agent_sessions_user_id_fkey"),
        ForeignKeyConstraint(
            ["agent_profile_id"],
            ["agent_profiles.id"],
            ondelete="SET NULL",
            name="agent_sessions_agent_profile_id_fkey",
        ),
        CheckConstraint(f"backend IN ({_in(BACKENDS)})", name="agent_sessions_backend_check"),
        Index("agent_sessions_user_id_idx", "user_id"),
        Index("agent_sessions_started_idx", "started_at"),
        # The worker's scan looks for owed turns in open sessions only.
        Index("agent_sessions_open_idx", "started_at", postgresql_where=text("ended_at IS NULL")),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    agent_profile_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    profile_name: Mapped[str] = mapped_column(Text)
    backend: Mapped[str] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(Text)
    title: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ToolCall(Base):
    """One call of a tool by an agent, with the risk class the platform gave it. A forbidden call is only ever
    blocked."""

    __tablename__ = "tool_calls"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="tool_calls_pkey"),
        ForeignKeyConstraint(["session_id"], ["agent_sessions.id"], name="tool_calls_session_id_fkey"),
        CheckConstraint("tool ~ '^[a-z][a-z0-9_]{0,63}$'", name="tool_calls_tool_check"),
        CheckConstraint(f"risk_class IN ({_in(RiskClass)})", name="tool_calls_risk_class_check"),
        CheckConstraint(f"state IN ({_in(TOOL_CALL_STATES)})", name="tool_calls_state_check"),
        CheckConstraint("risk_class <> 'forbidden' OR state = 'blocked'", name="tool_calls_forbidden_check"),
        Index("tool_calls_session_id_idx", "session_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    tool: Mapped[str] = mapped_column(Text)
    arguments: Mapped[dict[str, Any]] = mapped_column(JSONB)
    risk_class: Mapped[str] = mapped_column(Text)
    state: Mapped[str] = mapped_column(Text)
    detail: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AgentMessage(Base):
    """One message of a conversation's transcript. `seq` is assigned by the database and orders the transcript; only a
    person's message has an author, and only the agent's carries the tokens and cost of the model call that gave it."""

    __tablename__ = "agent_messages"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="agent_messages_pkey"),
        ForeignKeyConstraint(
            ["session_id"], ["agent_sessions.id"], ondelete="CASCADE", name="agent_messages_session_id_fkey"
        ),
        ForeignKeyConstraint(["author_id"], ["users.id"], name="agent_messages_author_id_fkey"),
        ForeignKeyConstraint(["tool_call_id"], ["tool_calls.id"], name="agent_messages_tool_call_id_fkey"),
        CheckConstraint(f"role IN ({_in(MESSAGE_ROLES)})", name="agent_messages_role_check"),
        CheckConstraint("author_id IS NULL OR role = 'user'", name="agent_messages_author_check"),
        CheckConstraint(
            "(role = 'assistant' OR (input_tokens IS NULL AND output_tokens IS NULL AND cost_microusd IS NULL))"
            " AND coalesce(input_tokens, 0) >= 0 AND coalesce(output_tokens, 0) >= 0"
            " AND coalesce(cost_microusd, 0) >= 0",
            name="agent_messages_usage_check",
        ),
        UniqueConstraint("session_id", "seq", name="agent_messages_session_id_seq_key"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True))
    role: Mapped[str] = mapped_column(Text)
    content: Mapped[Any] = mapped_column(JSONB)
    author_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    tool_call_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    # In millionths of a US dollar; None when LiteLLM has no price for the model.
    cost_microusd: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AgentSessionUsage(Base):
    """The relay's running total of one agent session's input and output tokens, read by the worker for the rows and
    the budget."""

    __tablename__ = "agent_session_usage"
    __table_args__ = (
        PrimaryKeyConstraint("session_id", name="agent_session_usage_pkey"),
        ForeignKeyConstraint(
            ["session_id"], ["agent_sessions.id"], ondelete="CASCADE", name="agent_session_usage_session_id_fkey"
        ),
        CheckConstraint("input_tokens >= 0 AND output_tokens >= 0", name="agent_session_usage_tokens_check"),
    )

    session_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    input_tokens: Mapped[int] = mapped_column(BigInteger, server_default="0")
    output_tokens: Mapped[int] = mapped_column(BigInteger, server_default="0")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ServerGroupAgentProfile(Base):
    """An agent profile that a server group on the rule "listed" allows on its servers."""

    __tablename__ = "server_group_agent_profiles"
    __table_args__ = (
        PrimaryKeyConstraint("server_group_id", "agent_profile_id", name="server_group_agent_profiles_pkey"),
        ForeignKeyConstraint(
            ["server_group_id"],
            ["server_groups.id"],
            ondelete="CASCADE",
            name="server_group_agent_profiles_server_group_id_fkey",
        ),
        ForeignKeyConstraint(
            ["agent_profile_id"],
            ["agent_profiles.id"],
            ondelete="CASCADE",
            name="server_group_agent_profiles_agent_profile_id_fkey",
        ),
        Index("server_group_agent_profiles_agent_profile_id_idx", "agent_profile_id"),
    )

    server_group_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    agent_profile_id: Mapped[uuid.UUID] = mapped_column(Uuid)
