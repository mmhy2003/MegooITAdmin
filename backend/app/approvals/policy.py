"""A group's approval policy, read from and written to its row."""

from app.approvals.schemas import ApprovalPolicy
from app.inventory.models import ServerGroup


def policy_of(group: ServerGroup) -> ApprovalPolicy:
    return ApprovalPolicy(
        destructive_approval=group.destructive_approval, own_session_approvals=group.own_session_approvals
    )


def apply(group: ServerGroup, policy: ApprovalPolicy) -> None:
    group.destructive_approval = policy.destructive_approval
    group.own_session_approvals = policy.own_session_approvals
