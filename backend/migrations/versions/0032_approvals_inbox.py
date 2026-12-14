"""approvals inbox: proposal notices, deliveries of a proposal, dispatch marks, first views and the App address

Revision ID: 0032
Revises: 0031
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0032"
down_revision: str | None = "0031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

API = "megooitadmin_api"
NOTICE_TABLES = ("notification_channels", "notification_email")
PROPOSAL_NOTICES_CHECK = "proposal_notices IN ('off', 'all', 'change', 'destructive')"


def upgrade() -> None:
    # Every existing channel and the email start Off: nothing is sent until the Owner chooses.
    for table in NOTICE_TABLES:
        op.add_column(table, sa.Column("proposal_notices", sa.Text(), server_default=sa.text("'off'"), nullable=False))
        op.create_check_constraint(f"{table}_proposal_notices_check", table, PROPOSAL_NOTICES_CHECK)

    # A delivery is of an alert event or of a proposal, never both.
    op.alter_column("notification_deliveries", "event_id", nullable=True)
    op.add_column("notification_deliveries", sa.Column("proposal_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "notification_deliveries_proposal_id_fkey",
        "notification_deliveries",
        "tool_calls",
        ["proposal_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_check_constraint(
        "notification_deliveries_one_subject_check",
        "notification_deliveries",
        "(event_id IS NULL) <> (proposal_id IS NULL)",
    )
    op.drop_constraint("notification_deliveries_event_channel_key", "notification_deliveries", type_="unique")
    # One delivery per subject and channel, and one email per subject.
    op.create_unique_constraint(
        "notification_deliveries_subject_channel_key",
        "notification_deliveries",
        ["event_id", "proposal_id", "channel_id"],
        postgresql_nulls_not_distinct=True,
    )
    op.create_index("notification_deliveries_proposal_id_idx", "notification_deliveries", ["proposal_id"])

    op.create_table(
        "proposal_dispatches",
        sa.Column("tool_call_id", sa.Uuid(), nullable=False),
        sa.Column("dispatched_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tool_call_id"], ["tool_calls.id"], ondelete="CASCADE", name="proposal_dispatches_tool_call_id_fkey"
        ),
        sa.PrimaryKeyConstraint("tool_call_id", name="proposal_dispatches_pkey"),
    )

    op.create_table(
        "proposal_views",
        sa.Column("tool_call_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("viewed_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["tool_call_id"], ["tool_calls.id"], ondelete="CASCADE", name="proposal_views_tool_call_id_fkey"
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE", name="proposal_views_user_id_fkey"),
        sa.PrimaryKeyConstraint("tool_call_id", "user_id", name="proposal_views_pkey"),
    )

    op.create_table(
        "notification_settings",
        sa.Column("id", sa.SmallInteger(), autoincrement=False, nullable=False),
        # The address people open the app at, for the link in a proposal notice. NULL sends no link.
        sa.Column("app_url", sa.Text(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("id = 1", name="notification_settings_id_check"),
        sa.PrimaryKeyConstraint("id", name="notification_settings_pkey"),
    )
    op.execute("INSERT INTO notification_settings (id) VALUES (1)")

    op.execute(f"GRANT SELECT, INSERT, DELETE ON proposal_dispatches TO {API}")
    op.execute(f"GRANT SELECT, INSERT ON proposal_views TO {API}")
    op.execute(f"GRANT SELECT, UPDATE ON notification_settings TO {API}")


def downgrade() -> None:
    op.drop_table("notification_settings")
    op.drop_table("proposal_views")
    op.drop_table("proposal_dispatches")

    op.execute("DELETE FROM notification_deliveries WHERE proposal_id IS NOT NULL")
    op.drop_index("notification_deliveries_proposal_id_idx", table_name="notification_deliveries")
    op.drop_constraint("notification_deliveries_subject_channel_key", "notification_deliveries", type_="unique")
    op.drop_constraint("notification_deliveries_one_subject_check", "notification_deliveries", type_="check")
    op.drop_constraint("notification_deliveries_proposal_id_fkey", "notification_deliveries", type_="foreignkey")
    op.drop_column("notification_deliveries", "proposal_id")
    op.create_unique_constraint(
        "notification_deliveries_event_channel_key",
        "notification_deliveries",
        ["event_id", "channel_id"],
        postgresql_nulls_not_distinct=True,
    )
    op.alter_column("notification_deliveries", "event_id", nullable=False)

    for table in NOTICE_TABLES:
        op.drop_constraint(f"{table}_proposal_notices_check", table, type_="check")
        op.drop_column(table, "proposal_notices")
