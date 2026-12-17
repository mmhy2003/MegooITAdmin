"""Which session a relay token serves, read through the relay's own role, and its provider key held in memory."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from agents_helpers import make_profile, make_session
from approvals_helpers import as_role
from conftest import owner_session
from gateway_helpers import make_agent_session, make_person
from sqlalchemy import select, text

from app.agents.models import AgentProfile
from app.relay import identity
from app.relay.keys import KeyCache
from app.vault.door import OpeningNotFound, VaultUnavailable
from app.vault.value import SecretValue

API_BASE = "http://model.example:8091/v1"


async def _served_or_refused(relay_sessions, session_id: UUID):
    async with relay_sessions() as db:
        return await identity.served(db, session_id)


async def test_a_session_is_served_by_its_profiles_api_base_and_key(vault_door, relay_sessions):
    person = await make_person("served@example.com")
    profile_id = await make_profile(api_base=API_BASE, key="sk-relay")
    session_id = await make_session(person, profile_id)
    async with owner_session() as session:
        changed_at = await session.scalar(select(AgentProfile.key_changed_at).where(AgentProfile.id == profile_id))

    served = await _served_or_refused(relay_sessions, session_id)

    assert served == identity.Served(session_id, profile_id, API_BASE, changed_at, 2_000_000, 0)


async def test_a_session_is_served_with_its_profiles_token_budget_and_its_usage_count(vault_door, relay_sessions):
    person = await make_person("counted@example.com")
    session_id = await make_session(person, await make_profile(api_base=API_BASE, key="sk-relay", token_budget=500))
    async with owner_session() as session:
        await session.execute(
            text("INSERT INTO agent_session_usage (session_id, input_tokens, output_tokens) VALUES (:id, 30, 12)"),
            {"id": session_id},
        )
        await session.commit()

    served = await _served_or_refused(relay_sessions, session_id)

    assert (served.token_budget, served.tokens_used) == (500, 42)


async def _unknown(person):
    return uuid4()


async def _ended(person):
    return await make_agent_session(person, ended=True)


async def _disabled(_person):
    disabled = await make_person("disabled@example.com", disabled=True)
    return await make_session(disabled, await make_profile(api_base=API_BASE, key="sk-relay"))


async def _profile_deleted(person):
    profile_id = await make_profile(api_base=API_BASE, key="sk-relay")
    session_id = await make_session(person, profile_id)
    await as_role("DELETE FROM agent_profiles WHERE id = :id", {"id": profile_id})
    return session_id


async def _no_api_base(person):
    return await make_session(person, await make_profile(api_base=None, key="sk-relay"))


async def _no_key(person):
    return await make_session(person, await make_profile(api_base=API_BASE))


@pytest.mark.parametrize(
    ("make", "reason", "status"),
    [
        (_unknown, "invalid_token", 401),
        (_ended, "session_ended", 403),
        (_disabled, "person_disabled", 403),
        (_profile_deleted, "no_profile", 409),
        (_no_api_base, "no_upstream", 409),
        (_no_key, "no_key", 409),
    ],
)
async def test_a_session_that_cannot_be_served_is_refused(vault_door, relay_sessions, make, reason, status):
    session_id = await make(await make_person("refused@example.com"))

    with pytest.raises(identity.Refused) as refused:
        await _served_or_refused(relay_sessions, session_id)

    assert (refused.value.reason, refused.value.status) == (reason, status)


class CountingDoor:
    def __init__(self):
        self.asked: list[UUID] = []
        self.error: Exception | None = None

    async def agent_key(self, profile_id: UUID) -> SecretValue:
        self.asked.append(profile_id)
        if self.error is not None:
            raise self.error
        return SecretValue(f"sk-{len(self.asked)}".encode())


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def door_and_cache():
    door, clock = CountingDoor(), Clock()
    return door, clock, KeyCache(door=lambda: door, ttl=300, clock=clock)


PROFILE = uuid4()
CHANGED = datetime(2026, 12, 1, 10, tzinfo=UTC)


async def test_two_gets_within_the_ttl_ask_the_door_once(door_and_cache):
    door, clock, cache = door_and_cache
    first = await cache.get(PROFILE, CHANGED)
    clock.now += 299
    second = await cache.get(PROFILE, CHANGED)
    assert door.asked == [PROFILE]
    assert first.reveal() == second.reveal() == b"sk-1"


async def test_an_entry_older_than_the_ttl_is_opened_again(door_and_cache):
    door, clock, cache = door_and_cache
    await cache.get(PROFILE, CHANGED)
    clock.now += 301
    assert (await cache.get(PROFILE, CHANGED)).reveal() == b"sk-2"
    assert door.asked == [PROFILE, PROFILE]


async def test_a_changed_key_is_opened_again(door_and_cache):
    door, _, cache = door_and_cache
    await cache.get(PROFILE, CHANGED)
    assert (await cache.get(PROFILE, datetime(2026, 12, 2, 10, tzinfo=UTC))).reveal() == b"sk-2"
    assert door.asked == [PROFILE, PROFILE]


@pytest.mark.parametrize("error", [VaultUnavailable("down"), OpeningNotFound("gone")])
async def test_a_failed_opening_passes_through_and_caches_nothing(door_and_cache, error):
    door, _, cache = door_and_cache
    door.error = error
    with pytest.raises(type(error)):
        await cache.get(PROFILE, CHANGED)
    door.error = None
    assert (await cache.get(PROFILE, CHANGED)).reveal() == b"sk-2"
    assert door.asked == [PROFILE, PROFILE]
