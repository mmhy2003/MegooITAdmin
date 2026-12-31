"""The vault's tables: secrets, their sealed values, where each is allowed, its usage log, and the master key's public
half. Only the executor's role may select a value's encrypted columns (migration 0020)."""

import uuid
from datetime import date, datetime

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKeyConstraint,
    Index,
    LargeBinary,
    PrimaryKeyConstraint,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.vault.crypto import ALGORITHM

SECRET_TYPES = ("ssh_key", "password", "api_token", "database_credential")
_TYPES_SQL = ", ".join(f"'{t}'" for t in SECRET_TYPES)


class VaultKey(Base):
    """The public half of a master key. At most one is active (retired_at is NULL); the private half is never here."""

    __tablename__ = "vault_keys"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="vault_keys_pkey"),
        CheckConstraint(f"algorithm = '{ALGORITHM}'", name="vault_keys_algorithm_check"),
        Index(
            "vault_keys_one_active_idx",
            text("(retired_at IS NULL)"),
            unique=True,
            postgresql_where=text("retired_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, default=uuid.uuid4)
    algorithm: Mapped[str] = mapped_column(Text)
    public_key: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Secret(Base):
    """A secret that agents name and never see: a group secret, or a platform secret without a group."""

    __tablename__ = "secrets"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="secrets_pkey"),
        ForeignKeyConstraint(["server_group_id"], ["server_groups.id"], name="secrets_server_group_id_fkey"),
        CheckConstraint("name ~ '^[A-Za-z0-9_.-]{1,64}$'", name="secrets_name_check"),
        CheckConstraint(f"type IN ({_TYPES_SQL})", name="secrets_type_check"),
        CheckConstraint("env_var ~ '^[A-Za-z_][A-Za-z0-9_]{0,63}$'", name="secrets_env_var_check"),
        Index("secrets_name_key", text("lower(name)"), unique=True),
        Index("secrets_server_group_id_idx", "server_group_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, default=uuid.uuid4)
    server_group_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    name: Mapped[str] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    type: Mapped[str] = mapped_column(Text)
    env_var: Mapped[str | None] = mapped_column(Text)
    rotate_by: Mapped[date | None] = mapped_column(Date)
    value_set_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SealedValue(Base):
    """A secret's value: AES-256-GCM under its own data key, which is wrapped to the master key's public half."""

    __tablename__ = "secret_values"
    __table_args__ = (
        PrimaryKeyConstraint("secret_id", name="secret_values_pkey"),
        ForeignKeyConstraint(["secret_id"], ["secrets.id"], ondelete="CASCADE", name="secret_values_secret_id_fkey"),
        ForeignKeyConstraint(["vault_key_id"], ["vault_keys.id"], name="secret_values_vault_key_id_fkey"),
        Index("secret_values_vault_key_id_idx", "vault_key_id"),
    )

    secret_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    vault_key_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    wrapped_key: Mapped[bytes] = mapped_column(LargeBinary)
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary)


class SecretGrant(Base):
    """Allows a secret on one server or for one tool."""

    __tablename__ = "secret_grants"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="secret_grants_pkey"),
        ForeignKeyConstraint(["secret_id"], ["secrets.id"], ondelete="CASCADE", name="secret_grants_secret_id_fkey"),
        ForeignKeyConstraint(["server_id"], ["servers.id"], ondelete="CASCADE", name="secret_grants_server_id_fkey"),
        CheckConstraint("tool ~ '^[a-z][a-z0-9_]{0,63}$'", name="secret_grants_tool_check"),
        CheckConstraint("(server_id IS NULL) <> (tool IS NULL)", name="secret_grants_target_check"),
        UniqueConstraint("secret_id", "server_id", name="secret_grants_secret_id_server_id_key"),
        UniqueConstraint("secret_id", "tool", name="secret_grants_secret_id_tool_key"),
        Index("secret_grants_server_id_idx", "server_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, default=uuid.uuid4)
    secret_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    server_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    tool: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SecretUsage(Base):
    """One use of a secret by the executor. The server's name stays after the server is gone."""

    __tablename__ = "secret_usage"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="secret_usage_pkey"),
        ForeignKeyConstraint(["secret_id"], ["secrets.id"], ondelete="CASCADE", name="secret_usage_secret_id_fkey"),
        ForeignKeyConstraint(["server_id"], ["servers.id"], ondelete="SET NULL", name="secret_usage_server_id_fkey"),
        ForeignKeyConstraint(["execution_id"], ["executions.id"], name="secret_usage_execution_id_fkey"),
        Index("secret_usage_secret_id_used_at_idx", "secret_id", "used_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, default=uuid.uuid4)
    secret_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    server_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    server_name: Mapped[str | None] = mapped_column(Text)
    tool: Mapped[str | None] = mapped_column(Text)
    # The execution that used it; empty for uses recorded before executions were (migration 0028).
    execution_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    used_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


SSH_KEY_ORIGINS = ("created", "taken_over")
# The platform's key signs in as the login account; the commands key, which only the executor holds, as a command
# account.
SSH_KEY_PURPOSES = ("platform", "commands")
OPENING_KINDS = (
    "ssh-key",
    "desktop-password",
    "channel-secret",
    "email-password",
    "recording-key",
    "model-key",
    "agent-key",
    "redaction",
    "audit-export-signature",
    # A knowledge base write, redacted against a group's secrets or the whole vault's (MITA-58).
    "group-redaction",
    "vault-redaction",
    # The embedding model's key (MITA-59).
    "embedding-key",
)
OPENING_CALLERS = ("backend", "collector", "logs", "gateway", "agent", "relay", "indexer")


def _in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


class PlatformSshKey(Base):
    """The platform's SSH key and the commands key: each one's authorized_keys line, and the private key as a sealed
    blob. At most one row per purpose (migration 0029); only the executor's role selects `sealed` (migration 0023)."""

    __tablename__ = "platform_ssh_keys"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="platform_ssh_keys_pkey"),
        CheckConstraint(f"origin IN ({_in(SSH_KEY_ORIGINS)})", name="platform_ssh_keys_origin_check"),
        CheckConstraint(f"purpose IN ({_in(SSH_KEY_PURPOSES)})", name="platform_ssh_keys_purpose_check"),
        Index("platform_ssh_keys_purpose_key", "purpose", unique=True),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, default=uuid.uuid4)
    public_key: Mapped[str] = mapped_column(Text)
    sealed: Mapped[bytes] = mapped_column(LargeBinary)
    origin: Mapped[str] = mapped_column(Text)
    purpose: Mapped[str] = mapped_column(Text, server_default=text("'platform'"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class VaultOpening(Base):
    """One opening that returned a value, written by the executor before it opens the blob. The target is the account,
    channel or session; none for the SSH key, the email password and the keys of the decision and embedding models."""

    __tablename__ = "vault_openings"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="vault_openings_pkey"),
        CheckConstraint(f"kind IN ({_in(OPENING_KINDS)})", name="vault_openings_kind_check"),
        CheckConstraint(f"caller IN ({_in(OPENING_CALLERS)})", name="vault_openings_caller_check"),
        Index("vault_openings_opened_at_idx", "opened_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(Text)
    target_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    caller: Mapped[str] = mapped_column(Text)
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AuditExportKey(Base):
    """The Ed25519 key that signs audit export manifests: its raw public key, and the private key as a sealed blob.
    Keys are never deleted, so old exports stay verifiable; the newest row is the active key. Only the executor's
    role selects `sealed` (migration 0034)."""

    __tablename__ = "audit_export_keys"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="audit_export_keys_pkey"),
        CheckConstraint("octet_length(public_key) = 32", name="audit_export_keys_public_key_check"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, default=uuid.uuid4)
    public_key: Mapped[bytes] = mapped_column(LargeBinary)
    sealed: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
