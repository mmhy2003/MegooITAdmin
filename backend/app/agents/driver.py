"""The AgentDriver interface: one turn of an agent session, run by the driver of the profile's backend, as a stream of
events that the worker writes to the transcript. The LiteLLM driver is the first and the ACP driver the second. Choosing
a driver loads neither LiteLLM nor the ACP SDK."""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, Protocol
from uuid import UUID

from app.vault.value import SecretValue

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.core.config import Settings


@dataclass(frozen=True)
class ToolCallAsked:
    id: str
    name: str
    arguments: dict[str, Any] | None  # None when the arguments are not a JSON object


@dataclass(frozen=True)
class ProfileNow:
    """The agent profile as the turn starts."""

    id: UUID
    name: str
    backend: str
    model: str | None
    api_base: str | None
    key_set: bool
    system_instructions: str | None
    timeout_seconds: int | None
    max_commands: int | None
    token_budget: int | None
    agent: str | None = None  # the agent's name on the launcher's list, for acp


@dataclass(frozen=True)
class Turn:
    session_id: UUID
    profile: ProfileNow
    provider_key: SecretValue | None
    transcript: tuple[tuple[int, str, Any], ...]  # (seq, role, content)
    gateway_url: str
    session_token: str
    tokens_used: int  # the session's input + output tokens so far
    model_timeout: float
    max_model_calls: int | None = None  # None: MODEL_CALLS_PER_TURN of limits.py


@dataclass(frozen=True)
class AgentWriting:
    """A piece of the answer being written: shown, never stored."""

    text: str


@dataclass(frozen=True)
class AgentSaid:
    """The model's answer: it becomes an assistant row."""

    text: str | None
    tool_calls: tuple[ToolCallAsked, ...]
    input_tokens: int
    output_tokens: int
    cost_microusd: int | None


@dataclass(frozen=True)
class ToolAnswered:
    """The gateway's answer to one tool call: it becomes a tool row."""

    call_id: str
    tool: str
    is_error: bool
    answer: Any
    tool_call_id: UUID | None
    nonce: str


@dataclass(frozen=True)
class TurnEnded:
    """The turn failed or hit a limit: it becomes a note. A reply with no tool call ends the turn without one."""

    event: Literal["turn_failed", "limit_reached"]
    reason: str
    end_session: bool = False


@dataclass(frozen=True)
class SandboxStarted:
    """A sandbox was opened for the turn: an audit event, never a row."""

    agent: str


@dataclass(frozen=True)
class SandboxEnded:
    """The turn's sandbox is gone: an audit event, never a row. `reason` is "closed", "stopped", "error", a limit or a
    failure reason."""

    agent: str
    exit_code: int | None
    reason: str | None


TurnEvent = AgentWriting | AgentSaid | ToolAnswered | TurnEnded | SandboxStarted | SandboxEnded


class AgentDriver(Protocol):
    def run_turn(self, turn: Turn) -> AsyncIterator[TurnEvent]: ...


def driver_for(
    backend: str, settings: "Settings", sessions: "async_sessionmaker[AsyncSession] | None"
) -> AgentDriver | None:
    """The driver of the backend, or None when the backend has none."""
    if backend == "litellm":
        from app.agents.litellm_driver import LiteLlmDriver

        return LiteLlmDriver()
    if backend == "acp":
        from app.agents.acp_driver import AcpDriver

        return AcpDriver(settings, sessions)
    return None
