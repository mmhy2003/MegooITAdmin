"""the model relay: its own role, which reads only what it serves a session by, and the vault door's sixth caller

Revision ID: 0036
Revises: 0035
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0036"
down_revision: str | None = "0035"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RELAY = "megooitadmin_relay"
OLD_CALLERS = ("backend", "collector", "logs", "gateway", "agent")
CALLERS = (*OLD_CALLERS, "relay")
# Whether the session is open and whose it is, whether its person is disabled, and its profile's API base and whether
# a key is saved. Never the key itself, which the relay opens through the vault door.
COLUMN_GRANTS = (
    ("agent_sessions", "id, user_id, agent_profile_id, ended_at"),
    ("agent_profiles", "id, api_base, key_changed_at"),
    ("users", "id, disabled_at"),
)


def _in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


def _caller_check(callers: tuple[str, ...]) -> None:
    op.drop_constraint("vault_openings_caller_check", "vault_openings", type_="check")
    op.create_check_constraint("vault_openings_caller_check", "vault_openings", f"caller IN ({_in(callers)})")


def upgrade() -> None:
    # Like megooitadmin_agent and megooitadmin_gateway (0024), without login until its service arrives.
    op.execute(
        f"""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{RELAY}') THEN
                CREATE ROLE {RELAY} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
            END IF;
        END
        $$
        """
    )
    for table, columns in COLUMN_GRANTS:
        op.execute(f"GRANT SELECT ({columns}) ON {table} TO {RELAY}")
    # It audits each refusal, as the gateway does.
    op.execute(f"GRANT INSERT ON audit_log TO {RELAY}")
    op.execute(f"GRANT SELECT, UPDATE ON audit_chain_head TO {RELAY}")

    _caller_check(CALLERS)


def downgrade() -> None:
    op.execute("DELETE FROM vault_openings WHERE caller = 'relay'")
    _caller_check(OLD_CALLERS)

    op.execute(f"REVOKE SELECT, UPDATE ON audit_chain_head FROM {RELAY}")
    op.execute(f"REVOKE INSERT ON audit_log FROM {RELAY}")
    for table, columns in reversed(COLUMN_GRANTS):
        op.execute(f"REVOKE SELECT ({columns}) ON {table} FROM {RELAY}")
    op.execute(f"DROP OWNED BY {RELAY}")
    op.execute(f"DROP ROLE {RELAY}")
