"""The safety of a process action on the fake server: a PID that now names another process is refused (PRD 16.1), a
protected process is refused before megoo-ctl runs, Manage processes guards both routes, and no command line reaches
the audit log."""

import pytest
from auth_helpers import add_grant, audit_rows, events, make_group, signed_in
from collector_helpers import pinned_server
from test_process_actions_api import acting, alive, kill, ps, route, start_of, start_process

from app.core.db import SessionLocal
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


async def test_a_pid_with_another_processes_start_time_is_refused(api, clock, fake_server, ctl_calls):
    # An unprivileged container cannot make a PID repeat, so B's start time stands for the process that held A's PID.
    async with acting(fake_server, "act-reuse", api, clock) as (server, _, http):
        a, b = start_process(fake_server), start_process(fake_server)
        try:
            start_a, start_b = start_of(fake_server, a), start_of(fake_server, b)
            assert start_a != start_b

            response = await http.post(route(server.id, a, "signal"), json={"start": start_b, "signal": "KILL"})

            assert (response.status_code, response.json()) == (409, {"detail": "pid_reused"})
            assert alive(fake_server, a) and alive(fake_server, b)
            assert ctl_calls == []
            (failure,) = await events("processes.signal_sent")
            assert failure.result == "failure"
            assert failure.result_detail == {
                "pid": a, "start": start_b, "name": "sleep", "user": "root", "signal": "KILL", "result": "pid_reused"
            }
        finally:
            kill(fake_server, a)
            kill(fake_server, b)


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
