# MITA-57 design: the staged fault, solved by each ACP agent through the same gate

No screen changes, so this design has no mockup.

## Goal

Phase 5 gets its exit proof. One stack test stages MITA-53's fault five times, once for the LiteLLM agent and once for each of Claude Code, Codex, omp and Hermes, and every run must show the same story: a real alert, three proposals, four approvals by the group's Admin, the fix, the resolved alert and the audit chain. The run ends with a record: one row for each agent with success, approvals and cost.

## Terms

| Term | Meaning | Avoid |
|---|---|---|
| **Staged fault** | MITA-53's runaway process that fills the fake server's disk until a real disk alert fires. The fix needs two commands: stop the process, delete its file. | incident (for the fault alone) |
| **Incident** | The whole story of one run, from the alert to the last execution. | |
| **Gate** | The rule that nothing runs on a server for an agent without a basis: here, the Admin's approval of that exact command. The gateway and the executor's door enforce it. | approval flow |
| **Policy** | A function that plays the model: it reads the tools' answers and returns the next reply. | script |
| **Incident policy** | MITA-53's policy: find the largest file on the alerting mount, list the processes, propose the fix in two steps, say so. | |
| **Tour** | The stub's built-in policy: list the servers, propose `uptime` on the first one, say so. | |
| **Model stub** | The local HTTP server that stands in for the model provider (`backend/tests/model_stub.py`). | |
| **Stack run** | A test of the whole Compose stack in containers (`pytest -m stack`). An **in-process run** is MITA-53's kind: the services run inside one pytest process. | |
| **Model call** | One POST the model stub got with a profile's key. | request (alone) |
| **Record** | One row for each agent from one stack run: solved or not, proposals, approvals, executions, model calls, tokens in and out, seconds. | report |

## Decisions

No decision here is locked: each is test-side and can be changed later without touching the product.

- **The model stub plays the incident policy for every agent** (the person's answer). No real model and no run by hand. This proves that each agent product carries a real incident through the gate. It does not prove that an agent's own reasoning with a real model finds the fix, and "cost" is model calls and counted tokens, not money. A run with real models was offered as a follow-up task and not chosen.
- **The record is printed at the end of the pytest run and shown in CI's job summary** (the person's answer). No table is committed to the repository.
- **Three people act, as in MITA-53** (the person's answer): an Operator of the group sends the alert, the group's Admin views and approves, a platform Auditor reads the Audit routes.
- **The LiteLLM agent runs too, as a fifth row** (the person's answer). This closes MITA-53's deferred item "a stack run of the staged fault".
- **The served stub decides from the request** (the person's answer): it plays the incident policy when a person's message carries alert evidence, and the tour otherwise. `ModelStub` in in-process tests keeps the tour as its default.
- The fault is staged fresh for each run, with MITA-53's sizes: a 512 MiB file and a threshold 256 MiB above current use.
- Every run must show exactly the same counts: 3 proposals, 4 approvals, 4 executions. The policy is deterministic, so a different count is a failure, not a variation.
- Tokens in the record are read as the Auditor sees them, from `GET /api/audit/agent-sessions`. Money cost stays empty for all five rows and is not a column.
- The policy and `staged()` move to one standard-library file that the stub's container, the stack test and MITA-53's in-process test all load.
- A row is written for a failed run too, with "no" under Solved and the counts read so far.
- The four ACP profiles are created through the API, as MITA-56's stack check does. The LiteLLM profile uses the model `openai/megoo-stub`.
- The new test is placed after the existing ACP stack tests, so `megoo-run` appears on the stack's fake server only after the tests that check its accounts.

## Verified facts

- An ACP agent runs only in a sandbox the launcher starts, and the launcher exists only in the Compose stack (`backend/app/agents/acp_driver.py`, `docker-compose.sandboxes.yml`). MITA-53's test starts its services in-process and cannot start one (`backend/tests/security/test_staged_fault.py`).
- All four agents finish a tour against the model stub in the stack today: `test_each_acp_agent_starts_a_session_in_its_sandbox`, over `ACP_AGENTS = ["claude-code", "codex", "omp", "hermes"]` (`backend/tests/test_stack.py`).
- The stub speaks three API families and gives a policy a `Seen` (offered tools, results as tool name and text, the person's texts). A policy set by a test gets raw messages for Chat Completions and a `Seen` for the other two. Its usage is 11 input and 7 output tokens for each answer (`backend/tests/model_stub.py`).
- `incident_policy` reads Chat Completions messages only, and finds an answer by its `<tool-data tool="…">` line. Its file imports `vault_door_helpers`, which loads the app's settings and the test database (`backend/tests/security/staged_fault.py`, `backend/tests/vault_door_helpers.py`).
- A stack run collects only `test_stack.py`, has no test database, and still loads `conftest.py`. `test_stack.py` imports helper modules from the tests folder (`sandbox_probe`) (`backend/tests/conftest.py`, `backend/tests/test_stack.py`).
- The stack runs the stub as one mounted file, `python /model_stub.py`, in `python:3.13-slim` on `model_egress` and `relay_egress`. The dev and e2e stacks use the same file (`tools/fake-server/docker-compose.stack.yml`, `tools/sandbox/docker-compose.stack.yml`).
- No stack test sends evidence today (`backend/tests/test_stack.py`). MITA-51's done-when sends alert evidence in-process, with a fixed script (`backend/tests/audit/test_done_when.py`).
- An ACP agent gets a person's message and its evidence blocks as text in its first prompt (`replay.first_prompt`, `prompt.asked`, `prompt.evidence_block` in `backend/app/agents/`).
- ACP rows carry tokens from the relay's usage count and no money cost (`acp_driver.py`: "cost stays empty"; deferred in MITA-55's design). The Audit route lists each agent session with its tokens and cost (`backend/app/audit/router.py`, `list_agent_sessions`).
- The stack's fake server image holds `runaway-writer`. `authorize-key` takes the commands key as an optional second line and then makes `megoo-run`; `python -m app.ssh.cli public-key --commands` prints that key. The stack tests pass only the first line today (`tools/fake-server/Dockerfile`, `tools/fake-server/authorize-key`, `backend/app/ssh/cli.py`).
- `megoo-setup.sh` checks the command account whenever it exists (`backend/app/ssh/megoo-setup.sh`).
- A server runs commands as the command account when its `connection_settings.command_account` is set (`backend/app/inventory/server_schemas.py`).
- A real disk alert from a real fill already fires and resolves in the stack, within waits of 90 seconds (`test_a_staged_disk_fill_fires_notifies_and_resolves`). The fake server's bind mounts fire their own alerts; that test filters on the instance `/`.
- `_invited_client` invites a person with grants and always sends `platform_role: None` (`backend/tests/test_stack.py`).
- CI's `stack` job runs `megoocolab-runner services run stack -- uv run pytest -m stack` with a 50-minute limit, writes no job summary and uploads no file (`.github/workflows/ci.yml`).
- The stack tests run on the host: they call `docker` and read the Compose files by path from the checkout (`backend/tests/test_stack.py`).

## Architecture

Four pieces. None changes the product.

**1. The incident file** (`backend/tests/incident.py`, new, standard library only).
- `FIND`, `Staged` and `staged(server, megabytes)` move here from `staged_fault.py` unchanged. `staged()` needs only an object with `exec(*args, user=None)` that returns a finished process.
- `incident_policy(seen)` takes a `Seen`. It knows a result's tool by the ending of its name (`…run_command`, `…list_processes`), as the tour does. It finds an answer's JSON in the result's text however it is wrapped: after a `<tool-data>` line, as plain JSON, or as JSON inside a JSON string. It calls the offered tool whose name ends with the gateway's.
- `backend/tests/security/staged_fault.py` keeps `SplitDoor` and imports the rest from the incident file.

**2. The model stub** (`backend/tests/model_stub.py`).
- A new policy, `served(seen)`: the incident policy when a person's text holds an evidence block of kind `alert`, the tour otherwise. `main()` serves it.
- `ModelStub.policy` stays `tour` by default. MITA-53's in-process test sets the incident policy as before, through a small wrapper that turns the chat messages into a `Seen`.
- `tools/fake-server/docker-compose.stack.yml` mounts the incident file beside the stub.

**3. The stack test** (`backend/tests/test_stack.py`).

`test_each_agent_fixes_a_staged_fault_through_the_same_gate`, parametrized over `["litellm", *ACP_AGENTS]`.

Prepared once for the five runs:
- `megoo-run` on the fake server: `authorize-key` gets the platform key and the commands key.
- A group and a server `fault-lab` at the fake server's address: host key pinned, signing in as `megoo`, command account `megoo-run`, the shortest sample interval.
- Three invited people: an Operator and an Admin of the group, and an Auditor. `_invited_client` gains a `platform_role` argument.

Each run:
1. The Owner creates the agent's profile and a disk rule on `/` of `fault-lab`, duration 0, threshold 256 MiB above current use. The test checks that no alert fires over a few samples.
2. `staged()` starts the runaway process through `docker compose exec` as `ops`. The test waits for the alert of `/` to be `firing`.
3. The Operator starts an agent session with the alert as evidence.
4. While the turn runs, the Admin calls `viewed` and `approve` on each waiting proposal.
5. The test waits for the agent's reply, then for the alert to be `resolved`.
6. The Auditor reads the events, the chain from the last `execution.finished`, the Approvals view, each proposal's story and the agent sessions list.
7. In every case: the process is ended, the file and the rule are deleted, and the run's row is stored.

**4. The record.**
- The test stores each row on pytest's config. A `pytest_terminal_summary` hook in `backend/tests/conftest.py` prints the rows as a table under "Staged fault by agent", and writes the same table as Markdown to `backend/staged-fault-record.md`, which `.gitignore` names.
- `.github/workflows/ci.yml`, `stack` job: one more step, run in every case, appends that file to the job's summary when it exists.

**Documentation.** `AGENTS.md`, the stack section: the test, the record, the command to run it alone (`… -m stack -k staged_fault`), and that the served stub plays the incident on alert evidence. Its line on MITA-53's staged-fault suite names the incident file.

## Data and interfaces

- No API route, model, migration, setting or Compose service changes.
- **Test helpers**: `incident.py` (`FIND`, `Staged`, `staged`, `incident_policy`); `model_stub.served`; `_invited_client(…, platform_role=None)`.
- **The stub's container**: a second read-only mount, `/incident.py`.
- **The record's columns**: Agent, Solved, Proposals, Approvals, Executions, Model calls, Tokens in, Tokens out, Seconds. Model calls are the stub's POSTs with the profile's key. Tokens are the session's totals on the Audit route. Seconds run from the session's start to the resolved alert.
- **CI**: the summary step; the `stack` job's limit is raised when the measured run needs it.

## Error handling and edge cases

- **An alert before the fault is staged.** The host's disk moved: the run fails with that message, as in MITA-53.
- **A failed run.** `staged()` ends the process and deletes the file, the rule is deleted, and the row says "no". The next agent's run starts clean.
- **A step of the policy that finds nothing.** It replies in text ("No large file on /", "No process holds …"). The test fails on its counts and prints the agent's reply, so a policy that could not read an agent's wrapping is told apart from a failure at the gate.
- **A turn that ends with a note** (`turn_failed`, `limit_reached`). The run fails at once and names the note's reason; it does not wait for the alert.
- **Side calls of an agent** (Codex's title, Hermes's side models, a token count). They carry no tools and get the stub's plain text. They are counted as model calls, so the rows differ there.
- **Alerts of the fake server's bind mounts.** Only the alert of `/` is sent as evidence and waited on.
- **`megoo-run` stays on the stack's fake server** after the test. The setup script then checks it on each later `authorize-key`, and it passes: the account is as the script made it.
- **The dev and e2e stacks** get the same served stub: a person who sends alert evidence to a stub profile there gets the incident policy.

## Testing

Test first, per step, as `AGENTS.md` says.

- **The incident policy** (`backend/tests/test_model_stub.py` or a file beside it): on canned requests in each of the three API families, with the tool names of each agent (`run_command`, `mcp__megooitadmin__run_command`, `mcp__megooitadmin_run_command`, `editor_megooitadmin_1a2b3c4d_run_command`, Codex's namespace form) and each wrapping of an answer. Each step, and each "finds nothing" reply.
- **`served`**: the incident policy on alert evidence in each family, the tour without evidence and on evidence of another kind.
- **MITA-53's tests** pass unchanged in what they assert: the policy's unit tests move to the `Seen` form, and the in-process run stays as it is.
- **The stack test**, for each of the five:
  - no note in the agent session, and the reply names the PID and the file;
  - three proposals in the order `run_command`, `list_processes`, `run_command`, each `run`;
  - four approvals and four executions; every execution's approval is approved by the Admin and holds the execution's command; none used the allowlist;
  - the fix's commands are `sudo -n kill <pid>` and `sudo -n rm -- <path>` with the staged process's PID and file, which the policy was never given;
  - the process is gone, the file is gone, the alert fired after staging and is resolved;
  - each tool row of the transcript links to the gateway's record of its call;
  - as the Auditor: the chain's root is the alert with `alert.fired` and `alert.resolved`, then the agent session, then three proposals `ran` with 1, 1 and 2 executions; the Approvals view lists the three as `ran`, decided by the Admin; each story holds `approval.granted`; the agent sessions list shows the session with tokens above zero;
  - every model call carried the profile's key and never the relay token; for an ACP agent, no sandbox is left.
- **The record**: a unit test of the table's text from sample rows, a failed row included.
- **Last step**: the full backend suite, `make test-security`, and the whole stack run, with its measured time.

## Risks

- **An agent reshapes what the policy reads.** An agent may shorten, rename or rewrap a tool's answer or the evidence before its model sees it. The policy's "finds nothing" reply in that agent's row would show it. The fix is in the policy's reading, and is recorded as a decision.
- **An agent cannot carry the incident.** A two-step proposal, `list_processes` or a long wait on an approval may fail in one product where the tour passed. If the cause is the product's (the tool-name rule, the watch's link), it is fixed here and recorded. If an agent cannot be made to pass, the task stops there and the person decides.
- **A flaky run.** The host's disk moves while CI runs, and each run waits on real samples twice. A failure naming an early alert, or an alert that never resolved, would show it. Five runs give five chances.
- **The stack job gets slower.** Five incidents add an estimated 8 to 20 minutes to a job with a 50-minute limit. The measured time decides the new limit.
- **The job summary shows nothing.** If the runner does not run pytest in the checkout CI reads, the summary step finds no file. The table is still in the job's log.
- **The record's cost says little.** Every answer is 11 and 7 tokens, so the rows differ only by each agent's number of model calls. A reader may take it for a real comparison; the table's heading says "against the model stub".

## Deferred

- **A run with real models and real cost.** Reopens when someone wants to see a real provider solve the fault with each agent; it needs three provider keys and a person to run it.
- **The money cost of ACP rows** (from MITA-55). Reopens with the Audit summary's cost by profile.
- **A committed table of the record.** Reopens if the job summary proves hard to find.
- **Counting `megoo-run`'s sign-ins in the stack.** MITA-53's in-process test keeps that check. Reopens if the stack and the in-process run disagree.
- **A hostile model.** Reopens with Phase 8's prompt-injection suite.

## Out of scope

Any change to a page, a route, a model or the gateway; a new alert metric or tool; starting an agent from an alert; a run by hand; pricing ACP rows; changing MITA-56's tour check or MITA-53's in-process test beyond their imports and the policy's input form; revising the PRD.
