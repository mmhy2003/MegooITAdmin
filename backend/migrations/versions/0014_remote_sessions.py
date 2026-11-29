"""remote sessions: terminal sessions, the codes verified for them, and a group's remote access policy

Revision ID: 0014
Revises: 0013
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

API = "megooitadmin_api"


def upgrade() -> None:
    op.add_column(
        "server_groups", sa.Column("session_require_reason", sa.Boolean(), server_default=sa.false(), nullable=False)
    )
    op.add_column(
        "server_groups",
        sa.Column("session_require_second_factor", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.add_column("server_groups", sa.Column("session_hours", postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.add_column(
        "server_groups",
        sa.Column("session_idle_minutes", sa.SmallInteger(), server_default=sa.text("15"), nullable=False),
    )
    op.create_check_constraint(
        "server_groups_session_idle_minutes_check", "server_groups", "session_idle_minutes BETWEEN 1 AND 240"
    )

    op.create_table(
        "remote_sessions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("protocol", sa.Text(), server_default=sa.text("'ssh'"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("server_id", sa.Uuid(), nullable=True),
        sa.Column("server_name", sa.Text(), nullable=False),
        sa.Column("server_group_id", sa.Uuid(), nullable=False),
        sa.Column("account", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("source_ip", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("end_reason", sa.Text(), nullable=True),
        sa.Column("exit_status", sa.Integer(), nullable=True),
        sa.CheckConstraint("protocol = 'ssh'", name="remote_sessions_protocol_check"),
        sa.CheckConstraint("char_length(reason) BETWEEN 1 AND 500", name="remote_sessions_reason_check"),
        sa.CheckConstraint("(ended_at IS NULL) = (end_reason IS NULL)", name="remote_sessions_ended_check"),
        # Users are never deleted; the cascade is for the tests' clean-up.
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE", name="remote_sessions_user_id_fkey"),
        sa.ForeignKeyConstraint(
            ["server_id"], ["servers.id"], ondelete="SET NULL", name="remote_sessions_server_id_fkey"
        ),
        sa.PrimaryKeyConstraint("id", name="remote_sessions_pkey"),
    )
    # A person's open sessions, counted against the limit.
    op.create_index(
        "remote_sessions_open_idx", "remote_sessions", ["user_id"], postgresql_where=sa.text("ended_at IS NULL")
    )

    op.create_table(
        "session_verifications",
        sa.Column("auth_session_id", sa.Uuid(), nullable=False),
        sa.Column("server_group_id", sa.Uuid(), nullable=False),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["auth_session_id"],
            ["auth_sessions.id"],
            ondelete="CASCADE",
            name="session_verifications_auth_session_id_fkey",
        ),
        sa.ForeignKeyConstraint(
            ["server_group_id"],
            ["server_groups.id"],
            ondelete="CASCADE",
            name="session_verifications_server_group_id_fkey",
        ),
        sa.PrimaryKeyConstraint("auth_session_id", "server_group_id", name="session_verifications_pkey"),
    )

    # A terminal session is opened and later closed in place; the rows are kept as the record.
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON remote_sessions TO {API}")
    # A verified code is stored per sign-in and group, and refreshed in place; it goes with its sign-in.
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON session_verifications TO {API}")


def downgrade() -> None:
    op.drop_table("session_verifications")
    op.drop_table("remote_sessions")
    op.drop_constraint("server_groups_session_idle_minutes_check", "server_groups", type_="check")
    op.drop_column("server_groups", "session_idle_minutes")
    op.drop_column("server_groups", "session_hours")
    op.drop_column("server_groups", "session_require_second_factor")
    op.drop_column("server_groups", "session_require_reason")
