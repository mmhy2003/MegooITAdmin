"""protected process names: the process names of a server group that no action may touch

Revision ID: 0018
Revises: 0017
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

API = "megooitadmin_api"
LOGS = "megooitadmin_logs"


def upgrade() -> None:
    op.create_table(
        "protected_process_names",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("server_group_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("char_length(name) BETWEEN 1 AND 15", name="protected_process_names_name_check"),
        sa.ForeignKeyConstraint(
            ["server_group_id"],
            ["server_groups.id"],
            ondelete="CASCADE",
            name="protected_process_names_server_group_id_fkey",
        ),
        sa.PrimaryKeyConstraint("id", name="protected_process_names_pkey"),
        sa.UniqueConstraint("server_group_id", "name", name="protected_process_names_server_group_id_name_key"),
    )

    # The Owner and a group's Admins add and remove names; a name is never changed in place.
    op.execute(f"GRANT SELECT, INSERT, DELETE ON protected_process_names TO {API}")
    # The process feed, in the logs worker, marks the rows of a group's names.
    op.execute(f"GRANT SELECT ON protected_process_names TO {LOGS}")


def downgrade() -> None:
    op.drop_table("protected_process_names")
