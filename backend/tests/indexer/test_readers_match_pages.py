"""A person finds exactly what the pages open for them: for each person and index, the documents whose reader list
holds one of the person's tokens are the items the page's own code gives them. A rule that changes in a page and not in
app/search/readers.py fails here, whichever of the two is wrong."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from agents_helpers import make_session
from approvals_helpers import as_role, make_approval, make_tool_call
from audit_helpers import put_event
from auth_helpers import add_grant, make_group, make_server, make_user, other_client, sign_in
from executor_helpers import stored_secret
from httpx import AsyncClient
from kb_helpers import draft, make_summary, person_author, save_as
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.permissions import Access
from app.agents.models import AgentSession, ToolCall
from app.approvals.views import read_proposal
from app.audit import Actor, AuditEvent, Person, Target
from app.audit.reading import scope
from app.auth.models import User
from app.core.db import SessionLocal
from app.indexer import documents
from app.indexer.documents import INDEX_OF, Draft
from app.inventory.models import ServerGroup
from app.inventory.servers import list_servers
from app.kb import service
from app.kb.models import KbEntry
from app.remote.models import RemoteSession
from app.search.indexes import INDEXES
from app.search.readers import tokens_of
from app.vault.secrets import list_secrets

OWNER, AUDITOR, BOTH, NOBODY = "owner", "auditor", "both", "nobody"
ADMIN, ADMIN_WITHOUT_SECRETS, OPERATOR = "admin", "admin-without-secrets", "operator"
PEOPLE = (OWNER, AUDITOR, ADMIN, ADMIN_WITHOUT_SECRETS, OPERATOR, BOTH, NOBODY)


@dataclass(frozen=True)
class World:
    users: dict[str, User]
    totp: dict[str, str]  # each person's TOTP secret, to sign in with


@dataclass(frozen=True)
class Reader:
    """A person at the pages: their access, a database session of the API's role and their signed-in browser."""

    access: Access
    db: AsyncSession
    browser: AsyncClient


@pytest.fixture
async def world(api) -> World:
    """Two groups, and of every type items that some people may read and others not. The person with both groups is an
    Operator of group one and the Admin of group two. The operator and the person without a group have agent sessions
    and proposals: one in a group each, one over both groups, and one whose server is gone."""
    users, totp = {}, {}
    for name in PEOPLE:
        role = name if name in (OWNER, AUDITOR) else None
        users[name], totp[name] = await make_user(email=f"{name}@example.com", name=name, platform_role=role)
    one, two = await make_group("one"), await make_group("two")
    await add_grant(users[ADMIN].id, one.id)
    await add_grant(users[ADMIN_WITHOUT_SECRETS].id, one.id, manage_secrets=False)
    await add_grant(users[OPERATOR].id, one.id, "operator")
    await add_grant(users[BOTH].id, one.id, "operator")
    await add_grant(users[BOTH].id, two.id)

    web, db = await make_server(one.id, "web-01"), await make_server(two.id, "db-01")
    for name, group_id in (("one-key", one.id), ("two-key", two.id), ("platform-key", None)):
        await stored_secret(name, b"Tr0ub4dor-and-3-horses", env_var=None, group_id=group_id)

    owner = await person_author(users[OWNER])
    for title, group_id in (("Of one", one.id), ("Of two", two.id), ("Of the platform", None)):
        await save_as(owner, service.create, group_id, "runbook", draft(title=title))
    await make_summary(users[NOBODY], [one.id])

    gone = await make_server(one.id, "gone-01")
    for name, servers in ((OPERATOR, [web]), (NOBODY, [db]), (NOBODY, [web, db]), (OPERATOR, [gone])):
        call = await make_tool_call(users[name].id, session_id=await make_session(users[name].id, None))
        for server in servers:
            await make_approval(call, server.id, "uptime", server_name=server.name)
    await as_role("DELETE FROM servers WHERE id = :id", {"id": gone.id})
    await make_tool_call(users[OPERATOR].id)  # nothing was proposed: no page and no document shows it

    await as_role(
        "INSERT INTO remote_sessions (id, user_id, server_name, server_group_id, account)"
        " VALUES (gen_random_uuid(), :user, 'web-01', :group, 'ops')",
        {"user": users[OPERATOR].id, "group": one.id},
    )

    operator, nobody = users[OPERATOR], users[NOBODY]
    system, agent = Actor.system("collector"), Actor.agent(uuid4(), "probe", "probe-model")
    await put_event(actor=system)
    await put_event(actor=Actor.human(nobody.id, nobody.name))
    await put_event(actor=agent, on_behalf_of=Person(id=str(operator.id), name=operator.name))
    await put_event(actor=Actor.agent(operator.id, "probe", "probe-model"))  # a person's ID, but no person
    for group in (one, two):
        await put_event(actor=system, context={"server_group_id": str(group.id)})
        await put_event(actor=system, target=Target(type="server_group", id=str(group.id), name=group.name))
    await put_event(actor=system, target=Target(type="server", id=str(one.id), name="one"))  # a group's ID, no group
    return World(users, totp)


async def ids(db: AsyncSession, column) -> list[UUID]:
    return list(await db.scalars(select(column)))


async def shown_servers(reader: Reader) -> set[str]:
    servers = await list_servers(reader.db, reader.access, None, [])
    groups = await ids(reader.db, ServerGroup.id)
    return {str(server.id) for server in servers} | {str(g) for g in groups if reader.access.sees(g)}


async def shown_entries(reader: Reader) -> set[str]:
    return {str(e.id) for e in await reader.db.scalars(select(KbEntry)) if service.can_read(reader.access, e)}


async def shown_sessions(reader: Reader) -> set[str]:
    shown = set()
    for route, column in (("agent-sessions", AgentSession.id), ("remote-sessions", RemoteSession.id)):
        for session_id in await ids(reader.db, column):
            answer = await reader.browser.get(f"/api/{route}/{session_id}")
            assert answer.status_code in (200, 403, 404), answer.text
            if answer.status_code == 200:
                shown.add(str(session_id))
    return shown


async def shown_proposals(reader: Reader) -> set[str]:
    calls = await ids(reader.db, ToolCall.id)
    return {str(call) for call in calls if await read_proposal(reader.db, reader.access, call) is not None}


async def shown_secrets(reader: Reader) -> set[str]:
    return {str(secret.id) for secret in await list_secrets(reader.db, reader.access)}


async def shown_users(reader: Reader) -> set[str]:
    answer = await reader.browser.get("/api/users")
    assert answer.status_code in (200, 403), answer.text
    return {user["id"] for user in answer.json()} if answer.status_code == 200 else set()


async def shown_events(reader: Reader) -> set[str]:
    return {str(seq) for seq in await reader.db.scalars(select(AuditEvent.seq).where(scope(reader.access)))}


PAGES: dict[str, Callable[[Reader], Awaitable[set[str]]]] = {
    "servers": shown_servers,
    "kb": shown_entries,
    "sessions": shown_sessions,
    "approvals": shown_proposals,
    "secrets": shown_secrets,
    "users": shown_users,
    "audit": shown_events,
}


async def drafts_of(db: AsyncSession, entity: str) -> list[Draft]:
    """Every document of the entity, before redaction, which leaves the reader lists as they are."""
    now = datetime.now(UTC)
    found = await documents.page(db, entity, None, 1000, now)
    return list((await documents.build(db, entity, found, now)).values())


def found_by(access: Access, drafts: list[Draft]) -> set[str]:
    tokens = set(tokens_of(access))
    return {draft.id for draft in drafts if tokens & set(draft.readers)}


async def test_a_person_finds_exactly_what_the_pages_open(api, clock, world, indexer_sessions, subtests):
    """Each person and index is a subtest, in one world: building it takes seconds, and nothing here changes it."""
    for name in PEOPLE:
        access = (await person_author(world.users[name])).access
        async with other_client(api) as browser, SessionLocal() as db, indexer_sessions() as indexer:
            await sign_in(browser, clock, world.totp[name], email=f"{name}@example.com")
            reader = Reader(access, db, browser)
            for index, shown in PAGES.items():
                with subtests.test(person=name, index=index):
                    opened = await shown(reader)
                    entities = [entity for entity, of in INDEX_OF.items() if of == index]
                    drafts = [draft for entity in entities for draft in await drafts_of(indexer, entity)]
                    assert found_by(access, drafts) == opened


async def test_every_type_has_a_document_that_one_person_finds_and_another_does_not(world, indexer_sessions):
    """Without one, the comparison above would pass for a type whatever its rule says."""
    accesses = [(await person_author(user)).access for user in world.users.values()]
    alike = []
    async with indexer_sessions() as db:
        for entity in INDEX_OF:
            drafts = await drafts_of(db, entity)
            found = [found_by(access, drafts) for access in accesses]
            if set.union(*found) == set.intersection(*found):
                alike.append(entity)

    assert alike == []


def test_every_index_is_compared_with_its_page():
    assert set(PAGES) == set(INDEXES) == set(INDEX_OF.values())
