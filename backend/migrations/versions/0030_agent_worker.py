"""the agent worker: a profile's sealed provider key, each model call's usage, a group's rule for agent profiles, and
the worker as the vault door's fifth caller

Revision ID: 0030
Revises: 0029
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0030"
down_revision: str | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

API = "megooitadmin_api"
AGENT = "megooitadmin_agent"
GATEWAY = "megooitadmin_gateway"
EXECUTOR = "megooitadmin_executor"
OLD_KINDS = ("ssh-key", "desktop-password", "channel-secret", "email-password", "recording-key", "model-key")
OLD_CALLERS = ("backend", "collector", "logs", "gateway")
KINDS = (*OLD_KINDS, "agent-key")
CALLERS = (*OLD_CALLERS, "agent")
# Everything of a profile but its sealed provider key, which the worker opens through the vault door.
AGENT_PROFILE_COLUMNS = (
    "id, name, backend, model, api_base, key_changed_at, system_instructions, timeout_seconds, max_commands,"
    " token_budget, updated_at"
)


def _in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


def _opening_checks(kinds: tuple[str, ...], callers: tuple[str, ...]) -> None:
    op.drop_constraint("vault_openings_kind_check", "vault_openings", type_="check")
    op.drop_constraint("vault_openings_caller_check", "vault_openings", type_="check")
    op.create_check_constraint("vault_openings_kind_check", "vault_openings", f"kind IN ({_in(kinds)})")
    op.create_check_constraint("vault_openings_caller_check", "vault_openings", f"caller IN ({_in(callers)})")


def upgrade() -> None:
    # The provider key is sealed with the purpose agent-key, bound to the profile's ID. The worker cannot read it, so
    # it learns from key_changed_at whether one is saved.
    op.add_column("agent_profiles", sa.Column("api_base", sa.Text(), nullable=True))
    op.add_column("agent_profiles", sa.Column("api_key", sa.LargeBinary(), nullable=True))
    op.add_column("agent_profiles", sa.Column("key_changed_at", sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint(
        "agent_profiles_key_check", "agent_profiles", "(api_key IS NULL) = (key_changed_at IS NULL)"
    )

    # Each model call's tokens and cost go on the agent's message it gave.
    op.add_column("agent_messages", sa.Column("input_tokens", sa.Integer(), nullable=True))
    op.add_column("agent_messages", sa.Column("output_tokens", sa.Integer(), nullable=True))
    op.add_column("agent_messages", sa.Column("cost_microusd", sa.BigInteger(), nullable=True))
    op.create_check_constraint(
        "agent_messages_usage_check",
        "agent_messages",
        "(role = 'assistant' OR (input_tokens IS NULL AND output_tokens IS NULL AND cost_microusd IS NULL))"
        " AND coalesce(input_tokens, 0) >= 0 AND coalesce(output_tokens, 0) >= 0 AND coalesce(cost_microusd, 0) >= 0",
    )

    # A group allows every agent profile, or only the ones it lists.
    op.add_column(
        "server_groups",
        sa.Column("agent_profile_rule", sa.Text(), server_default=sa.text("'all'"), nullable=False),
    )
    op.create_check_constraint(
        "server_groups_agent_profile_rule_check", "server_groups", "agent_profile_rule IN ('all', 'listed')"
    )
    op.create_table(
        "server_group_agent_profiles",
        sa.Column("server_group_id", sa.Uuid(), nullable=False),
        sa.Column("agent_profile_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["server_group_id"],
            ["server_groups.id"],
            ondelete="CASCADE",
            name="server_group_agent_profiles_server_group_id_fkey",
        ),
        sa.ForeignKeyConstraint(
            ["agent_profile_id"],
            ["agent_profiles.id"],
            ondelete="CASCADE",
            name="server_group_agent_profiles_agent_profile_id_fkey",
        ),
        sa.PrimaryKeyConstraint("server_group_id", "agent_profile_id", name="server_group_agent_profiles_pkey"),
    )
    op.create_index(
        "server_group_agent_profiles_agent_profile_id_idx", "server_group_agent_profiles", ["agent_profile_id"]
    )

    # The worker's scan looks for owed turns in open sessions only.
    op.create_index(
        "agent_sessions_open_idx", "agent_sessions", ["started_at"], postgresql_where=sa.text("ended_at IS NULL")
    )

    _opening_checks(KINDS, CALLERS)

    # The Owner ticks a group's profiles; the gateway checks the rule.
    op.execute(f"GRANT SELECT, INSERT, DELETE ON server_group_agent_profiles TO {API}")
    op.execute(f"GRANT SELECT ON server_group_agent_profiles TO {GATEWAY}")
    # The worker reads a profile without its key, which only the executor reads, behind the vault door.
    op.execute(f"REVOKE SELECT ON agent_profiles FROM {AGENT}")
    op.execute(f"GRANT SELECT ({AGENT_PROFILE_COLUMNS}) ON agent_profiles TO {AGENT}")
    op.execute(f"GRANT SELECT (id, api_key) ON agent_profiles TO {EXECUTOR}")
    # The worker audits its turns, and names the person it answers.
    op.execute(f"GRANT INSERT ON audit_log TO {AGENT}")
    op.execute(f"GRANT SELECT, UPDATE ON audit_chain_head TO {AGENT}")
    op.execute(f"GRANT SELECT (id, name, disabled_at) ON users TO {AGENT}")


def downgrade() -> None:
    op.execute("DELETE FROM vault_openings WHERE kind = 'agent-key' OR caller = 'agent'")
    _opening_checks(OLD_KINDS, OLD_CALLERS)

    op.execute(f"REVOKE SELECT (id, name, disabled_at) ON users FROM {AGENT}")
    op.execute(f"REVOKE SELECT, UPDATE ON audit_chain_head FROM {AGENT}")
    op.execute(f"REVOKE INSERT ON audit_log FROM {AGENT}")
    op.execute(f"REVOKE SELECT (id, api_key) ON agent_profiles FROM {EXECUTOR}")
    op.execute(f"REVOKE SELECT ({AGENT_PROFILE_COLUMNS}) ON agent_profiles FROM {AGENT}")
    op.execute(f"GRANT SELECT ON agent_profiles TO {AGENT}")
    # The table's grants go with it.

    op.drop_index("agent_sessions_open_idx", table_name="agent_sessions")
    op.drop_index("server_group_agent_profiles_agent_profile_id_idx", table_name="server_group_agent_profiles")
    op.drop_table("server_group_agent_profiles")

    op.drop_constraint("server_groups_agent_profile_rule_check", "server_groups", type_="check")
    op.drop_column("server_groups", "agent_profile_rule")
    op.drop_constraint("agent_messages_usage_check", "agent_messages", type_="check")
    op.drop_column("agent_messages", "cost_microusd")
    op.drop_column("agent_messages", "output_tokens")
    op.drop_column("agent_messages", "input_tokens")
    op.drop_constraint("agent_profiles_key_check", "agent_profiles", type_="check")
    op.drop_column("agent_profiles", "key_changed_at")
    op.drop_column("agent_profiles", "api_key")
    op.drop_column("agent_profiles", "api_base")
