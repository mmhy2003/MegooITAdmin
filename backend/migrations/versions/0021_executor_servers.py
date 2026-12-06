"""the executor's role reads servers and may flag a changed host key

Revision ID: 0021
Revises: 0020
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

EXECUTOR = "megooitadmin_executor"


def upgrade() -> None:
    # It runs a command on one server per execution, through open_connection().
    op.execute(f"GRANT SELECT ON servers TO {EXECUTOR}")
    # It flags a changed host key (open_connection): FOR UPDATE needs UPDATE on one column.
    op.execute(f"GRANT UPDATE (host_key_changed_at, host_key_offered, host_key_offered_at) ON servers TO {EXECUTOR}")


def downgrade() -> None:
    op.execute(f"REVOKE UPDATE (host_key_changed_at, host_key_offered, host_key_offered_at) ON servers FROM {EXECUTOR}")
    op.execute(f"REVOKE SELECT ON servers FROM {EXECUTOR}")
