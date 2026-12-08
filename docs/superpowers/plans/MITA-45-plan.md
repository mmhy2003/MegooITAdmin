# MITA-45 · Plan: agent data model and the "no execution without approval" rule

## Goal

Add the seven agent-core tables, the roles `megooitadmin_agent` and `megooitadmin_gateway`, and a trigger that makes the database refuse any `executions` row without a matching approved approval or live allowlist entry.

## Architecture

Two Alembic revisions. `0024_agent_tables.py` creates the two roles (NOLOGIN, as 0020 did), the seven tables with their keys and CHECKs, and the grants. `0025_approval_gate.py` adds the SQL function `approval_request_hash()` and four PL/pgSQL triggers (`approvals_state_check`, `executions_approval_check`, `executions_immutable_check`, `command_allowlist_immutable_check`). Each trigger raises `check_violation` under its own constraint name, in the style of `secret_grants_server_group_check` in `0020_vault.py`. The ORM models only mirror the tables. Triggers and functions live only in the migration. No service code changes.

## File map

| File | Change | Responsibility |
|---|---|---|
| `backend/app/core/db_roles.py` | modify | `AGENT_ROLE`, `GATEWAY_ROLE` constants and the module docstring (no password step) |
| `backend/app/agents/__init__.py` | create (empty) | package |
| `backend/app/agents/models.py` | create | `AgentProfile`, `AgentSession`, `AgentMessage`, `ToolCall` |
| `backend/app/approvals/__init__.py` | create (empty) | package |
| `backend/app/approvals/models.py` | create | `Approval`, `Execution`, `AllowlistEntry` |
| `backend/app/models.py` | modify | import both model modules |
| `backend/migrations/versions/0024_agent_tables.py` | create (step 1), extend (step 2) | roles, seven tables, grants |
| `backend/migrations/versions/0025_approval_gate.py` | create (step 3), extend (steps 4, 5) | hash function and the four triggers |
| `backend/tests/conftest.py` | modify | `clean_auth` deletes the agent tables before `users` and `servers` |
| `backend/tests/security/test_db_privileges.py` | modify | declared grants for all four roles on the new tables |
| `backend/tests/test_migrations.py` | modify | `test_0024_…` and `test_0025_…` down-and-up tests |
| `backend/tests/approvals_helpers.py` | create | rows an execution needs, inserted as the owner or a role |
| `backend/tests/security/test_approval_bypass.py` | create (step 3), extend (steps 4, 5) | the approval-bypass suite |
| `AGENTS.md` | modify | Migrations paragraph and security-suites paragraph |

0024 is only on this branch, so step 2 extends it instead of adding a third revision.

## Shared conventions (every step)

- Run all commands from `backend/`. Focused test command form:
  `megoocolab-runner services run test -- uv run pytest <files>`.
- Migration down-and-up check (AGENTS.md):
  `megoocolab-runner services run migrate -- sh -c 'uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head'`
- The backend has no linter or type checker. pytest is the check.
- Constants: `CHECK_VIOLATION = "23514"`, `UNIQUE_VIOLATION = "23505"`, `INSUFFICIENT_PRIVILEGE = "42501"`. Assert a refusal with `exc.value.orig.sqlstate` and `"<constraint>" in str(exc.value.orig)`, as `test_vault_storage.py` does.
- A role is taken with `SET LOCAL ROLE <role>` inside `owner_session()`, as `test_db_privileges.py` does. The new roles have no login.
- One step is one commit. Conventional commit subjects. Each commit message ends with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Table definitions (0024 and the models)

Every ID is `Uuid` with `default=uuid.uuid4` in the model. Every time is `DateTime(timezone=True)`. Columns are NOT NULL unless marked *null*. Constraint names are exact. Write the models in the style of `app/vault/models.py` (`__table_args__` with named `PrimaryKeyConstraint`, `ForeignKeyConstraint`, `CheckConstraint`, `UniqueConstraint`, `Index`). Write the migration with `op.create_table` in the style of `0020_vault.py`. Both sides must match for `test_the_models_match_the_migrations` (`command.check`).

### `agent_profiles` (step 1)
- `id` (pk `agent_profiles_pkey`), `name` Text, `backend` Text, `model` Text *null*, `launch_command` Text *null*, `system_instructions` Text *null*, `timeout_seconds` Integer *null*, `max_commands` Integer *null*, `token_budget` BigInteger *null*, `created_at`/`updated_at` default `now()`.
- `agent_profiles_name_check`: `char_length(name) BETWEEN 1 AND 100`
- `agent_profiles_backend_check`: `backend IN ('litellm', 'acp')`
- `agent_profiles_fields_check`: `(backend = 'litellm' AND model IS NOT NULL AND launch_command IS NULL) OR (backend = 'acp' AND launch_command IS NOT NULL)`
- `agent_profiles_limits_check`: `(timeout_seconds IS NULL OR timeout_seconds > 0) AND (max_commands IS NULL OR max_commands > 0) AND (token_budget IS NULL OR token_budget > 0)` (an empty limit means none)
- unique index `agent_profiles_name_key` on `lower(name)`

### `agent_sessions` (step 1)
- `id` (pk), `user_id`, `agent_profile_id` *null*, `profile_name` Text, `backend` Text, `model` Text *null*, `title` Text *null*, `started_at` default `now()`, `ended_at` *null*.
- FK `agent_sessions_user_id_fkey` → `users.id` (no ondelete). FK `agent_sessions_agent_profile_id_fkey` → `agent_profiles.id` `ondelete="SET NULL"`.
- `agent_sessions_backend_check`: `backend IN ('litellm', 'acp')`
- indexes `agent_sessions_user_id_idx` (`user_id`) and `agent_sessions_started_idx` (`started_at`)

### `agent_messages` (step 1)
- `id` (pk), `session_id`, `seq` BigInteger with `Identity(always=True)` (model: `mapped_column(BigInteger, Identity(always=True))`; migration: `sa.Column("seq", sa.BigInteger(), sa.Identity(always=True), nullable=False)`), `role` Text, `content` JSONB, `author_id` *null*, `tool_call_id` *null*, `created_at` default `now()`.
- FK `agent_messages_session_id_fkey` → `agent_sessions.id` `ondelete="CASCADE"`. FK `agent_messages_author_id_fkey` → `users.id`. FK `agent_messages_tool_call_id_fkey` → `tool_calls.id`.
- `agent_messages_role_check`: `role IN ('user', 'assistant', 'tool', 'system')`
- `agent_messages_author_check`: `author_id IS NULL OR role = 'user'`
- unique `agent_messages_session_id_seq_key` (`session_id`, `seq`): the transcript's order
- Create `tool_calls` before `agent_messages` in the migration.

### `tool_calls` (step 1)
- `id` (pk), `session_id`, `tool` Text, `arguments` JSONB, `risk_class` Text, `state` Text, `detail` Text *null*, `created_at` default `now()`, `finished_at` *null*.
- FK `tool_calls_session_id_fkey` → `agent_sessions.id` (no ondelete).
- `tool_calls_tool_check`: `tool ~ '^[a-z][a-z0-9_]{0,63}$'`
- `tool_calls_risk_class_check`: `risk_class IN ('platform_read', 'server_read', 'change', 'destructive', 'forbidden')`. Build it from `app.audit.events.RiskClass` in the model. Write the literal list in the migration (migrations do not import app code).
- `tool_calls_state_check`: `state IN ('pending', 'run', 'rejected', 'blocked', 'failed')`
- `tool_calls_forbidden_check`: `risk_class <> 'forbidden' OR state = 'blocked'`
- index `tool_calls_session_id_idx`

### `command_allowlist` (step 2)
- `id` (pk), `server_id` *null*, `server_name` Text, `command` Text, `created_by_id`, `created_at` default `now()`, `removed_at` *null*, `removed_by_id` *null*.
- FK `command_allowlist_server_id_fkey` → `servers.id` `SET NULL`. FKs `command_allowlist_created_by_id_fkey` and `command_allowlist_removed_by_id_fkey` → `users.id` (no ondelete).
- `command_allowlist_command_check`: `char_length(command) BETWEEN 1 AND 16384`
- `command_allowlist_removed_check`: `(removed_at IS NULL) = (removed_by_id IS NULL)`
- unique partial index `command_allowlist_live_key` on (`server_id`, `md5(command)`) `WHERE removed_at IS NULL`. Commands can be 16 KiB, too long for a btree key, so the index uses `md5`. Model: `Index("command_allowlist_live_key", "server_id", text("md5(command)"), unique=True, postgresql_where=text("removed_at IS NULL"))`.

### `approvals` (step 2)
- `id` (pk), `tool_call_id`, `step` Integer default `1`, `server_id` *null*, `server_name` Text, `command` Text, `secret_names` `ARRAY(Text)` default `'{}'`, `risk_class` Text, `request_hash` LargeBinary, `state` Text default `'pending'`, `replaces_id` *null*, `edited_by_id` *null*, `approver_id` *null*, `approved_at` *null*, `second_approver_id` *null*, `second_approved_at` *null*, `second_factor_at` *null*, `rejected_by_id` *null*, `reason` Text *null*, `decided_at` *null*, `expires_at` default `now() + interval '15 minutes'` (model `server_default=text("now() + interval '15 minutes'")`), `created_at` default `now()`.
- FKs, all without ondelete except the server: `approvals_tool_call_id_fkey` → `tool_calls`, `approvals_server_id_fkey` → `servers` `SET NULL`, `approvals_replaces_id_fkey` → `approvals`, and `approvals_edited_by_id_fkey`, `approvals_approver_id_fkey`, `approvals_second_approver_id_fkey`, `approvals_rejected_by_id_fkey` → `users`.
- `approvals_step_check`: `step >= 1`
- `approvals_risk_class_check`: `risk_class IN ('server_read', 'change', 'destructive')`
- `approvals_state_value_check`: `state IN ('pending', 'approved', 'rejected', 'expired', 'replaced')`. The name `approvals_state_check` is taken by the trigger.
- `approvals_command_check`: `char_length(command) BETWEEN 1 AND 16384`
- `approvals_secret_names_check`: `cardinality(secret_names) <= 16`
- `approvals_request_hash_check`: `octet_length(request_hash) = 32`
- `approvals_approved_check`: `state <> 'approved' OR (approver_id IS NOT NULL AND approved_at IS NOT NULL)`
- `approvals_destructive_check`: `state <> 'approved' OR risk_class <> 'destructive' OR second_approver_id IS NOT NULL OR second_factor_at IS NOT NULL`
- `approvals_second_approver_check`: `(second_approver_id IS NULL) = (second_approved_at IS NULL) AND (second_approver_id IS NULL OR (approver_id IS NOT NULL AND second_approver_id <> approver_id))`
- `approvals_rejected_check`: `state <> 'rejected' OR (rejected_by_id IS NOT NULL AND reason IS NOT NULL AND reason <> '')`
- `approvals_decided_check`: `(state = 'pending') = (decided_at IS NULL)`
- `approvals_edit_check`: `(replaces_id IS NULL) = (edited_by_id IS NULL)`
- unique `approvals_replaces_id_key` (`replaces_id`). Indexes `approvals_tool_call_id_idx` and `approvals_pending_idx` on `expires_at` `WHERE state = 'pending'`.

### `executions` (step 2)
- `id` (pk; the executor makes it), `approval_id` *null*, `allowlist_id` *null*, `server_id` *null*, `server_name` Text, `command` Text, `secret_names` `ARRAY(Text)` default `'{}'`, `started_at` default `now()`. Result columns, all *null*: `finished_at`, `exit_status` Integer, `timed_out` Boolean, `error` Text, `output` Text (redacted and cut), `output_bytes` Integer, `truncated` Boolean, `duration_ms` Integer, `shell` Text.
- FKs without ondelete: `executions_approval_id_fkey` → `approvals`, `executions_allowlist_id_fkey` → `command_allowlist`. FK `executions_server_id_fkey` → `servers` `SET NULL`.
- `executions_basis_check`: `(approval_id IS NULL) <> (allowlist_id IS NULL)`
- unique `executions_approval_id_key` (`approval_id`): single use
- `executions_command_check`: `char_length(command) BETWEEN 1 AND 16384`
- `executions_secret_names_check`: `cardinality(secret_names) <= 16`
- `executions_shell_check`: `shell IN ('bash', 'sh')`
- `executions_result_check`: `finished_at IS NOT NULL OR (exit_status IS NULL AND timed_out IS NULL AND error IS NULL AND output IS NULL AND output_bytes IS NULL AND truncated IS NULL AND duration_ms IS NULL AND shell IS NULL)`
- indexes `executions_allowlist_id_idx`, `executions_started_idx` (`started_at`)

## Grants (0024)

```
GRANT USAGE ON SCHEMA public TO megooitadmin_agent, megooitadmin_gateway
-- step 1
API:      agent_profiles SELECT,INSERT,UPDATE,DELETE; agent_sessions SELECT,INSERT + UPDATE(title, ended_at);
          agent_messages SELECT,INSERT; tool_calls SELECT
AGENT:    agent_profiles SELECT; agent_sessions SELECT + UPDATE(title, ended_at); agent_messages SELECT,INSERT
GATEWAY:  agent_sessions SELECT; tool_calls SELECT,INSERT + UPDATE(state, detail, finished_at)
-- step 2
API:      approvals SELECT,INSERT + UPDATE(DECISION_COLUMNS); executions SELECT;
          command_allowlist SELECT,INSERT + UPDATE(removed_at, removed_by_id)
GATEWAY:  approvals SELECT,INSERT; command_allowlist SELECT
EXECUTOR: approvals SELECT; executions SELECT,INSERT + UPDATE(RESULT_COLUMNS); command_allowlist SELECT
```
`DECISION_COLUMNS = (state, approver_id, approved_at, second_approver_id, second_approved_at, second_factor_at, rejected_by_id, reason, decided_at, expires_at)`.
`RESULT_COLUMNS = (finished_at, exit_status, timed_out, error, output, output_bytes, truncated, duration_ms, shell)`.
Define both tuples in the migration and in `test_db_privileges.py`.

Downgrade of 0024: drop the tables in reverse order of creation, then `DROP OWNED BY` and `DROP ROLE` for both new roles, as 0020 does. The roles are created as in 0020: a `DO $$ … IF NOT EXISTS … CREATE ROLE <r> NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS` block.

## SQL of 0025

All functions are SECURITY INVOKER (the default). Each `RAISE` uses the 0020 form:
`RAISE EXCEPTION 'new row for relation "<table>" violates check constraint "<name>"' USING ERRCODE = 'check_violation', CONSTRAINT = '<name>', TABLE = '<table>', DETAIL = '<which condition>';`
A detail never holds a command or a name.

### Step 3: the hash and `approvals_state_check`

```sql
CREATE FUNCTION approval_request_hash(server_id uuid, command text, secret_names text[]) RETURNS bytea
LANGUAGE sql STABLE PARALLEL SAFE AS $$
    SELECT sha256(convert_to(jsonb_build_array(
        server_id, command,
        (SELECT coalesce(jsonb_agg(n ORDER BY n COLLATE "C"), '[]'::jsonb)
           FROM (SELECT lower(x) AS n FROM unnest(secret_names) AS x) names)
    )::text, 'UTF8'))
$$;

CREATE FUNCTION approvals_check_state() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE failed text;
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.state <> 'pending' OR num_nonnulls(NEW.approver_id, NEW.approved_at, NEW.second_approver_id,
               NEW.second_approved_at, NEW.second_factor_at, NEW.rejected_by_id, NEW.reason, NEW.decided_at) > 0 THEN
            failed := 'A new approval is pending, with no decision.';
        ELSE
            NEW.request_hash := approval_request_hash(NEW.server_id, NEW.command, NEW.secret_names);
            RETURN NEW;
        END IF;
    ELSIF (NEW.id, NEW.tool_call_id, NEW.step, NEW.server_name, NEW.command, NEW.secret_names, NEW.risk_class,
           NEW.request_hash, NEW.replaces_id, NEW.edited_by_id, NEW.created_at)
          IS DISTINCT FROM (OLD.id, OLD.tool_call_id, OLD.step, OLD.server_name, OLD.command, OLD.secret_names,
           OLD.risk_class, OLD.request_hash, OLD.replaces_id, OLD.edited_by_id, OLD.created_at)
          OR (NEW.server_id IS DISTINCT FROM OLD.server_id AND NEW.server_id IS NOT NULL) THEN
        failed := 'An approval''s content never changes.';
    ELSIF OLD.state <> 'pending' AND (NEW.state, NEW.approver_id, NEW.approved_at, NEW.second_approver_id,
           NEW.second_approved_at, NEW.second_factor_at, NEW.rejected_by_id, NEW.reason, NEW.decided_at,
           NEW.expires_at) IS DISTINCT FROM (OLD.state, OLD.approver_id, OLD.approved_at, OLD.second_approver_id,
           OLD.second_approved_at, OLD.second_factor_at, OLD.rejected_by_id, OLD.reason, OLD.decided_at,
           OLD.expires_at) THEN
        failed := 'Only a pending approval can change.';
    ELSE
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'new row for relation "approvals" violates check constraint "approvals_state_check"'
        USING ERRCODE = 'check_violation', CONSTRAINT = 'approvals_state_check', TABLE = 'approvals', DETAIL = failed;
END $$;
CREATE TRIGGER approvals_state_check BEFORE INSERT OR UPDATE ON approvals
    FOR EACH ROW EXECUTE FUNCTION approvals_check_state();
```
The SET NULL action on a removed server is an UPDATE that only nulls `server_id`, so it passes.

### Step 4: `executions_approval_check`

```sql
CREATE FUNCTION executions_check_approval() RETURNS trigger LANGUAGE plpgsql AS $$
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
END $$;
CREATE TRIGGER executions_approval_check BEFORE INSERT ON executions
    FOR EACH ROW EXECUTE FUNCTION executions_check_approval();
```
The expiry check uses `clock_timestamp()`, not `now()`, so a long transaction cannot stretch it. A BEFORE trigger runs before CHECKs and foreign keys, so a missing basis is refused here under `executions_approval_check`.

### Step 5: the two immutability triggers

```sql
CREATE FUNCTION executions_refuse_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (NEW.id, NEW.approval_id, NEW.allowlist_id, NEW.server_name, NEW.command, NEW.secret_names, NEW.started_at)
       IS DISTINCT FROM (OLD.id, OLD.approval_id, OLD.allowlist_id, OLD.server_name, OLD.command, OLD.secret_names,
       OLD.started_at)
       OR (NEW.server_id IS DISTINCT FROM OLD.server_id AND NEW.server_id IS NOT NULL) THEN
        RAISE EXCEPTION 'new row for relation "executions" violates check constraint "executions_immutable_check"'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'executions_immutable_check', TABLE = 'executions',
                  DETAIL = 'Only an execution''s result changes.';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER executions_immutable_check BEFORE UPDATE ON executions
    FOR EACH ROW EXECUTE FUNCTION executions_refuse_change();

CREATE FUNCTION command_allowlist_refuse_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (NEW.id, NEW.server_name, NEW.command, NEW.created_by_id, NEW.created_at)
       IS DISTINCT FROM (OLD.id, OLD.server_name, OLD.command, OLD.created_by_id, OLD.created_at)
       OR (NEW.server_id IS DISTINCT FROM OLD.server_id AND NEW.server_id IS NOT NULL)
       OR (OLD.removed_at IS NOT NULL AND (NEW.removed_at, NEW.removed_by_id)
           IS DISTINCT FROM (OLD.removed_at, OLD.removed_by_id)) THEN
        RAISE EXCEPTION
            'new row for relation "command_allowlist" violates check constraint "command_allowlist_immutable_check"'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'command_allowlist_immutable_check',
                  TABLE = 'command_allowlist', DETAIL = 'An allowlist entry is only ever removed, once.';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER command_allowlist_immutable_check BEFORE UPDATE ON command_allowlist
    FOR EACH ROW EXECUTE FUNCTION command_allowlist_refuse_change();
```

Downgrade of 0025 drops each trigger, then its function, in reverse order. `approval_request_hash` goes last.

## `backend/tests/approvals_helpers.py` (step 3; step 4 adds two helpers)

Module docstring: "Shared helpers of the approval-bypass suite: the rows an execution needs, inserted as the owner or as a role." It imports `owner_session` from conftest, `text`, `UUID`, `make_group` and `make_server` from `vault_helpers` (re-exported), and the role constants from `app.core.db_roles`.

```python
CHECK_VIOLATION = "23514"
UNIQUE_VIOLATION = "23505"
INSUFFICIENT_PRIVILEGE = "42501"

async def as_role(sql: str, params: dict | None = None, role: str | None = None):
    """Runs one statement in its own transaction, as `role` (SET LOCAL ROLE) or as the owner when None, commits,
    and returns the result's first column of the first row, or None."""

async def make_user(email: str) -> UUID          # owner: INSERT INTO users (id, email, name, password_changed_at)
async def make_tool_call(user_id: UUID, risk_class: str = "change") -> UUID
    # owner: an agent_sessions row (profile_name 'probe', backend 'litellm', model 'probe-model'),
    # then tool_calls (tool 'run_command', arguments '{}', state 'pending')
async def make_approval(tool_call_id, server_id, command, secret_names=(), *, risk_class="change",
                        role=GATEWAY_ROLE, expires_in="15 minutes") -> UUID
    # INSERT … (server_name 'probe', request_hash '\x'::bytea, expires_at now() + :expires_in::interval) RETURNING id.
    # The trigger replaces the hash. A negative interval ('-1 minute') makes one already past its expiry.
async def approve(approval_id, approver_id, *, second_approver_id=None, second_factor=False) -> None
    # API role: UPDATE approvals SET state='approved', approver_id, approved_at=now(), decided_at=now(),
    # second_approver_id, second_approved_at=(now() if second else NULL), second_factor_at=(now() if factor else NULL)
async def decide(approval_id, state: str, by: UUID) -> None
    # API role: 'rejected' sets rejected_by_id=by and reason='Not now'; 'expired' and 'replaced' set only state and decided_at
async def request_hash(approval_id) -> bytes      # owner SELECT request_hash
async def sql_hash(server_id, command, secret_names) -> bytes   # owner SELECT approval_request_hash(...)
```
Step 4 adds:
```python
async def make_allowlist_entry(server_id, command, created_by_id) -> UUID   # API role
async def insert_execution(*, server_id, command, secret_names=(), approval_id=None, allowlist_id=None,
                           role: str | None = EXECUTOR_ROLE) -> UUID
    # INSERT INTO executions (id, approval_id, allowlist_id, server_id, server_name, command, secret_names)
    # VALUES (gen_random_uuid(), …, 'probe', …) RETURNING id
```
Pass `secret_names` as a Python list; asyncpg maps it to `text[]`. Cast explicitly with `CAST(:names AS text[])`.

Shared fixture in `test_approval_bypass.py`: `pytestmark = pytest.mark.usefixtures("clean_auth")`. A `world` fixture returns a small dataclass `World(owner, admin, other_admin, server, other_server, tool_call)`: two servers `web-01` and `web-02` in group `Web`, three users, one tool call.
`ROLES_THAT_EXECUTE = [EXECUTOR_ROLE, None]`, with ids `["executor", "owner"]`, for `@pytest.mark.parametrize("role", …)`.

## Steps

### 1. Migration 0024 with the two roles and the four agent tables

**Files:** create `backend/migrations/versions/0024_agent_tables.py`, `backend/app/agents/__init__.py` (empty), `backend/app/agents/models.py`. Modify `backend/app/core/db_roles.py`, `backend/app/models.py`, `backend/tests/security/test_db_privileges.py`, `backend/tests/test_migrations.py`, `backend/tests/conftest.py`.

**Tests first:**
- `test_db_privileges.py`:
  - Import `AGENT_ROLE` and `GATEWAY_ROLE` from `app.core.db_roles`.
  - Add the step 1 rows of the Grants section to `API_GRANTS` and `API_COLUMN_GRANTS`, with one comment line each.
  - New `AGENT_GRANTS`, `AGENT_COLUMN_GRANTS`, `GATEWAY_GRANTS` and `GATEWAY_COLUMN_GRANTS`, each with a comment.
  - New `test_the_agent_and_gateway_roles_are_not_superusers_and_own_nothing`, parametrized over both roles, in the style of the executor test.
  - New `test_the_agent_and_gateway_roles_table_grants_are_the_declared_ones`, parametrized over (role, grants).
  - Two lines in `test_the_column_grants_are_the_declared_ones`.
  - Update the module docstring.
- `test_migrations.py`: `AGENT_TABLES = ("agent_profiles", "agent_sessions", "tool_calls", "agent_messages")`, `_agent_objects()` (the `to_regclass` of each, plus EXISTS in `pg_roles` for each new role), and `test_0024_goes_down_and_up_again`: downgrade to `"0023"`, assert all None and False in a `try`, `finally: upgrade_to_head()`, then assert the names and True.

**Run:** `megoocolab-runner services run test -- uv run pytest tests/security/test_db_privileges.py tests/test_migrations.py`. It is expected to fail on the missing roles, tables and grants.

**Implement:**
- The step 1 tables of the plan's Table definitions.
- The roles block, USAGE, and the step 1 grants.
- The downgrade.
- `db_roles.py`: `AGENT_ROLE = "megooitadmin_agent"` and `GATEWAY_ROLE = "megooitadmin_gateway"`. Add a docstring sentence: migration 0024 creates them without login, and no password step exists yet.
- Models, with a docstring per class.
- `app/models.py`: `import app.agents.models  # noqa: F401`, in alphabetical order.
- `conftest.py::clean_auth`: before `DELETE FROM users`, delete `agent_messages`, `tool_calls`, `agent_sessions`, `agent_profiles`, in that order. Extend its comment.

**Run again:** the same command passes, including `test_the_models_match_the_migrations` and `test_revisions_are_numbered_consecutively_from_0001`. Then run the migrate down-and-up check.

**Commit:** `feat(agents): the agent profile, session, transcript and tool call tables, and the worker's and gateway's roles`

### 2. Migration 0024 gets the approvals, executions and allowlist tables

See step 2 in `steps`.

### 3. Migration 0025: the request hash and approvals_state_check

See step 3.

### 4. executions_approval_check: the rule

See step 4.

### 5. Executions and allowlist entries keep their content, and the roles' limits

See step 5.

### 6. AGENTS.md describes the new roles and the approval-bypass suite

See step 6.

(The step details below are the full instructions. They are repeated in the `steps` array verbatim.)

## Final verification

From `backend/`. The backend has no parallel runner (no pytest-xdist), so the suite runs serially, as AGENTS.md documents:
- `megoocolab-runner services run test -- uv run pytest` (full backend suite; compare against the baseline and rerun failures alone)
- `megoocolab-runner services run image -- uv run pytest -m docker`
- `megoocolab-runner services run stack -- uv run pytest -m stack`
- `make test-security` (from the repository root), which now includes `test_approval_bypass.py`
- `megoocolab-runner services run migrate -- sh -c 'uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head'`, and once more with `downgrade -2`, so 0024 goes down and up too
- The frontend and release-tools checks are unaffected. Run them as AGENTS.md says.

The feature is proven when `test_approval_bypass.py` shows an execution without an approved, matching approval refused under `executions_approval_check`, for the executor's role and for the owner.
