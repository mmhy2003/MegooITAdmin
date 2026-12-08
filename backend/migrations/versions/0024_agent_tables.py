"""the agent core: profiles, conversations, transcripts, tool calls, approvals, executions and the command allowlist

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
EXECUTOR = "megooitadmin_executor"
# app.audit.events.RiskClass when this migration was written.
RISK_CLASSES = ("platform_read", "server_read", "change", "destructive", "forbidden")
TOOL_CALL_STATES = ("pending", "run", "rejected", "blocked", "failed")
MESSAGE_ROLES = ("user", "assistant", "tool", "system")
# The classes a person approves: a platform read runs nothing on a server, and a forbidden call is never approved.
APPROVAL_RISK_CLASSES = ("server_read", "change", "destructive")
APPROVAL_STATES = ("pending", "approved", "rejected", "expired", "replaced")
# What the API sets when a person decides an approval, and what the executor sets when an execution ends.
DECISION_COLUMNS = (
    "state",
    "approver_id",
    "approved_at",
    "second_approver_id",
    "second_approved_at",
    "second_factor_at",
    "rejected_by_id",
    "reason",
    "decided_at",
    "expires_at",
)
RESULT_COLUMNS = (
    "finished_at",
    "exit_status",
    "timed_out",
    "error",
    "output",
    "output_bytes",
    "truncated",
    "duration_ms",
    "shell",
)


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

    op.create_table(
        "command_allowlist",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("server_id", sa.Uuid(), nullable=True),
        sa.Column("server_name", sa.Text(), nullable=False),
        sa.Column("command", sa.Text(), nullable=False),
        sa.Column("created_by_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("removed_by_id", sa.Uuid(), nullable=True),
        sa.CheckConstraint("char_length(command) BETWEEN 1 AND 16384", name="command_allowlist_command_check"),
        sa.CheckConstraint("(removed_at IS NULL) = (removed_by_id IS NULL)", name="command_allowlist_removed_check"),
        # The server's name stays when the server is deleted.
        sa.ForeignKeyConstraint(
            ["server_id"], ["servers.id"], ondelete="SET NULL", name="command_allowlist_server_id_fkey"
        ),
        sa.ForeignKeyConstraint(["created_by_id"], ["users.id"], name="command_allowlist_created_by_id_fkey"),
        sa.ForeignKeyConstraint(["removed_by_id"], ["users.id"], name="command_allowlist_removed_by_id_fkey"),
        sa.PrimaryKeyConstraint("id", name="command_allowlist_pkey"),
    )
    # A command is on a server's allowlist once. Commands can be 16 KiB, too long for a btree key: the index uses md5.
    op.create_index(
        "command_allowlist_live_key",
        "command_allowlist",
        ["server_id", sa.text("md5(command)")],
        unique=True,
        postgresql_where=sa.text("removed_at IS NULL"),
    )

    op.create_table(
        "approvals",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tool_call_id", sa.Uuid(), nullable=False),
        sa.Column("step", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("server_id", sa.Uuid(), nullable=True),
        sa.Column("server_name", sa.Text(), nullable=False),
        sa.Column("command", sa.Text(), nullable=False),
        sa.Column("secret_names", postgresql.ARRAY(sa.Text()), server_default=sa.text("'{}'"), nullable=False),
        sa.Column("risk_class", sa.Text(), nullable=False),
        # Filled in by the database from the server, the command and the secret names (0025).
        sa.Column("request_hash", sa.LargeBinary(), nullable=False),
        sa.Column("state", sa.Text(), server_default=sa.text("'pending'"), nullable=False),
        sa.Column("replaces_id", sa.Uuid(), nullable=True),
        sa.Column("edited_by_id", sa.Uuid(), nullable=True),
        sa.Column("approver_id", sa.Uuid(), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("second_approver_id", sa.Uuid(), nullable=True),
        sa.Column("second_approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("second_factor_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rejected_by_id", sa.Uuid(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "expires_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now() + interval '15 minutes'"),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("step >= 1", name="approvals_step_check"),
        sa.CheckConstraint(f"risk_class IN ({_in(APPROVAL_RISK_CLASSES)})", name="approvals_risk_class_check"),
        # approvals_state_check is the trigger that guards the decision (0025).
        sa.CheckConstraint(f"state IN ({_in(APPROVAL_STATES)})", name="approvals_state_value_check"),
        sa.CheckConstraint("char_length(command) BETWEEN 1 AND 16384", name="approvals_command_check"),
        sa.CheckConstraint("cardinality(secret_names) <= 16", name="approvals_secret_names_check"),
        sa.CheckConstraint("octet_length(request_hash) = 32", name="approvals_request_hash_check"),
        sa.CheckConstraint(
            "state <> 'approved' OR (approver_id IS NOT NULL AND approved_at IS NOT NULL)",
            name="approvals_approved_check",
        ),
        # A destructive command needs a second admin or the approver's second factor.
        sa.CheckConstraint(
            "state <> 'approved' OR risk_class <> 'destructive' OR second_approver_id IS NOT NULL"
            " OR second_factor_at IS NOT NULL",
            name="approvals_destructive_check",
        ),
        sa.CheckConstraint(
            "(second_approver_id IS NULL) = (second_approved_at IS NULL) AND (second_approver_id IS NULL"
            " OR (approver_id IS NOT NULL AND second_approver_id <> approver_id))",
            name="approvals_second_approver_check",
        ),
        # A rejection carries the admin's reason back to the agent.
        sa.CheckConstraint(
            "state <> 'rejected' OR (rejected_by_id IS NOT NULL AND reason IS NOT NULL AND reason <> '')",
            name="approvals_rejected_check",
        ),
        sa.CheckConstraint("(state = 'pending') = (decided_at IS NULL)", name="approvals_decided_check"),
        # An edited command is a new approval that replaces the old one, under the editor's name.
        sa.CheckConstraint("(replaces_id IS NULL) = (edited_by_id IS NULL)", name="approvals_edit_check"),
        sa.ForeignKeyConstraint(["tool_call_id"], ["tool_calls.id"], name="approvals_tool_call_id_fkey"),
        sa.ForeignKeyConstraint(["server_id"], ["servers.id"], ondelete="SET NULL", name="approvals_server_id_fkey"),
        sa.ForeignKeyConstraint(["replaces_id"], ["approvals.id"], name="approvals_replaces_id_fkey"),
        sa.ForeignKeyConstraint(["edited_by_id"], ["users.id"], name="approvals_edited_by_id_fkey"),
        sa.ForeignKeyConstraint(["approver_id"], ["users.id"], name="approvals_approver_id_fkey"),
        sa.ForeignKeyConstraint(["second_approver_id"], ["users.id"], name="approvals_second_approver_id_fkey"),
        sa.ForeignKeyConstraint(["rejected_by_id"], ["users.id"], name="approvals_rejected_by_id_fkey"),
        sa.PrimaryKeyConstraint("id", name="approvals_pkey"),
        sa.UniqueConstraint("replaces_id", name="approvals_replaces_id_key"),
    )
    op.create_index("approvals_tool_call_id_idx", "approvals", ["tool_call_id"])
    op.create_index(
        "approvals_pending_idx", "approvals", ["expires_at"], postgresql_where=sa.text("state = 'pending'")
    )

    op.create_table(
        "executions",
        # Made by the executor.
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("approval_id", sa.Uuid(), nullable=True),
        sa.Column("allowlist_id", sa.Uuid(), nullable=True),
        sa.Column("server_id", sa.Uuid(), nullable=True),
        sa.Column("server_name", sa.Text(), nullable=False),
        sa.Column("command", sa.Text(), nullable=False),
        sa.Column("secret_names", postgresql.ARRAY(sa.Text()), server_default=sa.text("'{}'"), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("exit_status", sa.Integer(), nullable=True),
        sa.Column("timed_out", sa.Boolean(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        # Redacted and cut to the size cap.
        sa.Column("output", sa.Text(), nullable=True),
        sa.Column("output_bytes", sa.Integer(), nullable=True),
        sa.Column("truncated", sa.Boolean(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("shell", sa.Text(), nullable=True),
        # Exactly one basis: an approval or an allowlist entry.
        sa.CheckConstraint("(approval_id IS NULL) <> (allowlist_id IS NULL)", name="executions_basis_check"),
        sa.CheckConstraint("char_length(command) BETWEEN 1 AND 16384", name="executions_command_check"),
        sa.CheckConstraint("cardinality(secret_names) <= 16", name="executions_secret_names_check"),
        sa.CheckConstraint("shell IN ('bash', 'sh')", name="executions_shell_check"),
        # No result before the execution ends.
        sa.CheckConstraint(
            "finished_at IS NOT NULL OR (exit_status IS NULL AND timed_out IS NULL AND error IS NULL"
            " AND output IS NULL AND output_bytes IS NULL AND truncated IS NULL AND duration_ms IS NULL"
            " AND shell IS NULL)",
            name="executions_result_check",
        ),
        sa.ForeignKeyConstraint(["approval_id"], ["approvals.id"], name="executions_approval_id_fkey"),
        sa.ForeignKeyConstraint(["allowlist_id"], ["command_allowlist.id"], name="executions_allowlist_id_fkey"),
        sa.ForeignKeyConstraint(["server_id"], ["servers.id"], ondelete="SET NULL", name="executions_server_id_fkey"),
        sa.PrimaryKeyConstraint("id", name="executions_pkey"),
        # An approval is used once.
        sa.UniqueConstraint("approval_id", name="executions_approval_id_key"),
    )
    op.create_index("executions_allowlist_id_idx", "executions", ["allowlist_id"])
    op.create_index("executions_started_idx", "executions", ["started_at"])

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

    # A person decides an approval, or edits its command into a new one that replaces it, and adds and removes
    # allowlist entries. The API shows the executions and never makes one.
    op.execute(f"GRANT SELECT, INSERT ON approvals TO {API}")
    op.execute(f"GRANT UPDATE ({', '.join(DECISION_COLUMNS)}) ON approvals TO {API}")
    op.execute(f"GRANT SELECT ON executions TO {API}")
    op.execute(f"GRANT SELECT, INSERT ON command_allowlist TO {API}")
    op.execute(f"GRANT UPDATE (removed_at, removed_by_id) ON command_allowlist TO {API}")
    # The gateway asks for an approval of each command a tool call would run and checks the allowlist; it decides none.
    op.execute(f"GRANT SELECT, INSERT ON approvals TO {GATEWAY}")
    op.execute(f"GRANT SELECT ON command_allowlist TO {GATEWAY}")
    # The executor reads the approval or allowlist entry its execution names, and records the execution and its result.
    op.execute(f"GRANT SELECT ON approvals TO {EXECUTOR}")
    op.execute(f"GRANT SELECT, INSERT ON executions TO {EXECUTOR}")
    op.execute(f"GRANT UPDATE ({', '.join(RESULT_COLUMNS)}) ON executions TO {EXECUTOR}")
    op.execute(f"GRANT SELECT ON command_allowlist TO {EXECUTOR}")


def downgrade() -> None:
    op.drop_table("executions")
    op.drop_table("approvals")
    op.drop_table("command_allowlist")
    op.drop_table("agent_messages")
    op.drop_table("tool_calls")
    op.drop_table("agent_sessions")
    op.drop_table("agent_profiles")
    for role in (AGENT, GATEWAY):
        op.execute(f"DROP OWNED BY {role}")
        op.execute(f"DROP ROLE {role}")
