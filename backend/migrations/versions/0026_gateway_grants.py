"""the gateway's grants: the inventory, metrics, roles, secrets' names and the audit log

Revision ID: 0026
Revises: 0025
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

GATEWAY = "megooitadmin_gateway"


def upgrade() -> None:
    # list_servers and get_server read the inventory and each server's status.
    op.execute(f"GRANT SELECT ON servers, server_groups, server_tags, server_status TO {GATEWAY}")
    # query_metrics reads the readings and their rollups, and get_server the newest ones.
    op.execute(f"GRANT SELECT ON metrics, metrics_1m, metrics_1h TO {GATEWAY}")
    # Every tool is limited to what the agent session's person sees: it reads their roles at each call.
    op.execute(f"GRANT SELECT ON role_grants TO {GATEWAY}")
    # Of a person it reads who they are and whether they are disabled, never a hash or an authenticator's secret.
    op.execute(f"GRANT SELECT (id, name, platform_role, disabled_at) ON users TO {GATEWAY}")
    # list_secrets reads names and descriptions, and the secret check where each is allowed; never secret_values.
    op.execute(f"GRANT SELECT ON secrets, secret_grants TO {GATEWAY}")
    # It audits each tool call, as the collector and the executor do.
    op.execute(f"GRANT INSERT ON audit_log TO {GATEWAY}")
    op.execute(f"GRANT SELECT, UPDATE ON audit_chain_head TO {GATEWAY}")


def downgrade() -> None:
    op.execute(f"REVOKE SELECT, UPDATE ON audit_chain_head FROM {GATEWAY}")
    op.execute(f"REVOKE INSERT ON audit_log FROM {GATEWAY}")
    op.execute(f"REVOKE SELECT ON secrets, secret_grants FROM {GATEWAY}")
    op.execute(f"REVOKE SELECT (id, name, platform_role, disabled_at) ON users FROM {GATEWAY}")
    op.execute(f"REVOKE SELECT ON role_grants FROM {GATEWAY}")
    op.execute(f"REVOKE SELECT ON metrics, metrics_1m, metrics_1h FROM {GATEWAY}")
    op.execute(f"REVOKE SELECT ON servers, server_groups, server_tags, server_status FROM {GATEWAY}")
