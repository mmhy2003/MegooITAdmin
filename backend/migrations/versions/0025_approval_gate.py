"""the approval gate: an approval's hash and state, and no execution without an approval or allowlist entry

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
        CREATE FUNCTION approvals_check_state() RETURNS trigger LANGUAGE plpgsql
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
    )
    op.execute(
        "CREATE TRIGGER approvals_state_check BEFORE INSERT OR UPDATE ON approvals"
        " FOR EACH ROW EXECUTE FUNCTION approvals_check_state()"
    )

    # The rule (PRD §8): an execution goes in only on an approved, unexpired approval of the same server whose hash
    # matches its command and secret names, or on a live allowlist entry of the same server with the same command and
    # no secret. A row with no basis or with both is let through to executions_basis_check. The expiry is read with
    # clock_timestamp(), so a long transaction cannot stretch it. A BEFORE trigger runs before CHECKs and foreign
    # keys, so a missing basis is refused here. The detail never holds a command or a name. Every trigger function pins
    # its search_path: by default pg_temp comes first, and any role may create a temporary `approvals` holding a forged
    # copy of a pending approval. An allowlist entry is read without a lock: an insert that read it before a removal
    # committed still goes in. A removal stops only the inserts that start after it commits.
    op.execute(
        """
        CREATE FUNCTION executions_check_approval() RETURNS trigger LANGUAGE plpgsql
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
    )
    op.execute(
        "CREATE TRIGGER executions_approval_check BEFORE INSERT ON executions"
        " FOR EACH ROW EXECUTE FUNCTION executions_check_approval()"
    )

    # An execution keeps what it ran and on what basis; only its result is written later. The SET NULL of a removed
    # server only nulls server_id, so it passes.
    op.execute(
        """
        CREATE FUNCTION executions_refuse_change() RETURNS trigger LANGUAGE plpgsql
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
    )
    op.execute(
        "CREATE TRIGGER executions_immutable_check BEFORE UPDATE ON executions"
        " FOR EACH ROW EXECUTE FUNCTION executions_refuse_change()"
    )

    # An allowlist entry keeps its command and server; it is only ever removed, once, and never restored.
    op.execute(
        """
        CREATE FUNCTION command_allowlist_refuse_change() RETURNS trigger LANGUAGE plpgsql
        SET search_path = pg_catalog, public, pg_temp AS $$
        BEGIN
            IF (NEW.id, NEW.server_name, NEW.command, NEW.created_by_id, NEW.created_at)
               IS DISTINCT FROM (OLD.id, OLD.server_name, OLD.command, OLD.created_by_id, OLD.created_at)
               OR (NEW.server_id IS DISTINCT FROM OLD.server_id AND NEW.server_id IS NOT NULL)
               OR (OLD.removed_at IS NOT NULL AND (NEW.removed_at, NEW.removed_by_id)
                   IS DISTINCT FROM (OLD.removed_at, OLD.removed_by_id)) THEN
                RAISE EXCEPTION
                    'new row for relation "command_allowlist" violates check constraint '
                    '"command_allowlist_immutable_check"'
                    USING ERRCODE = 'check_violation', CONSTRAINT = 'command_allowlist_immutable_check',
                          TABLE = 'command_allowlist', DETAIL = 'An allowlist entry is only ever removed, once.';
            END IF;
            RETURN NEW;
        END $$
        """
    )
    op.execute(
        "CREATE TRIGGER command_allowlist_immutable_check BEFORE UPDATE ON command_allowlist"
        " FOR EACH ROW EXECUTE FUNCTION command_allowlist_refuse_change()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER command_allowlist_immutable_check ON command_allowlist")
    op.execute("DROP FUNCTION command_allowlist_refuse_change()")
    op.execute("DROP TRIGGER executions_immutable_check ON executions")
    op.execute("DROP FUNCTION executions_refuse_change()")
    op.execute("DROP TRIGGER executions_approval_check ON executions")
    op.execute("DROP FUNCTION executions_check_approval()")
    op.execute("DROP TRIGGER approvals_state_check ON approvals")
    op.execute("DROP FUNCTION approvals_check_state()")
    op.execute("DROP FUNCTION approval_request_hash(uuid, text, text[])")
