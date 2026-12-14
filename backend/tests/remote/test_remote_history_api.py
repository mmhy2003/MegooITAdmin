"""Owners and Auditors list the terminal sessions, newest first, filter them and read one, with its recording's state
and the last day it is kept. Nobody else may, and each refusal is recorded."""

from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

from auth_helpers import add_grant, events, make_group, make_server, make_user, signed_in
from conftest import owner_session
from remote_helpers import a_source
from sqlalchemy import delete, update

from app.inventory.models import Server, ServerGroup
from app.remote import history, sessions
from app.remote.models import RemoteSession
from app.remote.sessions import SYSTEM

LIST = "/api/remote-sessions"
AT = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)


async def open_row(server: Server, user, *, started_at: datetime = AT) -> sessions.Opened:
    opened = await sessions.open_session(server, user, account="ops", reason=None, source=a_source())
    await set_row(opened.id, started_at=started_at)
    return opened


async def close_row(opened: sessions.Opened, *, ended_at: datetime | None = None) -> None:
    await sessions.close_session(
        opened, end_reason="exited", exit_status=0, actor=SYSTEM, source=None, recording_bytes=1234
    )
    if ended_at is not None:
        await set_row(opened.id, ended_at=ended_at)


async def set_row(session_id: UUID, **values) -> None:
    async with owner_session() as db:
        await db.execute(update(RemoteSession).where(RemoteSession.id == session_id).values(**values))
        await db.commit()


async def test_an_owner_and_an_auditor_list_the_sessions_newest_first(api, clock):
    group = await make_group("staging")
    server = await make_server(group.id, "web-1")
    async with signed_in(api, clock, "owner@example.com", "owner") as (owner, as_owner):
        older = await open_row(server, owner, started_at=AT)
        await close_row(older)
        newer = await open_row(server, owner, started_at=AT + timedelta(hours=1))
        async with signed_in(api, clock, "auditor@example.com", "auditor") as (_, as_auditor):
            for client in (as_owner, as_auditor):
                answer = await client.get(LIST)
                assert answer.status_code == 200, answer.text
                body = answer.json()
                assert [item["id"] for item in body["items"]] == [str(newer.id), str(older.id)]
                assert [
                    (i["user_name"], i["server_name"], i["group_name"], i["recording_state"]) for i in body["items"]
                ] == [("owner", "web-1", "staging", "live"), ("owner", "web-1", "staging", "available")]
                assert body["has_more"] is False


async def test_an_admin_and_an_operator_get_403_and_it_is_recorded(api, clock):
    group = await make_group("staging")
    async with (
        signed_in(api, clock, "admin@example.com") as (admin, as_admin),
        signed_in(api, clock, "operator@example.com") as (operator, as_operator),
    ):
        await add_grant(admin.id, group.id, "admin")
        await add_grant(operator.id, group.id, "operator")
        for client in (as_admin, as_operator):
            answer = await client.get(LIST)
            assert (answer.status_code, answer.json()) == (403, {"detail": "forbidden"})
        one = await as_admin.get(f"{LIST}/{uuid4()}")
        assert (one.status_code, one.json()) == (403, {"detail": "forbidden"})
    denied = await events("access.denied")
    assert [(e.actor_id, e.result_detail) for e in denied] == [
        (str(admin.id), {"required": "owner_or_auditor", "route": "GET /api/remote-sessions"}),
        (str(operator.id), {"required": "owner_or_auditor", "route": "GET /api/remote-sessions"}),
        (str(admin.id), {"required": "owner_or_auditor", "route": "GET /api/remote-sessions/{session_id}"}),
    ]


async def test_the_filters_narrow_the_list(api, clock):
    group = await make_group("staging")
    web, db_server = await make_server(group.id, "web-1"), await make_server(group.id, "db-1")
    other, _ = await make_user(email="ada@example.com", name="Ada", platform_role=None)
    async with signed_in(api, clock, "owner@example.com", "owner") as (owner, client):
        ended = await open_row(web, owner, started_at=AT - timedelta(days=3))
        await close_row(ended)
        live = await open_row(db_server, owner, started_at=AT)
        theirs = await open_row(web, other, started_at=AT - timedelta(days=1))

        async def ids(**params) -> list[str]:
            answer = await client.get(LIST, params=params)
            assert answer.status_code == 200, answer.text
            return [item["id"] for item in answer.json()["items"]]

        assert await ids(state="live") == [str(live.id), str(theirs.id)]
        assert await ids(state="ended") == [str(ended.id)]
        assert await ids(person=str(other.id)) == [str(theirs.id)]
        assert await ids(server="web-1") == [str(theirs.id), str(ended.id)]
        assert await ids(since=(AT - timedelta(days=2)).isoformat()) == [str(live.id), str(theirs.id)]
        assert (await client.get(LIST, params={"state": "gone"})).status_code == 422
        assert (await client.get(LIST, params={"page": 0})).status_code == 422


async def test_51_rows_give_a_second_page(api, clock):
    group = await make_group("staging")
    server = await make_server(group.id, "web-1")
    async with signed_in(api, clock, "owner@example.com", "owner") as (owner, client):
        for minute in range(history.PAGE_SIZE + 1):
            await open_row(server, owner, started_at=AT + timedelta(minutes=minute))
        first = (await client.get(LIST)).json()
        assert (len(first["items"]), first["has_more"]) == (50, True)
        second = (await client.get(LIST, params={"page": 2})).json()
        assert (len(second["items"]), second["has_more"]) == (1, False)
        assert second["items"][0]["started_at"] == AT.isoformat().replace("+00:00", "Z")


async def test_listing_is_recorded_once_per_search_whatever_the_page(api, clock):
    group = await make_group("staging")
    server = await make_server(group.id, "web-1")
    async with signed_in(api, clock, "auditor@example.com", "auditor") as (auditor, client):
        await open_row(server, auditor)
        filters = {"state": "live", "type": "terminal"}
        for params in (filters, filters, {**filters, "page": 2}):
            assert (await client.get(LIST, params=params)).status_code == 200

    [searched] = await events("audit.searched")
    assert searched.actor_id == str(auditor.id)
    detail = searched.result_detail
    assert (detail["kind"], detail["filters"], detail["q"], detail["rows"]) == ("remote_sessions", filters, None, 1)


async def test_people_and_servers_list_the_distinct_values(api, clock):
    group = await make_group("staging")
    web, db_server = await make_server(group.id, "web-1"), await make_server(group.id, "db-1")
    ada, _ = await make_user(email="ada@example.com", name="Ada", platform_role=None)
    async with signed_in(api, clock, "owner@example.com", "owner") as (owner, client):
        await open_row(web, owner)
        await open_row(web, owner)
        await open_row(db_server, ada)
        body = (await client.get(LIST, params={"server": "db-1"})).json()
    assert body["people"] == [{"id": str(ada.id), "name": "Ada"}, {"id": str(owner.id), "name": "owner"}]
    assert body["servers"] == ["db-1", "web-1"]


async def test_one_session_answers_its_fields(api, clock):
    group = await make_group("staging")
    server = await make_server(group.id, "web-1")
    async with signed_in(api, clock, "owner@example.com", "owner") as (owner, client):
        opened = await open_row(server, owner)
        await sessions.close_session(
            opened,
            end_reason="terminated",
            exit_status=None,
            actor=SYSTEM,
            source=None,
            recording_bytes=4096,
            ended_by_name="owner",
            end_note="enough",
        )
        await set_row(opened.id, ended_at=AT + timedelta(minutes=5))
        answer = await client.get(f"{LIST}/{opened.id}")
        missing = await client.get(f"{LIST}/{uuid4()}")
    assert answer.status_code == 200, answer.text
    assert answer.json() == {
        "id": str(opened.id),
        "protocol": "ssh",
        "user_id": str(owner.id),
        "user_name": "owner",
        "server_id": str(server.id),
        "server_name": "web-1",
        "server_group_id": str(group.id),
        "group_name": "staging",
        "account": "ops",
        "reason": None,
        "source_ip": "127.0.0.1",
        "started_at": "2026-11-20T10:00:00Z",
        "ended_at": "2026-11-20T10:05:00Z",
        "end_reason": "terminated",
        "exit_status": None,
        "ended_by_name": "owner",
        "end_note": "enough",
        "recording_state": "available",
        "recording_bytes": 4096,
        "recording_until": "2027-02-18",
    }
    assert (missing.status_code, missing.json()) == (404, {"detail": "not_found"})
    assert await events("remote_session.recording_played") == []


async def test_recording_until_follows_the_groups_recording_days(api, clock):
    group = await make_group("staging")
    async with owner_session() as db:
        await db.execute(update(ServerGroup).where(ServerGroup.id == group.id).values(session_recording_days=7))
        await db.commit()
    server = await make_server(group.id, "web-1")
    async with signed_in(api, clock, "owner@example.com", "owner") as (owner, client):
        opened = await open_row(server, owner)
        await close_row(opened, ended_at=datetime(2026, 11, 20, 23, 30, tzinfo=UTC))
        body = (await client.get(f"{LIST}/{opened.id}")).json()
    assert body["recording_until"] == date(2026, 11, 27).isoformat()


async def test_a_deleted_and_an_unrecorded_recording(api, clock):
    group = await make_group("staging")
    server = await make_server(group.id, "web-1")
    async with signed_in(api, clock, "owner@example.com", "owner") as (owner, client):
        deleted = await open_row(server, owner)
        await close_row(deleted)
        await set_row(deleted.id, recording_key=None, recording_deleted_at=AT)
        unrecorded = await open_row(server, owner)
        await close_row(unrecorded)
        await set_row(unrecorded.id, recording_key=None)
        answers = [(await client.get(f"{LIST}/{s.id}")).json() for s in (deleted, unrecorded)]
    assert [(a["recording_state"], a["recording_until"]) for a in answers] == [("deleted", None), ("not_recorded", None)]


async def test_a_session_whose_server_and_group_were_deleted_keeps_its_server_name(api, clock):
    group = await make_group("staging")
    server = await make_server(group.id, "web-1")
    async with signed_in(api, clock, "owner@example.com", "owner") as (owner, client):
        opened = await open_row(server, owner)
        await close_row(opened, ended_at=datetime(2026, 11, 20, 12, 0, tzinfo=UTC))
        async with owner_session() as db:
            await db.execute(delete(Server).where(Server.id == server.id))
            await db.execute(delete(ServerGroup).where(ServerGroup.id == group.id))
            await db.commit()
        body = (await client.get(f"{LIST}/{opened.id}")).json()
        listed = (await client.get(LIST)).json()["items"]
    assert (body["server_id"], body["server_name"], body["group_name"]) == (None, "web-1", None)
    assert body["recording_until"] == "2027-02-18"
    assert [item["id"] for item in listed] == [str(opened.id)]


async def test_facts_of_a_session(api, clock):
    group = await make_group("staging")
    server = await make_server(group.id, "web-1")
    owner, _ = await make_user(email="olive@example.com", name="Olive")
    opened = await open_row(server, owner)
    async with owner_session() as db:
        row, facts = await history.facts_of(db, opened.id)
        assert await history.facts_of(db, uuid4()) is None
    assert row.id == opened.id
    assert facts == sessions.SessionFacts(
        id=opened.id, server_id=server.id, server_name="web-1", group_id=group.id, user_id=owner.id, user_name="Olive"
    )


async def test_the_type_filter_splits_terminals_from_desktops(api, clock):
    group = await make_group("staging")
    linux = await make_server(group.id, "web-1")
    windows = await make_server(group.id, "win-1", os="windows", port=3389)
    async with signed_in(api, clock, "owner@example.com", "owner") as (owner, client):
        ssh = await open_row(linux, owner, started_at=AT)
        vnc = await sessions.open_session(
            linux, owner, account="desk", reason=None, source=a_source(), protocol="vnc"
        )
        await set_row(vnc.id, started_at=AT + timedelta(hours=1))
        rdp = await sessions.open_session(
            windows, owner, account="desk", reason=None, source=a_source(), protocol="rdp"
        )
        await set_row(rdp.id, started_at=AT + timedelta(hours=2))
        everything = (await client.get(LIST)).json()["items"]
        desktops = await client.get(LIST, params={"type": "desktop"})
        terminals = await client.get(LIST, params={"type": "terminal"})
        unknown = await client.get(LIST, params={"type": "phone"})
    assert [(item["id"], item["protocol"]) for item in everything] == [
        (str(rdp.id), "rdp"),
        (str(vnc.id), "vnc"),
        (str(ssh.id), "ssh"),
    ]
    assert desktops.status_code == 200, desktops.text
    assert [(item["id"], item["protocol"]) for item in desktops.json()["items"]] == [
        (str(rdp.id), "rdp"),
        (str(vnc.id), "vnc"),
    ]
    assert [(item["id"], item["protocol"]) for item in terminals.json()["items"]] == [(str(ssh.id), "ssh")]
    assert unknown.status_code == 422
