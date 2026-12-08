"""the approval gate: the database computes an approval's request hash, and only a pending approval can change

Revision ID: 0025
Revises: 0024
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # An approval is bound to its server, command and secret names (PRD §8.5). The database computes the hash, so no
    # service can store one that does not match: SHA-256 over one JSON array of the server's ID, the command, and the
    # names lower-cased and sorted. Order and case of the names do not matter; every other difference does.
    op.execute(
        """
        CREATE FUNCTION approval_request_hash(server_id uuid, command text, secret_names text[]) RETURNS bytea
        LANGUAGE sql STABLE PARALLEL SAFE AS $$
            SELECT sha256(convert_to(jsonb_build_array(
                server_id, command,
                (SELECT coalesce(jsonb_agg(n ORDER BY n COLLATE "C"), '[]'::jsonb)
                   FROM (SELECT lower(x) AS n FROM unnest(secret_names) AS x) names)
            )::text, 'UTF8'))
        $$
        """
    )

    # A new approval is pending with no decision and gets its hash from the database; its content never changes; a
    # decided one never changes. A check constraint cannot compare a row with its old version, so a trigger raises the
    # error one would, with the constraint's name. SECURITY INVOKER: it reads no other table. The SET NULL of a
    # removed server only nulls server_id, so it passes.
    op.execute(
        """
        CREATE FUNCTION approvals_check_state() RETURNS trigger LANGUAGE plpgsql AS $$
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
    )
    op.execute(
        "CREATE TRIGGER approvals_state_check BEFORE INSERT OR UPDATE ON approvals"
        " FOR EACH ROW EXECUTE FUNCTION approvals_check_state()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER approvals_state_check ON approvals")
    op.execute("DROP FUNCTION approvals_check_state()")
    op.execute("DROP FUNCTION approval_request_hash(uuid, text, text[])")
