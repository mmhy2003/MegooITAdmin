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
        items += [
            {"type": "function_call", "call_id": f"c{i}", "namespace": namespace, "name": bare, "arguments": "{}"},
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
