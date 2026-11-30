"""Shared helpers of the file route tests: a live terminal whose group allows file transfer, a scratch folder of ops on
the fake server, and a file's SHA-256 there."""

import uuid
from contextlib import asynccontextmanager, contextmanager
from uuid import UUID

from auth_helpers import add_grant, make_group, signed_in
from remote_helpers import next_text, open_terminal, set_policy, terminal_server
from socket_helpers import connect

from app.auth.sessions import COOKIE
from app.remote.policy import SessionPolicy

PATH = "/api/ws/terminal"


async def opened_terminal(ws, server_id) -> UUID:
    assert await open_terminal(ws, server_id) == {"type": "accepted"}
    opened = await next_text(ws)
    assert opened["type"] == "opened"
    return UUID(opened["session_id"])


@asynccontextmanager
async def files_terminal(api, clock, socket_base, fake_server, email="owner@example.com", role="owner"):
    """A signed-in person with a terminal open as ops on the fake server, in a group that allows file transfer. Yields
    the person, their browser, the terminal's socket, the session's id and the server. Without a platform role the
    person is an Admin of the group, with Connect SSH."""
    group = await make_group("staging")
    await set_policy(group.id, SessionPolicy(file_transfer=True))
    async with signed_in(api, clock, email, role) as (user, browser):
        if role is None:
            await add_grant(user.id, group.id, "admin")
        server = await terminal_server(browser, fake_server, group.id)
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            session_id = await opened_terminal(ws, server.id)
            yield user, browser, ws, session_id, server


@contextmanager
def scratch(fake_server):
    """A new folder of ops in its home, removed with what it holds on leaving."""
    folder = f"/home/ops/t-{uuid.uuid4().hex}"
    made = fake_server.exec("mkdir", folder, user="ops")
    assert made.returncode == 0, made.stderr
    try:
        yield folder
    finally:
        fake_server.exec("rm", "-rf", folder)


def container_sha256(fake_server, path: str) -> str:
    """The file's SHA-256 as the fake server computes it."""
    result = fake_server.exec("sha256sum", "--", path)
    assert result.returncode == 0, result.stderr
    return result.stdout.split()[0].lstrip("\\")


def files_url(session_id, suffix: str = "") -> str:
    return f"/api/remote-sessions/{session_id}/files{suffix}"
