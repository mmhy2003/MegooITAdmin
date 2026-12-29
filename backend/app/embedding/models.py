"""The embedding model's settings: one row, inserted by the migration, switched off until the Owner sets it up."""

from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Integer,
    LargeBinary,
    PrimaryKeyConstraint,
    SmallInteger,
    Text,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class EmbeddingModelSettings(Base):
    """The model's name, an optional API base and its sealed key. A NULL model means it is not set up. The generation
    goes up when the name or the API base changes, and passages of another generation are not used. The gateway's role
    reads every column but the key, which only the executor's role selects, and writes the last failure and the next
    try (migration 0040)."""

    __tablename__ = "embedding_model"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="embedding_model_pkey"),
        CheckConstraint("id = 1", name="embedding_model_id_check"),
        CheckConstraint("model IS NULL OR char_length(model) BETWEEN 1 AND 200", name="embedding_model_model_check"),
        CheckConstraint("NOT enabled OR model IS NOT NULL", name="embedding_model_ready_check"),
    )

    id: Mapped[int] = mapped_column(SmallInteger, autoincrement=False)
    enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    model: Mapped[str | None] = mapped_column(Text)
    api_base: Mapped[str | None] = mapped_column(Text)
    # Sealed with the purpose embedding-key.
    api_key: Mapped[bytes | None] = mapped_column(LargeBinary)
    key_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    generation: Mapped[int] = mapped_column(Integer, server_default=text("1"))
    # The state of the gateway's loop: why its last pass stopped, and when it tries again.
    last_failure: Mapped[str | None] = mapped_column(Text)
    last_failure_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
