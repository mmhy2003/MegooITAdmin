"""manage services: the eighth switch of a group role

Revision ID: 0019
Revises: 0018
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "role_grants",
        sa.Column("manage_services", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    # Every role that may act on processes today may act on units and containers too.
    op.execute("UPDATE role_grants SET manage_services = manage_processes")


def downgrade() -> None:
    op.drop_column("role_grants", "manage_services")
