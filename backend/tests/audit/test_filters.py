from typing import Any
from uuid import UUID, uuid4

import pytest
from audit_helpers import as_reader, put_event
from auth_helpers import make_group, make_server
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import delete

from app.access.permissions import PlatformRole
from app.audit import Actor, Person, Result, RiskClass, Source, Target
from app.audit.reading import Filters, page
from app.core.db import SessionLocal
from app.inventory.models import ServerTag

# Fixed, not uuid4(): they name the parametrized tests, which every xdist worker must collect alike.
ME, OTHER = UUID("00000000-0000-4000-8000-000000000001"), UUID("00000000-0000-4000-8000-000000000002")
SERVER, GROUP = UUID("00000000-0000-4000-8000-000000000003"), UUID("00000000-0000-4000-8000-000000000004")
AGENT_SESSION = UUID("00000000-0000-4000-8000-000000000005")
REMOTE_SESSION = UUID("00000000-0000-4000-8000-000000000006")
AUDITOR = as_reader(uuid4(), PlatformRole.AUDITOR)


async def put_events() -> dict[str, int]:
    """One event for each thing a filter tells apart, by name: their seqs."""
    bob = Actor.human(OTHER, "Bob")
    rows = {
        "mine": await put_event(
            actor=Actor.human(ME, "Me"),
            target=Target(type="server", id=str(SERVER), name="web-01"),
            risk_class=RiskClass.CHANGE,
            source=Source(ip="10.1.2.3"),
        ),
        "agent_for_me": await put_event(
            actor=Actor.agent(AGENT_SESSION, "ops", "gpt-x"),
            on_behalf_of=Person(id=str(ME), name="Me"),
            action="tool_call.run",
            context={"agent_session_id": str(AGENT_SESSION)},
            risk_class=RiskClass.DESTRUCTIVE,
        ),
        "agent_for_bob": await put_event(
            actor=Actor.agent(uuid4(), "dba", "claude"),
            on_behalf_of=Person(id=str(OTHER), name="Bob"),
            action="tool_call.run",
            target=Target(type="server", id=str(uuid4()), name="db-01"),
            risk_class=RiskClass.SERVER_READ,
        ),
        "alert": await put_event(
            actor=Actor.system("collector"),
            action="alert.opened",
            context={"server_id": str(SERVER), "server_group_id": str(GROUP)},
            result=Result.FAILURE,
        ),
        "remote": await put_event(
            actor=bob,
            action="remote_session.opened",
            context={"server_group_id": str(GROUP), "remote_session": str(REMOTE_SESSION)},
            source=Source(ip="10.1.9.9"),
        ),
        "session_target": await put_event(
            actor=bob, action="agent_session.closed", target=Target(type="agent_session", id=str(AGENT_SESSION))
        ),
        "group_target": await put_event(
            actor=bob,
            target=Target(type="server_group", id=str(GROUP), name="prod"),
            result=Result.ERROR,
            source=Source(ip="192.168.0.1"),
        ),
        "denied": await put_event(
            actor=bob, action="access.denied", result=Result.FAILURE, source=Source(ip="2001:db8::1")
        ),
    }
    return {name: row.seq for name, row in rows.items()}


async def found(**query: Any) -> set[int]:
    async with SessionLocal() as session:
        events, _ = await page(session, AUDITOR, Filters.model_validate(query))
    return {event.seq for event in events}


HUMAN = ("mine", "remote", "session_target", "group_target", "denied")
CASES = [
    ({"actor_type": "human"}, HUMAN),
    ({"actor_type": "agent"}, ("agent_for_me", "agent_for_bob")),
    ({"actor_type": "system"}, ("alert",)),
    ({"actor": f"user:{ME}"}, ("mine",)),
    ({"actor": "profile:ops"}, ("agent_for_me",)),
    ({"actor": "model:claude"}, ("agent_for_bob",)),
    ({"actor": "system:collector"}, ("alert",)),
    # A person's ID as a system name, or a profile named like a person, is not that actor.
    ({"actor": "system:Bob"}, ()),
    ({"actor": "profile:Me"}, ()),
    ({"for": str(ME)}, ("agent_for_me",)),
    ({"person": str(ME)}, ("mine", "agent_for_me")),
    ({"category": "blocked"}, ("denied",)),
    ({"category": "monitoring"}, ("alert",)),
    ({"action": "tool_call.run"}, ("agent_for_me", "agent_for_bob")),
    ({"server": str(SERVER)}, ("mine", "alert")),
    ({"group": str(GROUP)}, ("alert", "remote", "group_target")),
    ({"result": "failure"}, ("alert", "denied")),
    ({"result": "error"}, ("group_target",)),
    ({"risk": "destructive"}, ("agent_for_me",)),
    ({"session": str(AGENT_SESSION)}, ("agent_for_me", "session_target")),
    ({"session": str(REMOTE_SESSION)}, ("remote",)),
    ({"ip": "10.1.2.0/24"}, ("mine",)),
    ({"ip": "10.1.0.0/16"}, ("mine", "remote")),
    ({"ip": "10.1.2.3"}, ("mine",)),
    ({"ip": "2001:db8::/32"}, ("denied",)),
    ({"q": "dba"}, ("agent_for_bob",)),
    ({"actor_type": "agent", "risk": "destructive"}, ("agent_for_me",)),
    ({"actor_type": "human", "result": "failure"}, ("denied",)),
]


@pytest.mark.usefixtures("empty_audit_log")
@pytest.mark.parametrize(("query", "names"), CASES, ids=[str(query) for query, _ in CASES])
async def test_a_filter_keeps_only_the_events_it_names(query, names):
    seqs = await put_events()
    assert await found(**query) == {seqs[name] for name in names}


@pytest.mark.usefixtures("empty_audit_log")
@pytest.mark.parametrize("ip", ["not-an-address", "10.1.2.0/33", "10.1.2"])
async def test_a_bad_address_is_refused(ip):
    with pytest.raises(HTTPException) as caught:
        await found(ip=ip)
    assert (caught.value.status_code, caught.value.detail) == (422, "bad_address")


@pytest.mark.parametrize("query", [{"actor": "robot:r2"}, {"actor": "user:"}, {"category": "nonsense"}])
def test_an_unknown_actor_kind_or_category_is_refused(query):
    with pytest.raises(ValidationError):
        Filters.model_validate(query)


@pytest.mark.usefixtures("clean_auth")
async def test_a_tag_follows_the_servers_current_tags():
    group = await make_group("tagged")
    first = await make_server(group.id, "tagged-01", tags=("db",))
    second = await make_server(group.id, "tagged-02")
    on_first = await put_event(target=Target(type="server", id=str(first.id), name="tagged-01"))
    on_second = await put_event(target=Target(type="server", id=str(second.id), name="tagged-02"))
    assert await found(tag="db") == {on_first.seq}
    async with SessionLocal() as session:
        await session.execute(delete(ServerTag).where(ServerTag.server_id == first.id))
        session.add(ServerTag(server_id=second.id, tag="db"))
        await session.commit()
    assert await found(tag="db") == {on_second.seq}
