"""the agent core: profiles, conversations, transcripts and tool calls, and the worker's and gateway's roles

megooitadmin_agent is the agent worker's role and megooitadmin_gateway the tool gateway's. Both are created without
login: each service's task gives its role a password.

Revision ID: 0024
Revises: 0023
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

API = "megooitadmin_api"
AGENT = "megooitadmin_agent"
GATEWAY = "megooitadmin_gateway"
# app.audit.events.RiskClass when this migration was written.
RISK_CLASSES = ("platform_read", "server_read", "change", "destructive", "forbidden")
TOOL_CALL_STATES = ("pending", "run", "rejected", "blocked", "failed")
MESSAGE_ROLES = ("user", "assistant", "tool", "system")


def _in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


def upgrade() -> None:
    # Like megooitadmin_executor (0020), without login until their services arrive.
    for role in (AGENT, GATEWAY):
        op.execute(
            f"""
            DO $$
            BEGIN
                IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{role}') THEN
                    CREATE ROLE {role} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
                END IF;
            END
            $$
            """
        )

    op.create_table(
        "agent_profiles",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("backend", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("launch_command", sa.Text(), nullable=True),
        sa.Column("system_instructions", sa.Text(), nullable=True),
        sa.Column("timeout_seconds", sa.Integer(), nullable=True),
        sa.Column("max_commands", sa.Integer(), nullable=True),
        sa.Column("token_budget", sa.BigInteger(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("char_length(name) BETWEEN 1 AND 100", name="agent_profiles_name_check"),
        sa.CheckConstraint("backend IN ('litellm', 'acp')", name="agent_profiles_backend_check"),
        # A LiteLLM profile names a model and launches nothing; an ACP profile launches its agent.
        sa.CheckConstraint(
            "(backend = 'litellm' AND model IS NOT NULL AND launch_command IS NULL)"
            " OR (backend = 'acp' AND launch_command IS NOT NULL)",
            name="agent_profiles_fields_check",
        ),
        # An empty limit means none.
        sa.CheckConstraint(
            "(timeout_seconds IS NULL OR timeout_seconds > 0) AND (max_commands IS NULL OR max_commands > 0)"
            " AND (token_budget IS NULL OR token_budget > 0)",
            name="agent_profiles_limits_check",
        ),
        sa.PrimaryKeyConstraint("id", name="agent_profiles_pkey"),
    )
    op.create_index("agent_profiles_name_key", "agent_profiles", [sa.text("lower(name)")], unique=True)

    op.create_table(
        "agent_sessions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("agent_profile_id", sa.Uuid(), nullable=True),
        sa.Column("profile_name", sa.Text(), nullable=False),
        sa.Column("backend", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("title", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("backend IN ('litellm', 'acp')", name="agent_sessions_backend_check"),
        # No cascade: a person whose conversations are kept cannot be deleted with them.
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="agent_sessions_user_id_fkey"),
        # The profile's name, backend and model stay as they were at the start.
        sa.ForeignKeyConstraint(
            ["agent_profile_id"],
            ["agent_profiles.id"],
            ondelete="SET NULL",
            name="agent_sessions_agent_profile_id_fkey",
        ),
        sa.PrimaryKeyConstraint("id", name="agent_sessions_pkey"),
    )
    op.create_index("agent_sessions_user_id_idx", "agent_sessions", ["user_id"])
    op.create_index("agent_sessions_started_idx", "agent_sessions", ["started_at"])

    op.create_table(
        "tool_calls",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("tool", sa.Text(), nullable=False),
        sa.Column("arguments", postgresql.JSONB(), nullable=False),
        sa.Column("risk_class", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("tool ~ '^[a-z][a-z0-9_]{0,63}$'", name="tool_calls_tool_check"),
        sa.CheckConstraint(f"risk_class IN ({_in(RISK_CLASSES)})", name="tool_calls_risk_class_check"),
        sa.CheckConstraint(f"state IN ({_in(TOOL_CALL_STATES)})", name="tool_calls_state_check"),
        # A forbidden call is only ever blocked.
        sa.CheckConstraint("risk_class <> 'forbidden' OR state = 'blocked'", name="tool_calls_forbidden_check"),
        sa.ForeignKeyConstraint(["session_id"], ["agent_sessions.id"], name="tool_calls_session_id_fkey"),
        sa.PrimaryKeyConstraint("id", name="tool_calls_pkey"),
    )
    op.create_index("tool_calls_session_id_idx", "tool_calls", ["session_id"])

    op.create_table(
        "agent_messages",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        # Assigned by the database: the order of a conversation's transcript.
        sa.Column("seq", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("content", postgresql.JSONB(), nullable=False),
        sa.Column("author_id", sa.Uuid(), nullable=True),
        sa.Column("tool_call_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(f"role IN ({_in(MESSAGE_ROLES)})", name="agent_messages_role_check"),
        # Only a person's message has an author.
        sa.CheckConstraint("author_id IS NULL OR role = 'user'", name="agent_messages_author_check"),
        sa.ForeignKeyConstraint(
            ["session_id"], ["agent_sessions.id"], ondelete="CASCADE", name="agent_messages_session_id_fkey"
        ),
        sa.ForeignKeyConstraint(["author_id"], ["users.id"], name="agent_messages_author_id_fkey"),
        sa.ForeignKeyConstraint(["tool_call_id"], ["tool_calls.id"], name="agent_messages_tool_call_id_fkey"),
        sa.PrimaryKeyConstraint("id", name="agent_messages_pkey"),
        sa.UniqueConstraint("session_id", "seq", name="agent_messages_session_id_seq_key"),
    )

    # The API: profiles are managed by people; a person starts, renames and ends a conversation and writes to it; tool
    # calls are only shown.
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON agent_profiles TO {API}")
    op.execute(f"GRANT SELECT, INSERT ON agent_sessions TO {API}")
    op.execute(f"GRANT UPDATE (title, ended_at) ON agent_sessions TO {API}")
    op.execute(f"GRANT SELECT, INSERT ON agent_messages TO {API}")
    op.execute(f"GRANT SELECT ON tool_calls TO {API}")

    op.execute(f"GRANT USAGE ON SCHEMA public TO {AGENT}, {GATEWAY}")
    # The worker reads its profile, renames and ends its conversation, and writes the transcript.
    op.execute(f"GRANT SELECT ON agent_profiles TO {AGENT}")
    op.execute(f"GRANT SELECT ON agent_sessions TO {AGENT}")
    op.execute(f"GRANT UPDATE (title, ended_at) ON agent_sessions TO {AGENT}")
    op.execute(f"GRANT SELECT, INSERT ON agent_messages TO {AGENT}")
    # The gateway records each tool call with its risk class and sets its outcome; it never reads a transcript.
    op.execute(f"GRANT SELECT ON agent_sessions TO {GATEWAY}")
    op.execute(f"GRANT SELECT, INSERT ON tool_calls TO {GATEWAY}")
    op.execute(f"GRANT UPDATE (state, detail, finished_at) ON tool_calls TO {GATEWAY}")


def downgrade() -> None:
    op.drop_table("agent_messages")
    op.drop_table("tool_calls")
    op.drop_table("agent_sessions")
    op.drop_table("agent_profiles")
    for role in (AGENT, GATEWAY):
        op.execute(f"DROP OWNED BY {role}")
        op.execute(f"DROP ROLE {role}")
