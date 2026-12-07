"""manage secrets: the ninth switch of a group role, and a secret's name and type fixed

Revision ID: 0022
Revises: 0021
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

API = "megooitadmin_api"


def upgrade() -> None:
    op.add_column(
        "role_grants",
        sa.Column("manage_secrets", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    # PRD §14.1: Admins manage secrets for their groups, so every Admin role holds it after the upgrade.
    op.execute("UPDATE role_grants SET manage_secrets = true WHERE role = 'admin'")
    # An Operator never manages secrets.
    op.create_check_constraint("role_grants_manage_secrets_check", "role_grants", "role = 'admin' OR NOT manage_secrets")
    # A secret's name and type are fixed after creation, as its group is.
    op.execute(f"REVOKE UPDATE (name, type) ON secrets FROM {API}")


def downgrade() -> None:
    op.execute(f"GRANT UPDATE (name, type) ON secrets TO {API}")
    op.drop_constraint("role_grants_manage_secrets_check", "role_grants", type_="check")
    op.drop_column("role_grants", "manage_secrets")
