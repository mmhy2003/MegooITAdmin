"""Search: triggers that note every change of an indexed table in search_outbox, in the change's own transaction

Revision ID: 0043
Revises: 0042
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0043"
down_revision: str | None = "0042"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Both functions run with their owner's rights, so no service needs a right on the outbox.
ADD = """
CREATE FUNCTION search_outbox_add() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
-- Arguments: the outbox entity, the column that holds the item's ID, and 'hide' when the change takes rights away.
DECLARE
    item_id text;
BEGIN
    IF TG_OP = 'DELETE' THEN
        EXECUTE format('SELECT ($1).%I::text', TG_ARGV[1]) INTO item_id USING OLD;
    ELSE
        EXECUTE format('SELECT ($1).%I::text', TG_ARGV[1]) INTO item_id USING NEW;
    END IF;
    INSERT INTO public.search_outbox (entity, entity_id, hide_first)
    VALUES (TG_ARGV[0], item_id, TG_ARGV[2] = 'hide');
    RETURN NULL;
END
$$
"""
ADD_CALL = """
CREATE FUNCTION search_outbox_add_call() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
-- Only a tool call with an approval is a proposal.
BEGIN
    IF EXISTS (SELECT FROM public.approvals WHERE tool_call_id = NEW.id) THEN
        INSERT INTO public.search_outbox (entity, entity_id) VALUES ('proposal', NEW.id::text);
    END IF;
    RETURN NULL;
END
$$
"""


def _differ(*columns: str) -> str:
    old, new = (", ".join(f"{side}.{c}" for c in columns) for side in ("OLD", "NEW"))
    return f"ROW({old}) IS DISTINCT FROM ROW({new})"


SAME_GROUP = "OLD.server_group_id IS NOT DISTINCT FROM NEW.server_group_id"
# (table, what happened, event, condition, entity, ID column, hide)
TRIGGERS = (
    ("servers", "added", "INSERT OR DELETE", None, "server", "id", ""),
    ("servers", "changed", "UPDATE",
     f"{_differ('address', 'os', 'role')} AND OLD.name = NEW.name AND {SAME_GROUP}", "server", "id", ""),
    ("servers", "renamed", "UPDATE", f"OLD.name <> NEW.name AND {SAME_GROUP}", "server_and_linked", "id", ""),
    ("servers", "moved", "UPDATE", _differ("server_group_id"), "server_and_linked", "id", "hide"),
    ("server_tags", "any", "INSERT OR UPDATE OR DELETE", None, "server", "server_id", ""),
    ("server_groups", "added", "INSERT OR DELETE", None, "server_group", "id", ""),
    ("server_groups", "renamed", "UPDATE", "OLD.name <> NEW.name", "group_and_servers", "id", ""),
    ("server_groups", "described", "UPDATE", f"{_differ('description')} AND OLD.name = NEW.name",
     "server_group", "id", ""),
    ("kb_entries", "added", "INSERT OR DELETE", None, "kb_entry", "id", ""),
    ("kb_entries", "changed", "UPDATE",
     f"{_differ('type', 'title', 'tags', 'current_version', 'updated_at')}"
     f" AND NOT ({_differ('server_group_id', 'reader_user_id')})", "kb_entry", "id", ""),
    ("kb_entries", "moved", "UPDATE", _differ("server_group_id", "reader_user_id"), "kb_entry", "id", "hide"),
    ("kb_entry_servers", "any", "INSERT OR DELETE", None, "kb_entry", "entry_id", ""),
    ("agent_sessions", "added", "INSERT OR DELETE", None, "agent_session", "id", ""),
    ("agent_sessions", "changed", "UPDATE", _differ("title", "user_id", "ended_at"), "agent_session", "id", ""),
    ("remote_sessions", "added", "INSERT OR DELETE", None, "remote_session", "id", ""),
    ("remote_sessions", "changed", "UPDATE", _differ("user_id", "server_name", "account", "reason", "ended_at"),
     "remote_session", "id", ""),
    ("approvals", "added", "INSERT", None, "proposal_and_session", "tool_call_id", ""),
    ("approvals", "removed", "DELETE", None, "proposal", "tool_call_id", ""),
    ("approvals", "changed", "UPDATE",
     f"{_differ('state', 'reason', 'server_name')} AND NOT ({_differ('server_id')})",
     "proposal", "tool_call_id", ""),
    ("approvals", "moved", "UPDATE", _differ("server_id"), "proposal", "tool_call_id", "hide"),
    ("secrets", "added", "INSERT OR DELETE", None, "secret", "id", ""),
    ("secrets", "changed", "UPDATE", f"{_differ('name', 'description', 'type', 'env_var')} AND {SAME_GROUP}",
     "secret", "id", ""),
    ("secrets", "moved", "UPDATE", _differ("server_group_id"), "secret", "id", "hide"),
    ("users", "added", "INSERT OR DELETE", None, "user", "id", ""),
    ("users", "changed", "UPDATE", _differ("name", "email", "platform_role", "disabled_at"), "user", "id", ""),
    ("role_grants", "added", "INSERT OR DELETE", None, "user", "user_id", ""),
    ("role_grants", "changed", "UPDATE", _differ("role"), "user", "user_id", ""),
    ("audit_log", "added", "INSERT", None, "audit_event", "seq", ""),
)


def upgrade() -> None:
    for function in (ADD, ADD_CALL):
        op.execute(function)
    op.execute("REVOKE ALL ON FUNCTION search_outbox_add(), search_outbox_add_call() FROM PUBLIC")
    for table, what, event, when, entity, column, hide in TRIGGERS:
        condition = f" WHEN ({when})" if when else ""
        op.execute(
            f"CREATE TRIGGER {table}_search_{what} AFTER {event} ON {table} FOR EACH ROW{condition}"
            f" EXECUTE FUNCTION search_outbox_add('{entity}', '{column}', '{hide}')"
        )
    op.execute(
        "CREATE TRIGGER tool_calls_search_changed AFTER UPDATE ON tool_calls FOR EACH ROW"
        f" WHEN ({_differ('state', 'detail')}) EXECUTE FUNCTION search_outbox_add_call()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER tool_calls_search_changed ON tool_calls")
    for table, what, *_ in reversed(TRIGGERS):
        op.execute(f"DROP TRIGGER {table}_search_{what} ON {table}")
    op.execute("DROP FUNCTION search_outbox_add_call()")
    op.execute("DROP FUNCTION search_outbox_add()")
