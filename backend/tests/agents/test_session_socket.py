"""WS /api/ws/agent-session: a chat watches one agent session and gets its rows, its proposals and the partial reply.
The socket reads the database on ticks, at once on a "changed" note of the live channel, and passes text notes on;
without Valkey the ticks still serve it."""

import asyncio
import json
import time
from uuid import UUID

import pytest
from agents_helpers import ASK, add_row, make_session, make_write_up, transcript_of
from approvals_helpers import as_role, make_approval
from auth_helpers import make_group, make_server, signed_in
from conftest import owner_session
from logs_helpers import receive, receive_type
from socket_helpers import close_code, connect, serving
from sqlalchemy import text
from websockets.exceptions import InvalidStatus

from app.agents import live, sessions_service
from app.approvals.sweeper import sweep
from app.auth.sessions import COOKIE
from app.core.config import get_settings
from app.core.valkey import valkey_client
from app.main import create_app

PATH = "/api/ws/agent-session"
REPLY = {"text": "The disk is fine.", "tool_calls": []}
ASKED = {"reason": "Check the box", "expected_effect": "Nothing changes", "undo": "Nothing to undo"}


@pytest.fixture
async def socket_base(api):
    async with serving(create_app()) as base:
        yield base


async def watch(ws, session_id: UUID, after: int = 0) -> dict:
    """Sends a watch and returns the answer: session or refused."""
    await ws.send(json.dumps({"type": "watch", "session_id": str(session_id), "after": after}))
    async with asyncio.timeout(5):
        while (message := await receive(ws))["type"] not in ("session", "refused"):
            pass
    return message


async def nothing_for(ws, seconds: float) -> list[dict]:
    """Every message received in the next seconds."""
    received = []
    deadline = time.monotonic() + seconds
    while (left := deadline - time.monotonic()) > 0:
        try:
            received.append(json.loads(await asyncio.wait_for(ws.recv(), left)))
        except TimeoutError:
            break
    return received


async def proposal_of(ws, proposal_id: UUID, check=lambda proposal: True, timeout: float = 5) -> dict:
    """The next proposal message of this proposal that passes the check."""
    async with asyncio.timeout(timeout):
        while True:
            message = await receive_type(ws, "proposal", timeout)
            if message["proposal"]["id"] == str(proposal_id) and check(message["proposal"]):
                return message["proposal"]


async def make_proposal(session_id: UUID, server, command: str, *, expires_in: str = "15 minutes") -> UUID:
    """A run_command tool call of the session with one step on the server."""
    arguments = {**ASKED, "servers": [server.name], "command": command}
    tool_call_id = await as_role(
        "INSERT INTO tool_calls (id, session_id, tool, arguments, risk_class, state)"
        " VALUES (gen_random_uuid(), :session, 'run_command', CAST(:arguments AS jsonb), 'change', 'pending')"
        " RETURNING id",
        {"session": session_id, "arguments": json.dumps(arguments)},
    )
    await make_approval(tool_call_id, server.id, command, server_name=server.name, expires_in=expires_in)
    return tool_call_id


async def test_no_cookie_closes_4401(socket_base):
    async with connect(socket_base, PATH) as ws:
        assert await close_code(ws) == 4401


async def test_a_foreign_origin_gets_403(api, clock, socket_base):
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, browser):
        with pytest.raises(InvalidStatus) as refused:
            async with connect(socket_base, PATH, browser.cookies.get(COOKIE), origin="http://evil.example"):
                pass
    assert refused.value.response.status_code == 403


@pytest.mark.parametrize("who", ["person", "owner", "auditor"])
async def test_its_person_the_owner_and_an_auditor_get_the_rows_after_after(api, clock, socket_base, who):
    async with signed_in(api, clock, "sam@example.com") as (sam, sam_browser):
        session_id = await make_session(sam.id, None, ASK, ("assistant", REPLY), ASK)
        seqs = [row.seq for row in await transcript_of(session_id)]
        role = {"person": None, "owner": "owner", "auditor": "auditor"}[who]
        async with signed_in(api, clock, f"{who}-reader@example.com", role) as (_, other_browser):
            browser = sam_browser if who == "person" else other_browser
            async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
                message = await watch(ws, session_id, after=seqs[0])
    assert message["type"] == "session"
    assert message["session"]["id"] == str(session_id)
    assert message["session"]["turn_in_progress"] is True
    assert "messages" not in message["session"]
    assert [(row["seq"], row["role"]) for row in message["rows"]] == [(seqs[1], "assistant"), (seqs[2], "user")]
    assert message["proposals"] == message["open"] == []


async def test_another_person_is_refused_not_found(api, clock, socket_base):
    async with signed_in(api, clock, "sam@example.com") as (sam, _):
        session_id = await make_session(sam.id, None, ASK)
        async with signed_in(api, clock, "otto@example.com") as (_, browser):
            async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
                assert await watch(ws, session_id) == {"type": "refused", "reason": "not_found"}
                assert await watch(ws, UUID(int=1)) == {"type": "refused", "reason": "not_found"}


async def test_a_refused_watch_gets_no_text_and_leaves_the_channel(api, clock, socket_base, monkeypatch):
    # The read that checks access is slow, and the session's text is published while it runs.
    read = sessions_service.read

    async def slow_read(*args):
        await asyncio.sleep(0.5)
        return await read(*args)

    monkeypatch.setattr(sessions_service, "read", slow_read)
    async with signed_in(api, clock, "sam@example.com") as (sam, _):
        session_id = await make_session(sam.id, None, ASK)
        client = valkey_client()
        try:
            async with signed_in(api, clock, "otto@example.com") as (_, browser):
                async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:

                    async def publish():
                        while True:
                            await live.Live(client).text(session_id, "secret reply ")
                            await asyncio.sleep(0.05)

                    publisher = asyncio.create_task(publish())
                    try:
                        await ws.send(json.dumps({"type": "watch", "session_id": str(session_id), "after": 0}))
                        received = await nothing_for(ws, 1.5)
                    finally:
                        publisher.cancel()
                    subscribers = dict(await client.pubsub_numsub(live.channel(session_id)))
        finally:
            await client.aclose()
    assert [message["type"] for message in received] == ["refused"]
    assert subscribers[live.channel(session_id).encode()] == 0


async def test_without_valkey_a_row_added_during_a_turn_arrives_on_a_tick(api, clock, socket_base, monkeypatch):
    monkeypatch.setattr(get_settings(), "valkey_url", None)
    async with signed_in(api, clock, "sam@example.com") as (sam, browser):
        session_id = await make_session(sam.id, None, ASK)
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert (await watch(ws, session_id))["session"]["turn_in_progress"] is True
            await add_row(session_id, "assistant", REPLY)
            started = time.monotonic()
            rows = await receive_type(ws, "rows", timeout=3)
            assert time.monotonic() - started < 1.5
    assert [(row["role"], row["content"]) for row in rows["rows"]] == [("assistant", REPLY)]
    assert rows["turn_in_progress"] is False
    assert rows["totals"] == {"input_tokens": 0, "output_tokens": 0, "cost_microusd": None}
    assert rows["ended_at"] is None


async def test_a_published_changed_wakes_a_read_at_once_while_idle(api, clock, socket_base):
    async with signed_in(api, clock, "sam@example.com") as (sam, browser):
        session_id = await make_session(sam.id, None, ASK, ("assistant", REPLY))
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert (await watch(ws, session_id))["session"]["turn_in_progress"] is False
            await add_row(session_id, "system", {"event": "note"})
            started = time.monotonic()
            await live.changed(session_id)
            rows = await receive_type(ws, "rows", timeout=5)
            assert time.monotonic() - started < 3
    assert [row["content"] for row in rows["rows"]] == [{"event": "note"}]


async def test_given_entries_arrive_without_their_text(api, clock, socket_base):
    said = {
        "entry_id": "6f1c0000-0000-0000-0000-000000000002",
        "version": 3,
        "type": "resolution",
        "title": "Disk full",
        "state": "unreviewed",
        "servers": ["app-1"],
    }
    entry = {**said, "group": "staging", "text": "Remove the old logs.", "note": "No person has checked this entry."}
    given = {"event": "knowledge_given", "reason": None, "nonce": "fedcba9876543210", "entries": [entry]}
    async with signed_in(api, clock, "sam@example.com") as (sam, browser):
        session_id = await make_session(sam.id, None, ASK)
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await watch(ws, session_id)
            await add_row(session_id, "system", given)
            await live.changed(session_id)
            rows = await receive_type(ws, "rows", timeout=5)
            again = await watch(ws, session_id)
    told = {"event": "knowledge_given", "reason": None, "entries": [said]}
    assert [row["content"] for row in rows["rows"]] == [told]
    assert [row["content"] for row in again["rows"]][1:] == [told]


async def test_a_write_up_reaches_the_watcher(api, clock, socket_base):
    async with signed_in(api, clock, "sam@example.com") as (sam, browser):
        # An idle session: the socket reads only when told to, within this test.
        session_id = await make_session(sam.id, None, ASK, ("assistant", REPLY))
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert (await watch(ws, session_id))["session"]["write_ups"] == []

            write_up_id = await make_write_up(session_id)
            await live.changed(session_id)
            running = await receive_type(ws, "rows", timeout=5)

            await as_role(
                "UPDATE agent_write_ups SET state = 'nothing_written', finished_at = now(), input_tokens = 9"
                " WHERE id = :id",
                {"id": write_up_id},
            )
            await live.changed(session_id)
            ended = await receive_type(ws, "rows", timeout=5)

            await live.changed(session_id)
            unchanged = await nothing_for(ws, 1.5)
            again = await watch(ws, session_id)
            await live.changed(session_id)
            unchanged += await nothing_for(ws, 1.5)

            await add_row(session_id, "system", {"event": "note"})
            await live.changed(session_id)
            row = await receive_type(ws, "rows", timeout=5)
    assert running["rows"] == ended["rows"] == []
    assert [(w["id"], w["state"], w["finished_at"]) for w in running["write_ups"]] == [
        (str(write_up_id), "running", None)
    ]
    assert running["totals"]["input_tokens"] == 0
    assert [(w["id"], w["state"]) for w in ended["write_ups"]] == [(str(write_up_id), "nothing_written")]
    assert ended["write_ups"][0]["finished_at"] is not None
    assert ended["totals"]["input_tokens"] == 9
    assert unchanged == []
    assert again["session"]["write_ups"] == ended["write_ups"]
    assert (len(row["rows"]), row["write_ups"]) == (1, ended["write_ups"])


async def test_a_published_text_arrives_then_a_later_row(api, clock, socket_base):
    async with signed_in(api, clock, "sam@example.com") as (sam, browser):
        session_id = await make_session(sam.id, None, ASK)
        client = valkey_client()
        try:
            async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
                await watch(ws, session_id)
                await live.Live(client).text(session_id, "The disk ")
                assert await receive_type(ws, "text") == {"type": "text", "text": "The disk "}
                await add_row(session_id, "assistant", REPLY)
                await live.Live(client).changed(session_id)
                rows = await receive_type(ws, "rows")
        finally:
            await client.aclose()
    assert [row["content"] for row in rows["rows"]] == [REPLY]


async def test_a_proposal_arrives_and_again_after_each_change(api, clock, socket_base):
    group = await make_group("production")
    server = await make_server(group.id, "web-1")
    async with (
        signed_in(api, clock, "sam@example.com") as (sam, browser),
        signed_in(api, clock, "owner@example.com", "owner") as (_, owner),
    ):
        # A turn in progress: the socket reads every second.
        session_id = await make_session(sam.id, None, ASK)
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert (await watch(ws, session_id))["proposals"] == []

            proposal_id = await make_proposal(session_id, server, "uptime")
            proposal = await proposal_of(ws, proposal_id)
            assert proposal["state"] == "waiting"
            assert proposal["steps"][0]["command"] == "uptime"
            assert proposal["reader"]["may_approve"] is False

            edited = await owner.post(f"/api/proposals/{proposal_id}/steps/1/command", json={"command": "uptime -p"})
            assert edited.status_code == 200, edited.text
            proposal = await proposal_of(ws, proposal_id, lambda p: p["steps"][0]["command"] == "uptime -p")
            assert proposal["steps"][0]["servers"][0]["edited_by"] == "owner"

            approved = await owner.post(f"/api/proposals/{proposal_id}/approve", json={"code": None})
            assert approved.status_code == 200, approved.text
            await proposal_of(ws, proposal_id, lambda p: p["state"] == "approved")

            late_id = await make_proposal(session_id, server, "df -h", expires_in="-1 minute")
            assert (await proposal_of(ws, late_id))["state"] == "waiting"
            assert await sweep() == 1
            await proposal_of(ws, late_id, lambda p: p["state"] == "expired")

            # A watch again carries the proposals and the open ones.
            again = await watch(ws, session_id)
    assert [summary["id"] for summary in again["proposals"]] == [str(late_id), str(proposal_id)]
    assert [proposal["id"] for proposal in again["open"]] == [str(proposal_id)]


async def test_a_second_watch_replaces_the_first(api, clock, socket_base):
    async with signed_in(api, clock, "sam@example.com") as (sam, browser):
        first = await make_session(sam.id, None, ASK)
        second = await make_session(sam.id, None, ASK, title="Second")
        client = valkey_client()
        try:
            async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
                await watch(ws, first)
                assert (await watch(ws, second))["session"]["id"] == str(second)
                await add_row(first, "assistant", {"text": "First", "tool_calls": []})
                await live.Live(client).text(first, "first")
                await live.Live(client).changed(first)
                assert await nothing_for(ws, 1.5) == []
                await add_row(second, "assistant", REPLY)
                await live.Live(client).changed(second)
                rows = await receive_type(ws, "rows")
        finally:
            await client.aclose()
    assert [row["content"] for row in rows["rows"]] == [REPLY]


async def test_an_invalid_message_gets_an_error_and_the_socket_stays_open(api, clock, socket_base):
    async with signed_in(api, clock, "sam@example.com") as (sam, browser):
        session_id = await make_session(sam.id, None, ASK)
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            for sent in (
                "not json",
                json.dumps({"type": "watch"}),
                json.dumps({"type": "watch", "session_id": str(session_id), "after": -1}),
                json.dumps({"type": "watch", "session_id": str(session_id), "after": 0, "more": 1}),
                json.dumps({"type": "watch", "session_id": str(session_id), "after": 0, "pad": "x" * 1100}),
            ):
                await ws.send(sent)
                assert await receive(ws) == {"type": "error", "detail": "invalid_message"}
            assert (await watch(ws, session_id))["type"] == "session"


async def test_an_ended_sign_in_session_closes_4401(api, clock, socket_base, monkeypatch):
    monkeypatch.setattr("app.agents.socket.RECHECK_EVERY", 0.2)
    async with signed_in(api, clock, "sam@example.com") as (sam, browser):
        session_id = await make_session(sam.id, None, ASK)
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await watch(ws, session_id)
            async with owner_session() as session:
                await session.execute(text("DELETE FROM auth_sessions WHERE user_id = :id"), {"id": sam.id})
                await session.commit()
            assert await close_code(ws) == 4401
