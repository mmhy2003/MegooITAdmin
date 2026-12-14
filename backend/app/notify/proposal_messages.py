"""The words of a proposal notice: one waiting proposal in, the email, chat and JSON texts out.

A notice is a summary only. Nothing here takes a command, a path, a reason, an effect or an undo, and the view has no
field for them, so a notice cannot carry one.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

RISK_WORD = {"server_read": "Server read", "change": "Change", "destructive": "Destructive"}
MAX_SERVERS = 5


@dataclass(frozen=True)
class ProposalView:
    """One waiting proposal, as a notice tells it."""

    id: UUID
    risk_class: str  # the strictest live approval's
    step_count: int
    servers: list[str]  # in run order, each once
    group_name: str
    person: str  # the person of the agent session
    expires_at: datetime
    url: str | None  # the proposal in the inbox; None without an App address


def servers_text(view: ProposalView) -> str:
    shown = ", ".join(view.servers[:MAX_SERVERS])
    more = len(view.servers) - MAX_SERVERS
    return f"{shown} and {more} more" if more > 0 else shown


def steps_text(n: int) -> str:
    return "1 step" if n == 1 else f"{n} steps"


def _expires(view: ProposalView) -> datetime:
    return view.expires_at.astimezone(UTC)


def chat_text(view: ProposalView) -> str:
    """The text of a Slack or Telegram message."""
    text = (
        f"Proposal waiting: {RISK_WORD[view.risk_class]}, {steps_text(view.step_count)} on {servers_text(view)}"
        f" ({view.group_name}), for {view.person}. Expires {_expires(view):%H:%M} UTC."
    )
    return f"{text} {view.url}" if view.url else text


def email_subject(view: ProposalView) -> str:
    return f"[{RISK_WORD[view.risk_class]}] Proposal waiting: {servers_text(view)} ({view.group_name})"


def email_body(view: ProposalView) -> str:
    return "\n".join(
        [
            "A proposal is waiting for a decision.",
            "",
            f"Risk class: {RISK_WORD[view.risk_class]}",
            f"Servers: {servers_text(view)} ({view.group_name})",
            f"Steps: {view.step_count}",
            f"For: {view.person}",
            f"Expires: {_expires(view):%Y-%m-%d %H:%M} UTC",
            f"Open: {view.url}" if view.url else "Open: the Approvals page of MegooITAdmin",
        ]
    )


def generic_json(view: ProposalView) -> dict[str, Any]:
    proposal: dict[str, Any] = {
        "id": str(view.id),
        "risk_class": view.risk_class,
        "step_count": view.step_count,
        "servers": list(view.servers),
        "group": view.group_name,
        "for": view.person,
        "expires_at": _expires(view).isoformat(),
    }
    if view.url is not None:
        proposal["url"] = view.url
    return {"version": 1, "event": "proposal_waiting", "text": chat_text(view), "proposal": proposal}
