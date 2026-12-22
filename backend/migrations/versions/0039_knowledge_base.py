"""the knowledge base: entries, their versions and linked servers, and the vault openings of a group's or the whole
vault's redaction

Revision ID: 0039
Revises: 0038
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import VECTOR
from sqlalchemy.dialects import postgresql

revision: str = "0039"
down_revision: str | None = "0038"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

API = "megooitadmin_api"
EXECUTOR = "megooitadmin_executor"
OLD_KINDS = (
    "ssh-key",
    "desktop-password",
    "channel-secret",
    "email-password",
    "recording-key",
    "model-key",
    "agent-key",
    "redaction",
    "audit-export-signature",
)
NEW_KINDS = ("group-redaction", "vault-redaction")
VERIFICATION = "verified_at, verified_by_id, verified_by_name"


def _in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


def _kind_check(kinds: tuple[str, ...]) -> None:
    op.drop_constraint("vault_openings_kind_check", "vault_openings", type_="check")
    op.create_check_constraint("vault_openings_kind_check", "vault_openings", f"kind IN ({_in(kinds)})")


def upgrade() -> None:
    op.create_table(
        "kb_entries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("server_group_id", sa.Uuid(), nullable=True),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("tags", postgresql.ARRAY(sa.Text()), server_default=sa.text("'{}'"), nullable=False),
        sa.Column("profile_server_id", sa.Uuid(), nullable=True),
        sa.Column("current_version", sa.Integer(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("last_verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_verified_version", sa.Integer(), nullable=True),
        sa.Column("embedding", VECTOR(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "type IN ('server_profile', 'resolution', 'runbook', 'interaction_summary')", name="kb_entries_type_check"
        ),
        sa.CheckConstraint("state IN ('verified', 'unreviewed')", name="kb_entries_state_check"),
        sa.CheckConstraint("profile_server_id IS NULL OR type = 'server_profile'", name="kb_entries_profile_check"),
        sa.ForeignKeyConstraint(["server_group_id"], ["server_groups.id"], name="kb_entries_server_group_id_fkey"),
        sa.ForeignKeyConstraint(
            ["profile_server_id"], ["servers.id"], ondelete="SET NULL", name="kb_entries_profile_server_id_fkey"
        ),
        sa.PrimaryKeyConstraint("id", name="kb_entries_pkey"),
    )
    op.create_index(
        "kb_entries_profile_server_id_key",
        "kb_entries",
        ["profile_server_id"],
        unique=True,
        postgresql_where=sa.text("profile_server_id IS NOT NULL"),
    )
    op.create_index("kb_entries_tags_idx", "kb_entries", ["tags"], postgresql_using="gin")
    op.create_index("kb_entries_group_updated_idx", "kb_entries", ["server_group_id", "updated_at"])
    op.create_index("kb_entries_state_verified_idx", "kb_entries", ["state", "last_verified_at"])

    op.create_table(
        "kb_versions",
        sa.Column("entry_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("tags", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("servers", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("author_type", sa.Text(), nullable=False),
        sa.Column("author_user_id", sa.Uuid(), nullable=True),
        sa.Column("agent_session_id", sa.Uuid(), nullable=True),
        sa.Column("author_name", sa.Text(), nullable=False),
        sa.Column("redacted", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("masked", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("restored_from", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("verified_by_id", sa.Uuid(), nullable=True),
        sa.Column("verified_by_name", sa.Text(), nullable=True),
        sa.CheckConstraint("author_type IN ('human', 'agent')", name="kb_versions_author_type_check"),
        sa.CheckConstraint("(author_type = 'human') = (agent_session_id IS NULL)", name="kb_versions_author_check"),
        sa.ForeignKeyConstraint(
            ["entry_id"], ["kb_entries.id"], ondelete="CASCADE", name="kb_versions_entry_id_fkey"
        ),
        sa.ForeignKeyConstraint(
            ["author_user_id"], ["users.id"], ondelete="SET NULL", name="kb_versions_author_user_id_fkey"
        ),
        sa.ForeignKeyConstraint(
            ["agent_session_id"], ["agent_sessions.id"], name="kb_versions_agent_session_id_fkey"
        ),
        sa.ForeignKeyConstraint(
            ["verified_by_id"], ["users.id"], ondelete="SET NULL", name="kb_versions_verified_by_id_fkey"
        ),
        sa.PrimaryKeyConstraint("entry_id", "number", name="kb_versions_pkey"),
    )

    op.create_table(
        "kb_entry_servers",
        sa.Column("entry_id", sa.Uuid(), nullable=False),
        sa.Column("server_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["entry_id"], ["kb_entries.id"], ondelete="CASCADE", name="kb_entry_servers_entry_id_fkey"
        ),
        sa.ForeignKeyConstraint(
            ["server_id"], ["servers.id"], ondelete="CASCADE", name="kb_entry_servers_server_id_fkey"
        ),
        sa.PrimaryKeyConstraint("entry_id", "server_id", name="kb_entry_servers_pkey"),
    )
    op.create_index("kb_entry_servers_server_id_idx", "kb_entry_servers", ["server_id"])

    # The Owner and a group's Admins write entries. A version's content is never changed, only its verification;
    # links are replaced, never changed in place.
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON kb_entries TO {API}")
    op.execute(f"GRANT SELECT, INSERT ON kb_versions TO {API}")
    op.execute(f"GRANT UPDATE ({VERIFICATION}) ON kb_versions TO {API}")
    op.execute(f"GRANT SELECT, INSERT, DELETE ON kb_entry_servers TO {API}")
    # The vault door answers 404 for a group redaction of a group that does not exist.
    op.execute(f"GRANT SELECT (id) ON server_groups TO {EXECUTOR}")
    _kind_check((*OLD_KINDS, *NEW_KINDS))


def downgrade() -> None:
    op.execute(f"DELETE FROM vault_openings WHERE kind IN ({_in(NEW_KINDS)})")
    _kind_check(OLD_KINDS)
    op.execute(f"REVOKE SELECT (id) ON server_groups FROM {EXECUTOR}")
    op.execute(f"REVOKE SELECT, INSERT, DELETE ON kb_entry_servers FROM {API}")
    op.execute(f"REVOKE UPDATE ({VERIFICATION}) ON kb_versions FROM {API}")
    op.execute(f"REVOKE SELECT, INSERT ON kb_versions FROM {API}")
    op.execute(f"REVOKE SELECT, INSERT, UPDATE, DELETE ON kb_entries FROM {API}")
    op.drop_table("kb_entry_servers")
    op.drop_table("kb_versions")
    op.drop_table("kb_entries")
