"""The Shared drive panel's routes: GET /api/remote-sessions/{id}/drive lists a folder of an RDP desktop's drive, and
PUT and GET .../drive/content upload and download its files, each a drive.uploaded or drive.downloaded event with the
path, the size and the SHA-256. Only the desktop's person uses them, from the sign-in that opened it, while they hold
Connect desktop and the group's drive switch is on; a path stays inside the folder and never passes a link."""

import asyncio
import contextlib
import hashlib
import os
import uuid
from contextlib import asynccontextmanager

import httpx
import pytest
from auth_helpers import add_grant, events, make_group, make_user, other_client, set_switch, sign_in, signed_in
from desktop_helpers import desktop_server, frames_until, next_text, open_desktop
from remote_helpers import set_policy
from socket_helpers import connect, serving
from websockets.exceptions import ConnectionClosed

from app.auth.sessions import COOKIE
from app.core.config import get_settings
from app.desktop.guac import encode
from app.main import create_app
from app.remote import live
from app.remote.policy import SessionPolicy

PATH = "/api/ws/desktop"
OWNER = "owner@example.com"
OPERATOR = "otto@example.com"
SIZE = 200_000


@pytest.fixture
async def socket_base(api):
    async with serving(create_app()) as base:
        yield base


async def keep_alive(ws) -> None:
    """A nop every few seconds, as guacamole-common-js sends, or guacd drops the connection."""
    with contextlib.suppress(ConnectionClosed):
        while True:
            await asyncio.sleep(4)
            await ws.send(encode("nop"))


@asynccontextmanager
async def drive_desktop(api, clock, socket_base, fake_desktop, *, operator: bool = False):
    """An open RDP desktop of a group with the drive switch on: (user, browser, ws, session_id, grant, group). The
    Owner opens it, or with `operator` an operator with Connect desktop, whose grant it yields."""
    group = await make_group("staging")
    await set_policy(group.id, SessionPolicy(desktop_drive=True))
    async with signed_in(api, clock, OWNER, "owner") as (owner, owner_browser):
        server, account_id = await desktop_server(owner_browser, fake_desktop, group.id, "rdp")
        async with contextlib.AsyncExitStack() as stack:
            user, browser, grant = owner, owner_browser, None
            if operator:
                user, browser = await stack.enter_async_context(signed_in(api, clock, OPERATOR))
                grant = await add_grant(user.id, group.id, "operator", connect_rdp=True)
            ws = await stack.enter_async_context(connect(socket_base, PATH, browser.cookies.get(COOKIE)))
            assert await open_desktop(ws, server.id, account_id) == {"type": "accepted"}
            opened = await next_text(ws, timeout=40)
            assert opened["type"] == "opened" and opened["drive"] is True
            await frames_until(ws, "sync")
            alive = asyncio.create_task(keep_alive(ws))
            try:
                yield user, browser, ws, uuid.UUID(opened["session_id"]), grant, group
            finally:
                alive.cancel()


@pytest.fixture
async def desktop(api, clock, socket_base, fake_desktop):
    """(browser, session_id) of the Owner's open RDP desktop with the drive."""
    async with drive_desktop(api, clock, socket_base, fake_desktop) as (_, browser, _, session_id, _, _):
        yield browser, session_id


def root(session_id):
    return live.get(session_id).drive.root


def url(session_id, suffix: str = "") -> str:
    return f"/api/remote-sessions/{session_id}/drive{suffix}"


async def put(desktop, path: str, content, **params):
    browser, session_id = desktop
    return await browser.put(url(session_id, "/content"), params={"path": path, **params}, content=content)


async def get(desktop, path: str, **kwargs):
    browser, session_id = desktop
    return await browser.get(url(session_id, "/content"), params={"path": path}, **kwargs)


def served(browser, socket_base) -> httpx.AsyncClient:
    """A client of the app served on a real socket, as the browser, so requests run at once."""
    return httpx.AsyncClient(
        base_url=f"http://{socket_base}", headers={"Cookie": f"{COOKIE}={browser.cookies.get(COOKIE)}"}, timeout=15
    )


def failures(found) -> list[tuple[str, str]]:
    return [(event.result, event.result_detail["reason"]) for event in found]


# The folder.


async def test_an_empty_folder_is_listed(desktop):
    browser, session_id = desktop

    answer = await browser.get(url(session_id))

    assert answer.status_code == 200, answer.text
    max_bytes = get_settings().file_transfer_max_bytes()
    assert answer.json() == {"path": "/", "parent": None, "entries": [], "max_bytes": max_bytes}


async def test_folders_come_first_then_names_and_links_are_marked(desktop, tmp_path):
    browser, session_id = desktop
    folder = root(session_id)
    (folder / "b.txt").write_bytes(b"12345")
    (folder / "a.txt").write_bytes(b"1")
    (folder / "z").mkdir()
    (folder / "z" / "inner.txt").write_text("inside")
    (folder / "link").symlink_to(tmp_path)

    answer = await browser.get(url(session_id))
    inner = await browser.get(url(session_id), params={"path": "/z/../z"})

    assert answer.status_code == 200, answer.text
    entries = answer.json()["entries"]
    assert [(entry["name"], entry["kind"]) for entry in entries] == [
        ("z", "folder"), ("a.txt", "file"), ("b.txt", "file"), ("link", "link")
    ]
    assert entries[2]["size"] == 5 and entries[2]["modified"] is not None
    assert inner.status_code == 200, inner.text
    assert (inner.json()["path"], inner.json()["parent"]) == ("/z", "/")
    assert [entry["name"] for entry in inner.json()["entries"]] == ["inner.txt"]


async def test_listing_through_a_link_is_422_bad_path(desktop, tmp_path):
    browser, session_id = desktop
    (root(session_id) / "away").symlink_to(tmp_path)

    answer = await browser.get(url(session_id), params={"path": "/away"})

    assert (answer.status_code, answer.json()) == (422, {"detail": "bad_path"})


# Upload.


async def test_an_upload_lands_in_the_folder_and_records_its_hash(desktop):
    _, session_id = desktop
    data = os.urandom(SIZE)
    sha256 = hashlib.sha256(data).hexdigest()

    answer = await put(desktop, "/x/../new.bin", data)

    assert answer.status_code == 200, answer.text
    assert answer.json() == {"path": "/new.bin", "size": SIZE, "sha256": sha256}
    assert (root(session_id) / "new.bin").read_bytes() == data
    assert sorted(path.name for path in root(session_id).iterdir()) == ["new.bin"]
    (event,) = await events("drive.uploaded")
    assert event.result == "success"
    detail = event.result_detail
    assert (detail["path"], detail["size"], detail["sha256"], detail["account"]) == ("/new.bin", SIZE, sha256, "desk")
    assert event.context["remote_session"] == str(session_id)


async def test_an_existing_name_is_409_exists_and_replace_replaces_it(desktop):
    _, session_id = desktop
    assert (await put(desktop, "/a.txt", b"old")).status_code == 200

    again = await put(desktop, "/a.txt", b"new")
    assert (again.status_code, again.json()) == (409, {"detail": "exists"})
    assert (root(session_id) / "a.txt").read_bytes() == b"old"

    replaced = await put(desktop, "/a.txt", b"newer", replace="true")
    assert replaced.status_code == 200, replaced.text
    assert (root(session_id) / "a.txt").read_bytes() == b"newer"
    assert sorted(path.name for path in root(session_id).iterdir()) == ["a.txt"]
    first, refused, last = await events("drive.uploaded")
    assert (first.result, last.result) == ("success", "success")
    assert failures([refused]) == [("failure", "exists")]
    assert refused.result_detail["sha256"] is None
    assert last.result_detail["sha256"] == hashlib.sha256(b"newer").hexdigest()


async def test_an_upload_into_a_missing_folder_is_404(desktop):
    answer = await put(desktop, "/missing/a.txt", b"x")

    assert (answer.status_code, answer.json()) == (404, {"detail": "no_such_file"})
    assert failures(await events("drive.uploaded")) == [("failure", "no_such_file")]


async def test_an_upload_onto_a_folder_is_409_not_a_file(desktop):
    _, session_id = desktop
    (root(session_id) / "sub").mkdir()

    answer = await put(desktop, "/sub", b"x", replace="true")

    assert (answer.status_code, answer.json()) == (409, {"detail": "not_a_file"})
    assert failures(await events("drive.uploaded")) == [("failure", "not_a_file")]


async def test_an_upload_through_a_link_is_422_bad_path(desktop, tmp_path):
    _, session_id = desktop
    (root(session_id) / "away").symlink_to(tmp_path)

    answer = await put(desktop, "/away/a.txt", b"x")

    assert (answer.status_code, answer.json()) == (422, {"detail": "bad_path"})
    assert failures(await events("drive.uploaded")) == [("failure", "bad_path")]
    assert list(tmp_path.iterdir()) == []


async def test_a_body_over_the_limit_is_413_and_leaves_no_part(desktop, monkeypatch):
    _, session_id = desktop
    monkeypatch.setattr(get_settings(), "file_transfer_max_mb", 1)
    limit = 1024 * 1024

    async def chunked():
        for _ in range(5):
            yield b"x" * (limit // 4)

    declared = await put(desktop, "/a.bin", b"x" * (limit + 1))
    streamed = await put(desktop, "/b.bin", chunked())

    assert (declared.status_code, declared.json()) == (413, {"detail": "too_large"})
    assert (streamed.status_code, streamed.json()) == (413, {"detail": "too_large"})
    assert failures(await events("drive.uploaded")) == [("failure", "too_large")] * 2
    assert list(root(session_id).iterdir()) == []


async def test_four_uploads_at_once_one_is_429(desktop, socket_base):
    browser, session_id = desktop
    drive = live.get(session_id).drive
    gate = asyncio.Event()

    async def held():
        yield b"x" * 1000
        async with asyncio.timeout(10):
            await gate.wait()
        yield b"y"

    async with served(browser, socket_base) as client:
        uploads = [
            asyncio.create_task(client.put(url(session_id, "/content"), params={"path": f"/{n}.bin"}, content=held()))
            for n in range(4)
        ]
        try:
            async with asyncio.timeout(10):
                while drive.running < 3 or not await events("drive.uploaded"):
                    await asyncio.sleep(0.05)
        finally:
            gate.set()
        answers = await asyncio.gather(*uploads)

    assert sorted(answer.status_code for answer in answers) == [200, 200, 200, 429]
    assert [answer.json() for answer in answers if answer.status_code == 429] == [{"detail": "too_many_transfers"}]
    found = await events("drive.uploaded")
    assert sorted(event.result for event in found) == ["failure", "success", "success", "success"]
    assert drive.running == 0
    assert len(list(root(session_id).iterdir())) == 3


# Download.


async def test_a_download_streams_the_bytes_and_records_its_hash(desktop):
    _, session_id = desktop
    data = os.urandom(SIZE)
    (root(session_id) / "rand om.bin").write_bytes(data)

    answer = await get(desktop, "/rand om.bin")

    assert answer.status_code == 200, answer.text
    assert answer.content == data
    assert answer.headers["content-length"] == str(SIZE)
    assert answer.headers["content-disposition"] == "attachment; filename*=UTF-8''rand%20om.bin"
    assert answer.headers["cache-control"] == "no-store"
    assert answer.headers["x-content-type-options"] == "nosniff"
    (event,) = await events("drive.downloaded")
    assert event.result == "success"
    detail = event.result_detail
    assert (detail["path"], detail["size"], detail["account"]) == ("/rand om.bin", SIZE, "desk")
    assert detail["sha256"] == hashlib.sha256(data).hexdigest()
    assert event.context["remote_session"] == str(session_id)
    assert live.get(session_id).drive.running == 0


async def test_a_cross_site_download_is_403(desktop):
    _, session_id = desktop
    (root(session_id) / "a.bin").write_bytes(b"x")

    answer = await get(desktop, "/a.bin", headers={"Sec-Fetch-Site": "cross-site"})

    assert (answer.status_code, answer.json()) == (403, {"detail": "cross_site"})
    assert failures(await events("drive.downloaded")) == [("failure", "cross_site")]


async def test_dot_dot_stays_inside_the_folder(desktop):
    answer = await get(desktop, "/../../etc/passwd")

    assert (answer.status_code, answer.json()) == (404, {"detail": "no_such_file"})
    (event,) = await events("drive.downloaded")
    assert (event.result_detail["reason"], event.result_detail["path"]) == ("no_such_file", "/etc/passwd")


async def test_a_link_in_the_folder_is_422_bad_path(desktop, tmp_path):
    _, session_id = desktop
    (tmp_path / "secret.txt").write_text("secret")
    (root(session_id) / "link.txt").symlink_to(tmp_path / "secret.txt")

    answer = await get(desktop, "/link.txt")

    assert (answer.status_code, answer.json()) == (422, {"detail": "bad_path"})
    assert failures(await events("drive.downloaded")) == [("failure", "bad_path")]


async def test_a_folder_is_409_not_a_file(desktop):
    _, session_id = desktop
    (root(session_id) / "sub").mkdir()

    answer = await get(desktop, "/sub")

    assert (answer.status_code, answer.json()) == (409, {"detail": "not_a_file"})
    assert failures(await events("drive.downloaded")) == [("failure", "not_a_file")]


async def test_a_file_over_the_limit_is_413(desktop, monkeypatch):
    _, session_id = desktop
    monkeypatch.setattr(get_settings(), "file_transfer_max_mb", 1)
    (root(session_id) / "big.bin").write_bytes(b"x" * (1024 * 1024 + 1))

    answer = await get(desktop, "/big.bin")

    assert (answer.status_code, answer.json()) == (413, {"detail": "too_large"})
    assert failures(await events("drive.downloaded")) == [("failure", "too_large")]
    assert live.get(session_id).drive.running == 0


# Activity.


async def test_each_route_moves_the_idle_clock(desktop):
    browser, session_id = desktop
    live_session = live.get(session_id)
    (root(session_id) / "a.bin").write_bytes(b"x")

    for call in (
        lambda: browser.get(url(session_id)),
        lambda: put(desktop, "/b.bin", b"y"),
        lambda: get(desktop, "/a.bin"),
    ):
        before = live_session.last_active
        assert (await call()).status_code == 200
        assert live_session.last_active > before


# Who may.


async def assert_denied(answer, status: int, detail: str, required: str) -> None:
    assert (answer.status_code, answer.json()) == (status, {"detail": detail})
    (denied,) = await events("access.denied")
    assert denied.result_detail["required"] == required


async def test_another_person_with_connect_desktop_gets_404(api, clock, socket_base, fake_desktop):
    async with drive_desktop(api, clock, socket_base, fake_desktop) as (_, _, _, session_id, _, group):
        async with signed_in(api, clock, OPERATOR) as (otto, as_otto):
            await add_grant(otto.id, group.id, "operator", connect_rdp=True)
            answer = await as_otto.get(url(session_id))
    await assert_denied(answer, 404, "not_found", "own_session")


async def test_the_same_person_from_another_sign_in_gets_404(api, clock, socket_base, fake_desktop):
    group = await make_group("staging")
    await set_policy(group.id, SessionPolicy(desktop_drive=True))
    _, secret = await make_user(email=OWNER, platform_role="owner")
    async with other_client(api) as first, other_client(api) as second:
        await sign_in(first, clock, secret, email=OWNER)
        await sign_in(second, clock, secret, email=OWNER)
        server, account_id = await desktop_server(first, fake_desktop, group.id, "rdp")
        async with connect(socket_base, PATH, first.cookies.get(COOKIE)) as ws:
            assert await open_desktop(ws, server.id, account_id) == {"type": "accepted"}
            opened = await next_text(ws, timeout=40)
            assert opened["type"] == "opened"
            session_id = uuid.UUID(opened["session_id"])
            assert (await first.get(url(session_id))).status_code == 200
            answer = await second.get(url(session_id))
    await assert_denied(answer, 404, "not_found", "own_session")


async def test_a_terminal_is_409_not_a_desktop_without_event(desktop):
    browser, session_id = desktop
    live.get(session_id).protocol = "ssh"
    try:
        answer = await browser.get(url(session_id))
    finally:
        live.get(session_id).protocol = "rdp"
    assert (answer.status_code, answer.json()) == (409, {"detail": "not_a_desktop"})
    assert await events("access.denied") == []


async def test_the_switch_off_after_open_is_403_drive_off(api, clock, socket_base, fake_desktop):
    async with drive_desktop(api, clock, socket_base, fake_desktop) as (_, browser, _, session_id, _, group):
        await set_policy(group.id, SessionPolicy(desktop_drive=False))
        answer = await put((browser, session_id), "/a.txt", b"x")
        assert list(root(session_id).iterdir()) == []
    await assert_denied(answer, 403, "drive_off", "desktop_drive")
    assert await events("drive.uploaded") == []


async def test_without_connect_desktop_now_403(api, clock, socket_base, fake_desktop):
    async with drive_desktop(api, clock, socket_base, fake_desktop, operator=True) as (_, browser, _, sid, grant, _):
        assert (await browser.get(url(sid))).status_code == 200
        await set_switch(grant.id, "connect_rdp", False)
        answer = await browser.get(url(sid, "/content"), params={"path": "/a.bin"})
    await assert_denied(answer, 403, "forbidden", "connect_rdp")
    assert await events("drive.downloaded") == []


async def test_an_ended_desktop_is_409_not_live_without_event(api, clock, socket_base, fake_desktop):
    async with drive_desktop(api, clock, socket_base, fake_desktop) as (_, browser, ws, session_id, _, _):
        live_session = live.get(session_id)
        await ws.close()
        await asyncio.wait_for(live_session.closed.wait(), 15)
        answer = await browser.get(url(session_id))
    assert (answer.status_code, answer.json()) == (409, {"detail": "not_live"})
    assert await events("access.denied") == []


async def test_an_unknown_session_is_404(api, clock):
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        answer = await browser.get(url(uuid.uuid4()))
    await assert_denied(answer, 404, "not_found", "own_session")
