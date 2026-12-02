"""The audit action names of remote sessions, of their recordings, of their file actions, of a desktop's clipboard
and shared drive, and of a group's remote access policy."""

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

REMOTE_SESSION_CLIPBOARD = "remote_session.clipboard"

DESKTOP_ACTIONS = frozenset({REMOTE_SESSION_CLIPBOARD})

DRIVE_UPLOADED = "drive.uploaded"
DRIVE_DOWNLOADED = "drive.downloaded"

DRIVE_ACTIONS = frozenset({DRIVE_UPLOADED, DRIVE_DOWNLOADED})

SFTP_UPLOADED = "sftp.uploaded"
SFTP_DOWNLOADED = "sftp.downloaded"
SFTP_EDITED = "sftp.edited"
SFTP_RENAMED = "sftp.renamed"
SFTP_DELETED = "sftp.deleted"

FILE_ACTIONS = frozenset({SFTP_UPLOADED, SFTP_DOWNLOADED, SFTP_EDITED, SFTP_RENAMED, SFTP_DELETED})

# The events a session's Audit page lists as its actions: a terminal's files, a desktop's drive and clipboard.
SESSION_ACTIONS_LISTED = FILE_ACTIONS | DRIVE_ACTIONS | {REMOTE_SESSION_CLIPBOARD}

SERVER_GROUP_SESSION_POLICY_CHANGED = "server_group.session_policy_changed"

ALL_ACTIONS = (
    SESSION_ACTIONS
    | RECORDING_ACTIONS
    | DESKTOP_ACTIONS
    | DRIVE_ACTIONS
    | FILE_ACTIONS
    | {SERVER_GROUP_SESSION_POLICY_CHANGED}
)
