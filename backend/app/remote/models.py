"""Terminal sessions, kept as the record of who opened a shell where and for how long, the encrypted pieces of their
recordings, and the second-factor codes a signed-in browser verified for a server group."""

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    PrimaryKeyConstraint,
    Text,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class RemoteSession(Base):
    """One terminal: opened, then closed in place. The server's name and group are kept as they were at open."""

    __tablename__ = "remote_sessions"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="remote_sessions_pkey"),
        # Users are never deleted; the cascade is for the tests' clean-up.
        ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE", name="remote_sessions_user_id_fkey"),
        ForeignKeyConstraint(
            ["server_id"], ["servers.id"], ondelete="SET NULL", name="remote_sessions_server_id_fkey"
        ),
        CheckConstraint("protocol IN ('ssh', 'rdp', 'vnc')", name="remote_sessions_protocol_check"),
        CheckConstraint("char_length(reason) BETWEEN 1 AND 500", name="remote_sessions_reason_check"),
        CheckConstraint("(ended_at IS NULL) = (end_reason IS NULL)", name="remote_sessions_ended_check"),
        CheckConstraint("char_length(end_note) BETWEEN 1 AND 500", name="remote_sessions_end_note_check"),
        # A person's open sessions, counted against the limit.
        Index("remote_sessions_open_idx", "user_id", postgresql_where=text("ended_at IS NULL")),
        # The audit list, newest first.
        Index("remote_sessions_started_idx", "started_at"),
        # The sessions that still hold a recording, for the retention sweeper.
        Index("remote_sessions_recording_idx", "ended_at", postgresql_where=text("recording_key IS NOT NULL")),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, default=uuid.uuid4)
    protocol: Mapped[str] = mapped_column(Text, server_default=text("'ssh'"))
    user_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    # None once the server is removed.
    server_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    server_name: Mapped[str] = mapped_column(Text)
    server_group_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    # The account on the server the shell signed in as.
    account: Mapped[str] = mapped_column(Text)
    reason: Mapped[str | None] = mapped_column(Text)
    source_ip: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    end_reason: Mapped[str | None] = mapped_column(Text)
    exit_status: Mapped[int | None] = mapped_column(Integer)
    # The recording's own key, wrapped by the master key; None before recordings existed and once retention deleted it.
    recording_key: Mapped[bytes | None] = mapped_column(LargeBinary)
    # The size of the stored pieces, set at close.
    recording_bytes: Mapped[int | None] = mapped_column(BigInteger)
    recording_deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The Owner who ended the session, and what they wrote.
    ended_by_name: Mapped[str | None] = mapped_column(Text)
    end_note: Mapped[str | None] = mapped_column(Text)


class RecordingChunk(Base):
    """One piece of a session's recording, compressed and encrypted, in the order it was written."""

    __tablename__ = "session_recording_chunks"
    __table_args__ = (
        PrimaryKeyConstraint("session_id", "seq", name="session_recording_chunks_pkey"),
        ForeignKeyConstraint(
            ["session_id"],
            ["remote_sessions.id"],
            ondelete="CASCADE",
            name="session_recording_chunks_session_id_fkey",
        ),
    )

    session_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    seq: Mapped[int] = mapped_column(Integer)
    data: Mapped[bytes] = mapped_column(LargeBinary)


class SessionVerification(Base):
    """When a signed-in browser last gave a right code for a group's terminals. It goes with its sign-in."""

    __tablename__ = "session_verifications"
    __table_args__ = (
        PrimaryKeyConstraint("auth_session_id", "server_group_id", name="session_verifications_pkey"),
        ForeignKeyConstraint(
            ["auth_session_id"],
            ["auth_sessions.id"],
            ondelete="CASCADE",
            name="session_verifications_auth_session_id_fkey",
        ),
        ForeignKeyConstraint(
            ["server_group_id"],
            ["server_groups.id"],
            ondelete="CASCADE",
            name="session_verifications_server_group_id_fkey",
        ),
    )

    auth_session_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    server_group_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    verified_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
