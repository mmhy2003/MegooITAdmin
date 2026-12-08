"""the vault door: the platform's SSH key, the openings, and the sealed columns only the executor selects

Revision ID: 0023
Revises: 0022
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

API = "megooitadmin_api"
EXECUTOR = "megooitadmin_executor"
OPENING_KINDS = ("ssh-key", "desktop-password", "channel-secret", "email-password", "recording-key")
OPENING_CALLERS = ("backend", "collector", "logs")
# The sealed blobs the executor opens behind the vault door, each read by its row's ID.
EXECUTOR_COLUMNS = (
    ("server_desktop_accounts", "id, password"),
    ("notification_channels", "id, secret"),
    ("notification_email", "id, password"),
    ("remote_sessions", "id, recording_key"),
    ("users", "id, totp_secret, totp_pending_secret"),
)


def _in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


def upgrade() -> None:
    op.create_table(
        "platform_ssh_keys",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("public_key", sa.Text(), nullable=False),
        sa.Column("sealed", sa.LargeBinary(), nullable=False),
        sa.Column("origin", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("origin IN ('created', 'taken_over')", name="platform_ssh_keys_origin_check"),
        sa.PrimaryKeyConstraint("id", name="platform_ssh_keys_pkey"),
    )
    # The platform has one SSH key: a second row, from a second takeover or a race at first start, is refused.
    op.create_index("platform_ssh_keys_one_row_idx", "platform_ssh_keys", [sa.text("(true)")], unique=True)

    op.create_table(
        "vault_openings",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("target_id", sa.Uuid(), nullable=True),
        sa.Column("caller", sa.Text(), nullable=False),
        sa.Column("opened_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(f"kind IN ({_in(OPENING_KINDS)})", name="vault_openings_kind_check"),
        sa.CheckConstraint(f"caller IN ({_in(OPENING_CALLERS)})", name="vault_openings_caller_check"),
        sa.PrimaryKeyConstraint("id", name="vault_openings_pkey"),
    )
    op.create_index("vault_openings_opened_at_idx", "vault_openings", ["opened_at"])

    # The API shows the public key and never selects the sealed half. It shows the openings and never writes one.
    op.execute(f"GRANT SELECT (id, public_key, origin, created_at) ON platform_ssh_keys TO {API}")
    op.execute(f"GRANT SELECT ON vault_openings TO {API}")
    # The executor makes or takes over the key, and deletes it again when a takeover's proof fails.
    op.execute(f"GRANT SELECT, INSERT, DELETE ON platform_ssh_keys TO {EXECUTOR}")
    op.execute(f"GRANT INSERT ON vault_openings TO {EXECUTOR}")
    for table, columns in EXECUTOR_COLUMNS:
        op.execute(f"GRANT SELECT ({columns}) ON {table} TO {EXECUTOR}")


def downgrade() -> None:
    for table, columns in reversed(EXECUTOR_COLUMNS):
        op.execute(f"REVOKE SELECT ({columns}) ON {table} FROM {EXECUTOR}")
    op.execute(f"REVOKE INSERT ON vault_openings FROM {EXECUTOR}")
    op.execute(f"REVOKE SELECT, INSERT, DELETE ON platform_ssh_keys FROM {EXECUTOR}")
    op.execute(f"REVOKE SELECT ON vault_openings FROM {API}")
    op.execute(f"REVOKE SELECT (id, public_key, origin, created_at) ON platform_ssh_keys FROM {API}")
    op.drop_table("vault_openings")
    op.drop_table("platform_ssh_keys")
