"""The safety of a process, unit or container action on the fake server: a process replaced under the same PID is
refused (PRD 16.1), a protected process, what a platform session runs as root among them, is refused before megoo-ctl
runs, and so is a container one of whose members is protected, or a unit whose members cannot be read; Manage
processes guards the process routes and Manage services and containers the unit and container routes, and no command
line reaches the audit log, nor a reason outside its own field."""

import json

import pytest
from auth_helpers import add_grant, audit_rows, events, make_group, signed_in
from collector_helpers import pinned_server
from processes_helpers import (ADA, acting, alive, end_session, kill, own_container_id, platform_session, ps,
                               replaced, route, start_of, start_process)

from app.core.db import SessionLocal
from app.processes import parse
from app.processes.models import ProtectedProcessName
from app.ssh import client

BOB = "bob@example.com"
SECRET = "secret-token-xyz"


@pytest.fixture
def ctl_calls(monkeypatch):
    """The commands the route runs on the server, each still run for real."""
    calls: list[list[str]] = []
    run_command = client.run_command

    async def recorded(conn, argv, **kwargs):
        calls.append(list(argv))
        return await run_command(conn, argv, **kwargs)

    monkeypatch.setattr(client, "run_command", recorded)
    return calls


async def test_a_process_replaced_under_the_same_pid_is_refused(api, clock, fake_server, ctl_calls):
    async with acting(fake_server, "act-reuse", api, clock) as (server, _, http):
        pid, start_a, _ = replaced(fake_server)
        try:
            response = await http.post(route(server.id, pid, "signal"), json={"start": start_a, "signal": "KILL"})

            assert (response.status_code, response.json()) == (409, {"detail": "pid_reused"})
            assert alive(fake_server, pid)
            assert ctl_calls == []
            (failure,) = await events("processes.signal_sent")
            assert failure.result == "failure"
            assert failure.result_detail == {
                "pid": pid, "start": start_a, "name": "perl", "user": "root", "signal": "KILL", "result": "pid_reused"
            }
        finally:
            kill(fake_server, pid)


async def test_a_root_process_inside_a_platform_session_is_protected(api, clock, fake_server, ctl_calls):
    async with acting(fake_server, "act-session", api, clock) as (server, _, http):
        shell, root = platform_session(fake_server)
        try:
            for pid in root:
                start = start_of(fake_server, pid)
                for what, extra in (("signal", {"signal": "KILL"}), ("priority", {"priority": 10})):
                    response = await http.post(route(server.id, pid, what), json={"start": start, **extra})
                    assert (response.status_code, response.json()) == (409, {"detail": "protected"}), (pid, what)

            assert all(alive(fake_server, pid) for pid in root)
            assert ctl_calls == []
            failures = await events("processes.signal_sent") + await events("processes.priority_changed")
            assert [(e.result, e.result_detail["protection"]) for e in failures] == [("failure", "platform")] * (
                2 * len(root))
        finally:
            end_session(fake_server, shell, root)


async def test_pid_1_is_protected(api, clock, fake_server, ctl_calls):
    async with acting(fake_server, "act-pid1", api, clock) as (server, _, http):
        response = await http.post(route(server.id, 1, "signal"),
                                   json={"start": start_of(fake_server, 1), "signal": "TERM"})

        assert (response.status_code, response.json()) == (409, {"detail": "protected"})
        assert alive(fake_server, 1) and ctl_calls == []
        (failure,) = await events("processes.signal_sent")
        assert failure.result == "failure"
        assert (failure.result_detail["result"], failure.result_detail["protection"]) == ("protected", "pid_1")
        assert failure.result_detail["name"] == "sshd"


@pytest.mark.parametrize(("user", "protection"), [(None, "group"), ("megoo", "platform")])
async def test_a_group_name_and_the_platform_account_are_protected(api, clock, fake_server, ctl_calls, user,
                                                                   protection):
    async with acting(fake_server, f"act-{protection}", api, clock) as (server, _, http):
        async with SessionLocal() as session:
            session.add(ProtectedProcessName(server_group_id=server.server_group_id, name="sleep"))
            await session.commit()
        pid = start_process(fake_server, user=user)
        try:
            start = start_of(fake_server, pid)
            for what, extra in (("signal", {"signal": "KILL"}), ("priority", {"priority": 10})):
                response = await http.post(route(server.id, pid, what), json={"start": start, **extra})
                assert (response.status_code, response.json()) == (409, {"detail": "protected"}), what

            assert alive(fake_server, pid) and ps(fake_server, pid, "ni") == "0"
            assert ctl_calls == []
            failures = await events("processes.signal_sent") + await events("processes.priority_changed")
            assert [(e.result, e.result_detail["protection"]) for e in failures] == [("failure", protection)] * 2
        finally:
            kill(fake_server, pid)


async def test_without_manage_processes_is_403_and_recorded(api, clock, fake_server):
    async with acting(fake_server, "act-operator", api, clock, role="operator") as (server, _, http):
        pid = start_process(fake_server)
        try:
            start = start_of(fake_server, pid)
            signalled = await http.post(route(server.id, pid, "signal"), json={"start": start, "signal": "KILL"})
            reniced = await http.post(route(server.id, pid, "priority"), json={"start": start, "priority": 5})

            assert (signalled.status_code, reniced.status_code) == (403, 403)
            assert alive(fake_server, pid)
            denied = await events("access.denied")
            assert [e.result_detail["required"] for e in denied] == ["manage_processes"] * 2
            assert await events("processes.signal_sent") == []
        finally:
            kill(fake_server, pid)


async def test_a_server_the_person_does_not_see_is_404(api, clock, fake_server):
    server = await pinned_server(fake_server, "act-unseen")
    elsewhere = await make_group("elsewhere")
    async with signed_in(api, clock, BOB) as (bob, http):
        await add_grant(bob.id, elsewhere.id, "admin")
        response = await http.post(route(server.id, 1, "signal"), json={"start": 1, "signal": "TERM"})

    assert (response.status_code, response.json()) == (404, {"detail": "not_found"})
    assert await events("processes.signal_sent") == []


async def test_no_command_line_reaches_the_audit_log(api, clock, fake_server):
    async with acting(fake_server, "act-secret", api, clock) as (server, _, http):
        pid = start_process(fake_server, f"setsid bash -c 'exec -a {SECRET} sleep 300'")
        try:
            assert SECRET in ps(fake_server, pid, "args")
            start = start_of(fake_server, pid)

            reniced = await http.post(route(server.id, pid, "priority"), json={"start": start, "priority": 5})
            ended = await http.post(route(server.id, pid, "signal"), json={"start": start, "signal": "TERM"})

            assert (reniced.status_code, ended.status_code) == (200, 200), ended.text
            assert len(await events("processes.priority_changed") + await events("processes.signal_sent")) == 2
            assert not [row for row in await audit_rows() if SECRET in row]
        finally:
            kill(fake_server, pid)


def unit_route(server_id, unit: str = "cron.service") -> str:
    return f"/api/servers/{server_id}/units/{unit}/actions"


def container_route(server_id, container_id: str = "1" * 64) -> str:
    return f"/api/servers/{server_id}/containers/{container_id}/actions"


async def test_a_container_with_a_protected_member_is_refused(api, clock, fake_server):
    async with acting(fake_server, "act-container", api, clock) as (server, _, http):
        container_id = own_container_id(fake_server)
        fake_server.clear_tool_log()
        response = await http.post(container_route(server.id, container_id), json={"verb": "restart"})

        assert response.status_code == 409, response.text
        assert response.json() == {"detail": "protected", "member": {"name": "sshd", "pid": 1, "protection": "pid_1"}}
        assert f"docker [restart] [{container_id}]" not in fake_server.tool_log()
        (failure,) = await events("containers.action_sent")
        assert failure.result == "failure"
        assert failure.result_detail == {
            "container_id": container_id, "name": None, "verb": "restart", "result": "protected",
            "member": {"name": "sshd", "pid": 1, "protection": "pid_1"},
        }


async def test_a_unit_action_is_refused_when_members_cannot_be_read(api, clock, fake_server, monkeypatch):
    monkeypatch.setattr(parse, "MAX_PROCESSES", 3)
    async with acting(fake_server, "act-unreadable", api, clock) as (server, _, http):
        fake_server.clear_tool_log()
        response = await http.post(unit_route(server.id), json={"verb": "restart"})

        assert (response.status_code, response.json()) == (409, {"detail": "members_unreadable"})
        assert [line for line in fake_server.tool_log() if line.startswith("systemctl")] == []
        (failure,) = await events("units.action_sent")
        assert (failure.result, failure.result_detail["result"]) == ("failure", "members_unreadable")


async def test_the_workload_routes_need_manage_services(api, clock, fake_server):
    server = await pinned_server(fake_server, "act-no-services")
    async with signed_in(api, clock, ADA) as (ada, http):
        await add_grant(ada.id, server.server_group_id, "admin", manage_processes=True, manage_services=False)
        fake_server.clear_tool_log()
        unit = await http.post(unit_route(server.id), json={"verb": "restart"})
        container = await http.post(container_route(server.id), json={"verb": "restart"})

        assert (unit.status_code, container.status_code) == (403, 403)
        assert fake_server.tool_log() == []
        denied = await events("access.denied")
        assert [e.result_detail["required"] for e in denied] == ["manage_services"] * 2
        assert await events("units.action_sent") + await events("containers.action_sent") == []


async def test_no_command_line_nor_the_reason_reaches_a_workload_event_elsewhere(api, clock, fake_server):
    async with acting(fake_server, "act-workload-secret", api, clock) as (server, _, http):
        unit = await http.post(unit_route(server.id), json={"verb": "restart", "reason": SECRET})
        container = await http.post(container_route(server.id), json={"verb": "restart", "reason": SECRET})

        assert (unit.status_code, container.status_code) == (200, 200), container.text
        recorded = await events("units.action_sent") + await events("containers.action_sent")
        assert [e.reason for e in recorded] == [SECRET, SECRET]
        for event in recorded:
            detail = json.dumps(event.result_detail)
            assert not any(word in detail for word in ("systemctl", "docker", "sudo", "megoo-ctl")), detail
        rows = [json.loads(row) for row in await audit_rows()]
        assert [key for row in rows for key, value in row.items() if SECRET in str(value)] == ["reason", "reason"]
