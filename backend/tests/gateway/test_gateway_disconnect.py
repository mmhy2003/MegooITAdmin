"""A caller that goes away while its tool call waits is noticed: the door alone reads the request's messages after the
body, and sets the call's caller_gone at the HTTP disconnect, so a waiting proposal can end as withdrawn."""

import asyncio
from contextlib import suppress
from datetime import datetime

import httpx
from gateway_helpers import TEST_KEY, gateway_settings, make_agent_session, make_person, running
from pydantic import BaseModel, ConfigDict

from app.audit import RiskClass
from app.gateway import dispatch, tokens
from app.gateway.dispatch import ToolResult, ToolSpec
from app.gateway.main import create_app

CALL = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "tools/call",
    "params": {"name": "wait_for_leave", "arguments": {}},
}


class NoArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


async def test_a_caller_that_goes_away_sets_caller_gone(clean_auth, gateway_sessions, monkeypatch):
    seen: dict[str, dispatch.CallContext] = {}
    started = asyncio.Event()
    real_call = dispatch.call

    async def watched_call(*args, context: dispatch.CallContext, **kwargs):
        seen["context"] = context
        return await real_call(*args, context=context, **kwargs)

    monkeypatch.setattr(dispatch, "call", watched_call)

    async def wait_for_leave(db, identity, args, now: datetime) -> ToolResult:
        started.set()
        # Bounded, so that a door that never sets caller_gone fails the test instead of holding the server's stop.
        with suppress(TimeoutError):
            await asyncio.wait_for(seen["context"].caller_gone.wait(), 5)
        return ToolResult(answer={}, counts={})

    spec = ToolSpec(
        name="wait_for_leave",
        description="Waits until its caller goes away.",
        arguments=NoArguments,
        risk_class=RiskClass.PLATFORM_READ,
        run=wait_for_leave,
    )
    token = tokens.make(TEST_KEY, await make_agent_session(await make_person("owner@example.com", "owner")))
    app = create_app(gateway_settings(), sessions=gateway_sessions, tools={spec.name: spec})
    async with running(app) as url:
        client = httpx.AsyncClient(
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
            }
        )
        posting = asyncio.create_task(client.post(url + "/mcp", json=CALL, timeout=30))
        await asyncio.wait_for(started.wait(), 5)
        await asyncio.sleep(0.5)
        posting.cancel()
        await client.aclose()

        await asyncio.wait_for(seen["context"].caller_gone.wait(), 2)
