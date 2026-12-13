"""The approval rule: what approving a proposal takes, and why a reader's approval would be refused. Pure."""

from uuid import uuid4

import pytest

from app.approvals.policy import approval_rule

READER = uuid4()
OTHER = uuid4()


def rule(**overrides):
    arguments = {
        "risk_classes": ["change"],
        "destructive_approval": "two_approvers",
        "own_session_approvals": True,
        "own_session": False,
        "first_approver_id": None,
        "reader_id": READER,
    }
    return approval_rule(**{**arguments, **overrides})


@pytest.mark.parametrize(
    ("risk_classes", "destructive_approval", "needed", "with_code"),
    [
        ({"change"}, "one_with_code", 1, False),
        ({"change"}, "two_approvers", 1, False),
        ({"change"}, "two_approvers_with_codes", 1, False),
        ({"server_read", "destructive"}, "one_with_code", 1, True),
        ({"server_read", "destructive"}, "two_approvers", 2, False),
        ({"server_read", "destructive"}, "two_approvers_with_codes", 2, True),
    ],
)
def test_the_group_rule_sets_the_approvals_and_the_code(risk_classes, destructive_approval, needed, with_code):
    found = rule(risk_classes=risk_classes, destructive_approval=destructive_approval)
    assert (found.needed, found.with_code, found.refusal) == (needed, with_code, None)


def test_the_own_session_is_refused_first_when_the_group_forbids_it():
    found = rule(own_session=True, own_session_approvals=False, first_approver_id=READER)
    assert found.refusal == "own_session_not_allowed"


def test_the_own_session_is_allowed_when_the_group_lets_it():
    assert rule(own_session=True, own_session_approvals=True).refusal is None


def test_the_first_approver_cannot_be_the_second():
    found = rule(risk_classes=["destructive"], destructive_approval="two_approvers", first_approver_id=READER)
    assert (found.refusal, found.given) == ("second_approver_needed", 1)


def test_another_person_after_a_first_approval_is_not_refused():
    found = rule(risk_classes=["destructive"], destructive_approval="two_approvers", first_approver_id=OTHER)
    assert (found.refusal, found.given, found.needed) == (None, 1, 2)


def test_no_approver_yet_gives_none():
    assert rule().given == 0
