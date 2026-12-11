"""Server groups, the unit roles and grants are given for, the servers in them with their tags, and what the
collector last saw of each server."""

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    PrimaryKeyConstraint,
    SmallInteger,
    Text,
    Uuid,
    false,
    func,
    text,
    true,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

# What a destructive approval needs in a group: one approver with a code, two approvers, or two each with a code.
DESTRUCTIVE_APPROVALS = ("one_with_code", "two_approvers", "two_approvers_with_codes")
# Which agent profiles may work on a group's servers: all of them, or only those in server_group_agent_profiles.
AGENT_PROFILE_RULES = ("all", "listed")


class ServerGroup(Base):
    __tablename__ = "server_groups"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="server_groups_pkey"),
        # Names are unique without regard to case.
        Index("server_groups_name_key", text("lower(name)"), unique=True),
        CheckConstraint("session_idle_minutes BETWEEN 1 AND 240", name="server_groups_session_idle_minutes_check"),
        CheckConstraint(
            "session_recording_days BETWEEN 1 AND 3650", name="server_groups_session_recording_days_check"
        ),
        CheckConstraint(
            "destructive_approval IN (" + ", ".join(f"'{v}'" for v in DESTRUCTIVE_APPROVALS) + ")",
            name="server_groups_destructive_approval_check",
        ),
        CheckConstraint(
            "agent_profile_rule IN (" + ", ".join(f"'{v}'" for v in AGENT_PROFILE_RULES) + ")",
            name="server_groups_agent_profile_rule_check",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    # The remote access policy: it binds everyone who opens a terminal on the group's servers, the Owner too.
    session_require_reason: Mapped[bool] = mapped_column(Boolean, server_default=false())
    session_require_second_factor: Mapped[bool] = mapped_column(Boolean, server_default=false())
    # The hours new sessions may open in ({"days", "from", "to", "time_zone"}), or None for any time.
    session_hours: Mapped[dict | None] = mapped_column(JSONB)
    # Minutes without input after which a session is closed, 1 to 240.
    session_idle_minutes: Mapped[int] = mapped_column(SmallInteger, server_default=text("15"))
    # Days a terminal recording is kept after its session ended, 1 to 3650.
    session_recording_days: Mapped[int] = mapped_column(SmallInteger, server_default=text("90"))
    # Whether its terminals' Files panel may browse and move files (SFTP).
    session_file_transfer: Mapped[bool] = mapped_column(Boolean, server_default=false())
    # Whether its desktops may share the clipboard, and its RDP desktops a drive.
    session_desktop_clipboard: Mapped[bool] = mapped_column(Boolean, server_default=false())
    session_desktop_drive: Mapped[bool] = mapped_column(Boolean, server_default=false())
    # The approval policy: what a destructive approval needs, and whether a person may approve their own session's
    # proposals.
    destructive_approval: Mapped[str] = mapped_column(Text, server_default=text("'two_approvers_with_codes'"))
    own_session_approvals: Mapped[bool] = mapped_column(Boolean, server_default=true())
    # The group rule: "all" agent profiles may work on its servers, or only the "listed" ones.
    agent_profile_rule: Mapped[str] = mapped_column(Text, server_default=text("'all'"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Server(Base):
    __tablename__ = "servers"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="servers_pkey"),
        # No cascade: a group that holds servers cannot be deleted.
        ForeignKeyConstraint(["server_group_id"], ["server_groups.id"], name="servers_server_group_id_fkey"),
        CheckConstraint("port BETWEEN 1 AND 65535", name="servers_port_check"),
        CheckConstraint("os IN ('linux', 'windows')", name="servers_os_check"),
        CheckConstraint("(host_key IS NULL) = (host_key_pinned_at IS NULL)", name="servers_host_key_pinned_check"),
        CheckConstraint("host_key_changed_at IS NULL OR host_key IS NOT NULL", name="servers_host_key_changed_check"),
        CheckConstraint("metrics_interval_seconds BETWEEN 1 AND 10", name="servers_metrics_interval_seconds_check"),
        # Names are unique across all groups, without regard to case.
        Index("servers_name_key", text("lower(name)"), unique=True),
        Index("servers_server_group_id_idx", "server_group_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, default=uuid.uuid4)
    server_group_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    name: Mapped[str] = mapped_column(Text)
    address: Mapped[str] = mapped_column(Text)
    port: Mapped[int] = mapped_column(Integer)
    os: Mapped[str] = mapped_column(Text)
    role: Mapped[str | None] = mapped_column(Text)
    # The pinned host key as an OpenSSH line ("ssh-ed25519 AAAA…"), set only by a pin.
    host_key: Mapped[str | None] = mapped_column(Text)
    host_key_pinned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The candidate: the key last fetched for pinning, or the key presented at a blocked connection.
    host_key_offered: Mapped[str | None] = mapped_column(Text)
    host_key_offered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Set when a connection met another key: the server is blocked until it is reviewed.
    host_key_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Seconds between two samples of the collector, 1 to 10.
    metrics_interval_seconds: Mapped[int] = mapped_column(SmallInteger, server_default=text("5"))
    connection_settings: Mapped[dict] = mapped_column(JSONB, server_default=text("""'{"username": "megoo"}'::jsonb"""))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ServerTag(Base):
    __tablename__ = "server_tags"
    __table_args__ = (
        PrimaryKeyConstraint("server_id", "tag", name="server_tags_pkey"),
        ForeignKeyConstraint(["server_id"], ["servers.id"], ondelete="CASCADE", name="server_tags_server_id_fkey"),
        CheckConstraint("tag = lower(tag) AND char_length(tag) BETWEEN 1 AND 32", name="server_tags_tag_check"),
        Index("server_tags_tag_idx", "tag"),
    )

    server_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    tag: Mapped[str] = mapped_column(Text)


UNREACHABLE_REASONS = ("unreachable", "key_refused", "ssh_error", "no_samples")
NOT_MONITORED_REASONS = ("not_an_ssh_server", "host_key_not_pinned", "host_key_changed")
# reason IN (…) is NULL when reason is NULL, and a check passes on NULL: IS NOT NULL makes it refuse.
STATE_CHECK = (
    "(state = 'reachable' AND reason IS NULL)"
    " OR (state = 'unreachable' AND reason IS NOT NULL"
    " AND reason IN ('unreachable', 'key_refused', 'ssh_error', 'no_samples'))"
    " OR (state = 'not_monitored' AND reason IS NOT NULL"
    " AND reason IN ('not_an_ssh_server', 'host_key_not_pinned', 'host_key_changed'))"
)


class ServerStatus(Base):
    """What the collector last saw of a server. Written only when the state or the reason changes."""

    __tablename__ = "server_status"
    __table_args__ = (
        PrimaryKeyConstraint("server_id", name="server_status_pkey"),
        ForeignKeyConstraint(["server_id"], ["servers.id"], ondelete="CASCADE", name="server_status_server_id_fkey"),
        CheckConstraint(STATE_CHECK, name="server_status_state_check"),
    )

    server_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    state: Mapped[str] = mapped_column(Text)
    reason: Mapped[str | None] = mapped_column(Text)
    since: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_sample_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
