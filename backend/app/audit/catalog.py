"""The categories the Audit page filters events by. An action belongs to a category through its first dotted segment
(its prefix), unless it is one of the explicit actions a category claims, such as the refusals that make up
"Blocked actions"."""

from dataclasses import dataclass

from sqlalchemy import ColumnElement, and_, false, func, not_, or_

from app.audit.models import AuditEvent


@dataclass(frozen=True)
class Category:
    key: str
    label: str
    prefixes: tuple[str, ...]
    actions: frozenset[str] = frozenset()


CATEGORIES: tuple[Category, ...] = (
    Category(
        "blocked",
        "Blocked actions",
        (),
        frozenset(
            {
                "access.denied",
                "gateway.access_denied",
                "relay.access_denied",
                "executor.access_denied",
                "vault.access_denied",
                "tool_call.blocked",
                "execution.refused",
            }
        ),
    ),
    Category("audit", "The audit itself", ("audit", "audit_view")),
    Category("accounts", "Sign-in and accounts", ("auth", "user")),
    Category("inventory", "Servers and groups", ("server", "server_group", "platform")),
    Category("remote", "Remote sessions and files", ("remote_session", "sftp", "drive")),
    Category("processes", "Processes and services", ("processes", "protected_processes", "units", "containers")),
    Category("logs", "Logs", ("logs", "log_view", "log_allowlist")),
    Category(
        "monitoring",
        "Monitoring and alerts",
        ("alert", "alert_rule", "notification", "notification_channel", "notification_email"),
    ),
    Category(
        "agents",
        "AI agents",
        (
            "agent_profile",
            "agent_session",
            "agent_message",
            "decision_model",
            "embedding_model",
            "tool_call",
            "gateway",
        ),
    ),
    Category("approvals", "Approvals", ("approval", "allowlist")),
    Category("executions", "Executions", ("execution", "executor")),
    Category("knowledge", "Knowledge base", ("kb_entry",)),
    Category("secrets", "Secrets and vault", ("secret", "vault")),
    Category("search", "Search", ("search",)),
)
OTHER = Category("other", "Other", ())
# The names a system actor goes by, for the actor filter.
SYSTEM_COMPONENTS = ("backend", "cli", "collector", "executor", "gateway", "approvals", "logs", "relay", "indexer")

_BY_KEY = {category.key: category for category in CATEGORIES}
_EXPLICIT = {action: category for category in CATEGORIES for action in category.actions}
_BY_PREFIX = {prefix: category for category in CATEGORIES for prefix in category.prefixes}
_ALL_EXPLICIT = sorted(_EXPLICIT)
_ALL_PREFIXES = sorted(_BY_PREFIX)


def category_of(action: str) -> Category:
    """The category of an action: its explicit category first, then its prefix's, else OTHER."""
    if action in _EXPLICIT:
        return _EXPLICIT[action]
    return _BY_PREFIX.get(action.split(".", 1)[0], OTHER)


def _prefix() -> ColumnElement[str]:
    return func.split_part(AuditEvent.action, ".", 1)


def category_condition(key: str) -> ColumnElement[bool]:
    """The condition on audit_log that selects the events of one category. An unknown key raises ValueError."""
    if key == OTHER.key:
        return and_(_prefix().not_in(_ALL_PREFIXES), AuditEvent.action.not_in(_ALL_EXPLICIT))
    category = _BY_KEY.get(key)
    if category is None:
        raise ValueError(f"unknown audit category: {key}")
    by_prefix = (
        and_(_prefix().in_(category.prefixes), not_(AuditEvent.action.in_(_ALL_EXPLICIT)))
        if category.prefixes
        else false()
    )
    explicit = AuditEvent.action.in_(sorted(category.actions)) if category.actions else false()
    return or_(by_prefix, explicit)
