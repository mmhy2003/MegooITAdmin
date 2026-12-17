"""an agent profile's agent: launch_command is renamed agent, the agent's name on the launcher's list

Revision ID: 0038
Revises: 0037
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0038"
down_revision: str | None = "0037"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CHECK = "agent_profiles_fields_check"


def upgrade() -> None:
    # The worker's column grant on launch_command follows the rename: PostgreSQL keeps privileges by column.
    op.drop_constraint(CHECK, "agent_profiles", type_="check")
    op.alter_column("agent_profiles", "launch_command", new_column_name="agent")
    op.create_check_constraint(
        CHECK,
        "agent_profiles",
        "(backend = 'litellm' AND model IS NOT NULL AND agent IS NULL) OR (backend = 'acp' AND agent IS NOT NULL)",
    )


def downgrade() -> None:
    op.drop_constraint(CHECK, "agent_profiles", type_="check")
    op.alter_column("agent_profiles", "agent", new_column_name="launch_command")
    op.create_check_constraint(
        CHECK,
        "agent_profiles",
        "(backend = 'litellm' AND model IS NOT NULL AND launch_command IS NULL)"
        " OR (backend = 'acp' AND launch_command IS NOT NULL)",
    )
