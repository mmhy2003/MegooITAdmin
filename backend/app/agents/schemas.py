"""The request and response bodies of /api/agent-profiles, of a server group's rule for them, and of
/api/agent-sessions."""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints, model_validator

from app.agents import acp_agents
from app.decision.schemas import ApiBase, _blank_is_none
from app.launcher import shape


class AgentProfileIn(BaseModel):
    """The whole profile, for POST and PUT. api_key omitted or None keeps the saved key, "" removes it, and any other
    text replaces it. An empty limit means none. A litellm profile takes no agent; an acp profile names one of
    app/agents/acp_agents.py, a model of the launcher's shape and an api_base."""

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    backend: Literal["litellm", "acp"] = "litellm"
    agent: Annotated[str | None, BeforeValidator(_blank_is_none)] = None
    model: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    api_base: ApiBase = None
    api_key: Annotated[str | None, Field(max_length=4096)] = None
    system_instructions: Annotated[str | None, Field(max_length=20000), BeforeValidator(_blank_is_none)] = None
    timeout_seconds: Annotated[int, Field(ge=1, le=86400)] | None = 600
    max_commands: Annotated[int, Field(ge=1, le=1000)] | None = 20
    token_budget: Annotated[int, Field(ge=1, le=10_000_000_000)] | None = 2_000_000

    @model_validator(mode="after")
    def _fields_of_the_backend(self) -> "AgentProfileIn":
        if self.backend == "litellm":
            if self.agent is not None:
                raise ValueError("a litellm profile takes no agent")
            return self
        if acp_agents.entry(self.agent) is None:
            raise ValueError("agent must be one of " + ", ".join(agent.name for agent in acp_agents.AGENTS))
        if not shape.model_ok(self.model):
            raise ValueError("the model is one letter or digit, then up to 199 of letters, digits and . _ : / @ + -")
        if self.api_base is None:
            raise ValueError("an acp profile needs an api_base")
        return self


class AgentProfileOut(BaseModel):
    """A profile, with whether a key is saved but never the key, and how many server groups allow it of how many."""

    id: UUID
    name: str
    backend: str
    agent: str | None
    model: str | None
    api_base: str | None
    key_set: bool
    key_changed_at: datetime | None
    system_instructions: str | None
    timeout_seconds: int | None
    max_commands: int | None
    token_budget: int | None
    groups_allowed: int
    groups_total: int
    created_at: datetime
    updated_at: datetime


class AcpAgentOut(BaseModel):
    name: str
    label: str
    api_family: str
    api_base_example: str
    version: str


class AcpAgentsOut(BaseModel):
    """The ACP agents a profile may run, and whether this instance runs sandboxes."""

    sandboxes: bool
    agents: list[AcpAgentOut]


class AgentProfileTestOut(BaseModel):
    """Whether the profile's model called the test tool, in how many milliseconds, and if not why: a model client
    reason, vault_unavailable or no_tool_call."""

    ok: bool
    ms: int
    reason: str | None


class GroupRuleIn(BaseModel):
    """A server group's rule: every profile may work on its servers, or only the listed ones. Under "all" the list must
    be empty."""

    rule: Literal["all", "listed"]
    profile_ids: Annotated[list[UUID], Field(max_length=500)] = []

    @model_validator(mode="after")
    def _no_list_under_all(self) -> "GroupRuleIn":
        if self.rule == "all" and self.profile_ids:
            raise ValueError("the rule all takes no profile_ids")
        return self


class GroupRuleProfile(BaseModel):
    id: UUID
    name: str
    model: str | None
    allowed: bool


class GroupRuleOut(BaseModel):
    """The group's rule, and every profile by name without regard to case, with whether it may work there."""

    rule: Literal["all", "listed"]
    profiles: list[GroupRuleProfile]


def _not_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("the message is blank")
    return value


# Kept as sent: the secret scan's places count from the browser's text. The stored text is stripped.
Message = Annotated[str, StringConstraints(min_length=1, max_length=16384), AfterValidator(_not_blank)]


EvidenceText = Annotated[str, Field(min_length=1, max_length=262_144)]


class TerminalEvidenceIn(BaseModel):
    """Text the person selected in a terminal of theirs."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["terminal"]
    remote_session_id: UUID
    text: EvidenceText


class LogsEvidenceIn(BaseModel):
    """Log lines of one server, with the label the browser shows for them."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["logs"]
    server_id: UUID
    label: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    text: EvidenceText


class AlertEvidenceIn(BaseModel):
    """An alert of a server the person sees: the server builds its text from the alert's row."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["alert"]
    alert_id: UUID


EvidenceIn = Annotated[TerminalEvidenceIn | LogsEvidenceIn | AlertEvidenceIn, Field(discriminator="kind")]


class StartIn(BaseModel):
    agent_profile_id: UUID
    message: Message
    evidence: Annotated[list[EvidenceIn], Field(max_length=5)] = []
    allow_secret_like: bool = False  # the person says the message's secret-like text holds no secret


class MessageIn(BaseModel):
    message: Message
    evidence: Annotated[list[EvidenceIn], Field(max_length=5)] = []
    allow_secret_like: bool = False


class PickableProfile(BaseModel):
    """A profile a person may start a session with: no key, no limits."""

    id: UUID
    name: str
    model: str | None


class TranscriptRowOut(BaseModel):
    """One transcript row. A tool row's content, and each piece of evidence of a user row, leaves out its nonce."""

    seq: int
    role: str
    content: Any
    author_id: UUID | None
    tool_call_id: UUID | None
    input_tokens: int | None
    output_tokens: int | None
    cost_microusd: int | None
    created_at: datetime


class WriteUpOut(BaseModel):
    """One time the platform asked the agent for a resolution. entry_id and entry_title are None without an entry, once
    it is gone, and for a reader who may not read it."""

    id: UUID
    state: str
    reason: str | None
    attempt: int
    started_at: datetime
    finished_at: datetime | None
    entry_id: UUID | None
    entry_title: str | None
    entry_version: int | None
    input_tokens: int
    output_tokens: int
    cost_microusd: int | None


class AgentSessionOut(BaseModel):
    """A session, whether a turn is owed or running, its totals over every row and write-up, its write-ups, oldest
    first, and its rows after the seq asked for."""

    id: UUID
    user_id: UUID
    agent_profile_id: UUID | None
    profile_name: str
    backend: str
    model: str | None
    title: str | None
    started_at: datetime
    ended_at: datetime | None
    turn_in_progress: bool
    input_tokens: int
    output_tokens: int
    cost_microusd: int | None
    write_ups: list[WriteUpOut]
    messages: list[TranscriptRowOut]


SessionState = Literal["working", "waiting_approval", "idle", "ended"]


class AgentSessionItem(BaseModel):
    """A session in its person's list: last_message_at is its newest row's time, or started_at without rows."""

    id: UUID
    title: str | None
    profile_name: str
    model: str | None
    started_at: datetime
    ended_at: datetime | None
    last_message_at: datetime
    state: SessionState


class AgentSessionPage(BaseModel):
    """A page of the list; next_before is the last item's last_message_at when the page is full, else None."""

    items: list[AgentSessionItem]
    next_before: datetime | None
