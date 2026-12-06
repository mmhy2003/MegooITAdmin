"""POST /api/servers/{server_id}/containers/{container_id}/actions on the fake server: each verb reaches megoo-ctl's
docker and is recorded with the stored container's name when there is one; the reason rule and a failed docker are
refused with a failure event; only a full 64-hex id is taken, and only with Manage services and containers."""

from datetime import UTC, datetime

from auth_helpers import events
from conftest import owner_session
from processes_helpers import acting
from sqlalchemy import text

from app.checks.models import Container

CONTAINER = "1" * 64
VERBS = ("start", "stop", "restart")


def route(server_id, container_id: str = CONTAINER) -> str:
    return f"/api/servers/{server_id}/containers/{container_id}/actions"


def sent(verb: str, container_id: str = CONTAINER) -> str:
    return f"docker [{verb}] [{container_id}]"


def docker_calls(fake_server) -> list[str]:
    return [line for line in fake_server.tool_log() if line.startswith("docker")]


async def require_reason(group_id) -> None:
    async with owner_session() as session:
        await session.execute(text("UPDATE server_groups SET session_require_reason = true WHERE id = :id"),
                              {"id": group_id})
        await session.commit()


async def store_container(server_id, name: str) -> None:
    now = datetime.now(UTC)
    async with owner_session() as session:
        session.add(Container(server_id=server_id, runtime="docker", container_id=CONTAINER, name=name,
                              image="nginx:1.27", compose_project="shop", compose_service="web", state="running",
                              status="Up 3 days", first_seen_at=now, last_seen_at=now))
        await session.commit()


async def test_each_verb_reaches_docker_and_is_recorded_without_a_stored_name(api, clock, fake_server):
    async with acting(fake_server, "container-verbs", api, clock) as (server, ada, http):
        for verb in VERBS:
            fake_server.clear_tool_log()
            response = await http.post(route(server.id), json={"verb": verb, "reason": "  weekly upkeep  "})

            assert response.status_code == 200, response.text
            body = response.json()
            assert (body["name"], body["verb"]) == (CONTAINER[:12], verb) and body["at"]
            assert docker_calls(fake_server) == [sent(verb)]

        recorded = await events("containers.action_sent")
        assert [e.result_detail for e in recorded] == [
            {"container_id": CONTAINER, "name": None, "verb": verb, "result": "sent"} for verb in VERBS
        ]
        for event in recorded:
            assert (event.actor_id, event.result, event.mfa, event.reason) == (
                str(ada.id), "success", True, "weekly upkeep"
            )
            assert (event.target_type, event.target_id, event.target_name) == (
                "server", str(server.id), "container-verbs"
            )
            assert event.context == {"server_group_id": str(server.server_group_id)}


async def test_the_stored_container_names_the_answer_and_the_event(api, clock, fake_server):
    async with acting(fake_server, "container-named", api, clock) as (server, _, http):
        await store_container(server.id, "shop-web-1")
        response = await http.post(route(server.id), json={"verb": "restart"})

        assert response.status_code == 200, response.text
        assert response.json()["name"] == "shop-web-1"
        (event,) = await events("containers.action_sent")
        assert event.result_detail == {
            "container_id": CONTAINER, "name": "shop-web-1", "verb": "restart", "result": "sent"
        }


async def test_with_the_switch_on_stop_needs_a_reason(api, clock, fake_server):
    async with acting(fake_server, "container-reason", api, clock) as (server, _, http):
        await require_reason(server.server_group_id)
        fake_server.clear_tool_log()
        refused = await http.post(route(server.id), json={"verb": "stop", "reason": "   "})

        assert (refused.status_code, refused.json()) == (409, {"detail": "reason_required"})
        assert docker_calls(fake_server) == []
        (failure,) = await events("containers.action_sent")
        assert failure.result == "failure"
        assert failure.result_detail == {
            "container_id": CONTAINER, "name": None, "verb": "stop", "result": "reason_required"
        }

        restarted = await http.post(route(server.id), json={"verb": "restart"})
        assert restarted.status_code == 200, restarted.text
        assert docker_calls(fake_server) == [sent("restart")]


async def test_a_failed_docker_is_failed_with_its_exit_status(api, clock, fake_server):
    async with acting(fake_server, "container-failed", api, clock) as (server, _, http):
        with fake_server.fixture("docker_restart", "", exit=1):
            response = await http.post(route(server.id), json={"verb": "restart"})

        assert (response.status_code, response.json()) == (409, {"detail": "failed"})
        (failure,) = await events("containers.action_sent")
        assert failure.result == "failure"
        assert failure.result_detail == {
            "container_id": CONTAINER, "name": None, "verb": "restart", "result": "failed", "exit_status": 1
        }


async def test_an_id_that_is_not_64_hex_or_another_verb_is_422(api, clock, fake_server):
    async with acting(fake_server, "container-422", api, clock) as (server, _, http):
        fake_server.clear_tool_log()
        short = await http.post(route(server.id, "1" * 63), json={"verb": "start"})
        named = await http.post(route(server.id, "shop-web-1"), json={"verb": "start"})
        upper = await http.post(route(server.id, "A" * 64), json={"verb": "start"})
        reload = await http.post(route(server.id), json={"verb": "reload"})

        assert [r.status_code for r in (short, named, upper, reload)] == [422] * 4
        assert docker_calls(fake_server) == []
        assert await events("containers.action_sent") == []


async def test_an_operator_without_manage_services_is_403(api, clock, fake_server):
    async with acting(fake_server, "container-operator", api, clock, role="operator") as (server, _, http):
        fake_server.clear_tool_log()
        response = await http.post(route(server.id), json={"verb": "restart"})

        assert response.status_code == 403, response.text
        assert docker_calls(fake_server) == []
        assert await events("containers.action_sent") == []
