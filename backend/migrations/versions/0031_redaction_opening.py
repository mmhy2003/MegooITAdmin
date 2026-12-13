"""a redaction of evidence for the assistant is a vault opening of its own kind

Revision ID: 0031
Revises: 0030
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0031"
down_revision: str | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_KINDS = (
    "ssh-key",
    "desktop-password",
    "channel-secret",
    "email-password",
    "recording-key",
    "model-key",
    "agent-key",
)
KINDS = (*OLD_KINDS, "redaction")
CALLERS = ("backend", "collector", "logs", "gateway", "agent")


def _in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


def _opening_checks(kinds: tuple[str, ...], callers: tuple[str, ...]) -> None:
    op.drop_constraint("vault_openings_kind_check", "vault_openings", type_="check")
    op.drop_constraint("vault_openings_caller_check", "vault_openings", type_="check")
    op.create_check_constraint("vault_openings_kind_check", "vault_openings", f"kind IN ({_in(kinds)})")
    op.create_check_constraint("vault_openings_caller_check", "vault_openings", f"caller IN ({_in(callers)})")


def upgrade() -> None:
    _opening_checks(KINDS, CALLERS)


def downgrade() -> None:
    op.execute("DELETE FROM vault_openings WHERE kind = 'redaction'")
    _opening_checks(OLD_KINDS, CALLERS)
