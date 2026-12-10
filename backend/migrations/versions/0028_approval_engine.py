"""the approval engine: groups' approval policy, approvals' and executions' kind, executions' tool call, who asked

Revision ID: 0028
Revises: 0027
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0028"
down_revision: str | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

API = "megooitadmin_api"
EXECUTOR = "megooitadmin_executor"
GATEWAY = "megooitadmin_gateway"
KINDS = "'command', 'file_write'"

# The trigger functions as this migration leaves them. Each keeps 0025's checks and DETAIL texts word for word.
APPROVALS_CHECK_STATE = """
CREATE OR REPLACE FUNCTION approvals_check_state() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE failed text;
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.state <> 'pending' OR num_nonnulls(NEW.approver_id, NEW.approved_at, NEW.second_approver_id,
               NEW.second_approved_at, NEW.second_factor_at, NEW.rejected_by_id, NEW.reason,
               NEW.decided_at) > 0 THEN
            failed := 'A new approval is pending, with no decision.';
        ELSE
            NEW.request_hash := approval_request_hash(NEW.server_id, NEW.command, NEW.secret_names);
            RETURN NEW;
        END IF;
    ELSIF (NEW.id, NEW.tool_call_id, NEW.step, NEW.server_name, NEW.command, NEW.secret_names,
           NEW.risk_class, NEW.request_hash, NEW.replaces_id, NEW.edited_by_id, NEW.created_at,
           NEW.kind, NEW.classification, NEW.flags)
          IS DISTINCT FROM (OLD.id, OLD.tool_call_id, OLD.step, OLD.server_name, OLD.command,
           OLD.secret_names, OLD.risk_class, OLD.request_hash, OLD.replaces_id, OLD.edited_by_id,
           OLD.created_at, OLD.kind, OLD.classification, OLD.flags)
          OR (NEW.server_id IS DISTINCT FROM OLD.server_id AND NEW.server_id IS NOT NULL) THEN
        failed := 'An approval''s content never changes.';
    ELSIF OLD.state <> 'pending' AND (NEW.state, NEW.approver_id, NEW.approved_at, NEW.second_approver_id,
           NEW.second_approved_at, NEW.second_factor_at, NEW.rejected_by_id, NEW.reason, NEW.decided_at,
           NEW.expires_at) IS DISTINCT FROM (OLD.state, OLD.approver_id, OLD.approved_at,
           OLD.second_approver_id, OLD.second_approved_at, OLD.second_factor_at, OLD.rejected_by_id,
           OLD.reason, OLD.decided_at, OLD.expires_at) THEN
        failed := 'Only a pending approval can change.';
    ELSE
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'new row for relation "approvals" violates check constraint "approvals_state_check"'
        USING ERRCODE = 'check_violation', CONSTRAINT = 'approvals_state_check', TABLE = 'approvals',
              DETAIL = failed;
END
$$
"""

# An approval also binds the kind and the tool call; an allowlist entry allows only a command.
EXECUTIONS_CHECK_APPROVAL = """
CREATE OR REPLACE FUNCTION executions_check_approval() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE a approvals%ROWTYPE; l command_allowlist%ROWTYPE; failed text;
BEGIN
    IF (NEW.approval_id IS NULL) = (NEW.allowlist_id IS NULL) THEN
        RETURN NEW;  -- executions_basis_check refuses it
    END IF;
    IF NEW.approval_id IS NOT NULL THEN
        SELECT * INTO a FROM approvals WHERE id = NEW.approval_id;
        IF NOT FOUND THEN failed := 'The approval does not exist.';
        ELSIF a.state <> 'approved' THEN failed := 'The approval is not approved.';
        ELSIF a.expires_at <= clock_timestamp() THEN failed := 'The approval has expired.';
        ELSIF NEW.server_id IS NULL OR a.server_id IS DISTINCT FROM NEW.server_id THEN
            failed := 'The approval is for another server.';
        ELSIF a.request_hash <> approval_request_hash(NEW.server_id, NEW.command, NEW.secret_names) THEN
            failed := 'The command or the secret names differ from the approval.';
        ELSIF a.kind IS DISTINCT FROM NEW.kind THEN
            failed := 'The kind differs from the approval.';
        ELSIF a.tool_call_id IS DISTINCT FROM NEW.tool_call_id THEN
            failed := 'The tool call differs from the approval.';
        END IF;
    ELSE
        SELECT * INTO l FROM command_allowlist WHERE id = NEW.allowlist_id;
        IF NOT FOUND THEN failed := 'The allowlist entry does not exist.';
        ELSIF l.removed_at IS NOT NULL THEN failed := 'The allowlist entry is removed.';
        ELSIF NEW.server_id IS NULL OR l.server_id IS DISTINCT FROM NEW.server_id THEN
            failed := 'The allowlist entry is for another server.';
        ELSIF l.command COLLATE "C" <> NEW.command COLLATE "C" THEN
            failed := 'The command differs from the allowlist entry.';
        ELSIF cardinality(NEW.secret_names) > 0 THEN
            failed := 'An execution allowed by an allowlist entry names no secret.';
        ELSIF NEW.kind IS DISTINCT FROM 'command' THEN
            failed := 'An execution allowed by an allowlist entry is a command.';
        END IF;
    END IF;
    IF failed IS NULL THEN RETURN NEW; END IF;
    RAISE EXCEPTION 'new row for relation "executions" violates check constraint "executions_approval_check"'
        USING ERRCODE = 'check_violation', CONSTRAINT = 'executions_approval_check', TABLE = 'executions',
              DETAIL = failed;
END
$$
"""

EXECUTIONS_REFUSE_CHANGE = """
CREATE OR REPLACE FUNCTION executions_refuse_change() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF (NEW.id, NEW.approval_id, NEW.allowlist_id, NEW.server_name, NEW.command, NEW.secret_names,
        NEW.started_at, NEW.kind, NEW.tool_call_id)
       IS DISTINCT FROM (OLD.id, OLD.approval_id, OLD.allowlist_id, OLD.server_name, OLD.command,
       OLD.secret_names, OLD.started_at, OLD.kind, OLD.tool_call_id)
       OR (NEW.server_id IS DISTINCT FROM OLD.server_id AND NEW.server_id IS NOT NULL) THEN
        RAISE EXCEPTION
            'new row for relation "executions" violates check constraint "executions_immutable_check"'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'executions_immutable_check', TABLE = 'executions',
                  DETAIL = 'Only an execution''s result changes.';
    END IF;
    RETURN NEW;
END $$
"""

# The bodies 0025 created, restored by the downgrade.
APPROVALS_CHECK_STATE_0025 = """
CREATE OR REPLACE FUNCTION approvals_check_state() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE failed text;
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.state <> 'pending' OR num_nonnulls(NEW.approver_id, NEW.approved_at, NEW.second_approver_id,
               NEW.second_approved_at, NEW.second_factor_at, NEW.rejected_by_id, NEW.reason,
               NEW.decided_at) > 0 THEN
            failed := 'A new approval is pending, with no decision.';
        ELSE
            NEW.request_hash := approval_request_hash(NEW.server_id, NEW.command, NEW.secret_names);
            RETURN NEW;
        END IF;
    ELSIF (NEW.id, NEW.tool_call_id, NEW.step, NEW.server_name, NEW.command, NEW.secret_names,
           NEW.risk_class, NEW.request_hash, NEW.replaces_id, NEW.edited_by_id, NEW.created_at)
          IS DISTINCT FROM (OLD.id, OLD.tool_call_id, OLD.step, OLD.server_name, OLD.command,
           OLD.secret_names, OLD.risk_class, OLD.request_hash, OLD.replaces_id, OLD.edited_by_id,
           OLD.created_at)
          OR (NEW.server_id IS DISTINCT FROM OLD.server_id AND NEW.server_id IS NOT NULL) THEN
        failed := 'An approval''s content never changes.';
    ELSIF OLD.state <> 'pending' AND (NEW.state, NEW.approver_id, NEW.approved_at, NEW.second_approver_id,
           NEW.second_approved_at, NEW.second_factor_at, NEW.rejected_by_id, NEW.reason, NEW.decided_at,
           NEW.expires_at) IS DISTINCT FROM (OLD.state, OLD.approver_id, OLD.approved_at,
           OLD.second_approver_id, OLD.second_approved_at, OLD.second_factor_at, OLD.rejected_by_id,
           OLD.reason, OLD.decided_at, OLD.expires_at) THEN
        failed := 'Only a pending approval can change.';
    ELSE
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'new row for relation "approvals" violates check constraint "approvals_state_check"'
        USING ERRCODE = 'check_violation', CONSTRAINT = 'approvals_state_check', TABLE = 'approvals',
              DETAIL = failed;
END
$$
"""

EXECUTIONS_CHECK_APPROVAL_0025 = """
CREATE OR REPLACE FUNCTION executions_check_approval() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE a approvals%ROWTYPE; l command_allowlist%ROWTYPE; failed text;
BEGIN
    IF (NEW.approval_id IS NULL) = (NEW.allowlist_id IS NULL) THEN
        RETURN NEW;  -- executions_basis_check refuses it
    END IF;
    IF NEW.approval_id IS NOT NULL THEN
        SELECT * INTO a FROM approvals WHERE id = NEW.approval_id;
        IF NOT FOUND THEN failed := 'The approval does not exist.';
        ELSIF a.state <> 'approved' THEN failed := 'The approval is not approved.';
        ELSIF a.expires_at <= clock_timestamp() THEN failed := 'The approval has expired.';
        ELSIF NEW.server_id IS NULL OR a.server_id IS DISTINCT FROM NEW.server_id THEN
            failed := 'The approval is for another server.';
        ELSIF a.request_hash <> approval_request_hash(NEW.server_id, NEW.command, NEW.secret_names) THEN
            failed := 'The command or the secret names differ from the approval.';
        END IF;
    ELSE
        SELECT * INTO l FROM command_allowlist WHERE id = NEW.allowlist_id;
        IF NOT FOUND THEN failed := 'The allowlist entry does not exist.';
        ELSIF l.removed_at IS NOT NULL THEN failed := 'The allowlist entry is removed.';
        ELSIF NEW.server_id IS NULL OR l.server_id IS DISTINCT FROM NEW.server_id THEN
            failed := 'The allowlist entry is for another server.';
        ELSIF l.command COLLATE "C" <> NEW.command COLLATE "C" THEN
            failed := 'The command differs from the allowlist entry.';
        ELSIF cardinality(NEW.secret_names) > 0 THEN
            failed := 'An execution allowed by an allowlist entry names no secret.';
        END IF;
    END IF;
    IF failed IS NULL THEN RETURN NEW; END IF;
    RAISE EXCEPTION 'new row for relation "executions" violates check constraint "executions_approval_check"'
        USING ERRCODE = 'check_violation', CONSTRAINT = 'executions_approval_check', TABLE = 'executions',
              DETAIL = failed;
END
$$
"""

EXECUTIONS_REFUSE_CHANGE_0025 = """
CREATE OR REPLACE FUNCTION executions_refuse_change() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF (NEW.id, NEW.approval_id, NEW.allowlist_id, NEW.server_name, NEW.command, NEW.secret_names,
        NEW.started_at)
       IS DISTINCT FROM (OLD.id, OLD.approval_id, OLD.allowlist_id, OLD.server_name, OLD.command,
       OLD.secret_names, OLD.started_at)
       OR (NEW.server_id IS DISTINCT FROM OLD.server_id AND NEW.server_id IS NOT NULL) THEN
        RAISE EXCEPTION
            'new row for relation "executions" violates check constraint "executions_immutable_check"'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'executions_immutable_check', TABLE = 'executions',
                  DETAIL = 'Only an execution''s result changes.';
    END IF;
    RETURN NEW;
END $$
"""


def upgrade() -> None:
    # A group's approval policy; existing groups start at the strictest destructive rule. The API's table UPDATE on
    # server_groups covers both columns.
    op.add_column(
        "server_groups",
        sa.Column(
            "destructive_approval", sa.Text(), server_default=sa.text("'two_approvers_with_codes'"), nullable=False
        ),
    )
    op.add_column(
        "server_groups",
        sa.Column("own_session_approvals", sa.Boolean(), server_default=sa.text("true"), nullable=False),
    )
    op.create_check_constraint(
        "server_groups_destructive_approval_check",
        "server_groups",
        "destructive_approval IN ('one_with_code', 'two_approvers', 'two_approvers_with_codes')",
    )

    op.add_column("approvals", sa.Column("kind", sa.Text(), server_default=sa.text("'command'"), nullable=False))
    op.add_column("approvals", sa.Column("classification", postgresql.JSONB(), nullable=True))
    op.add_column(
        "approvals",
        sa.Column("flags", postgresql.ARRAY(sa.Text()), server_default=sa.text("'{}'"), nullable=False),
    )
    op.create_check_constraint("approvals_kind_check", "approvals", f"kind IN ({KINDS})")
    op.create_check_constraint("approvals_flags_check", "approvals", "flags <@ ARRAY['secret_path']::text[]")

    # tool_call_id is NOT NULL from the start: no installation has an execution, since no service could insert one.
    op.add_column("executions", sa.Column("kind", sa.Text(), server_default=sa.text("'command'"), nullable=False))
    op.add_column("executions", sa.Column("tool_call_id", sa.Uuid(), nullable=False))
    op.create_check_constraint("executions_kind_check", "executions", f"kind IN ({KINDS})")
    op.create_foreign_key("executions_tool_call_id_fkey", "executions", "tool_calls", ["tool_call_id"], ["id"])
    op.create_index("executions_tool_call_id_idx", "executions", ["tool_call_id"])

    op.add_column("secret_usage", sa.Column("execution_id", sa.Uuid(), nullable=True))
    op.create_foreign_key("secret_usage_execution_id_fkey", "secret_usage", "executions", ["execution_id"], ["id"])

    op.execute(APPROVALS_CHECK_STATE)
    op.execute(EXECUTIONS_CHECK_APPROVAL)
    op.execute(EXECUTIONS_REFUSE_CHANGE)

    # The executor's events name who asked: it reads the tool call's session and that session's person itself,
    # rather than taking the gateway's word.
    op.execute(f"GRANT SELECT (id, session_id) ON tool_calls TO {EXECUTOR}")
    op.execute(f"GRANT SELECT (id, user_id, profile_name, model) ON agent_sessions TO {EXECUTOR}")
    op.execute(f"GRANT SELECT (name) ON users TO {EXECUTOR}")
    # read_logs checks the group's log file allowlist.
    op.execute(f"GRANT SELECT ON log_file_allowlist TO {GATEWAY}")


def downgrade() -> None:
    op.execute(f"REVOKE SELECT ON log_file_allowlist FROM {GATEWAY}")
    op.execute(f"REVOKE SELECT (name) ON users FROM {EXECUTOR}")
    op.execute(f"REVOKE SELECT (id, user_id, profile_name, model) ON agent_sessions FROM {EXECUTOR}")
    op.execute(f"REVOKE SELECT (id, session_id) ON tool_calls FROM {EXECUTOR}")

    op.execute(EXECUTIONS_REFUSE_CHANGE_0025)
    op.execute(EXECUTIONS_CHECK_APPROVAL_0025)
    op.execute(APPROVALS_CHECK_STATE_0025)

    op.drop_constraint("secret_usage_execution_id_fkey", "secret_usage", type_="foreignkey")
    op.drop_column("secret_usage", "execution_id")

    op.drop_index("executions_tool_call_id_idx", table_name="executions")
    op.drop_constraint("executions_tool_call_id_fkey", "executions", type_="foreignkey")
    op.drop_constraint("executions_kind_check", "executions", type_="check")
    op.drop_column("executions", "tool_call_id")
    op.drop_column("executions", "kind")

    op.drop_constraint("approvals_flags_check", "approvals", type_="check")
    op.drop_constraint("approvals_kind_check", "approvals", type_="check")
    op.drop_column("approvals", "flags")
    op.drop_column("approvals", "classification")
    op.drop_column("approvals", "kind")

    op.drop_constraint("server_groups_destructive_approval_check", "server_groups", type_="check")
    op.drop_column("server_groups", "own_session_approvals")
    op.drop_column("server_groups", "destructive_approval")
