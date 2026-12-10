"""the commands key: platform_ssh_keys holds one key per purpose, the platform's and the commands key

Revision ID: 0029
Revises: 0028
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0029"
down_revision: str | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

API = "megooitadmin_api"


def upgrade() -> None:
    op.add_column(
        "platform_ssh_keys", sa.Column("purpose", sa.Text(), server_default=sa.text("'platform'"), nullable=False)
    )
    op.create_check_constraint(
        "platform_ssh_keys_purpose_check", "platform_ssh_keys", "purpose IN ('platform', 'commands')"
    )
    # One key per purpose: a second row of a purpose, from a race at the executor's start, is refused.
    op.drop_index("platform_ssh_keys_one_row_idx", table_name="platform_ssh_keys")
    op.create_index("platform_ssh_keys_purpose_key", "platform_ssh_keys", ["purpose"], unique=True)
    # The API shows both public keys, and still never selects a sealed half.
    op.execute(f"GRANT SELECT (purpose) ON platform_ssh_keys TO {API}")


def downgrade() -> None:
    # Before 0029 the table holds the platform's key only: the commands key goes, and the executor makes a new one.
    op.execute("DELETE FROM platform_ssh_keys WHERE purpose = 'commands'")
    op.execute(f"REVOKE SELECT (purpose) ON platform_ssh_keys FROM {API}")
    op.drop_index("platform_ssh_keys_purpose_key", table_name="platform_ssh_keys")
    op.create_index("platform_ssh_keys_one_row_idx", "platform_ssh_keys", [sa.text("(true)")], unique=True)
    op.drop_constraint("platform_ssh_keys_purpose_check", "platform_ssh_keys", type_="check")
    op.drop_column("platform_ssh_keys", "purpose")
