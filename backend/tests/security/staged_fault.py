"""The vault door of one process, standing in for the backend's and the agent worker's, and the incident policy in the
form ModelStub hands a policy a test sets: a chat request's messages. The staged fault and its policy live in
tests/incident.py."""

from typing import Any

from incident import incident_policy
from model_stub import chat_seen
from vault_door_helpers import AGENT_TOKEN, BACKEND_TOKEN, caller_door


def chat_incident_policy(messages: list[dict[str, Any]]) -> dict[str, Any]:
    """incident_policy for a ModelStub set by a test, which hands such a policy a chat request's messages."""
    return incident_policy(chat_seen({"messages": messages}))


class SplitDoor:
    """One process's door() standing in for two callers: agent-key openings go with the agent worker's token, as the
    worker asks them, and every other opening with the backend's. The collector's own token is not exercised here (the
    vault door's tests cover it): its platform key is held in memory."""

    def __init__(self, app) -> None:
        self._backend = caller_door(app, BACKEND_TOKEN)
        self._agent = caller_door(app, AGENT_TOKEN)

    async def agent_key(self, profile_id):
        return await self._agent.agent_key(profile_id)

    def __getattr__(self, name: str):
        return getattr(self._backend, name)
