"""A group's approval policy, read from and written to its row, and the rule it sets for approving a proposal."""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from app.approvals.schemas import ApprovalPolicy
from app.inventory.models import ServerGroup

CODE_RULES = ("one_with_code", "two_approvers_with_codes")
TWO_APPROVER_RULES = ("two_approvers", "two_approvers_with_codes")
ApprovalRefusal = Literal["own_session_not_allowed", "second_approver_needed"]


@dataclass(frozen=True)
class ApprovalRule:
    """What approving a proposal takes, and why this reader's approval would be refused."""

    needed: int  # 1, or 2 for a destructive proposal under a two-approver rule
    with_code: bool  # each approval needs a current authenticator code
    given: int  # 1 once a first approver is written on its rows, else 0
    refusal: ApprovalRefusal | None  # checked in this order: own session, then second approver


def approval_rule(
    *,
    risk_classes: Iterable[str],
    destructive_approval: str,
    own_session_approvals: bool,
    own_session: bool,
    first_approver_id: UUID | None,
    reader_id: UUID,
) -> ApprovalRule:
    destructive = "destructive" in set(risk_classes)
    needed = 2 if destructive and destructive_approval in TWO_APPROVER_RULES else 1
    with_code = destructive and destructive_approval in CODE_RULES
    refusal: ApprovalRefusal | None = None
    if own_session and not own_session_approvals:
        refusal = "own_session_not_allowed"
    elif first_approver_id is not None and first_approver_id == reader_id:
        refusal = "second_approver_needed"
    return ApprovalRule(needed, with_code, 0 if first_approver_id is None else 1, refusal)


def policy_of(group: ServerGroup) -> ApprovalPolicy:
    return ApprovalPolicy(
        destructive_approval=group.destructive_approval, own_session_approvals=group.own_session_approvals
    )


def apply(group: ServerGroup, policy: ApprovalPolicy) -> None:
    group.destructive_approval = policy.destructive_approval
    group.own_session_approvals = policy.own_session_approvals
