"""The gateway's client of the executor's door: it says whether the door is up, and turns each refusal into a reason
the agent can be told. A door that does not answer, or does not take the gateway's token, is executor_unavailable."""

import socket

from approvals_helpers import make_approval, make_tool_call, make_user
from executor_helpers import DOOR_TOKEN, approved_body, door_app, server
from gateway_helpers import running

from app.gateway.executor_door import DoorRefusal, ExecutorDoor


def _closed_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


async def test_the_door_is_ready_while_it_answers(executor, executor_sessions):
    async with running(door_app(executor_sessions)) as url:
        assert await ExecutorDoor(url, DOOR_TOKEN).ready() is True


async def test_nothing_listening_is_not_ready_and_executor_unavailable():
    url = f"http://127.0.0.1:{_closed_port()}"
    door = ExecutorDoor(url, DOOR_TOKEN)

    assert await door.ready() is False
    assert await door.execute({"command": "true"}, 5) == DoorRefusal("executor_unavailable")


async def test_a_wrong_token_is_executor_unavailable(executor, executor_sessions, fake_server):
    target = await server(fake_server, "web-01")
    tool_call_id = await make_tool_call(await make_user("asker@example.com"))
    body = {"server_id": str(target.id), "command": "true", "tool_call_id": str(tool_call_id)}
    body["approval_id"] = str(await make_approval(tool_call_id, target.id, "true"))
    async with running(door_app(executor_sessions)) as url:
        answer = await ExecutorDoor(url, "w" * 40).execute(body, 5)

    assert answer == DoorRefusal("executor_unavailable")


async def test_a_refused_basis_is_not_approved_with_why(executor, executor_sessions, fake_server):
    target = await server(fake_server, "web-01")
    tool_call_id = await make_tool_call(await make_user("asker@example.com"))
    approval_id = await make_approval(tool_call_id, target.id, "true")  # still pending
    body = {
        "server_id": str(target.id),
        "command": "true",
        "tool_call_id": str(tool_call_id),
        "approval_id": str(approval_id),
    }
    async with running(door_app(executor_sessions)) as url:
        answer = await ExecutorDoor(url, DOOR_TOKEN).execute(body, 5)

    assert answer == DoorRefusal("not_approved", "approval_pending")


async def test_a_run_answers_the_execution_result(executor, executor_sessions, fake_server):
    target = await server(fake_server, "web-01")
    body = await approved_body(target.id, "echo hello")
    async with running(door_app(executor_sessions)) as url:
        answer = await ExecutorDoor(url, DOOR_TOKEN).execute(body, 5)

    assert not isinstance(answer, DoorRefusal)
    assert (answer["exit_status"], answer["output"].strip(), answer["error"]) == (0, "hello", None)
