"""POST /api/servers/{server_id}/processes/{pid}/signal and /priority on real processes of the fake server: End,
STOP and CONT, HUP and a new priority each reach the process and are recorded; the reason rule, an old megoo-ctl and
a gone process are refused with a failure event."""

import time
from contextlib import asynccontextmanager

from auth_helpers import add_grant, events, signed_in
from collector_helpers import pinned_server
from conftest import owner_session
from sqlalchemy import text

from app.ssh import client

ADA = "ada@example.com"
SIGNAL_KEYS = {"pid", "start", "name", "user", "signal", "result"}
PRIORITY_KEYS = {"pid", "start", "name", "user", "priority", "result"}


def route(server_id, pid, what: str) -> str:
    return f"/api/servers/{server_id}/processes/{pid}/{what}"


def start_process(fake_server, command: str = "setsid sleep 300", *, user: str | None = None) -> int:
    """Starts a process that outlives the exec, as root unless a user is given, and returns its PID."""
    started = fake_server.exec("sh", "-c", f"{command} > /dev/null 2>&1 < /dev/null & echo $!", user=user)
    assert started.returncode == 0, started.stderr
    return int(started.stdout.strip())


def start_of(fake_server, pid: int) -> int:
    """Field 22 of /proc/<pid>/stat: the start time in clock ticks since boot."""
    result = fake_server.exec("awk", '{sub(/^.*\\) /,""); print $20}', f"/proc/{pid}/stat")
    assert result.returncode == 0, result.stderr
    return int(result.stdout.strip())


def ps(fake_server, pid: int, field: str) -> str:
    return fake_server.exec("ps", "-o", f"{field}=", "-p", str(pid)).stdout.strip()


def alive(fake_server, pid: int) -> bool:
    stat = ps(fake_server, pid, "stat")
    return stat != "" and not stat.startswith("Z")


def ended(fake_server, pid: int) -> bool:
    deadline = time.monotonic() + 5
    while alive(fake_server, pid) and time.monotonic() < deadline:
        time.sleep(0.1)
    return not alive(fake_server, pid)


def kill(fake_server, pid: int) -> None:
    fake_server.exec("kill", "-KILL", str(pid))


@asynccontextmanager
async def acting(fake_server, name: str, api, clock, *, email: str = ADA, role: str = "admin"):
    """A pinned server of its own group, a person with `role` in that group, and their browser."""
    server = await pinned_server(fake_server, name)
    async with signed_in(api, clock, email) as (person, http):
        await add_grant(person.id, server.server_group_id, role)
        yield server, person, http


async def require_reason(group_id) -> None:
    async with owner_session() as session:
        await session.execute(text("UPDATE server_groups SET session_require_reason = true WHERE id = :id"),
                              {"id": group_id})
        await session.commit()


async def test_end_reaches_the_process_and_is_recorded(api, clock, fake_server):
    async with acting(fake_server, "act-term", api, clock) as (server, ada, http):
        pid = start_process(fake_server)
        try:
            start = start_of(fake_server, pid)
            response = await http.post(route(server.id, pid, "signal"),
                                       json={"start": start, "signal": "TERM", "reason": "  runaway  "})

            assert response.status_code == 200, response.text
            body = response.json()
            assert (body["name"], body["pid"]) == ("sleep", pid) and body["at"]
            assert ended(fake_server, pid)
            (sent,) = await events("processes.signal_sent")
            assert (sent.actor_id, sent.result, sent.mfa, sent.reason) == (str(ada.id), "success", True, "runaway")
            assert (sent.target_type, sent.target_id, sent.target_name) == ("server", str(server.id), "act-term")
            assert sent.context == {"server_group_id": str(server.server_group_id)}
            assert sent.result_detail == {
                "pid": pid, "start": start, "name": "sleep", "user": "root", "signal": "TERM", "result": "sent"
            }
        finally:
            kill(fake_server, pid)


async def test_stop_then_cont(api, clock, fake_server):
    async with acting(fake_server, "act-stop", api, clock) as (server, _, http):
        pid = start_process(fake_server)
        try:
            start = start_of(fake_server, pid)
            stopped = await http.post(route(server.id, pid, "signal"), json={"start": start, "signal": "STOP"})
            assert stopped.status_code == 200, stopped.text
            assert ps(fake_server, pid, "stat").startswith("T")

            resumed = await http.post(route(server.id, pid, "signal"), json={"start": start, "signal": "CONT"})
            assert resumed.status_code == 200, resumed.text
            assert ps(fake_server, pid, "stat").startswith("S")
            assert [e.result_detail["signal"] for e in await events("processes.signal_sent")] == ["STOP", "CONT"]
        finally:
            kill(fake_server, pid)


async def test_a_new_priority_reaches_the_process_and_is_recorded(api, clock, fake_server):
    async with acting(fake_server, "act-nice", api, clock) as (server, _, http):
        pid = start_process(fake_server)
        try:
            start = start_of(fake_server, pid)
            response = await http.post(route(server.id, pid, "priority"), json={"start": start, "priority": 5})

            assert response.status_code == 200, response.text
            assert ps(fake_server, pid, "ni") == "5"
            (changed,) = await events("processes.priority_changed")
            assert changed.result == "success" and changed.reason is None
            assert changed.result_detail == {
                "pid": pid, "start": start, "name": "sleep", "user": "root", "priority": 5, "result": "sent"
            }
        finally:
            kill(fake_server, pid)


async def test_hup_reaches_the_process(api, clock, fake_server):
    async with acting(fake_server, "act-hup", api, clock) as (server, _, http):
        pid = start_process(fake_server)
        try:
            response = await http.post(route(server.id, pid, "signal"),
                                       json={"start": start_of(fake_server, pid), "signal": "HUP"})

            assert response.status_code == 200, response.text
            assert ended(fake_server, pid)  # sleep has no handler of its own: HUP ends it
        finally:
            kill(fake_server, pid)


async def test_with_the_switch_on_end_needs_a_reason_and_hup_does_not(api, clock, fake_server):
    async with acting(fake_server, "act-reason", api, clock) as (server, _, http):
        await require_reason(server.server_group_id)
        pid = start_process(fake_server)
        try:
            start = start_of(fake_server, pid)
            for signal in ("TERM", "KILL", "STOP"):
                refused = await http.post(route(server.id, pid, "signal"),
                                          json={"start": start, "signal": signal, "reason": "   "})
                assert (refused.status_code, refused.json()) == (409, {"detail": "reason_required"}), signal
            assert alive(fake_server, pid) and ps(fake_server, pid, "stat").startswith("S")
            failures = await events("processes.signal_sent")
            assert [(e.result, e.result_detail) for e in failures] == [
                ("failure", {"pid": pid, "start": start, "name": None, "user": None, "signal": signal,
                             "result": "reason_required"})
                for signal in ("TERM", "KILL", "STOP")
            ]

            hup = await http.post(route(server.id, pid, "signal"), json={"start": start, "signal": "HUP"})
            assert hup.status_code == 200, hup.text
        finally:
            kill(fake_server, pid)


async def test_a_reason_of_501_characters_is_422(api, clock, fake_server):
    async with acting(fake_server, "act-long", api, clock) as (server, _, http):
        for what, extra in (("signal", {"signal": "TERM"}), ("priority", {"priority": 5})):
            response = await http.post(route(server.id, 4242, what), json={"start": 1, "reason": "x" * 501, **extra})
            assert response.status_code == 422, response.text
        assert await events("processes.signal_sent") == []


async def test_megoo_ctl_1_is_ctl_out_of_date(api, clock, fake_server, monkeypatch):
    async with acting(fake_server, "act-ctl1", api, clock) as (server, _, http):
        pid = start_process(fake_server)

        async def version_1(conn):
            return client.Setup(version=1, limited=True)

        monkeypatch.setattr(client, "setup_of", version_1)
        try:
            response = await http.post(route(server.id, pid, "priority"),
                                       json={"start": start_of(fake_server, pid), "priority": 5})

            assert (response.status_code, response.json()) == (409, {"detail": "ctl_out_of_date"})
            assert ps(fake_server, pid, "ni") == "0"
            (failure,) = await events("processes.priority_changed")
            assert failure.result == "failure" and failure.result_detail["result"] == "ctl_out_of_date"
            assert failure.result_detail.keys() == PRIORITY_KEYS
        finally:
            kill(fake_server, pid)


async def test_a_gone_process_is_process_gone(api, clock, fake_server):
    async with acting(fake_server, "act-gone", api, clock) as (server, _, http):
        # The shell prints its own PID and start time, then exits, and docker exec's parent collects it.
        gone = fake_server.exec("sh", "-c", 'echo $$; awk \'{sub(/^.*\\) /,""); print $20}\' /proc/$$/stat')
        pid, start = map(int, gone.stdout.split())
        response = await http.post(route(server.id, pid, "signal"), json={"start": start, "signal": "TERM"})

        assert (response.status_code, response.json()) == (409, {"detail": "process_gone"})
        (failure,) = await events("processes.signal_sent")
        assert failure.result == "failure"
        assert failure.result_detail == {
            "pid": pid, "start": start, "name": None, "user": None, "signal": "TERM", "result": "process_gone"
        }


async def test_every_event_holds_exactly_the_detail_keys(api, clock, fake_server):
    async with acting(fake_server, "act-keys", api, clock) as (server, _, http):
        pid = start_process(fake_server)
        try:
            start = start_of(fake_server, pid)
            reniced = await http.post(route(server.id, pid, "priority"), json={"start": start, "priority": 3})
            reused = await http.post(route(server.id, pid, "signal"), json={"start": start + 1, "signal": "TERM"})
            killed = await http.post(route(server.id, pid, "signal"), json={"start": start, "signal": "KILL"})
            assert (reniced.status_code, reused.status_code, killed.status_code) == (200, 409, 200)

            signals = await events("processes.signal_sent")
            priorities = await events("processes.priority_changed")
            assert [e.result for e in signals] == ["failure", "success"] and len(priorities) == 1
            assert all(e.result_detail.keys() == SIGNAL_KEYS for e in signals)
            assert priorities[0].result_detail.keys() == PRIORITY_KEYS
        finally:
            kill(fake_server, pid)
