"""The audit action names of terminal sessions, of their recordings and of a group's remote access policy."""

REMOTE_SESSION_OPENED = "remote_session.opened"
REMOTE_SESSION_CLOSED = "remote_session.closed"

SESSION_ACTIONS = frozenset({REMOTE_SESSION_OPENED, REMOTE_SESSION_CLOSED})

REMOTE_SESSION_RECORDING_PLAYED = "remote_session.recording_played"
REMOTE_SESSION_WATCHED = "remote_session.watched"
REMOTE_SESSION_TERMINATED = "remote_session.terminated"
REMOTE_SESSION_RECORDING_DELETED = "remote_session.recording_deleted"

RECORDING_ACTIONS = frozenset(
    {
        REMOTE_SESSION_RECORDING_PLAYED,
        REMOTE_SESSION_WATCHED,
        REMOTE_SESSION_TERMINATED,
        REMOTE_SESSION_RECORDING_DELETED,
    }
)

SERVER_GROUP_SESSION_POLICY_CHANGED = "server_group.session_policy_changed"

ALL_ACTIONS = SESSION_ACTIONS | RECORDING_ACTIONS | {SERVER_GROUP_SESSION_POLICY_CHANGED}
