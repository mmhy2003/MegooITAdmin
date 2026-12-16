"""The relay's audit event. A refused token is recorded with its reason and the caller's address, never with what was
sent."""

from app.audit import Actor, Event, Result, Source

RELAY = Actor.system("relay")
ACCESS_DENIED = "relay.access_denied"


def access_denied(source: Source, reason: str) -> Event:
    """A sandbox at the relay with a missing or wrong token, or one for an ended session or a disabled person."""
    return Event(
        action=ACCESS_DENIED, actor=RELAY, result=Result.FAILURE, source=source, result_detail={"reason": reason}
    )
