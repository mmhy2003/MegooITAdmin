"""The gateway's audit events. A refused token is recorded with its reason and the caller's address, never with what
was sent."""

from app.audit import Actor, Event, Result, Source

GATEWAY = Actor.system("gateway")
TOOL_CALL_RUN = "tool_call.run"
TOOL_CALL_FAILED = "tool_call.failed"
TOOL_CALL_BLOCKED = "tool_call.blocked"
ACCESS_DENIED = "gateway.access_denied"


def access_denied(source: Source, reason: str) -> Event:
    """A caller at the door with a missing or wrong token, or one for an ended session or a disabled person."""
    return Event(
        action=ACCESS_DENIED, actor=GATEWAY, result=Result.FAILURE, source=source, result_detail={"reason": reason}
    )
