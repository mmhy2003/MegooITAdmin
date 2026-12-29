"""The callers' client of the vault door (MITA-44): each opening comes back wrapped in a SecretValue, and every way the
door can fail is one of four errors. No log record holds a value or a token."""

import json
import logging
import uuid

import httpx
import pyotp
import pytest
from auth_helpers import make_user
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from executor.test_vault_door import (  # noqa: F401 (fixtures)
    _manifest,
    _set_totp,
    no_platform_key,
    stored_key,
    vault_rows,
)
from vault_door_helpers import AGENT_TOKEN, COLLECTOR_TOKEN, GATEWAY_TOKEN, caller_door, refusing_door, vault_app

from app.core.db import SessionLocal
from app.vault import door as vault_door_client
from app.vault import export_key
from app.vault.door import (
    NotResealed,
    OpeningNotFound,
    OpeningUndecryptable,
    VaultDoor,
    VaultUnavailable,
    door,
    mark_resealed,
    reason_of,
    resealed,
    unmark_resealed,
    use_door,
)
from app.vault.value import SecretValue


@pytest.fixture(autouse=True)
def not_resealed():
    unmark_resealed()
    yield
    unmark_resealed()


def _wrapped(value) -> SecretValue:
    assert isinstance(value, SecretValue)
    assert repr(value) == "SecretValue(***)"
    return value


async def test_each_method_returns_the_value_wrapped(vault_door, stored_key, vault_rows, clock):
    private, public_line = stored_key
    totp_user, _ = await make_user(email="totp@example.com", enrolled=False)
    secret = pyotp.random_base32()
    await _set_totp(totp_user.id, "totp_secret", secret)

    key, line = await door().ssh_key()
    assert (_wrapped(key).reveal(), line) == (private, public_line)
    for kind, method in (
        ("desktop-password", door().desktop_password),
        ("channel-secret", door().channel_secret),
        ("recording-key", door().recording_key),
        ("agent-key", door().agent_key),
    ):
        target_id, value = vault_rows[kind]
        assert _wrapped(await method(target_id)).reveal() == value, kind
    assert _wrapped(await door().email_password()).reveal() == vault_rows["email-password"][1]
    assert _wrapped(await door().model_key()).reveal() == vault_rows["model-key"][1]
    assert _wrapped(await door().embedding_key()).reveal() == vault_rows["embedding-key"][1]

    code = pyotp.TOTP(secret).at(clock.now)
    step = int(clock.now.timestamp()) // 30
    assert await door().totp_check(totp_user.id, code, pending=False, last_step=None) == step
    assert await door().totp_check(totp_user.id, code, pending=False, last_step=step) is None


async def test_a_wrong_token_is_vault_unavailable_and_logged(vault_door, executor_sessions, stored_key, caplog):
    wrong = "w" * 40
    with caplog.at_level(logging.DEBUG, logger="app.vault.door"):
        with pytest.raises(VaultUnavailable) as refused:
            await caller_door(vault_app(executor_sessions), wrong).ssh_key()

    [error] = [record for record in caplog.records if record.levelno == logging.ERROR]
    assert error.getMessage() == "the vault door refused this caller's token"
    logged = caplog.text + "".join(str(record.args) for record in caplog.records)
    assert wrong not in logged and wrong not in str(refused.value)
    assert stored_key[0].decode() not in logged


async def test_a_refused_kind_is_vault_unavailable(vault_door, executor_sessions, vault_rows, caplog):
    target_id, _ = vault_rows["desktop-password"]
    collector = caller_door(vault_app(executor_sessions), COLLECTOR_TOKEN)

    with caplog.at_level(logging.DEBUG, logger="app.vault.door"):
        with pytest.raises(VaultUnavailable):
            await collector.desktop_password(target_id)

    assert "desktop-password" in caplog.text
    assert COLLECTOR_TOKEN not in caplog.text


async def test_the_gateway_opens_its_models_keys_and_nothing_else(vault_door, executor_sessions, vault_rows):
    gateway = caller_door(vault_app(executor_sessions), GATEWAY_TOKEN)

    assert _wrapped(await gateway.model_key()).reveal() == vault_rows["model-key"][1]
    assert _wrapped(await gateway.embedding_key()).reveal() == vault_rows["embedding-key"][1]
    with pytest.raises(VaultUnavailable):
        await gateway.email_password()


async def test_the_agent_opens_a_profiles_key_and_nothing_else(vault_door, executor_sessions, vault_rows):
    agent = caller_door(vault_app(executor_sessions), AGENT_TOKEN)
    profile_id, value = vault_rows["agent-key"]

    assert _wrapped(await agent.agent_key(profile_id)).reveal() == value
    with pytest.raises(VaultUnavailable):
        await agent.model_key()
    with pytest.raises(OpeningNotFound):
        await agent.agent_key(uuid.uuid4())


async def test_agent_key_sends_the_profiles_id():
    asked = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={"key": "provider-key"})

    agent = VaultDoor("http://vault-door:8101", "t" * 40, transport=httpx.MockTransport(answer))
    profile_id = uuid.uuid4()

    assert (await agent.agent_key(profile_id)).reveal() == b"provider-key"
    assert asked == [("/internal/openings/agent-key", {"agent_profile_id": str(profile_id)})]


@pytest.mark.parametrize("failure", [httpx.ConnectTimeout, httpx.ConnectError])
async def test_a_timeout_or_refused_connection_is_vault_unavailable(failure):
    def fail(request: httpx.Request) -> httpx.Response:
        raise failure("the vault door is down", request=request)

    unreachable = VaultDoor("http://vault-door:8101", "t" * 40, transport=httpx.MockTransport(fail))

    with pytest.raises(VaultUnavailable):
        await unreachable.ssh_key()


@pytest.mark.parametrize("token", [None, ""])
async def test_no_token_is_vault_unavailable_without_a_request(token):
    asked = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return httpx.Response(200, json={"private_key": "x", "public_key": "y"})

    without = VaultDoor("http://vault-door:8101", token, transport=httpx.MockTransport(answer))

    with pytest.raises(VaultUnavailable):
        await without.ssh_key()
    assert asked == []


@pytest.mark.parametrize(
    ("status", "detail", "error"),
    [
        (404, "not_found", OpeningNotFound),
        (409, "not_resealed", NotResealed),
        (409, "undecryptable", OpeningUndecryptable),
        (409, "something_else", VaultUnavailable),
        (422, "invalid", VaultUnavailable),
        (500, "internal", VaultUnavailable),
        (503, "database_unavailable", VaultUnavailable),
    ],
)
async def test_404_and_409_map_to_their_errors(status, detail, error):
    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"detail": detail})

    answering = VaultDoor("http://vault-door:8101", "t" * 40, transport=httpx.MockTransport(answer))

    with pytest.raises(error):
        await answering.desktop_password(uuid.uuid4())


@pytest.mark.parametrize(
    ("kind", "answer"),
    [
        ("ssh-key", {"private_key": "x"}),
        ("desktop-password", {}),
        ("channel-secret", {"secret": 1}),
        ("recording-key", {"key": "not base64!"}),
        ("totp-check", {}),
        ("totp-check", {"step": "12"}),
        ("model-key", {}),
        ("model-key", {"key": 1}),
        ("embedding-key", {}),
        ("embedding-key", {"key": 1}),
        ("agent-key", {}),
        ("agent-key", {"key": 1}),
    ],
)
async def test_an_answer_that_does_not_fit_is_vault_unavailable(kind, answer):
    def answering(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=answer)

    wrong = VaultDoor("http://vault-door:8101", "t" * 40, transport=httpx.MockTransport(answering))
    calls = {
        "ssh-key": wrong.ssh_key,
        "desktop-password": lambda: wrong.desktop_password(uuid.uuid4()),
        "channel-secret": lambda: wrong.channel_secret(uuid.uuid4()),
        "recording-key": lambda: wrong.recording_key(uuid.uuid4()),
        "totp-check": lambda: wrong.totp_check(uuid.uuid4(), "123456", pending=False, last_step=None),
        "model-key": wrong.model_key,
        "embedding-key": wrong.embedding_key,
        "agent-key": lambda: wrong.agent_key(uuid.uuid4()),
    }

    with pytest.raises(VaultUnavailable):
        await calls[kind]()


@pytest.mark.parametrize(
    ("scope", "body"),
    [
        ("server", lambda scope_id: {"server_id": str(scope_id)}),
        ("group", lambda scope_id: {"server_group_id": str(scope_id)}),
        ("vault", lambda scope_id: {"vault": True}),
    ],
)
async def test_redact_sends_the_scope_and_texts_and_answers_the_redacted_texts(scope, body):
    asked = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={"texts": ["[REDACTED:DB_PASS]", "clear"], "markers": [1, 0]})

    backend = VaultDoor("http://vault-door:8101", "t" * 40, transport=httpx.MockTransport(answer))
    scope_id = uuid.uuid4()
    texts = ["hunter2/hunter2", "clear"]
    calls = {
        "server": lambda: backend.redact(scope_id, texts),
        "group": lambda: backend.redact_group(scope_id, texts),
        "vault": lambda: backend.redact_vault(texts),
    }

    assert await calls[scope]() == (["[REDACTED:DB_PASS]", "clear"], [1, 0])
    assert asked == [("/internal/redactions", {**body(scope_id), "texts": texts})]


# The three redactions, each asked for texts: the server's, the group's and the whole vault's.
REDACTS = {
    "server": lambda client, texts: client.redact(uuid.uuid4(), texts),
    "group": lambda client, texts: client.redact_group(uuid.uuid4(), texts),
    "vault": lambda client, texts: client.redact_vault(texts),
}


@pytest.mark.parametrize("scope", REDACTS)
@pytest.mark.parametrize(
    ("status", "detail", "error"),
    [
        (404, "not_found", OpeningNotFound),
        (409, "undecryptable", OpeningUndecryptable),
        (503, "database_unavailable", VaultUnavailable),
    ],
)
async def test_redact_maps_the_doors_failures(status, detail, error, scope):
    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"detail": detail})

    answering = VaultDoor("http://vault-door:8101", "t" * 40, transport=httpx.MockTransport(answer))

    with pytest.raises(error):
        await REDACTS[scope](answering, ["text"])


@pytest.mark.parametrize("scope", REDACTS)
@pytest.mark.parametrize(
    "answer",
    [
        {},
        {"texts": ["a"], "markers": [0, 0]},
        {"texts": ["a", "b"], "markers": [0]},
        {"texts": "ab", "markers": [0, 0]},
        {"texts": ["a", 1], "markers": [0, 0]},
        {"texts": ["a", "b"], "markers": [0, True]},
        {"texts": ["a", "b"], "markers": [0, "1"]},
    ],
)
async def test_redact_answers_that_do_not_fit_are_vault_unavailable(answer, scope):
    def answering(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=answer)

    wrong = VaultDoor("http://vault-door:8101", "t" * 40, transport=httpx.MockTransport(answering))

    with pytest.raises(VaultUnavailable):
        await REDACTS[scope](wrong, ["a", "b"])


async def test_sign_export_returns_the_key_and_a_signature_that_verifies(vault_door):
    async with SessionLocal() as session:
        active = await export_key.active_public(session)
    raw = _manifest(active.id)

    key_id, signature = await door().sign_export(raw)

    assert key_id == active.id
    Ed25519PublicKey.from_public_bytes(active.public_key).verify(signature, raw)


async def test_sign_export_errors_are_vault_errors():
    def answering(status: int, body: dict) -> VaultDoor:
        def answer(request: httpx.Request) -> httpx.Response:
            return httpx.Response(status, json=body)

        return VaultDoor("http://vault-door:8101", "t" * 40, transport=httpx.MockTransport(answer))

    with pytest.raises(VaultUnavailable):
        await refusing_door().sign_export(b"{}")
    with pytest.raises(VaultUnavailable):
        await answering(200, {"key_id": "x", "signature": "AA=="}).sign_export(b"{}")
    with pytest.raises(VaultUnavailable):
        await answering(200, {"key_id": str(uuid.uuid4()), "signature": "AA=="}).sign_export(b"{}")
    with pytest.raises(VaultUnavailable):
        await answering(200, {"key_id": str(uuid.uuid4()), "signature": "not base64!"}).sign_export(b"{}")
    with pytest.raises(OpeningNotFound):
        await answering(404, {"detail": "not_found"}).sign_export(b"{}")


async def test_the_door_answers_from_the_vault_app(vault_door, no_platform_key):
    """The fixture's door asks the in-process vault app: no platform key there gives not_found."""
    with pytest.raises(OpeningNotFound):
        await door().ssh_key()


def test_door_is_built_once_from_the_settings(monkeypatch):
    monkeypatch.setattr(vault_door_client, "_door", None)
    built = door()

    assert door() is built
    assert built.url == "http://vault-door:8101"
    custom = VaultDoor("http://elsewhere:1", "t" * 40)
    use_door(custom)
    assert door() is custom
    use_door(None)
    assert door() is not custom


def test_reason_of_follows_the_reseal_flag():
    assert reason_of(VaultUnavailable()) == "vault_unavailable"
    assert reason_of(OpeningUndecryptable()) == "undecryptable"
    assert reason_of(OpeningNotFound()) == "not_found"
    assert (resealed(), reason_of(NotResealed())) == (False, "vault_unavailable")

    mark_resealed()

    assert (resealed(), reason_of(NotResealed())) == (True, "undecryptable")
    unmark_resealed()
    assert reason_of(NotResealed()) == "vault_unavailable"
