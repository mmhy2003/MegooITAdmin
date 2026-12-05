"""The protected process names of a server group: processes of these names no action may touch."""

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    PrimaryKeyConstraint,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class ProtectedProcessName(Base):
    """One name of a server group. A name is added or removed, never changed in place."""

    __tablename__ = "protected_process_names"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="protected_process_names_pkey"),
        ForeignKeyConstraint(
            ["server_group_id"],
            ["server_groups.id"],
            ondelete="CASCADE",
            name="protected_process_names_server_group_id_fkey",
        ),
        UniqueConstraint("server_group_id", "name", name="protected_process_names_server_group_id_name_key"),
        # 15: the kernel's limit of a process name (comm).
        CheckConstraint("char_length(name) BETWEEN 1 AND 15", name="protected_process_names_name_check"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, default=uuid.uuid4)
    server_group_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    name: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
