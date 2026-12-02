"""desktops: RDP and VNC sessions, a server's desktop accounts and a group's clipboard and drive switches

Revision ID: 0017
Revises: 0016
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

API = "megooitadmin_api"


def upgrade() -> None:
    op.drop_constraint("remote_sessions_protocol_check", "remote_sessions", type_="check")
    op.create_check_constraint("remote_sessions_protocol_check", "remote_sessions", "protocol IN ('ssh', 'rdp', 'vnc')")

    # No grant: the API role already updates server_groups.
    op.add_column(
        "server_groups",
        sa.Column("session_desktop_clipboard", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.add_column(
        "server_groups",
        sa.Column("session_desktop_drive", sa.Boolean(), server_default=sa.false(), nullable=False),
    )

    op.create_table(
        "server_desktop_accounts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("server_id", sa.Uuid(), nullable=False),
        sa.Column("username", sa.Text(), nullable=True),
        sa.Column("domain", sa.Text(), nullable=True),
        sa.Column("password", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("char_length(username) BETWEEN 1 AND 104", name="server_desktop_accounts_username_check"),
        sa.CheckConstraint("char_length(domain) BETWEEN 1 AND 64", name="server_desktop_accounts_domain_check"),
        sa.ForeignKeyConstraint(
            ["server_id"], ["servers.id"], ondelete="CASCADE", name="server_desktop_accounts_server_id_fkey"
        ),
        sa.PrimaryKeyConstraint("id", name="server_desktop_accounts_pkey"),
    )
    # One account per user name and domain on a server, without regard to case.
    op.create_index(
        "server_desktop_accounts_name_key",
        "server_desktop_accounts",
        ["server_id", sa.text("lower(coalesce(username, ''))"), sa.text("lower(coalesce(domain, ''))")],
        unique=True,
    )
    op.create_index("server_desktop_accounts_server_idx", "server_desktop_accounts", ["server_id"])

    # The Owner and a group's Admins add, change and remove a server's desktop accounts.
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON server_desktop_accounts TO {API}")


def downgrade() -> None:
    op.drop_table("server_desktop_accounts")
    op.drop_column("server_groups", "session_desktop_drive")
    op.drop_column("server_groups", "session_desktop_clipboard")
    # Fails while a desktop session is recorded: going back would lose it.
    op.drop_constraint("remote_sessions_protocol_check", "remote_sessions", type_="check")
    op.create_check_constraint("remote_sessions_protocol_check", "remote_sessions", "protocol = 'ssh'")
