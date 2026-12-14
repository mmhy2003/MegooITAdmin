"""The audit action names of a group's approval policy, of the decisions people take on proposals, of the first look
at a waiting one, and of the per-server allowlist of exact commands."""

APPROVAL_POLICY_CHANGED = "server_group.approval_policy_changed"

APPROVAL_GRANTED = "approval.granted"
APPROVAL_EDITED = "approval.edited"
APPROVAL_REJECTED = "approval.rejected"
APPROVAL_EXPIRED = "approval.expired"
APPROVAL_VIEWED = "approval.viewed"

ALLOWLIST_ADDED = "allowlist.added"
ALLOWLIST_REMOVED = "allowlist.removed"
