"""The audit action names of the Processes tab: a person opening and closing it, the actions they take on a process,
and the protected process names an Admin manages; and of the actions on a server's units and containers."""

PROCESSES_VIEW_OPENED = "processes.view_opened"
PROCESSES_VIEW_CLOSED = "processes.view_closed"
PROCESSES_SIGNAL_SENT = "processes.signal_sent"
PROCESSES_PRIORITY_CHANGED = "processes.priority_changed"

PROCESS_ACTIONS = frozenset(
    {PROCESSES_VIEW_OPENED, PROCESSES_VIEW_CLOSED, PROCESSES_SIGNAL_SENT, PROCESSES_PRIORITY_CHANGED}
)

PROTECTED_NAME_ADDED = "protected_processes.name_added"
PROTECTED_NAME_REMOVED = "protected_processes.name_removed"

PROTECTED_NAME_ACTIONS = frozenset({PROTECTED_NAME_ADDED, PROTECTED_NAME_REMOVED})

UNITS_ACTION_SENT = "units.action_sent"
CONTAINERS_ACTION_SENT = "containers.action_sent"

WORKLOAD_ACTIONS = frozenset({UNITS_ACTION_SENT, CONTAINERS_ACTION_SENT})
