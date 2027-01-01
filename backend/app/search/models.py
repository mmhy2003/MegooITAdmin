"""The search tables: the outbox of changes the indexer works through, the state of each index, and the rebuilds
(migration 0042). They hold types, IDs and codes, never a document's text."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    ARRAY,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Identity,
    Index,
    Integer,
    PrimaryKeyConstraint,
    Text,
    Uuid,
    false,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

ENTITIES = (
    "server",
    "server_group",
    "kb_entry",
    "agent_session",
    "remote_session",
    "proposal",
    "secret",
    "user",
    "audit_event",
)
# A row that stands for an item and the documents that follow it: the indexer expands it into more rows.
EXPANDING = ("server_and_linked", "group_and_servers", "proposal_and_session")
REASONS = ("command", "first_start", "settings_changed", "drift", "secret_changed")
REBUILD_STATES = ("waiting", "running", "done", "failed")


def _in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


class SearchOutbox(Base):
    """One line per change: this item changed, index it again. The indexer looks the item up, so a row says nothing of
    what changed. With hide_first the change takes rights away: the document goes before it is written again."""

    __tablename__ = "search_outbox"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="search_outbox_pkey"),
        CheckConstraint(f"entity IN ({_in(ENTITIES + EXPANDING)})", name="search_outbox_entity_check"),
        Index("search_outbox_due_idx", "next_try_at", "id", postgresql_where=text("done_at IS NULL")),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True))
    entity: Mapped[str] = mapped_column(Text)
    entity_id: Mapped[str] = mapped_column(Text)
    hide_first: Mapped[bool] = mapped_column(Boolean, server_default=false())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    next_try_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    task_uid: Mapped[int | None] = mapped_column(BigInteger)
    # A code, never text.
    last_error: Mapped[str | None] = mapped_column(Text)
    done_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SearchIndex(Base):
    """A live index as the indexer last built it. built_at is when that build began to read. index_created_at is
    Meilisearch's own string, compared exactly: another one means the live index is not the one that was built."""

    __tablename__ = "search_indexes"
    __table_args__ = (PrimaryKeyConstraint("name", name="search_indexes_pkey"),)

    name: Mapped[str] = mapped_column(Text)
    settings_version: Mapped[int] = mapped_column(Integer)
    built_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    documents: Mapped[int] = mapped_column(BigInteger)
    index_created_at: Mapped[str] = mapped_column(Text)
    # The last nightly check, so the indexer knows whether it missed a night.
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SearchRebuild(Base):
    """A request to build indexes beside the live ones and swap them in, and how it went."""

    __tablename__ = "search_rebuilds"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="search_rebuilds_pkey"),
        CheckConstraint(f"reason IN ({_in(REASONS)})", name="search_rebuilds_reason_check"),
        CheckConstraint("cardinality(indexes) >= 1", name="search_rebuilds_indexes_check"),
        CheckConstraint(f"state IN ({_in(REBUILD_STATES)})", name="search_rebuilds_state_check"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, server_default=text("gen_random_uuid()"))
    asked_by: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text)
    indexes: Mapped[list[str]] = mapped_column(ARRAY(Text))
    state: Mapped[str] = mapped_column(Text, server_default="waiting")
    asked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    progress: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    # A code, never text.
    error: Mapped[str | None] = mapped_column(Text)
