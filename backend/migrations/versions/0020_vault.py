"""the secrets vault: secrets, sealed values, grants, usage, master keys, and the executor's role

Only megooitadmin_executor may select the encrypted columns (secret_values.wrapped_key and ciphertext).

Revision ID: 0020
Revises: 0019
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

API = "megooitadmin_api"
EXECUTOR = "megooitadmin_executor"
# app.vault.crypto.ALGORITHM when this migration was written.
ALGORITHM = "hpke-mlkem1024-p384-hkdf-sha512-aes256gcm"
SECRET_TYPES = ("ssh_key", "password", "api_token", "database_credential")


def upgrade() -> None:
    # Like megooitadmin_logs (0012): LOGIN and the password come from the entrypoint, from DATABASE_EXECUTOR_URL.
    op.execute(
        f"""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{EXECUTOR}') THEN
                CREATE ROLE {EXECUTOR} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
            END IF;
        END
        $$
        """
    )
    op.create_table(
        "vault_keys",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("algorithm", sa.Text(), nullable=False),
        sa.Column("public_key", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("retired_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(f"algorithm = '{ALGORITHM}'", name="vault_keys_algorithm_check"),
        sa.PrimaryKeyConstraint("id", name="vault_keys_pkey"),
    )
    # At most one active key: the API seals with it, and a second init-key cannot register another.
    op.create_index(
        "vault_keys_one_active_idx",
        "vault_keys",
        [sa.text("(retired_at IS NULL)")],
        unique=True,
        postgresql_where=sa.text("retired_at IS NULL"),
    )

    types = ", ".join(f"'{t}'" for t in SECRET_TYPES)
    op.create_table(
        "secrets",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("server_group_id", sa.Uuid(), nullable=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column("env_var", sa.Text(), nullable=True),
        sa.Column("rotate_by", sa.Date(), nullable=True),
        sa.Column("value_set_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("name ~ '^[A-Za-z0-9_.-]{1,64}$'", name="secrets_name_check"),
        sa.CheckConstraint(f"type IN ({types})", name="secrets_type_check"),
        sa.CheckConstraint("env_var ~ '^[A-Za-z_][A-Za-z0-9_]{0,63}$'", name="secrets_env_var_check"),
        # No cascade: a group that still holds secrets cannot be deleted.
        sa.ForeignKeyConstraint(["server_group_id"], ["server_groups.id"], name="secrets_server_group_id_fkey"),
        sa.PrimaryKeyConstraint("id", name="secrets_pkey"),
    )
    op.create_index("secrets_name_key", "secrets", [sa.text("lower(name)")], unique=True)
    op.create_index("secrets_server_group_id_idx", "secrets", ["server_group_id"])

    op.create_table(
        "secret_values",
        sa.Column("secret_id", sa.Uuid(), nullable=False),
        sa.Column("vault_key_id", sa.Uuid(), nullable=False),
        sa.Column("wrapped_key", sa.LargeBinary(), nullable=False),
        sa.Column("ciphertext", sa.LargeBinary(), nullable=False),
        sa.ForeignKeyConstraint(["secret_id"], ["secrets.id"], ondelete="CASCADE", name="secret_values_secret_id_fkey"),
        sa.ForeignKeyConstraint(["vault_key_id"], ["vault_keys.id"], name="secret_values_vault_key_id_fkey"),
        sa.PrimaryKeyConstraint("secret_id", name="secret_values_pkey"),
    )
    op.create_index("secret_values_vault_key_id_idx", "secret_values", ["vault_key_id"])

    op.create_table(
        "secret_grants",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("secret_id", sa.Uuid(), nullable=False),
        sa.Column("server_id", sa.Uuid(), nullable=True),
        sa.Column("tool", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("tool ~ '^[a-z][a-z0-9_]{0,63}$'", name="secret_grants_tool_check"),
        # A grant allows a secret on one server or for one tool, never both.
        sa.CheckConstraint("(server_id IS NULL) <> (tool IS NULL)", name="secret_grants_target_check"),
        sa.ForeignKeyConstraint(["secret_id"], ["secrets.id"], ondelete="CASCADE", name="secret_grants_secret_id_fkey"),
        sa.ForeignKeyConstraint(["server_id"], ["servers.id"], ondelete="CASCADE", name="secret_grants_server_id_fkey"),
        sa.PrimaryKeyConstraint("id", name="secret_grants_pkey"),
        sa.UniqueConstraint("secret_id", "server_id", name="secret_grants_secret_id_server_id_key"),
        sa.UniqueConstraint("secret_id", "tool", name="secret_grants_secret_id_tool_key"),
    )
    op.create_index("secret_grants_server_id_idx", "secret_grants", ["server_id"])

    op.create_table(
        "secret_usage",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("secret_id", sa.Uuid(), nullable=False),
        sa.Column("server_id", sa.Uuid(), nullable=True),
        sa.Column("server_name", sa.Text(), nullable=True),
        sa.Column("tool", sa.Text(), nullable=True),
        sa.Column("used_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["secret_id"], ["secrets.id"], ondelete="CASCADE", name="secret_usage_secret_id_fkey"),
        # The log keeps the server's name after the server is gone.
        sa.ForeignKeyConstraint(["server_id"], ["servers.id"], ondelete="SET NULL", name="secret_usage_server_id_fkey"),
        sa.PrimaryKeyConstraint("id", name="secret_usage_pkey"),
    )
    op.create_index("secret_usage_secret_id_used_at_idx", "secret_usage", ["secret_id", "used_at"])

    # The API stores and replaces a value, and never selects the encrypted columns: SELECT (secret_id) is what its
    # upsert's conflict check needs.
    op.execute(f"GRANT SELECT, INSERT, DELETE ON secrets TO {API}")
    op.execute(
        f"GRANT UPDATE (name, description, type, env_var, rotate_by, value_set_at, updated_at) ON secrets TO {API}"
    )
    op.execute(f"GRANT INSERT ON secret_values TO {API}")
    op.execute(f"GRANT SELECT (secret_id) ON secret_values TO {API}")
    op.execute(f"GRANT UPDATE (vault_key_id, wrapped_key, ciphertext) ON secret_values TO {API}")
    op.execute(f"GRANT SELECT, INSERT, DELETE ON secret_grants TO {API}")
    op.execute(f"GRANT SELECT ON secret_usage, vault_keys TO {API}")

    op.execute(f"GRANT USAGE ON SCHEMA public TO {EXECUTOR}")
    # The only role that opens a value. It checks the grants and logs each use.
    op.execute(f"GRANT SELECT ON secrets, secret_values, secret_grants TO {EXECUTOR}")
    op.execute(f"GRANT INSERT ON secret_usage TO {EXECUTOR}")
    # init-key registers the master key's public half.
    op.execute(f"GRANT SELECT, INSERT ON vault_keys TO {EXECUTOR}")
    # The audit writer, for vault.key.registered.
    op.execute(f"GRANT INSERT ON audit_log TO {EXECUTOR}")
    op.execute(f"GRANT SELECT, UPDATE ON audit_chain_head TO {EXECUTOR}")


def downgrade() -> None:
    op.drop_table("secret_usage")
    op.drop_table("secret_grants")
    op.drop_table("secret_values")
    op.drop_table("secrets")
    op.drop_table("vault_keys")
    op.execute(f"DROP OWNED BY {EXECUTOR}")
    op.execute(f"DROP ROLE {EXECUTOR}")
