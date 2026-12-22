"""The audit-access suite (PRD §14.4): every /api/audit read route, called as each role, answers no event outside
the reader's scope, and a hidden event answers as a missing one. An Owner or Auditor sees everything, an Admin the
events of their groups, everyone their own activity and what agents did for them. Only the Owner and Auditors export,
verify a package or read the export signing key. Any failure is a leak to fix in the module that answers."""

import io
import zipfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

import pytest
from approvals_helpers import insert_execution, make_allowlist_entry
from audit_helpers import put_event
from auth_helpers import add_grant, make_group, make_server, make_user, other_client, sign_in
from httpx import AsyncClient
from sqlalchemy import select

from app.audit import Actor, AuditEvent, Person, Target, export_format
from app.core.db import SessionLocal

OWNER, AUDITOR, ADMIN_A, OPERATOR_A, MIXED, NOBODY = "owner", "auditor", "admin_a", "operator_a", "mixed", "nobody"
ROLES = (OWNER, AUDITOR, ADMIN_A, OPERATOR_A, MIXED, NOBODY)
PLATFORM = frozenset({OWNER, AUDITOR})
IN_A = PLATFORM | {ADMIN_A, MIXED}
WIDE = {"range": "custom", "since": "2000-01-01T00:00:00Z", "until": "2100-01-01T00:00:00Z"}
ALERT_TITLE = "Disk almost full on db-b"
NOT_FOUND = (404, {"detail": "not_found"})
MISSING_SEQ = 10_000_000


@dataclass(frozen=True)
class Someone:
    id: UUID
    name: str
    secret: str | None

    @property
    def actor(self) -> Actor:
        return Actor.human(self.id, self.name)

    @property
    def person(self) -> Person:
        return Person(id=str(self.id), name=self.name)


@dataclass
class World:
    people: dict[str, Someone]
    groups: dict[UUID, str]  # group ID -> name
    servers: dict[UUID, UUID]  # server ID -> its group
    visible: dict[int, frozenset[str]] = field(default_factory=dict)  # seeded seq -> the roles that may see it
    proposals: dict[str, frozenset[str]] = field(default_factory=dict)  # tool call -> who sees its approval.requested
    executions: set[int] = field(default_factory=set)  # seqs of execution events with an execution row
    own: dict[str, int] = field(default_factory=dict)  # role -> seq of the person's own event in group B
    kb: dict[str, int] = field(default_factory=dict)  # group name -> seq of a kb_entry.created event in it

    async def put(self, roles: frozenset[str], **fields) -> AuditEvent:
        row = await put_event(**fields)
        self.visible[row.seq] = roles
        return row

    async def proposal(
        self,
        *,
        group: UUID,
        server: UUID,
        session: str,
        person: Someone,
        decider: Someone,
        agent_roles: frozenset[str],
        group_roles: frozenset[str],
    ) -> None:
        """One proposal of the agent session, approved by the decider, run and executed on the server, every event
        in the group: the agent's events are seen by `agent_roles`, the decision and the executor's by
        `group_roles`."""
        call = str(uuid4())
        name = self.groups[group]
        agent = Actor.agent(session, f"profile-{name}", f"model-{name}")
        context = {"agent_session_id": session, "tool_call_id": call, "server_group_id": str(group)}
        on_server = Target(type="server", id=str(server), name=f"server-{name}")
        command = f"df -h /{name}/{call[:8]}"
        steps = [{"step": 1, "kind": "command", "command": command, "servers": [f"server-{name}"]}]
        detail = {"tool": "run_command", "steps": steps, "reason": "Disk"}
        behalf = {"actor": agent, "on_behalf_of": person.person, "target": on_server, "context": context}
        await self.put(agent_roles, action="approval.requested", result_detail=detail, risk_class="change", **behalf)
        self.proposals[call] = agent_roles
        decided = Target(type="proposal", id=call)
        await self.put(group_roles, action="approval.granted", actor=decider.actor, target=decided, context=context)
        await self.put(agent_roles, action="tool_call.run", **behalf)
        entry = await make_allowlist_entry(server, command, self.people[OWNER].id)
        execution = await insert_execution(server_id=server, command=command, allowlist_id=entry)
        run = {**context, "execution_id": str(execution)}
        for action in ("execution.started", "execution.finished"):
            row = await self.put(
                group_roles, action=action, actor=Actor.system("executor"), target=on_server, context=run
            )
            self.executions.add(row.seq)


@pytest.fixture
async def world(api) -> World:
    """Groups A and B with a server each, a person per role and Zed (Operator of B, no reader), and the events of
    each scope: of group A and B by context and by target, group-less ones, each person's own and their agent's,
    a proposal run in A and one in B, and an alert in B that the mixed person sent to the assistant."""
    a, b = await make_group("group-a"), await make_group("group-b")
    web, db = await make_server(a.id, "web-a"), await make_server(b.id, "db-b")
    people = {}
    for role in (*ROLES, "zed"):
        platform_role = role if role in PLATFORM else None
        user, secret = await make_user(email=f"{role}@example.com", name=role, platform_role=platform_role)
        people[role] = Someone(user.id, role, secret)
    await add_grant(people[ADMIN_A].id, a.id, "admin")
    await add_grant(people[OPERATOR_A].id, a.id, "operator")
    await add_grant(people[MIXED].id, a.id, "admin")
    await add_grant(people[MIXED].id, b.id, "operator")
    await add_grant(people["zed"].id, b.id, "operator")
    w = World(people=people, groups={a.id: "group-a", b.id: "group-b"}, servers={web.id: a.id, db.id: b.id})
    zed = people["zed"]
    in_a, in_b = {"server_group_id": str(a.id)}, {"server_group_id": str(b.id)}

    await w.put(IN_A, actor=zed.actor, context=in_a)
    await w.put(PLATFORM, actor=zed.actor, context=in_b)
    for group, roles in ((a, IN_A), (b, PLATFORM)):
        target = Target(type="server_group", id=str(group.id), name=group.name)
        await w.put(roles, actor=zed.actor, action="server_group.updated", target=target)
        entry = Target(type="kb_entry", id=str(uuid4()), name=f"Nginx on {group.name}")
        context = {"server_group_id": str(group.id)}
        created = await w.put(roles, actor=zed.actor, action="kb_entry.created", target=entry, context=context)
        w.kb[group.name] = created.seq
    await w.put(PLATFORM, actor=zed.actor, action="auth.signed_in")
    await w.put(PLATFORM, actor=Actor.system("collector"), action="server.unreachable")
    await w.put(PLATFORM, actor=Actor.agent(uuid4(), "profile-none", "model-none"), on_behalf_of=zed.person)
    for role in ROLES:
        mine = PLATFORM | {role}
        w.own[role] = (await w.put(mine, actor=people[role].actor, context=in_b)).seq
        agent = Actor.agent(uuid4(), f"profile-{role}", f"model-{role}")
        await w.put(mine, actor=agent, on_behalf_of=people[role].person, action="tool_call.run", context=in_b)

    for group, server, roles in ((a, web, IN_A), (b, db, PLATFORM)):
        await w.proposal(
            group=group.id, server=server.id, session=str(uuid4()), person=zed, decider=zed,
            agent_roles=roles, group_roles=roles,
        )

    alert, session = str(uuid4()), str(uuid4())
    fired = Target(type="alert", id=alert, name=ALERT_TITLE)
    collector = Actor.system("collector")
    await w.put(PLATFORM, actor=collector, action="alert.fired", target=fired, context=in_b | {"server_id": str(db.id)})
    sent = PLATFORM | {MIXED}
    await w.put(
        sent,
        actor=people[MIXED].actor,
        action="agent_session.started",
        target=Target(type="agent_session", id=session, name="Disk on db-b"),
        context=in_b | {"alert_id": alert},
    )
    await w.proposal(
        group=b.id, server=db.id, session=session, person=people[MIXED], decider=zed,
        agent_roles=sent, group_roles=PLATFORM,
    )
    await w.put(PLATFORM, actor=collector, action="alert.resolved", target=fired, context=in_b)
    return w


@asynccontextmanager
async def reader(api, clock, world: World, role: str) -> AsyncIterator[AsyncClient]:
    someone = world.people[role]
    async with other_client(api) as client:
        await sign_in(client, clock, someone.secret, email=f"{role}@example.com")
        yield client


def seqs_in(value: Any) -> set[int]:
    """Every "seq" anywhere in a JSON answer."""
    found: set[int] = set()
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "seq" and isinstance(item, int):
                found.add(item)
            else:
                found |= seqs_in(item)
    elif isinstance(value, list):
        for item in value:
            found |= seqs_in(item)
    return found


def answer(response) -> tuple[int, Any]:
    return response.status_code, response.json()


async def pages(client: AsyncClient, route: str, params: dict) -> list[dict]:
    """Every page of a list route, followed by its cursor."""
    bodies, before = [], None
    while True:
        response = await client.get(route, params=params | {"limit": 100} | ({"before": before} if before else {}))
        assert response.status_code == 200, response.text
        bodies.append(response.json())
        before = bodies[-1]["next_before"]
        if before is None:
            return bodies


async def all_events() -> list[AuditEvent]:
    async with SessionLocal() as session:
        return list((await session.execute(select(AuditEvent).order_by(AuditEvent.seq))).scalars())


async def expected(world: World, role: str) -> tuple[set[int], list[AuditEvent]]:
    """The seqs the role may see: the seeded ones of its scope, and the events it made while reading (its sign-in,
    its searches, its refusals). Every event made while reading is its reader's own."""
    rows = await all_events()
    readers = {str(p.id) for p in world.people.values()}
    made = [e for e in rows if e.seq not in world.visible]
    assert all(e.actor_type == "human" and e.actor_id in readers for e in made), [(e.seq, e.action) for e in made]
    me = str(world.people[role].id)
    seen = {seq for seq, roles in world.visible.items() if role in roles} | {e.seq for e in made if e.actor_id == me}
    return seen, [e for e in rows if e.seq in seen]


@pytest.mark.parametrize("role", ROLES)
async def test_no_audit_read_answers_an_event_outside_the_readers_scope(api, clock, world, role):
    bodies: list[Any] = []
    async with reader(api, clock, world, role) as client:
        missing = {
            suffix: answer(await client.get(f"/api/audit/events/{MISSING_SEQ}{suffix}")) for suffix in ("", "/output")
        }
        missing["chain"] = answer(await client.get("/api/audit/chain", params={"event": MISSING_SEQ}))
        missing["story"] = answer(await client.get(f"/api/audit/approvals/{uuid4()}"))
        assert all(got == NOT_FOUND for got in missing.values()), missing

        bodies += await pages(client, "/api/audit/events", WIDE)

        for seq, roles in world.visible.items():
            for suffix in ("", "/output"):
                got = answer(await client.get(f"/api/audit/events/{seq}{suffix}"))
                if role not in roles:
                    assert got == missing[suffix], (seq, suffix, got)
                elif suffix == "" or seq in world.executions:
                    assert got[0] == 200, (seq, suffix, got)
                    bodies.append(got[1])
            got = answer(await client.get("/api/audit/chain", params={"event": seq}))
            if role not in roles:
                assert got == missing["chain"], (seq, got)
            else:
                assert got[0] == 200, (seq, got)
                bodies.append(got[1])

        listed = await pages(client, "/api/audit/approvals", WIDE)
        bodies += listed
        assert {s["id"] for body in listed for s in body["items"]} == {
            call for call, roles in world.proposals.items() if role in roles
        }
        for call, roles in world.proposals.items():
            got = answer(await client.get(f"/api/audit/approvals/{call}"))
            if role not in roles:
                assert got == missing["story"], (call, got)
            else:
                assert got[0] == 200, (call, got)
                bodies.append(got[1])

        sessions = await client.get("/api/audit/agent-sessions")
        assert sessions.status_code == (200 if role in PLATFORM else 403), sessions.text
        bodies.append(sessions.json())

        options = await client.get("/api/audit/options")
        assert options.status_code == 200, options.text
        bodies.append(options.json())

        views = await client.get("/api/audit/views")
        assert views.status_code == 200, views.text
        bodies.append(views.json())

    seen, rows = await expected(world, role)
    answered = seqs_in(bodies)
    assert answered <= seen, sorted(answered - seen)
    assert {s for s, roles in world.visible.items() if role in roles} <= answered, "every visible event is read"
    alert_seen = any(e.action == "alert.fired" for e in rows)
    assert alert_seen or ALERT_TITLE not in str(bodies), "the hidden alert's name names a node"
    assert_options_in_scope(world, role, options.json(), rows)


async def test_an_admin_reads_the_entry_events_of_their_group_only(api, clock, world):
    hidden, shown = world.kb["group-b"], world.kb["group-a"]
    async with reader(api, clock, world, ADMIN_A) as client:
        for suffix in ("", "/output"):
            got = answer(await client.get(f"/api/audit/events/{hidden}{suffix}"))
            assert got == NOT_FOUND, (suffix, got)
        assert answer(await client.get("/api/audit/chain", params={"event": hidden})) == NOT_FOUND
        listed = seqs_in(await pages(client, "/api/audit/events", WIDE))
        opened = await client.get(f"/api/audit/events/{shown}")
        chain = await client.get("/api/audit/chain", params={"event": shown})

    assert hidden not in listed
    assert shown in listed
    assert opened.status_code == 200, opened.text
    assert opened.json()["action"] == "kb_entry.created"
    assert chain.status_code == 200, chain.text


def assert_options_in_scope(world: World, role: str, body: dict, rows: list[AuditEvent]) -> None:
    """The pickers offer no person, server or group outside the role, and no action, profile or model of an event
    it may not see."""
    ids = {r: str(p.id) for r, p in world.people.items()}
    a, b = list(world.groups)
    groups = {OWNER: {a, b}, AUDITOR: {a, b}, ADMIN_A: {a}, OPERATOR_A: {a}, MIXED: {a, b}, NOBODY: set()}[role]
    admins_of_a = {ids[ADMIN_A], ids[OPERATOR_A], ids[MIXED]}
    allowed_people = {
        OWNER: None,  # every account, the probes' that own the executions' tool calls included
        AUDITOR: None,
        ADMIN_A: admins_of_a,
        OPERATOR_A: {ids[OPERATOR_A]},
        MIXED: admins_of_a,
        NOBODY: {ids[NOBODY]},
    }[role]

    assert allowed_people is None or {p["id"] for p in body["people"]} <= allowed_people
    assert ids[role] in {p["id"] for p in body["people"]}
    assert {g["id"] for g in body["groups"]} == {str(g) for g in groups}
    assert {s["id"] for s in body["servers"]} == {str(s) for s, g in world.servers.items() if g in groups}
    agents = [e for e in rows if e.actor_type == "agent"]
    assert set(body["actions"]) <= {e.action for e in rows}
    assert set(body["profiles"]) <= {e.actor_details["profile"] for e in agents}
    assert set(body["models"]) <= {e.actor_details["model"] for e in agents}


async def test_a_shared_view_never_widens_the_scope_of_who_opens_it(api, clock, world):
    group_b = str(list(world.groups)[1])
    async with reader(api, clock, world, AUDITOR) as auditor:
        filters = WIDE | {"group": group_b}
        created = await auditor.post(
            "/api/audit/views", json={"name": "Group B", "shared": True, "view": "timeline", "filters": filters}
        )
        assert created.status_code == 200, created.text
        as_auditor = seqs_in(await pages(auditor, "/api/audit/events", filters))

    async with reader(api, clock, world, OPERATOR_A) as operator:
        views = await operator.get("/api/audit/views")
        assert views.status_code == 200, views.text
        (shared,) = [v for v in views.json() if v["id"] == created.json()["id"]]
        read = seqs_in(await pages(operator, "/api/audit/events", shared["filters"]))

    seen, _ = await expected(world, OPERATOR_A)
    assert read <= seen, sorted(read - seen)
    assert world.own[OPERATOR_A] in read, "the operator's own event in group B is found"
    assert len(as_auditor) > len(read), "the auditor's reading of the same view finds more"


@pytest.mark.parametrize("role", ROLES)
async def test_only_the_owner_and_auditors_export_verify_or_read_the_signing_key(api, clock, world, role):
    async with reader(api, clock, world, role) as client:
        exported = await client.post("/api/audit/exports", params=WIDE, json={"format": "jsonl"})
        verified = await client.post(
            "/api/audit/exports/verify", content=b"anything", headers={"content-type": "application/zip"}
        )
        key = await client.get("/api/audit/export-key")

    if role not in PLATFORM:
        forbidden = (403, {"detail": "forbidden"})
        assert [answer(r) for r in (exported, verified, key)] == [forbidden] * 3
        return
    assert exported.status_code == 200, exported.text
    assert key.status_code == 200, key.text
    with zipfile.ZipFile(io.BytesIO(exported.content)) as package:
        rows = export_format.read_rows("jsonl", io.BytesIO(package.read("events.jsonl")))
    assert {seq for seq, _ in rows} >= set(world.visible)
