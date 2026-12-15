"""an execution is let in only while its tool call is pending

Revision ID: 0035
Revises: 0034
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0035"
down_revision: str | None = "0034"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

EXECUTOR = "megooitadmin_executor"

# 0028's checks of either basis, then the tool call's state: a tool call that has ended (run, rejected, blocked or
# failed) lets no execution in. The trigger runs as the inserting role, so the executor reads tool_calls.state.
EXECUTIONS_CHECK_APPROVAL = """
CREATE OR REPLACE FUNCTION executions_check_approval() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE a approvals%ROWTYPE; l command_allowlist%ROWTYPE; failed text; s text;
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
    IF failed IS NULL THEN
        SELECT state INTO s FROM tool_calls WHERE id = NEW.tool_call_id;
        -- A tool call that does not exist is left to executions_tool_call_id_fkey (tool_call_missing).
        IF FOUND AND s <> 'pending' THEN failed := 'The tool call has ended.'; END IF;
    END IF;
    IF failed IS NULL THEN RETURN NEW; END IF;
    RAISE EXCEPTION 'new row for relation "executions" violates check constraint "executions_approval_check"'
        USING ERRCODE = 'check_violation', CONSTRAINT = 'executions_approval_check', TABLE = 'executions',
              DETAIL = failed;
END
$$
"""

# The body 0028 created, restored by the downgrade.
EXECUTIONS_CHECK_APPROVAL_0028 = """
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


def upgrade() -> None:
    op.execute(EXECUTIONS_CHECK_APPROVAL)
    op.execute(f"GRANT SELECT (state) ON tool_calls TO {EXECUTOR}")


def downgrade() -> None:
    op.execute(f"REVOKE SELECT (state) ON tool_calls FROM {EXECUTOR}")
    op.execute(EXECUTIONS_CHECK_APPROVAL_0028)
