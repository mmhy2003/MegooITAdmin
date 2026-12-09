import pytest
from auth_helpers import add_grant, events, make_group, signed_in
from decision_stub import DecisionStub
from sqlalchemy import select
from vault_door_helpers import forget_master_key, open_column, refusing_door

from app.decision.models import DecisionModelSettings
from app.gateway.classifier import Silent
from app.vault.crypto import is_sealed_blob
from app.vault.door import use_door
from app.vault.sealing import DECISION_MODEL_ROW
from conftest import owner_session

pytestmark = pytest.mark.usefixtures("clean_decision_model")

URL = "/api/decision-model"
KEY = "sk-or-decision-key-0123456789"
SETTINGS = {"enabled": True, "model": "openrouter/typesafe/jev-1.13", "api_base": None, "api_key": KEY}


async def saved() -> DecisionModelSettings:
    async with owner_session() as session:
        return await session.scalar(select(DecisionModelSettings).where(DecisionModelSettings.id == 1))


async def saved_key() -> str | None:
    row = await saved()
    return None if row.api_key is None else open_column("model-key", DECISION_MODEL_ROW, row.api_key).decode()


async def test_get_before_setup_shows_no_model_and_no_key(api, clock):
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        response = await client.get(URL)

    assert response.status_code == 200, response.text
    body = response.json()
    assert {key: body[key] for key in ("enabled", "model", "api_base", "key_set", "key_changed_at")} == {
        "enabled": False,
        "model": None,
        "api_base": None,
        "key_set": False,
        "key_changed_at": None,
    }
    assert body["updated_at"] is not None


async def test_put_keeps_replaces_or_removes_the_key(api, clock):
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        first = await client.put(URL, json=SETTINGS)
        first_changed_at = (await saved()).key_changed_at
        omitted = {key: value for key, value in SETTINGS.items() if key != "api_key"}
        kept = await client.put(URL, json=omitted | {"enabled": False})
        kept_key, kept_changed_at = await saved_key(), (await saved()).key_changed_at
        replaced = await client.put(URL, json=SETTINGS | {"api_key": "sk-new-one"})
        replaced_key = await saved_key()
        got = await client.get(URL)
        removed = await client.put(URL, json=SETTINGS | {"api_key": ""})

    assert first.status_code == 200, first.text
    assert first.json()["key_set"] is True and first_changed_at is not None
    assert (kept.json()["key_set"], kept.json()["enabled"], kept_key) == (True, False, KEY)
    assert kept_changed_at == first_changed_at
    assert replaced_key == "sk-new-one"
    assert got.json() == replaced.json()
    assert (removed.json()["key_set"], removed.json()["key_changed_at"]) == (False, None)
    row = await saved()
    assert (row.api_key, row.key_changed_at) == (None, None)
    for response in (first, kept, replaced, got, removed):
        assert KEY not in response.text and "sk-new-one" not in response.text


async def test_the_key_is_saved_as_a_sealed_blob(api, clock):
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        response = await client.put(URL, json=SETTINGS)

    assert response.status_code == 200, response.text
    row = await saved()
    assert is_sealed_blob(row.api_key) and KEY.encode() not in row.api_key
    assert open_column("model-key", DECISION_MODEL_ROW, row.api_key) == KEY.encode()
    assert (row.enabled, row.model, row.api_base) == (True, "openrouter/typesafe/jev-1.13", None)


async def test_put_is_audited_with_the_change_and_what_happened_to_the_key(api, clock):
    async with signed_in(api, clock, "owner@example.com", "owner") as (owner, client):
        await client.put(URL, json=SETTINGS)
        based = SETTINGS | {"api_base": "https://models.example.com/v1"}
        await client.put(URL, json=based | {"api_key": None})
        await client.put(URL, json=based | {"api_key": "sk-new-one", "enabled": False})
        await client.put(URL, json=based | {"api_key": ""})

    first, second, third, fourth = await events("decision_model.changed")
    assert (first.actor_id, first.result, first.target_type, first.target_id, first.target_name) == (
        str(owner.id),
        "success",
        "decision_model",
        "1",
        "Decision model",
    )
    assert first.change == {
        "enabled": {"before": False, "after": True},
        "model": {"before": None, "after": "openrouter/typesafe/jev-1.13"},
    }
    assert second.change == {"api_base": {"before": None, "after": "https://models.example.com/v1"}}
    assert third.change == {"enabled": {"before": True, "after": False}}
    assert fourth.change == {"enabled": {"before": False, "after": True}}
    assert [e.result_detail for e in (first, second, third, fourth)] == [
        {"key": "replaced"},
        {"key": "kept"},
        {"key": "replaced"},
        {"key": "removed"},
    ]
    for event in (first, second, third, fourth):
        assert KEY not in str(event.change) + str(event.result_detail)
        assert "sk-new-one" not in str(event.change) + str(event.result_detail)


async def test_put_checks_the_model_and_the_api_base(api, clock):
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        ftp = await client.put(URL, json=SETTINGS | {"api_base": "ftp://x"})
        no_host = await client.put(URL, json=SETTINGS | {"api_base": "http://"})
        blank_model = await client.put(URL, json=SETTINGS | {"model": "  "})
        long_model = await client.put(URL, json=SETTINGS | {"model": "m" * 201})
        long_key = await client.put(URL, json=SETTINGS | {"api_key": "k" * 4097})
        blank_base = await client.put(URL, json=SETTINGS | {"model": " jev ", "api_base": "  "})
        http_base = await client.put(URL, json=SETTINGS | {"api_base": "http://jev.lan:8090"})

    assert [r.status_code for r in (ftp, no_host, blank_model, long_model, long_key)] == [422] * 5
    assert blank_base.status_code == 200, blank_base.text
    assert (blank_base.json()["model"], blank_base.json()["api_base"]) == ("jev", None)
    assert http_base.json()["api_base"] == "http://jev.lan:8090"
    assert len(await events("decision_model.changed")) == 2


async def test_a_key_without_a_master_key_is_503_vault_not_ready(api, clock):
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        await forget_master_key()
        response = await client.put(URL, json=SETTINGS)

    assert (response.status_code, response.json()) == (503, {"detail": "vault_not_ready"})
    assert (await saved()).model is None
    assert await events("decision_model.changed") == []


async def test_testing_before_setup_is_409_decision_model_not_set_up(api, clock):
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        response = await client.post(f"{URL}/test")

    assert (response.status_code, response.json()) == (409, {"detail": "decision_model_not_set_up"})
    assert await events("decision_model.tested") == []


async def test_the_test_asks_the_model_about_df_h_with_the_saved_key_while_it_is_off(api, clock):
    async with DecisionStub() as stub:
        settings = SETTINGS | {"enabled": False, "model": "typesafe/jev-1.13", "api_base": stub.url}
        async with signed_in(api, clock, "owner@example.com", "owner") as (owner, client):
            await client.put(URL, json=settings)
            response = await client.post(f"{URL}/test")

    assert response.status_code == 200, response.text
    body = response.json()
    assert isinstance(body["ms"], int) and body["ms"] >= 0
    assert body == {
        "ok": True,
        "ms": body["ms"],
        "model": "typesafe/jev-1.13-stub",
        "probabilities": {"server_read": 0.99, "change": 0.009, "destructive": 0.001},
        "steering": 0.01,
        "reason": None,
    }
    assert [(r["body"]["state"], r["authorization"]) for r in stub.requests] == [("df -h", f"Bearer {KEY}")]
    (tested,) = await events("decision_model.tested")
    assert (tested.actor_id, tested.result, tested.target_type) == (str(owner.id), "success", "decision_model")
    assert tested.result_detail == {"ok": True, "reason": None, "ms": body["ms"]}


async def test_a_refused_key_is_a_failed_test(api, clock):
    async with DecisionStub() as stub:
        stub.status = 401
        settings = SETTINGS | {"model": "typesafe/jev-1.13", "api_base": stub.url}
        async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
            await client.put(URL, json=settings)
            response = await client.post(f"{URL}/test")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body == {
        "ok": False,
        "ms": body["ms"],
        "model": None,
        "probabilities": None,
        "steering": None,
        "reason": "key_refused",
    }
    (tested,) = await events("decision_model.tested")
    assert tested.result == "failure"
    assert tested.result_detail == {"ok": False, "reason": "key_refused", "ms": body["ms"]}


async def test_a_vault_door_that_is_down_is_vault_unavailable(api, clock, monkeypatch):
    asked = []

    async def ask(*args):
        asked.append(args)

    monkeypatch.setattr("app.decision.service.client.ask", ask)
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        await client.put(URL, json=SETTINGS)
        use_door(refusing_door())
        response = await client.post(f"{URL}/test")

    assert response.status_code == 200, response.text
    assert (response.json()["ok"], response.json()["reason"]) == (False, "vault_unavailable")
    assert asked == []
    (tested,) = await events("decision_model.tested")
    assert tested.result == "failure"


async def test_without_a_saved_key_the_model_is_asked_with_none(api, clock, monkeypatch):
    asked = []

    async def ask(*args):
        asked.append(args)
        raise Silent("unreachable")

    monkeypatch.setattr("app.decision.service.client.ask", ask)
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        await client.put(URL, json=SETTINGS | {"api_key": None, "api_base": "https://jev.example.com"})
        response = await client.post(f"{URL}/test")

    assert response.json()["reason"] == "unreachable"
    assert asked == [("openrouter/typesafe/jev-1.13", "https://jev.example.com", None, "df -h", 10.0)]


async def test_others_get_403(api, clock):
    group = await make_group("staging")
    async with (
        signed_in(api, clock, "ada@example.com") as (ada, admin_client),
        signed_in(api, clock, "otto@example.com") as (otto, operator_client),
    ):
        await add_grant(ada.id, group.id, "admin")
        await add_grant(otto.id, group.id, "operator")
        answers = []
        for client in (admin_client, operator_client):
            answers += [
                await client.get(URL),
                await client.put(URL, json=SETTINGS),
                await client.post(f"{URL}/test"),
            ]

    assert [(r.status_code, r.json()) for r in answers] == [(403, {"detail": "forbidden"})] * 6
    assert (await saved()).model is None
    assert [e for action in ("changed", "tested") for e in await events(f"decision_model.{action}")] == []
