"""Nobody without Connect SSH in a server's group gets a shell, a refusal opens no SSH connection, and no frame or event
carries the platform's private key. Recordings are stored encrypted, only Owners and Auditors list and replay them, only
Owners watch and end a live session, a watcher cannot type, and no frame or event carries a recording's key. Only the
person whose live terminal it is uses its files, from the sign-in that opened it, only while File transfer is on, and no
file content reaches an event."""

import asyncio
import base64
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
    make_group,
    make_user,
    other_client,
    sign_in,
    signed_in,
)
from conftest import owner_session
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
from sqlalchemy import select
from websockets.exceptions import ConnectionClosed, InvalidStatus

from app.access.permissions import ALLOWED, GroupRole
from app.auth.sessions import COOKIE
from app.main import create_app
from app.remote import live
from app.remote.models import RecordingChunk, RemoteSession
from app.remote.policy import SessionHours, SessionPolicy
from app.remote.recording import INPUT, OUTPUT
from app.remote.recording_crypto import unwrap_key
from app.ssh import keys

PATH = "/api/ws/terminal"
WATCH = "/api/ws/terminal/watch"
OWNER = "owner@example.com"
# The clock fixture's time, 2026-11-23 12:00 UTC, is a Monday.
WEEKENDS = SessionHours(days=[6, 7], **{"from": "08:00"}, to="18:00", time_zone="UTC")
# A line of base64 this long in the key file is key material, never a header.
KEY_LINE = re.compile(r"^[A-Za-z0-9+/=]{20,}$")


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


def key_lines() -> list[str]:
    """The base64 lines of the platform's private key file. Never printed: a failure names only how many leaked."""
    return [line for line in keys.key_path().read_text().splitlines() if KEY_LINE.match(line.strip())]


async def test_no_frame_or_event_carries_the_private_key(api, clock, socket_base, fake_server):
    lines = key_lines()
    assert lines, "the key file has no base64 lines"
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
        wrapped = list((await session.scalars(select(RemoteSession.recording_key))).all())
    assert wrapped and all(wrapped)
    forms = [form for blob in wrapped for form in key_forms(blob)]
    forms += [form for blob in wrapped for form in key_forms(unwrap_key(blob, session_id))]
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
