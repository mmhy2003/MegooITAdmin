"""The request and response bodies of /api/notifications/email, /api/notification-channels and
/api/notifications/app-address."""

from datetime import datetime
from typing import Annotated, Literal, Self
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import AfterValidator, BaseModel, BeforeValidator, Field, StringConstraints, model_validator

from app.users.schemas import Email

Severity = Literal["warning", "critical"]
# Which proposals a channel or the email gets a notice of: none, every one, those that change a server, or only the
# destructive ones.
ProposalNotices = Literal["off", "all", "change", "destructive"]
MAX_EXTRA_ADDRESSES = 20


def _blank_is_none(value: object) -> object:
    """A blank text is no value: the pages send "" for an empty field."""
    if isinstance(value, str) and not value.strip():
        return None
    return value


def _unique(addresses: list[str]) -> list[str]:
    """The addresses once each, in the order sent, and at most MAX_EXTRA_ADDRESSES of them."""
    unique = list(dict.fromkeys(addresses))
    if len(unique) > MAX_EXTRA_ADDRESSES:
        raise ValueError(f"at most {MAX_EXTRA_ADDRESSES} addresses")
    return unique


Text = Annotated[
    Annotated[str, StringConstraints(strip_whitespace=True, max_length=255)] | None, BeforeValidator(_blank_is_none)
]
Address = Annotated[Email | None, BeforeValidator(_blank_is_none)]


class EmailIn(BaseModel):
    """The whole email settings. password omitted or None keeps the saved one, "" removes it, and any other text
    replaces it."""

    enabled: bool
    host: Text = None
    port: Annotated[int, Field(ge=1, le=65535)] = 587
    security: Literal["starttls", "tls", "none"] = "starttls"
    username: Text = None
    password: Annotated[str | None, Field(max_length=1024)] = None
    from_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)] = "MegooITAdmin"
    from_address: Address = None
    extra_addresses: Annotated[list[Email], AfterValidator(_unique)] = []
    min_severity: Severity = "warning"
    proposal_notices: ProposalNotices = "off"

    @model_validator(mode="after")
    def _ready_when_enabled(self) -> Self:
        if self.enabled and (self.host is None or self.from_address is None):
            raise ValueError("email needs a host and a from address before it is switched on")
        return self


class DeliveryOut(BaseModel):
    """The last delivery: at is when it was delivered, when it is tried next while pending, or when it was last tried
    once it failed."""

    state: Literal["pending", "delivered", "failed"]
    at: datetime
    error: str | None


class EmailOut(BaseModel):
    enabled: bool
    host: str | None
    port: int
    security: str
    username: str | None
    password_set: bool
    from_name: str
    from_address: str | None
    extra_addresses: list[str]
    min_severity: str
    proposal_notices: str
    last_delivery: DeliveryOut | None


ChannelKind = Literal["webhook_json", "webhook_slack", "telegram"]
ChannelName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
# The secret fields carry no constraint of their own: a refused value is answered with a code, never echoed back.
SecretText = Annotated[str | None, BeforeValidator(_blank_is_none)]


class ChannelIn(BaseModel):
    """A new channel: a webhook's url, or a Telegram bot's token and chat."""

    name: ChannelName
    kind: ChannelKind
    min_severity: Severity = "warning"
    proposal_notices: ProposalNotices = "off"
    enabled: bool = True
    url: SecretText = None
    bot_token: SecretText = None
    chat_id: SecretText = None


class ChannelPatch(BaseModel):
    """The fields to change. A secret field sent replaces that part of the secret."""

    name: ChannelName | None = None
    kind: ChannelKind | None = None
    min_severity: Severity | None = None
    proposal_notices: ProposalNotices | None = None
    enabled: bool | None = None
    url: SecretText = None
    bot_token: SecretText = None
    chat_id: SecretText = None


class ChannelOut(BaseModel):
    id: UUID
    name: str
    kind: str
    min_severity: str
    proposal_notices: str
    enabled: bool
    hint: str
    created_at: datetime
    updated_at: datetime
    last_delivery: DeliveryOut | None


class TestResultOut(BaseModel):
    ok: bool
    error: str | None


MAX_APP_URL = 255


def app_address(value: str | None) -> str | None:
    """The App address as it is kept: scheme://host[:port], from an http or https address with a host and no user,
    path, query or fragment. ValueError otherwise, which the service answers with a code: the value is never echoed."""
    if value is None:
        return None
    if len(value) > MAX_APP_URL or any(c.isspace() or not c.isprintable() for c in value):
        raise ValueError("bad_app_address")
    parts = urlsplit(value)
    try:
        parts.port
    except ValueError:
        raise ValueError("bad_app_address") from None
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
    ):
        raise ValueError("bad_app_address")
    return f"{parts.scheme}://{parts.netloc}"


class AppAddressIn(BaseModel):
    """The address people open the app at; None, or blank, removes it. app_address() checks it in the service."""

    app_url: Annotated[str | None, BeforeValidator(_blank_is_none)]


class AppAddressOut(BaseModel):
    app_url: str | None
