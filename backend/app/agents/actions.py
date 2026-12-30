"""The audit action names of agent profiles, the server groups' rule for them, and agent sessions."""

AGENT_PROFILE_CREATED = "agent_profile.created"
AGENT_PROFILE_CHANGED = "agent_profile.changed"
AGENT_PROFILE_DELETED = "agent_profile.deleted"
AGENT_PROFILE_TESTED = "agent_profile.tested"

SERVER_GROUP_AGENT_PROFILES_CHANGED = "server_group.agent_profiles_changed"

AGENT_SESSION_STARTED = "agent_session.started"
AGENT_SESSION_MESSAGE_SENT = "agent_session.message_sent"
AGENT_SESSION_STOP_REQUESTED = "agent_session.stop_requested"
AGENT_SESSION_TURN_ENDED = "agent_session.turn_ended"
AGENT_SESSION_ENDED = "agent_session.ended"
AGENT_SESSION_SANDBOX_STARTED = "agent_session.sandbox_started"
AGENT_SESSION_SANDBOX_ENDED = "agent_session.sandbox_ended"
AGENT_SESSION_WRITE_UP_ENDED = "agent_session.write_up_ended"

AGENT_MESSAGE_SENT = "agent_message.sent"
