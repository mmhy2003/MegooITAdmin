"""What the worker asks the gateway's recall before a turn, over MCP with the worker's own token: the person's last
message with its evidence, the evidence's servers and what the session was given before. A gateway that refuses, does
not answer, answers something else or takes too long gives nothing, and one warning without the message."""

import asyncio
import logging
import socket
from contextlib import asynccontextmanager
from dataclasses import replace
from uuid import uuid4

import pytest
from agents_helpers import make_session
from auth_helpers import events
from gateway_helpers import gateway_settings, make_inventory, running
from mcp import ClientSession
from mcp.types import CallToolResult

from app.agents.worker import knowledge
from app.gateway.dispatch import ToolRefused, ToolResult
from app.gateway.main import create_app
from app.gateway.tools.recall import MAX_ALREADY_GIVEN, MAX_MESSAGE, RECALL

SERVER, OTHER = str(uuid4()), str(uuid4())
ASKED = (1, "user", {"text": "web-1 is a zebra"})


def piece(server_id: str, label: str, text: str) -> dict:
    return {"kind": "logs", "server_id": server_id, "server": "web-1", "label": label, "text": text, "nonce": "e1"}


def entry(entry_id: str | None = None, version: int = 1) -> dict:
    return {
        "entry_id": entry_id or str(uuid4()),
        "version": version,
        "type": "resolution",
        "title": "Backups stopped",
        "state": "verified",
        "group": "staging",
        "servers": ["web-1"],
        "text": "ENOSPC: remove the old logs.",
        "note": None,
    }


def given(seq: int, *entries: dict) -> tuple[int, str, dict]:
    return (seq, "system", {"event": "knowledge_given", "reason": None, "nonce": "ab", "entries": list(entries)})


class Asking:
    """An agent session, and a gateway whose recall runs `run` on the arguments its schema let through."""

    def __init__(self, session_id, sessions, caplog):
        self.session_id = session_id
        self.sessions = sessions
        self.caplog = caplog
        self.asked = []  # the checked arguments of each call
        self.purposes = []

    async def run(self, args) -> dict:
        return {"entries": []}

    @asynccontextmanager
    async def _gateway(self):
        async def run_in(db, identity, args, now, context):
            self.asked.append(args.model_dump(mode="json"))
            self.purposes.append(identity.purpose)
            return ToolResult(answer=await self.run(args), counts={})

        tools = {"recall": replace(RECALL, run_in=run_in)}
        async with running(create_app(gateway_settings(), sessions=self.sessions, tools=tools)) as url:
            yield url

    async def ask(self, *rows, session_id=None) -> list[dict] | None:
        async with self._gateway() as url:
            return await self.ask_at(url, *rows, session_id=session_id)

    async def ask_at(self, url: str, *rows, session_id=None) -> list[dict] | None:
        settings = gateway_settings().model_copy(update={"gateway_url": url})
        return await knowledge.ask(settings, session_id or self.session_id, tuple(rows or [ASKED]))

    def warned(self) -> str:
        """The reason of the one warning, which holds the session's ID and nothing of the message."""
        [warning] = [each for each in self.caplog.records if each.name == knowledge.__name__]
        text = warning.getMessage()
        assert warning.levelno == logging.WARNING and warning.exc_info is None
        assert "zebra" not in text
        before, reason = text.split(" reason=")
        assert before == f"nothing was recalled session={self.session_id}"
        return reason


@pytest.fixture
async def asking(clean_auth, gateway_sessions, caplog):
    inventory = await make_inventory()
    return Asking(await make_session(inventory.owner, None), gateway_sessions, caplog)


async def test_the_question_is_the_last_message_with_its_evidence(asking):
    evidence = [
        piece(SERVER, "nginx", "No space left"),
        piece(OTHER, "Alert: Disk", "/ is full"),
        piece(SERVER, "syslog", "ENOSPC"),
    ]
    rows = [
        (3, "user", {"text": "And now?", "evidence": evidence}),
        (1, "user", {"text": "Earlier", "evidence": [piece(str(uuid4()), "old", "old")]}),
        (2, "assistant", {"text": "Fine.", "tool_calls": []}),
    ]

    assert await asking.ask(*rows) == []

    assert asking.asked == [
        {
            "message": "And now?\n\nnginx\nNo space left\n\nAlert: Disk\n/ is full\n\nsyslog\nENOSPC",
            "servers": [SERVER, OTHER],
            "given": [],
        }
    ]
    assert asking.purposes == ["platform"]
    assert [each for each in asking.caplog.records if each.name == knowledge.__name__] == []


async def test_a_long_message_is_cut_to_what_recall_takes(asking):
    evidence = [piece(SERVER, "nginx", "y" * MAX_MESSAGE)]
    assert await asking.ask((1, "user", {"text": "x" * 100, "evidence": evidence})) == []

    [asked] = asking.asked
    assert len(asked["message"]) == MAX_MESSAGE
    assert asked["message"].startswith("x" * 100 + "\n\nnginx\nyyy")


async def test_what_was_given_before_is_said_in_its_newest_version(asking):
    first, second = str(uuid4()), str(uuid4())
    rows = [ASKED, given(2, entry(first), entry(second)), given(5, entry(first, 3)), (6, "user", {"text": "And now?"})]

    assert await asking.ask(*rows) == []

    [asked] = asking.asked
    assert asked["given"] == [{"entry_id": second, "version": 1}, {"entry_id": first, "version": 3}]


async def test_no_more_is_said_to_be_given_than_recall_takes(asking):
    entries = [entry() for _ in range(MAX_ALREADY_GIVEN + 1)]

    assert await asking.ask(ASKED, given(2, *entries), (3, "user", {"text": "And now?"})) == []

    [asked] = asking.asked
    assert [each["entry_id"] for each in asked["given"]] == [each["entry_id"] for each in entries[1:]]


async def test_the_entries_come_as_recall_answers_them(asking):
    entries = [entry(), entry()]

    async def found(args) -> dict:
        return {"entries": entries}

    asking.run = found
    assert await asking.ask() == entries


async def test_a_refused_call_gives_nothing(asking):
    async def refuse(args) -> dict:
        raise ToolRefused("server_not_found")

    asking.run = refuse
    assert await asking.ask() is None
    assert asking.warned() == "server_not_found"


@pytest.mark.parametrize(
    "answer",
    [{}, {"entries": "zebra"}, {"entries": ["zebra"]}, {"entries": [{"title": "zebra"}]}],
)
async def test_an_answer_of_another_shape_gives_nothing(asking, answer):
    async def other(args) -> dict:
        return answer

    asking.run = other
    assert await asking.ask() is None
    assert asking.warned() == "bad_answer"


async def test_an_answer_without_content_gives_nothing(asking, monkeypatch):
    async def call_tool(self, name, arguments):
        return CallToolResult(content=[])

    monkeypatch.setattr(ClientSession, "call_tool", call_tool)
    assert await asking.ask() is None
    assert asking.warned() == "bad_answer"


async def test_a_refused_token_gives_nothing(asking):
    asking.session_id = uuid4()  # no such session
    assert await asking.ask() is None
    assert asking.warned() == "gateway_unavailable"
    assert len(await events("gateway.access_denied")) == 1


async def test_a_gateway_that_does_not_answer_gives_nothing(asking):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    assert await asking.ask_at(f"http://127.0.0.1:{port}") is None
    assert asking.warned() == "gateway_unavailable"


async def test_an_answer_that_takes_too_long_is_not_waited_for(asking, monkeypatch):
    async def slow(args) -> dict:
        await asyncio.sleep(1)
        return {"entries": [entry()]}

    asking.run = slow
    monkeypatch.setattr(knowledge, "RECALL_SECONDS", 0.05)
    async with asking._gateway() as url:
        started = asyncio.get_running_loop().time()
        assert await asking.ask_at(url) is None
        assert asyncio.get_running_loop().time() - started < 0.8
    assert asking.warned() == "timeout"
