"""the audit export signing key, sealed, and its signature as a vault opening of its own kind

Revision ID: 0034
Revises: 0033
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0034"
down_revision: str | None = "0033"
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
)
KINDS = (*OLD_KINDS, "audit-export-signature")


def _in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


def _kind_check(kinds: tuple[str, ...]) -> None:
    op.drop_constraint("vault_openings_kind_check", "vault_openings", type_="check")
    op.create_check_constraint("vault_openings_kind_check", "vault_openings", f"kind IN ({_in(kinds)})")


def upgrade() -> None:
    op.create_table(
        "audit_export_keys",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("public_key", sa.LargeBinary(), nullable=False),
        sa.Column("sealed", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("octet_length(public_key) = 32", name="audit_export_keys_public_key_check"),
        sa.PrimaryKeyConstraint("id", name="audit_export_keys_pkey"),
    )
    # The API shows the public half and never selects the sealed half; only the executor makes and opens a key.
    op.execute(f"GRANT SELECT (id, public_key, created_at) ON audit_export_keys TO {API}")
    op.execute(f"GRANT SELECT, INSERT ON audit_export_keys TO {EXECUTOR}")
    _kind_check(KINDS)


def downgrade() -> None:
    op.execute("DELETE FROM vault_openings WHERE kind = 'audit-export-signature'")
    _kind_check(OLD_KINDS)
    op.execute(f"REVOKE SELECT, INSERT ON audit_export_keys FROM {EXECUTOR}")
    op.execute(f"REVOKE SELECT (id, public_key, created_at) ON audit_export_keys FROM {API}")
    op.drop_table("audit_export_keys")
