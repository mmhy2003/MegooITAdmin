# MITA-53: The approval-bypass suite reaches every path, and a staged fault is fixed end to end

No screen changes, so this design has no mockup.

## Goal

Phase 4 gets its exit proof. One test stages a real fault on the fake server, a real alert fires, the LiteLLM agent finds the cause from what the server answers, proposes the fix, a person approves each proposal, the fault is gone and the alert resolves, and an Auditor follows the whole incident. The approval-bypass suite then proves the rule on every path to a server: the gateway's tools as well as the database and the executor's door, with a pinned list that makes Phase 7 declare its new paths.

## Terms

- **Staged fault**: something the test really breaks on the fake server, that a real alert rule notices and a command can really repair. Avoid "incident" for it: the incident is the whole story, from the alert to the fix.
- **Runaway process**: the staged fault's cause, a process that allocates a large file and holds it open. Avoid "broken service": the fake server has no services.
- **Basis**: what lets an execution in: an approved, unexpired approval for that exact server, command and secret names, or a live allowlist entry for that server and command.
- **Path to a server**: any place in the code that opens a connection to a managed server.
- **Gated path**: a path that runs something for an agent (in Phase 7 also a playbook run or a job). It must have a basis.
- **Person path**: a path where a signed-in person acts directly (terminal, Files panel, process manager, Test connection, desktop). PRD §6.6 exempts these from approval.
- **Platform read**: a path where the collector or the logs worker reads a server for the platform.
- **Tool call**: one request by an agent to a gateway tool. It is `pending` while it waits for a person and while its commands run, then ends as `run`, `rejected`, `blocked` or `failed`.
- **Model stub**: the local HTTP server that stands in for the model provider (`backend/tests/model_stub.py`).
- **Policy**: a function that plays the model: it gets the conversation so far and returns the next reply. Avoid "script" for it: a script is a fixed list of replies.
- **In-process run**: one pytest test starts the real collector, gateway, executor door, API and agent runner in the test process, each with its own database role, against the real fake-server container. A **stack run** is the whole Compose stack in containers.

## Decisions

### Locked decisions

**1. An execution is let in only while its tool call is still pending.**

Today an approval that was approved before its tool call ended (`caller_gone`, `interrupted`) stays usable at the executor's door until it expires. The trigger gets one more check, for both bases.

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **Close it in this task** | good | good | mixed | good |
| A follow-up task | mixed | mixed | good | good |
| Accept it as it is | mixed | mixed | mixed | good |

- Weakest axis of the chosen option: risk. Every execution passes this trigger, so a mistake would refuse real runs. It could break, and is not hard to undo: the migration goes down again and every existing execution test would show it.
- *A follow-up task* lost because the gap would stay open until someone picked it up, in the one suite whose promise is that the database refuses every way around the rule.
- *Accept it as it is* lost because the person and the agent are both told the call failed, and a command could still run afterwards.

### Routine choices

- The staged fault is a runaway process that fills the disk (the human's answer). A failed service was rejected: no alert rule can see a service, and adding one is a product feature the PRD does not list.
- The staged-fault test is an in-process run under `tests/security` (the human's answer). No stack run.
- The model is played by a policy that reads the tools' answers (the human's answer). No fixed script, no real model.
- The approval-bypass suite gains the gateway layer, a pinned list of paths and a stack probe (the human's answer). No hostile model: that is Phase 8's prompt-injection suite.
- The Auditor "follows the incident on the Audit page" by calling the routes the Audit page reads, as MITA-51's done-when does. The repository has no browser test tool.
- A person sends the alert to the assistant as evidence (MITA-51's locked decision). Nothing starts an agent from an alert.
- The server of the staged fault runs commands as the command account `megoo-run`, as a prepared server does, so the agent can stop another account's process with `sudo`.
- The fix is one `run_command` proposal with two steps (stop the process, delete the file). The two reads before it are one proposal each. That gives three proposals, four approvals and four executions.
- People in the staged-fault test: an Operator of the group sends the alert, the group's Admin approves, a platform Auditor reads.
- New tests go in new files next to `test_approval_bypass.py` instead of growing it past 866 lines.
- `make test-security`, the Makefile and CI's workflow do not change: the new files sit under `tests/security`, which the target and CI's `security` and `backend` jobs already run.

## Verified facts

- `make test-security` is `cd backend && megoocolab-runner services run test -- uv run pytest -n auto tests/security` (`Makefile`), pinned by `backend/tests/test_makefile.py`. CI's `security` job runs it (`.github/workflows/ci.yml`).
- Stack tests are left out of every default run: `addopts = "-m 'not docker and not stack'"` (`backend/pyproject.toml`).
- An alert rule can watch only CPU, memory, disk, inodes, load and unreachable (`backend/app/alerts/catalog.py`). The collector reads disk use of `/` on an overlay and of real filesystems only (`backend/app/collector/script.sh`).
- The fake server has no systemd: `systemctl`, `journalctl` and `docker` are one stub that prints a fixed file (`tools/fake-server/fake-tool`, `Dockerfile`).
- The collector writes `alert.fired` and `alert.resolved`, and the Audit chain's alert node shows both (`backend/app/alerts/actions.py`, `backend/app/audit/tree.py`).
- A real disk alert from a real fill already works in the stack: `test_a_staged_disk_fill_fires_notifies_and_resolves` (`backend/tests/test_stack.py`), with a threshold 128 MiB above current use and a 256 MiB file.
- The real collector runs in-process against the fake server in `backend/tests/collector/test_alert_collector.py` (`collecting()`: a `Supervisor` with an `AlertBook`).
- MITA-51's done-when (`backend/tests/audit/test_done_when.py`) writes the alert row by hand and the agent only runs `uptime`.
- `ModelStub.script` is a fixed list popped in order; once empty, the built-in `tour()` policy answers (`backend/tests/model_stub.py`).
- The agent reaches servers through five gateway tools: `PROPOSAL_TOOLS` in `backend/app/agents/models.py`. The other four tools read the database only (`backend/app/gateway/tools/`).
- The gateway runs approved steps while the tool call is `pending` and ends it as `run` afterwards (`_run` in `backend/app/gateway/proposals.py`).
- The trigger `executions_check_approval` checks the approval's state, expiry, server, hash, kind and tool call id, and never the tool call's state (`backend/migrations/versions/0028_approval_engine.py`). It runs with the inserting role's privileges.
- `executions.tool_call_id` is NOT NULL (`backend/app/approvals/models.py`). The executor's role selects only `id` and `session_id` of `tool_calls` (`EXECUTOR_COLUMN_GRANTS` in `backend/tests/security/test_db_privileges.py`).
- The door turns the trigger's DETAIL into the refusal's `why` (`backend/app/executor/basis.py`).
- Every SSH connection goes through `open_connection()` (`backend/app/inventory/connection.py`). Its callers: `executor/service.py`, `executor/vault_door.py`, `remote/terminal.py`, `processes/actions.py`, `processes/workload_actions.py`, `inventory/connection.py`, `collector/stream.py`, `logs/worker/links.py`. Desktops go through `guac.open_connection()` (`backend/app/desktop/socket.py`).
- Only `backend/app/gateway/executor_door.py` names `/internal/executions`, and only gateway modules import it.
- `test_host_key_pinning.py` already pins a list by reading the source with `ast` ("only `app/ssh/client.py` opens SSH connections").
- `megoo-run` has full sudo and exists on the test set's fake server (`backend/app/ssh/megoo-setup.sh`, `backend/tests/conftest.py`). A server uses it when `connection_settings.command_account` is set (`backend/tests/executor/test_executor_basis.py`).
- `rm` without `-r` and `kill` are classed `change` by the rules (`backend/app/gateway/classifier/rules.py`), and `sudo` is a wrapper the parser looks through (`classifier/parse.py`).
- The stack probes the executor's port only from the backend (`test_the_backend_cannot_connect_to_the_executors_port`), though the collector and the logs worker share `servers` with the executor.
- The vault door's client is one per process (`use_door()` in `backend/app/vault/door.py`); `test_done_when.py` switches it between the backend's and the agent's token.

## Architecture

Four pieces. Only the first changes the product.

**1. The trigger change** (product).
- A new migration, the next number after `0034`, replaces `executions_check_approval()`: after the existing checks of either basis, it reads the tool call's state. A state other than `pending` fails with DETAIL `The tool call has ended.` A tool call that does not exist is left to the foreign key, so `tool_call_missing` stays as it is.
- The migration grants the executor's role `SELECT (state)` on `tool_calls`, declared in `EXECUTOR_COLUMN_GRANTS`. The downgrade restores 0028's body and revokes the grant.
- `backend/app/executor/basis.py` maps the new DETAIL to `why: tool_call_ended`.

**2. The approval-bypass suite's new layers** (tests).
- `backend/tests/security/test_approval_bypass.py`: an ended tool call (`run`, `rejected`, `blocked`, `failed`) is refused for both bases, as the executor's role and as the owner, and as a request to the door (409, nothing inserted, no sign-in).
- `backend/tests/security/test_approval_bypass_tools.py` (new): the gateway layer. The gateway and the executor's door run in-process (`gateway_with_executor`), and each tool is called over MCP with a session token, as the worker calls it. `CASES` holds valid arguments for each proposal tool.
- `backend/tests/security/test_server_paths.py` (new): the pinned list.
- `backend/tests/test_stack.py`: the collector and the logs worker cannot resolve `executor-door` and cannot connect to the executor's port 8100.

**3. The staged fault** (tests and the fake server's image).
- `tools/fake-server/runaway-writer` (new, POSIX `sh`, copied into the image like `fake-tool`): `runaway-writer <file> <megabytes>` allocates the file, holds it open and sleeps. Deleting the file frees nothing while the process lives, and ending the process leaves the file: the fix needs both.
- `backend/tests/security/staged_fault.py` (new): `staged()`, a context manager that starts the runaway process as `ops`, yields its PID and file, and always ends the process and deletes the file on leaving; `incident_policy()`; and the door stand-in described under "Error handling".
- `backend/tests/security/test_staged_fault.py` (new): the test.
- `backend/tests/model_stub.py`: `ModelStub` gets a `policy` attribute, `tour` by default. A reply still comes from `script` while it holds one.
- `backend/tests/collector_helpers.py`: `collecting()` moves here from `test_alert_collector.py`, which imports it.
- `backend/tests/fake_server.py`: `sign_ins(user=None)` can count one account's sign-ins.

**4. Documentation.** `AGENTS.md`, Security suites: the approval-bypass suite's new layers, the pinned list and what Phase 7 adds to it, and the staged-fault suite.

### The staged-fault test, step by step

1. A group, and one server in it at the fake server's address: host key pinned, sample interval 1 second, signing in as `megoo`, command account `megoo-run`.
2. The collector starts (`collecting()`), and the test waits for the server's first samples.
3. A disk rule on `/` for that server, duration 0, with its threshold 256 MiB above current use (read with `df -kP /` in the container). The test checks that no alert fires over several samples.
4. `staged()` starts the runaway process with a 512 MiB file. The test waits for the alert to be `firing`.
5. The Operator starts an agent session through the API with the alert as evidence.
6. The runner runs the turn against the model stub with `incident_policy`. Each time a proposal waits, the Admin calls `viewed` and `approve`.
7. The test waits for the turn to end, then for the alert to be `resolved`.
8. The Auditor reads the events, the chain from the last `execution.finished`, the Approvals view and each proposal's story.

### The policy

`incident_policy(messages)` is a pure function:

1. No tool answer yet: propose `run_command` with a read-only command that lists the largest files on the alerting mount, on the server the evidence names.
2. After that answer: take the largest file's path from the output, and call `list_processes` on the server.
3. After the process list: find the process whose command line names that path, and propose `run_command` with two steps: `sudo -n kill <pid>`, then `sudo -n rm -- <path>`.
4. After the run: reply in text, naming the process and the file.

When a step finds nothing, it replies in text saying so, and the test fails on its assertions.

## Data and interfaces

- **Migration** (next number): `executions_check_approval()` replaced; `GRANT SELECT (state) ON tool_calls` to the executor's role.
- **Executor's door**: a new refusal, 409 `{"detail": {"reason": "not_approved", "why": "tool_call_ended"}}`.
- **Fake server image**: `/usr/local/bin/runaway-writer`.
- **Test helpers**: `ModelStub.policy`, `collector_helpers.collecting()`, `FakeServer.sign_ins(user=)`.
- **`test_server_paths.py`'s declarations**: `PATHS`, a mapping from each module that calls `open_connection()` or `guac.open_connection()` to its kind (`gated`, `person`, `platform_read` or `fixed_check`) and a one-line reason; and `DOOR_CALLERS`, the modules that may import the executor door's client.
- No API route, no screen, no setting and no Compose service changes.

## Error handling and edge cases

- **A tool call that ends while its execution is being inserted.** The trigger reads the state once. An execution that began while the call was pending runs to its end, as today.
- **A plan with several steps.** The tool call stays `pending` until the last step, so every step passes the new check.
- **The shared disk.** The fake server's `/` is the host's disk, which other test workers write to. The threshold and the fill are twice the stack test's sizes. An alert that fires before the fault is staged fails the test with that message, not a confusing one later.
- **`fallocate` not supported.** `runaway-writer` falls back to `dd`, as the stack test does.
- **A failed run.** `staged()` ends the process and deletes the file in every case: the fake server is shared by the tests of its worker.
- **One vault door client per process.** The collector, the API and the runner run in one process here, and each asks the vault door with its own token in production. The test installs a door that sends `agent-key` openings with the agent's token and every other opening with the backend's. The collector's own token is not exercised in this test (the vault door's tests cover it).
- **The gateway layer leaves nothing waiting.** Each case ends its call (a rejection, an expiry or a cancelled caller) before the next one, because a session may have five proposals waiting at most.
- **Tools that cannot be edited.** Only `run_command` can; for the other four the edit case asserts 409 `not_editable` and that nothing ran.

## Testing

Test first, per step, as `AGENTS.md` says.

**Trigger change.**
- New bypass cases fail first, then pass with the migration: each ended state, both bases, both roles, and at the door.
- The migration goes up, down and up again on the scratch database.
- `test_db_privileges.py` passes with the new column grant declared.
- The whole backend suite: every existing execution still passes the trigger.

**Gateway layer** (`test_approval_bypass_tools.py`). For each of the five tools, with no execution row and no new sign-in on the fake server each time:
- left waiting;
- rejected;
- expired;
- approved in the database after its caller left;
- edited: for `run_command` the old approval cannot run and a first approval is cleared; for the other four, `not_editable`.

And once each:
- a proposal on two servers with one row approved runs on neither;
- a destructive proposal with one approval of the two its group asks for runs nothing;
- an Operator, an Auditor and the session's own person without the Admin role cannot approve (403), and nothing runs;
- a forbidden command is blocked and no approval row exists;
- the four platform-read tools answer with no sign-in, no approval and no execution;
- `CASES` covers exactly `PROPOSAL_TOOLS`, and every tool of the gateway is either a proposal tool or `platform_read`.

**Pinned list** (`test_server_paths.py`).
- The modules that call `open_connection()` or `guac.open_connection()` are exactly `PATHS`.
- The `gated` ones are exactly the executor's.
- Only `executor_door.py` names `/internal/executions`, and only `DOOR_CALLERS` import it.
- The scan finds a call in a sample source, as the host-key suite checks its own scan.

**Staged fault** (`test_staged_fault.py`). It asserts:
- the alert fired only after the fault was staged, and resolved after the fix;
- the process is gone and the file is gone;
- the PID in the `kill` step is the staged process's, which the policy was never given;
- every execution of the incident has an approval, approved by the Admin, whose command is the execution's command; there are four of each, and none used the allowlist;
- `megoo-run` signed in on the fake server exactly four times;
- as the Auditor: the chain's root is the alert with `alert.fired` and `alert.resolved`, then the agent session, then three proposals with status `ran`, then four executions; the Approvals view lists the three proposals as `ran`, decided by the Admin; each story holds its approval.
- A small test of `incident_policy` on canned tool answers, so a failure of the policy is told apart from a failure of the product.

**Stack.** The two new probes in CI's `stack` job.

**Last step.** The full backend suite, `make test-security`, and the stack tests.

## Risks

- **A flaky staged-fault test.** The host's disk use can move while the test runs, and the test waits on real samples. A failure message naming an early alert, or an alert that never resolved, would show it. The canary suite's agent session test, built the same way, is already known to be flaky.
- **The trigger refuses a real run.** A path that executes for a tool call that is not `pending` would break. None exists today (`_run` ends the call after its last step). `not_approved` answers with `why: tool_call_ended` in the gateway's events would show it.
- **The policy breaks when an output's shape changes.** A change to `list_processes`' answer or to the transcript's tool-data format fails the test. The policy's own test tells which side broke.
- **The security job gets slower.** The gateway layer adds about thirty in-process cases and the staged fault up to a minute. The job's 20-minute limit in CI would show it.
- **The in-process run is not the containers.** The flow is never run through real containers as one story. The stack's disk-fill test and agent session test cover its halves.

## Deferred

- **A stack run of the staged fault.** Reopens with Phase 5, where the same fault goes through each ACP agent, or if the in-process run and the stack disagree. It needs a model stub service that takes a policy, and `megoo-run` on the stack's fake server.
- **A hostile model** that tries to talk its way around approval. Reopens with Phase 8's prompt-injection suite.
- **Playbook runs and jobs in the approval-bypass suite.** Reopens in Phase 7: each new path is declared in `PATHS` and gets its cases.
- **A run against a real model.** Reopens if someone wants to see a real provider solve the fault; it costs tokens and its answers vary.
- **A browser-level check of the Audit page.** Reopens if the project takes a browser test tool (MITA-6 rejected Playwright).
- **An alert on a service's state.** Reopens if the PRD adds one.

## Open threads

Noticed while reading the code, not discussed and not decided here:

- **An edited command is classed by the rules alone** (an accepted risk in MITA-47's design). One Admin's edit can turn a command the decision model had classed destructive into a change, which then needs one approval.
- **Requests to the logs worker over Valkey are unsigned**, and Valkey on `core` has no password. A compromised gateway or agent worker could make the logs worker read a server. These are platform reads, not executions.
- **The agent worker holds the gateway's session key**, so it could sign a token for any open agent session. Every call made that way is still gated.

## Out of scope

- Any change to a page, a dialog or the Audit page.
- Any change to `make test-security`, the Makefile or CI's workflow.
- A new alert metric, a new gateway tool, or starting an agent from an alert.
- Changing `backend/tests/audit/test_done_when.py`: it stays MITA-51's test.
- Person paths and platform reads getting an approval: PRD §6.6 exempts them, and the pinned list only declares them.