"""Evidence on /api/agent-sessions: a person attaches text from their own terminal or from logs they may view. It is
stored redacted by the vault door from the secrets allowed on its server, then masked where the secret scan finds
secret-like text; the person's own words are scanned, never redacted."""

import json
from uuid import UUID, uuid4

import pytest
from agents_helpers import make_profile
from auth_helpers import add_grant, events, make_group, make_server, make_user, signed_in
from conftest import owner_session
from executor_helpers import stored_secret
from sqlalchemy import select

from app.agents import queue
from app.agents.models import AgentMessage, AgentSession
from app.core.valkey import valkey_client
from app.remote.models import RemoteSession
from app.vault.door import VaultDoor, use_door

SESSIONS = "/api/agent-sessions"
VALUE = "Zq7mWp4kRt9vLx"
SAID = f"login ok {VALUE}\npassword=hunter2hunter2\n"
REPLY = {"text": "Seen.", "tool_calls": []}


@pytest.fixture(autouse=True)
async def empty_queue():
    client = valkey_client()
    await client.delete(queue.QUEUE)
    yield
    await client.delete(queue.QUEUE)
    await client.aclose()


@pytest.fixture
async def place():
    """A group, its server web-1 with the secret DB_PASS allowed on it, and an agent profile."""
    group = await make_group("evidence")
    server = await make_server(group.id, "web-1")
    await stored_secret("DB_PASS", VALUE.encode(), server_id=server.id, group_id=group.id)
    return group, server, await make_profile()


async def terminal_session(user_id: UUID, server, protocol: str = "ssh") -> UUID:
    """A remote session of the person on the server, as the terminal would have written it."""
    session_id = uuid4()
    async with owner_session() as session:
        session.add(
            RemoteSession(
                id=session_id,
                protocol=protocol,
                user_id=user_id,
                server_id=server.id,
                server_name=server.name,
                server_group_id=server.server_group_id,
                account="ops",
            )
        )
        await session.commit()
    return session_id


def terminal(remote_session_id, text: str = SAID) -> dict:
    return {"kind": "terminal", "remote_session_id": str(remote_session_id), "text": text}


def logs(server_id, text: str = SAID) -> dict:
    return {"kind": "logs", "server_id": str(server_id), "label": "web-1 /var/log/syslog", "text": text}


def start_body(profile_id, evidence: list[dict], message: str = "What do you make of this?") -> dict:
    return {"agent_profile_id": str(profile_id), "message": message, "evidence": evidence}


async def stored_sessions() -> list[AgentSession]:
    async with owner_session() as session:
        return list((await session.scalars(select(AgentSession))).all())


async def user_rows(session_id) -> list[AgentMessage]:
    async with owner_session() as session:
        query = select(AgentMessage).where(
            AgentMessage.session_id == UUID(str(session_id)), AgentMessage.role == "user"
        )
        return list((await session.scalars(query.order_by(AgentMessage.seq))).all())


async def replied(session_id) -> None:
    async with owner_session() as session:
        session.add(AgentMessage(session_id=UUID(str(session_id)), role="assistant", content=REPLY))
        await session.commit()


async def test_a_terminal_piece_is_stored_redacted_and_masked(api, clock, place):
    group, server, profile = place
    async with signed_in(api, clock, "op@example.com") as (user, client):
        await add_grant(user.id, group.id, role="operator")
        remote = await terminal_session(user.id, server)
        started = await client.post(SESSIONS, json=start_body(profile, [terminal(remote)]))

    assert started.status_code == 200, started.text
    (row,) = await user_rows(started.json()["id"])
    (piece,) = row.content["evidence"]
    assert row.content["text"] == "What do you make of this?"
    assert piece["text"] == "login ok [REDACTED:DB_PASS]\npassword=[SECRET-LIKE]\n"
    assert VALUE not in json.dumps(row.content) and "hunter2hunter2" not in json.dumps(row.content)
    assert (piece["kind"], piece["server_id"], piece["server"], piece["label"]) == (
        "terminal",
        str(server.id),
        "web-1",
        "Terminal as ops",
    )
    assert (piece["lines"], piece["redacted"], piece["masked"]) == (2, 1, 1)
    assert len(piece["nonce"]) == 16

    (answered,) = started.json()["messages"]
    assert answered["content"]["evidence"] == [{k: v for k, v in piece.items() if k != "nonce"}]

    (event,) = await events("agent_session.started")
    assert event.result_detail["evidence"] == [
        {
            "kind": "terminal",
            "server_id": str(server.id),
            "server": "web-1",
            "bytes": len(SAID.encode()),
            "lines": 2,
            "markers": 1,
            "masked": 1,
        }
    ]
    assert "hunter2" not in json.dumps(event.result_detail) and VALUE not in json.dumps(event.result_detail)


async def test_a_logs_piece_from_a_server_the_person_may_view_logs_of_is_sent(api, clock, place):
    group, server, profile = place
    async with signed_in(api, clock, "op@example.com") as (user, client):
        await add_grant(user.id, group.id, role="operator")
        session_id = (await client.post(SESSIONS, json=start_body(profile, []))).json()["id"]
        await replied(session_id)
        sent = await client.post(
            f"{SESSIONS}/{session_id}/messages", json={"message": "And these lines?", "evidence": [logs(server.id)]}
        )

    assert sent.status_code == 200, sent.text
    first, second = await user_rows(session_id)
    assert "evidence" not in first.content
    (piece,) = second.content["evidence"]
    assert (piece["kind"], piece["label"], piece["redacted"], piece["masked"]) == (
        "logs",
        "web-1 /var/log/syslog",
        1,
        1,
    )
    (event,) = await events("agent_session.message_sent")
    assert [p["kind"] for p in event.result_detail["evidence"]] == ["logs"]
    (started,) = await events("agent_session.started")
    assert "evidence" not in started.result_detail


@pytest.mark.parametrize(
    "case", ["no_view_logs", "others_terminal", "rdp_session", "unknown_server", "no_connect_ssh_any_more"]
)
async def test_evidence_the_person_may_not_send_is_not_found(api, clock, place, case):
    group, server, profile = place
    other, _ = await make_user(email="other@example.com", name="other")
    async with signed_in(api, clock, "op@example.com") as (user, client):
        await add_grant(
            user.id,
            group.id,
            role="operator",
            view_logs=case != "no_view_logs",
            connect_ssh=case != "no_connect_ssh_any_more",
        )
        if case == "no_connect_ssh_any_more":
            evidence = terminal(await terminal_session(user.id, server))
        elif case == "others_terminal":
            evidence = terminal(await terminal_session(other.id, server))
        elif case == "rdp_session":
            evidence = terminal(await terminal_session(user.id, server, protocol="rdp"))
        else:
            evidence = logs(server.id if case == "no_view_logs" else uuid4())
        started = await client.post(SESSIONS, json=start_body(profile, [evidence]))

    assert (started.status_code, started.json()) == (404, {"detail": "not_found"})
    assert await stored_sessions() == []
    assert await events("agent_session.started") == []


async def test_a_logs_label_is_masked_where_it_looks_like_a_secret(api, clock, place):
    group, server, profile = place
    async with signed_in(api, clock, "op@example.com") as (user, client):
        await add_grant(user.id, group.id, role="operator")
        piece = logs(server.id) | {"label": "web-1 password=hunter2hunter2"}
        started = await client.post(SESSIONS, json=start_body(profile, [piece]))

    assert started.status_code == 200, started.text
    (row,) = await user_rows(started.json()["id"])
    (stored,) = row.content["evidence"]
    assert stored["label"] == "web-1 password=[SECRET-LIKE]"
    assert stored["masked"] == 2


async def test_five_pieces_of_one_server_are_all_redacted(api, clock, place):
    group, server, profile = place
    async with signed_in(api, clock, "op@example.com") as (user, client):
        await add_grant(user.id, group.id, role="operator")
        pieces = [logs(server.id) | {"label": f"part {n} {VALUE}"} for n in range(5)]
        started = await client.post(SESSIONS, json=start_body(profile, pieces))

    assert started.status_code == 200, started.text
    (row,) = await user_rows(started.json()["id"])
    stored = row.content["evidence"]
    assert [piece["label"] for piece in stored] == [f"part {n} [REDACTED:DB_PASS]" for n in range(5)]
    assert all(piece["text"] == "login ok [REDACTED:DB_PASS]\npassword=[SECRET-LIKE]\n" for piece in stored)
    assert VALUE not in json.dumps(row.content)


async def test_a_terminal_session_whose_server_is_gone_is_not_found(api, clock, place):
    group, server, profile = place
    async with signed_in(api, clock, "op@example.com") as (user, client):
        await add_grant(user.id, group.id, role="operator")
        remote = await terminal_session(user.id, server)
        async with owner_session() as session:
            await session.execute(
                RemoteSession.__table__.update().where(RemoteSession.id == remote).values(server_id=None)
            )
            await session.commit()
        started = await client.post(SESSIONS, json=start_body(profile, [terminal(remote)]))

    assert (started.status_code, started.json()) == (404, {"detail": "not_found"})
    assert await stored_sessions() == []


@pytest.mark.parametrize(
    "text",
    ["line\n" * 201, "é" * 32_769],
    ids=["201-lines", "over-64-KiB"],
)
async def test_a_piece_over_the_limits_is_too_large(api, clock, place, text):
    _, server, profile = place
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        started = await client.post(SESSIONS, json=start_body(profile, [logs(server.id, text)]))

    assert (started.status_code, started.json()) == (422, {"detail": "too_large"})
    assert await stored_sessions() == []


async def test_200_lines_under_64_KiB_fit(api, clock, place):
    _, server, profile = place
    fits = ("x" * 326 + "\n") * 200
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        started = await client.post(SESSIONS, json=start_body(profile, [logs(server.id, fits)]))

    assert started.status_code == 200, started.text


async def test_six_pieces_are_refused(api, clock, place):
    _, server, profile = place
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        started = await client.post(SESSIONS, json=start_body(profile, [logs(server.id)] * 6))

    assert started.status_code == 422, started.text
    assert "hunter2" not in started.text
    assert await stored_sessions() == []


async def test_the_door_down_refuses_the_message_and_stores_nothing(api, clock, place):
    _, server, profile = place
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        use_door(VaultDoor("http://127.0.0.1:9", "t"))
        started = await client.post(SESSIONS, json=start_body(profile, [logs(server.id)]))
        plain = await client.post(SESSIONS, json=start_body(profile, []))

    assert (started.status_code, started.json()) == (503, {"detail": "redaction_unavailable"})
    # A message without evidence never asks the door.
    assert plain.status_code == 200, plain.text
    assert [s.id for s in await stored_sessions()] == [UUID(plain.json()["id"])]
    assert len(await events("agent_session.started")) == 1


async def test_the_scan_of_the_message_comes_before_the_door(api, clock, place):
    _, server, profile = place
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        use_door(VaultDoor("http://127.0.0.1:9", "t"))
        started = await client.post(
            SESSIONS, json=start_body(profile, [logs(server.id)], message="password=hunter2hunter2")
        )

    assert started.status_code == 422, started.text
    assert started.json()["detail"]["reason"] == "secret_like"


async def test_the_person_s_own_words_are_not_redacted(api, clock, place):
    _, server, profile = place
    message = f"Is {VALUE} the password in use?"
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        started = await client.post(SESSIONS, json=start_body(profile, [logs(server.id)], message=message))

    assert started.status_code == 200, started.text
    (row,) = await user_rows(started.json()["id"])
    assert row.content["text"] == message
    assert row.content["evidence"][0]["text"] == "login ok [REDACTED:DB_PASS]\npassword=[SECRET-LIKE]\n"
