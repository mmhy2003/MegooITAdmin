"""The routes /api/servers/{server_id}/units, /containers/live and /units/{unit}/log-lines, against the real process
hub and the fake server: who may read them, what they answer, and the one event a unit's log lines record."""

import json

import pytest
from auth_helpers import add_grant, events, make_group, make_server, signed_in
from collector_helpers import pinned_server
from processes_helpers import ADA
from sqlalchemy import update
from test_process_hub import hub_running

from app.core.db import SessionLocal
from app.core.valkey import valkey_client
from app.inventory.models import ServerGroup

UNITS = ["cron.service", "nginx.service", "rsync.service", "ssh.service", "systemd-tmpfiles-clean.service"]
CONTAINERS = ["shop-web-1", "shop-db-1", "monitoring-grafana-1", "hello-adhoc"]
ENTRIES = [
    {"__REALTIME_TIMESTAMP": "1764237600000000", "PRIORITY": "6", "MESSAGE": "started"},
    {"__REALTIME_TIMESTAMP": "1764237601000000", "PRIORITY": "3", "MESSAGE": "broke"},
]


@pytest.fixture
async def client():
    client = valkey_client()
    yield client
    await client.aclose()


def units_of(server) -> str:
    return f"/api/servers/{server.id}/units"


def containers_of(server) -> str:
    return f"/api/servers/{server.id}/containers/live"


def lines_of(server, unit: str = "cron.service") -> str:
    return f"/api/servers/{server.id}/units/{unit}/log-lines"


async def require_reason(group_id) -> None:
    async with SessionLocal() as session:
        await session.execute(update(ServerGroup).where(ServerGroup.id == group_id).values(session_require_reason=True))
        await session.commit()


async def test_an_admin_gets_the_server_s_units(api, clock, client, logs_sessions, fake_server):
    server = await pinned_server(fake_server, "plist-units")
    async with hub_running(logs_sessions, client), signed_in(api, clock, ADA) as (ada, browser):
        await add_grant(ada.id, server.server_group_id, "admin")
        response = await browser.get(units_of(server))

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["status"], body["truncated"], body["require_reason"]) == ("ok", False, False)
    assert body["read_at"] is not None
    assert [unit["unit"] for unit in body["units"]] == UNITS


async def test_the_group_s_reason_rule_comes_with_the_units(api, clock, client, logs_sessions, fake_server):
    server = await pinned_server(fake_server, "plist-reason")
    await require_reason(server.server_group_id)
    async with hub_running(logs_sessions, client), signed_in(api, clock, ADA) as (ada, browser):
        await add_grant(ada.id, server.server_group_id, "admin")
        response = await browser.get(units_of(server))

    assert response.json()["require_reason"] is True


async def test_the_live_containers_come_with_the_server_s_clock(api, clock, client, logs_sessions, fake_server):
    server = await pinned_server(fake_server, "plist-containers")
    async with hub_running(logs_sessions, client), signed_in(api, clock, ADA) as (ada, browser):
        await add_grant(ada.id, server.server_group_id, "operator")
        response = await browser.get(containers_of(server))

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["status"], body["require_reason"]) == ("ok", False)
    assert body["read_at"] is not None
    assert body["clock"] > 0
    assert [container["name"] for container in body["containers"]] == CONTAINERS


async def test_the_listings_record_no_event(api, clock, client, logs_sessions, fake_server):
    server = await pinned_server(fake_server, "plist-quiet")
    async with hub_running(logs_sessions, client), signed_in(api, clock, ADA) as (ada, browser):
        await add_grant(ada.id, server.server_group_id, "admin")
        before = len(await events("logs.unit_lines_read"))
        await browser.get(units_of(server))
        await browser.get(containers_of(server))

    assert len(await events("logs.unit_lines_read")) == before == 0
    assert await events("access.denied") == []


@pytest.mark.parametrize("path", [units_of, containers_of])
async def test_without_view_processes_the_listings_are_403(api, clock, path):
    group = await make_group("staging")
    web = await make_server(group.id, "web-01")
    async with signed_in(api, clock, ADA) as (ada, browser):
        await add_grant(ada.id, group.id, "operator", view_processes=False)
        response = await browser.get(path(web))

    assert (response.status_code, response.json()) == (403, {"detail": "forbidden"})


@pytest.mark.parametrize("path", [units_of, containers_of, lines_of])
async def test_a_server_the_person_does_not_see_is_404(api, clock, path):
    group = await make_group("staging")
    web = await make_server(group.id, "web-01")
    other = await make_group("other")
    async with signed_in(api, clock, ADA) as (ada, browser):
        await add_grant(ada.id, other.id, "admin")
        response = await browser.get(path(web))

    assert (response.status_code, response.json()) == (404, {"detail": "not_found"})


@pytest.mark.parametrize("path", [units_of, containers_of, lines_of])
async def test_a_windows_server_is_409(api, clock, path):
    group = await make_group("staging")
    web = await make_server(group.id, "win-01", os="windows")
    async with signed_in(api, clock, ADA) as (ada, browser):
        await add_grant(ada.id, group.id, "admin")
        response = await browser.get(path(web))

    assert (response.status_code, response.json()) == (409, {"detail": "not_an_ssh_server"})


async def test_without_a_worker_the_listings_are_worker_unavailable(api, clock, monkeypatch):
    monkeypatch.setattr("app.processes.listing_router.ANSWER_TIMEOUT", 0.5)
    group = await make_group("staging")
    web = await make_server(group.id, "web-01")
    async with signed_in(api, clock, ADA) as (ada, browser):
        await add_grant(ada.id, group.id, "admin")
        units = await browser.get(units_of(web))
        containers = await browser.get(containers_of(web))

    assert units.status_code == 200
    assert units.json() == {
        "status": "worker_unavailable", "read_at": None, "truncated": False, "require_reason": False, "units": []
    }
    assert containers.json() == {
        "status": "worker_unavailable", "read_at": None, "clock": None, "require_reason": False, "containers": []
    }


async def test_a_unit_s_log_lines_are_read_and_recorded(api, clock, client, logs_sessions, fake_server):
    server = await pinned_server(fake_server, "plist-lines")
    journal = "".join(json.dumps(entry) + "\n" for entry in ENTRIES)
    with fake_server.fixture("journalctl", journal):
        async with hub_running(logs_sessions, client), signed_in(api, clock, ADA) as (ada, browser):
            await add_grant(ada.id, server.server_group_id, "operator", view_processes=False)
            response = await browser.get(lines_of(server))

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "ok"
    assert body["read_at"] is not None
    assert [(line["priority"], line["text"]) for line in body["lines"]] == [("info", "started"), ("err", "broke")]
    [event] = await events("logs.unit_lines_read")
    assert (event.result, event.result_detail) == ("success", {"unit": "cron.service", "status": "ok"})
    assert (event.target_type, event.target_id, event.target_name) == ("server", str(server.id), server.name)
    assert event.actor_id == str(ada.id)
    assert event.context == {"server_group_id": str(server.server_group_id)}


async def test_log_lines_a_worker_cannot_read_record_a_failure(api, clock, monkeypatch):
    monkeypatch.setattr("app.processes.listing_router.ANSWER_TIMEOUT", 0.5)
    group = await make_group("staging")
    web = await make_server(group.id, "web-01")
    async with signed_in(api, clock, ADA) as (ada, browser):
        await add_grant(ada.id, group.id, "admin")
        response = await browser.get(lines_of(web))

    assert response.json() == {"status": "worker_unavailable", "read_at": None, "lines": []}
    [event] = await events("logs.unit_lines_read")
    assert (event.result, event.result_detail) == ("failure", {"unit": "cron.service", "status": "worker_unavailable"})


async def test_without_view_logs_the_log_lines_are_403(api, clock):
    group = await make_group("staging")
    web = await make_server(group.id, "web-01")
    async with signed_in(api, clock, ADA) as (ada, browser):
        await add_grant(ada.id, group.id, "admin", view_logs=False)
        response = await browser.get(lines_of(web))

    assert (response.status_code, response.json()) == (403, {"detail": "forbidden"})
    assert await events("logs.unit_lines_read") == []


@pytest.mark.parametrize("unit", ["getty@.service", "cron.socket"])
async def test_a_unit_outside_the_rule_is_422(api, clock, unit):
    group = await make_group("staging")
    web = await make_server(group.id, "web-01")
    async with signed_in(api, clock, ADA) as (ada, browser):
        await add_grant(ada.id, group.id, "admin")
        response = await browser.get(lines_of(web, unit))

    assert response.status_code == 422
    assert await events("logs.unit_lines_read") == []
