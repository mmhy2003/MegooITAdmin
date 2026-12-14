import asyncio
import json
from datetime import UTC, datetime, timedelta
from email import message_from_string
from uuid import UUID

import pytest
from sqlalchemy import select

from alerts_helpers import make_channel, set_email
from app.approvals.models import Approval
from app.core.config import Settings, get_settings
from app.core.db import SessionLocal
from app.executor.files import canonical
from app.notify import sender as sender_module
from app.notify.models import NotificationDelivery, ProposalDispatch
from app.notify.sender import KEEP, Sender, matches_proposal, proposal_recipients
from approvals_helpers import as_role, decide, make_approval, make_tool_call
from auth_helpers import add_grant, make_group, make_server, make_user
from conftest import owner_session
from sinks import HttpSink, SmtpSink

pytestmark = pytest.mark.usefixtures("clean_alerts", "vault_door")

LEAK = "LEAKMARK-7f3a"
SETTINGS = ("off", "all", "change", "destructive")
CLASSES = ("server_read", "change", "destructive")
MATCHES = {
    "off": set(),
    "all": {"server_read", "change", "destructive"},
    "change": {"change", "destructive"},
    "destructive": {"destructive"},
}


class Clock:
    # Approvals expire by the database's time, so the clock starts at the real time.
    def __init__(self) -> None:
        self.now = datetime.now(UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> None:
        self.now += timedelta(**delta)


@pytest.fixture
def fake_clock() -> Clock:
    return Clock()


@pytest.fixture
def settings() -> Settings:
    return get_settings().model_copy(update={"webhook_allow_http": True})


@pytest.fixture
async def sink():
    async with HttpSink() as http:
        yield http


@pytest.fixture
async def group():
    return await make_group("Production")


@pytest.fixture
async def web(group):
    return await make_server(group.id, "web-1")


def make_sender(fake_clock, settings) -> Sender:
    return Sender(SessionLocal, settings=settings, clock=fake_clock)


async def person(email: str, platform_role: str | None = None, *, name: str | None = None, disabled=False) -> UUID:
    user, _ = await make_user(
        email=email, name=name or email.split("@")[0], platform_role=platform_role, enrolled=False, disabled=disabled
    )
    return user.id


async def propose(
    user_id: UUID,
    servers: list,
    *,
    risk_class: str = "change",
    expires_in: str = "15 minutes",
    command: str = "systemctl restart nginx",
) -> UUID:
    """A waiting proposal of a new agent session of the person, with one approval per server."""
    tool_call_id = await make_tool_call(user_id, risk_class)
    for server in servers:
        await make_approval(
            tool_call_id, server.id, command, risk_class=risk_class, server_name=server.name, expires_in=expires_in
        )
    return tool_call_id


async def deliveries() -> list[NotificationDelivery]:
    async with owner_session() as session:
        query = select(NotificationDelivery).order_by(NotificationDelivery.created_at, NotificationDelivery.id)
        return list((await session.scalars(query)).all())


async def marks() -> set[UUID]:
    async with owner_session() as session:
        return set((await session.scalars(select(ProposalDispatch.tool_call_id))).all())


async def set_own_session(group_id: UUID, allowed: bool) -> None:
    await as_role(
        "UPDATE server_groups SET own_session_approvals = :own WHERE id = :id", {"id": group_id, "own": allowed}
    )


async def set_app_url(url: str | None) -> None:
    await as_role("UPDATE notification_settings SET app_url = :url", {"url": url})


async def live_rows(tool_call_id: UUID) -> list[Approval]:
    async with owner_session() as session:
        query = select(Approval).where(Approval.tool_call_id == tool_call_id, Approval.state != "replaced")
        return list((await session.scalars(query)).all())


def smtp_email(smtp, **fields):
    return set_email(
        enabled=True, host="127.0.0.1", port=smtp.port, security="none", from_address="alerts@example.com", **fields
    )


@pytest.mark.parametrize("setting", SETTINGS)
@pytest.mark.parametrize("risk_class", CLASSES)
async def test_the_four_settings_against_the_three_risk_classes(setting, risk_class, web, sink, fake_clock, settings):
    assert matches_proposal(setting, risk_class) == (risk_class in MATCHES[setting])
    channel = await make_channel("webhook_json", {"url": f"{sink.url}/hook"}, proposal_notices=setting)
    await set_email(
        enabled=True, host="127.0.0.1", port=1, security="none", from_address="a@example.com", proposal_notices=setting
    )
    sam = await person("sam@example.com")
    proposal = await propose(sam, [web], risk_class=risk_class)

    assert await make_sender(fake_clock, settings).dispatch_proposals() == 1

    expected = {(proposal, channel.id), (proposal, None)} if risk_class in MATCHES[setting] else set()
    rows = await deliveries()
    assert {(row.proposal_id, row.channel_id) for row in rows} == expected
    assert all(row.event_id is None and row.state == "pending" and row.attempts == 0 for row in rows)
    assert all(row.next_attempt_at == fake_clock.now for row in rows)
    assert await marks() == {proposal}


async def test_the_strictest_live_row_decides_the_match(group, web, sink, fake_clock, settings):
    db = await make_server(group.id, "db-1")
    channel = await make_channel("webhook_json", {"url": f"{sink.url}/hook"}, proposal_notices="destructive")
    sam = await person("sam@example.com")
    proposal = await make_tool_call(sam, "change")
    await make_approval(proposal, web.id, "ls", risk_class="change", server_name="web-1")
    await make_approval(proposal, db.id, "rm -rf /tmp/x", risk_class="destructive", server_name="db-1", step=2)

    await make_sender(fake_clock, settings).dispatch_proposals()

    assert [(row.proposal_id, row.channel_id) for row in await deliveries()] == [(proposal, channel.id)]


async def test_existing_channels_and_email_send_nothing_by_default(web, sink, fake_clock, settings):
    await make_channel("webhook_json", {"url": f"{sink.url}/hook"})
    await set_email(enabled=True, host="127.0.0.1", port=1, security="none", from_address="a@example.com")
    proposal = await propose(await person("sam@example.com"), [web], risk_class="destructive")
    sender = make_sender(fake_clock, settings)

    assert await sender.dispatch_proposals() == 1
    assert await sender.send_due() == 0

    assert await deliveries() == [] and sink.received == []
    assert await marks() == {proposal}


async def test_a_disabled_channel_gets_nothing(web, sink, fake_clock, settings):
    await make_channel("webhook_json", {"url": f"{sink.url}/hook"}, proposal_notices="all", enabled=False)
    await propose(await person("sam@example.com"), [web])

    await make_sender(fake_clock, settings).dispatch_proposals()

    assert await deliveries() == []


async def test_one_notice_per_proposal_with_two_senders(group, web, sink, fake_clock, settings):
    db = await make_server(group.id, "db-1")
    channels = [
        await make_channel("webhook_json", {"url": f"{sink.url}/{name}"}, proposal_notices="all")
        for name in ("one", "two")
    ]
    sam = await person("sam@example.com")
    proposals = [await propose(sam, [web]), await propose(sam, [db])]
    first, second = make_sender(fake_clock, settings), make_sender(fake_clock, settings)

    dispatched = await asyncio.gather(first.dispatch_proposals(), second.dispatch_proposals())
    sent = await asyncio.gather(first.send_due(), second.send_due())

    assert sum(dispatched) == 2
    assert sum(sent) == 4
    pairs = [(row.proposal_id, row.channel_id) for row in await deliveries()]
    assert sorted(pairs, key=str) == sorted(
        [(proposal, channel.id) for proposal in proposals for channel in channels], key=str
    )
    posts = [(post["path"], json.loads(post["body"])["proposal"]["id"]) for post in sink.received]
    assert len(posts) == len(set(posts)) == 4


async def test_an_edit_or_a_first_approval_sends_no_second_notice(group, web, sink, fake_clock, settings):
    db = await make_server(group.id, "db-1")
    await make_channel("webhook_json", {"url": f"{sink.url}/hook"}, proposal_notices="all")
    sam, ada = await person("sam@example.com"), await person("ada@example.com", "owner")
    edited, half_approved = await propose(sam, [web]), await propose(sam, [db])
    sender = make_sender(fake_clock, settings)
    assert await sender.dispatch_proposals() == 2
    assert await sender.send_due() == 2

    [old] = await live_rows(edited)
    await decide(old.id, "replaced", ada)
    await make_approval(edited, web.id, "systemctl reload nginx", server_name="web-1", replaces_id=old.id,
                        edited_by_id=ada)
    await as_role(
        "UPDATE approvals SET approver_id = :ada, approved_at = now() WHERE tool_call_id = :id",
        {"ada": ada, "id": half_approved},
    )

    assert await sender.dispatch_proposals() == 0
    assert await sender.send_due() == 0
    assert len(await deliveries()) == 2 and len(sink.received) == 2


async def test_email_goes_to_the_approvers_only(group, web, fake_clock, settings):
    other = await make_group("Staging")
    await person("owner@example.com", "owner")
    await person("gone-owner@example.com", "owner", disabled=True)
    await person("auditor@example.com", "auditor")
    for email, group_id, role, disabled in [
        ("admin@example.com", group.id, "admin", False),
        ("operator@example.com", group.id, "operator", False),
        ("elsewhere@example.com", other.id, "admin", False),
        ("gone-admin@example.com", group.id, "admin", True),
    ]:
        await add_grant(await person(email, disabled=disabled), group_id, role)
    sam = await person("sam@example.com")
    await add_grant(sam, group.id, "operator")
    await propose(sam, [web])
    expected = ["admin@example.com", "owner@example.com"]

    async with SmtpSink() as smtp:
        await smtp_email(smtp, proposal_notices="all", extra_addresses=["pager@example.com"])
        sender = make_sender(fake_clock, settings)
        await sender.dispatch_proposals()
        assert await sender.send_due() == 1

    [mail] = smtp.mail
    assert mail["to"] == expected
    [row] = await deliveries()
    assert row.channel_id is None and row.state == "delivered"


async def test_the_sessions_person_gets_no_email_where_own_session_approvals_are_off(group, web, fake_clock, settings):
    ada = await person("ada@example.com")
    await add_grant(ada, group.id, "admin")
    await person("owner@example.com", "owner")
    await propose(ada, [web])

    async with SessionLocal() as db:
        assert await proposal_recipients(db, group.id, ada, True) == ["ada@example.com", "owner@example.com"]
        assert await proposal_recipients(db, group.id, ada, False) == ["owner@example.com"]

    await set_own_session(group.id, False)
    async with SmtpSink() as smtp:
        await smtp_email(smtp, proposal_notices="all")
        sender = make_sender(fake_clock, settings)
        await sender.dispatch_proposals()
        await sender.send_due()
        await set_own_session(group.id, True)
        await propose(ada, [web])
        await sender.dispatch_proposals()
        await sender.send_due()

    assert [mail["to"] for mail in smtp.mail] == [["owner@example.com"], ["ada@example.com", "owner@example.com"]]


async def test_a_lapsed_proposal_or_one_with_a_removed_server_is_marked_without_deliveries(
    group, web, sink, fake_clock, settings
):
    gone = await make_server(group.id, "gone-1")
    await make_channel("webhook_json", {"url": f"{sink.url}/hook"}, proposal_notices="all")
    sam = await person("sam@example.com")
    lapsed = await propose(sam, [web], expires_in="-1 minute")
    removed = await propose(sam, [web, gone])
    await as_role("DELETE FROM servers WHERE id = :id", {"id": gone.id})

    assert await make_sender(fake_clock, settings).dispatch_proposals() == 2

    assert await deliveries() == []
    assert await marks() == {lapsed, removed}


async def test_a_decided_proposal_is_not_dispatched(web, sink, fake_clock, settings):
    await make_channel("webhook_json", {"url": f"{sink.url}/hook"}, proposal_notices="all")
    sam, ada = await person("sam@example.com"), await person("ada@example.com", "owner")
    proposal = await propose(sam, [web])
    [row] = await live_rows(proposal)
    await decide(row.id, "rejected", ada)

    assert await make_sender(fake_clock, settings).dispatch_proposals() == 0
    assert await deliveries() == [] and await marks() == set()


async def test_a_proposal_decided_before_its_delivery_drops_it(group, web, sink, fake_clock, settings):
    db = await make_server(group.id, "db-1")
    await make_channel("webhook_json", {"url": f"{sink.url}/hook"}, proposal_notices="all")
    sam, ada = await person("sam@example.com"), await person("ada@example.com", "owner")
    tried = await propose(sam, [web])
    sender = make_sender(fake_clock, settings)
    await sender.dispatch_proposals()
    sink.respond_with(500)
    assert await sender.send_due() == 1
    never_tried = await propose(sam, [db])
    await sender.dispatch_proposals()

    for proposal in (tried, never_tried):
        [row] = await live_rows(proposal)
        await decide(row.id, "rejected", ada)
    sink.respond_with(204)
    fake_clock.advance(seconds=30)
    assert await sender.send_due() == 2

    [row] = await deliveries()
    assert (row.proposal_id, row.state, row.attempts, row.last_error) == (tried, "failed", 1, "http_status")
    assert len(sink.received) == 1


async def test_no_recipient_left_deletes_the_email_delivery(group, web, fake_clock, settings):
    sam = await person("sam@example.com")
    await add_grant(sam, group.id, "operator")
    await propose(sam, [web])

    async with SmtpSink() as smtp:
        await smtp_email(smtp, proposal_notices="all")
        sender = make_sender(fake_clock, settings)
        await sender.dispatch_proposals()
        assert len(await deliveries()) == 1
        assert await sender.send_due() == 1

    assert await deliveries() == [] and smtp.mail == []


@pytest.mark.parametrize("app_url", [None, "https://admin.example.com"])
async def test_the_texts_reach_slack_json_and_email_with_and_without_an_app_address(
    app_url, group, web, sink, fake_clock, settings
):
    await set_app_url(app_url)
    await make_channel("webhook_slack", {"url": f"{sink.url}/slack"}, proposal_notices="all")
    await make_channel("webhook_json", {"url": f"{sink.url}/json"}, proposal_notices="all")
    await person("owner@example.com", "owner")
    sara = await person("sara@example.com", name="Sara Ali")
    proposal = await propose(sara, [web])
    [row] = await live_rows(proposal)
    expires = row.expires_at.astimezone(UTC)
    link = f" {app_url}/approvals?proposal={proposal}" if app_url else ""
    text = f"Proposal waiting: Change, 1 step on web-1 (Production), for Sara Ali. Expires {expires:%H:%M} UTC.{link}"

    async with SmtpSink() as smtp:
        await smtp_email(smtp, proposal_notices="all")
        sender = make_sender(fake_clock, settings)
        await sender.dispatch_proposals()
        assert await sender.send_due() == 3

    by_path = {post["path"]: json.loads(post["body"]) for post in sink.received}
    assert by_path["/slack"] == {"text": text}
    generic = by_path["/json"]
    assert generic["event"] == "proposal_waiting" and generic["text"] == text
    assert generic["proposal"]["id"] == str(proposal) and generic["proposal"]["for"] == "Sara Ali"
    assert generic["proposal"].get("url") == (f"{app_url}/approvals?proposal={proposal}" if app_url else None)
    [mail] = smtp.mail
    message = message_from_string(mail["data"])
    assert message["Subject"] == "[Change] Proposal waiting: web-1 (Production)"
    body = message.get_payload(decode=True).decode()
    opener = f"Open: {app_url}/approvals?proposal={proposal}" if app_url else "Open: the Approvals page of MegooITAdmin"
    assert "For: Sara Ali" in body and opener in body
    assert all(row.state == "delivered" for row in await deliveries())


async def test_a_proposal_notice_never_carries_its_command_path_or_reasons(group, web, sink, fake_clock, settings):
    db = await make_server(group.id, "db-1")
    await make_channel("webhook_json", {"url": f"{sink.url}/json"}, proposal_notices="all")
    await make_channel("webhook_slack", {"url": f"{sink.url}/slack"}, proposal_notices="all")
    await person("owner@example.com", "owner")
    sam = await person("sam@example.com")
    proposal = await make_tool_call(sam, "destructive")
    await as_role(
        "UPDATE tool_calls SET arguments = CAST(:arguments AS jsonb) WHERE id = :id",
        {
            "id": proposal,
            "arguments": json.dumps(
                {
                    "command": f"rm -rf /srv/{LEAK}",
                    "reason": f"reason {LEAK}",
                    "expected_effect": f"effect {LEAK}",
                    "undo": f"undo {LEAK}",
                }
            ),
        },
    )
    await make_approval(proposal, web.id, f"rm -rf /srv/{LEAK}", risk_class="destructive", server_name="web-1")
    write = canonical(f"/etc/{LEAK}.conf", True, content="x=1\n")
    await make_approval(proposal, db.id, write, kind="file_write", server_name="db-1", step=2)

    async with SmtpSink() as smtp:
        await smtp_email(smtp, proposal_notices="all")
        sender = make_sender(fake_clock, settings)
        await sender.dispatch_proposals()
        assert await sender.send_due() == 3

    assert len(sink.received) == 2 and len(smtp.mail) == 1
    assert all(LEAK not in post["body"] for post in sink.received)
    assert LEAK not in smtp.mail[0]["data"]
    assert "2 steps on web-1, db-1" in json.loads(sink.received[0]["body"])["text"]


async def test_prune_deletes_old_dispatch_marks(web, fake_clock, settings):
    sam = await person("sam@example.com")
    old = await propose(sam, [web])
    sender = make_sender(fake_clock, settings)
    await sender.dispatch_proposals()
    fake_clock.advance(days=1)
    recent = await propose(sam, [web])
    await sender.dispatch_proposals()
    assert await marks() == {old, recent}

    fake_clock.advance(days=KEEP.days - 1)
    await sender.prune()
    assert await marks() == {old, recent}
    fake_clock.advance(seconds=1)
    await sender.prune()
    assert await marks() == {recent}


async def test_run_dispatches_proposals_too(web, sink, fake_clock, settings, monkeypatch):
    await make_channel("webhook_json", {"url": f"{sink.url}/hook"}, proposal_notices="all")
    await propose(await person("sam@example.com"), [web])
    sender = make_sender(fake_clock, settings)
    monkeypatch.setattr(sender_module, "EVERY", 0.01)

    task = asyncio.create_task(sender.run())
    try:
        async with asyncio.timeout(5):
            while not sink.received:
                await asyncio.sleep(0.01)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert json.loads(sink.received[0]["body"])["event"] == "proposal_waiting"
