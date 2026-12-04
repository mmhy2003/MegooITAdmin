"""The request and response bodies of /api/server-groups/{group_id}/protected-processes."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, field_validator

MAX_NAME = 15  # the kernel's limit of a process name (comm)


class NameIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        """Stripped, 1 to MAX_NAME characters, without whitespace, control characters or "/"; else 422."""
        value = value.strip()
        if not 1 <= len(value) <= MAX_NAME:
            raise ValueError(f"1 to {MAX_NAME} characters")
        if any(char.isspace() or not char.isprintable() or char == "/" for char in value):
            raise ValueError("no whitespace, control characters or /")
        return value


class NameOut(BaseModel):
    id: UUID
    name: str
    created_at: datetime


class ProtectedOut(BaseModel):
    # Whether the person adds and removes names: the Owner, or an Admin of the group.
    can_manage: bool
    # By name.
    names: list[NameOut]
