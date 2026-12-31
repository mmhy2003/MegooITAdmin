"""Search: the outbox of changes, the state of the indexes and the rebuilds, the indexer's role, and the vault door's
seventh caller

Revision ID: 0042
Revises: 0041
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0042"
down_revision: str | None = "0041"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

API, INDEXER = "megooitadmin_api", "megooitadmin_indexer"
OLD_CALLERS = ("backend", "collector", "logs", "gateway", "agent", "relay")
CALLERS = (*OLD_CALLERS, "indexer")
# What a row of the outbox names: one item, or an item with the documents that follow it, which the indexer expands.
ENTITIES = ("server", "server_group", "kb_entry", "agent_session", "remote_session", "proposal", "secret", "user",
            "audit_event")
EXPANDING = ("server_and_linked", "group_and_servers", "proposal_and_session")
REASONS = ("command", "first_start", "settings_changed", "drift", "secret_changed")
REBUILD_STATES = ("waiting", "running", "done", "failed")
TABLE_GRANTS = (
    ("search_outbox", "SELECT, INSERT, UPDATE, DELETE"),
    ("search_indexes", "SELECT, INSERT, UPDATE"),
    ("search_rebuilds", "SELECT, INSERT, UPDATE"),
    # It audits each rebuild.
    ("audit_log", "INSERT"),
    ("audit_chain_head", "SELECT, UPDATE"),
)
# Only the columns a document needs. Never a secret's value, a password hash, an authenticator's secret, a provider key
# or the output of a command.
COLUMN_GRANTS = (
    ("server_groups", "id, name, description, created_at"),
    ("servers", "id, server_group_id, name, address, os, role, updated_at"),
    ("server_tags", "server_id, tag"),
    ("kb_entries", "id, server_group_id, type, title, tags, current_version, reader_user_id, updated_at"),
    ("kb_versions", "entry_id, number, body"),
    ("kb_entry_servers", "entry_id, server_id"),
    ("agent_sessions", "id, user_id, title, started_at, ended_at"),
    ("agent_messages", "session_id, seq, role, content"),
    ("tool_calls", "id, session_id, arguments, state, detail, created_at"),
    ("approvals", "id, tool_call_id, step, server_id, server_name, command, secret_names, kind, state, reason,"
                  " created_at, decided_at"),
    ("remote_sessions", "id, user_id, server_name, server_group_id, account, reason, started_at, ended_at"),
    ("secrets", "id, server_group_id, name, description, type, env_var, value_set_at, updated_at"),
    ("users", "id, name, email, platform_role, disabled_at, created_at"),
    ("role_grants", "user_id, role"),
    ("audit_log", "seq, time, actor_type, actor_id, actor_name, on_behalf_of_id, on_behalf_of_name, action,"
                  " target_type, target_id, target_name, context, reason, change, result, result_detail"),
)
NOW = sa.text("now()")


def _in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


def _caller_check(callers: tuple[str, ...]) -> None:
    op.drop_constraint("vault_openings_caller_check", "vault_openings", type_="check")
    op.create_check_constraint("vault_openings_caller_check", "vault_openings", f"caller IN ({_in(callers)})")


def upgrade() -> None:
    when = sa.DateTime(timezone=True)
    op.create_table(
        "search_outbox",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("entity", sa.Text(), nullable=False),
        sa.Column("entity_id", sa.Text(), nullable=False),
        sa.Column("hide_first", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("created_at", when, server_default=NOW, nullable=False),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("next_try_at", when, server_default=NOW, nullable=False),
        sa.Column("task_uid", sa.BigInteger()),
        sa.Column("last_error", sa.Text()),
        sa.Column("done_at", when),
        sa.CheckConstraint(f"entity IN ({_in(ENTITIES + EXPANDING)})", name="search_outbox_entity_check"),
        sa.PrimaryKeyConstraint("id", name="search_outbox_pkey"),
    )
    op.create_index(
        "search_outbox_due_idx", "search_outbox", ["next_try_at", "id"], postgresql_where=sa.text("done_at IS NULL")
    )
    op.create_table(
        "search_indexes",
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("settings_version", sa.Integer(), nullable=False),
        sa.Column("built_at", when, nullable=False),
        sa.Column("documents", sa.BigInteger(), nullable=False),
        sa.Column("index_created_at", sa.Text(), nullable=False),
        sa.Column("checked_at", when, server_default=NOW, nullable=False),
        sa.PrimaryKeyConstraint("name", name="search_indexes_pkey"),
    )
    op.create_table(
        "search_rebuilds",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("asked_by", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("indexes", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("state", sa.Text(), server_default="waiting", nullable=False),
        sa.Column("asked_at", when, server_default=NOW, nullable=False),
        sa.Column("started_at", when),
        sa.Column("finished_at", when),
        sa.Column("progress", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("error", sa.Text()),
        sa.CheckConstraint(f"reason IN ({_in(REASONS)})", name="search_rebuilds_reason_check"),
        sa.CheckConstraint("cardinality(indexes) >= 1", name="search_rebuilds_indexes_check"),
        sa.CheckConstraint(f"state IN ({_in(REBUILD_STATES)})", name="search_rebuilds_state_check"),
        sa.PrimaryKeyConstraint("id", name="search_rebuilds_pkey"),
    )

    # Like megooitadmin_relay (0036), without login until the entrypoint gives it its password.
    op.execute(
        f"""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{INDEXER}') THEN
                CREATE ROLE {INDEXER} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
            END IF;
        END
        $$
        """
    )
    for table, privileges in TABLE_GRANTS:
        op.execute(f"GRANT {privileges} ON {table} TO {INDEXER}")
    for table, columns in COLUMN_GRANTS:
        op.execute(f"GRANT SELECT ({columns}) ON {table} TO {INDEXER}")
    # make reindex asks for a rebuild and shows how it goes. The other two tables stay closed to the backend.
    op.execute(f"GRANT SELECT, INSERT ON search_rebuilds TO {API}")

    _caller_check(CALLERS)


def downgrade() -> None:
    op.execute("DELETE FROM vault_openings WHERE caller = 'indexer'")
    _caller_check(OLD_CALLERS)

    for table, columns in reversed(COLUMN_GRANTS):
        op.execute(f"REVOKE SELECT ({columns}) ON {table} FROM {INDEXER}")
    for table, privileges in reversed(TABLE_GRANTS):
        op.execute(f"REVOKE {privileges} ON {table} FROM {INDEXER}")
    op.execute(f"DROP OWNED BY {INDEXER}")
    op.execute(f"DROP ROLE {INDEXER}")

    for table in ("search_rebuilds", "search_indexes", "search_outbox"):
        op.drop_table(table)
