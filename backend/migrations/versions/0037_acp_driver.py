"""the ACP driver: the relay's usage count, and what the worker, the gateway and the relay read for the ACP limits

Revision ID: 0037
Revises: 0036
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0037"
down_revision: str | None = "0036"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

AGENT = "megooitadmin_agent"
GATEWAY = "megooitadmin_gateway"
RELAY = "megooitadmin_relay"
# The worker links an ACP session's transcript rows to the gateway's tool calls, launches the profile's agent and reads
# the usage count for the budget. The gateway counts an ACP session's commands since its person's last message, never
# reading a message's content. The relay adds each answer's tokens to the count and checks it against the budget.
GRANTS = (
    (AGENT, "SELECT (id, session_id, tool, arguments, state, created_at)", "tool_calls"),
    (AGENT, "SELECT (launch_command)", "agent_profiles"),
    (AGENT, "SELECT", "agent_session_usage"),
    (GATEWAY, "SELECT (session_id, role, created_at)", "agent_messages"),
    (GATEWAY, "SELECT (id, max_commands)", "agent_profiles"),
    (RELAY, "SELECT, INSERT, UPDATE", "agent_session_usage"),
    (RELAY, "SELECT (token_budget)", "agent_profiles"),
)


def upgrade() -> None:
    op.create_table(
        "agent_session_usage",
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("input_tokens", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("output_tokens", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("input_tokens >= 0 AND output_tokens >= 0", name="agent_session_usage_tokens_check"),
        sa.ForeignKeyConstraint(
            ["session_id"], ["agent_sessions.id"], name="agent_session_usage_session_id_fkey", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("session_id", name="agent_session_usage_pkey"),
    )
    for role, privileges, table in GRANTS:
        op.execute(f"GRANT {privileges} ON {table} TO {role}")


def downgrade() -> None:
    for role, privileges, table in reversed(GRANTS):
        op.execute(f"REVOKE {privileges} ON {table} FROM {role}")
    op.drop_table("agent_session_usage")
