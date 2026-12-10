# MITA-47 plan: the approval engine, the five server tools and the command account

## Goal

An agent proposes work on servers through five gateway tools; a person approves, edits or rejects it through the API;
the executor runs only what the database's rule lets in, as `megoo` or a command account; the agent is told `run`,
`rejected` or `blocked`.

## Architecture

The gateway turns a tool call into a **plan** (one server group, ordered steps, each classified), records the tool
call with one approval per step and server, waits on those rows, then sends each step to the executor's door in
order. The executor inserts the `executions` row first (the trigger decides), then opens values, signs in (with the
commands key when the server has a command account) and stores the result. The API (`app/approvals/`) reads
proposals and writes decisions; a sweeper in the backend's lifespan expires undecided rows.

## Conventions every step follows

- Run backend commands from `backend/`. Focused test run: `megoocolab-runner services run test -- uv run pytest -q <files>`.
  Never `-n` for a few files. The backend declares no linter or type checker: the focused run is the check.
- Frontend (from `frontend/`): `npx vitest run <files>`, `npx tsc --noEmit`, `npx eslint <changed files>`.
- Migrations: `megoocolab-runner services run migrate -- sh -c 'uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head'`.
- Test first, watch it fail for the stated reason, implement, watch it pass, commit with `type(area): sentence` and the
  body's why, ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Every `record(...)` call stays last in its transaction (it holds the audit chain lock). No log line holds a command,
  an edit, an output, a code or a value.
- New tests that need the API use the `api` fixture and `auth_helpers.signed_in`; gateway tests use
  `gateway_helpers.running`, `mcp_client`, `call`, `make_inventory`; SQL as roles uses `approvals_helpers.as_role`.

## File map

| File | Responsibility |
|---|---|
| `backend/migrations/versions/0028_approval_engine.py` (new) | Group policy columns, approval/execution kind, classification, flags, `executions.tool_call_id`, `secret_usage.execution_id`, triggers, grants |
| `backend/migrations/versions/0029_commands_key.py` (new) | `platform_ssh_keys.purpose`, one row per purpose, API column grant on `purpose` |
| `backend/app/approvals/models.py` | New columns; `APPROVAL_KINDS`, `DESTRUCTIVE_APPROVALS` |
| `backend/app/inventory/models.py` | `ServerGroup.destructive_approval`, `own_session_approvals` |
| `backend/app/agents/models.py` | unchanged states; `TOOL_CALL_STATES` already has `pending` |
| `backend/app/vault/models.py` | `SecretUsage.execution_id`, `PlatformSshKey.purpose` |
| `backend/app/core/config.py` | `executor_url`, `approval_sweeper` |
| `backend/app/executor/schemas.py`, `service.py`, `audit.py`, `main.py`, `__main__.py` | Basis at the door, the execution row, results, refusals, unfinished rows closed, command account sign-in |
| `backend/app/executor/files.py`, `file_read.sh`, `file_write.sh` (new) | The `file_write` kind |
| `backend/app/executor/basis.py` (new) | Trigger detail → refusal reason; who asked (tool call → session → person) |
| `backend/app/executor/vault_door.py`, `openings.py` | `ssh-key` reads purpose `platform` only; new `POST /internal/command-account-check` for the backend |
| `backend/app/vault/platform_key.py`, `door.py`; `backend/app/ssh/keys.py`, `client.py`, `cli.py` | Commands key made, sealed, held; `connect(..., key=)`; `public-key --commands`; `VaultDoor.command_account_check` |
| `backend/app/ssh/megoo-setup.sh` | `--commands-key`, `--commands-user`, the check of the command account |
| `backend/app/inventory/server_schemas.py`, `connection.py`, `connection_schemas.py`, `server_router.py` | `command_account`; eighth check; `commands_key` in `GET /ssh/public-key` |
| `backend/app/gateway/classifier/rules.py` (changed), `paths.py` (new) | `megoo-ctl` rules; known secret paths |
| `backend/app/gateway/executor_door.py`, `startup.py`, `waiting.py`, `proposals.py` (new) | Door client; `interrupted` at start; wait loop; one proposal from plan to outcome |
| `backend/app/gateway/dispatch.py`, `main.py`, `__main__.py`, `audit.py` | `ToolSpec.plan`; caller-gone watcher; model per call; group in events |
| `backend/app/gateway/tools/commands.py`, `files.py`, `logs.py`, `processes.py` (new); `servers.py`, `__init__.py` | The five tools; `get_server` says command account |
| `backend/app/approvals/router.py`, `service.py`, `views.py`, `schemas.py`, `actions.py`, `second_factor.py`, `allowlist.py`, `allowlist_router.py`, `policy.py`, `sweeper.py` (new) | The API, the code check, the allowlist, the group policy, the sweeper |
| `backend/app/main.py` | Routers; sweeper task behind `APPROVAL_SWEEPER` |
| `docker-compose.yml`, `docker-compose.build.yml`, `Makefile`, `.env.example`, `tools/stacks/*.env` | `EXECUTOR_TOKEN` written and passed; `executor-door` alias; `EXECUTOR_URL`; `make ssh-commands-key` |
| `tools/fake-server/authorize-key`, `backend/tests/fake_server.py`, `backend/tests/conftest.py` | `megoo-run` on the fake server with the tests' commands key |
| `backend/tests/...` | See each step |
| `frontend/src/lib/approvals.ts` (new), `lib/servers.ts` | Policy API, `command_account` in drafts |
| `frontend/src/components/settings/approval-policy-dialog.tsx` (new), `groups-page.tsx` | The Approvals dialog |
| `frontend/src/components/servers/server-dialog.tsx`, `connection-result.tsx`, `platform-access-card.tsx` | Commands run as, eighth check, two keys |
| `docs/server-setup.md`, `README.md`, `AGENTS.md` | Command account, `EXECUTOR_TOKEN`, `APPROVAL_SWEEPER`, the suites |

## Contracts (referenced by the steps)

### C1. Migration 0028

```
server_groups.destructive_approval text NOT NULL DEFAULT 'two_approvers_with_codes'
  CHECK (destructive_approval IN ('one_with_code','two_approvers','two_approvers_with_codes'))  name server_groups_destructive_approval_check
server_groups.own_session_approvals boolean NOT NULL DEFAULT true
approvals.kind text NOT NULL DEFAULT 'command' CHECK (kind IN ('command','file_write'))      approvals_kind_check
approvals.classification jsonb NULL      -- {"rule","model_asked","model","steered","silent","probabilities":{"server_read":int,"change":int,"destructive":int}|null}
approvals.flags text[] NOT NULL DEFAULT '{}'  CHECK (flags <@ ARRAY['secret_path']::text[])  approvals_flags_check
executions.kind text NOT NULL DEFAULT 'command' CHECK (kind IN ('command','file_write'))    executions_kind_check
executions.tool_call_id uuid NOT NULL REFERENCES tool_calls(id)                               executions_tool_call_id_fkey; index executions_tool_call_id_idx
secret_usage.execution_id uuid NULL REFERENCES executions(id)                                 secret_usage_execution_id_fkey
```

- `approvals_check_state()` is replaced: the content tuple also holds `kind`, `classification`, `flags`.
- `executions_refuse_change()` is replaced: the fixed tuple also holds `kind`, `tool_call_id`.
- `executions_check_approval()` is replaced with two more approval checks after the hash check, and one allowlist
  check, each with its own DETAIL: `'The kind differs from the approval.'`, `'The tool call differs from the approval.'`,
  `'An execution allowed by an allowlist entry is a command.'`. Existing details stay word for word.
- Grants: `GRANT SELECT (id, session_id) ON tool_calls TO megooitadmin_executor`;
  `GRANT SELECT (id, user_id, profile_name, model) ON agent_sessions TO megooitadmin_executor`;
  `GRANT SELECT (name) ON users TO megooitadmin_executor` (an `on_behalf_of` Person needs the name: the design names
  the two other grants for this purpose, and `Person` has a required `name`);
  `GRANT UPDATE (destructive_approval, own_session_approvals)` is covered by the API's table UPDATE on `server_groups`;
  `GRANT SELECT ON log_file_allowlist TO megooitadmin_gateway`.
- Downgrade drops all of it and restores the 0025 functions verbatim (copy them in).

### C2. The executor's door

Request (`ExecutionRequest`, `extra="forbid"`): existing fields plus `kind: Literal["command","file_write"] = "command"`,
`tool_call_id: UUID`, `approval_id: UUID | None`, `allowlist_id: UUID | None`, with a model validator: exactly one of
the two. `file_write` requires `secrets == []`.

Order in `Executor.prepare`: bounds → server checks → `usable_secrets` → **one transaction**: insert `executions`
(`id`, basis, `kind`, `tool_call_id`, `server_id`, `server_name`, `command`, `secret_names` = stored spellings), the
`secret_usage` rows with `execution_id`, then `record(execution.started)`; commit. A refused insert rolls back and
records `execution.refused` alone:

| Error | Status | Reason |
|---|---|---|
| check_violation `executions_approval_check`, detail "does not exist" | 409 | `not_approved`, `detail: approval_missing` / `allowlist_missing` |
| "is not approved." | 409 | `not_approved` / `approval_pending` |
| "has expired." | 409 | `not_approved` / `approval_expired` |
| "another server", "differ from the approval", "kind differs", "tool call differs" | 409 | `not_approved` / `approval_mismatch` |
| "is removed." | 409 | `not_approved` / `allowlist_removed` |
| other allowlist details | 409 | `not_approved` / `allowlist_mismatch` |
| unique_violation `executions_approval_id_key` | 409 | `approval_used` |
| foreign key on `tool_call_id` | 409 | `not_approved` / `tool_call_missing` |
| `file_write` text that does not parse (C3) | 422 | `bad_file_write` (before any insert) |

The HTTP answer for `not_approved` is `{"detail": {"reason": "not_approved", "why": "<detail reason>"}}`; others keep
`{"detail": "<reason>"}`. The map lives in `executor/basis.py` as `refusal_of(error: IntegrityError) -> tuple[str, str | None]`,
matching the constraint name and the DETAIL text.

Result: the row's result columns are written in the same transaction as `execution.finished` (`exit_status`,
`timed_out`, `error`, `output` with `\x00` replaced by `�`, `output_bytes`, `truncated`, `duration_ms`, `shell`,
`finished_at`). An error after the insert (`_end`) writes `error=<reason>` and `finished_at`. The response gains
`error: str | None` and `kind`; `exit_status`/`shell` may be null when `error` is set (file writes, `cancelled`).
At start (`__main__._start`) the executor runs
`UPDATE executions SET finished_at=now(), error='interrupted' WHERE finished_at IS NULL` and records one
`execution.finished` per row with `error: interrupted`.

Events: `started`/`finished`/`refused` keep their detail and add `basis` (`{"approval_id"}` or `{"allowlist_id"}`),
`kind`, `account` (the user signed in as, on `started`), `tool_call_id` and `agent_session_id` in context, the
agent session's person as `on_behalf_of` (read by `basis.who_asked(session, tool_call_id) -> Person | None`).

### C3. A `file_write` text and the scripts

The approval's and the request's `command` is exactly `json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))` of either
`{"as_root": bool, "edits": [{"new": str, "old": str}, ...], "path": str}` (1 to 20 edits) or
`{"as_root": bool, "content": str, "path": str}`. `executor/files.py: parse(text) -> FileWrite` accepts only that exact
canonical form (re-dumping must give the same text), an absolute normalised path (`remote.files.clean_path(p) == p`),
`old` non-empty and `old != new`; else `bad_file_write`. The gateway builds the text with `files.canonical(...)`
from the same module, so both sides agree.

Flow (`executor/files.py: async def write(conn, fw: FileWrite, cap: int) -> FileWriteResult`):

1. Read: run `file_read.sh` (fixed text, shipped as package data, read with `importlib.resources`) through
   `client.run_stdin_script` as `[sudo -n] sh -c "$SCRIPT" megoo-read <path> <mode>` where mode is `edit` or `new`.
   It resolves the path (`readlink -f`), and prints one line
   `ok <resolved> <uid> <gid> <octal mode> <size> <sha256>` then the content base64 (`edit`), or `ok <resolved> new`
   (`new`: the parent is a directory and nothing is at the path), or `error <reason>` with a reason of C3's list.
2. Apply in Python: content must be UTF-8 without NUL (`not_text`), at most `remote.files.TEXT_MAX` (`too_large`);
   each edit's `old` found exactly once in the current text (`edit_not_found`, `edit_ambiguous`), applied in order.
3. Write: `file_write.sh` as `[sudo -n] sh -c "$SCRIPT" megoo-write <resolved> <expected sha256 or new>`, its stdin
   fed by a here-document inside the stdin script holding the new content base64 (the content is never in a command
   line). It checks the target's sha256 again (`file_changed`; `file_exists` for new), `mktemp "<dir>/.<name>.megoo.XXXXXX"`,
   decodes into it, `chown --reference`/`chmod --reference` (0644 and the account's own owner for a new file), `mv -f`.
   Prints `ok <new sha256>` or `error <reason>`; `Permission denied` anywhere is `permission_denied`.
4. Output: `difflib.unified_diff` of the two texts, with `--- a<path>\tsha256:<old>` and `+++ b<path>\tsha256:<new>`
   headers, cut to the cap. Errors: `file_not_found`, `file_exists`, `not_a_regular_file`, `too_large`, `not_text`,
   `edit_not_found`, `edit_ambiguous`, `file_changed`, `permission_denied`.

### C4. Gateway proposal interfaces (`gateway/proposals.py`)

```python
@dataclass(frozen=True)
class Step:
    number: int                       # 1-based, the approval's step
    kind: Literal["command", "file_write"]
    command: str                      # the exact approval text (C3 JSON for file_write)
    secret_names: tuple[str, ...]
    classification: Classification    # from app.gateway.classifier
    rules_class: RiskClass            # classify(command, (), None).risk_class, for the allowlist
    flags: tuple[str, ...]            # ("secret_path",) or ()
    editable: bool                    # run_command only

@dataclass(frozen=True)
class Plan:
    group_id: UUID
    servers: tuple[Server, ...]       # run order: lower(name), id
    steps: tuple[Step, ...]
    reason: str | None
    expected_effect: str | None
    undo: str | None
    timeout_seconds: int
    output_limit_bytes: int
    shape: Callable[["Ran"], dict[str, Any]]   # the tool's `run` answer from the results

class Blocked(Exception):             # -> tool_call blocked, outcome "blocked"
    def __init__(self, reason: str, *, rule: str | None = None, secret: str | None = None, server: Server | None = None): ...
```

`ToolSpec` gains `plan: Callable[[AsyncSession, Identity, Any, DecisionModel | None], Awaitable[Plan]] | None = None`;
a spec with `plan` has `run=None` and `risk_class` is only the table's default. `dispatch.call` gains a
`context: CallContext` (`model: DecisionModel | None`, `caller_gone: asyncio.Event`, `door: ExecutorDoor`) and hands a
`plan` spec to `proposals.propose(sessions, identity, spec, args, source, context) -> Answer`.

Shared helpers in `gateway/tools/common.py` (new): `resolve_servers(db, access, refs) -> tuple[Server, ...]` (each
through `servers.resolve_server`, Linux only `not_a_linux_server`, one group else `servers_in_several_groups`, sorted
by run order), `classified_step(...)`, `rules_step(...)`.

### C5. Outcomes (one JSON text)

As the design's "The outcome". `Ran` holds per step: `step`, `command`, `edited_by` (person name or null),
`results` list of `{"server","exit_status","timed_out","output","truncated","duration_ms"}` |
`{"server","error"}` | `{"server","not_run": true}`, and `failed_at`. A result fails when `error` is set, `timed_out`,
or `exit_status != 0`. `rejected`: `{"outcome":"rejected","reason":<reason or "expired">,"by":<name or null>}` with
`is_error=True`. `blocked`: `{"outcome":"blocked","reason",("rule"|"secret"),"server"}` with `is_error=True`.

### C6. Run order and expiry

Run order: step ascending, then servers by `lower(name)`, then id. Grace for an approved row:
`timeout × (n_steps × n_servers − 1)` where `timeout = arguments.get("timeout_seconds", 60)`, `n_servers` =
`len(arguments["servers"])` for `run_command` else 1, `n_steps` = `len(arguments["steps"])` when present else 1
(`approvals.service.run_grace(tool_call) -> timedelta`). The final approval sets `expires_at = now + 15 min + grace`
on every row; a first of two approvals sets `now + 15 min`.

### C7. Approve (`approvals/service.py: approve(db, request, user, access, tool_call_id, code)`)

In one transaction: lock the tool call's live rows (`state <> 'replaced'`) `FOR UPDATE`; 404 if none or the person may
not read it; 409 `withdrawn` if `tool_calls.state <> 'pending'`; 403 unless `access.manages(group)`; 409
`server_removed` if a row's `server_id` is null; 409 `expired` if any `expires_at <= now`; 409 `already_decided` if
a row is not pending; 403 `own_session_not_allowed` if the person is the session's own and the group's switch is
off. `needed = 2` when the proposal has a destructive row and the group's value is `two_approvers*`, else 1.
`code_needed` when it has a destructive row and the value is `one_with_code` or `two_approvers_with_codes`: missing
→ 422 `code_required`; then `second_factor.check(db, request, user, code, context)` → 401 `wrong_code`/`locked`,
503 `vault_unavailable`. If `approver_id` is set already: same person → 409 `second_approver_needed`; else set
`second_approver_id`, `second_approved_at`, `state='approved'`, `decided_at`, `second_factor_at` (when a code was
checked, on destructive rows), `expires_at` per C6. Else, `needed == 1`: set `approver_id`, `approved_at`, approved,
`second_factor_at` as above; `needed == 2`: set `approver_id`, `approved_at`, `expires_at = now + 15 min`, stays
pending. Event `approval.granted` with `position` (`only`, `first`, `second`), `own_session`, `code` (bool).

## Steps

### 1. Migration 0028: the approval engine's columns, triggers and grants

See the steps array, step 1. (Each step below is written out in full in the `steps` array with the same title; the
markdown keeps the shared contracts above.)

### 2. `EXECUTOR_TOKEN`, `EXECUTOR_URL` and `APPROVAL_SWEEPER`: settings, Compose and `make up`
### 3. The executor records each execution on its basis before it opens a value
### 4. The executor stores each result and closes unfinished executions at its start
### 5. The executor applies a `file_write` as exact edits
### 6. The commands key: made, sealed and held by the executor, shown to people
### 7. `megoo-setup.sh --commands-key` creates the command account; the fake server gets `megoo-run`
### 8. A server's commands run as its command account, and Test connection checks it
### 9. The classifier knows `megoo-ctl` and flags known secret paths
### 10. The gateway reaches the executor's door, notices a caller that went away, and ends stale calls at its start
### 11. Proposals: a plan is checked and recorded with its approvals in one transaction
### 12. `run_command`: the call waits for the decision, runs the steps in order and answers the outcome
### 13. `read_file` and `write_file`
### 14. `read_logs`, `list_processes`, and `get_server` says the command account
### 15. The group's approval policy: model, routes and event
### 16. The proposals API: list and read
### 17. Approving a proposal, with the code check and two approvers
### 18. Editing a step's command and rejecting a proposal
### 19. The per-server allowlist API
### 20. The approval sweeper
### 21. The task's "done when" end to end, and the security suites
### 22. Frontend: the Approvals dialog per group
### 23. Frontend: Commands run as, the eighth check and the two keys
### 24. Documentation and the full verification

## Final verification

From `backend/`:

```
megoocolab-runner services run test -- uv run pytest -q -n auto
megoocolab-runner services run image -- uv run pytest -m docker
megoocolab-runner services run stack -- uv run pytest -m stack
megoocolab-runner services run migrate -- sh -c 'uv run alembic upgrade head && uv run alembic downgrade -2 && uv run alembic upgrade head'
```

From the root: `make test-security`. From `frontend/`: `npx tsc --noEmit`, `npx eslint <changed files>`, `npm test`,
then `megoocolab-runner services run web -- npm run test:image`.
