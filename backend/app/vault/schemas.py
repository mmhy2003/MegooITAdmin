"""The request and response bodies of /api/secrets. A value comes in and never goes out: no response body has a
field for it."""

from datetime import date, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, SecretStr, StringConstraints, ValidationInfo, model_validator

from app.vault.crypto import MAX_VALUE_SIZE
from app.vault.redactor import MIN_VALUE_SIZE

SecretName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]{1,64}$")]
EnvVar = Annotated[str, StringConstraints(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")]
Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]
SecretType = Literal["ssh_key", "password", "api_token", "database_credential"]  # = models.SECRET_TYPES


def _check_value(value: SecretStr) -> SecretStr:
    """8 bytes (without surrounding ASCII whitespace, as the redactor counts) to MAX_VALUE_SIZE bytes of UTF-8, no
    NUL. The messages never quote the value."""
    data = value.get_secret_value().encode()
    if b"\x00" in data:
        raise ValueError("a value cannot hold a NUL character")
    if len(data) > MAX_VALUE_SIZE:
        raise ValueError(f"a value is at most {MAX_VALUE_SIZE} bytes")
    if len(data.strip()) < MIN_VALUE_SIZE:
        raise ValueError(f"a value needs at least {MIN_VALUE_SIZE} bytes besides surrounding whitespace")
    return value


Value = Annotated[SecretStr, AfterValidator(_check_value)]


class _TakesValue(BaseModel):
    """pydantic puts a field's input in each of its errors, and a field validator cannot change that: the value is
    wrapped before the fields are validated, so a refused value shows as stars, in the errors as in their text. In
    python mode only, the one FastAPI validates a body in (json mode takes no SecretStr)."""

    @model_validator(mode="before")
    @classmethod
    def _hide_value(cls, data: Any, info: ValidationInfo) -> Any:
        if info.mode == "python" and isinstance(data, dict) and isinstance(data.get("value"), str):
            return {**data, "value": SecretStr(data["value"])}
        return data


class SecretIn(_TakesValue):
    name: SecretName
    group_id: UUID | None = None
    type: SecretType
    # An empty description is stored as none (by the service).
    description: Description | None = None
    env_var: EnvVar | None = None
    rotate_by: date | None = None
    value: Value
    server_ids: list[UUID] = []


class SecretPatch(BaseModel):
    """Only the fields sent change (model_fields_set); null clears."""

    description: Description | None = None
    env_var: EnvVar | None = None
    rotate_by: date | None = None


class ValueIn(_TakesValue):
    value: Value
    # Required: a rotation says its next date, or null for none.
    rotate_by: date | None


class ServersIn(BaseModel):
    server_ids: list[UUID]


class SecretOut(BaseModel):
    id: UUID
    name: str
    group_id: UUID | None
    group_name: str | None
    type: SecretType
    description: str | None
    env_var: str | None
    rotate_by: date | None
    value_set_at: datetime
    created_at: datetime
    updated_at: datetime
    server_ids: list[UUID]
    last_used_at: datetime | None


class UseOut(BaseModel):
    id: UUID
    used_at: datetime
    server_id: UUID | None
    server_name: str | None
    tool: str | None


class UsagePageOut(BaseModel):
    items: list[UseOut]
    has_more: bool
