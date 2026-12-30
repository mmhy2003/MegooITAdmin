"""The incident policy plays the model through the staged fault in each of the three API families, whatever an agent
calls the gateway's tools and however it wraps their answers: it reads each answer before its next proposal, and
replies in text when a step finds nothing. A resolution it was given for this fault saves it a proposal, and what the
knowledge base answers never shifts its steps."""

import json

import pytest
from incident import FIND, KB_TOOLS, alert_of, incident_policy, known_writer
from model_stub import SEEN

from app.agents.prompt import evidence_block, knowledge_block, wrap
from app.agents.replay import ACP_RULES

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
TOOLS = ("list_servers", "run_command", "list_processes", *KB_TOOLS)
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


# With a resolution given

FIX = ["sudo -n kill 4242", f"sudo -n rm -- {PATH}"]
PROFILE = {"entry_id": "0b7e1c52-6f0a-4b0e-9a63-1d2f3a4b5c6d", "version": 1, "type": "server_profile",
           "title": "fault-lab", "text": "Notes:\nthe process nightly-backup keeps writing /backup"}
LONG_WAY = ["run_command", "list_processes", "run_command"]


def given(writer: str) -> str:
    """The person's message with a server profile and a resolution about `writer` at its end, as a prompt holds it."""
    resolution = {"entry_id": "7c9d2e10-3a4b-4c5d-8e6f-a0b1c2d3e4f5", "version": 1, "type": "resolution",
                  "title": "Disk filling", "text": f"## Cause\n\nthe process {writer} keeps writing /var/tmp/old.bin."}
    return f"{ASKED}\n\n{knowledge_block({'nonce': 'k1', 'entries': [PROFILE, resolution]})}"


def played(family, prefix, asked, rows=ROWS, wrapped=WRAPPINGS["plain"], between=()) -> tuple[list[dict], str]:
    """The policy's calls and last text, each call answered as the fake server would, and each answer followed by the
    results `between`, as (tool, answer)."""
    turns, calls = [], []
    while "tool_calls" in (reply := policy(family, prefix, turns, asked)):
        [call] = reply["tool_calls"]
        calls.append(call)
        assert len(calls) < 10, calls
        tool = next(tool for tool in TOOLS if call["name"] == named(prefix, tool))
        reads = "find" in call["arguments"].get("command", "")
        answer = {"run_command": found(LS if reads else ""), "list_processes": listed(rows)}.get(tool, {"results": []})
        turns += [(call["name"], wrapped(tool, answer))]
        turns += [(named(prefix, other), wrapped(other, told)) for other, told in between]
    return calls, reply["text"]


def tools_of(prefix, calls: list[dict]) -> list[str]:
    return [next(tool for tool in TOOLS if call["name"] == named(prefix, tool)) for call in calls]


@pytest.mark.parametrize("wrapping", WRAPPINGS)
@pytest.mark.parametrize(("family", "prefix"), NAMINGS.values(), ids=NAMINGS)
def test_a_given_resolution_takes_two_proposals_and_three_replies(family, prefix, wrapping):
    calls, text = played(family, prefix, given("runaway-writer"), wrapped=WRAPPINGS[wrapping])
    assert tools_of(prefix, calls) == ["list_processes", "run_command"]
    assert calls[0]["arguments"]["server"] == "fault-lab"
    assert (calls[1]["arguments"]["servers"], calls[1]["arguments"]["steps"]) == (["fault-lab"], FIX)
    assert "4242" in text and PATH in text


@pytest.mark.parametrize(("family", "prefix"), NAMINGS.values(), ids=NAMINGS)
def test_a_resolution_for_another_process_falls_back_to_the_long_way(family, prefix):
    calls, text = played(family, prefix, given("log-shipper"))
    assert tools_of(prefix, calls) == ["list_processes", *LONG_WAY]
    assert calls[1]["arguments"]["command"] == FIND.format(mount="/")
    assert calls[-1]["arguments"]["steps"] == FIX
    assert "4242" in text and PATH in text


def test_a_writer_that_names_no_file_falls_back_to_the_long_way():
    rows = [{**ROWS[1], "pid": 11, "command": "/bin/sh /usr/local/bin/runaway-writer"}, ROWS[0]]
    calls, text = played("chat", "", given("runaway-writer"), rows=rows)
    assert tools_of("", calls) == ["list_processes", "run_command", "list_processes"]
    assert text == f"No process holds {PATH}."


def test_only_a_given_resolution_names_a_writer():
    def writer(text: str) -> str | None:
        return known_writer(SEEN["chat"]({"messages": [{"role": "user", "content": text}]}))

    assert writer(given("runaway-writer")) == "runaway-writer"
    assert writer(ASKED) is None
    profile = knowledge_block({"nonce": "k1", "entries": [PROFILE]})
    assert writer(f"{ASKED} the process x keeps writing\n{profile}") is None


@pytest.mark.parametrize(("family", "prefix"), NAMINGS.values(), ids=NAMINGS)
def test_an_agent_told_to_search_first_searches_for_the_alert_then_goes_the_same_way(family, prefix):
    calls, _ = played(family, prefix, f"{ACP_RULES}\n\n{ASKED}")
    assert tools_of(prefix, calls) == ["kb_search", *LONG_WAY]
    assert calls[0]["arguments"] == {"query": "Disk filling", "servers": ["fault-lab"]}


def test_the_alerts_rule_is_the_one_its_text_names():
    piece = {**ALERT, "label": "Alert: Disk", "text": "Rule: Disk: a full one\nMetric: disk.used_percent\nInstance: /"}
    calls, _ = played("chat", "", f"{ACP_RULES}\n\n{evidence_block(piece)}")
    assert calls[0]["arguments"]["query"] == "Disk: a full one"


@pytest.mark.parametrize("asked", [ASKED, given("runaway-writer")], ids=["long", "short"])
@pytest.mark.parametrize(("family", "prefix"), NAMINGS.values(), ids=NAMINGS)
def test_knowledge_base_results_between_the_steps_change_nothing(family, prefix, asked):
    between = [("kb_search", {"results": [{"id": PROFILE["entry_id"], "title": "Disk"}]}),
               ("kb_read", {"id": PROFILE["entry_id"], "body": "Read."})]
    assert played(family, prefix, asked, between=between) == played(family, prefix, asked)
