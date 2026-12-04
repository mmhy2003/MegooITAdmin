"""WS /api/ws/processes with a fake worker: a person watches one server's process table, the socket checks View
processes, asks the worker and sends the whole table, then its changes. Every refusal is told, an access.denied is
recorded once, each server watched gives one opened and closed pair, and hold, idle or a missing worker stop the
table without events."""

import asyncio
import json
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from auth_helpers import add_grant, events, make_group, make_server, set_switch, signed_in
from collector_helpers import eventually
from conftest import owner_session
from logs_helpers import receive, receive_type
from pydantic import BaseModel
from socket_helpers import close_code, connect, serving
from sqlalchemy import text
from valkey.asyncio import Valkey
from websockets.exceptions import InvalidStatus

from app.auth.sessions import COOKIE
from app.core.valkey import valkey_client
from app.logs.protocol import WORKER, Alive
from app.main import create_app
from app.processes.protocol import (
    REQUEST,
    REQUESTS,
    Changes,
    Details,
    DetailsRequest,
    Ended,
    Port,
    Refused,
    Table,
    WatchRequest,
    encode,
    feed_channel,
    viewer_channel,
)

PATH = "/api/ws/processes"
ROUTE = "WS /api/ws/processes"
OWNER = "owner@example.com"
OPERATOR = "otto@example.com"
TIME = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
ROW = {"pid": 1, "start": 5, "name": "init", "user": "root", "cpu": None, "label": None, "protected": "pid_1"}


class FakeWorker:
    """Stands in for the logs worker's process hub on Valkey: answers each watch with a table and each details
    request with details, and publishes what a test tells it to."""

    def __init__(self, client: Valkey, *, run_id: str = "f" * 32, answer: bool = True):
        self.requests: list[WatchRequest | DetailsRequest] = []
        self.refusals: dict[str, str] = {}  # server id -> reason
        self.run_id = run_id
        self._client = client
        self._answer = answer
        self._pubsub = client.pubsub()
        self._task: asyncio.Task[None] | None = None

    async def __aenter__(self) -> "FakeWorker":
        await self._pubsub.subscribe(REQUESTS)
        async with asyncio.timeout(5):
            while (message := await self._pubsub.get_message(timeout=1.0)) is None or message["type"] != "subscribe":
                pass
        self._task = asyncio.create_task(self._serve())
        return self

    async def __aexit__(self, *exc) -> None:
        self._task.cancel()
        with suppress(asyncio.CancelledError):
            await self._task
        await self._pubsub.aclose()

    async def publish(self, server_id, message: BaseModel) -> None:
        await self._client.publish(feed_channel(server_id), encode(message))

    async def alive(self, run_id: str | None = None) -> None:
        await self._client.publish(WORKER, encode(Alive(type="alive", run_id=run_id or self.run_id)))

    async def _serve(self) -> None:
        while True:
            message = await self._pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
            if message is None:
                continue
            request = REQUEST.validate_json(message["data"])
            self.requests.append(request)
            if not self._answer:
                continue
            answer: BaseModel
            if isinstance(request, DetailsRequest):
                answer = Details(type="details", request_id=request.request_id, pid=request.pid, start=request.start,
                                 ports=[Port(address="0.0.0.0", port=22)], files=7, read_at=TIME)
            elif str(request.server_id) in self.refusals:
                answer = Refused(type="refused", request_id=request.request_id,
                                 reason=self.refusals[str(request.server_id)])
            else:
                answer = Table(type="table", request_id=request.request_id, run_id=self.run_id, time=TIME, ctl=2,
                               hidden=False, truncated=False, memory_total=2048, processes=[ROW])
            await self._client.publish(viewer_channel(request.socket_id), encode(answer))


@pytest.fixture
async def socket_base(api):
    async with serving(create_app()) as base:
        yield base


@pytest.fixture
async def client():
    client = valkey_client()
    yield client
    await client.aclose()


@pytest.fixture
async def worker(client):
    async with FakeWorker(client) as worker:
        yield worker


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    """Quick watches and a short wait for the worker. Only the idle test makes a viewer idle quickly."""
    monkeypatch.setattr("app.processes.socket.WATCH_EVERY", 0.05)
    monkeypatch.setattr("app.processes.socket.OPEN_TIMEOUT", 1.0)
    monkeypatch.setattr("app.processes.socket.idle_after", lambda: 60.0)


async def owner_sql(sql: str, **params) -> None:
    async with owner_session() as session:
        await session.execute(text(sql), params)
        await session.commit()


async def staging_server(name: str = "web-1"):
    group = await make_group("staging")
    return group, await make_server(group.id, name)


async def watch(ws, server_id) -> dict:
    """Sends a watch and returns the first answer that is not a change."""
    await ws.send(json.dumps({"type": "watch", "server_id": str(server_id)}))
    async with asyncio.timeout(5):
        while (message := await receive(ws))["type"] == "changes":
            pass
    return message


async def nothing_for(ws, seconds: float) -> None:
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(ws.recv(), seconds)


async def viewers(client, server_id) -> int:
    return (await client.pubsub_numsub(feed_channel(server_id)))[0][1]


async def no_viewers(client, server_id) -> bool:
    return await viewers(client, server_id) == 0


async def closed_events() -> list:
    return await events("processes.view_closed")


async def test_no_cookie_closes_4401(socket_base):
    async with connect(socket_base, PATH) as ws:
        assert await close_code(ws) == 4401


async def test_a_foreign_origin_gets_403(api, clock, socket_base):
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        with pytest.raises(InvalidStatus) as refused:
            async with connect(socket_base, PATH, browser.cookies.get(COOKIE), origin="http://evil.example"):
                pass
    assert refused.value.response.status_code == 403


async def test_watch_sends_the_table_then_its_later_changes(api, clock, socket_base, client, worker):
    _, server = await staging_server()
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert await watch(ws, server.id) == {
                "type": "watching", "server_id": str(server.id), "time": "2026-12-05T10:00:00Z", "ctl": 2,
                "hidden": False, "require_reason": False, "truncated": False, "memory_total": 2048, "processes": [ROW],
            }
            assert await viewers(client, server.id) == 1
            [request] = worker.requests
            assert isinstance(request, WatchRequest) and request.server_id == server.id

            later = TIME + timedelta(seconds=2)
            await worker.publish(server.id, Changes(type="changes", time=TIME, changed=[{"pid": 9}], gone=[],
                                                    truncated=False))
            await worker.publish(server.id, Changes(type="changes", time=later, changed=[{"pid": 1, "start": 5,
                                                    "cpu": 1.5}], gone=[{"pid": 7, "start": 3}], truncated=True))
            assert await receive(ws) == {
                "type": "changes", "time": "2026-12-05T10:00:02Z", "changed": [{"pid": 1, "start": 5, "cpu": 1.5}],
                "gone": [{"pid": 7, "start": 3}], "truncated": True,
            }


async def test_watching_carries_require_reason_when_the_groups_switch_is_on(api, clock, socket_base, worker):
    group, server = await staging_server()
    await owner_sql("UPDATE server_groups SET session_require_reason = true WHERE id = :id", id=group.id)
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert (await watch(ws, server.id))["require_reason"] is True


@pytest.mark.parametrize("who", ["operator", "auditor"])
async def test_without_view_processes_is_forbidden_and_recorded_once(api, clock, socket_base, worker, who):
    group, server = await staging_server()
    async with signed_in(api, clock, OPERATOR, "auditor" if who == "auditor" else None) as (person, browser):
        if who == "operator":
            await add_grant(person.id, group.id, "operator", view_processes=False)
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            for _ in range(2):
                assert await watch(ws, server.id) == {"type": "refused", "reason": "forbidden"}
    [event] = await events("access.denied")
    assert (event.actor_id, event.result) == (str(person.id), "failure")
    assert (event.target_type, event.target_id, event.target_name) == ("server", str(server.id), "web-1")
    assert event.context == {"server_group_id": str(group.id)}
    assert event.result_detail == {"required": "view_processes", "route": ROUTE}
    assert worker.requests == []
    assert await events("processes.view_opened") == []


async def test_a_server_the_person_does_not_see_is_not_found_and_recorded_once(api, clock, socket_base, worker):
    staging, _ = await staging_server()
    production = await make_group("production")
    hidden = await make_server(production.id, "db-1")
    async with signed_in(api, clock, OPERATOR) as (otto, browser):
        await add_grant(otto.id, staging.id, "operator")
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            for server_id in (hidden.id, hidden.id, uuid4()):
                assert await watch(ws, server_id) == {"type": "refused", "reason": "not_found"}
    [event] = await events("access.denied")
    assert event.result_detail == {"required": "group", "route": ROUTE, "server_ids": [str(hidden.id)]}
    assert worker.requests == []


async def test_a_worker_refusal_is_told(api, clock, socket_base, client, worker):
    _, server = await staging_server()
    worker.refusals[str(server.id)] = "host_key_not_pinned"
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert await watch(ws, server.id) == {"type": "refused", "reason": "host_key_not_pinned"}
            await eventually(lambda: no_viewers(client, server.id), timeout=5, every=0.02)


async def test_one_opened_and_closed_pair_with_both_durations(api, clock, socket_base, client, worker):
    group, server = await staging_server()
    async with signed_in(api, clock, OWNER, "owner") as (owner, browser):
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert (await watch(ws, server.id))["type"] == "watching"
            await asyncio.sleep(1.2)
            await ws.send(json.dumps({"type": "hold"}))
            await eventually(lambda: no_viewers(client, server.id), timeout=5, every=0.02)
            await asyncio.sleep(1.2)
        await eventually(closed_events, timeout=5, every=0.02)
    [opened] = await events("processes.view_opened")
    [closed] = await closed_events()
    for event in (opened, closed):
        assert (event.actor_id, event.target_type, event.target_id) == (str(owner.id), "server", str(server.id))
        assert (event.target_name, event.context) == ("web-1", {"server_group_id": str(group.id)})
        assert (event.auth_method, event.mfa, event.result) == ("password", True, "success")
    detail = closed.result_detail
    assert detail["reason"] == "left"
    # Whole seconds: an audit event holds no floats.
    assert detail["duration_seconds"] in (2, 3)
    assert detail["watched_seconds"] in (1, 2)


async def test_hold_then_watch_again_adds_no_events(api, clock, socket_base, client, worker):
    _, server = await staging_server()
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert (await watch(ws, server.id))["type"] == "watching"
            await ws.send(json.dumps({"type": "hold"}))
            await eventually(lambda: no_viewers(client, server.id), timeout=5, every=0.02)
            await nothing_for(ws, 0.2)
            assert (await watch(ws, server.id))["type"] == "watching"
            assert len(worker.requests) == 2
            assert await events("processes.view_closed") == []
        await eventually(closed_events, timeout=5, every=0.02)
    assert len(await events("processes.view_opened")) == 1
    assert len(await closed_events()) == 1


async def test_watching_another_server_closes_the_first_pair_with_left(api, clock, socket_base, client, worker):
    group, first = await staging_server()
    second = await make_server(group.id, "web-2")
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert (await watch(ws, first.id))["server_id"] == str(first.id)
            assert (await watch(ws, second.id))["server_id"] == str(second.id)
            await eventually(lambda: no_viewers(client, first.id), timeout=5, every=0.02)
            [closed] = await closed_events()
            assert (closed.target_id, closed.result_detail["reason"]) == (str(first.id), "left")
    assert {event.target_id for event in await events("processes.view_opened")} == {str(first.id), str(second.id)}


async def test_idle_stops_the_table_without_an_event(api, clock, socket_base, client, worker, monkeypatch):
    monkeypatch.setattr("app.processes.socket.idle_after", lambda: 0.5)
    _, server = await staging_server()
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert (await watch(ws, server.id))["type"] == "watching"
            assert await receive(ws, timeout=3) == {"type": "stopped", "reason": "idle"}
            await eventually(lambda: no_viewers(client, server.id), timeout=5, every=0.02)
            assert await closed_events() == []
            # The socket stays open: watching again resumes.
            assert (await watch(ws, server.id))["type"] == "watching"


async def test_no_worker_stops_with_worker_unavailable(api, clock, socket_base, client):
    _, server = await staging_server()
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert await watch(ws, server.id) == {"type": "stopped", "reason": "worker_unavailable"}
            await eventually(lambda: no_viewers(client, server.id), timeout=5, every=0.02)


async def test_a_worker_that_does_not_answer_stops_with_worker_unavailable(api, clock, socket_base, client):
    _, server = await staging_server()
    async with FakeWorker(client, answer=False) as worker, signed_in(api, clock, OWNER, "owner") as (_, browser):
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert await watch(ws, server.id) == {"type": "stopped", "reason": "worker_unavailable"}
            assert len(worker.requests) == 1


async def test_an_ended_feed_is_told_and_unsubscribed(api, clock, socket_base, client, worker):
    _, server = await staging_server()
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert (await watch(ws, server.id))["type"] == "watching"
            await worker.publish(server.id, Ended(type="ended", reason="unreachable"))
            assert await receive(ws) == {"type": "stopped", "reason": "unreachable"}
            await eventually(lambda: no_viewers(client, server.id), timeout=5, every=0.02)
            assert await closed_events() == []


async def test_another_run_id_stops_with_worker_restarted(api, clock, socket_base, client, worker):
    _, server = await staging_server()
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert (await watch(ws, server.id))["type"] == "watching"
            await worker.alive()  # the run that answered: nothing stops
            await worker.alive("e" * 32)
            assert await receive(ws) == {"type": "stopped", "reason": "worker_restarted"}
            await eventually(lambda: no_viewers(client, server.id), timeout=5, every=0.02)


async def test_no_alive_stops_with_worker_unavailable(api, clock, socket_base, client, worker, monkeypatch):
    monkeypatch.setattr("app.processes.socket.ALIVE_TIMEOUT", 0.5)
    _, server = await staging_server()
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert (await watch(ws, server.id))["type"] == "watching"
            assert await receive(ws, timeout=3) == {"type": "stopped", "reason": "worker_unavailable"}
            await eventually(lambda: no_viewers(client, server.id), timeout=5, every=0.02)


async def test_the_recheck_stops_after_view_processes_is_removed(api, clock, socket_base, client, worker,
                                                                 monkeypatch):
    monkeypatch.setattr("app.processes.socket.RECHECK_EVERY", 0.2)
    group, server = await staging_server()
    async with signed_in(api, clock, OPERATOR) as (otto, browser):
        grant = await add_grant(otto.id, group.id, "operator")
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert (await watch(ws, server.id))["type"] == "watching"
            await set_switch(grant.id, "view_processes", False)
            assert await receive_type(ws, "stopped", timeout=3) == {"type": "stopped", "reason": "forbidden"}
            await eventually(lambda: no_viewers(client, server.id), timeout=5, every=0.02)
            await eventually(closed_events, timeout=5, every=0.02)
            [closed] = await closed_events()
            assert closed.result_detail["reason"] == "forbidden"
    assert len(await closed_events()) == 1


async def test_the_recheck_stops_a_removed_server_with_not_found(api, clock, socket_base, client, worker,
                                                                 monkeypatch):
    monkeypatch.setattr("app.processes.socket.RECHECK_EVERY", 0.2)
    _, server = await staging_server()
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert (await watch(ws, server.id))["type"] == "watching"
            await owner_sql("DELETE FROM servers WHERE id = :id", id=server.id)
            assert await receive_type(ws, "stopped", timeout=3) == {"type": "stopped", "reason": "not_found"}
            await eventually(closed_events, timeout=5, every=0.02)
            [closed] = await closed_events()
            assert closed.result_detail["reason"] == "not_found"


async def test_an_ended_session_closes_4401_with_signed_out(api, clock, socket_base, worker, monkeypatch):
    monkeypatch.setattr("app.processes.socket.RECHECK_EVERY", 0.2)
    _, server = await staging_server()
    async with signed_in(api, clock, OWNER, "owner") as (owner, browser):
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert (await watch(ws, server.id))["type"] == "watching"
            await owner_sql("DELETE FROM auth_sessions WHERE user_id = :user_id", user_id=owner.id)
            assert await close_code(ws) == 4401
        await eventually(closed_events, timeout=5, every=0.02)
    [closed] = await closed_events()
    assert closed.result_detail["reason"] == "signed_out"


async def test_an_invalid_message_gets_an_error_and_the_socket_stays_open(api, clock, socket_base, worker):
    _, server = await staging_server()
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            for text_ in [
                "nope",
                json.dumps({"type": "watch"}),
                json.dumps({"type": "watch", "server_id": "web-1"}),
                json.dumps({"type": "hold", "extra": 1}),
                json.dumps({"type": "details", "pid": 0, "start": 1}),
                json.dumps({"type": "watch", "server_id": str(server.id), "pad": "x" * 1024}),
                json.dumps({"type": "environ", "pid": 1}),
            ]:
                await ws.send(text_)
                assert await receive(ws) == {"type": "error", "detail": "invalid_message"}
            assert (await watch(ws, server.id))["type"] == "watching"


async def test_details_are_forwarded_while_watching(api, clock, socket_base, worker):
    _, server = await staging_server()
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await ws.send(json.dumps({"type": "details", "pid": 1, "start": 5}))
            assert await receive(ws) == {"type": "details_failed", "pid": 1, "start": 5, "reason": "not_watching"}

            assert (await watch(ws, server.id))["type"] == "watching"
            await ws.send(json.dumps({"type": "details", "pid": 1, "start": 5}))
            assert await receive(ws) == {
                "type": "details", "pid": 1, "start": 5, "ports": [{"address": "0.0.0.0", "port": 22}], "files": 7,
                "read_at": "2026-12-05T10:00:00Z",
            }
            [_, request] = worker.requests
            assert isinstance(request, DetailsRequest)
            assert (request.server_id, request.pid, request.start) == (server.id, 1, 5)


async def test_one_details_request_is_in_flight_and_the_latest_follows(api, clock, socket_base, client):
    _, server = await staging_server()
    async with FakeWorker(client) as worker, signed_in(api, clock, OWNER, "owner") as (_, browser):
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert (await watch(ws, server.id))["type"] == "watching"
            worker._answer = False
            for pid in (10, 11, 12):
                await ws.send(json.dumps({"type": "details", "pid": pid, "start": 1}))
            await eventually(lambda: len(worker.requests) == 2, timeout=5, every=0.02)
            await nothing_for(ws, 0.3)
            assert [r.pid for r in worker.requests[1:]] == [10]

            first = worker.requests[1]
            answer = Details(type="details", request_id=first.request_id, pid=10, start=1, ports=None, files=None,
                             read_at=TIME)
            await client.publish(viewer_channel(first.socket_id), encode(answer))
            assert (await receive(ws))["pid"] == 10
            await eventually(lambda: len(worker.requests) == 3, timeout=5, every=0.02)
            assert worker.requests[2].pid == 12
