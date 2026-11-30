"""file transfer: a group's switch for the Files panel of its terminals

Revision ID: 0016
Revises: 0015
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # No grant: the API role already updates server_groups.
    op.add_column(
        "server_groups",
        sa.Column("session_file_transfer", sa.Boolean(), server_default=sa.false(), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("server_groups", "session_file_transfer")
