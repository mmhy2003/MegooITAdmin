"""The accounts a server's desktop signs in with: a user name, a domain and a sealed password each."""

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    LargeBinary,
    PrimaryKeyConstraint,
    Text,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class DesktopAccount(Base):
    __tablename__ = "server_desktop_accounts"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="server_desktop_accounts_pkey"),
        ForeignKeyConstraint(
            ["server_id"], ["servers.id"], ondelete="CASCADE", name="server_desktop_accounts_server_id_fkey"
        ),
        CheckConstraint("char_length(username) BETWEEN 1 AND 104", name="server_desktop_accounts_username_check"),
        CheckConstraint("char_length(domain) BETWEEN 1 AND 64", name="server_desktop_accounts_domain_check"),
        # One account per user name and domain on a server, without regard to case.
        Index(
            "server_desktop_accounts_name_key",
            "server_id",
            text("lower(coalesce(username, ''))"),
            text("lower(coalesce(domain, ''))"),
            unique=True,
        ),
        Index("server_desktop_accounts_server_idx", "server_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, default=uuid.uuid4)
    server_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    # None only for a VNC password without a user name.
    username: Mapped[str | None] = mapped_column(Text)
    domain: Mapped[str | None] = mapped_column(Text)
    # Sealed under the desktop key, with the row's id as associated data.
    password: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
