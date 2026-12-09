"""The gateway's decision model, built from the Owner's settings: none while it is off or not set up, a LiteLLM model
with its key otherwise. The key is opened again only when the row changed; a vault door that does not answer makes the
model silent, and the next call asks the door again."""

from conftest import owner_session
from gateway_helpers import gateway_settings
from sqlalchemy import text

from app.audit import RiskClass
from app.gateway.classifier import classify
from app.gateway.decision import DecisionModels, LiteLlmModel, SilentModel
from app.gateway.main import create_app
from app.vault.door import OpeningNotFound, VaultUnavailable
from app.vault.value import SecretValue

UNKNOWN = "frobnicate --all"
KEY = b"model-key-" + b"k" * 20


class ModelKeyDoor:
    """A stand-in for door() that answers model_key() and counts the asks. It raises `raises` when one is given."""

    def __init__(self, raises: Exception | None = None) -> None:
        self.asks = 0
        self.raises = raises

    async def model_key(self) -> SecretValue:
        self.asks += 1
        if self.raises is not None:
            raise self.raises
        return SecretValue(KEY)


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


def models(gateway_sessions, door: ModelKeyDoor) -> DecisionModels:
    return DecisionModels(gateway_sessions, vault=lambda: door)


async def test_off_gives_no_model(clean_decision_model, gateway_sessions):
    await set_model(False, "typesafe/jev-1.13")
    door = ModelKeyDoor()
    assert await models(gateway_sessions, door).model_now() is None
    assert door.asks == 0


async def test_not_set_up_gives_no_model(clean_decision_model, gateway_sessions):
    assert await models(gateway_sessions, ModelKeyDoor()).model_now() is None


async def test_on_gives_a_litellm_model_with_the_key_name_and_base(clean_decision_model, gateway_sessions):
    await set_model(True, "typesafe/jev-1.13", "http://decision-stub:8090")
    model = await models(gateway_sessions, ModelKeyDoor()).model_now(timeout=0.7)
    assert isinstance(model, LiteLlmModel)
    assert (model.name, model.api_base, model.timeout) == ("typesafe/jev-1.13", "http://decision-stub:8090", 0.7)
    assert model.key is not None and model.key.reveal() == KEY


async def test_the_key_is_opened_again_only_when_the_row_changed(clean_decision_model, gateway_sessions):
    await set_model(True, "typesafe/jev-1.13")
    door = ModelKeyDoor()
    gateway = models(gateway_sessions, door)
    first = await gateway.model_now()
    second = await gateway.model_now()
    assert door.asks == 1
    assert second.key.reveal() == first.key.reveal() == KEY

    async with owner_session() as session:
        await session.execute(text("UPDATE decision_model SET updated_at = now()"))
        await session.commit()
    await gateway.model_now()
    assert door.asks == 2


async def test_no_key_saved_gives_a_model_without_a_key(clean_decision_model, gateway_sessions):
    await set_model(True, "hosted_vllm/jev-1.13", "http://jev.internal:8000")
    model = await models(gateway_sessions, ModelKeyDoor(OpeningNotFound("model-key: not found"))).model_now()
    assert isinstance(model, LiteLlmModel)
    assert model.key is None


async def test_a_vault_door_that_does_not_answer_makes_the_model_silent(
    clean_decision_model, gateway_sessions, caplog
):
    await set_model(True, "typesafe/jev-1.13")
    door = ModelKeyDoor(VaultUnavailable("the vault door did not answer for model-key"))
    gateway = models(gateway_sessions, door)

    model = await gateway.model_now()

    assert isinstance(model, SilentModel)
    assert "decision model silent reason=vault_unavailable" in caplog.text
    classification = await classify(UNKNOWN, [], model)
    assert classification.risk_class == RiskClass.CHANGE
    assert (classification.silent, classification.model_asked) == ("vault_unavailable", True)

    door.raises = None
    assert isinstance(await gateway.model_now(), LiteLlmModel)
    assert door.asks == 2


def test_the_gateway_app_holds_its_decision_models():
    assert isinstance(create_app(gateway_settings()).state.decision_models, DecisionModels)
