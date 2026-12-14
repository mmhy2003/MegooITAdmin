from dataclasses import fields, replace
from datetime import UTC, datetime, timedelta, timezone
from uuid import UUID

from app.notify.proposal_messages import (
    ProposalView,
    chat_text,
    email_body,
    email_subject,
    generic_json,
    servers_text,
    steps_text,
)

PROPOSAL_ID = UUID("00000000-0000-0000-0000-0000000000aa")
URL = f"https://a.example/approvals?proposal={PROPOSAL_ID}"
EXPIRES_AT = datetime(2026, 12, 14, 14, 32, tzinfo=UTC)
VIEW = ProposalView(
    id=PROPOSAL_ID,
    risk_class="change",
    step_count=1,
    servers=["web-1"],
    group_name="Production",
    person="Sara Ali",
    expires_at=EXPIRES_AT,
    url=URL,
)
SEVEN = [f"db-{n}" for n in range(1, 8)]


def test_the_chat_text_with_a_link():
    assert chat_text(VIEW) == (
        f"Proposal waiting: Change, 1 step on web-1 (Production), for Sara Ali. Expires 14:32 UTC. {URL}"
    )


def test_the_chat_text_without_a_link_ends_at_the_time():
    assert chat_text(replace(VIEW, url=None)) == (
        "Proposal waiting: Change, 1 step on web-1 (Production), for Sara Ali. Expires 14:32 UTC."
    )


def test_more_than_five_servers_are_counted():
    assert servers_text(replace(VIEW, servers=SEVEN)) == "db-1, db-2, db-3, db-4, db-5 and 2 more"
    assert servers_text(replace(VIEW, servers=SEVEN[:5])) == "db-1, db-2, db-3, db-4, db-5"
    assert "3 steps on db-1, db-2, db-3, db-4, db-5 and 2 more (Production)" in chat_text(
        replace(VIEW, servers=SEVEN, step_count=3)
    )


def test_steps_text():
    assert steps_text(1) == "1 step"
    assert steps_text(2) == "2 steps"


def test_the_email_subject():
    view = replace(VIEW, risk_class="destructive", servers=["db-01", "db-02"])
    assert email_subject(view) == "[Destructive] Proposal waiting: db-01, db-02 (Production)"


def test_the_email_body_with_a_link():
    view = replace(VIEW, risk_class="destructive", step_count=2, servers=["db-01", "db-02"])
    assert email_body(view).split("\n") == [
        "A proposal is waiting for a decision.",
        "",
        "Risk class: Destructive",
        "Servers: db-01, db-02 (Production)",
        "Steps: 2",
        "For: Sara Ali",
        "Expires: 2026-12-14 14:32 UTC",
        f"Open: {URL}",
    ]


def test_the_email_body_without_a_link():
    assert email_body(replace(VIEW, url=None)).split("\n")[-1] == "Open: the Approvals page of MegooITAdmin"


def test_the_generic_json():
    view = replace(VIEW, servers=SEVEN, step_count=3)
    assert generic_json(view) == {
        "version": 1,
        "event": "proposal_waiting",
        "text": chat_text(view),
        "proposal": {
            "id": str(PROPOSAL_ID),
            "risk_class": "change",
            "step_count": 3,
            "servers": SEVEN,
            "group": "Production",
            "for": "Sara Ali",
            "expires_at": "2026-12-14T14:32:00+00:00",
            "url": URL,
        },
    }


def test_the_generic_json_leaves_the_url_out_without_an_address():
    assert "url" not in generic_json(replace(VIEW, url=None))["proposal"]


def test_a_server_read_proposal():
    view = replace(VIEW, risk_class="server_read")
    assert chat_text(view).startswith("Proposal waiting: Server read, ")
    assert email_subject(view).startswith("[Server read] ")


def test_a_non_utc_time_is_shown_in_utc():
    view = replace(VIEW, url=None, expires_at=datetime(2026, 12, 14, 16, 32, tzinfo=timezone(timedelta(hours=2))))
    assert chat_text(view).endswith("Expires 14:32 UTC.")
    assert "Expires: 2026-12-14 14:32 UTC" in email_body(view)
    assert generic_json(view)["proposal"]["expires_at"] == "2026-12-14T14:32:00+00:00"


def test_a_view_has_no_field_for_a_command_path_or_reason():
    names = {f.name for f in fields(ProposalView)}
    assert names == {"id", "risk_class", "step_count", "servers", "group_name", "person", "expires_at", "url"}
