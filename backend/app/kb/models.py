"""The knowledge base's tables: entries, every saved version of each, the servers an entry links, the passages of its
body that search by meaning compares, the commands and the sessions behind a resolution, and a server's facts. An entry
copies its current version's title, tags and state for the list; a version's content is never changed, only its
verification (migrations 0039 to 0041)."""

import uuid
from datetime import datetime
from typing import Any

from pgvector.sqlalchemy import VECTOR
from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    PrimaryKeyConstraint,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

SUMMARY = "interaction_summary"
ENTRY_TYPES = ("server_profile", "resolution", "runbook", SUMMARY)
# "platform" is the state and the author of what no person or agent wrote.
ENTRY_STATES = ("verified", "unreviewed", "platform")
AUTHOR_TYPES = ("human", "agent", "platform")


def _in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


class KbEntry(Base):
    """An entry of a server group, or a platform entry without one. A server profile names its one server; a server
    has at most one profile. Every new version writes the search vector (app.kb.search.vector_of), which is read only
    inside queries. A runbook made from a resolution names it. An interaction summary names its agent session, the
    person who may read it, and the groups the session touched."""

    __tablename__ = "kb_entries"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="kb_entries_pkey"),
        # A group that still holds entries cannot be deleted.
        ForeignKeyConstraint(["server_group_id"], ["server_groups.id"], name="kb_entries_server_group_id_fkey"),
        ForeignKeyConstraint(
            ["profile_server_id"], ["servers.id"], ondelete="SET NULL", name="kb_entries_profile_server_id_fkey"
        ),
        ForeignKeyConstraint(
            ["promoted_from_id"], ["kb_entries.id"], ondelete="SET NULL", name="kb_entries_promoted_from_id_fkey"
        ),
        ForeignKeyConstraint(["agent_session_id"], ["agent_sessions.id"], name="kb_entries_agent_session_id_fkey"),
        ForeignKeyConstraint(
            ["reader_user_id"], ["users.id"], ondelete="SET NULL", name="kb_entries_reader_user_id_fkey"
        ),
        # A resolution gives one runbook, and a session has one summary.
        UniqueConstraint("promoted_from_id", name="kb_entries_promoted_from_id_key"),
        UniqueConstraint("agent_session_id", name="kb_entries_agent_session_id_key"),
        CheckConstraint(f"type IN ({_in(ENTRY_TYPES)})", name="kb_entries_type_check"),
        CheckConstraint(f"state IN ({_in(ENTRY_STATES)})", name="kb_entries_state_check"),
        CheckConstraint("profile_server_id IS NULL OR type = 'server_profile'", name="kb_entries_profile_check"),
        Index(
            "kb_entries_profile_server_id_key",
            "profile_server_id",
            unique=True,
            postgresql_where=text("profile_server_id IS NOT NULL"),
        ),
        Index("kb_entries_tags_idx", "tags", postgresql_using="gin"),
        Index("kb_entries_group_updated_idx", "server_group_id", "updated_at"),
        Index("kb_entries_state_verified_idx", "state", "last_verified_at"),
        Index("kb_entries_search_idx", "search", postgresql_using="gin"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, default=uuid.uuid4)
    server_group_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    type: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)
    tags: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    profile_server_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    current_version: Mapped[int] = mapped_column(Integer)
    state: Mapped[str] = mapped_column(Text)
    last_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_verified_version: Mapped[int | None] = mapped_column(Integer)
    promoted_from_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    agent_session_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    reader_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    touched_group_ids: Mapped[list[uuid.UUID]] = mapped_column(ARRAY(Uuid), server_default=text("'{}'"))
    search: Mapped[Any] = mapped_column(TSVECTOR, server_default=text("''::tsvector"), deferred=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class KbVersion(Base):
    """One saved state of an entry, after redaction. A person's version is verified by its author; an agent's waits
    for an Admin. Only the platform's may be empty: a profile whose notes nobody has written. The servers are the linked
    servers' IDs and names as they were."""

    __tablename__ = "kb_versions"
    __table_args__ = (
        PrimaryKeyConstraint("entry_id", "number", name="kb_versions_pkey"),
        ForeignKeyConstraint(["entry_id"], ["kb_entries.id"], ondelete="CASCADE", name="kb_versions_entry_id_fkey"),
        ForeignKeyConstraint(
            ["author_user_id"], ["users.id"], ondelete="SET NULL", name="kb_versions_author_user_id_fkey"
        ),
        ForeignKeyConstraint(["agent_session_id"], ["agent_sessions.id"], name="kb_versions_agent_session_id_fkey"),
        ForeignKeyConstraint(
            ["verified_by_id"], ["users.id"], ondelete="SET NULL", name="kb_versions_verified_by_id_fkey"
        ),
        CheckConstraint(f"author_type IN ({_in(AUTHOR_TYPES)})", name="kb_versions_author_type_check"),
        CheckConstraint("(author_type = 'agent') = (agent_session_id IS NOT NULL)", name="kb_versions_author_check"),
        CheckConstraint("body <> '' OR author_type = 'platform'", name="kb_versions_body_check"),
    )

    entry_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    number: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text)
    tags: Mapped[list[str]] = mapped_column(ARRAY(Text))
    servers: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    author_type: Mapped[str] = mapped_column(Text)
    author_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    agent_session_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    author_name: Mapped[str] = mapped_column(Text)
    redacted: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    masked: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    restored_from: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    verified_by_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    verified_by_name: Mapped[str | None] = mapped_column(Text)


class KbEntryServer(Base):
    """A server an entry links now. A server's deletion removes its links."""

    __tablename__ = "kb_entry_servers"
    __table_args__ = (
        PrimaryKeyConstraint("entry_id", "server_id", name="kb_entry_servers_pkey"),
        ForeignKeyConstraint(
            ["entry_id"], ["kb_entries.id"], ondelete="CASCADE", name="kb_entry_servers_entry_id_fkey"
        ),
        ForeignKeyConstraint(
            ["server_id"], ["servers.id"], ondelete="CASCADE", name="kb_entry_servers_server_id_fkey"
        ),
        Index("kb_entry_servers_server_id_idx", "server_id"),
    )

    entry_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    server_id: Mapped[uuid.UUID] = mapped_column(Uuid)


class KbPassage(Base):
    """A piece of an entry's version, with its embedding: a start and an end in the version's body. Passages of
    another version than the current one, or of another generation of the embedding model, are not used."""

    __tablename__ = "kb_passages"
    __table_args__ = (
        PrimaryKeyConstraint("entry_id", "number", name="kb_passages_pkey"),
        ForeignKeyConstraint(["entry_id"], ["kb_entries.id"], ondelete="CASCADE", name="kb_passages_entry_id_fkey"),
        CheckConstraint("start_at >= 0 AND end_at > start_at", name="kb_passages_place_check"),
    )

    entry_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    number: Mapped[int] = mapped_column(Integer)
    version: Mapped[int] = mapped_column(Integer)
    generation: Mapped[int] = mapped_column(Integer)
    start_at: Mapped[int] = mapped_column(Integer)
    end_at: Mapped[int] = mapped_column(Integer)
    embedding: Mapped[Any] = mapped_column(VECTOR())


class KbEntryCommand(Base):
    """A command that ran for an entry, and the entry's version when it was linked. The gateway links it from its own
    records, never on an agent's word."""

    __tablename__ = "kb_entry_commands"
    __table_args__ = (
        PrimaryKeyConstraint("entry_id", "execution_id", name="kb_entry_commands_pkey"),
        ForeignKeyConstraint(
            ["entry_id"], ["kb_entries.id"], ondelete="CASCADE", name="kb_entry_commands_entry_id_fkey"
        ),
        ForeignKeyConstraint(["execution_id"], ["executions.id"], name="kb_entry_commands_execution_id_fkey"),
    )

    entry_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    execution_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    linked_version: Mapped[int] = mapped_column(Integer)


class KbWorked(Base):
    """A session in which a resolution solved the problem, once per session, with the agent's evidence after redaction.
    The server's and the group's names are kept as they were."""

    __tablename__ = "kb_worked"
    __table_args__ = (
        PrimaryKeyConstraint("entry_id", "session_id", name="kb_worked_pkey"),
        ForeignKeyConstraint(["entry_id"], ["kb_entries.id"], ondelete="CASCADE", name="kb_worked_entry_id_fkey"),
        ForeignKeyConstraint(["session_id"], ["agent_sessions.id"], name="kb_worked_session_id_fkey"),
        ForeignKeyConstraint(["server_id"], ["servers.id"], ondelete="SET NULL", name="kb_worked_server_id_fkey"),
        CheckConstraint("char_length(evidence) BETWEEN 1 AND 500", name="kb_worked_evidence_check"),
    )

    entry_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    session_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    version: Mapped[int] = mapped_column(Integer)
    evidence: Mapped[str] = mapped_column(Text)
    server_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    server_name: Mapped[str] = mapped_column(Text)
    group_name: Mapped[str] = mapped_column(Text)
    worked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class KbFacts(Base):
    """The facts of a server profile, which the platform refreshes beside the entry's notes, without a new version.
    data_at is when the server last told them; refreshed_at when the platform last looked."""

    __tablename__ = "kb_facts"
    __table_args__ = (
        PrimaryKeyConstraint("entry_id", name="kb_facts_pkey"),
        ForeignKeyConstraint(["entry_id"], ["kb_entries.id"], ondelete="CASCADE", name="kb_facts_entry_id_fkey"),
        ForeignKeyConstraint(["server_id"], ["servers.id"], ondelete="CASCADE", name="kb_facts_server_id_fkey"),
        UniqueConstraint("server_id", name="kb_facts_server_id_key"),
    )

    entry_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    server_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    data: Mapped[Any] = mapped_column(JSONB)
    text: Mapped[str] = mapped_column(Text)
    data_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    refreshed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
