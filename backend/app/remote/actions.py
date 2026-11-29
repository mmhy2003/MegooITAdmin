"""The audit action names of terminal sessions and of a group's remote access policy."""

REMOTE_SESSION_OPENED = "remote_session.opened"
REMOTE_SESSION_CLOSED = "remote_session.closed"

SESSION_ACTIONS = frozenset({REMOTE_SESSION_OPENED, REMOTE_SESSION_CLOSED})

SERVER_GROUP_SESSION_POLICY_CHANGED = "server_group.session_policy_changed"

ALL_ACTIONS = SESSION_ACTIONS | {SERVER_GROUP_SESSION_POLICY_CHANGED}
