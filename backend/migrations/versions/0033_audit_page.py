"""audit page: the search text of an event and its trigram index, lookup indexes on audit_log, saved views

Revision ID: 0033
Revises: 0032
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0033"
down_revision: str | None = "0032"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

API = "megooitadmin_api"
SEARCH_TEXT_SIGNATURE = "audit_search_text(text, text, text, text, text, jsonb, jsonb)"

# The text a search looks in: the names and the reason, then the string values (never the keys) of the result detail
# and the change. IMMUTABLE, so an expression index can hold it.
SEARCH_TEXT_FUNCTION = """
CREATE FUNCTION audit_search_text(action text, actor_name text, on_behalf_of_name text, target_name text,
                                  reason text, result_detail jsonb, change jsonb) RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
  SELECT concat_ws(' ', action, actor_name, on_behalf_of_name, target_name, reason,
    (SELECT string_agg(v #>> '{}', ' ') FROM jsonb_path_query(coalesce(result_detail, '{}'::jsonb),
        'strict $.** ? (@.type() == "string")') AS v),
    (SELECT string_agg(v #>> '{}', ' ') FROM jsonb_path_query(coalesce(change, '{}'::jsonb),
        'strict $.** ? (@.type() == "string")') AS v))
$$
"""

# The btree lookups of the Audit page and the Audit tabs, newest first.
LOOKUP_INDEXES: dict[str, list[str]] = {
    "audit_log_actor_id_time_idx": ["actor_id"],
    "audit_log_on_behalf_of_id_time_idx": ["on_behalf_of_id"],
    "audit_log_target_time_idx": ["target_type", "target_id"],
    "audit_log_action_time_idx": ["action"],
}


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.execute(SEARCH_TEXT_FUNCTION)
    op.execute(
        "CREATE INDEX audit_log_search_idx ON audit_log USING gin (audit_search_text(action, actor_name,"
        " on_behalf_of_name, target_name, reason, result_detail, change) gin_trgm_ops)"
    )
    # The chain looks events up by the IDs in their context.
    op.create_index(
        "audit_log_context_idx",
        "audit_log",
        ["context"],
        postgresql_using="gin",
        postgresql_ops={"context": "jsonb_path_ops"},
    )
    for name, columns in LOOKUP_INDEXES.items():
        op.create_index(name, "audit_log", [*columns, sa.text("time DESC")])

    op.create_table(
        "audit_saved_views",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("shared", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("view", sa.Text(), nullable=False),
        sa.Column("filters", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("char_length(name) BETWEEN 1 AND 80", name="audit_saved_views_name_check"),
        sa.CheckConstraint("view IN ('timeline', 'approvals', 'human', 'ai')", name="audit_saved_views_view_check"),
        sa.ForeignKeyConstraint(
            ["owner_id"], ["users.id"], ondelete="CASCADE", name="audit_saved_views_owner_id_fkey"
        ),
        sa.PrimaryKeyConstraint("id", name="audit_saved_views_pkey"),
    )
    # A person's view names are unique without regard to case.
    op.create_index(
        "audit_saved_views_owner_id_name_key", "audit_saved_views", ["owner_id", sa.text("lower(name)")], unique=True
    )

    # A person saves, replaces and deletes their own views; the Owner any shared one.
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON audit_saved_views TO {API}")


def downgrade() -> None:
    op.drop_table("audit_saved_views")
    for name in LOOKUP_INDEXES:
        op.drop_index(name, table_name="audit_log")
    op.drop_index("audit_log_context_idx", table_name="audit_log")
    op.drop_index("audit_log_search_idx", table_name="audit_log")
    op.execute(f"DROP FUNCTION {SEARCH_TEXT_SIGNATURE}")
    # pg_trgm stays: it is harmless, and the upgrade creates it only if it is missing.
