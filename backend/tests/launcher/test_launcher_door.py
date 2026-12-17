"""The launcher's door against a fake runtime: the token is checked before the socket opens, the first message is
checked before anything starts, a sandbox's stdout and stderr come back as frames and events, and a sandbox is removed
however its connection ends: by an exit, a drop or the launcher's own shutdown."""

import asyncio
import json
import uuid

import httpx
import pytest
from gateway_helpers import running
from launcher_helpers import TOKEN, FakeRuntime, launcher_settings
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from app.launcher import door
from app.launcher.door import create_app
from app.launcher.runtime import AlreadyRunning, DockerUnavailable, RuntimeFailed
from app.relay import tokens

PROJECT = "megooitadmin"
NETWORK = "megooitadmin_sandbox"
RELAY_KEY = "relay-test-key-" + "k" * 32


def _settings(**change):
    return launcher_settings().model_copy(update=change)


def _app(runtime: FakeRuntime, **change):
    return create_app(_settings(**change), runtime, PROJECT, NETWORK)


def _connect(url: str, token: str | None = TOKEN):
    headers = {"Authorization": f"Bearer {token}"} if token else None
    return connect(url.replace("http://", "ws://", 1) + "/sandbox", additional_headers=headers)


def _first(session_id: uuid.UUID, /, **change) -> str:
    message = {
        "agent": "probe",
        "session_id": str(session_id),
        "relay_token": tokens.make(RELAY_KEY, session_id),
        "model": "megoo-model",
    }
    message.update(change)
    return json.dumps(message)


async def _event(ws: ClientConnection) -> dict:
    message = await asyncio.wait_for(ws.recv(), 5)
    assert isinstance(message, str), message
    return json.loads(message)


async def _close_code(ws: ClientConnection) -> int:
    try:
        async with asyncio.timeout(5):
            while True:
                await ws.recv()
    except ConnectionClosed as e:
        assert e.rcvd is not None
        return e.rcvd.code


async def _refusal(runtime: FakeRuntime, first: str | None, **kw) -> str:
    async with running(_app(runtime, **kw)) as url, _connect(url) as ws:
        if first is not None:
            await ws.send(first)
        event = await _event(ws)
        assert event["type"] == "refused"
        assert await _close_code(ws) == 1000
    return event["reason"]


async def test_health_answers_ok():
    async with running(_app(FakeRuntime())) as url, httpx.AsyncClient() as client:
        answer = await client.get(f"{url}/health")
    assert answer.status_code == 200
    assert answer.json() == {"status": "ok"}


@pytest.mark.parametrize("token", [None, "wrong-token-" + "y" * 30])
async def test_a_missing_or_wrong_token_is_refused_before_the_socket_opens(token):
    async with running(_app(FakeRuntime())) as url:
        with pytest.raises(InvalidStatus) as refused:
            async with _connect(url, token):
                pass
    assert refused.value.response.status_code == 401
    assert json.loads(refused.value.response.body) == {"error": "invalid_token"}


async def test_without_a_token_set_the_door_is_shut():
    async with running(_app(FakeRuntime(), launcher_token=None)) as url:
        with pytest.raises(InvalidStatus) as refused:
            async with _connect(url):
                pass
    assert refused.value.response.status_code == 503
    assert json.loads(refused.value.response.body) == {"error": "no_caller_configured"}


def test_a_short_token_is_refused_at_start():
    with pytest.raises(RuntimeError, match="LAUNCHER_TOKEN must be at least 32 characters, or unset"):
        _app(FakeRuntime(), launcher_token="short")
    with pytest.raises(RuntimeError, match="LAUNCHER_TOKEN must be at least 32 characters"):
        door.check_token_setting(_settings(launcher_token="x" * 31))
    door.check_token_setting(_settings(launcher_token=None))


async def test_a_sandbox_starts_echoes_reports_stderr_and_exits():
    runtime = FakeRuntime()
    session_id = uuid.uuid4()
    async with running(_app(runtime)) as url, _connect(url) as ws:
        await ws.send(_first(session_id))
        assert await _event(ws) == {"type": "started"}
        assert await _event(ws) == {"type": "stderr", "text": "warn\n"}
        await ws.send(b"hello\n")
        assert await asyncio.wait_for(ws.recv(), 5) == b"hello\n"
        await ws.send(b"exit\n")
        assert await _event(ws) == {"type": "exited", "code": 0}
        assert await _close_code(ws) == 1000
    name = f"{PROJECT}-sandbox-{session_id}"
    assert [started[0] for started in runtime.started] == [name]
    config = runtime.started[0][1]
    assert config["Image"] == "megooitadmin-probe-agent:dev"
    assert config["HostConfig"]["NetworkMode"] == NETWORK
    assert f"MEGOO_RELAY_TOKEN={tokens.make(RELAY_KEY, session_id)}" in config["Env"]
    assert config["Env"][3] == "MEGOO_MODEL=megoo-model"
    assert runtime.removed == [name]


@pytest.mark.parametrize(
    "first",
    [
        pytest.param(lambda sid: _first(sid, extra="x"), id="extra key"),
        pytest.param(lambda sid: json.dumps({"agent": "probe", "session_id": str(sid)}), id="missing key"),
        pytest.param(lambda sid: _first(sid, session_id="not-a-uuid"), id="non-UUID session"),
        pytest.param(
            lambda sid: _first(sid, relay_token=tokens.make(RELAY_KEY, uuid.uuid4())), id="another session's token"
        ),
        pytest.param(lambda sid: _first(sid, agent=7), id="agent not a string"),
        pytest.param(
            lambda sid: json.dumps({key: value for key, value in json.loads(_first(sid)).items() if key != "model"}),
            id="missing model",
        ),
        pytest.param(lambda sid: _first(sid, model="m" * 201), id="model of 201 characters"),
        pytest.param(lambda sid: _first(sid, model="a\nb"), id="model with a new line"),
        pytest.param(lambda sid: _first(sid, model="-x"), id="model starting with a dash"),
        pytest.param(lambda sid: _first(sid, model="a b"), id="model with a space"),
        pytest.param(lambda sid: _first(sid, model=7), id="model not a string"),
        pytest.param(lambda sid: "not json", id="not json"),
    ],
)
async def test_a_bad_first_message_is_refused(first):
    runtime = FakeRuntime()
    assert await _refusal(runtime, first(uuid.uuid4())) == "bad_request"
    assert runtime.started == []
    assert runtime.removed == []


async def test_a_binary_first_message_is_refused():
    runtime = FakeRuntime()
    async with running(_app(runtime)) as url, _connect(url) as ws:
        await ws.send(_first(uuid.uuid4()).encode())
        assert await _event(ws) == {"type": "refused", "reason": "bad_request"}
        assert await _close_code(ws) == 1000
    assert runtime.started == []


async def test_no_first_message_in_time_is_refused(monkeypatch):
    monkeypatch.setattr(door, "FIRST_MESSAGE_SECONDS", 0.2)
    runtime = FakeRuntime()
    assert await _refusal(runtime, None) == "bad_request"
    assert runtime.started == []


async def test_an_agent_not_on_the_list_is_refused():
    runtime = FakeRuntime()
    assert await _refusal(runtime, _first(uuid.uuid4(), agent="claude")) == "unknown_agent"
    assert runtime.started == []


async def test_at_the_limit_no_sandbox_starts():
    runtime = FakeRuntime()
    runtime.running = 3
    assert await _refusal(runtime, _first(uuid.uuid4()), launcher_max_sandboxes=3) == "too_many_sandboxes"
    assert runtime.started == []


class CountingRuntime(FakeRuntime):
    """Counts what it started and has not removed, and lets other connections run while it looks for the image."""

    async def count(self, project: str) -> int:
        return len(self.started) - len(self.removed)

    async def image_present(self, image: str) -> bool:
        await asyncio.sleep(0.05)
        return await super().image_present(image)


async def test_first_messages_arriving_together_never_overshoot_the_limit():
    runtime = CountingRuntime()
    async with running(_app(runtime, launcher_max_sandboxes=2)) as url:
        async with _connect(url) as a, _connect(url) as b, _connect(url) as c:
            await asyncio.gather(*(ws.send(_first(uuid.uuid4())) for ws in (a, b, c)))
            events = await asyncio.gather(*(_event(ws) for ws in (a, b, c)))
    assert sorted(event.get("reason", event["type"]) for event in events) == [
        "started", "started", "too_many_sandboxes"
    ]
    assert len(runtime.started) == 2


async def test_an_absent_image_is_refused():
    runtime = FakeRuntime()
    runtime.images = set()
    assert await _refusal(runtime, _first(uuid.uuid4())) == "image_missing"
    assert runtime.started == []


async def test_a_running_sandbox_of_the_session_is_refused_and_left_alone():
    runtime = FakeRuntime()
    runtime.fail_with = AlreadyRunning("conflict")
    assert await _refusal(runtime, _first(uuid.uuid4())) == "already_running"
    assert runtime.started == []
    assert runtime.removed == []


@pytest.mark.parametrize(
    ("error", "reason"),
    [(DockerUnavailable("no socket"), "docker_unavailable"), (RuntimeFailed("Docker answered 500"), "start_failed")],
)
async def test_a_docker_failure_is_refused_and_what_it_may_have_created_is_removed(error, reason):
    # A start can fail after the create succeeded, and an unstarted container is never removed by Docker itself.
    runtime = FakeRuntime()
    runtime.fail_with = error
    session_id = uuid.uuid4()
    assert await _refusal(runtime, _first(session_id)) == reason
    assert runtime.started == []
    assert runtime.removed == [f"{PROJECT}-sandbox-{session_id}"]


async def test_a_text_frame_after_the_start_ends_the_sandbox():
    runtime = FakeRuntime()
    session_id = uuid.uuid4()
    async with running(_app(runtime)) as url, _connect(url) as ws:
        await ws.send(_first(session_id))
        assert await _event(ws) == {"type": "started"}
        await ws.send("hello")
        events = []
        while (event := await _event(ws))["type"] != "refused":
            events.append(event)
        assert event == {"type": "refused", "reason": "bad_request"}
        assert await _close_code(ws) == 1000
    assert runtime.removed == [f"{PROJECT}-sandbox-{session_id}"]


async def _removed(runtime: FakeRuntime, name: str, within: float) -> bool:
    async with asyncio.timeout(within):
        while name not in runtime.removed:
            await asyncio.sleep(0.01)
    return True


async def test_a_dropped_connection_removes_the_sandbox():
    runtime = FakeRuntime()
    session_id = uuid.uuid4()
    name = f"{PROJECT}-sandbox-{session_id}"
    async with running(_app(runtime)) as url:
        async with _connect(url) as ws:
            await ws.send(_first(session_id))
            assert await _event(ws) == {"type": "started"}
            ws.transport.abort()
        assert await _removed(runtime, name, 2)
    assert runtime.removed == [name]


async def test_stderr_is_cut_into_small_events_and_then_cut_off():
    runtime = FakeRuntime()
    async with running(_app(runtime)) as url, _connect(url) as ws:
        await ws.send(_first(uuid.uuid4()))
        assert await _event(ws) == {"type": "started"}
        runtime.sandboxes[0].output.put_nowait((2, b"e" * 100 * 1024))
        runtime.sandboxes[0].output.put_nowait((2, b"more\n"))
        await ws.send(b"exit\n")
        events = []
        while (event := await _event(ws))["type"] != "exited":
            events.append(event)
    stderr = [e["text"].encode() for e in events if e["type"] == "stderr"]
    assert all(len(text) <= 4096 for text in stderr)
    assert sum(len(text) for text in stderr) <= 64 * 1024
    assert sum(len(text) for text in stderr) > 60 * 1024
    assert events[-1] == {"type": "stderr_cut"}
    assert [e["type"] for e in events].count("stderr_cut") == 1


async def test_a_character_split_between_two_reads_arrives_whole():
    runtime = FakeRuntime()
    async with running(_app(runtime)) as url, _connect(url) as ws:
        await ws.send(_first(uuid.uuid4()))
        assert await _event(ws) == {"type": "started"}
        assert await _event(ws) == {"type": "stderr", "text": "warn\n"}
        encoded = "é\n".encode()
        runtime.sandboxes[0].output.put_nowait((2, encoded[:1]))
        runtime.sandboxes[0].output.put_nowait((2, encoded[1:]))
        await ws.send(b"exit\n")
        events = []
        while (event := await _event(ws))["type"] != "exited":
            events.append(event)
    assert "".join(e["text"] for e in events if e["type"] == "stderr") == "é\n"


async def test_leaving_the_server_while_connected_removes_the_sandbox():
    runtime = FakeRuntime()
    session_id = uuid.uuid4()
    app = _app(runtime)
    async with running(app) as url:
        ws = await _connect(url)
        await ws.send(_first(session_id))
        assert await _event(ws) == {"type": "started"}
        assert len(app.state.live) == 1
    assert runtime.removed == [f"{PROJECT}-sandbox-{session_id}"]
    assert app.state.live == set()
    await ws.close()


class SlowRemoval(FakeRuntime):
    """Records a name only once its removal has taken a while, so a cancel can land in the middle of it."""

    def __init__(self) -> None:
        super().__init__()
        self.removing = asyncio.Event()

    async def remove(self, name: str) -> None:
        self.removing.set()
        await asyncio.sleep(0.3)
        await super().remove(name)


async def test_a_shutdown_during_a_removal_waits_for_it():
    runtime = SlowRemoval()
    session_id = uuid.uuid4()
    app = _app(runtime)
    async with running(app) as url:
        async with _connect(url) as ws:
            await ws.send(_first(session_id))
            assert await _event(ws) == {"type": "started"}
            ws.transport.abort()
        await asyncio.wait_for(runtime.removing.wait(), 2)
        assert len(app.state.live) == 1
        for connection in app.state.live:
            connection.cancel()
    assert runtime.removed == [f"{PROJECT}-sandbox-{session_id}"]
