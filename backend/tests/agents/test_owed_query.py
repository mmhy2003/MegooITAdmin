"""The worker's scan: the open sessions whose turn is owed, by the same rule as turn_state."""

import json
from uuid import UUID

import pytest
from approvals_helpers import as_role, make_user
from sqlalchemy import text

from app.agents.transcript import owed_sessions_query, turn_state

pytestmark = pytest.mark.usefixtures("clean_auth")

USER = ("user", {"text": "Check the disk"})
ASKED = ("assistant", {"text": None, "tool_calls": [{"id": "c1", "name": "list_servers", "arguments": {}}]})
ANSWERED = ("tool", {"call_id": "c1", "tool": "list_servers", "is_error": False, "answer": [], "nonce": "ab"})
REPLIED = ("assistant", {"text": "Fine.", "tool_calls": []})


def note(event: str) -> tuple[str, dict]:
    return ("system", {"event": event})


async def make_session(user_id: UUID, rows, *, ended: bool = False) -> UUID:
    """Inserts a session of the person with its transcript rows, as the owner."""
    session_id = await as_role(
        "INSERT INTO agent_sessions (id, user_id, profile_name, backend, model, ended_at)"
        " VALUES (gen_random_uuid(), :user, 'probe', 'litellm', 'probe-model',"
        " CASE WHEN :ended THEN now() END) RETURNING id",
        {"user": user_id, "ended": ended},
    )
    for role, content in rows:
        await as_role(
            "INSERT INTO agent_messages (id, session_id, role, content, author_id)"
            " VALUES (gen_random_uuid(), :session, :role, CAST(:content AS jsonb),"
            " CASE WHEN :role = 'user' THEN CAST(:user AS uuid) END)",
            {"session": session_id, "role": role, "content": json.dumps(content), "user": str(user_id)},
        )
    return session_id


async def test_the_scan_finds_exactly_the_owed_turns_of_open_sessions(worker_sessions):
    person = await make_user("scan@example.com")
    sessions = {
        "alone": await make_session(person, [USER]),
        "working": await make_session(person, [USER, ASKED, ANSWERED]),
        "replied": await make_session(person, [USER, ASKED, ANSWERED, REPLIED]),
        "stopping": await make_session(person, [USER, note("stop_requested")]),
        "stopped": await make_session(person, [USER, note("stop_requested"), note("turn_stopped")]),
        "failed": await make_session(person, [USER, ASKED, note("turn_failed")]),
        "limited": await make_session(person, [USER, note("limit_reached")]),
        "asked_again": await make_session(person, [USER, REPLIED, USER]),
        "empty": await make_session(person, []),
        "ended": await make_session(person, [USER, note("session_ended")], ended=True),
        "ended_owed": await make_session(person, [USER], ended=True),
    }

    async with worker_sessions() as db:
        found = set((await db.execute(owed_sessions_query())).scalars())
        expected = set()
        for session_id in sessions.values():
            rows = (
                await db.execute(
                    text(
                        "SELECT m.seq, m.role, m.content, s.ended_at IS NOT NULL FROM agent_sessions s"
                        " LEFT JOIN agent_messages m ON m.session_id = s.id WHERE s.id = :id ORDER BY m.seq"
                    ),
                    {"id": session_id},
                )
            ).all()
            ended = rows[0][3]
            transcript = [(seq, role, content) for seq, role, content, _ in rows if seq is not None]
            if not ended and turn_state(transcript).owed:
                expected.add(session_id)

    assert found == expected
    assert found == {sessions[name] for name in ("alone", "working", "stopping", "asked_again")}
