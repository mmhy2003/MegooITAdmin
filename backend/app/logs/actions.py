"""The audit action names of the log file allowlist an Admin manages, of the log streams people open, of the log
views they save and of a unit's last log lines they read."""

LOG_ALLOWLIST_PATTERN_ADDED = "log_allowlist.pattern_added"
LOG_ALLOWLIST_PATTERN_REMOVED = "log_allowlist.pattern_removed"

ALLOWLIST_ACTIONS = frozenset({LOG_ALLOWLIST_PATTERN_ADDED, LOG_ALLOWLIST_PATTERN_REMOVED})

LOGS_STREAM_OPENED = "logs.stream_opened"
LOGS_STREAM_CLOSED = "logs.stream_closed"

STREAM_ACTIONS = frozenset({LOGS_STREAM_OPENED, LOGS_STREAM_CLOSED})

LOG_VIEW_CREATED = "log_view.created"
LOG_VIEW_UPDATED = "log_view.updated"
LOG_VIEW_DELETED = "log_view.deleted"

VIEW_ACTIONS = frozenset({LOG_VIEW_CREATED, LOG_VIEW_UPDATED, LOG_VIEW_DELETED})

LOGS_UNIT_LINES_READ = "logs.unit_lines_read"
