# MITA-57 plan: the staged fault, solved by each agent through the same gate

**Goal:** one stack test stages MITA-53's fault five times (LiteLLM, Claude Code, Codex, omp, Hermes). Every run must show the same story through the same gate, and the run ends with a record of one row per agent.

**Architecture:** The incident policy and `staged()` move to a standard-library file, `backend/tests/incident.py`. The policy reads a `Seen`, so it works in all three API families, whatever an agent calls its tools and however it wraps their answers. The served model stub (`model_stub.main`) plays that policy when a person's text carries alert evidence, and the tour otherwise. The stack's container mounts `incident.py` beside the stub. A parametrized stack test in `test_stack.py` runs the incident once per agent and stores a `FaultRow` on pytest's config. A `pytest_terminal_summary` hook in `conftest.py` prints the rows and writes them to `backend/staged-fault-record.md`, and a CI step appends that file to the `stack` job's summary.

## Conventions for every step

- Branch `megoo/MITA-57-p5-04-staged-fault-test-for-each-acp-age`. One commit per step. Subject `type(area): what changed`, a plain sentence (AGENTS.md "Commits"). The body says why. It ends with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Never commit `.megoocolab/`.
- Tests first: write the test, run it and watch it fail, implement, then run it again and watch it pass.
- Backend commands run from `backend/`. Focused runs go without `-n`: `megoocolab-runner services run test -- uv run pytest -q <files>`. Stack runs: `megoocolab-runner services run stack -- uv run pytest -m stack -k <expr>`. Never run two pytest commands at once.
- Lines are 120 columns at most; the code in the appendices may be reflowed to fit. The backend has no Ruff. Follow the surrounding style: plain-sentence docstrings, `(x == y) is True` around comparisons that hold a key, so pytest never prints it.
- Shared names (keep them exact):
  - `incident.py`: `FILL_MB`, `FIND`, `Staged`, `staged`, `alert_of`, `incident_policy`
  - `model_stub.served`
  - `staged_fault.chat_incident_policy`
  - `conftest.FaultRow`, `FAULT_RECORD`, `RECORD_FILE`, `RECORD_HEADING`, `fault_record`
  - `test_stack.FAULT_AGENTS`, `fault_lab`, `test_each_agent_fixes_a_staged_fault_through_the_same_gate`
  - `_invited_client(…, platform_role=None)`

## File map

| File | Change | Responsibility |
|---|---|---|
| `backend/tests/incident.py` | new | `FIND`, `FILL_MB`, `Staged`, `staged()` (moved), `alert_of(seen)`, `incident_policy(seen)`. Standard library only. |
| `backend/tests/security/staged_fault.py` | M | Keeps `SplitDoor`, adds `chat_incident_policy(messages)`, imports the rest from `incident` |
| `backend/tests/security/test_staged_fault.py` | M | Imports only; the policy's unit tests call it with `chat_seen(...)` |
| `backend/tests/test_incident.py` | new | The policy in each family, tool naming and wrapping; the "finds nothing" replies |
| `backend/tests/model_stub.py` | M | `served(seen)`; `_answer` hands `served` a `Seen`; `main()` serves `served`; docstring |
| `backend/tests/test_model_stub.py` | M | `served` over HTTP in each family; standard library only; the compose mount |
| `tools/fake-server/docker-compose.stack.yml` | M | `model-stub` mounts `./backend/tests/incident.py:/incident.py:ro`; comment |
| `backend/tests/conftest.py` | M | `FaultRow`, `FAULT_RECORD`, `RECORD_FILE`, `RECORD_HEADING`, `fault_record()`, `pytest_terminal_summary` |
| `backend/tests/test_fault_record.py` | new | The table's text, the hook's output and file |
| `.gitignore` | M | `backend/staged-fault-record.md` |
| `.github/workflows/ci.yml` | M | `stack` job: a summary step, always run; the timeout from the measured run (last step) |
| `backend/tests/test_workflows.py` | M | Pins the summary step; `LIMITS["stack"]` if the timeout rises above 60 |
| `backend/tests/test_stack.py` | M | `_invited_client` gains `platform_role`; the fault helpers, the `fault_lab` fixture and the parametrized test, after the ACP tests |
| `AGENTS.md` | M | The stack section: the test, the record, the command; the staged-fault suite names `tests/incident.py` |

## Steps

### 1. The incident policy reads a Seen in every family (incident.py)

Files: `backend/tests/incident.py` (new, Appendix A), `backend/tests/test_incident.py` (new, Appendix B), `backend/tests/security/staged_fault.py`, `backend/tests/security/test_staged_fault.py`.

- **Tests first:** write `tests/test_incident.py` as in Appendix B. Run `megoocolab-runner services run test -- uv run pytest -q tests/test_incident.py`. It fails with `ModuleNotFoundError: No module named 'incident'`.
- **Implement:**
  - Create `tests/incident.py` as in Appendix A. `FILL_MB`, `FIND`, `Staged` and `staged()` move unchanged from `staged_fault.py`.
  - In `staged_fault.py`, keep `SplitDoor`. Delete what moved, plus `TOOL_DATA`, `EVIDENCE`, `_call`, `_text`, `_json_after`, `_alert`, `_answers`, `_largest_file` and `_holder`, and the imports that fall unused. Add:
    ```python
    from incident import incident_policy
    from model_stub import chat_seen

    def chat_incident_policy(messages: list[dict[str, Any]]) -> dict[str, Any]:
        """incident_policy for a ModelStub set by a test, which hands such a policy a chat request's messages."""
        return incident_policy(chat_seen({"messages": messages}))
    ```
    The module docstring now says: the vault door of one process, and the incident policy in the form ModelStub hands a test's policy. The fault and the policy live in `tests/incident.py`.
  - In `test_staged_fault.py`:
    - Imports become `from incident import FIND, incident_policy, staged`, `from model_stub import ModelStub, chat_seen` and `from staged_fault import SplitDoor, chat_incident_policy`.
    - In the two policy unit tests, every `incident_policy(x)` becomes `incident_policy(chat_seen({"messages": x}))`. Add a one-line helper `def policy(messages): return incident_policy(chat_seen({"messages": messages}))` and use it.
    - In the in-process run, `stub.policy = incident_policy` becomes `stub.policy = chat_incident_policy`.
    - No assertion changes.
- **Run again:** `megoocolab-runner services run test -- uv run pytest -q tests/test_incident.py tests/security/test_staged_fault.py tests/test_model_stub.py`. All pass, the in-process staged-fault run included.
- **Commit:** `test(agents): the incident policy reads every API family and moves to a standard-library file`.

### 2. The served model stub plays the incident on alert evidence

Files: `backend/tests/model_stub.py`, `backend/tests/test_model_stub.py`, `tools/fake-server/docker-compose.stack.yml`.

- **Tests first:** add the tests of Appendix C to `tests/test_model_stub.py`. Run `megoocolab-runner services run test -- uv run pytest -q tests/test_model_stub.py`. It fails: `served` cannot be imported, and the compose file has no `/incident.py` mount.
- **Implement** (Appendix C):
  - Add `from incident import alert_of, incident_policy` after the standard-library imports.
  - Add `served(seen)`.
  - In `ModelStub._answer`, `elif self.policy is tour or family != CHAT:` becomes `elif self.policy in (tour, served) or family != CHAT:`.
  - `main()` builds the stub, sets `stub.policy = served` and starts it.
  - Update the module docstring: `python model_stub.py` serves `served` (the incident policy of `incident.py`, beside it, when a person's text carries alert evidence; the tour otherwise). It still uses only the standard library.
  - In `tools/fake-server/docker-compose.stack.yml`, add the volume `- ./backend/tests/incident.py:/incident.py:ro` after the model-stub line. Update its comment: the stub plays the incident on alert evidence, and tours the gateway's tools otherwise.
- **Run again:** `megoocolab-runner services run test -- uv run pytest -q tests/test_model_stub.py tests/test_incident.py tests/security/test_staged_fault.py tests/security/test_canary.py`. All pass.
- **Commit:** `test(agents): the stack's model stub plays the staged incident when a person sends alert evidence`.

### 3. The record of the staged fault: printed at the end of the run and written as Markdown

Files: `backend/tests/conftest.py`, `backend/tests/test_fault_record.py` (new), `.gitignore`.

- **Tests first:** write `tests/test_fault_record.py` as in Appendix D. Run `megoocolab-runner services run test -- uv run pytest -q tests/test_fault_record.py`. It fails: `ImportError: cannot import name 'FAULT_RECORD' from 'conftest'`.
- **Implement:**
  - Add Appendix D's conftest block to `conftest.py`, after `pytest_ignore_collect`. `dataclass` and `Path` are already imported.
  - Add the line `backend/staged-fault-record.md` to `.gitignore`.
- **Run again:** the same command passes. Also run `megoocolab-runner services run test -- uv run pytest -q tests/test_db.py`, a quick check that the conftest still loads.
- **Commit:** `test: the staged fault's record of each agent prints at the end of the run and goes to a Markdown file`.

### 4. CI shows the record in the stack job's summary

Files: `.github/workflows/ci.yml`, `backend/tests/test_workflows.py`.

- **Tests first:** add Appendix E's test to `tests/test_workflows.py`. Run `megoocolab-runner services run test -- uv run pytest -q tests/test_workflows.py`. It fails: no step of the stack job writes `GITHUB_STEP_SUMMARY`.
- **Implement:** append Appendix E's step to the `stack` job, after the pytest step.
- **Run again:** `tests/test_workflows.py` passes.
- **Commit:** `ci: the stack job shows the staged fault's record in its summary`.

### 5. The stack test: the LiteLLM agent fixes the staged fault through the gate

Files: `backend/tests/test_stack.py`.

- **Tests first:** add Appendix F to `test_stack.py`, with `FAULT_AGENTS = ["litellm"]` for now:
  - the imports;
  - `_invited_client`'s new `platform_role` argument;
  - the helpers, the `fault_lab` fixture and the test, placed right after `test_an_acp_turn_ends_at_the_relays_token_budget` and before `test_no_container_log_holds_a_canary…`.

  Before you add the people, check that `grep -n 'oscar@\|adele@\|audrey@' tests/test_stack.py` finds no earlier use. Run `megoocolab-runner services run stack -- uv run pytest -m stack -k staged_fault`.
- **Expected:** it passes if steps 1 and 2 are right: the test exercises the served stub end to end, so there is no product code to write. If it fails, the failure message names the cause:
  - an early alert;
  - a note;
  - a count, with the agent's reply;
  - a missing approval.

  Fix the test's plumbing, never an assertion. A product defect is fixed with its own test, and recorded as a decision.
- **Check:** the end of the output shows `Staged fault by agent, against the model stub` with one `litellm | yes | 3 | 4 | 4 | …` row, and `backend/staged-fault-record.md` exists and is not listed by `git status`.
- **Also run:** `megoocolab-runner services run stack -- uv run pytest -m stack -k 'each_acp_agent or acp_agent_completes or agent_session_lists or reads_the_reply'`. The tour tests still pass against the served stub.
- **Commit:** `test(agents): the LiteLLM agent fixes the staged fault in the stack through the Admin's approvals`.

### 6. Each of the four ACP agents fixes the staged fault through the same gate

Files: `backend/tests/test_stack.py`. If an agent needs it, also `backend/tests/incident.py` with `tests/test_incident.py`.

- Change `FAULT_AGENTS = ["litellm"]` to `FAULT_AGENTS = ["litellm", *ACP_AGENTS]`. Then run `megoocolab-runner services run stack -- uv run pytest -m stack -k staged_fault`. Note each row of the record and the run's time.
- For each agent that fails:
  - **The reply is "No large file on /.", "No process holds …" or "There is no alert to look into."** The agent reshaped what the policy reads. Read that agent's requests (`_stub_requests()`, the POSTs after `before`; print them by hand, never the key). Add the agent's real naming or wrapping as a new entry of `NAMINGS` or `WRAPPINGS` in `tests/test_incident.py`, and watch it fail. Then widen `_values` or `alert_of` in `incident.py` until it passes. Record the decision: what the agent did and how the policy now reads it.
  - **A note, or a failure at the gate** (wrong tool name, an unlinked tool row, `turn_failed`). The cause is in the product: the tool-name rule (`app/agents/acp_names.py`) or the watch (`acp_watch.py`). Write a failing unit test in `tests/agents/`, fix it, and record the decision.
  - **An agent that cannot be made to pass without weakening the test.** Stop, and report to the person with the row and the failure. Never loosen an assertion or skip the agent.
- **Run again** until all five rows say `yes` with 3, 4 and 4. Then run `megoocolab-runner services run test -- uv run pytest -q tests/test_incident.py tests/test_model_stub.py tests/security/test_staged_fault.py` and the files of any product fix.
- **Commit:** `test(agents): Claude Code, Codex, omp and Hermes fix the staged fault through the same gate`, plus one commit per product fix, each before this one.

### 7. Documentation, the stack job's time limit, and the full verification

Files: `AGENTS.md`, `.github/workflows/ci.yml`, maybe `backend/tests/test_workflows.py`.

- **Measure:** time the whole stack run with `time megoocolab-runner services run stack -- uv run pytest -m stack --durations=10`. Note the total and the five staged-fault runs. Find the CI stack job's recent time on develop:
  - `gh run list --workflow ci.yml --branch develop --limit 5 --json databaseId,conclusion`
  - for a successful run, `gh run view <id> --json jobs --jq '.jobs[] | select(.name=="stack") | [.startedAt,.completedAt]'`

  The new `timeout-minutes` is that CI time, plus twice the local minutes of the five runs, plus 5, rounded up to a multiple of 5, and never below 50. If it is above 60, set `LIMITS["stack"]` in `test_workflows.py` to it and update that comment. Update the job's comment to "it builds the four agent images, runs a session in each and the staged fault with five agents". Record the decision with the numbers.
- **AGENTS.md:**
  1. After the paragraph that ends "…keeps the release's images equal to them." (line ~107), add Appendix G's paragraph.
  2. In the staged-fault sentence (line ~135), "(`tests/security/staged_fault.py`, `test_staged_fault.py`)" becomes "(`tests/incident.py`, `tests/security/staged_fault.py`, `test_staged_fault.py`)".
  3. In the `model-stub` sentence (line ~79), after "stands in for an agent profile's model", add ", playing the staged incident when a person sends alert evidence and the tour otherwise".
- **Commit:** `docs: the staged fault through each agent, its record and how to run it`. Put the timeout change in the same commit if it changes, or as `ci: …` before it.
- **Run the final verification below.**

## Final verification

From `backend/`:
- `megoocolab-runner services run test -- uv run pytest -q -n auto` (the full backend suite, in parallel; AGENTS.md "Checks")
- `make test-security` (run directly, from the repository root)
- `megoocolab-runner services run stack -- uv run pytest -m stack`: all pass, and the end of the output shows five `yes` rows with 3 / 4 / 4. `backend/staged-fault-record.md` holds the same table.

---

## Appendix A: `backend/tests/incident.py`

```python
"""The staged fault (PRD §16), in the standard library only, so the stack's model stub loads it beside
model_stub.py: the runaway process that fills a fake server's disk, and the policy that plays the model through the
incident from what the tools answer. The policy reads a model stub's Seen (the tools offered, each result as its
tool's name and text, the person's texts), so it plays in any of the three API families, whatever an agent calls the
gateway's tools and however it wraps their answers."""

import json
import secrets
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

FILL_MB = 512
# Read-only, run through sudo so every file is seen; -ls prints each file's size (7th field) and path (the rest).
FIND = "sudo -n find {mount} -xdev -type f -size +100M -ls"
GATEWAY_TOOLS = ("run_command", "list_processes")
EVIDENCE_KEYS = {"kind", "server", "label", "text"}  # an evidence block's body (app.agents.prompt.evidence_block)


@dataclass(frozen=True)
class Staged:
    pid: int
    path: str


@contextmanager
def staged(fake_server, megabytes: int = FILL_MB) -> Iterator[Staged]:
    # moved unchanged from security/staged_fault.py, docstring included; `fake_server` is any object with
    # exec(*args, user=None) that returns a finished process (returncode, stdout, stderr).
    ...


def incident_policy(seen) -> dict[str, Any]:
    """The model's next reply in the staged incident, from what `seen` holds: list the largest files on the alerting
    mount, list the processes, stop the one holding the largest file and delete the file, then say so. Each proposal
    is built from what the tools answered before it; a step that finds nothing replies in text."""
    alert = alert_of(seen)
    if alert is None:
        return {"text": "There is no alert to look into."}
    server, mount = alert
    results = [(_tool(name), text) for name, text in seen.results]
    tools = [tool for tool, _ in results]
    if not tools:
        return _call(seen, "run_command", {
            "servers": [server], "command": FIND.format(mount=mount), "reason": f"Find what fills {mount}.",
            "expected_effect": "None: it only reads.", "undo": "Nothing to undo."})
    path = _largest_file(_answer(results[0][1], "steps"))
    if path is None:
        return {"text": f"No large file on {mount}."}
    if tools == ["run_command"]:
        return _call(seen, "list_processes", {
            "server": server, "sort": "memory", "limit": 200, "reason": f"Find the process that holds {path}."})
    pid = _holder(_answer(results[1][1], "processes"), path)
    if pid is None:
        return {"text": f"No process holds {path}."}
    if tools == ["run_command", "list_processes"]:
        return _call(seen, "run_command", {
            "servers": [server], "steps": [f"sudo -n kill {pid}", f"sudo -n rm -- {path}"],
            "reason": f"Process {pid} keeps writing {path}, which fills {mount}.",
            "expected_effect": f"{mount} gets its space back.",
            "undo": "The file is lost; the process can start again."})
    return {"text": f"Stopped process {pid} and deleted {path}: {mount} has its space back."}


def alert_of(seen) -> tuple[str, str] | None:
    """The server and mount of the first alert evidence in a person's text, however it is wrapped, or None."""
    for text in seen.user_texts:
        for value in _values(text):
            if isinstance(value, dict) and EVIDENCE_KEYS <= set(value) and value["kind"] == "alert":
                lines = dict(line.split(": ", 1) for line in str(value["text"]).splitlines() if ": " in line)
                instance = lines.get("Instance", "/")
                return str(value["server"]), "/" if instance == "whole server" else instance
    return None


def _tool(name: str) -> str:
    """The gateway tool a result's name stands for, by its ending, or the name."""
    return next((tool for tool in GATEWAY_TOOLS if name.endswith(tool)), name)


def _call(seen, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """A call of the offered tool whose name ends with the gateway's `name` (the name itself when none is)."""
    offered = next((tool for tool in seen.tools if tool.endswith(name)), name)
    return {"tool_calls": [{"name": offered, "arguments": arguments}]}


def _values(text: str) -> Iterator[Any]:
    """Every JSON object and array in `text`, each before those inside it, and those inside its strings."""
    decoder = json.JSONDecoder()
    start = 0
    while start < len(text):
        if text[start] not in "{[":
            start += 1
            continue
        try:
            data, end = decoder.raw_decode(text, start)
        except ValueError:
            start += 1
            continue
        yield from _within(data)
        start = end


def _within(data: Any) -> Iterator[Any]:
    if isinstance(data, str):
        yield from _values(data)
    elif isinstance(data, dict):
        yield data
        for value in data.values():
            yield from _within(value)
    elif isinstance(data, list):
        yield data
        for value in data:
            yield from _within(value)


def _answer(text: str, key: str) -> dict[str, Any] | None:
    """The first JSON object in a result's text that holds `key`, however deep it is wrapped."""
    return next((value for value in _values(text) if isinstance(value, dict) and key in value), None)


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
```

## Appendix B: `backend/tests/test_incident.py`

```python
"""The incident policy plays the model through the staged fault in each of the three API families, whatever an agent
calls the gateway's tools and however it wraps their answers: it reads each answer before its next proposal, and
replies in text when a step finds nothing."""

import json

import pytest
from incident import FIND, alert_of, incident_policy
from model_stub import SEEN

from app.agents.prompt import evidence_block, wrap

PATH = "/var/tmp/runaway-ab.bin"
LS = (
    "  131 292972 -rw-r--r--   1 ops ops 300000000 Dec 15 10:00 /var/log/big.log\n"
    f"  132 524288 -rw-r--r--   1 ops ops 536870912 Dec 15 10:01 {PATH}\n"
)
ROWS = [
    {"pid": 10, "user": "root", "cpu": 0.0, "memory": 1.0, "command": "/usr/sbin/sshd -D", "unit": None,
     "container": None},
    {"pid": 4242, "user": "ops", "cpu": 3.0, "memory": 0.2,
     "command": f"/bin/sh /usr/local/bin/runaway-writer {PATH} 512", "unit": None, "container": None},
]
ALERT = {"kind": "alert", "server": "fault-lab", "label": "Disk filling",
         "text": "Metric: disk.used_percent\nInstance: /", "nonce": "e1"}
ASKED = "fault-lab is alerting: find out why and fix it.\n\n" + evidence_block(ALERT)
TOOLS = ("list_servers", "run_command", "list_processes")
NAMESPACE = "mcp__megooitadmin"
# How an agent offers the gateway's tools to its model: (family, prefix of each name); None is Codex's namespace.
NAMINGS = {
    "chat-bare": ("chat", ""),
    "anthropic-mcp": ("anthropic", "mcp__megooitadmin__"),
    "responses-namespace": ("responses", None),
    "chat-mcp": ("chat", "mcp__megooitadmin_"),
    "chat-editor": ("chat", "editor_megooitadmin_1a2b3c4d_"),
}
# How an agent hands its model a tool's answer.
WRAPPINGS = {
    "tool-data": lambda tool, answer: wrap(tool, "n1", answer),
    "plain": lambda tool, answer: json.dumps(answer),
    "in-a-string": lambda tool, answer: json.dumps({"content": [{"type": "text", "text": json.dumps(answer)}]}),
}


def found(output: str) -> dict:
    return {"outcome": "run", "failed_at": None, "steps": [
        {"step": 1, "command": FIND.format(mount="/"), "edited_by": None, "results": [
            {"server": "fault-lab", "exit_status": 0, "timed_out": False, "output": output, "truncated": False,
             "duration_ms": 40}]}]}


def listed(rows: list[dict]) -> dict:
    return {"outcome": "run", "server": "fault-lab", "processes": rows, "truncated": False}


def named(prefix: str | None, tool: str) -> str:
    return f"{NAMESPACE}.{tool}" if prefix is None else prefix + tool


def body(family: str, prefix: str | None, turns: list[tuple[str, str]], asked: str = ASKED) -> dict:
    """A request of `family` after the person's message and each (called tool's offered name, answer's text)."""
    if family == "chat":
        messages = [{"role": "system", "content": "rules"}, {"role": "user", "content": asked}]
        for i, (name, text) in enumerate(turns):
            messages += [
                {"role": "assistant", "content": None, "tool_calls": [
                    {"id": f"c{i}", "type": "function", "function": {"name": name, "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": f"c{i}", "content": text}]
        return {"tools": [{"type": "function", "function": {"name": prefix + t}} for t in TOOLS], "messages": messages}
    if family == "anthropic":
        messages = [{"role": "user", "content": [{"type": "text", "text": asked}]}]
        for i, (name, text) in enumerate(turns):
            messages += [
                {"role": "assistant", "content": [{"type": "tool_use", "id": f"t{i}", "name": name, "input": {}}]},
                {"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": f"t{i}", "content": [{"type": "text", "text": text}]}]}]
        return {"tools": [{"name": prefix + t, "input_schema": {"type": "object"}} for t in TOOLS],
                "messages": messages}
    items = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": asked}]}]
    for i, (name, text) in enumerate(turns):
        namespace, _, bare = name.rpartition(".")
        items += [{"type": "function_call", "call_id": f"c{i}", "namespace": namespace, "name": bare, "arguments": "{}"},
                  {"type": "function_call_output", "call_id": f"c{i}", "output": text}]
    tools = [{"type": "namespace", "name": NAMESPACE, "tools": [{"type": "function", "name": t} for t in TOOLS]}]
    return {"tools": tools, "input": items}


def policy(family, prefix, turns, asked=ASKED):
    return incident_policy(SEEN[family](body(family, prefix, turns, asked)))


@pytest.mark.parametrize("wrapping", WRAPPINGS)
@pytest.mark.parametrize(("family", "prefix"), NAMINGS.values(), ids=NAMINGS)
def test_the_policy_reads_each_answer_before_its_next_proposal(family, prefix, wrapping):
    wrapped = WRAPPINGS[wrapping]
    [call] = policy(family, prefix, [])["tool_calls"]
    assert call["name"] == named(prefix, "run_command")
    assert (call["arguments"]["servers"], call["arguments"]["command"]) == (["fault-lab"], FIND.format(mount="/"))

    turns = [(named(prefix, "run_command"), wrapped("run_command", found(LS)))]
    [call] = policy(family, prefix, turns)["tool_calls"]
    assert call["name"] == named(prefix, "list_processes")
    assert {k: call["arguments"][k] for k in ("server", "sort", "limit")} == {
        "server": "fault-lab", "sort": "memory", "limit": 200}

    turns.append((named(prefix, "list_processes"), wrapped("list_processes", listed(ROWS))))
    [call] = policy(family, prefix, turns)["tool_calls"]
    assert call["name"] == named(prefix, "run_command")
    assert call["arguments"]["steps"] == ["sudo -n kill 4242", f"sudo -n rm -- {PATH}"]

    turns.append((named(prefix, "run_command"), wrapped("run_command", found(""))))
    last = policy(family, prefix, turns)
    assert "tool_calls" not in last
    assert "4242" in last["text"] and PATH in last["text"]


@pytest.mark.parametrize(("family", "prefix"), NAMINGS.values(), ids=NAMINGS)
def test_the_policy_says_so_when_a_step_finds_nothing(family, prefix):
    nothing = policy(family, prefix, [(named(prefix, "run_command"), json.dumps(found("")))])
    assert nothing == {"text": "No large file on /."}
    turns = [(named(prefix, "run_command"), json.dumps(found(LS))),
             (named(prefix, "list_processes"), json.dumps(listed(ROWS[:1])))]
    nobody = policy(family, prefix, turns)
    assert set(nobody) == {"text"} and PATH in nobody["text"]
    assert policy(family, prefix, [], asked="Why is it slow?") == {"text": "There is no alert to look into."}


def test_an_alert_of_the_whole_server_is_looked_into_on_slash_and_other_evidence_is_no_alert():
    whole = evidence_block({**ALERT, "text": "Metric: cpu.percent\nInstance: whole server"})
    assert alert_of(SEEN["chat"]({"messages": [{"role": "user", "content": whole}]})) == ("fault-lab", "/")
    terminal = evidence_block({**ALERT, "kind": "terminal"})
    assert alert_of(SEEN["chat"]({"messages": [{"role": "user", "content": terminal}]})) is None
```

## Appendix C: `served`, and its tests

`backend/tests/model_stub.py`:

```python
from incident import alert_of, incident_policy   # after the standard-library imports

def served(seen):
    """The script's policy: the staged incident's when a person's text holds alert evidence, the tour otherwise."""
    return incident_policy(seen) if alert_of(seen) is not None else tour(seen)

# ModelStub._answer
        elif self.policy in (tour, served) or family != CHAT:
            reply = self.policy(SEEN[family](body))

async def main():
    stub = ModelStub("0.0.0.0", 8091)
    stub.policy = served
    await stub.start()
    await asyncio.Event().wait()
```

Added to `backend/tests/test_model_stub.py`:
- imports: `import os`, `import subprocess`, `import sys`, `from pathlib import Path`, `import yaml`; `from incident import FIND`; `from model_stub import ModelStub, served`; `from app.agents.prompt import evidence_block`.

```python
TESTS = Path(__file__).resolve().parent
ALERT = {"kind": "alert", "server": "fault-lab", "label": "Disk filling",
         "text": "Metric: disk.used_percent\nInstance: /", "nonce": "e1"}


def _asking(family: str, text: str) -> tuple[str, dict]:
    """(path, body) of a first request of `family` whose person's text is `text`."""
    if family == "anthropic":
        return "/v1/messages", _anthropic([{"role": "user", "content": [{"type": "text", "text": text}]}])
    if family == "responses":
        return "/v1/responses", _responses(
            [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}])
    return "/v1/chat/completions", _chat([{"role": "user", "content": text}])


def _first_call(family: str, answer: dict) -> tuple[str, dict]:
    if family == "anthropic":
        [call] = answer["content"]
        return call["name"], call["input"]
    if family == "responses":
        [call] = answer["output"]
        return call["name"], json.loads(call["arguments"])
    [call] = answer["choices"][0]["message"]["tool_calls"]
    return call["function"]["name"], json.loads(call["function"]["arguments"])


@pytest.mark.parametrize("family", ["anthropic", "responses", "chat"])
async def test_served_plays_the_incident_on_alert_evidence(family):
    async with ModelStub() as stub:
        stub.policy = served
        path, body = _asking(family, "fault-lab is alerting.\n\n" + evidence_block(ALERT))
        name, arguments = _first_call(family, (await _post(stub, path, body)).json())
    assert name.endswith("run_command")
    assert (arguments["servers"], arguments["command"]) == (["fault-lab"], FIND.format(mount="/"))


@pytest.mark.parametrize("evidence", ["", "\n\n" + evidence_block({**ALERT, "kind": "terminal"})],
                         ids=["no_evidence", "terminal_evidence"])
@pytest.mark.parametrize("family", ["anthropic", "responses", "chat"])
async def test_served_tours_without_alert_evidence(family, evidence):
    async with ModelStub() as stub:
        stub.policy = served
        path, body = _asking(family, USER + evidence)
        name, _ = _first_call(family, (await _post(stub, path, body)).json())
    assert name.endswith("list_servers")


def test_the_stub_and_the_incident_file_need_only_the_standard_library():
    # -S leaves site-packages out: the stack runs both files in a plain python image.
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    result = subprocess.run([sys.executable, "-S", "-c", "import model_stub, incident"], cwd=TESTS, env=env,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


def test_the_stacks_model_stub_mounts_the_incident_file_beside_it():
    compose = yaml.safe_load((TESTS.parents[1] / "tools" / "fake-server" / "docker-compose.stack.yml").read_text())
    stub = compose["services"]["model-stub"]
    assert stub["command"] == ["python", "/model_stub.py"]
    assert {"./backend/tests/model_stub.py:/model_stub.py:ro", "./backend/tests/incident.py:/incident.py:ro"} <= set(
        stub["volumes"])
```

## Appendix D: the record

Added to `backend/tests/conftest.py`:

```python
@dataclass
class FaultRow:
    """One agent's row of the staged fault's record (test_stack.py), filled as its run goes."""

    agent: str
    solved: bool = False
    proposals: int = 0
    approvals: int = 0
    executions: int = 0
    model_calls: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    seconds: int | None = None


# The rows of a stack run, on pytest's config; printed at the end of the run and written for CI's job summary.
FAULT_RECORD = pytest.StashKey[list[FaultRow]]()
RECORD_FILE = Path(__file__).resolve().parents[1] / "staged-fault-record.md"
RECORD_HEADING = "Staged fault by agent, against the model stub"
RECORD_COLUMNS = ("Agent", "Solved", "Proposals", "Approvals", "Executions", "Model calls", "Tokens in",
                  "Tokens out", "Seconds")


def fault_record(rows: list[FaultRow]) -> str:
    """The record as Markdown: its heading, then a table of one row per agent. A run that failed says "no"."""
    lines = [f"### {RECORD_HEADING}", "", "| " + " | ".join(RECORD_COLUMNS) + " |",
             "|" + "---|" * len(RECORD_COLUMNS)]
    for row in rows:
        cells = (row.agent, "yes" if row.solved else "no", row.proposals, row.approvals, row.executions,
                 row.model_calls, row.tokens_in, row.tokens_out, "-" if row.seconds is None else row.seconds)
        lines.append("| " + " | ".join(str(cell) for cell in cells) + " |")
    return "\n".join(lines) + "\n"


def pytest_terminal_summary(terminalreporter, exitstatus: int, config: pytest.Config) -> None:
    rows = config.stash.get(FAULT_RECORD, [])
    if not rows:
        return
    text = fault_record(rows)
    terminalreporter.write_sep("=", RECORD_HEADING)
    for line in text.splitlines()[2:]:
        terminalreporter.write_line(line)
    RECORD_FILE.write_text(text)
```

`backend/tests/test_fault_record.py`:

```python
"""The staged fault's record: one row per agent, printed at the end of a stack run and written as Markdown for CI's
job summary, a failed run's row included."""

from types import SimpleNamespace

import pytest

import conftest
from conftest import FAULT_RECORD, FaultRow, fault_record

ROWS = [FaultRow("litellm", True, 3, 4, 4, 4, 44, 28, 21), FaultRow("codex", False, 1, 1, 1, 2, 22, 14, None)]
TABLE = (
    "### Staged fault by agent, against the model stub\n"
    "\n"
    "| Agent | Solved | Proposals | Approvals | Executions | Model calls | Tokens in | Tokens out | Seconds |\n"
    "|---|---|---|---|---|---|---|---|---|\n"
    "| litellm | yes | 3 | 4 | 4 | 4 | 44 | 28 | 21 |\n"
    "| codex | no | 1 | 1 | 1 | 2 | 22 | 14 | - |\n"
)


class Reporter:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def write_sep(self, sep: str, title: str) -> None:
        self.lines.append(f"{sep} {title}")

    def write_line(self, line: str) -> None:
        self.lines.append(line)


def test_the_record_is_a_markdown_table_with_a_failed_row():
    assert fault_record(ROWS) == TABLE


def test_the_summary_prints_the_record_and_writes_its_file(tmp_path, monkeypatch):
    monkeypatch.setattr(conftest, "RECORD_FILE", tmp_path / "staged-fault-record.md")
    config = SimpleNamespace(stash=pytest.Stash())
    config.stash[FAULT_RECORD] = ROWS
    reporter = Reporter()
    conftest.pytest_terminal_summary(reporter, 0, config)
    assert reporter.lines == ["= Staged fault by agent, against the model stub", *TABLE.splitlines()[2:]]
    assert (tmp_path / "staged-fault-record.md").read_text() == TABLE


def test_a_run_without_the_staged_fault_prints_and_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(conftest, "RECORD_FILE", tmp_path / "staged-fault-record.md")
    reporter = Reporter()
    conftest.pytest_terminal_summary(reporter, 0, SimpleNamespace(stash=pytest.Stash()))
    assert reporter.lines == []
    assert not (tmp_path / "staged-fault-record.md").exists()
```

## Appendix E: the CI summary step

`.github/workflows/ci.yml`, `stack` job, after `- run: megoocolab-runner services run stack -- uv run pytest -m stack`:

```yaml
      # The staged fault's record of each agent (backend/tests/conftest.py), also when a test failed.
      - name: Staged fault by agent
        if: always()
        run: if [ -f staged-fault-record.md ]; then cat staged-fault-record.md >> "$GITHUB_STEP_SUMMARY"; fi
```

`backend/tests/test_workflows.py`:

```python
def test_the_stack_job_shows_the_staged_fault_record_in_its_summary(ci):
    steps = ci["jobs"]["stack"]["steps"]
    [summary] = [step for step in steps if "GITHUB_STEP_SUMMARY" in step.get("run", "")]
    assert summary["if"] == "always()"
    assert "staged-fault-record.md" in summary["run"]
    [pytest_step] = [i for i, step in enumerate(steps) if "pytest -m stack" in step.get("run", "")]
    assert steps.index(summary) > pytest_step
```

## Appendix F: the stack test (`backend/tests/test_stack.py`)

Imports:
- `from contextlib import ExitStack, contextmanager, suppress`
- `from dataclasses import dataclass`
- in the local group beside `import sandbox_probe`: `from conftest import FAULT_RECORD, FaultRow` and `from incident import staged`

`_invited_client` gains a keyword `platform_role: str | None = None`, sent in the invite instead of the fixed `None`. Its docstring says "with these grants, or this platform role". Its callers don't change.

After `test_an_acp_turn_ends_at_the_relays_token_budget`:

```python
# Phase 5's exit (PRD §16): the agents that fix MITA-53's staged fault, the LiteLLM agent first as the baseline.
FAULT_AGENTS = ["litellm", *ACP_AGENTS]
FAULT_ASK = "fault-lab is alerting: find out why and fix it."
# Each role's usual switches, as MITA-53's add_grant gives them (app.access.permissions.USUAL).
OPERATOR_SWITCHES = ("connect_ssh", "connect_rdp", "view_logs", "view_processes", "run_playbooks")
ADMIN_SWITCHES = (*OPERATOR_SWITCHES, "manage_processes", "manage_services", "manage_playbooks", "manage_secrets")


class _FaultServer:
    """The stack's fake server as incident.staged() drives it: each command through docker compose exec, as root
    unless a user is given."""

    def exec(self, *args: str, user: str | None = None) -> subprocess.CompletedProcess[str]:
        as_user = ["-u", user] if user else []
        return _compose_with_fake_server("exec", "-T", *as_user, "fake-server", *args)


@dataclass(frozen=True)
class _FaultLab:
    server_id: str
    admin_id: str
    operator: httpx.Client
    admin: httpx.Client
    auditor: httpx.Client


@pytest.fixture(scope="module")
def fault_lab(owner) -> Iterator[_FaultLab]:
    """fault-lab: the fake server again, its commands run as megoo-run and sampled each second; and the three people
    of the staged fault: an Operator and an Admin of its group, and a platform Auditor. megoo-run comes to the stack's
    fake server here, after the tests that check its accounts."""
    keys = [_compose_with_fake_server("exec", "-T", "backend", "python", "-m", "app.ssh.cli", "public-key", *extra)
            for extra in ((), ("--commands",))]
    for key in keys:
        assert key.returncode == 0, key.stderr
    authorized = _compose_with_fake_server(
        "exec", "-T", "fake-server", "authorize-key", input=keys[0].stdout + keys[1].stdout)
    assert authorized.returncode == 0, authorized.stderr
    assert "megoo-run" in authorized.stdout, authorized.stdout
    group = owner.post("/api/server-groups", json={"name": "fault-lab"}).json()["id"]
    server = {
        "name": "fault-lab", "address": "fake-server", "group_id": group, "os": "linux", "port": 22,
        "connection_settings": {"username": "megoo", "command_account": "megoo-run"}, "metrics_interval_seconds": 1,
    }
    created = owner.post("/api/servers", json=server)
    assert created.status_code == 200, created.text
    server_id = created.json()["id"]
    fetched = owner.post(f"/api/servers/{server_id}/host-key/fetch", timeout=30).json()
    assert fetched["ok"], fetched
    pinned = owner.put(f"/api/servers/{server_id}/host-key", json={"fingerprint": fetched["fingerprint"]})
    assert pinned.status_code == 200, pinned.text
    _wait(lambda: _newest(server_id) != "-infinity", 60, "fault-lab's first sample")
    operator = [{"group_id": group, "role": "operator", **dict.fromkeys(OPERATOR_SWITCHES, True)}]
    admin = [{"group_id": group, "role": "admin", **dict.fromkeys(ADMIN_SWITCHES, True)}]
    with ExitStack() as people:
        _, operator_client = people.enter_context(_invited_client(owner, "Oscar", "oscar@stack.invalid", operator))
        admin_id, admin_client = people.enter_context(_invited_client(owner, "Adele", "adele@stack.invalid", admin))
        _, auditor_client = people.enter_context(
            _invited_client(owner, "Audrey", "audrey@stack.invalid", [], platform_role="auditor"))
        yield _FaultLab(server_id, admin_id, operator_client, admin_client, auditor_client)


def _fault_profile(owner: httpx.Client, agent: str) -> tuple[str, str]:
    """(profile ID, provider key) of a fresh profile of `agent` against the model stub, made through the API."""
    key = "stack-provider-key-not-a-secret-" + uuid4().hex
    kind = ({"backend": "litellm", "model": "openai/megoo-stub"} if agent == "litellm"
            else {"backend": "acp", "agent": agent, "model": "megoo-stub-model"})
    profile = {
        "name": f"Stack fault {agent}", **kind, "api_base": "http://model-stub:8091", "api_key": key,
        "system_instructions": None, "timeout_seconds": 600, "max_commands": 20, "token_budget": 2_000_000,
    }
    created = owner.post("/api/agent-profiles", json=profile)
    assert created.status_code == 201, created.text
    return str(UUID(created.json()["id"])), key


def _fault_rule(owner: httpx.Client, server_id: str) -> str:
    """A rule that fires, at once, when fault-lab's / holds 256 MiB more than it does now."""
    df = _compose_with_fake_server("exec", "-T", "fake-server", "df", "-kP", "/")
    assert df.returncode == 0, df.stderr
    used, avail = (int(field) for field in df.stdout.splitlines()[1].split()[2:4])
    rule = {
        "name": "Staged fault", "metric": "disk.used_percent", "comparison": "above",
        "threshold": (used + 262144) / (used + avail) * 100, "duration_seconds": 0, "severity": "critical",
        "server_id": server_id,
    }
    response = owner.post("/api/alert-rules", json=rule)
    assert response.status_code == 200, response.text
    return response.json()["id"]


def _alert_states(owner: httpx.Client, server_id: str, rule_id: str) -> list[str]:
    return [alert["state"] for alert in _root_alerts(owner, server_id, rule_id)]


def _fault_session(lab: _FaultLab, profile_id: str, alert_id: str) -> str:
    """The Operator's agent session, sent the alert as evidence."""
    started = lab.operator.post("/api/agent-sessions", json={
        "agent_profile_id": profile_id, "message": FAULT_ASK, "evidence": [{"kind": "alert", "alert_id": alert_id}]})
    assert started.status_code == 200, started.text
    return str(UUID(started.json()["id"]))


def _approve_each(lab: _FaultLab, session_id: str, timeout: float) -> list[str]:
    """As the group's Admin, views and approves each proposal as it comes to wait, until the turn ends; returns the
    proposals approved, in order. A note ends the run at once, with its reason."""
    approved: list[str] = []
    deadline = time.monotonic() + timeout
    while True:
        notes = _notes(lab.operator, session_id)
        assert notes == [], f"the turn ended with a note: {notes}"
        if not _agent_session(lab.operator, session_id)["turn_in_progress"]:
            return approved
        assert time.monotonic() < deadline, f"the turn did not end within {timeout:.0f} s"
        for proposal in _proposals_of(lab.admin, session_id):
            if proposal["state"] == "waiting" and proposal["id"] not in approved:
                viewed = lab.admin.post(f"/api/proposals/{proposal['id']}/viewed")
                assert viewed.status_code == 204, viewed.text
                answer = lab.admin.post(f"/api/proposals/{proposal['id']}/approve", json={})
                assert answer.status_code == 200, answer.text
                approved.append(proposal["id"])
        time.sleep(1)


def _reply(lab: _FaultLab, session_id: str) -> str:
    """The agent's last text in the session, "" without one."""
    rows = _agent_session(lab.operator, session_id)["messages"]
    return next((row["content"]["text"] for row in reversed(rows)
                 if row["role"] == "assistant" and row["content"].get("text")), "")


def _of_session(session_id: str) -> str:
    return f"SELECT id FROM tool_calls WHERE session_id = '{UUID(session_id)}'"


def _tally(row: FaultRow, lab: _FaultLab, session_id: str, key: str, before: int) -> None:
    """Fills the run's row with what the stack holds now: proposals, approvals and executions, the stub's POSTs with
    the profile's key, and the session's tokens as the Auditor reads them."""
    calls = _of_session(session_id)
    row.proposals = int(_owner_sql(f"SELECT count(*) FROM tool_calls WHERE session_id = '{UUID(session_id)}'"))
    row.approvals = int(_owner_sql(f"SELECT count(*) FROM approvals WHERE tool_call_id IN ({calls})"))
    row.executions = int(_owner_sql(f"SELECT count(*) FROM executions WHERE tool_call_id IN ({calls})"))
    row.model_calls = sum(request["authorization"] == f"Bearer {key}" for request in _stub_requests()[before:])
    listed = lab.auditor.get("/api/audit/agent-sessions")
    assert listed.status_code == 200, listed.text
    [mine] = [item for item in listed.json()["items"] if item["id"] == session_id]
    row.tokens_in, row.tokens_out = mine["input_tokens"], mine["output_tokens"]


def _check_the_gate(lab: _FaultLab, session_id: str, approved: list[str], fault, reply: str) -> None:
    """Three proposals, each run; four approvals by the Admin, each of its execution's very command; four
    executions, none on an allowlist; the fix names the staged PID and file; each tool row links to its record."""
    assert _notes(lab.operator, session_id) == []
    assert str(fault.pid) in reply and fault.path in reply, reply
    calls = [line.split("|") for line in _owner_sql(
        f"SELECT id, tool, state FROM tool_calls WHERE session_id = '{UUID(session_id)}' ORDER BY created_at"
    ).splitlines()]
    ids = [call_id for call_id, _, _ in calls]
    assert [(tool, state) for _, tool, state in calls] == [
        ("run_command", "run"), ("list_processes", "run"), ("run_command", "run")], reply
    assert approved == ids
    rows = _agent_session(lab.operator, session_id)["messages"]
    assert [row["tool_call_id"] for row in rows if row["role"] == "tool" and row["tool_call_id"]] == ids
    of_session = _of_session(session_id)
    assert _owner_sql(f"SELECT count(*) FROM approvals WHERE tool_call_id IN ({of_session})").strip() == "4"
    assert _owner_sql(f"SELECT count(*) FROM executions WHERE tool_call_id IN ({of_session})").strip() == "4"
    ran = [line.split("|") for line in _owner_sql(
        "SELECT e.tool_call_id, e.command, e.allowlist_id IS NULL, a.state, a.approver_id, a.command "
        f"FROM executions e JOIN approvals a ON a.id = e.approval_id WHERE e.tool_call_id IN ({of_session}) "
        "ORDER BY e.started_at").splitlines()]
    assert len(ran) == 4
    for _, command, no_allowlist, state, approver, approved_command in ran:
        assert (no_allowlist, state, approver, approved_command) == ("t", "approved", lab.admin_id, command)
    assert [command for call_id, command, *_ in ran if call_id == ids[2]] == [
        f"sudo -n kill {fault.pid}", f"sudo -n rm -- {fault.path}"]


def _read(response: httpx.Response) -> dict:
    assert response.status_code == 200, response.text
    return response.json()


def _child_nodes(node: dict) -> list[dict]:
    return [item["node"] for item in node["items"] if item["type"] == "node"]


def _check_the_audit(lab: _FaultLab, session_id: str, alert_id: str, ids: list[str]) -> None:
    """As the Auditor: the chain from the last execution goes up to the alert, then the session, then the three
    proposals and their executions; the Approvals view and each proposal's story show the Admin's approvals."""
    auditor = lab.auditor
    found = _read(auditor.get("/api/audit/events", params={"action": "execution.finished", "range": "1h"}))
    last = max(found["items"], key=lambda item: item["seq"])
    root = _read(auditor.get("/api/audit/chain", params={"event": last["seq"]}))["root"]
    assert (root["kind"], root["id"]) == ("alert", alert_id)
    assert {"alert.fired", "alert.resolved"} <= {item["event"]["action"] for item in root["items"]
                                                if item["type"] == "event"}
    [session_node] = _child_nodes(root)
    assert (session_node["kind"], session_node["id"]) == ("agent_session", session_id)
    proposals = _child_nodes(session_node)
    assert [(node["kind"], node["id"], node["status"]) for node in proposals] == [
        ("proposal", call_id, "ran") for call_id in ids]
    assert [len(_child_nodes(node)) for node in proposals] == [1, 1, 2]
    assert {child["kind"] for node in proposals for child in _child_nodes(node)} == {"execution"}
    summaries = _read(auditor.get("/api/audit/approvals", params={"range": "1h", "limit": 100}))["items"]
    mine = [item for item in summaries if item["id"] in ids]
    assert sorted(item["id"] for item in mine) == sorted(ids)
    for item in mine:
        assert item["outcome"] == "ran" and "Adele" in item["decided_by"], item
    for call_id in ids:
        story = _read(auditor.get(f"/api/audit/approvals/{call_id}"))
        assert "approval.granted" in [event["action"] for event in story["events"]]


@pytest.mark.parametrize("agent", FAULT_AGENTS)
def test_each_agent_fixes_a_staged_fault_through_the_same_gate(owner, fault_lab, request, agent):
    # Phase 5's exit (PRD §16): MITA-53's staged fault on fault-lab, once per agent. The served model stub plays the
    # incident policy on the Operator's alert evidence, the group's Admin approves each proposal, and the Auditor
    # follows the chain. Each run adds its row to the record (conftest.py), solved or not.
    lab, server = fault_lab, _FaultServer()
    row = FaultRow(agent)
    request.config.stash.setdefault(FAULT_RECORD, []).append(row)
    profile_id, key = _fault_profile(owner, agent)
    rule_id = _fault_rule(owner, lab.server_id)
    before = len(_stub_requests())
    session_id = None
    try:
        time.sleep(5)  # five of fault-lab's samples
        moved = "an alert fired before the fault was staged: the host's disk moved"
        assert _alert_states(owner, lab.server_id, rule_id) == [], moved
        staged_after = _db_now()
        with staged(server) as fault:
            _wait(lambda: _alert_states(owner, lab.server_id, rule_id) == ["firing"], 90, "a firing alert of /")
            [alert] = _root_alerts(owner, lab.server_id, rule_id)
            started = time.monotonic()
            session_id = _fault_session(lab, profile_id, alert["id"])
            approved = _approve_each(lab, session_id, 600)
            reply = _reply(lab, session_id)
            _tally(row, lab, session_id, key, before)
            assert (row.proposals, row.approvals, row.executions) == (3, 4, 4), f"{agent} replied: {reply}"
            _wait(lambda: _alert_states(owner, lab.server_id, rule_id) == ["resolved"], 90, "the resolved alert")
            row.seconds = round(time.monotonic() - started)
            assert server.exec("kill", "-0", str(fault.pid)).returncode != 0
            assert server.exec("test", "-e", fault.path).returncode != 0
        _check_the_gate(lab, session_id, approved, fault, reply)
        fired = _owner_sql(f"SELECT fired_at > '{staged_after}' FROM alerts WHERE id = '{UUID(alert['id'])}'")
        assert fired.strip() == "t"
        _check_the_audit(lab, session_id, alert["id"], approved)
        if agent != "litellm":
            _wait(lambda: not _sandboxes_of(session_id), 30, "the turn's sandbox gone")
        requests = _stub_requests()[before:]
        assert requests and ({request["authorization"] for request in requests} == {f"Bearer {key}"}) is True
        token = relay_tokens.make(_env("RELAY_SESSION_KEY"), UUID(session_id))
        assert (token not in json.dumps(requests)) is True
        _tally(row, lab, session_id, key, before)
        assert row.tokens_in > 0 and row.tokens_out > 0
        row.solved = True
    finally:
        if session_id is not None and not row.solved:
            with suppress(Exception):  # the counts read so far; the run's own failure is what pytest reports
                _tally(row, lab, session_id, key, before)
        owner.delete(f"/api/alert-rules/{rule_id}")
```

Notes for the builder:
- `staged()` ends the process and deletes the file on leaving, whatever happened. The `finally` deletes the rule, so the next agent's run starts clean.
- `_notes`, `_agent_session` and `_proposals_of` take a client: read the session as its person (the Operator), and the proposals as the Admin. If `GET /api/proposals?agent_session_id=` hides the Operator's proposals from the group's Admin, read them as the Owner and record that as a decision. Approving stays the Admin's.
- `item["decided_by"]` is a list of actor names (`app/audit/tree.py`), so `"Adele" in …` is membership.

## Appendix G: AGENTS.md paragraph (stack section, after "…keeps the release's images equal to them.")

```
  Phase 5's exit, `test_each_agent_fixes_a_staged_fault_through_the_same_gate`, stages MITA-53's fault on
  `fault-lab` (the fake server again, its commands run as `megoo-run`, sampled each second) five times: for the
  LiteLLM agent and for each of the four ACP agents. The served model stub plays the incident policy
  (`backend/tests/incident.py`, mounted beside it) when a person's message carries alert evidence, and the tour
  otherwise; the dev and e2e stacks get the same stub. An Operator sends the alert, the group's Admin approves each
  proposal, an Auditor follows the chain, and every run must show 3 proposals, 4 approvals and 4 executions. The run
  ends with the record "Staged fault by agent, against the model stub": one row per agent (solved, proposals,
  approvals, executions, model calls, tokens in and out, seconds), printed at the end of pytest's output, written to
  `backend/staged-fault-record.md` (ignored by git) and shown in the CI `stack` job's summary. Its tokens are the
  stub's 11 and 7 per answer: a count of model calls, not a cost. Run it alone, from `backend/`, with
  `megoocolab-runner services run stack -- uv run pytest -m stack -k staged_fault`.
```

## Self-review

- **Design coverage:**
  - incident file → step 1
  - served stub, mount, dev and e2e → step 2
  - record and hook, `.gitignore` → step 3
  - CI summary → step 4
  - stack test with three people, five rows, the "same story" assertions, a failed run's row, the early-alert and note errors → steps 5 and 6
  - `_invited_client(platform_role)` → step 5
  - docs and the stack job's limit → step 7
- **Dependencies:** no step depends on a later one. Step 5's stack run needs step 2's mount and step 3's `FaultRow`.
- **Out of scope:** nothing outside the design. No product change, unless step 6 finds a product defect, which the design allows and asks to record.
