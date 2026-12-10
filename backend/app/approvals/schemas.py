"""The shapes the approvals API reads and answers."""

from typing import Literal

from pydantic import BaseModel, ConfigDict


class ApprovalPolicy(BaseModel):
    """A group's approval policy: what approving a destructive proposal needs, and whether an approval given by the
    person whose agent session made the proposal counts."""

    model_config = ConfigDict(extra="forbid")

    destructive_approval: Literal["one_with_code", "two_approvers", "two_approvers_with_codes"]
    own_session_approvals: bool
