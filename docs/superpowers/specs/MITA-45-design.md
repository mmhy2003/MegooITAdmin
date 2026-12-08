# MITA-45 · Agent data model and the "no execution without approval" rule

## Goal

The database gets the seven tables of the agent core and two new roles, and it refuses, by itself, any `executions`
row that is not backed by an approved approval or a matching allowlist entry. Nothing changes on screen yet: the
gateway, the worker, the approvals API and the executor's use of these tables come in later Phase 4 tasks.

The design matches mockup v1 ("Agent data model and the approval gate").

## Terms

| Term | Meaning | Words to avoid |
|---|---|---|
| **Approval** | One row of `approvals`: a request to run one exact command on one server with its secret names, which a person decides. | permission, ticket |
| **Execution** | One row of `executions`: one command run on one server by the executor. | run, job |
| **Allowlist entry** | One row of `command_allowlist`: an exact command a person pre-approved for one server, without secrets. | whitelist, template |
| **Risk class** | The platform's class of a tool call: `platform_read`, `server_read`, `change`, `destructive`, `forbidden`. | severity, level |
| **The rule** | What the database checks before it lets an execution in (see Architecture). | policy |
| **Basis** | The approval or the allowlist entry an execution names. Exactly one. | reason, source |
| **Worker** | The agent worker service, which runs agent sessions and stores transcripts. Role `megooitadmin_agent`. | agent runtime, runner |
| **Gateway** | The tool gateway service, which agents call. Role `megooitadmin_gateway`. | MCP server, proxy |

## Decisions

### Locked decisions

**1. One approval is one command on one server, used by at most one execution.**

A tool call for three servers, or a plan of four steps, makes several approvals that share the tool call (`tool_call_id`
and a `step` number). The inbox groups them into one card.

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **One command on one server** | mixed | good | good | good |
| The whole tool call in one row | good | mixed | mixed | good |
| One command, and no plans or multi-server calls | poor | good | mixed | good |

- **Weakest axis of the chosen option: UX.** A 3-server call is 3 rows. The inbox (MITA-50) must group the rows of one
  tool call, or an admin would decide them one by one.
- **The whole tool call** lost because the database could then check "approved" but not that each execution is one of
  the approved commands, unless a child table of items is added, which is this option again with one more table.
- **No plans or multi-server calls** lost because PRD §7.1 and §8.5 ask for both, and the model would have to change
  when they arrive.

**2. The database checks the full rule, in a trigger.**

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **The full rule, in a trigger** | — | mixed | good | good |
| Keys only, no trigger | — | mixed | mixed | good |
| Only "an approved approval exists" | — | poor | poor | good |

- **Weakest axis of the chosen option: correctness.** The rule lives in a PL/pgSQL function, which must be read and
  tested as code, where a foreign key is checked by PostgreSQL itself. The approval-bypass suite starts in this task
  to cover it.
- **Keys only** lost because composite foreign keys cannot check expiry or a removed allowlist entry: both would be
  left to the executor's code.
- **Approved only** lost because an execution could cite an approval given for another command.

### Routine choices

- A destructive approval becomes approved only with a different second approver **or** a recorded second factor. The
  database accepts either; which of the two a server group demands is a setting of a later task (the person's answer).
- Two new roles: `megooitadmin_agent` for the worker and `megooitadmin_gateway` for the gateway (the person's answer).
- The transcript tables are named `agent_sessions` and `agent_messages`, not the PRD's `sessions` and `messages` (the
  person's answer).
- An allowlist entry holds no secrets: an execution let in by one names no secret (the person's answer).
- Mockup v1 was accepted without change, with the choices below that it showed as assumed.

My choices, shown in the mockup and accepted with it:

- An approval's states are `pending`, `approved`, `rejected`, `expired` and `replaced`. Only a pending approval can
  change. `approved` is final.
- A row can only be inserted as `pending`, so nobody can insert an approval that is already approved.
- An approval's content (server, command, secret names, risk class, hash) never changes. An admin's edit (PRD §8.5)
  makes a new approval that names the old one in `replaces_id`; the old one becomes `replaced`.
- The database computes the request hash itself, in one SQL function. No Python code computes it.
- No role can delete an approval, an execution or an allowlist entry. A removed allowlist entry is kept and marked
  removed, so an old execution still points to what allowed it.
- The two new roles are created without login, as `0020_vault.py` did for the executor's role. Each service's task
  gives its role a password, its `.env` line and its Compose lines.
- This migration grants the new roles only the seven tables. Their grants on `audit_log`, `servers` and `secrets`
  come with the code that needs them, as `0021_executor_servers.py` did for the executor.
- A person who approved, edited or pre-approved cannot be deleted with those rows: no cascade from `users` on
  `approvals`, `command_allowlist` or `agent_sessions`.
- A removed server leaves its rows: `server_id` becomes NULL and `server_name` stays, as `remote_sessions` and
  `secret_usage` do.

## Verified facts

- The executor runs one command on one server with a list of secret names per request, at most 16 names and 16384
  characters (`backend/app/executor/schemas.py`).
- The executor makes the execution's ID itself and records `execution.started` before any value is opened
  (`backend/app/executor/service.py`). It writes no table of executions today.
- Four roles exist: `megooitadmin_api`, `megooitadmin_collector`, `megooitadmin_logs`, `megooitadmin_executor`
  (`backend/app/core/db_roles.py`). MITA-40 left the agent role to Phase 4 (`docs/superpowers/specs/MITA-40-design.md`).
- A trigger that raises `check_violation` under a constraint name already stands in for a CHECK that must look at
  another table: `secret_grants_server_group_check` in `backend/migrations/versions/0020_vault.py`. Its functions are
  SECURITY INVOKER.
- `test_db_privileges.py` fails when a role's grants differ from `API_GRANTS`, `EXECUTOR_GRANTS` and the column
  grant sets, and when a model's table is missing from `API_GRANTS` (`backend/tests/security/test_db_privileges.py`).
- `test_only_the_executor_role_can_select_the_encrypted_columns` lists every role of the cluster, so it covers the
  two new roles without a change (`backend/tests/security/test_vault_storage.py`).
- The canary suite reads every table from `information_schema.tables`, so the new tables are among its places to
  look without a change (`backend/tests/security/canary.py`).
- `make test-security` runs everything under `backend/tests/security`, so a new suite there joins it (`Makefile`).
- The risk classes are already an enum, `RiskClass` in `backend/app/audit/events.py`.
- Secret names are unique without regard to case (`secrets_name_key` on `lower(name)`, `backend/app/vault/models.py`).
- The database image is `timescale/timescaledb-ha:pg18` (`docker-compose.yml`), which has `sha256()` built in.
- The services never hold the owner's database URL: the entrypoint unsets it (`backend/docker-entrypoint.sh`).
- The tests' clean-up deletes `users` and `servers` in a fixed order (`backend/tests/conftest.py`).
- The last migration is `0023_vault_door.py`, and revisions must be numbered without a gap
  (`backend/tests/test_migrations.py`).

## Architecture

**Pieces**

- **Migrations** from `0024`: the two roles, the seven tables with their keys and CHECKs, the grants, then the hash
  function and the four triggers. The plan may split them into two revisions (tables and grants, then the rule).
- **Models**: `backend/app/agents/models.py` (`AgentProfile`, `AgentSession`, `AgentMessage`, `ToolCall`) and
  `backend/app/approvals/models.py` (`Approval`, `Execution`, `AllowlistEntry`), in the style of
  `app/vault/models.py`, and both imported in `backend/app/models.py`. Triggers and functions live only in the
  migration, as in 0020.
- **Role names**: `AGENT_ROLE` and `GATEWAY_ROLE` in `backend/app/core/db_roles.py`. No password step yet.
- **Tests**: the new `backend/tests/security/test_approval_bypass.py`, and additions to `test_db_privileges.py`,
  `test_migrations.py` and `conftest.py`.
- **AGENTS.md**: the Migrations paragraph names the two roles and their grant sets, and the security suites
  paragraph says what the approval-bypass suite covers now.

No service code changes: the executor, the backend's routes and the frontend stay as they are.

**The rule** (trigger `executions_approval_check`, BEFORE INSERT on `executions`)

An execution names exactly one basis (CHECK `executions_basis_check`). Then:

- **An approval**: its state is `approved`, the database's clock is before its `expires_at`, its `server_id` is the
  execution's, and its request hash equals the hash of the execution's own server, command and secret names. A unique
  key on `executions.approval_id` makes it single-use.
- **An allowlist entry**: it is not removed, its `server_id` is the execution's, its command is the execution's
  command exactly, and the execution names no secret.

Anything else raises `check_violation` with the constraint name `executions_approval_check` and a detail that says
which condition failed, never a command or a name. It applies to every role, the executor's and the owner's included.

**What keeps the rule true after the insert**

- `executions_immutable_check` (BEFORE UPDATE): an execution's basis, server name, command, secret names and start
  time never change. Only its result columns do, and `server_id` may become NULL.
- `approvals_state_check` (BEFORE INSERT OR UPDATE): a new row is `pending` with no decision fields, and gets its
  hash from the database; content never changes; state changes only from `pending`; `server_id` may become NULL.
- `command_allowlist_immutable_check` (BEFORE UPDATE): the command and who added it never change; an entry is marked
  removed once; `server_id` may become NULL.
- Because `approved` is final and content is fixed, the rule needs no row lock: the executor's role gets no UPDATE on
  `approvals`.

**The hash**: `approval_request_hash(server_id, command, secret_names)` is SHA-256 over one unambiguous form of the
three (a JSON array of the server's ID, the command, and the names lower-cased and sorted). Order and case of secret
names do not matter; every other difference does.

## Data and interfaces

Every ID is a UUID; every time is `timestamptz`; text enums are CHECKs, as elsewhere in the repository.

| Table | Columns | Rules |
|---|---|---|
| `agent_profiles` | `id`, `name`, `backend`, `model`, `launch_command`, `system_instructions`, `timeout_seconds`, `max_commands`, `token_budget`, `created_at`, `updated_at` | `backend` is `litellm` or `acp`; a LiteLLM profile has a model and no launch command, an ACP profile has a launch command; names unique without regard to case; an empty limit means none |
| `agent_sessions` | `id`, `user_id`, `agent_profile_id`, `profile_name`, `backend`, `model`, `title`, `started_at`, `ended_at` | `user_id` → `users`; `agent_profile_id` → `agent_profiles`, NULL once the profile is deleted, with the name, backend and model kept as they were at the start |
| `agent_messages` | `id`, `session_id`, `seq`, `role`, `content` (JSON), `author_id`, `tool_call_id`, `created_at` | `role` is `user`, `assistant`, `tool` or `system`; `seq` is assigned by the database and orders a session's transcript; `author_id` → `users`, the person who wrote a `user` message |
| `tool_calls` | `id`, `session_id`, `tool`, `arguments` (JSON), `risk_class`, `state`, `detail`, `created_at`, `finished_at` | `risk_class` is one of the five; `state` is `pending`, `run`, `rejected`, `blocked` or `failed`; a `forbidden` call is only ever `blocked`; `tool` matches `secret_grants_tool_check`'s pattern |
| `approvals` | `id`, `tool_call_id`, `step`, `server_id`, `server_name`, `command`, `secret_names` (text array), `risk_class`, `request_hash`, `state`, `replaces_id`, `edited_by_id`, `approver_id`, `approved_at`, `second_approver_id`, `second_approved_at`, `second_factor_at`, `rejected_by_id`, `reason`, `decided_at`, `expires_at`, `created_at` | see below |
| `executions` | `id`, `approval_id`, `allowlist_id`, `server_id`, `server_name`, `command`, `secret_names`, `started_at`, `finished_at`, `exit_status`, `timed_out`, `error`, `output`, `output_bytes`, `truncated`, `duration_ms`, `shell` | exactly one basis; `approval_id` unique; the rule; no result before `finished_at`; `output` is the redacted, cut output |
| `command_allowlist` | `id`, `server_id`, `server_name`, `command`, `created_by_id`, `created_at`, `removed_at`, `removed_by_id` | at most one live entry per server and command; removed means both `removed_` columns set |

**Rules on `approvals`**

- `risk_class` is `server_read`, `change` or `destructive`: a platform read needs no approval and a forbidden call
  never gets one.
- `command` is 1 to 16384 characters and `secret_names` holds at most 16 names, the executor's own bounds.
- `approvals_approved_check`: an approved row has an approver.
- `approvals_destructive_check`: an approved destructive row has a second approver or a `second_factor_at`.
- `approvals_second_approver_check`: a second approver is never the approver.
- `approvals_rejected_check`: a rejected row has who rejected it and a reason.
- `approvals_decided_check`: `decided_at` is set exactly when the row is not pending.
- `replaces_id` and `edited_by_id` are set together: an admin's edit.

**Grants** (a dash is no access)

| Table | `megooitadmin_api` | `megooitadmin_agent` | `megooitadmin_gateway` | `megooitadmin_executor` |
|---|---|---|---|---|
| `agent_profiles` | SELECT, INSERT, UPDATE, DELETE | SELECT | — | — |
| `agent_sessions` | SELECT, INSERT, UPDATE (`title`, `ended_at`) | SELECT, UPDATE (`title`, `ended_at`) | SELECT | — |
| `agent_messages` | SELECT, INSERT | SELECT, INSERT | — | — |
| `tool_calls` | SELECT | — | SELECT, INSERT, UPDATE (`state`, `detail`, `finished_at`) | — |
| `approvals` | SELECT, INSERT, UPDATE (the decision columns and `expires_at`) | — | SELECT, INSERT | SELECT |
| `executions` | SELECT | — | — | SELECT, INSERT, UPDATE (the result columns) |
| `command_allowlist` | SELECT, INSERT, UPDATE (`removed_at`, `removed_by_id`) | — | SELECT | SELECT |

The two new roles also get USAGE on schema `public`. The downgrade drops the triggers, functions and tables, then
`DROP OWNED BY` and `DROP ROLE` for both roles, as 0020 does.

## Error handling and edge cases

- **Two executions for one approval at once**: the unique key lets one in; the other gets a unique violation.
- **An approval decided or expired while the executor inserts**: the trigger reads the committed row at the insert.
  Only `approved` and unexpired passes, and `approved` cannot be taken back.
- **Expiry** is read from the database's clock at the insert, not from the executor's.
- **A server removed** after approval: `server_id` is NULL on the approval, so no execution matches it any more.
- **An allowlist entry removed** between the gateway's look and the executor's insert: the insert is refused.
- **A basis that does not exist**: the foreign key refuses it.
- **Secret names** in another order or another case match; an added or missing name does not.
- **An execution that fails after its insert** (server unreachable, connection lost) has used its approval. The agent
  proposes again and a person approves again: the command may have partly run.
- **The trigger function runs as the caller** (SECURITY INVOKER, as in 0020). A role without SELECT on `approvals`
  and `command_allowlist` gets "permission denied" instead of an execution: it fails closed.
- **Deleting a user or an agent session** that approvals or tool calls point to is refused by the foreign keys. The
  tests' clean-up deletes the seven tables first.

## Testing

Tests first, each watched failing, as AGENTS.md asks.

- **`tests/security/test_approval_bypass.py`** (new, part of `make test-security`). Each insert is tried as the
  executor's role and as the owner, and must fail with the named constraint:
  - no basis; both bases; a basis that does not exist;
  - an approval that is pending, rejected, expired or replaced; an approved one past `expires_at`;
  - an approved one for another server; for a command that differs by one character or a trailing space; with a
    secret name added or left out;
  - the same approval a second time, one after the other and from two connections at once;
  - an allowlist entry that is removed, for another server, for another command, or with a secret named;
  - an approval whose server was removed.
  - It passes for an approved, unexpired, matching approval (names in another order and case too) and for a live,
    matching allowlist entry.
  - **Around the rule**: an approval cannot be inserted as approved; a decided approval cannot change; an approval's
    command, server, secret names, risk class and hash cannot change; an execution's basis and command cannot change;
    an allowlist entry's command cannot change and it cannot be un-removed.
  - **Destructive**: approved with one approver and no second factor is refused; with the same person twice is
    refused; with a different second approver passes; with a second factor passes.
  - **Roles**: the API's, the worker's and the gateway's roles cannot insert an execution; the gateway's and the
    executor's cannot decide an approval; the worker's cannot insert a tool call or an approval; the gateway's cannot
    read `agent_messages`; the executor's cannot insert an approval or an allowlist entry; no role can delete from
    `approvals`, `executions` or `command_allowlist`.
- **`tests/security/test_db_privileges.py`**: the seven tables in `API_GRANTS` and `API_COLUMN_GRANTS`; new
  `AGENT_GRANTS`, `GATEWAY_GRANTS` and their column grant sets; the three tables added to `EXECUTOR_GRANTS` and
  `EXECUTOR_COLUMN_GRANTS`; both new roles are not superusers and own nothing.
- **`tests/test_migrations.py`**: each new revision goes down and up again (tables, functions and roles gone, then
  back), and `test_the_models_match_the_migrations` passes.
- **`tests/conftest.py`**: the clean-up deletes the seven tables before `users` and `servers`.
- **Checks to run**: the focused suites per step; on the last step the backend suite, `-m docker`, `-m stack`,
  `make test-security` and the migration down-and-up check on the scratch database. The frontend and release-tools
  checks are unaffected and run as AGENTS.md says.

## Risks

- **The owner and a superuser can switch a trigger off**, as they can drop any constraint. No service holds the
  owner's URL. A migration that disables one of the four triggers would show in review and fail the bypass suite.
- **The rule is code.** A mistake in the function is a hole. The bypass suite lists every way around it that this
  design names; a way nobody thought of would show only in the external review (Phase 8).
- **The second factor is the API's word.** The database refuses a destructive approval with no second factor
  recorded, but cannot tell a checked code from a row the API wrote wrongly. The approvals API task must test that.
- **The executor's door still checks nothing.** Until the executor inserts its `executions` row, a caller with the
  door's token could run an unapproved command, as MITA-42 recorded. The door stays shut on a real instance: this task
  writes no `EXECUTOR_TOKEN`.
- **Later tasks may need columns this design did not foresee.** The tables are empty until the gateway exists, so a
  change is a small migration.
- **The hash's form is fixed once rows exist.** Changing it later means recomputing every stored hash in a migration.
- **Stored output is large**: up to the executor's cap (1024 KiB) per execution. Retention is not decided (PRD §17.2).

## Deferred

- **The executor inserts its `executions` row and takes its basis at the door**, then `EXECUTOR_TOKEN` for a real
  instance. Reopens with the gateway task; the check comes first, as MITA-42 said.
- **Linking `secret_usage` to its execution** (left open by MITA-43). Reopens with the task above.
- **Logins, passwords, `.env` and Compose lines for the two new roles.** Reopens with each service's task.
- **Grants on `audit_log`, `servers`, `secrets` and `secret_grants` for the new roles.** Reopens with the code that
  writes or reads them.
- **Which of the two ways a group demands for destructive approvals.** Reopens with the approvals API task.
- **Marking unanswered approvals `expired`** (a sweeper). Reopens with the approvals API task; until then an old
  pending approval is dead by its `expires_at`.
- **File tools** (`read_file`, `write_file`): an approval that holds a diff. Reopens when the executor can read and
  write files.
- **Allowlist entries for jobs and playbook versions, and command templates.** Reopens with Phase 7.
- **Which servers a session is about, token counts and cost on a session, and how long transcripts are kept.**
  Reopens with the agent loop and the chat.
- **Retrying an approval whose execution failed before the command ran.** Reopens if admins find re-approving
  burdensome.
- **`search_outbox` rows for sessions and approvals.** Reopens with Phase 6.

## Out of scope

The gateway and its tools; the worker and the agent loop; the approvals API, the inbox and the chat; any change to
the executor's code or its door; risk classification; notifications; the Audit page; playbooks, jobs and reports;
any screen.
