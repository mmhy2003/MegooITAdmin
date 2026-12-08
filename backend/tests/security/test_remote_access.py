"""Nobody without Connect SSH in a server's group gets a shell, a refusal opens no SSH connection, and no frame or event
carries the platform's private key. Recordings are stored encrypted, only Owners and Auditors list and replay them, only
Owners watch and end a live session, a watcher cannot type, and no frame or event carries a recording's key. Only the
person whose live terminal it is uses its files, from the sign-in that opened it, only while File transfer is on, and no
file content reaches an event.

Desktops alike: nobody without Connect desktop gets one, and a refusal opens no guacd connection. A desktop's password
is in no response, frame, event or database row in clear; the browser's file and pipe streams never reach guacd; a
clipboard's content is in no recording piece and no event. Only Owners and Auditors replay a desktop, only Owners watch
and end one, and only its own person uses its shared drive, while the group's drive switch is on."""

import asyncio
import base64
import contextlib
import json
import re
import zlib
from uuid import UUID, uuid4

import pytest
from auth_helpers import (
    add_grant,
    audit_rows,
    code_for,
    events,
    load_user,
    make_group,
    make_user,
    other_client,
    sign_in,
    signed_in,
)
from collector_helpers import eventually
from conftest import owner_session
from desktop_helpers import desktop_server, open_desktop, recording_dump
from fake_desktop import PASSWORD
from files_helpers import container_sha256, files_terminal, files_url, scratch
from remote_helpers import (
    next_text,
    open_terminal,
    read_until,
    recording_events,
    session_rows,
    set_policy,
    terminal_server,
)
from socket_helpers import close_code, connect, serving
from sqlalchemy import select, text
from vault_door_helpers import open_column
from websockets.exceptions import ConnectionClosed, InvalidStatus

from app.access.permissions import ALLOWED, GroupRole
from app.auth.sessions import COOKIE
from app.desktop import guac
from app.desktop.guac import Parser, encode
from app.main import create_app
from app.remote import live
from app.remote.models import RecordingChunk, RemoteSession
from app.remote.policy import SessionHours, SessionPolicy
from app.remote.recording import INPUT, OUTPUT

PATH = "/api/ws/terminal"
WATCH = "/api/ws/terminal/watch"
DESKTOP = "/api/ws/desktop"
DESKTOP_WATCH = "/api/ws/desktop/watch"
OWNER = "owner@example.com"
# The clock fixture's time, 2026-11-23 12:00 UTC, is a Monday.
WEEKENDS = SessionHours(days=[6, 7], **{"from": "08:00"}, to="18:00", time_zone="UTC")
# A line of base64 this long in the key file is key material, never a header.
KEY_LINE = re.compile(r"^[A-Za-z0-9+/=]{20,}$")


@pytest.fixture(autouse=True)
async def leaves_no_rows():
    """After each test, the owner deletes every account (their sessions cascade), server and group, as clean_auth does
    before one: the suites after this one clean nothing, and the migrations' downgrades refuse a desktop's row."""
    yield
    async with owner_session() as session:
        for table in ("users", "servers", "server_groups"):
            await session.execute(text(f"DELETE FROM {table}"))
        await session.commit()


@pytest.fixture
async def socket_base(api):
    async with serving(create_app()) as base:
        yield base


async def first_answer(base: str, cookie: str | None, server_id) -> dict | int:
    """What the socket answers an open as ops: its first message, or the close code when it closes first."""
    async with connect(base, PATH, cookie) as ws:
        try:
            return await open_terminal(ws, server_id)
        except ConnectionClosed as closed:
            return closed.rcvd.code


async def test_nobody_without_connect_ssh_gets_a_shell(api, clock, socket_base, fake_server):
    group = await make_group("production")
    other = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        server = await terminal_server(owner, fake_server, group.id)
        sign_ins = fake_server.sign_ins()
        answers = {}

        async with signed_in(api, clock, "otto@example.com") as (user, browser):
            await add_grant(user.id, group.id, "operator", connect_ssh=False)
            answers["operator without the switch"] = await first_answer(
                socket_base, browser.cookies.get(COOKIE), server.id
            )
        async with signed_in(api, clock, "ada@example.com") as (user, browser):
            await add_grant(user.id, other.id, "admin")
            answers["admin of another group"] = await first_answer(socket_base, browser.cookies.get(COOKIE), server.id)
        async with signed_in(api, clock, "aude@example.com", "auditor") as (_, browser):
            answers["auditor"] = await first_answer(socket_base, browser.cookies.get(COOKIE), server.id)
        async with signed_in(api, clock, "nora@example.com") as (_, browser):
            answers["no role"] = await first_answer(socket_base, browser.cookies.get(COOKIE), server.id)
        async with signed_in(api, clock, "dina@example.com") as (user, browser):
            await add_grant(user.id, group.id, "operator", connect_ssh=True)
            disabled = await owner.post(f"/api/users/{user.id}/disable")
            assert disabled.status_code == 204, disabled.text
            answers["disabled person"] = await first_answer(socket_base, browser.cookies.get(COOKIE), server.id)
        answers["no cookie"] = await first_answer(socket_base, None, server.id)
        with pytest.raises(InvalidStatus) as foreign:
            async with connect(socket_base, PATH, owner.cookies.get(COOKIE), origin="http://evil.example"):
                pass

    assert answers == {
        "operator without the switch": {"type": "refused", "detail": "forbidden"},
        "admin of another group": {"type": "refused", "detail": "not_found"},
        "auditor": {"type": "refused", "detail": "forbidden"},
        "no role": {"type": "refused", "detail": "not_found"},
        "disabled person": 4401,
        "no cookie": 4401,
    }
    assert foreign.value.response.status_code == 403
    assert fake_server.sign_ins() == sign_ins
    assert await session_rows() == []


async def test_a_policy_refusal_opens_no_ssh_connection(api, clock, socket_base, fake_server):
    refusals = {
        "reason_required": SessionPolicy(require_reason=True),
        "second_factor_required": SessionPolicy(require_second_factor=True),
        "outside_allowed_hours": SessionPolicy(hours=WEEKENDS),
    }
    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        servers = {}
        for refusal, policy in refusals.items():
            group = await make_group(refusal)
            await set_policy(group.id, policy)
            servers[refusal] = await terminal_server(owner, fake_server, group.id, name=refusal)
        sign_ins = fake_server.sign_ins()
        answers = {
            refusal: await first_answer(socket_base, owner.cookies.get(COOKIE), server.id)
            for refusal, server in servers.items()
        }

    assert answers == {refusal: {"type": "refused", "detail": refusal} for refusal in refusals}
    assert fake_server.sign_ins() == sign_ins
    assert await session_rows() == []


def key_lines(private_openssh: bytes) -> list[str]:
    """The base64 lines of the platform's private key. Never printed: a failure names only how many leaked."""
    return [line for line in private_openssh.decode().splitlines() if KEY_LINE.match(line.strip())]


async def test_no_frame_or_event_carries_the_private_key(api, clock, socket_base, fake_server, platform_ssh_key):
    lines = key_lines(platform_ssh_key.openssh)
    assert lines, "the key has no base64 lines"
    frames: list[str] = []
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        server = await terminal_server(owner, fake_server, group.id)
        async with connect(socket_base, PATH, owner.cookies.get(COOKIE)) as ws:
            answer = await open_terminal(ws, server.id)
            frames.append(str(answer))
            assert answer == {"type": "accepted"}
            opened = await next_text(ws)
            frames.append(str(opened))
            assert opened["type"] == "opened"
            await ws.send(b"whoami\n")
            frames.append((await read_until(ws, b"\rops\r\n")).decode(errors="replace"))
            await ws.send(b"exit\n")
            async with asyncio.timeout(5):
                try:
                    while True:
                        message = await ws.recv()
                        frames.append(message if isinstance(message, str) else message.decode(errors="replace"))
                except ConnectionClosed as closed:
                    assert closed.rcvd.code == 1000

    assert any('"ended"' in frame for frame in frames)
    seen = "\n".join(frames + await audit_rows())
    leaked = sum(line.strip() in seen for line in lines)
    assert leaked == 0, f"{leaked} of the key's {len(lines)} base64 lines are in a frame or an event"


async def test_the_terminal_signs_in_only_as_a_listed_account(api, clock, socket_base, fake_server):
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        server = await terminal_server(owner, fake_server, group.id)
        sign_ins = fake_server.sign_ins()
        async with connect(socket_base, PATH, owner.cookies.get(COOKIE)) as ws:
            answer = await open_terminal(ws, server.id, account="megoo")
            assert await close_code(ws) == 1000

    assert answer == {"type": "refused", "detail": "account_not_allowed"}
    assert fake_server.sign_ins() == sign_ins
    assert await session_rows() == []


async def test_the_code_of_one_group_does_not_open_another(api, clock, socket_base, fake_server):
    coded = await make_group("production")
    other = await make_group("finance")
    for group in (coded, other):
        await set_policy(group.id, SessionPolicy(require_second_factor=True))
    _, secret = await make_user(email=OWNER, platform_role="owner")
    async with other_client(api) as owner:
        await sign_in(owner, clock, secret, email=OWNER)
        in_coded = await terminal_server(owner, fake_server, coded.id, name="web-1")
        in_other = await terminal_server(owner, fake_server, other.id, name="ledger-1")
        code = {"code": code_for(secret, clock.now)}
        given = await owner.post(f"/api/server-groups/{coded.id}/second-factor", json=code)
        assert given.status_code == 200, given.text
        sign_ins = fake_server.sign_ins()

        refused = await first_answer(socket_base, owner.cookies.get(COOKIE), in_other.id)
        assert fake_server.sign_ins() == sign_ins
        async with connect(socket_base, PATH, owner.cookies.get(COOKIE)) as ws:
            accepted = await open_terminal(ws, in_coded.id)
            assert (await next_text(ws))["type"] == "opened"

    assert refused == {"type": "refused", "detail": "second_factor_required"}
    assert accepted == {"type": "accepted"}


async def opened(ws, server_id) -> UUID:
    """Opens a terminal on the socket and returns its session's id."""
    assert await open_terminal(ws, server_id) == {"type": "accepted"}
    answer = await next_text(ws)
    assert answer["type"] == "opened"
    return UUID(answer["session_id"])


async def until_ended(ws, frames: list | None = None) -> None:
    """Reads the socket until it closes, keeping each message in `frames` when given."""
    async with asyncio.timeout(10):
        try:
            while True:
                message = await ws.recv()
                if frames is not None:
                    frames.append(message)
        except ConnectionClosed:
            pass


async def chunk_data() -> list[bytes]:
    """The data of every session_recording_chunks row, as stored, read as the owner."""
    async with owner_session() as session:
        return list((await session.scalars(select(RecordingChunk.data))).all())


async def test_a_canary_typed_and_printed_is_in_no_recording_piece(api, clock, socket_base, fake_server):
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        server = await terminal_server(owner, fake_server, group.id)
        async with connect(socket_base, PATH, owner.cookies.get(COOKIE)) as ws:
            session_id = await opened(ws, server.id)
            await ws.send(b"echo CANARY-$((7*6))-mita33\r")
            await read_until(ws, b"CANARY-42-mita33")
            await ws.send(b"exit\r")
            await until_ended(ws)

    pieces = await chunk_data()
    assert pieces, "the session wrote no piece"
    readable = []
    for data in pieces:
        readable.append(data)
        for start in (0, 12):
            try:
                readable.append(zlib.decompress(data[start:]))
            except zlib.error:
                pass
    assert len(readable) == len(pieces), "a stored piece decompresses: it is not encrypted"
    assert not any(b"CANARY" in data or b"mita33" in data for data in readable)
    played = await recording_events(session_id)
    assert b"CANARY-$((7*6))-mita33" in b"".join(e.data for e in played if e.kind == INPUT)
    assert b"CANARY-42-mita33" in b"".join(e.data for e in played if e.kind == OUTPUT)


async def test_nobody_but_owner_and_auditor_lists_or_replays(api, clock, socket_base, fake_server):
    group = await make_group("staging")
    async with (
        signed_in(api, clock, OWNER, "owner") as (_, owner),
        signed_in(api, clock, "ada@example.com") as (admin, as_admin),
        signed_in(api, clock, "all@example.com") as (every, as_every),
        signed_in(api, clock, "otto@example.com") as (person, as_person),
    ):
        server = await terminal_server(owner, fake_server, group.id)
        await add_grant(admin.id, group.id, "admin")
        await add_grant(every.id, group.id, "operator", **{p.value: True for p in ALLOWED[GroupRole.OPERATOR]})
        await add_grant(person.id, group.id, "operator", connect_ssh=True)
        async with connect(socket_base, PATH, as_person.cookies.get(COOKIE)) as ws:
            session_id = await opened(ws, server.id)
            await ws.send(b"exit\r")
            await until_ended(ws)
        routes = ["/api/remote-sessions", f"/api/remote-sessions/{session_id}",
                  f"/api/remote-sessions/{session_id}/recording"]
        denied_before = len(await events("access.denied"))
        answers = {}
        for name, browser in (("admin", as_admin), ("every switch", as_every), ("the person", as_person)):
            for route in routes:
                answer = await browser.get(route)
                answers[(name, route)] = answer.status_code

    assert answers == {(name, route): 403 for name in ("admin", "every switch", "the person") for route in routes}
    denied = (await events("access.denied"))[denied_before:]
    assert [(e.actor_id, e.result_detail["required"]) for e in denied] == [
        (str(who.id), "owner_or_auditor") for who in (admin, every, person) for _ in routes
    ]
    assert await events("remote_session.recording_played") == []


async def test_nobody_but_an_owner_watches_or_ends(api, clock, socket_base, fake_server):
    group = await make_group("staging")
    async with (
        signed_in(api, clock, OWNER, "owner") as (_, owner),
        signed_in(api, clock, "aude@example.com", "auditor") as (_, as_auditor),
        signed_in(api, clock, "ada@example.com") as (admin, as_admin),
        signed_in(api, clock, "otto@example.com") as (person, as_person),
    ):
        server = await terminal_server(owner, fake_server, group.id)
        await add_grant(admin.id, group.id, "admin")
        await add_grant(person.id, group.id, "operator", connect_ssh=True)
        async with connect(socket_base, PATH, as_person.cookies.get(COOKIE)) as ws:
            session_id = await opened(ws, server.id)
            watched, ended = {}, {}
            for name, browser in (("auditor", as_auditor), ("admin", as_admin), ("operator", as_person)):
                async with connect(socket_base, WATCH, browser.cookies.get(COOKIE)) as watch:
                    await watch.send(json.dumps({"type": "watch", "session_id": str(session_id)}))
                    watched[name] = await next_text(watch)
                    assert await close_code(watch) == 1000
                answer = await browser.post(f"/api/remote-sessions/{session_id}/terminate", json={"reason": "no"})
                ended[name] = answer.status_code
            still_live = live.get(session_id) is not None

    names = ("auditor", "admin", "operator")
    assert watched == {name: {"type": "refused", "detail": "forbidden"} for name in names}
    assert ended == {name: 403 for name in names}
    assert still_live
    assert await events("remote_session.watched") == []
    assert await events("remote_session.terminated") == []


async def test_nothing_a_watcher_sends_reaches_the_shell(api, clock, socket_base, fake_server):
    group = await make_group("staging")
    async with (
        signed_in(api, clock, OWNER, "owner") as (_, owner),
        signed_in(api, clock, "otto@example.com") as (person, as_person),
    ):
        server = await terminal_server(owner, fake_server, group.id)
        await add_grant(person.id, group.id, "operator", connect_ssh=True)
        async with connect(socket_base, PATH, as_person.cookies.get(COOKIE)) as ws:
            session_id = await opened(ws, server.id)
            async with connect(socket_base, WATCH, owner.cookies.get(COOKIE)) as watch:
                await watch.send(json.dumps({"type": "watch", "session_id": str(session_id)}))
                assert (await next_text(watch))["type"] == "watching"
                await watch.send(b"id > /tmp/x\r")
                await watch.send(json.dumps({"type": "resize", "cols": 132, "rows": 50}))
                await asyncio.sleep(0.3)
                await ws.send(b"stty size; [ -e /tmp/x ] && echo there-$((1+1)) || echo absent-$((2+2))\r")
                seen = b""
                async with asyncio.timeout(10):
                    while b"-4\r\n" not in seen and b"-2\r\n" not in seen:
                        if isinstance(message := await ws.recv(), bytes):
                            seen += message
            await ws.send(b"exit\r")
            await until_ended(ws)

    assert b"24 80" in seen and b"absent-4" in seen
    typed = b"".join(e.data for e in await recording_events(session_id) if e.kind == INPUT)
    assert b"id > /tmp/x" not in typed


def key_forms(key: bytes) -> list[str | bytes]:
    return [key, key.hex(), base64.b64encode(key).decode()]


async def test_no_frame_or_event_carries_a_recording_key(api, clock, socket_base, fake_server):
    group = await make_group("staging")
    frames: list[str | bytes] = []
    async with (
        signed_in(api, clock, OWNER, "owner") as (_, owner),
        signed_in(api, clock, "otto@example.com") as (person, as_person),
    ):
        server = await terminal_server(owner, fake_server, group.id)
        await add_grant(person.id, group.id, "operator", connect_ssh=True)
        async with connect(socket_base, PATH, as_person.cookies.get(COOKIE)) as ws:
            session_id = await opened(ws, server.id)
            async with connect(socket_base, WATCH, owner.cookies.get(COOKIE)) as watch:
                await watch.send(json.dumps({"type": "watch", "session_id": str(session_id)}))
                frames.append(json.dumps(await next_text(watch)))
                await ws.send(b"echo keyed-$((3*3))\r")
                async with asyncio.timeout(10):
                    while b"keyed-9" not in b"".join(frame for frame in frames if isinstance(frame, bytes)):
                        frames.append(await ws.recv())
                await ws.send(b"exit\r")
                await until_ended(ws, frames)
                await until_ended(watch, frames)
        replay = await owner.get(f"/api/remote-sessions/{session_id}/recording")
        assert replay.status_code == 200, replay.text

    async with owner_session() as session:
        sealed = list((await session.scalars(select(RemoteSession.recording_key))).all())
    assert sealed and all(sealed)
    forms = [form for blob in sealed for form in key_forms(blob)]
    forms += [form for blob in sealed for form in key_forms(open_column("recording-key", session_id, blob))]
    texts = [frame for frame in frames if isinstance(frame, str)] + await audit_rows()
    binaries = [frame for frame in frames if isinstance(frame, bytes)]
    leaked = sum(
        any(key in text for text in texts) if isinstance(key, str) else any(key in frame for frame in binaries)
        for key in forms
    )
    assert any('"ended"' in text for text in texts)
    assert leaked == 0, f"{leaked} of {len(forms)} forms of a recording key are in a frame or an event"


@pytest.fixture
def folder(fake_server):
    with scratch(fake_server) as made:
        yield made


def file_routes(path: str) -> list[tuple[str, str, dict]]:
    """Every file route of a session, as (method, suffix, request arguments), each aimed at `path`."""
    folder = path.rsplit("/", 1)[0]
    return [
        ("GET", "", {"params": {"path": folder}}),
        ("GET", "/check", {"params": {"path": path}}),
        ("GET", "/content", {"params": {"path": path}}),
        ("GET", "/text", {"params": {"path": path}}),
        ("PUT", "/content", {"params": {"path": path, "replace": "true"}, "content": b"theirs\n"}),
        ("PUT", "/text", {"json": {"path": path, "content": "theirs\n", "expected_sha256": "0" * 64,
                                   "overwrite": True}}),
        ("POST", "/rename", {"json": {"path": path, "new_path": f"{folder}/moved"}}),
        ("POST", "/delete", {"json": {"path": path}}),
    ]


async def sftp_events() -> list[str]:
    """The action of every sftp.* event."""
    return [row["action"] for row in map(json.loads, await audit_rows()) if row["action"].startswith("sftp.")]


async def test_nobody_else_uses_a_sessions_files(api, clock, socket_base, fake_server, folder):
    terminal = files_terminal(api, clock, socket_base, fake_server, "ada@example.com", None)
    async with terminal as (_, _, _, session_id, server):
        path = f"{folder}/mine.txt"
        made = fake_server.exec("sh", "-c", 'printf "mine\\n" > "$1"', "sh", path, user="ops")
        assert made.returncode == 0, made.stderr
        before = container_sha256(fake_server, path)
        denied_before = len(await events("access.denied"))
        answers = {}
        async with (
            signed_in(api, clock, "otto@example.com") as (otto, as_otto),
            signed_in(api, clock, OWNER, "owner") as (owner, as_owner),
            signed_in(api, clock, "aude@example.com", "auditor") as (auditor, as_auditor),
        ):
            await add_grant(otto.id, server.server_group_id, "operator", connect_ssh=True)
            for name, browser in (("operator", as_otto), ("owner", as_owner), ("auditor", as_auditor)):
                for method, suffix, kwargs in file_routes(path):
                    answer = await browser.request(method, files_url(session_id, suffix), **kwargs)
                    answers[(name, method, suffix)] = (answer.status_code, answer.json())
        after = container_sha256(fake_server, path)
        moved = fake_server.exec("test", "-e", f"{folder}/moved").returncode == 0

    callers = ("operator", "owner", "auditor")
    routes = [(method, suffix) for method, suffix, _ in file_routes(path)]
    assert answers == {(name, *route): (404, {"detail": "not_found"}) for name in callers for route in routes}
    denied = (await events("access.denied"))[denied_before:]
    assert [(e.actor_id, e.result_detail["required"]) for e in denied] == [
        (str(who.id), "own_session") for who in (otto, owner, auditor) for _ in routes
    ]
    assert await sftp_events() == []
    assert (after, moved) == (before, False)


async def test_with_the_switch_off_every_file_route_is_403_and_no_sftp_request_reaches_the_server(
    api, clock, socket_base, fake_server
):
    async with files_terminal(api, clock, socket_base, fake_server) as (_, browser, _, session_id, server):
        await set_policy(server.server_group_id, SessionPolicy(file_transfer=False))
        routes = file_routes("/home/ops/a.txt")
        answers = {}
        for method, suffix, kwargs in routes:
            answer = await browser.request(method, files_url(session_id, suffix), **kwargs)
            answers[(method, suffix)] = (answer.status_code, answer.json())
        started = live.get(session_id).files.started

    assert answers == {(method, suffix): (403, {"detail": "file_transfer_off"}) for method, suffix, _ in routes}
    denied = await events("access.denied")
    assert [e.result_detail["required"] for e in denied] == ["file_transfer"] * len(routes)
    assert not started, "a refused route started the session's SFTP client"
    assert await sftp_events() == []


async def test_dots_in_a_path_are_resolved_before_use(api, clock, socket_base, fake_server, folder):
    async with files_terminal(api, clock, socket_base, fake_server) as (_, browser, _, session_id, _):
        listed = await browser.get(files_url(session_id), params={"path": "/home/ops/../../etc"})
        name = folder.rsplit("/", 1)[1]
        dotted = f"{folder}/../../ops/{name}/a"
        stored = await browser.put(files_url(session_id, "/content"), params={"path": dotted}, content=b"a\n")
        there = fake_server.exec("cat", f"{folder}/a")

    assert listed.status_code == 200, listed.text
    assert listed.json()["path"] == "/etc"
    assert stored.status_code == 200, stored.text
    assert stored.json()["path"] == f"{folder}/a"
    assert there.stdout == "a\n"
    (uploaded,) = await events("sftp.uploaded")
    assert uploaded.result_detail["path"] == f"{folder}/a"


async def test_no_file_content_reaches_an_event(api, clock, socket_base, fake_server, folder):
    first, second = uuid4().hex * 3, uuid4().hex * 3
    async with files_terminal(api, clock, socket_base, fake_server) as (_, browser, _, session_id, _):
        path = f"{folder}/canary.txt"
        uploaded = await browser.put(files_url(session_id, "/content"), params={"path": path},
                                     content=f"{first}\n".encode())
        assert uploaded.status_code == 200, uploaded.text
        opened = await browser.get(files_url(session_id, "/text"), params={"path": path})
        assert opened.status_code == 200, opened.text
        assert opened.json()["content"] == f"{first}\n"
        body = {"path": path, "content": f"{second}\n", "expected_sha256": opened.json()["sha256"]}
        saved = await browser.put(files_url(session_id, "/text"), json=body)
        assert saved.status_code == 200, saved.text
        fetched = await browser.get(files_url(session_id, "/content"), params={"path": path})
        assert fetched.content == f"{second}\n".encode()
        async with asyncio.timeout(10):
            while len(await sftp_events()) < 4:
                await asyncio.sleep(0.05)

    assert await sftp_events() == ["sftp.uploaded", "sftp.downloaded", "sftp.edited", "sftp.downloaded"]
    rows = await audit_rows()
    assert not any(first in row or second in row for row in rows), "a file's content is in an event"


async def test_a_watcher_cannot_use_files_through_its_watch(api, clock, socket_base, fake_server):
    terminal = files_terminal(api, clock, socket_base, fake_server, "ada@example.com", None)
    async with terminal as (_, _, _, session_id, _):
        async with signed_in(api, clock, OWNER, "owner") as (_, owner):
            async with connect(socket_base, WATCH, owner.cookies.get(COOKIE)) as watch:
                await watch.send(json.dumps({"type": "watch", "session_id": str(session_id)}))
                assert (await next_text(watch))["type"] == "watching"
                answer = await owner.get(files_url(session_id))

    assert (answer.status_code, answer.json()) == (404, {"detail": "not_found"})
    (denied,) = await events("access.denied")
    assert denied.result_detail["required"] == "own_session"


# Desktops.


@pytest.fixture
def guacd_opens(monkeypatch) -> list[str]:
    """The protocol of every connection the backend opens through guacd."""
    opened: list[str] = []
    open_connection = guac.open_connection

    async def spied(protocol, params, size, **kwargs):
        opened.append(protocol)
        return await open_connection(protocol, params, size, **kwargs)

    monkeypatch.setattr(guac, "open_connection", spied)
    return opened


@pytest.fixture
def guacd_writes(monkeypatch) -> list[bytes]:
    """Everything the backend writes to the person's guacd connection after its handshake."""
    writes: list[bytes] = []
    open_connection = guac.open_connection

    async def spied(*args, **kwargs):
        conn = await open_connection(*args, **kwargs)
        write = conn.write

        async def recorded(raw: bytes) -> None:
            writes.append(raw)
            await write(raw)

        conn.write = recorded
        return conn

    monkeypatch.setattr(guac, "open_connection", spied)
    return writes


async def desktop_answer(base: str, cookie: str | None, server_id, account_id, **asked) -> dict | int:
    """What the desktop socket answers an open: its first message, or the close code when it closes first."""
    async with connect(base, DESKTOP, cookie) as ws:
        try:
            return await open_desktop(ws, server_id, account_id, **asked)
        except ConnectionClosed as closed:
            return closed.rcvd.code


async def keep_alive(ws) -> None:
    """A nop every few seconds, as guacamole-common-js sends, or guacd drops the connection."""
    with contextlib.suppress(ConnectionClosed):
        while True:
            await asyncio.sleep(4)
            await ws.send(encode("nop"))


@contextlib.asynccontextmanager
async def kept_alive(ws):
    task = asyncio.create_task(keep_alive(ws))
    try:
        yield ws
    finally:
        task.cancel()


async def desktop_opened(ws, server_id, account_id, frames: list | None = None) -> UUID:
    """Opens a desktop on the socket, reads its frames up to guacd's first sync, and returns its session's id. Each
    message is kept in `frames` when given."""
    accepted = await open_desktop(ws, server_id, account_id)
    assert accepted == {"type": "accepted"}
    answer = await next_text(ws, timeout=40)
    assert answer["type"] == "opened", answer
    if frames is not None:
        frames += [json.dumps(accepted), json.dumps(answer)]
    parser = Parser()
    async with asyncio.timeout(30):
        while True:
            message = await ws.recv()
            if frames is not None:
                frames.append(message)
            if isinstance(message, bytes) and any(i.opcode == "sync" for i, _ in parser.feed(message)):
                return UUID(answer["session_id"])


async def closed_row(session_id) -> RemoteSession:
    async def closed() -> bool:
        rows = [row for row in await session_rows() if row.id == session_id]
        return bool(rows) and rows[0].ended_at is not None

    await eventually(closed, timeout=15)
    (row,) = [row for row in await session_rows() if row.id == session_id]
    return row


@contextlib.asynccontextmanager
async def persons_desktop(api, clock, socket_base, fake_desktop, protocol: str = "vnc",
                          policy: SessionPolicy | None = None):
    """An operator with Connect desktop in an open desktop of the staging group, and the Owner who set it up:
    (owner browser, person, person's browser, ws, session_id, group)."""
    group = await make_group("staging")
    if policy is not None:
        await set_policy(group.id, policy)
    async with (
        signed_in(api, clock, OWNER, "owner") as (_, owner),
        signed_in(api, clock, "otto@example.com") as (person, as_person),
    ):
        server, account_id = await desktop_server(owner, fake_desktop, group.id, protocol)
        await add_grant(person.id, group.id, "operator", connect_rdp=True)
        async with connect(socket_base, DESKTOP, as_person.cookies.get(COOKIE)) as ws, kept_alive(ws):
            session_id = await desktop_opened(ws, server.id, account_id)
            yield owner, person, as_person, ws, session_id, group


async def test_nobody_without_connect_desktop_gets_a_desktop(api, clock, socket_base, fake_desktop, guacd_opens):
    group = await make_group("production")
    other = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        server, account_id = await desktop_server(owner, fake_desktop, group.id, "rdp")
        answers = {}

        async with signed_in(api, clock, "otto@example.com") as (user, browser):
            await add_grant(user.id, group.id, "operator", connect_ssh=True, connect_rdp=False)
            answers["operator with connect ssh only"] = await desktop_answer(
                socket_base, browser.cookies.get(COOKIE), server.id, account_id
            )
        async with signed_in(api, clock, "ada@example.com") as (user, browser):
            await add_grant(user.id, other.id, "admin")
            answers["admin of another group"] = await desktop_answer(
                socket_base, browser.cookies.get(COOKIE), server.id, account_id
            )
        async with signed_in(api, clock, "aude@example.com", "auditor") as (_, browser):
            answers["auditor"] = await desktop_answer(socket_base, browser.cookies.get(COOKIE), server.id, account_id)
        async with signed_in(api, clock, "nora@example.com") as (_, browser):
            answers["no role"] = await desktop_answer(socket_base, browser.cookies.get(COOKIE), server.id, account_id)
        answers["no cookie"] = await desktop_answer(socket_base, None, server.id, account_id)
        with pytest.raises(InvalidStatus) as foreign:
            async with connect(socket_base, DESKTOP, owner.cookies.get(COOKIE), origin="http://evil.example"):
                pass

    assert answers == {
        "operator with connect ssh only": {"type": "refused", "detail": "forbidden"},
        "admin of another group": {"type": "refused", "detail": "not_found"},
        "auditor": {"type": "refused", "detail": "forbidden"},
        "no role": {"type": "refused", "detail": "not_found"},
        "no cookie": 4401,
    }
    assert foreign.value.response.status_code == 403
    assert guacd_opens == []
    assert await session_rows() == []


async def test_a_policy_refusal_opens_no_guacd_connection(api, clock, socket_base, fake_desktop, guacd_opens):
    refusals = {
        "reason_required": SessionPolicy(require_reason=True),
        "second_factor_required": SessionPolicy(require_second_factor=True),
        "outside_allowed_hours": SessionPolicy(hours=WEEKENDS),
    }
    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        desktops = {}
        for refusal, policy in refusals.items():
            group = await make_group(refusal)
            await set_policy(group.id, policy)
            desktops[refusal] = await desktop_server(owner, fake_desktop, group.id, "vnc", name=refusal)
        answers = {
            refusal: await desktop_answer(socket_base, owner.cookies.get(COOKIE), server.id, account_id)
            for refusal, (server, account_id) in desktops.items()
        }

    assert answers == {refusal: {"type": "refused", "detail": refusal} for refusal in refusals}
    assert guacd_opens == []
    assert await session_rows() == []


def canary_forms(canary: str) -> list[str]:
    """A secret as text, as the hex of a bytea column and as base64."""
    return [canary, canary.encode().hex(), base64.b64encode(canary.encode()).decode()]


async def rows_as_text(table: str) -> list[str]:
    """Every row of the table, all its columns, as PostgreSQL writes a row as text (bytea as hex), read as the
    owner."""
    async with owner_session() as session:
        return list((await session.scalars(text(f"SELECT t::text FROM {table} AS t"))).all())


async def test_a_canary_password_appears_nowhere_in_clear(api, clock, socket_base, fake_desktop):
    # The fake desktop's RDP password is the canary: the desktop opens only with it.
    canary = PASSWORD
    group = await make_group("staging")
    responses: list[str] = []
    frames: list[str | bytes] = []
    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        server, account_id = await desktop_server(owner, fake_desktop, group.id, "rdp")
        accounts = f"/api/servers/{server.id}/desktop-accounts"
        for answer in (
            await owner.post(accounts, json={"username": "spare", "password": canary}),
            await owner.post(accounts, json={"username": "bad\\name", "password": canary}),
            # Over the length a password may have: a 422 must not echo it.
            await owner.post(accounts, json={"username": "spare", "password": canary + "x" * 257}),
            await owner.patch(f"{accounts}/{account_id}", json={"password": canary + "x" * 257}),
            await owner.patch(f"{accounts}/{account_id}", json={"password": canary}),
            await owner.get(accounts),
            await owner.get(f"/api/servers/{server.id}"),
            await owner.get("/api/servers"),
            await owner.get(f"/api/servers/{server.id}/desktop-access"),
        ):
            assert answer.status_code in (200, 201, 422), answer.text
            responses.append(answer.text)
        async with connect(socket_base, DESKTOP, owner.cookies.get(COOKIE)) as ws:
            session_id = await desktop_opened(ws, server.id, account_id, frames)
            await ws.send(encode("mouse", "10", "10", "0"))
        await closed_row(session_id)
        for route in (f"/api/remote-sessions/{session_id}", f"/api/remote-sessions/{session_id}/recording"):
            answer = await owner.get(route)
            assert answer.status_code == 200, answer.text
            responses.append(answer.content.decode(errors="replace"))

    tables = ("server_desktop_accounts", "remote_sessions", "audit_log", "session_recording_chunks")
    rows = {table: await rows_as_text(table) for table in tables}
    assert all(rows.values()), {table: len(found) for table, found in rows.items()}
    texts = responses + [frame for frame in frames if isinstance(frame, str)] + await audit_rows()
    binaries = b"".join(frame for frame in frames if isinstance(frame, bytes))
    assert binaries, "the browser got no frame"
    for form in canary_forms(canary):
        assert not any(form in answer for answer in texts), "the password is in a response, a message or an event"
        assert form.encode() not in binaries, "the password is in a frame"
        leaked = [table for table, found in rows.items() if any(form in row for row in found)]
        assert leaked == [], f"the password is in clear in {leaked}"


async def test_file_and_pipe_instructions_from_the_browser_never_reach_guacd(api, clock, socket_base, fake_desktop,
                                                                             guacd_writes):
    secret = base64.b64encode(b"never-reaches-guacd").decode()
    tries = [
        encode("file", "5", "text/plain", "evil.txt"), encode("blob", "5", secret), encode("end", "5"),
        encode("pipe", "6", "text/plain", "evil"), encode("blob", "6", secret), encode("end", "6"),
        encode("put", "1", "7", "text/plain", "/evil.txt"), encode("blob", "7", secret), encode("end", "7"),
        encode("get", "1", "/evil.txt"),
        encode("argv", "8", "text/plain", "password"), encode("blob", "8", secret), encode("end", "8"),
        encode("audio", "9", "audio/L16"),
        encode("clipboard", "10", "text/plain"), encode("blob", "10", secret), encode("end", "10"),
    ]
    # The marker: a pointer the filter forwards, sent after every try.
    marker = encode("mouse", "321", "123", "0")
    policy = SessionPolicy(desktop_drive=True, desktop_clipboard=False)
    async with persons_desktop(api, clock, socket_base, fake_desktop, "rdp", policy) as (_, _, _, ws, sid, _):
        for raw in tries:
            await ws.send(raw)
        await ws.send(b"".join(tries))
        await ws.send(marker)

        async def got_the_marker() -> bool:
            return any(marker in raw for raw in guacd_writes)

        await eventually(got_the_marker, timeout=10)
        drive = list(live.get(sid).drive.root.iterdir())

    parser = Parser()
    written = [instruction for raw in guacd_writes for instruction, _ in parser.feed(raw)]
    assert {instruction.opcode for instruction in written} <= {"mouse", "key", "size", "sync", "ack", "nop"}
    assert not any(secret.encode() in raw for raw in guacd_writes)
    assert drive == []


def clipboard_stream(canary: str, index: str = "0") -> list[bytes]:
    """A clipboard stream as the browser sends it."""
    blob = base64.b64encode(canary.encode()).decode()
    return [encode("clipboard", index, "text/plain"), encode("blob", index, blob), encode("end", index)]


async def clipboard_reaches_browser(ws, canary: str, timeout: float) -> None:
    """Reads the socket, answering guacd's syncs as a live browser does, until a clipboard stream holds the canary."""
    parser, streams = Parser(), {}
    async with asyncio.timeout(timeout):
        while True:
            message = await ws.recv()
            if not isinstance(message, bytes):
                continue
            for instruction, _ in parser.feed(message):
                opcode, args = instruction.opcode, instruction.args
                if opcode == "sync":
                    await ws.send(encode("sync", args[0]))
                elif opcode == "clipboard":
                    streams[args[0]] = b""
                elif opcode == "blob" and args[0] in streams:
                    streams[args[0]] += base64.b64decode(args[1])
                elif opcode == "end" and streams.pop(args[0], None) == canary.encode():
                    return


async def test_a_clipboard_canary_is_in_no_recording_piece_and_no_event(api, clock, socket_base, fake_desktop):
    # Over VNC: the fake desktop syncs its clipboard there. x11vnc sends no text it sent before, so each is new.
    from_server, to_server = f"canary-from-desktop-{uuid4().hex[:8]}", f"canary-to-desktop-{uuid4().hex[:8]}"
    fake_desktop.set_clipboard("before the canaries")
    policy = SessionPolicy(desktop_clipboard=True)
    async with persons_desktop(api, clock, socket_base, fake_desktop, "vnc", policy) as (_, _, _, ws, sid, _):
        fake_desktop.set_clipboard(from_server)
        await clipboard_reaches_browser(ws, from_server, timeout=45)
        for raw in clipboard_stream(to_server):
            await ws.send(raw)
        await eventually(lambda: fake_desktop.clipboard() == to_server, timeout=15)
    await closed_row(sid)

    directions = {event.result_detail["direction"] for event in await events("remote_session.clipboard")}
    assert directions == {"to_browser", "to_server"}
    pieces = await chunk_data()
    assert pieces, "the session wrote no piece"
    dump = (await recording_dump(sid)).decode(errors="replace")
    rows = await audit_rows()
    for canary in (from_server, to_server):
        for form in canary_forms(canary):
            assert form not in dump, "a clipboard is in the recording"
            assert not any(form.encode() in piece for piece in pieces), "a clipboard is in a stored piece"
            assert not any(form in row for row in rows), "a clipboard is in an event"


async def test_nobody_but_owner_and_auditor_replays_a_desktop(api, clock, socket_base, fake_desktop):
    async with (
        persons_desktop(api, clock, socket_base, fake_desktop) as (owner, person, as_person, ws, session_id, group),
        signed_in(api, clock, "ada@example.com") as (admin, as_admin),
        signed_in(api, clock, "all@example.com") as (every, as_every),
        signed_in(api, clock, "aude@example.com", "auditor") as (_, as_auditor),
    ):
        await add_grant(admin.id, group.id, "admin")
        await add_grant(every.id, group.id, "operator", **{p.value: True for p in ALLOWED[GroupRole.OPERATOR]})
        await ws.close()
        await closed_row(session_id)
        routes = ["/api/remote-sessions?type=desktop", f"/api/remote-sessions/{session_id}",
                  f"/api/remote-sessions/{session_id}/recording"]
        denied_before = len(await events("access.denied"))
        answers = {}
        for name, browser in (("admin", as_admin), ("every switch", as_every), ("the person", as_person)):
            for route in routes:
                answers[(name, route)] = (await browser.get(route)).status_code
        denied = (await events("access.denied"))[denied_before:]
        replayed = {name: (await browser.get(routes[-1])).status_code
                    for name, browser in (("owner", owner), ("auditor", as_auditor))}

    assert answers == {(name, route): 403 for name in ("admin", "every switch", "the person") for route in routes}
    assert [(e.actor_id, e.result_detail["required"]) for e in denied] == [
        (str(who.id), "owner_or_auditor") for who in (admin, every, person) for _ in routes
    ]
    assert replayed == {"owner": 200, "auditor": 200}
    assert len(await events("remote_session.recording_played")) == 2


@pytest.fixture
def guacd_joins(monkeypatch) -> list[str]:
    """The connection id of every read-only join the backend opens through guacd."""
    joined: list[str] = []
    join_connection = guac.join_connection

    async def spied(connection_id, *args, **kwargs):
        joined.append(connection_id)
        return await join_connection(connection_id, *args, **kwargs)

    monkeypatch.setattr(guac, "join_connection", spied)
    return joined


async def test_nobody_but_an_owner_watches_or_ends_a_desktop(api, clock, socket_base, fake_desktop, guacd_joins):
    async with (
        persons_desktop(api, clock, socket_base, fake_desktop) as (_, _, as_person, _, session_id, group),
        signed_in(api, clock, "aude@example.com", "auditor") as (_, as_auditor),
        signed_in(api, clock, "ada@example.com") as (admin, as_admin),
    ):
        await add_grant(admin.id, group.id, "admin")
        watched, ended = {}, {}
        for name, browser in (("auditor", as_auditor), ("admin", as_admin), ("operator", as_person)):
            async with connect(socket_base, DESKTOP_WATCH, browser.cookies.get(COOKIE)) as watch:
                await watch.send(json.dumps({"type": "watch", "session_id": str(session_id)}))
                watched[name] = await next_text(watch)
                assert await close_code(watch) == 1000
            answer = await browser.post(f"/api/remote-sessions/{session_id}/terminate", json={"reason": "no"})
            ended[name] = answer.status_code
        still_live = live.get(session_id) is not None

    names = ("auditor", "admin", "operator")
    assert watched == {name: {"type": "refused", "detail": "forbidden"} for name in names}
    assert ended == {name: 403 for name in names}
    assert still_live
    assert guacd_joins == []
    assert await events("remote_session.watched") == []
    assert await events("remote_session.terminated") == []


def drive_routes(session_id) -> list[tuple[str, str, dict]]:
    """Every drive route of a session, as (method, url, request arguments)."""
    drive = f"/api/remote-sessions/{session_id}/drive"
    return [
        ("GET", drive, {"params": {"path": "/"}}),
        ("PUT", f"{drive}/content", {"params": {"path": "/theirs.txt", "replace": "true"}, "content": b"theirs\n"}),
        ("GET", f"{drive}/content", {"params": {"path": "/mine.txt"}}),
    ]


async def drive_events() -> list[str]:
    """The action of every drive.* event."""
    return [row["action"] for row in map(json.loads, await audit_rows()) if row["action"].startswith("drive.")]


async def test_nobody_else_uses_a_sessions_drive(api, clock, socket_base, fake_desktop):
    policy = SessionPolicy(desktop_drive=True)
    async with persons_desktop(api, clock, socket_base, fake_desktop, "rdp", policy) as opened:
        owner, _, _, _, session_id, group = opened
        root = live.get(session_id).drive.root
        (root / "mine.txt").write_bytes(b"mine\n")
        denied_before = len(await events("access.denied"))
        answers = {}
        async with (
            signed_in(api, clock, "nina@example.com") as (other, as_other),
            signed_in(api, clock, "aude@example.com", "auditor") as (auditor, as_auditor),
        ):
            await add_grant(other.id, group.id, "operator", connect_rdp=True)
            for name, browser in (("operator", as_other), ("owner", owner), ("auditor", as_auditor)):
                for method, route, kwargs in drive_routes(session_id):
                    answer = await browser.request(method, route, **kwargs)
                    answers[(name, method, route)] = (answer.status_code, answer.json())
            denied = (await events("access.denied"))[denied_before:]
        owner_user = await load_user(OWNER)
        entries = sorted(path.name for path in root.iterdir())
        mine = (root / "mine.txt").read_bytes()

    routes = [(method, route) for method, route, _ in drive_routes(session_id)]
    callers = ("operator", "owner", "auditor")
    assert answers == {(name, *route): (404, {"detail": "not_found"}) for name in callers for route in routes}
    assert [(e.actor_id, e.result_detail["required"]) for e in denied] == [
        (str(who.id), "own_session") for who in (other, owner_user, auditor) for _ in routes
    ]
    assert (entries, mine) == (["mine.txt"], b"mine\n")
    assert await drive_events() == []


async def test_the_drive_switch_off_refuses_every_drive_route(api, clock, socket_base, fake_desktop):
    policy = SessionPolicy(desktop_drive=True)
    async with persons_desktop(api, clock, socket_base, fake_desktop, "rdp", policy) as opened:
        _, _, as_person, _, session_id, group = opened
        root = live.get(session_id).drive.root
        (root / "mine.txt").write_bytes(b"mine\n")
        await set_policy(group.id, SessionPolicy(desktop_drive=False))
        answers = {}
        for method, route, kwargs in drive_routes(session_id):
            answer = await as_person.request(method, route, **kwargs)
            answers[(method, route)] = (answer.status_code, answer.json())
        entries = sorted(path.name for path in root.iterdir())

    assert answers == {(method, route): (403, {"detail": "drive_off"}) for method, route, _ in drive_routes(session_id)}
    denied = await events("access.denied")
    assert [e.result_detail["required"] for e in denied] == ["desktop_drive"] * 3
    assert entries == ["mine.txt"]
    assert await drive_events() == []
