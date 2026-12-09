"""The decision model's settings: one row, inserted by the migration, switched off until the Owner sets it up."""

from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    LargeBinary,
    PrimaryKeyConstraint,
    SmallInteger,
    Text,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class DecisionModelSettings(Base):
    """The model's name, an optional API base and its sealed key. A NULL model means it is not set up. The gateway's
    role reads every column but the key, which only the executor's role selects (migration 0027)."""

    __tablename__ = "decision_model"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="decision_model_pkey"),
        CheckConstraint("id = 1", name="decision_model_id_check"),
        CheckConstraint("model IS NULL OR char_length(model) BETWEEN 1 AND 200", name="decision_model_model_check"),
        CheckConstraint("NOT enabled OR model IS NOT NULL", name="decision_model_ready_check"),
    )

    id: Mapped[int] = mapped_column(SmallInteger, autoincrement=False)
    enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    model: Mapped[str | None] = mapped_column(Text)
    api_base: Mapped[str | None] = mapped_column(Text)
    # Sealed with the purpose model-key, bound to DECISION_MODEL_ROW.
    api_key: Mapped[bytes | None] = mapped_column(LargeBinary)
    key_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
