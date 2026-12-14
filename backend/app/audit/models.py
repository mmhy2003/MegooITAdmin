"""The audit tables: the append-only, hash-chained audit_log, the one-row head of its chain and people's saved views.

audit_log has no foreign keys: an event keeps the IDs and names as they were, so it survives their deletion.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    LargeBinary,
    PrimaryKeyConstraint,
    SmallInteger,
    Text,
    Uuid,
    false,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import INET, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class AuditEvent(Base):
    __tablename__ = "audit_log"
    __table_args__ = (
        # (seq, time): a unique index on a hypertable must hold its partitioning column. The head lock keeps seq unique.
        PrimaryKeyConstraint("seq", "time", name="audit_log_pkey"),
        CheckConstraint("actor_type IN ('human', 'agent', 'system')", name="audit_log_actor_type_check"),
        CheckConstraint(r"action ~ '^[a-z0-9_]+(\.[a-z0-9_]+)+$'", name="audit_log_action_check"),
        CheckConstraint("result IN ('success', 'failure', 'error')", name="audit_log_result_check"),
        CheckConstraint(
            "risk_class IN ('platform_read', 'server_read', 'change', 'destructive', 'forbidden')",
            name="audit_log_risk_class_check",
        ),
        CheckConstraint(
            "octet_length(prev_hash) = 32 AND octet_length(hash) = 32", name="audit_log_hash_length_check"
        ),
    )

    seq: Mapped[int] = mapped_column(BigInteger, autoincrement=False)
    time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    actor_type: Mapped[str] = mapped_column(Text)
    actor_id: Mapped[str | None] = mapped_column(Text)
    actor_name: Mapped[str] = mapped_column(Text)
    actor_details: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    on_behalf_of_id: Mapped[str | None] = mapped_column(Text)
    on_behalf_of_name: Mapped[str | None] = mapped_column(Text)
    action: Mapped[str] = mapped_column(Text)
    target_type: Mapped[str | None] = mapped_column(Text)
    target_id: Mapped[str | None] = mapped_column(Text)
    target_name: Mapped[str | None] = mapped_column(Text)
    context: Mapped[dict[str, str]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    source_ip: Mapped[str | None] = mapped_column(INET)
    user_agent: Mapped[str | None] = mapped_column(Text)
    auth_method: Mapped[str | None] = mapped_column(Text)
    mfa: Mapped[bool | None] = mapped_column(Boolean)
    reason: Mapped[str | None] = mapped_column(Text)
    change: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    result: Mapped[str] = mapped_column(Text)
    result_detail: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    risk_class: Mapped[str | None] = mapped_column(Text)
    prev_hash: Mapped[bytes] = mapped_column(LargeBinary)
    hash: Mapped[bytes] = mapped_column(LargeBinary)


Index("audit_log_time_idx", AuditEvent.time.desc())
Index("audit_log_actor_id_time_idx", AuditEvent.actor_id, AuditEvent.time.desc())
Index("audit_log_on_behalf_of_id_time_idx", AuditEvent.on_behalf_of_id, AuditEvent.time.desc())
Index("audit_log_target_time_idx", AuditEvent.target_type, AuditEvent.target_id, AuditEvent.time.desc())
Index("audit_log_action_time_idx", AuditEvent.action, AuditEvent.time.desc())
# The chain looks events up by the IDs in their context.
Index("audit_log_context_idx", AuditEvent.context, postgresql_using="gin", postgresql_ops={"context": "jsonb_path_ops"})

# The text of an event a search looks in: the names, the reason, and the string values of result detail and change.
SEARCH_TEXT = func.audit_search_text(
    AuditEvent.action,
    AuditEvent.actor_name,
    AuditEvent.on_behalf_of_name,
    AuditEvent.target_name,
    AuditEvent.reason,
    AuditEvent.result_detail,
    AuditEvent.change,
)
# Substring search over SEARCH_TEXT (pg_trgm): a search serves from it only with this very expression.
Index(
    "audit_log_search_idx",
    SEARCH_TEXT.label("search_text"),
    postgresql_using="gin",
    postgresql_ops={"search_text": "gin_trgm_ops"},
)


class AuditChainHead(Base):
    """The number, hash and time of the newest event. The writer locks this one row to number events without gaps."""

    __tablename__ = "audit_chain_head"
    __table_args__ = (CheckConstraint("id = 1", name="audit_chain_head_id_check"),)

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, autoincrement=False)
    seq: Mapped[int] = mapped_column(BigInteger)
    hash: Mapped[bytes] = mapped_column(LargeBinary)
    time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AuditSavedView(Base):
    """A person's saved view: the filters of one Audit page view under a name, private or shared."""

    __tablename__ = "audit_saved_views"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="audit_saved_views_pkey"),
        ForeignKeyConstraint(["owner_id"], ["users.id"], ondelete="CASCADE", name="audit_saved_views_owner_id_fkey"),
        CheckConstraint("char_length(name) BETWEEN 1 AND 80", name="audit_saved_views_name_check"),
        CheckConstraint("view IN ('timeline', 'approvals', 'human', 'ai')", name="audit_saved_views_view_check"),
        Index("audit_saved_views_owner_id_name_key", "owner_id", text("lower(name)"), unique=True),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    name: Mapped[str] = mapped_column(Text)
    shared: Mapped[bool] = mapped_column(Boolean, server_default=false())
    view: Mapped[str] = mapped_column(Text)
    filters: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# The columns an event's hash covers, besides seq, time and prev_hash. Event.columns() gives exactly these.
CHAINED_COLUMNS: tuple[str, ...] = tuple(
    c.name for c in AuditEvent.__table__.columns if c.name not in {"seq", "time", "prev_hash", "hash"}
)
