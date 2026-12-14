"""The inbox's hint channel: the API and the sweeper say "look now" on Valkey after each commit that changes a
proposal, and a failed publish changes nothing else."""

import json
import logging
from contextlib import AsyncExitStack, asynccontextmanager
from uuid import UUID

import pytest
from approvals_helpers import as_role, make_approval, make_tool_call
from auth_helpers import add_grant, make_group, make_server, make_user, other_client, sign_in
from conftest import owner_session
from sqlalchemy import select

from app.approvals import inbox_live
from app.approvals.models import Approval
from app.approvals.sweeper import sweep
from app.core.config import get_settings
from app.core.valkey import valkey_client


@pytest.fixture
async def client():
    client = valkey_client()
    yield client
    await client.aclose()


async def test_changed_publishes_the_hint(client):
    pubsub = client.pubsub()
    await pubsub.subscribe(inbox_live.CHANNEL)
    await pubsub.get_message(timeout=1.0)  # the subscribe confirmation
    try:
        await inbox_live.changed()
        message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
    finally:
        await pubsub.aclose()
    assert message is not None
    assert message["data"] == b'{"v":1,"type":"changed"}'
    assert inbox_live.decode(message["data"]) == inbox_live.InboxHint(v=1, type="changed")


async def test_changed_without_valkey_logs_and_returns(caplog):
    settings = get_settings().model_copy(update={"valkey_url": None})
    with caplog.at_level(logging.WARNING, logger="app.approvals.inbox_live"):
        await inbox_live.changed(settings)
    assert [record.getMessage() for record in caplog.records] == ["approvals live: publish failed (RuntimeError)"]


@pytest.mark.parametrize(
    "data",
    [
        b"not json",
        b'{"v":2,"type":"changed"}',
        b'{"v":1,"type":"text"}',
        b'{"v":1,"type":"changed","proposal":"secret"}',
    ],
)
def test_decode_drops_a_message_that_does_not_fit(data, caplog):
    with caplog.at_level(logging.WARNING, logger="app.approvals.inbox_live"):
        assert inbox_live.decode(data) is None
    assert [record.getMessage() for record in caplog.records] == ["approvals live: dropped a message that does not fit"]


@asynccontextmanager
async def person(api, clock, email: str):
    """A signed-in browser of a new enrolled account named after the email: the account and the browser."""
    user, secret = await make_user(email=email, name=email.split("@")[0], platform_role=None)
    async with other_client(api) as browser:
        await sign_in(browser, clock, secret, email=email)
        yield user, browser


async def make_proposal(user_id: UUID, servers: list, commands: list[str]) -> UUID:
    """A run_command tool call of a new agent session of the person, one change step per command on every server."""
    tool_call_id = await make_tool_call(user_id)
    arguments = {"servers": [server.name for server in servers], "steps": commands}
    await as_role(
        "UPDATE tool_calls SET arguments = CAST(:arguments AS jsonb) WHERE id = :id",
        {"id": tool_call_id, "arguments": json.dumps(arguments)},
    )
    for number, command in enumerate(commands, start=1):
        for server in servers:
            await make_approval(tool_call_id, server.id, command, step=number, server_name=server.name)
    return tool_call_id


async def setup(api, clock, stack: AsyncExitStack):
    """A group with one server, an Admin of it signed in, and the agent's person."""
    group = await make_group("production")
    server = await make_server(group.id, "web-1")
    ada, browser = await stack.enter_async_context(person(api, clock, "ada@example.com"))
    await add_grant(ada.id, group.id, "admin")
    sam, _ = await make_user(email="sam@example.com", name="sam", platform_role=None)
    return server, browser, sam


class Recorder:
    """Stands in for inbox_live.changed: when called, it reads the states of the approval rows from a session of its
    own, so it sees only what was committed."""

    def __init__(self) -> None:
        self.seen: list[dict[str, str]] = []

    async def __call__(self, settings=None) -> None:
        async with owner_session() as session:
            rows = (await session.scalars(select(Approval))).all()
        self.seen.append({row.command: row.state for row in rows})


async def test_approve_edit_and_reject_publish_after_the_commit(api, clock, monkeypatch):
    recorder = Recorder()
    monkeypatch.setattr("app.approvals.router.inbox_live.changed", recorder)
    async with AsyncExitStack() as stack:
        server, browser, sam = await setup(api, clock, stack)
        approved = await make_proposal(sam.id, [server], ["uptime"])
        edited = await make_proposal(sam.id, [server], ["df -h"])
        rejected = await make_proposal(sam.id, [server], ["free -m"])

        response = await browser.post(f"/api/proposals/{approved}/approve", json={"code": None})
        assert response.status_code == 200, response.text
        assert recorder.seen == [{"uptime": "approved", "df -h": "pending", "free -m": "pending"}]

        response = await browser.post(f"/api/proposals/{edited}/steps/1/command", json={"command": "df -hT"})
        assert response.status_code == 200, response.text
        assert recorder.seen[1] == {
            "uptime": "approved",
            "df -h": "replaced",
            "df -hT": "pending",
            "free -m": "pending",
        }

        response = await browser.post(f"/api/proposals/{rejected}/reject", json={"reason": "Not now"})
        assert response.status_code == 200, response.text
        assert len(recorder.seen) == 3
        assert recorder.seen[2]["free -m"] == "rejected"


async def test_a_refused_approval_publishes_nothing(api, clock, monkeypatch):
    recorder = Recorder()
    monkeypatch.setattr("app.approvals.router.inbox_live.changed", recorder)
    async with AsyncExitStack() as stack:
        server, browser, sam = await setup(api, clock, stack)
        tool_call_id = await make_proposal(sam.id, [server], ["uptime"])
        await as_role(
            "UPDATE approvals SET state = 'rejected', rejected_by_id = :by, reason = 'Not now', decided_at = now()"
            " WHERE tool_call_id = :id",
            {"id": tool_call_id, "by": sam.id},
        )

        response = await browser.post(f"/api/proposals/{tool_call_id}/approve", json={"code": None})
        assert (response.status_code, response.json()) == (409, {"detail": "already_decided"})
        response = await browser.post(f"/api/proposals/{tool_call_id}/steps/1/command", json={"command": "rm -rf /"})
        assert (response.status_code, response.json()) == (409, {"detail": "already_decided"})
    assert recorder.seen == []


async def test_the_sweeper_publishes_only_when_it_expired_rows(clean_auth, monkeypatch):
    recorder = Recorder()
    monkeypatch.setattr("app.approvals.sweeper.inbox_live.changed", recorder)
    group = await make_group("production")
    server = await make_server(group.id, "web-1")
    tool_call_id = await make_tool_call(await make_user_id("sam@example.com"))
    await make_approval(tool_call_id, server.id, "uptime", server_name="web-1", expires_in="-1 minute")

    assert await sweep() == 1
    assert recorder.seen == [{"uptime": "expired"}]
    assert await sweep() == 0
    assert len(recorder.seen) == 1


async def make_user_id(email: str) -> UUID:
    user, _ = await make_user(email=email, name=email.split("@")[0], platform_role=None)
    return user.id


async def test_a_failed_publish_fails_nothing(api, clock, monkeypatch, caplog):
    def broken(settings=None):
        raise OSError("valkey://user:secret@valkey:6379/0 is down")

    monkeypatch.setattr("app.approvals.inbox_live.valkey_client", broken)
    with caplog.at_level(logging.WARNING, logger="app.approvals.inbox_live"):
        await inbox_live.changed()
        async with AsyncExitStack() as stack:
            server, browser, sam = await setup(api, clock, stack)
            tool_call_id = await make_proposal(sam.id, [server], ["uptime"])
            response = await browser.post(f"/api/proposals/{tool_call_id}/approve", json={"code": None})
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "approved"
    messages = [record.getMessage() for record in caplog.records if record.name == "app.approvals.inbox_live"]
    assert messages == ["approvals live: publish failed (OSError)"] * 2
