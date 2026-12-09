"""python -m app.gateway.decision_check: the gateway asks its decision model once about the sample command and prints
one line, never the key. Status 0 only when the model answered."""

import pytest
from conftest import owner_session
from decision_stub import DecisionStub
from sqlalchemy import text

from app.gateway.decision import DecisionModels
from app.gateway.decision_check import check
from app.vault.value import SecretValue

CANARY = b"model-key-canary-" + b"c" * 20


class CanaryDoor:
    """A stand-in for door() whose model key is a canary."""

    async def model_key(self) -> SecretValue:
        return SecretValue(CANARY)


@pytest.fixture
async def stub():
    async with DecisionStub() as stub:
        yield stub


async def set_model(enabled: bool, model: str | None, api_base: str | None = None) -> None:
    async with owner_session() as session:
        await session.execute(
            text(
                "UPDATE decision_model SET enabled = :enabled, model = :model, api_base = :api_base,"
                " updated_at = now()"
            ),
            {"enabled": enabled, "model": model, "api_base": api_base},
        )
        await session.commit()


def models(gateway_sessions) -> DecisionModels:
    return DecisionModels(gateway_sessions, vault=CanaryDoor)


async def test_off_exits_1(clean_decision_model, gateway_sessions):
    status, line = await check(models(gateway_sessions))
    assert status == 1
    assert line.startswith("off:")


async def test_an_answer_exits_0_with_the_model_and_the_probabilities(clean_decision_model, gateway_sessions, stub):
    await set_model(True, "typesafe/jev-1.13", stub.url)
    status, line = await check(models(gateway_sessions))
    assert status == 0
    assert line.startswith("ok ")
    assert "model=typesafe/jev-1.13-stub" in line
    for name in ("server_read=", "change=", "destructive=", "steering="):
        assert name in line
    assert len(stub.requests) == 1
    assert CANARY.decode() not in line


async def test_a_refused_key_exits_1_silent(clean_decision_model, gateway_sessions, stub):
    stub.status = 401
    await set_model(True, "typesafe/jev-1.13", stub.url)
    status, line = await check(models(gateway_sessions))
    assert status == 1
    assert line.startswith("silent key_refused ")
    assert line.endswith(" ms")
    assert CANARY.decode() not in line
