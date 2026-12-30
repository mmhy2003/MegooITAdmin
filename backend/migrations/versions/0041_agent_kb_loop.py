"""The agent's knowledge loop: write-ups, the commands and sessions behind a resolution, server facts, summaries.

Revision ID: 0041
Revises: 0040
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0041"
down_revision: str | None = "0040"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

API, AGENT = "megooitadmin_api", "megooitadmin_agent"
GATEWAY, RELAY = "megooitadmin_gateway", "megooitadmin_relay"
KINDS = ("containers", "processes", "services", "logins", "updates", "certificates")
WRITE_UP_STATES = ("running", "done", "nothing_written", "stopped", "failed", "skipped")
EXECUTION_COLUMNS = "id, tool_call_id, server_id, exit_status, error, started_at, finished_at"
NOW = sa.text("now()")


def _in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def _check(table: str, name: str, condition: str) -> None:
    op.drop_constraint(name, table, type_="check")
    op.create_check_constraint(name, table, condition)


def upgrade() -> None:
    when = sa.DateTime(timezone=True)
    op.create_table(
        "agent_write_ups",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text()),
        sa.Column("attempt", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("started_at", when, server_default=NOW, nullable=False),
        sa.Column("finished_at", when),
        sa.Column("entry_id", sa.Uuid()),
        sa.Column("entry_version", sa.Integer()),
        sa.Column("input_tokens", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("output_tokens", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("cost_microusd", sa.BigInteger()),
        sa.CheckConstraint(f"state IN ({_in(WRITE_UP_STATES)})", name="agent_write_ups_state_check"),
        sa.CheckConstraint("(state = 'running') = (finished_at IS NULL)", name="agent_write_ups_finished_check"),
        sa.CheckConstraint("attempt BETWEEN 1 AND 2", name="agent_write_ups_attempt_check"),
        sa.CheckConstraint(
            "input_tokens >= 0 AND output_tokens >= 0 AND coalesce(cost_microusd, 0) >= 0",
            name="agent_write_ups_usage_check",
        ),
        sa.ForeignKeyConstraint(
            ["session_id"], ["agent_sessions.id"], ondelete="CASCADE", name="agent_write_ups_session_id_fkey"
        ),
        sa.ForeignKeyConstraint(
            ["entry_id"], ["kb_entries.id"], ondelete="SET NULL", name="agent_write_ups_entry_id_fkey"
        ),
        sa.PrimaryKeyConstraint("id", name="agent_write_ups_pkey"),
    )
    op.create_index("agent_write_ups_session_idx", "agent_write_ups", ["session_id", "started_at"])
    op.create_index(
        "agent_write_ups_running_key", "agent_write_ups", ["session_id"], unique=True,
        postgresql_where=sa.text("state = 'running'"),
    )
    op.create_table(
        "kb_entry_commands",
        sa.Column("entry_id", sa.Uuid(), nullable=False),
        sa.Column("execution_id", sa.Uuid(), nullable=False),
        sa.Column("linked_version", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["entry_id"], ["kb_entries.id"], ondelete="CASCADE", name="kb_entry_commands_entry_id_fkey"
        ),
        sa.ForeignKeyConstraint(["execution_id"], ["executions.id"], name="kb_entry_commands_execution_id_fkey"),
        sa.PrimaryKeyConstraint("entry_id", "execution_id", name="kb_entry_commands_pkey"),
    )
    op.create_table(
        "kb_worked",
        sa.Column("entry_id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("evidence", sa.Text(), nullable=False),
        sa.Column("server_id", sa.Uuid()),
        sa.Column("server_name", sa.Text(), nullable=False),
        sa.Column("group_name", sa.Text(), nullable=False),
        sa.Column("worked_at", when, server_default=NOW, nullable=False),
        sa.CheckConstraint("char_length(evidence) BETWEEN 1 AND 500", name="kb_worked_evidence_check"),
        sa.ForeignKeyConstraint(["entry_id"], ["kb_entries.id"], ondelete="CASCADE", name="kb_worked_entry_id_fkey"),
        sa.ForeignKeyConstraint(["session_id"], ["agent_sessions.id"], name="kb_worked_session_id_fkey"),
        sa.ForeignKeyConstraint(["server_id"], ["servers.id"], ondelete="SET NULL", name="kb_worked_server_id_fkey"),
        sa.PrimaryKeyConstraint("entry_id", "session_id", name="kb_worked_pkey"),
    )
    op.create_table(
        "kb_facts",
        sa.Column("entry_id", sa.Uuid(), nullable=False),
        sa.Column("server_id", sa.Uuid(), nullable=False),
        sa.Column("data", postgresql.JSONB(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("data_at", when, nullable=False),
        sa.Column("refreshed_at", when, nullable=False),
        sa.ForeignKeyConstraint(["entry_id"], ["kb_entries.id"], ondelete="CASCADE", name="kb_facts_entry_id_fkey"),
        sa.ForeignKeyConstraint(["server_id"], ["servers.id"], ondelete="CASCADE", name="kb_facts_server_id_fkey"),
        sa.PrimaryKeyConstraint("entry_id", name="kb_facts_pkey"),
        sa.UniqueConstraint("server_id", name="kb_facts_server_id_key"),
    )
    for name in ("promoted_from_id", "agent_session_id", "reader_user_id"):
        op.add_column("kb_entries", sa.Column(name, sa.Uuid()))
    op.add_column(
        "kb_entries",
        sa.Column("touched_group_ids", postgresql.ARRAY(sa.Uuid()), server_default=sa.text("'{}'"), nullable=False),
    )
    op.create_foreign_key(
        "kb_entries_promoted_from_id_fkey", "kb_entries", "kb_entries", ["promoted_from_id"], ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        "kb_entries_agent_session_id_fkey", "kb_entries", "agent_sessions", ["agent_session_id"], ["id"]
    )
    op.create_foreign_key(
        "kb_entries_reader_user_id_fkey", "kb_entries", "users", ["reader_user_id"], ["id"], ondelete="SET NULL"
    )
    op.create_unique_constraint("kb_entries_promoted_from_id_key", "kb_entries", ["promoted_from_id"])
    op.create_unique_constraint("kb_entries_agent_session_id_key", "kb_entries", ["agent_session_id"])
    _check("kb_entries", "kb_entries_state_check", "state IN ('verified', 'unreviewed', 'platform')")
    _check("kb_versions", "kb_versions_author_type_check", "author_type IN ('human', 'agent', 'platform')")
    _check("kb_versions", "kb_versions_author_check", "(author_type = 'agent') = (agent_session_id IS NOT NULL)")
    op.create_check_constraint("kb_versions_body_check", "kb_versions", "body <> '' OR author_type = 'platform'")
    op.add_column("agent_sessions", sa.Column("summary_state", sa.Text(), server_default="due", nullable=False))
    op.execute("UPDATE agent_sessions SET summary_state = 'none' WHERE ended_at IS NOT NULL")
    op.create_check_constraint(
        "agent_sessions_summary_state_check", "agent_sessions", "summary_state IN ('due', 'written', 'none')"
    )
    op.create_index(
        "agent_sessions_summary_due_idx", "agent_sessions", ["ended_at"],
        postgresql_where=sa.text("summary_state = 'due' AND ended_at IS NOT NULL"),
    )
    _check("server_checks", "server_checks_kind_check", f"kind IN ({_in((*KINDS, 'system'))})")

    op.execute(f"GRANT SELECT ON agent_write_ups, kb_worked, kb_entry_commands TO {API}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON kb_facts TO {API}")
    op.execute(f"GRANT UPDATE (summary_state) ON agent_sessions TO {API}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON agent_write_ups TO {AGENT}")
    op.execute(f"GRANT SELECT (risk_class, finished_at) ON tool_calls TO {AGENT}")
    op.execute(f"GRANT SELECT, INSERT ON kb_entry_commands, kb_worked TO {GATEWAY}")
    op.execute(f"GRANT SELECT ON kb_facts TO {GATEWAY}")
    op.execute(f"GRANT SELECT ({EXECUTION_COLUMNS}) ON executions TO {GATEWAY}")
    op.execute(f"GRANT SELECT (session_id, state) ON agent_write_ups TO {GATEWAY}, {RELAY}")


def downgrade() -> None:
    op.execute(f"REVOKE SELECT ({EXECUTION_COLUMNS}) ON executions FROM {GATEWAY}")
    op.execute(f"REVOKE SELECT (risk_class, finished_at) ON tool_calls FROM {AGENT}")
    op.execute(f"REVOKE UPDATE (summary_state) ON agent_sessions FROM {API}")
    op.execute("DELETE FROM server_checks WHERE kind = 'system'")
    _check("server_checks", "server_checks_kind_check", f"kind IN ({_in(KINDS)})")
    op.drop_index("agent_sessions_summary_due_idx", table_name="agent_sessions")
    op.drop_column("agent_sessions", "summary_state")
    for table in ("agent_write_ups", "kb_entry_commands", "kb_worked", "kb_facts"):
        op.drop_table(table)
    # What only the platform wrote goes; an entry a person or an agent wrote since keeps its own versions.
    op.execute("DELETE FROM kb_entries WHERE state = 'platform'")
    op.execute("DELETE FROM kb_versions WHERE author_type = 'platform'")
    op.drop_constraint("kb_versions_body_check", "kb_versions", type_="check")
    _check("kb_versions", "kb_versions_author_check", "(author_type = 'human') = (agent_session_id IS NULL)")
    _check("kb_versions", "kb_versions_author_type_check", "author_type IN ('human', 'agent')")
    _check("kb_entries", "kb_entries_state_check", "state IN ('verified', 'unreviewed')")
    for name in ("touched_group_ids", "reader_user_id", "agent_session_id", "promoted_from_id"):
        op.drop_column("kb_entries", name)
