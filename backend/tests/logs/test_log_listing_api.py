"""The routes /api/servers/{server_id}/log-units and /log-files, against a fake logs worker on Valkey."""

import asyncio
import time
from collections.abc import Callable
from contextlib import suppress

import pytest
from auth_helpers import add_grant, events, make_group, make_server, signed_in
from logs_helpers import add_pattern
from valkey.asyncio import Valkey

from app.core.valkey import valkey_client
from app.logs.listing import ListedUnit
from app.logs.protocol import REQUEST, REQUESTS, ListFailed, Listed, ListRequest, encode, listing_channel

ADA = "ada@example.com"
PATTERN = "/var/log/nginx/*.log"
CRON = ListedUnit(unit="cron.service", description="Regular background program processing daemon", state="running")
SSH = ListedUnit(unit="ssh.service", description="OpenBSD Secure Shell server", state="running")

Answer = Callable[[ListRequest], Listed | ListFailed | None]


class FakeLister:
    """Stands in for the logs worker's lister: records each list request and publishes the answer a test gives it
    (None: no answer), first after `decoy` answers, which carry another request id."""

    def __init__(self, client: Valkey, answer: Answer, *, decoy: Answer | None = None):
        self.requests: list[ListRequest] = []
        self._client = client
        self._answer = answer
        self._decoy = decoy
        self._pubsub = client.pubsub()
        self._task: asyncio.Task[None] | None = None

    async def __aenter__(self) -> "FakeLister":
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

    async def _serve(self) -> None:
        while True:
            message = await self._pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
            if message is None:
                continue
            request = REQUEST.validate_json(message["data"])
            if not isinstance(request, ListRequest):
                continue
            self.requests.append(request)
            channel = listing_channel(request.request_id)
            if self._decoy is not None:
                await self._client.publish(channel, encode(self._decoy(request)))
            if (answer := self._answer(request)) is not None:
                await self._client.publish(channel, encode(answer))


def listed(request: ListRequest, **kw) -> Listed:
    return Listed(type="listed", request_id=request.request_id, what=request.what, **kw)


def failed(reason: str) -> Answer:
    return lambda request: ListFailed(type="list_failed", request_id=request.request_id, reason=reason)


@pytest.fixture
async def client():
    client = valkey_client()
    yield client
    await client.aclose()


async def staging_server(os: str = "linux"):
    group = await make_group("staging")
    await add_pattern(group.id, PATTERN)
    return group, await make_server(group.id, "web-01", os=os)


def units_of(server) -> str:
    return f"/api/servers/{server.id}/log-units"


def files_of(server) -> str:
    return f"/api/servers/{server.id}/log-files"


async def test_a_person_without_access_to_the_group_gets_404(api, clock):
    _, web = await staging_server()
    other = await make_group("other")
    async with signed_in(api, clock, ADA) as (ada, browser):
        await add_grant(ada.id, other.id, "operator")
        units = await browser.get(units_of(web))
        files = await browser.get(files_of(web))

    assert (units.status_code, units.json()) == (404, {"detail": "not_found"})
    assert (files.status_code, files.json()) == (404, {"detail": "not_found"})


@pytest.mark.parametrize("role", ["admin", "operator"])
async def test_a_grant_without_view_logs_gets_403_and_it_is_recorded(api, clock, role):
    group, web = await staging_server()
    async with signed_in(api, clock, ADA) as (ada, browser):
        await add_grant(ada.id, group.id, role, view_logs=False)
        response = await browser.get(units_of(web))

    assert (response.status_code, response.json()) == (403, {"detail": "forbidden"})
    assert len(await events("access.denied")) == 1


async def test_a_windows_server_is_409_on_both_routes(api, clock, client):
    group, web = await staging_server(os="windows")
    async with FakeLister(client, lambda request: listed(request)) as lister, signed_in(api, clock, ADA) as (ada, b):
        await add_grant(ada.id, group.id, "operator")
        units = await b.get(units_of(web))
        files = await b.get(files_of(web))

    assert (units.status_code, units.json()) == (409, {"detail": "not_an_ssh_server"})
    assert (files.status_code, files.json()) == (409, {"detail": "not_an_ssh_server"})
    assert lister.requests == []


async def test_the_units_of_the_worker_pass_through(api, clock, client):
    group, web = await staging_server()
    async with (
        FakeLister(client, lambda request: listed(request, units=[CRON, SSH])) as lister,
        signed_in(api, clock, ADA) as (ada, browser),
    ):
        await add_grant(ada.id, group.id, "operator")
        response = await browser.get(units_of(web))

    assert response.status_code == 200, response.text
    assert response.json() == {"status": "ok", "units": [CRON.model_dump(), SSH.model_dump()], "truncated": False}
    [request] = lister.requests
    assert (request.what, request.server_id) == ("units", web.id)
    assert await events("access.denied") == []


async def test_units_outside_the_unit_rule_are_dropped(api, clock, client):
    group, web = await staging_server()
    socket = ListedUnit(unit="x.socket", description="", state="active")
    bad = ListedUnit(unit="-bad.service", description="", state="active")
    async with (
        FakeLister(client, lambda request: listed(request, units=[CRON, socket, bad, SSH], truncated=True)),
        signed_in(api, clock, ADA) as (ada, browser),
    ):
        await add_grant(ada.id, group.id, "operator")
        response = await browser.get(units_of(web))

    assert response.json() == {"status": "ok", "units": [CRON.model_dump(), SSH.model_dump()], "truncated": True}


async def test_files_outside_the_patterns_the_route_read_are_dropped(api, clock, client):
    group, web = await staging_server()
    files = ["/etc/shadow", "/var/log/nginx/a b.log", "/var/log/nginx/a.log"]
    async with (
        FakeLister(client, lambda request: listed(request, files=files)) as lister,
        signed_in(api, clock, ADA) as (ada, browser),
    ):
        await add_grant(ada.id, group.id, "operator")
        response = await browser.get(files_of(web))

    assert response.status_code == 200, response.text
    assert response.json() == {"status": "ok", "files": ["/var/log/nginx/a.log"], "truncated": False}
    [request] = lister.requests
    assert (request.what, request.server_id) == ("files", web.id)


@pytest.mark.parametrize(("reason", "status"), [("unreachable", "unreachable"), ("not_found", "failed"),
                                                 ("weird", "failed")])
async def test_a_failed_listing_answers_200_with_its_reason(api, clock, client, reason, status):
    group, web = await staging_server()
    async with FakeLister(client, failed(reason)), signed_in(api, clock, ADA) as (ada, browser):
        await add_grant(ada.id, group.id, "operator")
        units = await browser.get(units_of(web))
        files = await browser.get(files_of(web))

    assert (units.status_code, units.json()) == (200, {"status": status, "units": [], "truncated": False})
    assert (files.status_code, files.json()) == (200, {"status": status, "files": [], "truncated": False})


async def test_files_of_the_wrong_kind_of_answer_are_failed(api, clock, client):
    group, web = await staging_server()

    def answer(request: ListRequest) -> Listed:
        return Listed(type="listed", request_id=request.request_id, what="units", units=[CRON])

    async with FakeLister(client, answer), signed_in(api, clock, ADA) as (ada, browser):
        await add_grant(ada.id, group.id, "operator")
        response = await browser.get(files_of(web))

    assert response.json() == {"status": "failed", "files": [], "truncated": False}


async def test_without_a_worker_the_answer_is_worker_unavailable_at_once(api, clock):
    group, web = await staging_server()
    async with signed_in(api, clock, ADA) as (ada, browser):
        await add_grant(ada.id, group.id, "operator")
        started = time.monotonic()
        response = await browser.get(units_of(web))
        elapsed = time.monotonic() - started

    assert response.json() == {"status": "worker_unavailable", "units": [], "truncated": False}
    assert elapsed < 3


async def test_a_worker_that_does_not_answer_is_worker_unavailable(api, clock, client, monkeypatch):
    monkeypatch.setattr("app.logs.listing_router.ANSWER_TIMEOUT", 0.5)
    group, web = await staging_server()
    async with FakeLister(client, lambda request: None) as lister, signed_in(api, clock, ADA) as (ada, browser):
        await add_grant(ada.id, group.id, "operator")
        response = await browser.get(files_of(web))

    assert response.json() == {"status": "worker_unavailable", "files": [], "truncated": False}
    assert len(lister.requests) == 1


async def test_an_answer_for_another_request_is_ignored(api, clock, client):
    group, web = await staging_server()
    other = ListedUnit(unit="other.service", description="", state="running")

    def decoy(request: ListRequest) -> Listed:
        return Listed(type="listed", request_id="0" * 32, what="units", units=[other])

    async with (
        FakeLister(client, lambda request: listed(request, units=[CRON]), decoy=decoy),
        signed_in(api, clock, ADA) as (ada, browser),
    ):
        await add_grant(ada.id, group.id, "operator")
        response = await browser.get(units_of(web))

    assert response.json() == {"status": "ok", "units": [CRON.model_dump()], "truncated": False}
