"""What the dispatcher offers a read tool beyond the plain ones: the call's context with the embedding model, and a say
in what is recorded. A tool with `recorded` keeps only what that names of the arguments as sent, in the row and in the
event alike, whether the call ran, was refused by its schema or was refused by the tool."""

import json
from datetime import datetime
from uuid import UUID, uuid4

import pytest
from auth_helpers import events
from conftest import owner_session
from gateway_helpers import call, gateway_settings, make_inventory, mcp_client, running
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from app.agents.models import ToolCall
from app.audit import RiskClass, Source
from app.gateway import dispatch
from app.gateway.dispatch import CallContext, ToolRefused, ToolResult, ToolSpec
from app.gateway.embedding import EmbeddingModels
from app.gateway.identity import identify
from app.gateway.main import create_app

BODY = "the canary sings"
ENTRY = UUID("5b0f3c1e-7d2a-4c55-9a51-0d6f5a1c2b3d")


class NoteArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    body: str


def body_length(sent: dict) -> dict:
    return {"body_length": len(sent.get("body", ""))}


def spec_of(**fields) -> ToolSpec:
    return ToolSpec(
        name="note", description="Notes.", arguments=NoteArgs, risk_class=RiskClass.PLATFORM_READ, **fields
    )


def answering(result: ToolResult):
    async def run(db, identity, args, now: datetime) -> ToolResult:
        return result

    return run


def refusing(refused: ToolRefused):
    async def run(db, identity, args, now: datetime) -> ToolResult:
        raise refused

    return run


@pytest.fixture
async def inventory(clean_auth):
    return await make_inventory()


@pytest.fixture
def call_note(inventory, gateway_sessions):
    """Serves a gateway whose only tool is the given one, and calls it as the admin's agent."""

    async def send(spec: ToolSpec, arguments: dict) -> tuple[bool, dict]:
        app = create_app(gateway_settings(), sessions=gateway_sessions, tools={spec.name: spec})
        async with running(app) as url, mcp_client(url, inventory.admin_token) as session:
            return await call(session, spec.name, arguments)

    return send


async def recorded_call(action: str):
    """The one tool_calls row and the one event of `action`."""
    async with owner_session() as session:
        [row] = (await session.scalars(select(ToolCall))).all()
    [event] = await events(action)
    return row, event


def assert_no_canary(row: ToolCall, event) -> None:
    assert "canary" not in json.dumps([row.arguments, row.detail, event.result_detail, event.context])


async def test_a_run_in_tool_gets_the_calls_context(call_note):
    seen: list[CallContext] = []

    async def run_in(db, identity, args: NoteArgs, now: datetime, context: CallContext) -> ToolResult:
        seen.append(context)
        return ToolResult(answer={"length": len(args.body)}, counts={"notes": 1, "meaning_search": "off"})

    assert await call_note(spec_of(run_in=run_in), {"body": BODY}) == (False, {"length": len(BODY)})

    [context] = seen
    assert isinstance(context, CallContext)
    assert isinstance(context.embedding, EmbeddingModels)
    row, event = await recorded_call("tool_call.run")
    assert row.arguments == {"body": BODY}
    assert event.result_detail == {
        "tool": "note",
        "arguments": {"body": BODY},
        "notes": 1,
        "meaning_search": "off",
        "truncated": False,
    }


async def test_a_run_in_tool_without_a_context_is_a_mistake_of_the_caller(inventory, gateway_sessions):
    async def run_in(db, identity, args, now: datetime, context: CallContext) -> ToolResult:
        raise AssertionError("ran without a context")

    async with gateway_sessions() as session:
        identity = await identify(session, inventory.admin_session)

    with pytest.raises(RuntimeError, match="note needs the call's context"):
        await dispatch.call(
            gateway_sessions, identity, "note", {"body": BODY}, Source(), {"note": spec_of(run_in=run_in)}
        )


async def test_a_success_records_only_what_the_tool_keeps(call_note):
    spec = spec_of(run=answering(ToolResult(answer={"ok": True}, counts={"notes": 1})), recorded=body_length)

    assert await call_note(spec, {"body": BODY}) == (False, {"ok": True})

    row, event = await recorded_call("tool_call.run")
    assert row.arguments == {"body_length": len(BODY)}
    assert event.result_detail == {
        "tool": "note",
        "arguments": {"body_length": len(BODY)},
        "notes": 1,
        "truncated": False,
    }
    assert_no_canary(row, event)


async def test_refused_arguments_record_only_what_the_tool_keeps(call_note):
    spec = spec_of(run=answering(ToolResult(answer={}, counts={})), recorded=body_length)

    assert await call_note(spec, {"body": BODY, "canary": "x"}) == (True, {"error": "invalid_arguments"})

    row, event = await recorded_call("tool_call.failed")
    assert (row.state, row.detail) == ("failed", "invalid_arguments")
    assert row.arguments == {"body_length": len(BODY)}
    assert event.result_detail == {"tool": "note", "reason": "invalid_arguments", "arguments": ["body_length"]}
    assert_no_canary(row, event)


async def test_a_refusal_records_only_what_the_tool_keeps(call_note, inventory):
    group_id = inventory.staging.server_group_id
    spec = spec_of(run=refusing(ToolRefused("version_conflict", group_id=group_id)), recorded=body_length)

    assert await call_note(spec, {"body": BODY}) == (True, {"error": "version_conflict"})

    row, event = await recorded_call("tool_call.failed")
    assert (row.state, row.detail) == ("failed", "version_conflict")
    assert row.arguments == {"body_length": len(BODY)}
    assert event.result_detail == {"tool": "note", "reason": "version_conflict"}
    assert event.context["server_group_id"] == str(group_id)
    assert_no_canary(row, event)


async def test_what_the_tool_learned_is_kept_with_the_arguments_and_the_group_is_the_events(call_note, inventory):
    group_id = inventory.staging.server_group_id
    learned = {"entry_id": str(ENTRY), "group": "staging"}
    result = ToolResult(answer={"ok": True}, counts={"version": 1}, group_id=group_id, recorded=learned)

    # What the tool learned wins over what was sent under the same name.
    spec = spec_of(run=answering(result), recorded=lambda sent: body_length(sent) | {"group": "STAGING"})
    assert await call_note(spec, {"body": BODY}) == (False, {"ok": True})

    row, event = await recorded_call("tool_call.run")
    assert row.arguments == {"body_length": len(BODY), **learned}
    assert event.result_detail == {
        "tool": "note",
        "arguments": {"body_length": len(BODY), **learned},
        "version": 1,
        "truncated": False,
    }
    assert event.context["server_group_id"] == str(group_id)
    assert event.target_type is None


async def test_a_blocked_entry_is_named_in_the_event_with_its_group(call_note):
    group_id = uuid4()
    refused = ToolRefused("entry_not_found", blocked=True, entry_id=ENTRY, group_id=group_id)

    assert await call_note(spec_of(run=refusing(refused)), {"body": "x"}) == (True, {"error": "entry_not_found"})

    row, event = await recorded_call("tool_call.blocked")
    assert (row.state, row.detail) == ("blocked", "not_visible")
    assert event.result_detail == {"tool": "note", "reason": "not_visible", "entry_id": str(ENTRY)}
    assert event.context["server_group_id"] == str(group_id)
    assert event.target_type is None
