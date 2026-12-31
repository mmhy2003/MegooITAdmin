"""The gateway's audit events. A refused token is recorded with its reason and the caller's address, never with what
was sent. A tool call is recorded with the tool, its checked arguments and counts, never with the data it read."""

from typing import Any
from uuid import UUID

from app.audit import Actor, Event, Result, RiskClass, Source, Target
from app.gateway.identity import Identity, actor
from app.inventory.models import Server

GATEWAY = Actor.system("gateway")
TOOL_CALL_RUN = "tool_call.run"
TOOL_CALL_FAILED = "tool_call.failed"
TOOL_CALL_BLOCKED = "tool_call.blocked"
TOOL_CALL_REJECTED = "tool_call.rejected"
APPROVAL_REQUESTED = "approval.requested"
ACCESS_DENIED = "gateway.access_denied"


def access_denied(source: Source, reason: str) -> Event:
    """A caller at the door with a missing or wrong token, or one for an ended session, a write-up that does not run or
    a disabled person."""
    return Event(
        action=ACCESS_DENIED, actor=GATEWAY, result=Result.FAILURE, source=source, result_detail={"reason": reason}
    )


def tool_call_event(
    action: str,
    identity: Identity,
    tool_call_id: UUID | None,
    *,
    result: Result,
    risk_class: RiskClass | None,
    server: Server | None,
    detail: dict[str, Any],
    source: Source,
    group_id: UUID | None = None,
) -> Event:
    """One tool call, by the agent on behalf of its person, in the context of the one server it named, if any, or of
    the server group of its several servers. A platform token's call is the gateway's own, on behalf of the same
    person. An unknown tool has no tool call ID and no risk class."""
    context = {"agent_session_id": str(identity.session_id)}
    if tool_call_id is not None:
        context["tool_call_id"] = str(tool_call_id)
    target = None
    if server is not None:
        context["server_group_id"] = str(server.server_group_id)
        target = Target(type="server", id=str(server.id), name=server.name)
    elif group_id is not None:
        context["server_group_id"] = str(group_id)
    return Event(
        action=action,
        actor=GATEWAY if identity.purpose == "platform" else actor(identity),
        on_behalf_of=identity.person,
        result=result,
        target=target,
        context=context,
        source=source,
        result_detail=detail,
        risk_class=risk_class,
    )
