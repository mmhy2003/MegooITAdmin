"""Shared helpers of the agents' tests: a profile's body as the Settings page sends it, a profile inserted as the
owner, with its provider key sealed as the API seals it, and a driver's turn with a session token signed with the
gateway tests' key."""

from collections.abc import Sequence
from dataclasses import replace
from typing import Any
from uuid import UUID, uuid4

from conftest import owner_session
from gateway_helpers import TEST_KEY
from sqlalchemy import func

from app.agents.driver import ProfileNow, Turn
from app.agents.models import AgentProfile
from app.gateway import tokens
from app.vault.sealing import seal_value
from app.vault.value import SecretValue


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


def profile_now(api_base: str | None, **over: Any) -> ProfileNow:
    """A LiteLLM profile as a turn sees it, with the model at `api_base`; `over` replaces fields."""
    return replace(
        ProfileNow(
            id=uuid4(),
            name="probe",
            backend="litellm",
            model="openai/megoo-stub",
            api_base=api_base,
            key_set=False,
            system_instructions=None,
            timeout_seconds=600,
            max_commands=20,
            token_budget=2_000_000,
        ),
        **over,
    )


def turn_for(
    session_id: UUID,
    profile: ProfileNow,
    transcript: Sequence[tuple[int, str, Any]],
    url: str,
    model: str = "openai/megoo-stub",
    *,
    key: str | None = "sk-test",
    tokens_used: int = 0,
    model_timeout: float = 30,
    session_token: str | None = None,
) -> Turn:
    """The turn of the agent session on the gateway at `url`, with the profile running `model` with the provider key
    `key` (LiteLLM's openai provider wants one), and the session's token signed with TEST_KEY unless `session_token`
    replaces it."""
    return Turn(
        session_id=session_id,
        profile=replace(profile, model=model),
        provider_key=None if key is None else SecretValue(key.encode()),
        transcript=tuple(transcript),
        gateway_url=url,
        session_token=tokens.make(TEST_KEY, session_id) if session_token is None else session_token,
        tokens_used=tokens_used,
        model_timeout=model_timeout,
    )
