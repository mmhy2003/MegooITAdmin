"""the decision model's settings, its key readable only by the executor, and the gateway as a vault door caller

Revision ID: 0027
Revises: 0026
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

API = "megooitadmin_api"
EXECUTOR = "megooitadmin_executor"
GATEWAY = "megooitadmin_gateway"
OLD_KINDS = ("ssh-key", "desktop-password", "channel-secret", "email-password", "recording-key")
OLD_CALLERS = ("backend", "collector", "logs")
KINDS = (*OLD_KINDS, "model-key")
CALLERS = (*OLD_CALLERS, "gateway")


def _in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


def _opening_checks(kinds: tuple[str, ...], callers: tuple[str, ...]) -> None:
    op.drop_constraint("vault_openings_kind_check", "vault_openings", type_="check")
    op.drop_constraint("vault_openings_caller_check", "vault_openings", type_="check")
    op.create_check_constraint("vault_openings_kind_check", "vault_openings", f"kind IN ({_in(kinds)})")
    op.create_check_constraint("vault_openings_caller_check", "vault_openings", f"caller IN ({_in(callers)})")


def upgrade() -> None:
    op.create_table(
        "decision_model",
        sa.Column("id", sa.SmallInteger(), autoincrement=False, nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("api_base", sa.Text(), nullable=True),
        sa.Column("api_key", sa.LargeBinary(), nullable=True),
        sa.Column("key_changed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("id = 1", name="decision_model_id_check"),
        sa.CheckConstraint(
            "model IS NULL OR char_length(model) BETWEEN 1 AND 200", name="decision_model_model_check"
        ),
        sa.CheckConstraint("NOT enabled OR model IS NOT NULL", name="decision_model_ready_check"),
        sa.PrimaryKeyConstraint("id", name="decision_model_pkey"),
    )
    op.execute("INSERT INTO decision_model (id) VALUES (1)")

    # The Owner sets the model up through the API, which seals the key and never opens it.
    op.execute(f"GRANT SELECT, UPDATE ON decision_model TO {API}")
    # The gateway reads the settings and opens the key through the vault door, as its fourth caller.
    op.execute(f"GRANT SELECT (id, enabled, model, api_base, updated_at) ON decision_model TO {GATEWAY}")
    op.execute(f"GRANT SELECT (id, api_key) ON decision_model TO {EXECUTOR}")
    _opening_checks(KINDS, CALLERS)


def downgrade() -> None:
    op.execute("DELETE FROM vault_openings WHERE kind = 'model-key' OR caller = 'gateway'")
    _opening_checks(OLD_KINDS, OLD_CALLERS)
    op.execute(f"REVOKE SELECT (id, api_key) ON decision_model FROM {EXECUTOR}")
    op.execute(f"REVOKE SELECT (id, enabled, model, api_base, updated_at) ON decision_model FROM {GATEWAY}")
    op.execute(f"REVOKE SELECT, UPDATE ON decision_model FROM {API}")
    op.drop_table("decision_model")
