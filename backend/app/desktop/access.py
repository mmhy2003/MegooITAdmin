"""Who may open a desktop: the first refusal of an attempt, in a fixed order. Pure: no database, no clock of its own."""

from datetime import datetime

from app.desktop.models import DesktopAccount
from app.desktop.params import Protocol
from app.inventory.models import Server
from app.remote.policy import SessionPolicy, allowed_at, clean_reason
from app.ssh.hostkeys import is_certificate


def first_desktop_refusal(
    *,
    server: Server,
    protocol: Protocol | None,
    account_count: int,
    account: DesktopAccount | None,
    open_count: int,
    max_open: int,
    policy: SessionPolicy,
    reason: str | None,
    fresh: bool,
    now: datetime,
) -> str | None:
    """Why an attempt to open a desktop is refused, the first check that fails, or None. Only RDP checks the pinned
    certificate: a VNC server has none."""
    if protocol is None or account_count == 0:
        return "desktop_off"
    if protocol == "rdp":
        if server.host_key is None or not is_certificate(server.host_key):
            return "host_key_not_pinned"
        if server.host_key_changed_at is not None:
            return "host_key_changed"
    if account is None or account.server_id != server.id:
        return "account_not_allowed"
    if open_count >= max_open:
        return "too_many_sessions"
    if not allowed_at(policy.hours, now):
        return "outside_allowed_hours"
    if policy.require_reason and clean_reason(reason) is None:
        return "reason_required"
    if policy.require_second_factor and not fresh:
        return "second_factor_required"
    return None
