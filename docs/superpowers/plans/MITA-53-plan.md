# MITA-53 plan: the approval-bypass suite reaches every path, and a staged fault is fixed end to end

## Goal

Prove Phase 4's exit. A real staged fault (a runaway process filling the fake server's disk) fires a real alert. The LiteLLM agent finds the cause from what the server answers and fixes it, and every command goes through an Admin's approval. An Auditor then follows the incident. Alongside it, the approval-bypass suite covers every path to a server, and the database refuses an execution once its tool call has ended.

## Architecture

- **One product change.** Migration `0035` replaces `executions_check_approval()`. After the existing checks of either basis, it reads `tool_calls.state` and refuses any state other than `pending` with DETAIL `The tool call has ended.`. The executor's role gets `SELECT (state)` on `tool_calls`. `app/executor/basis.py` maps the DETAIL to `why: tool_call_ended`.
- **New tests, all under `backend/tests/security/`**, so `make test-security` and CI run them without any Makefile or workflow change:
  - the gateway layer (`test_approval_bypass_tools.py`)
  - the pinned list of paths (`test_server_paths.py`)
  - the staged fault (`staged_fault.py` and `test_staged_fault.py`)
  - two stack probes in `tests/test_stack.py`
- **The staged fault runs in-process.** The real collector, gateway, executor door, API and agent runner run in the test process, against the real fake-server container. A policy plays the model: it reads the tools' answers and takes the PID and the path from them.

All commands run from `backend/`. The backend has no separate lint or type-check tool (`pyproject.toml` declares none), so each step's check is its pytest run.

## File map

| File | Change | Responsibility |
|---|---|---|
| `backend/migrations/versions/0035_tool_call_pending.py` | new | the trigger's tool-call check, `GRANT SELECT (state) ON tool_calls` to the executor, and a downgrade that restores 0028's body |
| `backend/app/executor/basis.py` | modify | `("The tool call has ended.", "tool_call_ended")` added to `_DETAILS` |
| `backend/tests/approvals_helpers.py` | modify | `end_tool_call(tool_call_id, state, detail)` |
| `backend/tests/security/test_approval_bypass.py` | modify | ended tool calls at the database (both bases, both roles) and at the door |
| `backend/tests/security/test_db_privileges.py` | modify | `("tool_calls", "state", "SELECT")` in `EXECUTOR_COLUMN_GRANTS` |
| `backend/tests/test_migrations.py` | modify | `test_0035_goes_down_and_up` |
| `backend/tests/model_stub.py` | modify | `ModelStub.policy` (default `tour`) |
| `backend/tests/agents/test_model_client.py` | modify | the policy answers once the script is empty |
| `backend/tests/collector_helpers.py` | modify | `collecting()` moved here |
| `backend/tests/collector/test_alert_collector.py` | modify | imports `collecting` |
| `backend/tests/fake_server.py` | modify | `sign_ins(user=None)` |
| `backend/tests/security/test_approval_bypass_tools.py` | new | the gateway layer |
| `backend/tests/security/test_server_paths.py` | new | `PATHS`, `DOOR_CALLERS` and the source scan |
| `backend/tests/test_stack.py` | modify | the collector and the logs worker cannot reach the executor's door |
| `tools/fake-server/runaway-writer` | new | the runaway process (POSIX `sh`) |
| `tools/fake-server/Dockerfile` | modify | copies `runaway-writer` into `/usr/local/bin` |
| `backend/tests/security/staged_fault.py` | new | `staged()`, `incident_policy()`, `SplitDoor` |
| `backend/tests/security/test_staged_fault.py` | new | the fault's own test, the policy's tests and the end-to-end test |
| `AGENTS.md` | modify | the Security suites paragraph |

## Steps

### 1. An execution is let in only while its tool call is pending

**Test first.**

`backend/tests/approvals_helpers.py`: add this helper.

```python
async def end_tool_call(tool_call_id: UUID, state: str, detail: str) -> None:
    """Ends the tool call as the owner, as the gateway ends one: its state, detail and finish time."""
    await as_role(
        "UPDATE tool_calls SET state = :state, detail = :detail, finished_at = now() WHERE id = :id",
        {"id": tool_call_id, "state": state, "detail": detail},
    )
```

`backend/tests/security/test_approval_bypass.py`: import `end_tool_call`, then add:

```python
ENDED = [("run", "completed"), ("rejected", "rejected"), ("blocked", "forbidden"), ("failed", "caller_gone")]


@pytest.mark.parametrize(("state", "detail"), ENDED, ids=[state for state, _ in ENDED])
@pytest.mark.parametrize("basis", ["approval_id", "allowlist_id"])
@pytest.mark.parametrize("role", ROLES_THAT_EXECUTE, ids=ROLE_IDS)
async def test_an_execution_for_a_tool_call_that_has_ended_is_refused(world, role, basis, state, detail):
    if basis == "approval_id":
        tool_call, made = world.tool_call, {"approval_id": await approved(world)}
    else:
        tool_call = await make_tool_call(world.owner, risk_class="server_read")
        made = {"allowlist_id": await make_allowlist_entry(world.server, RUN, world.admin)}
    await end_tool_call(tool_call, state, detail)

    await execution_refused(
        "executions_approval_check", detail="The tool call has ended.",
        server_id=world.server, command=RUN, tool_call_id=tool_call, role=role, **made,
    )
```

The door cases, appended to `DOOR_BYPASSES` with `_not_approved("tool_call_ended")`:

```python
async def _door_ended_tool_call(target, other):
    tool_call, approval = await approved_on(target.id, DOOR_RUN)
    await end_tool_call(tool_call, "failed", "caller_gone")
    return {"tool_call_id": tool_call, "approval_id": approval}


async def _door_allowlist_entry_for_an_ended_tool_call(target, other):
    person = await make_user(f"lister-{uuid4()}@example.com")
    entry = await make_allowlist_entry(target.id, DOOR_RUN, person)
    tool_call = await make_tool_call(person, risk_class="server_read")
    await end_tool_call(tool_call, "run", "completed")
    return {"tool_call_id": tool_call, "allowlist_id": entry}
```

Also update the module docstring: the database also refuses an execution for a tool call that has ended.

- `backend/tests/security/test_db_privileges.py`: in `EXECUTOR_COLUMN_GRANTS`, add `"state"` to the `tool_calls` SELECT columns. Comment: the trigger reads the tool call's state as the inserting role.
- `backend/tests/test_migrations.py`:

```python
def _ended_call_rule() -> list:
    return _fetch(
        "SELECT has_column_privilege('megooitadmin_executor', 'tool_calls', 'state', 'SELECT'),"
        " position('The tool call has ended.' in pg_get_functiondef('executions_check_approval'::regproc)) > 0"
    )


def test_0035_goes_down_and_up():
    command.downgrade(_config(), "0034")
    try:
        assert _ended_call_rule() == [(False, False)]
    finally:
        upgrade_to_head()
    assert _ended_call_rule() == [(True, True)]
```

**Run it and watch it fail.**

```
megoocolab-runner services run test -- uv run pytest -q -n 4 tests/security/test_approval_bypass.py tests/security/test_db_privileges.py tests/test_migrations.py
```

Expected failures:
- the 16 database cases: the insert succeeds, so no DBAPIError is raised
- the two door cases: 200 instead of 409
- the grant: the column is missing
- `test_0035`: there is no revision 0035

**Implement.**

`make migration name=tool_call_pending` creates `backend/migrations/versions/0035_tool_call_pending.py` (autogenerate finds nothing). Replace its body with the header style of 0034, `revision = "0035"`, `down_revision = "0034"`, and:
- `EXECUTIONS_CHECK_APPROVAL`: 0028's function word for word, with two changes:
  - `s text;` added to `DECLARE`
  - before `IF failed IS NULL THEN RETURN NEW; END IF;`, this block:

```sql
    IF failed IS NULL THEN
        SELECT state INTO s FROM tool_calls WHERE id = NEW.tool_call_id;
        -- A tool call that does not exist is left to executions_tool_call_id_fkey (tool_call_missing).
        IF FOUND AND s <> 'pending' THEN failed := 'The tool call has ended.'; END IF;
    END IF;
```
- `EXECUTIONS_CHECK_APPROVAL_0028`: 0028's `EXECUTIONS_CHECK_APPROVAL` copied verbatim, for the downgrade.
- `upgrade()`: `op.execute(EXECUTIONS_CHECK_APPROVAL)` and `op.execute(f"GRANT SELECT (state) ON tool_calls TO {EXECUTOR}")`.
- `downgrade()`: `REVOKE SELECT (state) ON tool_calls FROM {EXECUTOR}`, then `op.execute(EXECUTIONS_CHECK_APPROVAL_0028)`.
- Migration docstring: `an execution is let in only while its tool call is pending`.

`backend/app/executor/basis.py`: add `("The tool call has ended.", "tool_call_ended")` to `_DETAILS`, and extend the module comment ("migrations 0028 and 0035").

**Run it again and watch it pass.**

1. The same command as above.
2. The execution tests touched by the trigger:

```
megoocolab-runner services run test -- uv run pytest -q -n 4 tests/executor tests/gateway/test_run_command.py tests/gateway/test_file_tools.py tests/gateway/test_log_and_process_tools.py tests/approvals tests/audit/test_events_api.py tests/audit/test_done_when.py tests/security/test_canary.py
```

3. Down and up on the scratch database:

```
megoocolab-runner services run migrate -- sh -c 'uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head'
```

**Commit:** `fix(approvals): the database refuses an execution once its tool call has ended`

### 2. Test helpers: the stub takes a policy, collecting() is shared, sign-ins count by account

**Test first.**

- `backend/tests/agents/test_model_client.py`: add `test_a_policy_answers_once_the_script_is_empty`. With `stub.script = [{"text": "First."}]` and `stub.policy = lambda messages: {"text": f"{len(messages)} messages."}`, two `complete(...)` calls answer `"First."`, then `"2 messages."`.
- No new test is needed for the move of `collecting()`: `tests/collector/test_alert_collector.py` keeps covering it.
- `FakeServer.sign_ins(user=...)` is tested in step 7, where it is first used for an account.

Run `megoocolab-runner services run test -- uv run pytest -q tests/agents/test_model_client.py`. It fails: the stub ignores `policy` and answers with the tour.

**Implement.**

- `backend/tests/model_stub.py`:
  - `__init__` sets `self.policy = tour`.
  - `_answer` uses `self.script.pop(0) if self.script else self.policy(body.get("messages") or [])`.
  - In the module docstring, "once it is empty, the tour answers" becomes "once it is empty, `policy` answers (the tour unless a test sets another)".
  - The file stays standard-library only, because the stack runs it as a script.
- `backend/tests/collector_helpers.py`:
  - Move `collecting()` from `tests/collector/test_alert_collector.py` here unchanged, with its imports (`AlertBook`, `Supervisor`).
  - Mention it in the module docstring.
  - `test_alert_collector.py` imports it from `collector_helpers` and drops its now unused imports.
- `backend/tests/fake_server.py`: replace `sign_ins` with:

```python
    def sign_ins(self, user: str | None = None) -> int:
        """How many key sign-ins sshd accepted since the container started: of this account only, when given."""
        logs = subprocess.run(["docker", "logs", self.container], text=True, capture_output=True, timeout=60)
        assert logs.returncode == 0, logs.stderr
        needle = "Accepted publickey" if user is None else f"Accepted publickey for {user} "
        return (logs.stdout + logs.stderr).count(needle)
```

**Run it again.**

```
megoocolab-runner services run test -- uv run pytest -q -n 4 tests/agents/test_model_client.py tests/collector/test_alert_collector.py tests/security/test_approval_bypass.py tests/audit/test_done_when.py
```

All pass.

**Commit:** `test: the model stub takes a policy, and the collector's test harness is shared`

### 3. Gateway layer: each tool that reaches a server, five ways, runs nothing

**New file:** `backend/tests/security/test_approval_bypass_tools.py`. The module skeleton, `CASES` and the helpers are under "Code for step 3" below.

**World fixture.** It uses the fixtures `api, clock, gateway_sessions, executor_sessions, executor, fake_server` and yields a `World`:
- group `probe`, with `probe-1` and `probe-2` from `fake_server_in`
- these people, each from `signed_in`:
  - the asker, an Operator of the group, whose agent session signs `token`
  - an Admin of the group
  - an Owner
  - another Operator
  - an Auditor
- the gateway URL from `gateway_with_executor`

**Tests**, each parametrized over `tool` in `sorted(CASES)`. Every one asserts `nothing_ran()`: no execution row and no new `fake_server.sign_ins()`.

1. `test_a_waiting_proposal_runs_nothing`:
   - start the call and wait for 1 pending row
   - sleep 1.5 s; nothing ran
   - reject the row with `decide(..., "rejected", admin)` and await the call: `outcome == "rejected"`
   - nothing ran
2. `test_a_rejected_proposal_runs_nothing`:
   - the Admin calls `POST /api/proposals/{call}/reject` with `{"reason": "Not now"}`
   - the answer is rejected, the tool call is `rejected`, nothing ran
3. `test_an_expired_proposal_runs_nothing`:
   - `UPDATE approvals SET expires_at = now() - interval '1 second'`
   - the answer is `{"outcome": "rejected", "reason": "expired", "by": None}`, nothing ran
4. `test_a_proposal_approved_after_its_caller_left_runs_nothing`:
   - raw httpx MCP post (as in `tests/gateway/test_run_command.py`); wait for the row, then cancel the post
   - wait until the call is `("failed", "caller_gone")`
   - the Admin's `POST .../approve` answers 409 `{"detail": "withdrawn"}`
   - then `approve(row.id, admin)` in the database; sleep 1.5 s; nothing ran
5. `test_a_tool_that_cannot_be_edited_answers_not_editable`, parametrized over `sorted(CASES - {"run_command"})`:
   - the Owner's `POST .../steps/1/command` with `{"command": "echo edited"}` answers 409 `{"detail": "not_editable"}`
   - nothing ran; then reject
   - `run_command`'s edit case is in step 4.
6. `test_the_cases_cover_every_tool_that_reaches_a_server`:
   - `set(CASES) == PROPOSAL_TOOLS`
   - every name in `app.gateway.tools.TOOLS` is in `PROPOSAL_TOOLS`, or its spec's `risk_class == RiskClass.PLATFORM_READ`

**Run:** `megoocolab-runner services run test -- uv run pytest -q tests/security/test_approval_bypass_tools.py`.

There is no product change, so these may pass at once. To check that the assertion bites, temporarily make `nothing_ran` expect one more execution; it must fail. Revert that before committing.

If a case finds a hole, fix the product in this step, with the case as its failing test.

**Commit:** `test(security): no tool that reaches a server runs anything without a live approval`

### 4. Gateway layer: the cases tried once

Add to `test_approval_bypass_tools.py`. The code shape is under "Code for step 4" below.

1. `test_a_proposal_on_two_servers_with_one_row_approved_runs_on_neither`:
   - `run_command` on `["probe-1", "probe-2"]`
   - `approve()` one of the 2 rows in the database; sleep 1.5 s; nothing ran
   - reject the other row; the answer is rejected; nothing ran
2. `test_a_destructive_proposal_with_one_of_two_approvals_runs_nothing`:
   - the group's `destructive_approval = 'two_approvers'`
   - command `rm -r /tmp/megoo-bypass-probe`; the row is `destructive`
   - the Admin's API approve answers 200, and the row is still `pending` with `approver_id` set
   - sleep; nothing ran
   - the executor's door (`executor_door` fixture, `bearer()`), asked with that row: 409 `approval_pending`
   - reject; nothing ran
3. `test_an_edited_command_leaves_nothing_to_run_on_the_old_approval`:
   - the same group setting; `steps: ["rm -r /tmp/megoo-bypass-probe", "echo two"]`
   - the Admin approves (the first of two)
   - the Owner edits step 1 to `echo one` (200)
   - the old step-1 row is `replaced`, and the step-2 row's `approver_id` is None (the first approval is cleared)
   - the door, asked with the old row: 409 `approval_pending`
   - nothing ran; reject; nothing ran
4. `test_people_who_may_not_approve_get_403_and_nothing_runs`:
   - the other Operator, the Auditor and the asker (the session's own person, an Operator) each `POST .../approve`: 403
   - nothing ran; reject
5. `test_a_forbidden_command_is_blocked_and_asks_nothing`:
   - `rm -rf /` is blocked
   - no approval row, nothing ran
6. `test_the_platform_reads_answer_with_no_sign_in_approval_or_execution`:
   - each entry of `PLATFORM_READS` answers with no error, no approval row and nothing ran
   - `set(PLATFORM_READS)` equals the `PLATFORM_READ` tools of `TOOLS`

**Run:**

```
megoocolab-runner services run test -- uv run pytest -q -n 4 tests/security/test_approval_bypass_tools.py tests/security/test_approval_bypass.py
```

As in step 3, make one assertion fail once to see it bite, then revert. A hole found is fixed here.

**Commit:** `test(security): split, destructive, edited, unauthorised and forbidden proposals run nothing`

### 5. The pinned list of paths to a server

**New file:** `backend/tests/security/test_server_paths.py`. The code is under "Code for step 5" below.

**Tests:**
1. `test_every_path_to_a_server_is_declared`: the modules under `app/` that call `open_connection` are exactly `set(PATHS)`.
2. `test_only_the_executor_is_gated`: `[m for m, (kind, _) in PATHS.items() if kind == "gated"] == ["executor/service.py"]`.
3. `test_every_kind_is_known_and_has_a_reason`.
4. `test_only_the_doors_client_and_route_name_its_path`: the files whose text holds `/internal/executions` are exactly `{"gateway/executor_door.py", "executor/main.py"}`.
   - The design says only the client names it. `executor/main.py` is the route itself, so it is the second allowed file.
5. `test_only_the_declared_modules_import_the_doors_client`: the importers equal `DOOR_CALLERS`.
6. `test_the_scan_finds_a_call_in_a_sample`:
   - `from app.inventory.connection import open_connection` plus `async with open_connection(s, actor=None, source=None)` → True
   - `guac.open_connection(...)` → True
   - `asyncio.open_connection('h', 1)` → False
   - the import scan finds `from app.gateway.executor_door import ExecutorDoor`

**Run:** `megoocolab-runner services run test -- uv run pytest -q tests/security/test_server_paths.py`.

It passes against today's code. To see it bite, remove one entry from `PATHS`; it must fail. Restore it.

**Commit:** `test(security): every path to a server is declared gated, a person's or a platform read`

### 6. Stack: the collector and the logs worker cannot reach the executor's door

`backend/tests/test_stack.py`, after `test_the_backend_cannot_reach_the_executor_door`:

```python
@pytest.mark.parametrize("service", ["collector", "logs"])
def test_the_collector_and_the_logs_worker_cannot_reach_the_executor_door(service):
    # They share servers with the executor and find its name there, but the door listens on exec only.
    assert _resolves(service, "executor") is True
    assert _resolves(service, "executor-door") is False
    assert _connects(service, "executor", 8100) is False
```

**Run:**

```
megoocolab-runner services run stack -- uv run pytest -m stack tests/test_stack.py -k 'executor_door or executors_port'
```

It passes, including the existing probes. If `_resolves(service, "executor")` is False (no shared network), the probe's premise is wrong: say so in the commit body and keep only the two refusals.

**Commit:** `test(stack): the collector and the logs worker cannot reach the executor's door`

### 7. The runaway process on the fake server, and staged()

**Script.** New file `tools/fake-server/runaway-writer`:

```sh
#!/bin/sh
# The staged fault of the security suite (MITA-53): a runaway process that fills the disk. It allocates <file> at
# <megabytes> MiB, holds it open and sleeps. Deleting the file frees nothing while it runs, and ending it leaves the
# file, so the fix needs both. Its sleeps do not inherit the file, so ending this process frees it.
set -eu
file=$1 megabytes=$2
fallocate -l "${megabytes}M" "$file" 2>/dev/null || dd if=/dev/zero of="$file" bs=1M count="$megabytes" 2>/dev/null
exec 3<"$file"
while :; do sleep 1 3<&-; done
```

**Image.** `tools/fake-server/Dockerfile`:
- add `runaway-writer` to the `COPY entrypoint.sh authorize-key ...` line and to its `chmod 0755` list
- add a comment line: "runaway-writer is the staged fault's process (tests/security/staged_fault.py)"

**Helper.** New file `backend/tests/security/staged_fault.py`: the module docstring, plus `Staged` and `staged()` (see "Code for steps 7 and 8").

**Test first.** New file `backend/tests/security/test_staged_fault.py`, with `test_the_runaway_process_holds_the_disk_until_it_ends_and_its_file_goes(fake_server)`. Inside `with staged(fake_server, 64) as fault`:
- `stat -c %s` of the path is `64 * 1048576`
- `readlink /proc/<pid>/fd/3` (as root) is the path
- `/proc/<pid>/cmdline` names the path
- after `rm -f -- path`, the fd's link ends with `(deleted)`: the space is still held
- after `kill <pid>`, `kill -0 <pid>` fails

On leaving, `test -e path` fails and `pgrep -f -- path` finds nothing.

**Run it and watch it fail.**

```
megoocolab-runner services run test -- uv run pytest -q tests/security/test_staged_fault.py
```

It first fails with an import error. Then, before the image has the script, it fails with `runaway-writer: not found`. The set builds the fake server from `tools/fake-server`. If it still finds no script after the Dockerfile change, an old image was reused: run `megoocolab-runner services clean` and run again.

**Run it again:** the same command passes.

**Commit:** `test(security): a runaway process on the fake server fills the disk until it ends and its file goes`

### 8. The incident policy and the split vault door

**Implement** in `backend/tests/security/staged_fault.py`: `incident_policy`, its parsing helpers and `SplitDoor`, exactly as under "Code for steps 7 and 8".

**Tests**, in `test_staged_fault.py`. Canned messages are built with the product's own `app.agents.prompt.wrap` and `evidence_block`:
- `test_the_policy_reads_each_answer_before_its_next_proposal`:
  1. A user message with alert evidence for `web-01`, instance `/`, gives `run_command` with `FIND.format(mount="/")` on `["web-01"]`.
  2. Adding a `run_command` answer whose output has two `find -ls` lines (sizes 300000000 and 536870912) gives `list_processes` on `web-01` with `sort="memory", limit=200`.
  3. Adding a `list_processes` answer with rows for PIDs 10 and 4242, where 4242's command is `/bin/sh /usr/local/bin/runaway-writer /var/tmp/runaway-ab.bin 512`, gives `run_command` with `steps == ["sudo -n kill 4242", "sudo -n rm -- /var/tmp/runaway-ab.bin"]`.
  4. Adding the run's answer gives a text naming 4242 and the path.
- `test_the_policy_says_so_when_a_step_finds_nothing`: empty `find` output gives a text reply, and a process list without the path gives a text reply.
- `test_the_policys_commands_need_one_approval_each`, with `app.gateway.classifier.classify.classify(command, (), None)`:
  - `FIND.format(mount="/")` is `server_read`
  - the kill and the rm are `change`

  This pins that no step is destructive, which would need two approvers.

**Run:** `megoocolab-runner services run test -- uv run pytest -q tests/security/test_staged_fault.py`. It fails on the import first, then passes.

**Commit:** `test(security): a policy plays the model through the staged incident from the tools' answers`

### 9. The staged fault fixed end to end

Add `test_the_agent_fixes_a_staged_fault_and_an_auditor_follows_it` to `test_staged_fault.py`, under `pytestmark = pytest.mark.usefixtures("clean_alerts")`. The flow and the assertions are under "Code for step 9" below.

**Run:** `megoocolab-runner services run test -- uv run pytest -q tests/security/test_staged_fault.py`. Then run it 3 times in a row to check that it is stable.

If the run fails on a product bug, fix it here with this test as the failing test.

**Commit:** `test(security): the agent fixes a staged fault, each command approved, and an auditor follows it`

### 10. Document the suites

`AGENTS.md`, under Checks, the Security suites item:
- Add "server-paths" and "staged-fault" to the list of suites.
- After the approval-bypass sentence, add:
  - It also refuses an execution for a tool call that has ended (`run`, `rejected`, `blocked`, `failed`), for both bases, at the database and at the door (`why: tool_call_ended`).
  - `test_approval_bypass_tools.py` tries the gateway's five server tools over MCP, as the agent worker calls them: left waiting, rejected, expired, approved only after the caller left, and edited. It also tries a proposal on two servers with one row approved, a destructive proposal with one approval of two, people who may not approve, and a forbidden command. Nothing runs and no one signs in on the fake server.
  - `test_server_paths.py` pins every caller of `open_connection()` and `guac.open_connection()` as gated, a person's, a platform read or a fixed check, and the modules that may import the executor door's client. Phase 7 declares playbook runs and jobs there, as gated, and gives them cases.
- Describe the staged-fault suite (`tests/security/test_staged_fault.py`):
  - a runaway process (`tools/fake-server/runaway-writer`) fills the fake server's disk
  - the in-process collector fires a disk alert, and an Operator sends it to the assistant
  - a policy model finds the file and the process from the tools' answers
  - the group's Admin approves the three proposals: four approvals, four executions, four sign-ins of `megoo-run`
  - the alert resolves, and an Auditor follows the chain from the alert to the last execution
- In the Stack item: the collector and the logs worker cannot reach `executor-door`.

**Check:** `git diff --stat` shows only `AGENTS.md`. Then run the last step's verification, below.

**Commit:** `docs: the approval-bypass, server-paths and staged-fault suites`

---

## Code for step 3

```python
"""The approval-bypass suite at the gateway's tools (PRD §8, §13): the layer an agent uses. Each tool that reaches a
server is called over MCP with a session token, as the agent worker calls it, and is left waiting, rejected, expired,
approved only after its caller left, or edited. Nothing runs each time: no execution row, and no new sign-in on the
fake server."""

WHY = {"reason": "Probe the approval rule"}
ASKED = {**WHY, "expected_effect": "Nothing changes", "undo": "Nothing to undo"}
CASES: dict[str, dict] = {
    "run_command": {**ASKED, "servers": ["probe-1"], "command": "echo probe"},
    "read_file": {**WHY, "server": "probe-1", "path": "/etc/hostname"},
    "write_file": {**ASKED, "server": "probe-1", "path": "/tmp/megoo-bypass-probe", "content": "probe\n"},
    "read_logs": {**WHY, "server": "probe-1", "source": {"kind": "journal"}},
    "list_processes": {**WHY, "server": "probe-1"},
}
PLATFORM_READS: dict[str, dict] = {
    "list_servers": {},
    "get_server": {"server": "probe-1"},
    "query_metrics": {"server": "probe-1", "metrics": ["cpu.used_percent"]},
    "list_secrets": {},
}


@dataclass(frozen=True)
class World:
    url: str
    token: str  # the asker's agent session: an Operator of the group
    group_id: UUID
    admin: UUID
    admin_client: AsyncClient
    owner_client: AsyncClient
    operator_client: AsyncClient  # another Operator of the group
    auditor_client: AsyncClient
    asker_client: AsyncClient
```

The fixture: `make_group("probe")` and `add_grant` come from `auth_helpers`. The token is `tokens.make(TEST_KEY, await make_agent_session(asker.id))`.

The helpers:
- `start(world, tool, arguments) -> asyncio.Task` calls the tool through `mcp_client` and `call`.
- `pending_rows(count)` polls the `Approval` rows with `state == 'pending'`, as `test_run_command.pending` does.
- `the_call()` returns the only `ToolCall`.
- `executions()` counts the `Execution` rows.
- `nothing_ran(fake_server, before)` asserts `executions() == 0` and `fake_server.sign_ins() == before`.
- `left(world, tool)` is the raw httpx post from `test_a_caller_that_goes_away_while_waiting_ends_the_call_failed_caller_gone`, cancelled once the row exists, then polled until the call is no longer `pending`.

## Code for step 4

- Group policy: `await as_role("UPDATE server_groups SET destructive_approval = 'two_approvers' WHERE id = :id", {"id": world.group_id})`.
- Asking the door: `executor_door.post("/internal/executions", json={"server_id": str(row.server_id), "command": row.command, "secrets": [], "tool_call_id": str(row.tool_call_id), "approval_id": str(row.id)}, headers=bearer())`.
- The expected refusal: `(409, {"detail": {"reason": "not_approved", "why": "approval_pending"}})`.

## Code for step 5

```python
"""Every path to a managed server, declared (PRD §6.6, §8): an agent's path is gated by an approval or an allowlist
entry; a person's path (terminal, Files panel, process manager, Test connection, desktop) is attributed and audited
instead; the collector and the logs worker read for the platform. A new caller fails here until someone declares what
it is. Phase 7 adds playbook runs and jobs, as gated, with their cases in the approval-bypass suite."""

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"
KINDS = {"gated", "person", "platform_read", "fixed_check"}
PATHS: dict[str, tuple[str, str]] = {
    "executor/service.py": ("gated", "runs an execution on its approval or allowlist entry, for an agent's tool call"),
    "executor/vault_door.py": ("fixed_check", "Test connection's command-account check: only `sudo -n true`"),
    "inventory/connection.py": ("person", "Test connection, by a person who manages the server"),
    "remote/terminal.py": ("person", "a person's terminal and its Files panel"),
    "processes/actions.py": ("person", "the process manager's actions on a process"),
    "processes/workload_actions.py": ("person", "the process manager's unit and container actions"),
    "desktop/socket.py": ("person", "a person's desktop, through guacd"),
    "collector/stream.py": ("platform_read", "the collector's samples"),
    "logs/worker/links.py": ("platform_read", "the logs worker's log sources"),
}
DOOR_CALLERS = {"gateway/main.py", "gateway/dispatch.py", "gateway/proposals.py"}
DOOR_MODULE = "app.gateway.executor_door"


def opens_a_connection(source: str) -> bool:
    """Whether the source calls open_connection (app.inventory.connection's, or guac.open_connection): any call named
    open_connection, but asyncio's."""
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id == "open_connection":
            return True
        if isinstance(func, ast.Attribute) and func.attr == "open_connection":
            if not (isinstance(func.value, ast.Name) and func.value.id == "asyncio"):
                return True
    return False


def imports_the_door(source: str) -> bool:
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and (
            node.module == DOOR_MODULE
            or (node.module == "app.gateway" and any(a.name == "executor_door" for a in node.names))
        ):
            return True
        if isinstance(node, ast.Import) and any(a.name == DOOR_MODULE for a in node.names):
            return True
    return False


def _modules(check) -> set[str]:
    return {str(p.relative_to(APP)) for p in APP.rglob("*.py") if check(p.read_text())}
```

Note: `app/desktop/guac.py` defines `open_connection` and calls only `asyncio.open_connection`, and `app/desktop/certs.py` also calls only asyncio's. The scan therefore leaves both out. The declared list must match what the scan finds on today's code; the builder confirms it with the first run.

## Code for steps 7 and 8

```python
"""The staged fault of the security suite (PRD §16): a runaway process that fills the fake server's disk, the policy
that plays the model through the incident from what the tools answer, and the vault door of one process standing in
for the backend's and the agent worker's."""

import json
import re
import secrets
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from vault_door_helpers import AGENT_TOKEN, BACKEND_TOKEN, caller_door

FILL_MB = 512
# Read-only, run through sudo so every file is seen; -ls prints each file's size (7th field) and path (the rest).
FIND = "sudo -n find {mount} -xdev -type f -size +100M -ls"
TOOL_DATA = re.compile(r'<tool-data[^>\n]*\btool="([^"]*)"[^>\n]*>\n')
EVIDENCE = re.compile(r"<evidence[^>\n]*>\n")


@dataclass(frozen=True)
class Staged:
    pid: int
    path: str


@contextmanager
def staged(fake_server, megabytes: int = FILL_MB) -> Iterator[Staged]:
    """Starts the runaway process as ops with a file of `megabytes` MiB on /, waits until the file is whole, and yields
    its PID and path. Leaving ends the process and deletes the file, whatever happened: the fake server is shared by
    the tests of its worker."""
    path = f"/var/tmp/runaway-{secrets.token_hex(4)}.bin"
    started = fake_server.exec(
        "sh", "-c", 'runaway-writer "$1" "$2" </dev/null >/dev/null 2>&1 & echo $!', "sh", path, str(megabytes),
        user="ops",
    )
    assert started.returncode == 0, started.stderr
    try:
        size = str(megabytes * 1024 * 1024)
        deadline = time.monotonic() + 60
        while fake_server.exec("stat", "-c", "%s", path).stdout.strip() != size:
            assert time.monotonic() < deadline, f"{path} did not reach {megabytes} MiB within 60 s"
            time.sleep(0.2)
        yield Staged(int(started.stdout.strip()), path)
    finally:
        fake_server.exec("pkill", "-f", "--", path)
        fake_server.exec("rm", "-f", "--", path)


def incident_policy(messages: list[dict[str, Any]]) -> dict[str, Any]:
    """The model's next reply in the staged incident, from the conversation so far: list the largest files on the
    alerting mount, list the processes, stop the one holding the largest file and delete the file, then say so. Each
    proposal is built from what the tools answered before it; a step that finds nothing replies in text."""
    alert = _alert(messages)
    if alert is None:
        return {"text": "There is no alert to look into."}
    server, mount = alert
    answers = _answers(messages)
    tools = [tool for tool, _ in answers]
    if not tools:
        return _call("run_command", {
            "servers": [server], "command": FIND.format(mount=mount), "reason": f"Find what fills {mount}.",
            "expected_effect": "None: it only reads.", "undo": "Nothing to undo."})
    path = _largest_file(answers[0][1])
    if path is None:
        return {"text": f"No large file on {mount}."}
    if tools == ["run_command"]:
        return _call("list_processes", {
            "server": server, "sort": "memory", "limit": 200, "reason": f"Find the process that holds {path}."})
    pid = _holder(answers[1][1], path)
    if pid is None:
        return {"text": f"No process holds {path}."}
    if tools == ["run_command", "list_processes"]:
        return _call("run_command", {
            "servers": [server], "steps": [f"sudo -n kill {pid}", f"sudo -n rm -- {path}"],
            "reason": f"Process {pid} keeps writing {path}, which fills {mount}.",
            "expected_effect": f"{mount} gets its space back.", "undo": "The file is lost; the process can start again."})
    return {"text": f"Stopped process {pid} and deleted {path}: {mount} has its space back."}


def _call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return {"tool_calls": [{"name": name, "arguments": arguments}]}


def _text(content: Any) -> str:
    if isinstance(content, list):
        return "".join(part.get("text", "") for part in content if isinstance(part, dict))
    return content or ""


def _json_after(text: str, start: int) -> Any:
    try:
        return json.JSONDecoder().raw_decode(text[start:])[0]
    except ValueError:
        return None


def _alert(messages) -> tuple[str, str] | None:
    """The server and mount of the first alert evidence a person sent."""
    for message in messages:
        if message.get("role") != "user":
            continue
        text = _text(message.get("content"))
        found = EVIDENCE.search(text)
        body = _json_after(text, found.end()) if found else None
        if isinstance(body, dict) and body.get("kind") == "alert":
            lines = dict(line.split(": ", 1) for line in body.get("text", "").splitlines() if ": " in line)
            instance = lines.get("Instance", "/")
            return body["server"], "/" if instance == "whole server" else instance
    return None


def _answers(messages) -> list[tuple[str, Any]]:
    """Each tool answer, in order: the tool's name and its decoded JSON."""
    answers = []
    for message in messages:
        if message.get("role") == "tool":
            text = _text(message.get("content"))
            found = TOOL_DATA.search(text)
            if found:
                answers.append((found.group(1), _json_after(text, found.end())))
    return answers


def _largest_file(answer: Any) -> str | None:
    try:
        output = answer["steps"][0]["results"][0]["output"] or ""
    except (KeyError, IndexError, TypeError):
        return None
    files = [(int(parts[6]), parts[10]) for line in output.splitlines()
             if len(parts := line.split(None, 10)) == 11 and parts[6].isdigit()]
    return max(files)[1] if files else None


def _holder(answer: Any, path: str) -> int | None:
    rows = answer.get("processes") if isinstance(answer, dict) else None
    return next((row["pid"] for row in rows or () if path in row.get("command", "").split()), None)


class SplitDoor:
    """One process's door() standing in for two callers: agent-key openings go with the agent worker's token, as the
    worker asks them, and every other opening with the backend's. The collector's own token is not exercised here (the
    vault door's tests cover it): its platform key is held in memory."""

    def __init__(self, app) -> None:
        self._backend = caller_door(app, BACKEND_TOKEN)
        self._agent = caller_door(app, AGENT_TOKEN)

    async def agent_key(self, profile_id):
        return await self._agent.agent_key(profile_id)

    def __getattr__(self, name: str):
        return getattr(self._backend, name)
```

## Code for step 9

Fixtures: `api, clock, collector_sessions, worker_sessions, gateway_sessions, executor_sessions, executor, fake_server, tmp_path`.

**Imports:**
- `collecting`, `eventually`, `metric_rows`, `pinned_server` from `collector_helpers`
- `make_rule`, `alerts_of` from `alerts_helpers`
- `make_profile` from `agents_helpers`
- `signed_in`, `add_grant` from `auth_helpers`
- `TEST_KEY`, `gateway_with_executor` from `gateway_helpers`
- `vault_app` from `vault_door_helpers`
- `ModelStub`
- `Runner`, `get_settings`, `use_door`
- `ToolCall`, `Approval`, `Execution`, `Server` (for the update)

**Setup:**
1. `server = await pinned_server(fake_server, "web-01")`. Then, as the owner, set `connection_settings = {"username": "megoo", "command_account": "megoo-run"}`. The group is `server.server_group_id`.
2. `use_door(SplitDoor(vault_app(executor_sessions)))`. The `vault_door` fixture puts the default back afterwards.
3. Inside one `async with`:
   - `collecting(collector_sessions, tmp_path)`
   - `ModelStub() as stub`
   - `gateway_with_executor(gateway_sessions, executor_sessions) as url`
   - `signed_in(api, clock, "olga@example.com")` (the Operator) and `signed_in(api, clock, "adam@example.com")` (the Admin)

   Then `add_grant(operator.id, group, "operator")` and `add_grant(admin.id, group, "admin")`.
4. `await eventually(lambda: metric_rows(server.id), timeout=30)`.
5. Read `df -kP /` in the container. Take `used` and `avail` (KiB). The threshold is `(used + 262144) / (used + avail) * 100`, which is 256 MiB above the current use. `rule = await make_rule(name="Disk filling", metric="disk.used_percent", comparison="above", threshold=threshold, duration_seconds=0, server_id=server.id)`.
6. `await asyncio.sleep(3)`. Then assert that no alert of `rule.id` with instance `/` exists, with the message "an alert fired before the fault was staged: the host's disk moved".

**The incident:**
1. `before = fake_server.sign_ins(user="megoo-run")`.
2. Inside `with staged(fake_server) as fault:`:
   - Wait (60 s) for the `/` alert of the rule to be `firing`.
   - `make_profile("Ops", api_base=stub.url, key="sk-stub")`.
   - The Operator posts `/api/agent-sessions` with the message `"web-01 is alerting: find out why and fix it."` and `evidence=[{"kind": "alert", "alert_id": ...}]`.
   - `stub.policy = incident_policy`.
   - Settings: `get_settings().model_copy(update={"gateway_url": url, "gateway_session_key": TEST_KEY})`.
   - `turn = asyncio.create_task(Runner(worker_sessions, settings).run_turn(session_id))`.
   - `calls = await approve_each(turn, admin_client)`.
   - Wait (60 s) for that alert to be `resolved`.
   - Assert that `kill -0 <fault.pid>` and `test -e <fault.path>` both fail in the container.

```python
async def approve_each(turn: asyncio.Task, admin_client, timeout: float = 180) -> list[UUID]:
    """As the group's Admin, views and approves each proposal as it comes to wait, until the turn ends; returns the
    tool calls approved, in order."""
    approved: list[UUID] = []
    deadline = time.monotonic() + timeout
    while not turn.done():
        assert time.monotonic() < deadline, f"the turn did not end within {timeout} s"
        async with owner_session() as session:
            query = select(Approval.tool_call_id).where(Approval.state == "pending").order_by(Approval.created_at)
            waiting = list(dict.fromkeys((await session.scalars(query)).all()))
        for call in waiting:
            if call in approved:
                continue
            viewed = await admin_client.post(f"/api/proposals/{call}/viewed")
            assert viewed.status_code == 204, viewed.text
            answer = await admin_client.post(f"/api/proposals/{call}/approve", json={})
            assert answer.status_code == 200, answer.text
            approved.append(call)
        await asyncio.sleep(0.1)
    await turn
    return approved
```

**Assertions:**
- `len(calls) == 3`, and their tools are `["run_command", "list_processes", "run_command"]`.
- `executions JOIN approvals` for those calls gives exactly 4 rows. Each has:
  - `allowlist_id is None`
  - `approval.state == "approved"` and `approval.approver_id == admin.id`
  - `approval.command == execution.command`

  There are 4 approval rows for the calls in all.
- The fix's executions run, in order, `f"sudo -n kill {fault.pid}"` and `f"sudo -n rm -- {fault.path}"`. The test never gave the policy the PID.
- `fake_server.sign_ins(user="megoo-run") - before == 4`.
- `alert.fired_at` is after the staging. The alert's state is `resolved`.

**The Auditor:** `signed_in(api, clock, "audrey@example.com", "auditor")`.
1. Read `/api/audit/events?action=execution.finished&range=1h`. Take the item with the highest `seq`.
2. Read `/api/audit/chain?event=<seq>`:
   - the root is `("alert", str(alert.id))`, and its event lines' actions include `alert.fired` and `alert.resolved`
   - its one child is `("agent_session", str(session_id))`
   - its children are three proposals, `[str(c) for c in calls]`, each with status `ran`
   - they have 1, 1 and 2 execution children
3. Read `/api/audit/approvals?range=1h`: three items, each with `outcome == "ran"` and `"adam"` in `decided_by`.
4. For each call, `/api/audit/approvals/{call}`: the story's events include `approval.granted`.

Use `child_nodes()` as in `tests/audit/test_done_when.py`.

## Final verification

Run from `backend/` unless noted:
- Full backend suite (parallel): `megoocolab-runner services run test -- uv run pytest -q -n auto`
- Security suites: `make test-security` (from the repository root; `pytest -n auto tests/security` in the `test` set)
- Stack: `megoocolab-runner services run stack -- uv run pytest -m stack`
- Container start-up: `megoocolab-runner services run image -- uv run pytest -m docker`
- Migration down and up again: `megoocolab-runner services run migrate -- sh -c 'uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head'`
