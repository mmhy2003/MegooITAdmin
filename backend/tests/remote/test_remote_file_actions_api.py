"""GET /api/remote-sessions/{id}/file-actions: an Owner or an Auditor lists a session's file events, oldest first, at
most 500, with their path, size and hash. Reading it records nothing."""

import asyncio
import hashlib
from uuid import UUID, uuid4

import pytest
from auth_helpers import add_grant, audit_rows, events, make_group, make_server, signed_in
from files_helpers import files_terminal, files_url, scratch
from remote_helpers import a_source
from socket_helpers import serving

from app.audit import record_alone
from app.auth.service import actor_of
from app.core.db import SessionLocal
from app.main import create_app
from app.remote import history, live, sessions
from app.remote.actions import DRIVE_UPLOADED, REMOTE_SESSION_CLIPBOARD, SFTP_DELETED
from app.remote.file_events import file_event


def _url(session_id: UUID) -> str:
    return f"/api/remote-sessions/{session_id}/file-actions"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
async def socket_base(api):
    async with serving(create_app()) as base:
        yield base


async def _wait_for(action: str, count: int, timeout: float = 10) -> None:
    async with asyncio.timeout(timeout):
        while len(await events(action)) < count:
            await asyncio.sleep(0.05)


async def _opened(server, user) -> sessions.Opened:
    return await sessions.open_session(server, user, account="ops", reason=None, source=a_source())


async def _record_files(opened: sessions.Opened, user, count: int) -> None:
    """`count` sftp.deleted events of the session, of /home/ops/0 onwards, as its bridge would record them."""
    async with SessionLocal() as db:
        _, facts = await history.facts_of(db, opened.id)
    session = live.new_live(facts, 80, 24, account="ops")
    for number in range(count):
        path = f"/home/ops/{number}"
        event = file_event(SFTP_DELETED, session, user, a_source(), path=path, kind="file", size=1, sha256="0" * 64)
        await record_alone(event)


async def test_an_owner_and_an_auditor_list_a_sessions_file_actions_oldest_first(api, clock, socket_base, fake_server):
    async with files_terminal(api, clock, socket_base, fake_server) as (_, browser, _, session_id, _):
        with scratch(fake_server) as folder:
            path, new_path = f"{folder}/a.txt", f"{folder}/b.txt"
            put = await browser.put(files_url(session_id, "/content"), params={"path": path}, content=b"old\n")
            assert put.status_code == 200, put.text
            got = await browser.get(files_url(session_id, "/content"), params={"path": path})
            assert (got.status_code, got.content) == (200, b"old\n")
            await _wait_for("sftp.downloaded", 1)
            body = {"path": path, "content": "new text\n", "expected_sha256": sha(b"old\n")}
            saved = await browser.put(files_url(session_id, "/text"), json=body)
            assert saved.status_code == 200, saved.text
            refused = await browser.put(files_url(session_id, "/content"), params={"path": path}, content=b"x")
            assert (refused.status_code, refused.json()) == (409, {"detail": "exists"})
            renamed = await browser.post(files_url(session_id, "/rename"), json={"path": path, "new_path": new_path})
            assert renamed.status_code == 200, renamed.text
            deleted = await browser.post(files_url(session_id, "/delete"), json={"path": new_path})
            assert deleted.status_code == 200, deleted.text

        async with signed_in(api, clock, "auditor@example.com", "auditor") as (_, as_auditor):
            answers = [await client.get(_url(session_id)) for client in (browser, as_auditor)]

    new = sha(b"new text\n")
    for answer in answers:
        assert answer.status_code == 200, answer.text
        listed = answer.json()
        assert listed["truncated"] is False
        items = listed["items"]
        assert [item["seq"] for item in items] == sorted(item["seq"] for item in items)
        assert [(item["action"], item["result"]) for item in items] == [
            ("sftp.uploaded", "success"),
            ("sftp.downloaded", "success"),
            ("sftp.edited", "success"),
            ("sftp.uploaded", "failure"),
            ("sftp.renamed", "success"),
            ("sftp.deleted", "success"),
        ]
        assert {item["actor_name"] for item in items} == {"owner"}
        upload, download, edit, refusal, rename, delete = items
        assert (upload["path"], upload["kind"], upload["size"], upload["sha256"]) == (path, "file", 4, sha(b"old\n"))
        assert (upload["replaced"], upload["reason"], upload["overwrite"]) == (None, None, False)
        assert (download["path"], download["size"], download["sha256"], download["via"]) == (
            path,
            4,
            sha(b"old\n"),
            None,
        )
        assert (edit["size"], edit["sha256"], edit["before"]) == (9, new, {"size": 4, "sha256": sha(b"old\n")})
        assert (refusal["path"], refusal["reason"], refusal["sha256"]) == (path, "exists", None)
        assert (rename["path"], rename["new_path"], rename["sha256"], rename["size"]) == (path, new_path, new, 9)
        assert (delete["path"], delete["new_path"], delete["sha256"], delete["reason"]) == (new_path, None, new, None)
        assert all(item["time"] for item in items)


async def test_events_of_another_session_are_not_listed(api, clock):
    group = await make_group("staging")
    server = await make_server(group.id, "web-1")
    async with signed_in(api, clock, "owner@example.com", "owner") as (owner, as_owner):
        mine, other = await _opened(server, owner), await _opened(server, owner)
        await _record_files(mine, owner, 1)
        await _record_files(other, owner, 2)
        answer = await as_owner.get(_url(mine.id))
        empty = await as_owner.get(_url((await _opened(server, owner)).id))
    assert answer.status_code == 200, answer.text
    assert [item["path"] for item in answer.json()["items"]] == ["/home/ops/0"]
    assert empty.json() == {"items": [], "truncated": False}


async def test_an_operator_gets_403_and_an_unknown_session_404(api, clock):
    group = await make_group("staging")
    async with signed_in(api, clock, "operator@example.com") as (operator, as_operator):
        await add_grant(operator.id, group.id, "operator")
        answer = await as_operator.get(_url(uuid4()))
        assert (answer.status_code, answer.json()) == (403, {"detail": "forbidden"})
    denied = await events("access.denied")
    assert [e.result_detail for e in denied] == [
        {"required": "owner_or_auditor", "route": "GET /api/remote-sessions/{session_id}/file-actions"},
    ]
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, as_owner):
        answer = await as_owner.get(_url(uuid4()))
        assert (answer.status_code, answer.json()) == (404, {"detail": "not_found"})


async def test_500_items_then_truncated(api, clock):
    group = await make_group("staging")
    server = await make_server(group.id, "web-1")
    async with signed_in(api, clock, "owner@example.com", "owner") as (owner, as_owner):
        opened = await _opened(server, owner)
        await _record_files(opened, owner, 501)
        answer = await as_owner.get(_url(opened.id))
    assert answer.status_code == 200, answer.text
    listed = answer.json()
    assert listed["truncated"] is True
    assert [item["path"] for item in listed["items"]] == [f"/home/ops/{number}" for number in range(500)]


async def test_reading_records_no_event(api, clock):
    group = await make_group("staging")
    server = await make_server(group.id, "web-1")
    async with signed_in(api, clock, "owner@example.com", "owner") as (owner, as_owner):
        opened = await _opened(server, owner)
        await _record_files(opened, owner, 1)
        before = await audit_rows()
        assert (await as_owner.get(_url(opened.id))).status_code == 200
        assert await audit_rows() == before


async def test_a_desktops_drive_and_clipboard_events_are_listed(api, clock):
    group = await make_group("staging")
    server = await make_server(group.id, "win-1", os="windows", port=3389)
    async with signed_in(api, clock, "owner@example.com", "owner") as (owner, as_owner):
        opened = await sessions.open_session(
            server, owner, account="desk", reason=None, source=a_source(), protocol="rdp", port=3389
        )
        async with SessionLocal() as db:
            _, facts = await history.facts_of(db, opened.id)
        upload = {"account": "desk", "path": "/report.txt", "size": 5, "sha256": sha(b"hello")}
        clipboard = {"direction": "to_server", "size": 12, "mimetype": "text/plain"}
        for action, detail in ((DRIVE_UPLOADED, upload), (REMOTE_SESSION_CLIPBOARD, clipboard)):
            await record_alone(sessions.session_event(action, facts, actor_of(owner), source=a_source(), detail=detail))
        answer = await as_owner.get(_url(opened.id))
    assert answer.status_code == 200, answer.text
    drive, copy = answer.json()["items"]
    assert (drive["action"], drive["path"], drive["size"], drive["sha256"], drive["direction"]) == (
        DRIVE_UPLOADED,
        "/report.txt",
        5,
        sha(b"hello"),
        None,
    )
    assert (copy["action"], copy["direction"], copy["size"], copy["path"]) == (
        REMOTE_SESSION_CLIPBOARD,
        "to_server",
        12,
        None,
    )
