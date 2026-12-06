"""POST /api/servers/{server_id}/units/{unit}/actions on the fake server: each verb reaches megoo-ctl's systemctl and is
recorded; the reason rule, an unknown unit, a failed or slow systemctl, an account without sudo, members that cannot
be read and a protected member are refused with a failure event, and nothing is sent."""

from auth_helpers import add_grant, events, signed_in
from collector_helpers import pinned_server
from conftest import owner_session
from processes_helpers import ADA, acting
from sqlalchemy import text

from app.processes import members, parse
from app.processes.parse import Header, Raw, Sample
from app.ssh import client

UNIT = "cron.service"
VERBS = ("start", "stop", "restart", "reload", "enable", "disable")


def route(server_id, unit: str = UNIT) -> str:
    return f"/api/servers/{server_id}/units/{unit}/actions"


def sent(verb: str, unit: str = UNIT) -> str:
    return f"systemctl [--no-pager] [--no-ask-password] [{verb}] [--] [{unit}]"


def systemctl_calls(fake_server) -> list[str]:
    return [line for line in fake_server.tool_log() if line.startswith("systemctl")]


async def require_reason(group_id) -> None:
    async with owner_session() as session:
        await session.execute(text("UPDATE server_groups SET session_require_reason = true WHERE id = :id"),
                              {"id": group_id})
        await session.commit()


def no_command_line(recorded) -> bool:
    return all("systemctl" not in str(value) for event in recorded for value in event.result_detail.values())


async def test_each_verb_reaches_systemctl_and_is_recorded(api, clock, fake_server):
    async with acting(fake_server, "unit-verbs", api, clock) as (server, ada, http):
        for verb in VERBS:
            fake_server.clear_tool_log()
            response = await http.post(route(server.id), json={"verb": verb, "reason": "  weekly upkeep  "})

            assert response.status_code == 200, response.text
            body = response.json()
            assert (body["name"], body["verb"]) == (UNIT, verb) and body["at"]
            assert systemctl_calls(fake_server) == [sent(verb)]

        recorded = await events("units.action_sent")
        assert [e.result_detail for e in recorded] == [
            {"unit": UNIT, "verb": verb, "result": "sent"} for verb in VERBS
        ]
        for event in recorded:
            assert (event.actor_id, event.result, event.mfa, event.reason) == (
                str(ada.id), "success", True, "weekly upkeep"
            )
            assert (event.target_type, event.target_id, event.target_name) == ("server", str(server.id), "unit-verbs")
            assert event.context == {"server_group_id": str(server.server_group_id)}
        assert no_command_line(recorded)


async def test_with_the_switch_on_stop_and_disable_need_a_reason(api, clock, fake_server):
    async with acting(fake_server, "unit-reason", api, clock) as (server, _, http):
        await require_reason(server.server_group_id)
        fake_server.clear_tool_log()
        for verb in ("stop", "disable"):
            refused = await http.post(route(server.id), json={"verb": verb, "reason": "   "})
            assert (refused.status_code, refused.json()) == (409, {"detail": "reason_required"}), verb
        assert systemctl_calls(fake_server) == []
        failures = await events("units.action_sent")
        assert [(e.result, e.result_detail) for e in failures] == [
            ("failure", {"unit": UNIT, "verb": verb, "result": "reason_required"}) for verb in ("stop", "disable")
        ]

        restarted = await http.post(route(server.id), json={"verb": "restart"})
        assert restarted.status_code == 200, restarted.text
        assert systemctl_calls(fake_server) == [sent("restart")]


async def test_an_unknown_unit_is_unit_not_found(api, clock, fake_server):
    async with acting(fake_server, "unit-unknown", api, clock) as (server, _, http):
        with fake_server.fixture("systemctl", "", exit=5):
            response = await http.post(route(server.id), json={"verb": "start"})

        assert (response.status_code, response.json()) == (409, {"detail": "unit_not_found"})
        (failure,) = await events("units.action_sent")
        assert failure.result == "failure"
        assert failure.result_detail == {"unit": UNIT, "verb": "start", "result": "unit_not_found"}


async def test_a_failed_systemctl_is_failed_with_its_exit_status(api, clock, fake_server):
    async with acting(fake_server, "unit-failed", api, clock) as (server, _, http):
        with fake_server.fixture("systemctl", "", exit=1):
            response = await http.post(route(server.id), json={"verb": "restart"})

        assert (response.status_code, response.json()) == (409, {"detail": "failed"})
        (failure,) = await events("units.action_sent")
        assert failure.result == "failure"
        assert failure.result_detail == {"unit": UNIT, "verb": "restart", "result": "failed", "exit_status": 1}


async def test_a_slow_megoo_ctl_is_timeout(api, clock, fake_server, monkeypatch):
    run_command = client.run_command

    async def slow(conn, argv, **kwargs):
        if client.CTL in argv:
            raise client.ScriptTimeout()
        return await run_command(conn, argv, **kwargs)

    monkeypatch.setattr(client, "run_command", slow)
    async with acting(fake_server, "unit-slow", api, clock) as (server, _, http):
        response = await http.post(route(server.id), json={"verb": "reload"})

        assert (response.status_code, response.json()) == (409, {"detail": "timeout"})
        (failure,) = await events("units.action_sent")
        assert failure.result_detail == {"unit": UNIT, "verb": "reload", "result": "timeout"}


async def test_an_account_without_sudo_is_denied(api, clock, fake_server):
    server = await pinned_server(fake_server, "unit-nosudo", username="megoo-nosudo")
    async with signed_in(api, clock, ADA) as (person, http):
        await add_grant(person.id, server.server_group_id, "admin")
        fake_server.clear_tool_log()
        response = await http.post(route(server.id), json={"verb": "start"})

        assert (response.status_code, response.json()) == (409, {"detail": "denied"})
        assert systemctl_calls(fake_server) == []
        (failure,) = await events("units.action_sent")
        assert failure.result_detail == {"unit": UNIT, "verb": "start", "result": "denied"}


async def test_members_that_cannot_be_read_refuse_the_action(api, clock, fake_server, monkeypatch):
    monkeypatch.setattr(parse, "MAX_PROCESSES", 3)
    async with acting(fake_server, "unit-unread", api, clock) as (server, _, http):
        fake_server.clear_tool_log()
        response = await http.post(route(server.id), json={"verb": "stop"})

        assert (response.status_code, response.json()) == (409, {"detail": "members_unreadable"})
        assert systemctl_calls(fake_server) == []
        (failure,) = await events("units.action_sent")
        assert failure.result_detail == {"unit": UNIT, "verb": "stop", "result": "members_unreadable"}


async def test_a_unit_with_a_protected_member_is_refused(api, clock, fake_server, monkeypatch):
    header = Header(hz=100, uptime=1000.0, btime=1733400000, mem_total=8 * 1024**3, hidden=False)
    sshd = Raw(pid=812, ppid=1, state="S", threads=1, nice=0, ticks=10, start=100, rss=4096, user="root",
               cgroup="/system.slice/ssh.service", name="sshd", cmdline="sshd: /usr/sbin/sshd -D")

    async def read_sample(conn):
        return Sample(header=header, procs=[sshd], truncated=False)

    monkeypatch.setattr(members, "read_sample", read_sample)
    async with acting(fake_server, "unit-protected", api, clock) as (server, _, http):
        fake_server.clear_tool_log()
        response = await http.post(route(server.id, "ssh.service"), json={"verb": "restart"})

        assert response.status_code == 409, response.text
        assert response.json() == {"detail": "protected", "member": {"name": "sshd", "pid": 812, "protection": "sshd"}}
        assert systemctl_calls(fake_server) == []
        (failure,) = await events("units.action_sent")
        assert failure.result == "failure"
        assert failure.result_detail == {
            "unit": "ssh.service", "verb": "restart", "result": "protected",
            "member": {"name": "sshd", "pid": 812, "protection": "sshd"},
        }
        assert no_command_line([failure])


async def test_an_operator_without_manage_services_is_403(api, clock, fake_server):
    async with acting(fake_server, "unit-operator", api, clock, role="operator") as (server, _, http):
        fake_server.clear_tool_log()
        response = await http.post(route(server.id), json={"verb": "restart"})

        assert response.status_code == 403, response.text
        assert systemctl_calls(fake_server) == []
        assert await events("units.action_sent") == []


async def test_another_unit_type_or_verb_is_422(api, clock, fake_server):
    async with acting(fake_server, "unit-422", api, clock) as (server, _, http):
        socket = await http.post(route(server.id, "cron.socket"), json={"verb": "start"})
        kill = await http.post(route(server.id), json={"verb": "kill"})
        template = await http.post(route(server.id, "getty@.service"), json={"verb": "start"})

        assert (socket.status_code, kill.status_code, template.status_code) == (422, 422, 422)
        assert await events("units.action_sent") == []
