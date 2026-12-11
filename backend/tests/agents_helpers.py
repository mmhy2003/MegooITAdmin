"""Shared helpers of the agents' tests: a profile's body as the Settings page sends it, and a profile inserted as the
owner, with its provider key sealed as the API seals it."""

from typing import Any
from uuid import UUID, uuid4

from conftest import owner_session
from sqlalchemy import func

from app.agents.models import AgentProfile
from app.vault.sealing import seal_value


def profile_body(**over: Any) -> dict[str, Any]:
    """The whole profile of POST and PUT /api/agent-profiles, with no key; `over` replaces fields."""
    return {
        "name": "Claude via OpenRouter",
        "backend": "litellm",
        "model": "openrouter/anthropic/claude-sonnet-4.5",
        "api_base": None,
        "system_instructions": "Answer briefly.",
        "timeout_seconds": 600,
        "max_commands": 20,
        "token_budget": 2_000_000,
    } | over


async def make_profile(
    name: str = "probe",
    *,
    model: str = "openai/megoo-stub",
    api_base: str | None = None,
    key: str | None = None,
    system_instructions: str | None = None,
    timeout_seconds: int | None = 600,
    max_commands: int | None = 20,
    token_budget: int | None = 2_000_000,
) -> UUID:
    """Inserts a LiteLLM profile as the owner and returns its ID. `key` is sealed with the purpose agent-key, bound to
    the profile."""
    profile_id = uuid4()
    async with owner_session() as session:
        session.add(
            AgentProfile(
                id=profile_id,
                name=name,
                backend="litellm",
                model=model,
                api_base=api_base,
                api_key=None if key is None else await seal_value(session, "agent-key", profile_id, key.encode()),
                key_changed_at=None if key is None else func.now(),
                system_instructions=system_instructions,
                timeout_seconds=timeout_seconds,
                max_commands=max_commands,
                token_budget=token_budget,
            )
        )
        await session.commit()
    return profile_id
