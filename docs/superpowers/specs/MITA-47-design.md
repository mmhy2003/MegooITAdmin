# MITA-47 design: the approval engine, the five server tools and the command account

## Goal

An agent can propose work on servers through five gateway tools (`run_command`, `read_file`, `write_file`,
`read_logs`, `list_processes`). A person approves, edits or rejects each proposal through the API, the executor runs
only what the database's rule lets in, and the agent is told the outcome. A server can also get a command account
with full sudo, so an approved command can do more than `megoo` may.

The design matches mockup v1 ("Approval engine: a proposal's path, the rules, the five tools and three small screen
changes"). The inbox and the chat cards are not part of it: until they exist, people decide through the API only.

## Terms

| Term | Meaning | Words to avoid |
|---|---|---|
| **Proposal** | What an agent asks for in one tool call: one or several commands on one or several servers, shown to admins as one card. Its ID is the tool call's ID. | request, ticket |
| **Approval** | One row of `approvals`: one command (or one file write) on one server (MITA-45). | permission, ticket |
| **Step** | One command of a proposal, with one approval per server. | stage |
| **Outcome** | What the agent is told: `run`, `rejected` or `blocked`. | result, status |
| **Execution** | One row of `executions`: one command or file write done on one server by the executor (MITA-45). | run, job |
| **Kind** | What an approval and its execution hold: `command` (a shell command) or `file_write` (a path and its edits). | type |
| **Edit** (of a file) | One exact piece of a file's text and the text that replaces it. | patch, hunk |
| **Editing a command** | A person changing a step's command before approving. Always written with "a command". | amend |
| **Allowlist entry** | An exact command a person pre-approved for one server, without secrets (MITA-45). | whitelist |
| **Command account** | The account on a server that approved commands run as: `megoo`, or a second account with full sudo (`megoo-run`). | agent account, root account |
| **Commands key** | A second SSH key that only the executor holds, used only to sign in as a command account. | executor key |
| **Own-session approval** | An approval given by the person whose agent session made the proposal. | self-approval |
| **Code** | An authenticator code (TOTP) typed at an approval. | OTP, 2FA |
| **Withdrawn** | A proposal whose tool call ended before a decision, because the caller went away or the gateway restarted. | cancelled |

## Decisions

### Locked decisions

**1. Approved commands get wider rights through a command account that accepts only the commands key.**

`megoo-setup.sh` can create `megoo-run` with `NOPASSWD: ALL`. Its `authorized_keys` holds only the commands key, which
the executor makes, seals and never hands out. A server's "Commands run as" setting chooses `megoo` (the default) or
the command account. The agent writes `sudo` itself, so the admin sees it in the exact command.

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **A command account with the commands key** | good | mixed | mixed | — |
| A command account with the platform's key | good | good | poor | — |
| A root call in `megoo-ctl` | good | mixed | poor | — |
| No wider rights: `megoo-ctl` only | poor | good | good | — |

- **Weakest axis of the chosen option: correctness.** A second key to make, show and test, and the setup script and
  its check grow. Risk is mixed too: an account that is root exists on each server that turns it on, and removing it
  later is a manual step on every server ("hard to undo").
- **The platform's key** lost because the backend, the collector and the logs worker each hold that key, so a break-in
  to any of them would be root on every server.
- **A root call in `megoo-ctl`** lost for the same reason, and because anyone with `megoo` as a terminal account
  would be root too.
- **No wider rights** lost because the person asked for the rights: an agent could not edit a file under `/etc` or
  install a package.

**2. The tool call waits for the outcome.**

`run_command` and the four other tools stay open until the proposal is decided and its commands ran. If the caller
goes away or the gateway restarts during the wait, the proposal is withdrawn.

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **The tool call waits** | good | good | mixed | good |
| Answer at once, ask again (`get_outcome`) | mixed | mixed | good | mixed |
| Wait two minutes, then ask again | good | mixed | good | good |

- **Weakest axis of the chosen option: risk.** A gateway restart withdraws the waiting proposals, and every agent's
  MCP client needs a tool timeout of 20 minutes or more. That means "could break": nothing runs without its approval
  in any case, and `get_outcome` can be added later without changing these tools.
- **Ask again** lost because an agent must remember to ask, every ask is a model turn, and it needs a background loop
  in the gateway and a second tool.
- **Wait, then ask again** lost because both paths must be built, tested and taught to every agent.

**3. A `write_file` approval holds the agent's edits.**

The agent sends a path and a list of edits, or the whole content of a new file. The approval holds exactly that as
its own kind, `file_write`. The executor applies an edit only if its old text is found exactly once. Nothing is read
from the server before a person approved.

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **The agent's edits** | mixed | good | good | good |
| The whole new file, with a preview read | good | mixed | mixed | good |
| A generated shell command | poor | mixed | mixed | good |

- **Weakest axis of the chosen option: UX.** The card shows only the lines the agent quoted, without line numbers,
  and replacing a whole existing file means quoting it as one edit, within the 16384 characters an approval holds.
- **A preview read** lost because it reads a file that nobody approved, shows it to approvers, and its diff can go
  stale while the proposal waits.
- **A shell command** lost because the admin would read a here-document instead of a diff (PRD §8.3), and generated
  shell quoting is a risk of its own.

### Routine choices

The person's answers:

- This design covers all five tools and the rights, in one piece. No follow-up task is split off.
- A destructive approval needs what its server group's setting says: one approver with a code, two approvers, or two
  approvers each with a code. New and existing groups start at the last one. The code is asked at every approval.
- Own-session approvals are a switch per group, allowed by default, and each one is marked in its audit event.
- Mockup v1 was accepted without change, with the choices below that it showed as assumed.

My choices, shown in the mockup and accepted with it:

- A proposal's servers are all in one server group. A call that names two groups is refused
  (`servers_in_several_groups`), and the agent makes one call per group.
- A proposal is decided as a whole: approve all of it or reject all of it.
- Steps run in order, one server after the other, and everything stops at the first failure. What did not run is
  reported as not run.
- A proposal has 15 minutes to be decided. Once approved, each approval has 15 minutes to start, plus the timeouts of
  the steps before it.
- Only the commands of `run_command` can be edited. The edited command is a new approval that replaces the old one,
  is classed again by the rules alone (the API cannot reach the decision model), clears an approval already given and
  restarts the 15 minutes.
- A rejection needs a reason. The Owner, the group's Admins and the session's own person may reject.
- People who may approve are the Owner and the Admins of the servers' group (PRD §14.1).
- The allowlist takes only a command that the rules alone class as a server read, with no known secret path. The
  Owner or an Admin of the group adds and removes entries.
- `read_logs` needs the session's person to hold View logs in the group, and a log file must match the group's log
  file allowlist. `list_processes` needs View processes. The three other tools need the person to see the servers.
- A known secret path (`.env`, private keys, `/etc/shadow`) is flagged on the approval. The class does not change.
- Output is redacted for the secrets the command named, as the executor does today.
- The gateway reads a waiting proposal's approvals every second.
- The command account is named `megoo-run` by default.
- The group's setting sits in a new Approvals dialog next to Remote access; "Commands run as" sits in the Edit server
  dialog; the Platform access card shows both keys.

My choices, not in the mockup:

- The gateway calls the executor's door with `EXECUTOR_TOKEN`, which `make up` now writes. The API never reaches the
  door.
- The approval's hash keeps its form (server, command, secret names). The trigger compares the kind and the tool
  call as well.
- A person may read a proposal if they are the Owner, an Auditor, an Admin of its group, or the session's own person.
- An agent session may have at most 5 proposals waiting at once (`too_many_proposals`).
- Each tool has an output limit for what goes back to the agent: 32 KiB by default, 256 KiB at most.
- `list_processes` always builds the same command, and the gateway sorts and cuts the rows. One allowlist entry so
  covers every call of it on a server.
- Test connection asks the executor to try the command account, through the door the backend already reaches.
- A recovery code is not accepted at an approval, only an authenticator code.

## Verified facts

From the repository:

- `approvals`, `executions` and `command_allowlist` exist, with the rule in the trigger `executions_approval_check`,
  the hash `approval_request_hash(server_id, command, secret_names)`, and `approvals_state_check`, which lets any
  decision column and `expires_at` change only while a row is pending (`backend/app/approvals/models.py`,
  `backend/migrations/versions/0024_agent_tables.py`, `0025_approval_gate.py`). The newest migration is
  `0027_decision_model.py`.
- `approvals_destructive_check` accepts a second approver or `second_factor_at`; `approvals_second_approver_check`
  lets `approver_id` be set while a row is still pending and demands two different people.
- Grants: the API's role selects and inserts `approvals` and updates their decision columns and `expires_at`; the
  gateway's role selects and inserts `approvals`, writes `tool_calls` and selects `command_allowlist`; the executor's
  role selects `approvals` and `command_allowlist` and inserts `executions`
  (`backend/tests/security/test_db_privileges.py`).
- The executor writes no `executions` row today and its request has no basis (`backend/app/executor/service.py`,
  `schemas.py`). Its door is `POST /internal/executions` on its `exec` address, port 8100, shut while
  `EXECUTOR_TOKEN` is unset (`backend/app/executor/auth.py`). `make up` writes no such token (`Makefile`).
- The executor signs in as `server.connection_settings["username"]` with the platform's key, runs the command through
  `eval` in a shell fed on stdin, redacts the injected values and cuts the output (`service.py`, `script.py`,
  `output.py`). Its limits are 60 seconds by default, 3600 at most, and 1024 KiB (`backend/app/core/config.py`).
- `megoo`'s only sudo rule is `megoo-ctl`, and the setup check fails on any other sudo right
  (`backend/app/ssh/megoo-setup.sh`, `docs/server-setup.md`). MITA-42 left "how approved commands get their rights"
  open (`docs/superpowers/specs/MITA-42-design.md`).
- `platform_ssh_keys` holds at most one row. The vault door hands the key to the backend, the collector and the logs
  worker; the gateway may open only `model-key` (`ALLOWED` in `backend/app/executor/openings.py`).
- A server's other accounts live in `servers.connection_settings` (`terminal_accounts`,
  `backend/app/remote/terminal.py`). `open_connection` takes a `username` (`backend/app/inventory/connection.py`).
- Test connection runs seven checks from the backend (`_checks` in `backend/app/inventory/connection.py`).
- The gateway's `dispatch.py` is the only writer of `tool_calls`; it records the row and the event in one
  transaction and answers after the commit. `POST /mcp` is stateless with JSON answers (`backend/app/gateway/main.py`).
- The classifier reads through `sudo` and other wrappers, and has no rule for `megoo-ctl`
  (`backend/app/gateway/classifier/parse.py`, `rules.py`). Only the gateway is on `model_egress` (`docker-compose.yml`).
- MITA-606 left "the classification in a tool call's record and on the approval card" to this task
  (`docs/superpowers/specs/MITA-606-design.md`).
- There are four roles and nine group switches; `Access.manages(group)` is true for the Owner and the group's Admins
  (`backend/app/access/permissions.py`). No code marks a group as production; group rules are policy columns on
  `server_groups` set by the Owner (`backend/app/inventory/models.py`, `backend/app/remote/router.py`).
- The second factor is TOTP only. `check_second_factor` asks the vault door, refuses a used code and counts failures:
  five lock the account for 15 minutes (`backend/app/auth/service.py`). `remote/verification.py` already asks for a
  code again after sign-in and records `auth.mfa_used`.
- Log sources and the per-group log file allowlist are in `backend/app/logs/sources.py` and `allowlist.py`. Their
  command builder always follows; no builder for "the last N lines" covers the three kinds. Log lines are redacted
  nowhere.
- `processes.labels.label` turns a cgroup path into a unit or a container (`backend/app/processes/labels.py`).
- The SSH client has SFTP and `file_sha256`; the Files panel caps a text file at 1 MiB (`TEXT_MAX`) and normalises
  paths with `clean_path` (`backend/app/ssh/client.py`, `backend/app/remote/files.py`).
- The backend runs its periodic work as tasks of its lifespan, each with a setting the tests switch off
  (`backend/app/main.py`).
- The Approvals and Assistant pages are placeholders (`frontend/src/app/(app)/approvals/page.tsx`). The group policy
  dialog, the Edit server dialog, the connection result and the Platform access card are in
  `frontend/src/components/settings/session-policy-dialog.tsx` and `frontend/src/components/servers/`.

From the PRD (rev 6): §7.1 lists the tools; §8.1 to §8.5 give the flow, the request's content, the classes and the
rules; §14.1 says Admins approve and Operators cannot; §14.2 says approving a destructive action asks for the second
factor again; §14.3 lists the approval and execution events; §17.2 holds the open questions answered above.

From the MCP Python SDK's documentation (Context7, version 2.3.0, the version in `backend/uv.lock`): the built-in
client's HTTP read timeout is 300 seconds unless set; a client that abandons a call sends `notifications/cancelled`.
In stateless mode that notice arrives as another request, so the gateway cannot rely on it.

Not verified here: nothing was run, because the session is read-only. Whether the SDK's stateless transport passes
on the HTTP disconnect of a waiting call is for the plan to test first.

## Architecture

Three services change, plus the setup script and three screens.

| Unit | Purpose |
|---|---|
| `gateway/tools/commands.py`, `files.py`, `logs.py`, `processes.py` | Each tool's argument schema, who may call it, and how it builds its steps and shapes its answer. |
| `gateway/proposals.py` | One proposal from its record to its outcome: record, wait, run, finish. Called by `dispatch.py`, which stays the only writer of `tool_calls`. |
| `gateway/waiting.py` | Reads a proposal's approvals every second and says: approved, rejected (reason, by whom), expired, or the caller is gone. |
| `gateway/executor_door.py` | The HTTP client for the executor's door; turns its refusals into reasons. |
| `gateway/startup.py` | At start, ends the tool calls a stopped gateway left pending (`interrupted`). |
| `gateway/classifier/rules.py` (changed), `paths.py` (new) | Rules for `megoo-ctl`; the known secret paths. |
| `approvals/router.py`, `service.py`, `views.py`, `schemas.py`, `actions.py` | The proposals API: list, read, approve, edit a command, reject. |
| `approvals/second_factor.py` | The code check at an approval, on the pieces `remote/verification.py` uses. |
| `approvals/allowlist.py`, `allowlist_router.py` | The per-server allowlist. |
| `approvals/policy.py` | The group's approval policy, read and written. |
| `approvals/sweeper.py` | Marks undecided approvals past their time `expired`, every 30 seconds. |
| `executor/service.py` (changed) | Takes a basis, inserts the execution, signs in as the command account, stores the result. |
| `executor/files.py`, `file_read.sh`, `file_write.sh` (new) | The `file_write` kind: read, apply the edits, write. |
| `executor/vault_door.py` (changed) | One more call for the backend: try a server's command account. |
| `vault/platform_key.py` (changed) | Makes and opens the commands key beside the platform's key. |
| `ssh/megoo-setup.sh` (changed) | `--commands-key` and `--commands-user`. |

**A proposal's path** (the mockup's first panel):

1. The agent calls a tool. The gateway checks the arguments, then the servers: the session's person sees them, they
   are Linux, and they are in one group.
2. Each step gets its class. `run_command` steps go through the classifier (rules, then the decision model).
   Tool-built commands and file writes go through the rules alone. A forbidden step ends the call: `blocked`.
3. Every named secret is checked on every server (`check_secrets`). A refusal ends the call: `blocked`.
4. For each step and server, the gateway looks for a live allowlist entry with the exact command, when the step
   names no secret and the rules alone class it a server read. If every one has an entry, nothing waits.
5. Otherwise the gateway records, in one transaction: the tool call (`pending`), one approval per step and server
   without an entry, and the event `approval.requested`. After the commit it waits.
6. People decide through the API. The gateway sees the rows change.
7. When every approval is approved, the gateway sends the steps to the executor in order. The run is shielded: once
   the first execution started, a caller that goes away no longer stops it.
8. The executor inserts the execution, with its secret uses and `execution.started`, in one transaction. The
   database's trigger decides. Only then are values opened and the command sent.
9. The gateway records the tool call's end and its event, then answers.

**The executor's order.** Limits, the server, the secrets (nothing opened) → the `executions` row with the
`secret_usage` rows and `execution.started`, committed → values opened → sign-in as the command account → the command
or the file write → the result columns with `execution.finished`. A refused insert is recorded as
`execution.refused` with the trigger's reason and answers 409.

**A file write in the executor.** The approval's text is one JSON object (the path, `as_root`, and the edits or a
new file's content). The executor parses it strictly, then, as the command account and under `sudo -n` when
`as_root`: resolves the path, demands a regular text file of at most 1 MiB (or, for a new file, an existing folder
and no file), reads it, applies each edit where its old text stands exactly once, writes a temporary file beside the
target with the old owner and mode (0644 for a new file), checks that the target still has the hash it read, and
renames. The new content travels on stdin, never in a command line. The execution's output is the unified diff, with
both hashes in its header.

**The command account.** The executor makes the commands key at its start, as it makes the platform's key, seals it
in `platform_ssh_keys` and holds it in memory. No vault door call returns it. `megoo-setup.sh --commands-key '<line>'`
creates `megoo-run` (or `--commands-user`): no password, in `systemd-journal` and `adm`, never root or the login
account, `authorized_keys` with the commands key from the platform's address only, and
`/etc/sudoers.d/megoo-run-<user>` with `NOPASSWD: ALL`, checked by `visudo`. `--check` covers the account when it
exists. `megoo` and `megoo-ctl` do not change. When a server's `command_account` is set, every execution on it signs
in as that account with the commands key; otherwise as the login account with the platform's key.

**Screens** (mockup panels 5 to 7): a new Approvals dialog per group on Settings → Server groups, for the Owner;
"Commands run as" in the Edit server dialog; an eighth line in the connection result; the commands key and the longer
setup command on the Platform access card.

**Existing files touched:** `backend/app/gateway/dispatch.py`, `main.py`, `tools/__init__.py`, `tools/servers.py`
(`get_server` says the command account and whether it has sudo), `audit.py`; `backend/app/executor/service.py`,
`schemas.py`, `audit.py`, `main.py`, `__main__.py`, `vault_door.py`; `backend/app/inventory/connection.py`, its
schemas and server routes; `backend/app/ssh/cli.py`, `megoo-setup.sh`; `backend/app/vault/models.py`,
`platform_key.py`, `door.py`; `backend/app/approvals/models.py`; `backend/app/main.py`; `backend/app/core/config.py`;
`docker-compose.yml`, `docker-compose.build.yml`, `Makefile`, `.env.example`, `tools/stacks/*.env`,
`megoocolab.toml`, `tools/fake-server/`, `backend/tests/fake_server.py`; the four frontend components and
`frontend/src/lib/`; `docs/server-setup.md`, `README.md`, `AGENTS.md`.

## Data and interfaces

**Migration `0028`** (the plan may split it):

| Table | Change |
|---|---|
| `server_groups` | `destructive_approval` text, `one_with_code`, `two_approvers` or `two_approvers_with_codes` (the default); `own_session_approvals` boolean, default true |
| `approvals` | `kind` (`command` or `file_write`, default `command`); `classification` JSON (`rule`, `model_asked`, `model`, `steered`, `silent`, probabilities as whole percents); `flags` text array (`secret_path`). All three are content: they never change |
| `executions` | `kind`; `tool_call_id` → `tool_calls`, not null. Both never change |
| `secret_usage` | `execution_id` → `executions`, empty for older rows |
| `platform_ssh_keys` | `purpose` (`platform` or `commands`), one row per purpose instead of one row |

- `executions_approval_check` also demands: with an approval, the same kind and the same tool call; with an
  allowlist entry, the kind `command`.
- `executions.tool_call_id` is not null because no installation has an execution yet: no service could insert one.
- Grants: the executor's role selects `tool_calls` (`id`, `session_id`) and `agent_sessions` (`id`, `user_id`,
  `profile_name`, `model`), so its events name who asked without taking the gateway's word. The gateway's role
  selects `log_file_allowlist`. The declared sets in `test_db_privileges.py` follow.

**The tools.** A `server` is a name or an ID. Every tool also takes `timeout_seconds` (60 by default, the executor's
maximum at most).

| Tool | Arguments | What its approvals hold | Class |
|---|---|---|---|
| `run_command` | `servers` (1 to 20); `command` or `steps` (1 to 10 commands); `secrets` (names); `reason`, `expected_effect`, `undo` (required); `output_limit_kb` | Each step's exact command, once per server | The classifier's, per step |
| `read_file` | `server`, `path`, `as_root`, `max_kb` (64, at most 1024), `reason` | `head -c <bytes> -- <path>`, with `sudo -n` in front when `as_root` | `server_read` |
| `write_file` | `server`, `path`, `edits` (1 to 20 of `old`, `new`) or `content`, `as_root`, `reason`, `expected_effect`, `undo` | Kind `file_write`: the JSON text | `change` |
| `read_logs` | `server`, `source` (`journal` with an optional unit, `file` with a path, `container` with a name), `lines` (200, at most 1000), `reason` | `journalctl --no-pager -o short-iso -n <n> [-u <unit>]`, `tail -n <n> -- <path>`, or `sudo -n /usr/local/sbin/megoo-ctl docker logs <name> --tail <n>` | `server_read` |
| `list_processes` | `server`, `sort` (`cpu` or `memory`), `limit` (50, at most 200), `reason` | One fixed `ps` call that prints PID, parent, user, CPU, memory, elapsed time, cgroup and command line | `server_read` |

A path is absolute, normalised and quoted as one shell word. The tools' descriptions tell the agent to write `sudo`
only where `get_server` says the command account has it.

**The outcome**, as the tool's one JSON text:

- `run`: `{"outcome": "run", "steps": [{"step", "command", "edited_by", "results": [{"server", "exit_status",
  "timed_out", "output", "truncated", "duration_ms"} | {"server", "error"} | {"server", "not_run": true}]}],
  "failed_at": null | {"step", "server"}}`. `read_file` answers `content`, `read_logs` `lines`, `list_processes`
  `processes` (PID, user, CPU, memory, command line, unit or container) and `write_file` `diff`, each with
  `truncated`; when their one command failed, they answer its exit status and output instead.
- `rejected`, as a tool error: `{"outcome": "rejected", "reason": "<the person's reason>" | "expired", "by"}`.
- `blocked`, as a tool error: `{"outcome": "blocked", "reason", "rule" | "secret", "server"}`. Reasons: `forbidden`,
  the four secret reasons, `not_allowed` (a missing switch or a log file outside the group's allowlist).
- Other refusals keep `{"error": "<reason>"}`: `invalid_arguments`, `server_not_found`, `not_a_linux_server`,
  `servers_in_several_groups`, `too_many_proposals`, `executor_unavailable`, `record_failed`.

**Tool call states.** `pending` while it waits; `run` once the steps were sent, with `detail` saying where it
stopped; `rejected` (`rejected` or `expired`); `blocked`; `failed` (a refusal, `caller_gone`, `interrupted`).
`risk_class` is the strictest step's.

**The executor's door.** `POST /internal/executions` gains `kind`, `tool_call_id` and exactly one of `approval_id`
and `allowlist_id`. New refusals: `not_approved` (with the trigger's reason: `approval_pending`, `approval_expired`,
`approval_mismatch`, `allowlist_removed`, …), `approval_used`, `bad_file_write`. For a file write, the result's
`error` may be `file_not_found`, `file_exists`, `not_a_regular_file`, `too_large`, `not_text`, `edit_not_found`,
`edit_ambiguous`, `file_changed`, `permission_denied`.

**The API** (all under `/api`):

| Route | Who | Does |
|---|---|---|
| `GET /proposals` (`state`, `server_group_id`, `agent_session_id`, paging) | Who may read each | Lists proposals: tool, class, servers, steps, state (`waiting`, `approved`, `run`, `rejected`, `expired`, `withdrawn`), who approved |
| `GET /proposals/{id}` | The same | One proposal with its steps, approvals, the agent's reason, expected effect and undo, flags, classification, and each execution's result and output |
| `POST /proposals/{id}/approve` (`code`) | Owner, the group's Admins | One approval of the whole proposal |
| `POST /proposals/{id}/steps/{step}/command` (`command`) | The same | Edits a step's command |
| `POST /proposals/{id}/reject` (`reason`, 1 to 500 characters) | The same, and the session's person | Rejects the whole proposal |
| `GET`, `POST /servers/{id}/allowlist`; `DELETE /servers/{id}/allowlist/{entry}` | Owner, the group's Admins | Lists, adds and removes entries |
| `GET`, `PUT /server-groups/{id}/approval-policy` | Read: who sees the group. Write: Owner | The two settings |

- **Approve.** In one transaction, with the proposal's rows locked: the tool call is still `pending`; no row is past
  its time; the person is not the session's own while the group's switch is off. If the proposal has a destructive
  step and the rule asks for a code, the code is checked first. With one approver needed, every row becomes
  `approved`. With two needed, the first approval is written on every row, which stays pending with 15 new minutes;
  the second, by another person, makes every row `approved`. `second_factor_at` is set on destructive rows when a
  code was given.
- **Edit a command.** Only a `run_command` step that is still pending. The new command is classed by the rules alone;
  a forbidden one is refused. Each server's row of the step is replaced by a new row (`replaces_id`,
  `edited_by_id`); a first approval is cleared on every row; every row gets 15 new minutes.
- **Server create and change** take `command_account` (empty for `megoo`; else an account name that is not `root`
  and not the login account). `GET /ssh/public-key` also gives the commands key. `make ssh-commands-key` prints it.
- **Test connection** gains the check `command_account`: not run while commands run as `megoo`; passed when the
  executor signs in with the commands key and `sudo -n true` works.

**Settings.** `EXECUTOR_TOKEN` is written by `make up` (appended to an older `.env`) and given to the executor and
the gateway. `EXECUTOR_URL` (default `http://executor-door:8100`, a new alias of the executor on `exec`) is the
gateway's. `APPROVAL_SWEEPER` (default on) is the backend's; the tests switch it off.

**Audit.** Agent-side events keep the agent as the actor and the person in `on_behalf_of`; every event of a
proposal carries `tool_call_id`, `agent_session_id` and `server_group_id` in its context, and its risk class.

| Action | By | Detail |
|---|---|---|
| `approval.requested` | gateway | The steps (command or path and edits, servers, class, rule, flags), secret names, the agent's reason, expected effect and undo |
| `tool_call.run`, `.rejected`, `.blocked`, `.failed` | gateway | The outcome; for `run`, each execution's ID and exit status, and whether an allowlist entry was the basis |
| `approval.granted` | the person | `position` (only, first, second), `own_session`, whether a code was given |
| `approval.edited` | the person | The step and the command before and after, as a change |
| `approval.rejected` | the person | The reason |
| `approval.expired` | system | One per proposal |
| `auth.mfa_used`, `auth.mfa_failed` | the person | `purpose: approval` |
| `allowlist.added`, `allowlist.removed` | the person | The server and the command |
| `server_group.approval_policy_changed` | the Owner | Before and after |
| `execution.started`, `.finished`, `.refused` | executor | As today, plus the basis, the kind, the account, and `on_behalf_of` |
| `platform.ssh_key.created` | executor | The commands key's fingerprint and purpose |

## Error handling and edge cases

- **A changed command needs a new approval.** The executor sends what the gateway asks; the trigger compares the
  hash. A command that differs by one character, another server, or an added secret name is refused
  (`approval_mismatch`).
- **The caller goes away while waiting:** the tool call ends `failed` with `caller_gone`; approve and edit then
  answer 409 `withdrawn`; the sweeper expires the rows.
- **The gateway restarts while proposals wait:** at its start it ends them as `interrupted`. A proposal approved
  while the gateway was down never runs; its approvals die at their time.
- **The caller goes away while steps run:** the steps finish or stop at a failure and are recorded; nobody gets the
  answer.
- **Expiry while a plan runs:** a later step that starts after its time is refused by the trigger and reported as
  the failure.
- **One approver in a group whose rule needs two:** the proposal waits for a second person and expires. The Approvals
  dialog says so.
- **The same person approving twice** when two are needed: 409 `second_approver_needed`.
- **A wrong code:** counted like a wrong code at sign-in; five lock the account for 15 minutes. A code already used in
  its 30 seconds is refused, so two destructive approvals in a row need two codes.
- **A proposal with read and destructive steps:** the whole proposal follows the destructive rule; no step runs
  before all are approved.
- **An edit that makes a command forbidden** is refused with the rule's name, and recorded.
- **A server removed while a proposal waits:** its approval loses `server_id`; the proposal can no longer be
  approved (`server_removed`) and expires.
- **A role taken from the session's person while waiting:** the proposal stays; the approver decides. The next call
  sees fewer servers.
- **An allowlist entry removed between the gateway's look and the insert:** the execution is refused, and the step
  fails with `not_approved`.
- **The executor is down or its door is shut:** before a record, `executor_unavailable`; after an approval, the step
  fails with it and the plan stops.
- **An execution that fails after its insert** has used its approval (MITA-45). The agent proposes again.
- **The executor stops during an execution:** at its next start it closes its unfinished rows with the error
  `interrupted`.
- **Output with a NUL byte** is stored with the byte replaced, since the column is text.
- **File write:** a symbolic link is resolved and the real file replaced; a file changed between the read and the
  rename is refused (`file_changed`) and nothing is written; an edit whose old and new texts are equal, or whose old
  text is empty, is `invalid_arguments`.
- **A command account that refuses the key:** the step fails with `key_refused`; Test connection shows the eighth
  check failed.
- **`as_root` or `sudo` on a server whose commands run as `megoo`:** the command fails on the server and the agent
  reads why. `get_server` told it beforehand.
- **Logs** of the gateway and the executor hold IDs, the tool, the outcome and durations. Never a command's text, an
  edit, an output or a code.

## Testing

Tests first, as `AGENTS.md` asks. The fake server gets `megoo-run`, prepared by the setup script with the tests'
commands key.

- **The task's "done when"** (`tests/approvals/test_risk_class_rules.py`): a real MCP client calls the gateway, a
  person decides through the API, the executor runs on the fake server. A server read runs with one approver and,
  with an allowlist entry, with none. A change runs with one approver. A destructive proposal follows each of the
  three group values: no code or a wrong one is refused; one person twice is refused; the right people and codes
  run it. A forbidden command is blocked and never recorded as an approval. A command changed after approval is
  refused and needs a new approval.
- **Proposals in the gateway** (`tests/gateway/`): several servers and an ordered plan; the stop at the first failure
  with the rest not run; two groups refused; a secret not allowed blocked; the allowlist used only without secrets;
  a rejection's reason reaching the agent; expiry; the caller gone and the restart withdrawing; the cap of five; the
  record and the event in one transaction; each tool's built commands, pinned as server reads by the rules alone;
  the person's switches for `read_logs` and `list_processes`; the log file allowlist; secret path flags.
- **The API** (`tests/approvals/`): who may read, approve, edit and reject; own-session approvals with the switch on
  and off, and the mark in the event; editing a command (the replacement row, the cleared approval, the new time,
  the rules-alone class, a forbidden edit, a tool-built step refused); approve after withdrawal; the sweeper; the
  allowlist's rules; the policy route; every event.
- **The executor** (`tests/executor/`): the basis at the door, each refusal with its reason, the stored result, the
  link from `secret_usage`, the unfinished rows closed at start; the file write (each refusal, the owner and mode
  kept, a new file, `as_root`, a changed file, the diff); the sign-in as the command account with the commands key.
- **Security suites.** The approval-bypass suite also tries the kind and the tool call, and repeats every bypass as a
  request to the door. The gateway suite covers the new tools' answers, rows and events for canary values, and that
  the gateway's role still cannot insert an execution or decide an approval. The canary suite runs a proposal that
  names the agent secret. A new check: no vault door call returns the commands key, and only the executor's role
  selects its sealed blob. `test_db_privileges.py`, `test_audit_coverage.py` and the route pins follow.
- **The setup script** (`tests/` for server setup): with and without `--commands-key`; `--check`; the refusals; that
  `megoo` keeps its narrow rule.
- **Migrations, settings, Makefile, container, stack:** `0028` down and up; `make up` writes `EXECUTOR_TOKEN`; only
  the executor and the gateway hold it; the backend cannot reach `executor-door:8100`; the gateway reaches it.
- **Frontend** (vitest): the Approvals dialog, "Commands run as", the eighth check and the two keys. `tsc` and
  `eslint` on the changed files.

Focused suites run per step. The full backend suite, the image set, the stack set and `make test-security` run on
the plan's last step.

## Risks

- **A command account is root.** Whoever gets a proposal approved acts as root there, and a break-in to the executor
  is root on every server that has one. Events with `megoo-run` as the account, and the count of servers with one,
  show the exposure.
- **A wrong class.** A destructive command the rules miss, with the model silent, needs one approver. A review of
  approvals' classes would show it.
- **A command written to hide what it does**, or one steered by text an agent read on a server. The admin who reads
  the exact command stays the control.
- **A call held for many minutes.** If the SDK does not pass on a disconnect, a gone caller's proposal stays
  approvable and its commands would run unheard. The plan tests this first; `tool_call.run` events with no following
  message would show it.
- **The API's word on the second factor** (MITA-45): the database cannot tell a checked code from a written
  timestamp. The API's tests cover each path.
- **An edited command is classed by the rules alone**, so an unknown program is `change`, never `destructive`.
- **Secrets that a file or a log prints** reach the agent and its model provider unless the command named them.
- **Each waiting proposal reads the database every second**, and every step takes the audit chain's lock.
  `record_failed` answers would show contention.
- **Stored output grows**: up to 256 KiB per execution from these tools, with no retention decided (PRD §17.2).
- **`list_processes` shows CPU as an average since each process started**, which `ps` gives, not the load right now.
- **Older installations** must run the setup script again to get a command account, and their groups start at the
  strictest destructive rule.

## Deferred

- **Email and webhook notices for a new proposal** (PRD §8.6). Reopens with the inbox, or as its own task.
- **`approval.viewed`.** Reopens with the inbox, which decides what "viewed" means.
- **`get_outcome` and a background loop.** Reopens if waiting calls prove fragile with an ACP agent.
- **Redacting every vault value allowed on a server**, not only the named ones. Reopens with MITA-41's thread.
- **Decisions per step or per server, and proposals across groups.** Reopens if admins keep rejecting whole
  proposals for one step.
- **Running a step on several servers at once.** Reopens when plans on many servers are too slow.
- **CPU right now in `list_processes`.** Reopens if agents misread the average.
- **Files over 1 MiB, binary files, and file writes larger than an approval holds.** Reopens with a real need.
- **A limit on executions at once** (MITA-42). Reopens when several sessions run long plans together.
- **Output shown while a command runs.** Reopens with the redactor's stream form.
- **Tool rows of secret grants.** Still not read, as MITA-46 left it.
- **Retrying an approval whose execution failed before the command ran** (MITA-45).
- **Removing a command account with the setup script.** Reopens if the manual steps in `docs/server-setup.md` prove
  error-prone.
- **Windows servers.**

## Open threads

- **The PRD's wording** no longer matches: §8.4 says two admins approve a destructive action, where a group's
  setting now decides; §8.6 and §14.3 name "viewed"; §3.6 and §10 know no command account or commands key; the two
  questions of §17.2 answered here are still unticked. The PRD should be revised.
- **Labelling server output as untrusted data for the model** (PRD §17.1). It belongs to the worker's task.
- **Whether a group's commands may be sent to the decision model** stays open, as MITA-606 left it.

## Out of scope

The approvals inbox, the sidebar badge and the chat's cards; the worker and the agent loop; notifications; playbook
fields on an approval; the knowledge base, playbook, report and desktop tools; the Audit page's views and highlights;
editing risk rules; any change to `megoo-ctl`; master key rotation.
