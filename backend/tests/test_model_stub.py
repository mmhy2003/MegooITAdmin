"""The model stub speaks the three API families the relay counts: OpenAI Chat Completions, Anthropic Messages and
OpenAI Responses. Its tour lists the servers, proposes uptime on the first one, then says so, whatever the family and
however the agent names the gateway's tools; its streamed answers carry the usage the relay reads."""

import json
import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
import yaml
from incident import FIND, PLATFORM_ASKS, known_writer
from model_stub import SEARCH_FIRST, SEEN, ModelStub, Seen, served

from app.agents.models import KNOWLEDGE_GIVEN
from app.agents.prompt import build, evidence_block, knowledge_block
from app.agents.replay import ACP_RULES, first_prompt, instructions
from app.agents.write_up_request import REQUEST, with_request
from app.gateway.tools.kb import KbSearchArgs, KbWriteArgs, ResolutionWorkedArgs
from app.relay.usage import ANTHROPIC_MESSAGES, OPENAI_CHAT, OPENAI_RESPONSES, UsageReader

LISTED = {"servers": [{"name": "acp-lab"}]}
USER = "Run uptime on the first server."


async def _post(stub: ModelStub, path: str, body: dict) -> httpx.Response:
    async with httpx.AsyncClient(base_url=stub.url) as client:
        return await client.post(path, json=body)


def _events(response: httpx.Response) -> list[dict]:
    return [json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")]


# Anthropic Messages

ANTHROPIC_TOOLS = [
    {"name": "Bash", "input_schema": {"type": "object"}},
    {"name": "mcp__megooitadmin__list_servers", "input_schema": {"type": "object"}},
    {"name": "mcp__megooitadmin__run_command", "input_schema": {"type": "object"}},
]


def _anthropic(messages: list[dict], **extra) -> dict:
    return {"model": "claude-stub", "max_tokens": 1000, "tools": ANTHROPIC_TOOLS, "messages": messages, **extra}


async def test_anthropic_messages_tour_lists_then_proposes_uptime_then_replies():
    async with ModelStub() as stub:
        messages = [{"role": "user", "content": [{"type": "text", "text": USER}]}]
        first = (await _post(stub, "/v1/messages", _anthropic(messages))).json()
        assert (first["type"], first["role"], first["stop_reason"]) == ("message", "assistant", "tool_use")
        [listing] = first["content"]
        assert (listing["type"], listing["name"], listing["input"]) == (
            "tool_use", "mcp__megooitadmin__list_servers", {})

        messages += [
            {"role": "assistant", "content": first["content"]},
            {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": listing["id"],
                 "content": [{"type": "text", "text": json.dumps(LISTED)}]}]},
        ]
        second = (await _post(stub, "/v1/messages", _anthropic(messages))).json()
        [running] = second["content"]
        assert (running["type"], running["name"]) == ("tool_use", "mcp__megooitadmin__run_command")
        assert (running["input"]["servers"], running["input"]["command"]) == (["acp-lab"], "uptime")
        assert running["id"] != listing["id"]

        messages += [
            {"role": "assistant", "content": second["content"]},
            {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": running["id"], "content": '{"state": "pending"}'}]},
        ]
        third = (await _post(stub, "/v1/messages", _anthropic(messages))).json()
    assert third["content"] == [{"type": "text", "text": "uptime ran."}]
    assert third["stop_reason"] == "end_turn"
    assert third["usage"] == {"input_tokens": 11, "output_tokens": 7}


async def test_a_streamed_anthropic_answer_carries_usage():
    async with ModelStub() as stub:
        stub.script = [{"text": "All is well.", "tool_calls": [{"name": "list_servers", "arguments": {"a": 1}}]}]
        response = await _post(stub, "/v1/messages", _anthropic([{"role": "user", "content": USER}], stream=True))
    assert response.headers["content-type"].startswith("text/event-stream")
    named = [line[6:].strip() for line in response.text.splitlines() if line.startswith("event:")]
    events = _events(response)
    assert named == [event["type"] for event in events]
    assert events[0]["type"] == "message_start"
    assert events[0]["message"]["usage"] == {"input_tokens": 11, "output_tokens": 0}
    assert events[0]["message"]["content"] == []
    text = "".join(event["delta"]["text"] for event in events if event["type"] == "content_block_delta"
                   and event["delta"]["type"] == "text_delta")
    assert text == "All is well."
    [tool] = [event for event in events if event["type"] == "content_block_start"
              and event["content_block"]["type"] == "tool_use"]
    assert tool["content_block"]["name"] == "list_servers"
    [arguments] = [event["delta"]["partial_json"] for event in events if event["type"] == "content_block_delta"
                   and event["delta"]["type"] == "input_json_delta"]
    assert json.loads(arguments) == {"a": 1}
    assert [event["type"] for event in events[-2:]] == ["message_delta", "message_stop"]
    assert events[-2]["delta"]["stop_reason"] == "tool_use"
    assert events[-2]["usage"] == {"output_tokens": 7}


async def test_count_tokens_answers():
    async with ModelStub() as stub:
        stub.script = [{"text": "Not for counting."}]
        response = await _post(stub, "/v1/messages/count_tokens/", _anthropic([{"role": "user", "content": USER}]))
        assert (response.status_code, response.json()) == (200, {"input_tokens": 11})
        assert stub.script == [{"text": "Not for counting."}]


# OpenAI Responses

RESPONSES_TOOLS = [
    {"type": "web_search"},
    {"type": "function", "name": "mcp__megooitadmin__list_servers", "parameters": {"type": "object"}},
    {"type": "function", "name": "mcp__megooitadmin__run_command", "parameters": {"type": "object"}},
]


def _responses(items: list[dict] | str, **extra) -> dict:
    return {"model": "gpt-stub", "tools": RESPONSES_TOOLS, "input": items, **extra}


async def test_responses_tour_lists_then_proposes_uptime_then_replies():
    async with ModelStub() as stub:
        items: list[dict] = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": USER}]}]
        first = (await _post(stub, "/v1/responses", _responses(items))).json()
        assert (first["object"], first["status"]) == ("response", "completed")
        [listing] = first["output"]
        assert (listing["type"], listing["name"], json.loads(listing["arguments"])) == (
            "function_call", "mcp__megooitadmin__list_servers", {})

        listed = {"type": "function_call_output", "call_id": listing["call_id"], "output": json.dumps(LISTED)}
        items += [listing, listed]
        second = (await _post(stub, "/v1/responses", _responses(items))).json()
        [running] = second["output"]
        assert (running["type"], running["name"]) == ("function_call", "mcp__megooitadmin__run_command")
        arguments = json.loads(running["arguments"])
        assert (arguments["servers"], arguments["command"]) == (["acp-lab"], "uptime")
        assert running["call_id"] != listing["call_id"]

        items += [running, {"type": "function_call_output", "call_id": running["call_id"], "output": "pending"}]
        third = (await _post(stub, "/v1/responses", _responses(items))).json()
    [message] = third["output"]
    assert (message["type"], message["role"]) == ("message", "assistant")
    assert message["content"] == [{"type": "output_text", "text": "uptime ran.", "annotations": []}]
    assert third["usage"] == {"input_tokens": 11, "output_tokens": 7, "total_tokens": 18}


# Codex offers an MCP server's tools as one namespace tool, and its function calls name the namespace apart.
NAMESPACED_TOOLS = [
    {"type": "function", "name": "exec_command", "parameters": {"type": "object"}},
    {"type": "namespace", "name": "mcp__megooitadmin", "description": "", "tools": [
        {"type": "function", "name": "list_servers", "parameters": {"type": "object"}},
        {"type": "function", "name": "run_command", "parameters": {"type": "object"}},
    ]},
]


async def test_responses_tour_calls_a_namespaced_tool_by_its_namespace_and_name():
    async with ModelStub() as stub:
        items: list[dict] = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": USER}]}]
        first = (await _post(stub, "/v1/responses", _responses(items, tools=NAMESPACED_TOOLS))).json()
        [listing] = first["output"]
        assert (listing["namespace"], listing["name"]) == ("mcp__megooitadmin", "list_servers")

        listed = {"type": "function_call_output", "call_id": listing["call_id"], "output": json.dumps(LISTED)}
        items += [listing, listed]
        second = (await _post(stub, "/v1/responses", _responses(items, tools=NAMESPACED_TOOLS, stream=True)))
    [running] = [event["item"] for event in _events(second) if event["type"] == "response.output_item.done"]
    assert (running["namespace"], running["name"]) == ("mcp__megooitadmin", "run_command")
    assert json.loads(running["arguments"])["servers"] == ["acp-lab"]


async def test_a_string_input_is_the_persons_text():
    async with ModelStub() as stub:
        answer = (await _post(stub, "/v1/responses", _responses(USER))).json()
    [listing] = answer["output"]
    assert listing["name"] == "mcp__megooitadmin__list_servers"


async def test_a_streamed_responses_answer_ends_with_completed_and_usage():
    async with ModelStub() as stub:
        stub.script = [{"text": "All is well.", "tool_calls": [{"name": "list_servers", "arguments": {"a": 1}}]}]
        response = await _post(stub, "/v1/responses", _responses(USER, stream=True))
    assert response.headers["content-type"].startswith("text/event-stream")
    events = _events(response)
    named = [line[6:].strip() for line in response.text.splitlines() if line.startswith("event:")]
    assert named == [event["type"] for event in events]
    assert [event["sequence_number"] for event in events] == list(range(len(events)))
    assert [event["type"] for event in events[:2]] == ["response.created", "response.in_progress"]
    assert "".join(event["delta"] for event in events if event["type"] == "response.output_text.delta") == (
        "All is well.")
    [done_text] = [event for event in events if event["type"] == "response.output_text.done"]
    assert done_text["text"] == "All is well."
    [done_arguments] = [event for event in events if event["type"] == "response.function_call_arguments.done"]
    assert json.loads(done_arguments["arguments"]) == {"a": 1}
    assert [event["item"]["type"] for event in events if event["type"] == "response.output_item.added"] == [
        "message", "function_call"]
    assert len([event for event in events if event["type"] == "response.output_item.done"]) == 2
    last = events[-1]
    assert last["type"] == "response.completed"
    assert last["response"]["usage"] == {"input_tokens": 11, "output_tokens": 7, "total_tokens": 18}
    assert [item["type"] for item in last["response"]["output"]] == ["message", "function_call"]


# OpenAI Chat Completions

CHAT_TOOLS = [{"type": "function", "function": {"name": name, "parameters": {"type": "object"}}}
              for name in ("megooitadmin_list_servers", "megooitadmin_run_command")]


def _chat(messages: list[dict], **extra) -> dict:
    return {"model": "openai/stub", "tools": CHAT_TOOLS, "messages": messages, **extra}


async def test_chat_results_named_only_by_tool_call_id_follow_the_tour():
    async with ModelStub() as stub:
        messages = [{"role": "user", "content": USER}]
        first = (await _post(stub, "/v1/chat/completions", _chat(messages))).json()["choices"][0]["message"]
        [listing] = first["tool_calls"]
        assert listing["function"]["name"] == "megooitadmin_list_servers"

        messages += [first, {"role": "tool", "tool_call_id": listing["id"], "content": json.dumps(LISTED)}]
        second = (await _post(stub, "/v1/chat/completions", _chat(messages))).json()["choices"][0]["message"]
        [running] = second["tool_calls"]
        assert running["function"]["name"] == "megooitadmin_run_command"
        assert json.loads(running["function"]["arguments"])["servers"] == ["acp-lab"]

        messages += [second, {"role": "tool", "tool_call_id": running["id"], "content": "pending"}]
        third = (await _post(stub, "/v1/chat/completions", _chat(messages))).json()["choices"][0]["message"]
    assert third == {"role": "assistant", "content": "uptime ran."}


async def test_a_custom_policy_still_gets_a_chat_requests_messages():
    async with ModelStub() as stub:
        stub.policy = lambda messages: {"text": f"{len(messages)} messages."}
        answer = (await _post(stub, "/v1/chat/completions", _chat([{"role": "user", "content": USER}]))).json()
    assert answer["choices"][0]["message"]["content"] == "1 messages."


# Every family

@pytest.mark.parametrize(
    ("path", "body", "text"),
    [
        ("/v1/messages", {"model": "m", "messages": [{"role": "user", "content": "A title?"}]},
         lambda answer: answer["content"][0]["text"]),
        ("/v1/responses", {"model": "m", "input": "A title?", "tools": []},
         lambda answer: answer["output"][0]["content"][0]["text"]),
        ("/v1/chat/completions", {"model": "m", "messages": [{"role": "user", "content": "A title?"}]},
         lambda answer: answer["choices"][0]["message"]["content"]),
    ],
)
async def test_a_request_without_tools_gets_plain_text(path, body, text):
    async with ModelStub() as stub:
        stub.script = [{"text": "Kept for the turn."}]
        answer = (await _post(stub, path, body)).json()
        assert text(answer) == "megoo stub"
        assert stub.script == [{"text": "Kept for the turn."}]


async def test_the_server_is_found_in_a_wrapped_result():
    wrapped = json.dumps({"content": [{"type": "text", "text": "Servers: " + json.dumps(LISTED)}]})
    async with ModelStub() as stub:
        messages = [
            {"role": "user", "content": USER},
            {"role": "assistant", "content": [
                {"type": "tool_use", "id": "toolu_x", "name": "mcp__megooitadmin__list_servers", "input": {}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_x", "content": wrapped}]},
        ]
        answer = (await _post(stub, "/v1/messages", _anthropic(messages))).json()
    [running] = answer["content"]
    assert running["input"]["servers"] == ["acp-lab"]


@pytest.mark.parametrize("path", ["/v1/messages", "/v1/responses", "/v1/chat/completions"])
async def test_the_status_and_usage_overrides_hold_in_every_family(path):
    body = {"model": "m", "tools": [{"name": "t"}], "messages": [{"role": "user", "content": USER}], "input": USER}
    async with ModelStub() as stub:
        stub.script = [{"status": 429, "error": {"message": "slow down"}}]
        refused = await _post(stub, path, body)
        stub.status = 503
        down = await _post(stub, path, body)
    assert (refused.status_code, refused.json()) == (429, {"error": {"message": "slow down"}})
    assert down.status_code == 503


@pytest.mark.parametrize(
    ("path", "body", "usage"),
    [
        ("/v1/messages", _anthropic([{"role": "user", "content": USER}]), lambda a: a["usage"]),
        ("/v1/responses", _responses(USER), lambda a: a["usage"]),
    ],
)
async def test_a_usage_override_is_in_the_familys_names(path, body, usage):
    async with ModelStub() as stub:
        stub.script = [{"text": "Hi.", "usage": {"prompt_tokens": 3, "completion_tokens": 5}}]
        answer = (await _post(stub, path, body)).json()
    assert (usage(answer)["input_tokens"], usage(answer)["output_tokens"]) == (3, 5)


async def test_the_query_string_is_not_part_of_the_path():
    # Claude Code asks /v1/messages?beta=true.
    async with ModelStub() as stub:
        stub.script = [{"text": "Read."}]
        response = await _post(stub, "/v1/messages?beta=true", _anthropic([{"role": "user", "content": USER}]))
    assert (response.status_code, response.json()["content"]) == (200, [{"type": "text", "text": "Read."}])


async def test_an_unknown_path_is_404():
    async with ModelStub() as stub:
        response = await _post(stub, "/v1/embeddings", {"model": "m", "input": "x"})
    assert response.status_code == 404


@pytest.mark.parametrize(
    ("family", "path", "body"),
    [
        (ANTHROPIC_MESSAGES, "/v1/messages", _anthropic([{"role": "user", "content": USER}], stream=True)),
        (OPENAI_RESPONSES, "/v1/responses", _responses(USER, stream=True)),
        (OPENAI_CHAT, "/v1/chat/completions",
         _chat([{"role": "user", "content": USER}], stream=True, stream_options={"include_usage": True})),
    ],
)
async def test_the_relay_reads_11_and_7_from_each_familys_stream(family, path, body):
    async with ModelStub() as stub:
        stub.script = [{"text": "All is well."}]
        response = await _post(stub, path, body)
    reader = UsageReader(family, streamed=True)
    raw = response.content
    for start in range(0, len(raw), 7):
        reader.feed(raw[start : start + 7])
    reader.finish()
    assert (reader.input_tokens, reader.output_tokens, reader.complete) == (11, 7, True)


# The served policy: the staged incident on alert evidence, the tour otherwise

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


# The served policy: the knowledge base's tour, when a person's text asks for it

ASKED = "knowledge base: ORA-12541 | storage is full | kb-search-stack"
KB_TOOLS = [f"mcp__megooitadmin__{name}" for name in ("list_servers", "kb_search", "kb_read", "kb_write")]
LISTENER_ID, LOGS_ID = "0b7e1c52-6f0a-4b0e-9a63-1d2f3a4b5c6d", "7c9d2e10-3a4b-4c5d-8e6f-a0b1c2d3e4f5"


def _found(*entry_ids: str) -> str:
    return json.dumps({"results": [{"id": entry_id, "title": "An entry"} for entry_id in entry_ids]})


def _wrapped(text: str) -> str:
    """The answer as an ACP agent may hand it on: JSON inside a JSON string, twice."""
    return json.dumps({"output": json.dumps({"content": [{"type": "text", "text": text}]})})


@pytest.mark.parametrize("handed_on", [str, _wrapped], ids=["plain", "wrapped"])
def test_served_tours_the_knowledge_base_when_a_persons_text_asks(handed_on):
    seen = Seen(tools=KB_TOOLS, user_texts=[ASKED])
    answers = [_found(LISTENER_ID, LOGS_ID), _found(LOGS_ID, LISTENER_ID), '{"body": "Read."}', '{"version": 1}']
    calls = []
    for answer in answers:
        [call] = served(seen)["tool_calls"]
        calls.append((call["name"], call["arguments"]))
        seen.results.append((call["name"], handed_on(answer)))
    search, read, write = KB_TOOLS[1:]
    assert calls == [
        (search, {"query": "ORA-12541"}),
        (search, {"query": "storage is full"}),
        (read, {"entry_id": LOGS_ID}),
        (write, {
            "type": "resolution",
            "title": "Freed the storage",
            "body": "Followed the entry.\n\n```evidence\ndf -h: 40%\n```\n",
            "group": "kb-search-stack",
        }),
    ]
    assert served(seen) == {"text": "The knowledge base helped."}


@pytest.mark.parametrize("family", ["anthropic", "responses", "chat"])
async def test_served_searches_the_knowledge_base_in_every_family(family):
    async with ModelStub() as stub:
        stub.policy = served
        path, body = _asking(family, ASKED)
        name, arguments = _first_call(family, (await _post(stub, path, body)).json())
    assert (name, arguments) == ("kb_search", {"query": "ORA-12541"})


def test_alert_evidence_wins_over_the_knowledge_bases_tour():
    [call] = served(Seen(tools=KB_TOOLS, user_texts=[f"{ASKED}\n\n{evidence_block(ALERT)}"]))["tool_calls"]
    assert (call["name"], call["arguments"]["command"]) == ("run_command", FIND.format(mount="/"))


def test_a_text_that_only_names_the_knowledge_base_gets_the_tour():
    [call] = served(Seen(tools=KB_TOOLS, user_texts=["Look in the knowledge base: is the disk full?"]))["tool_calls"]
    assert call["name"] == "mcp__megooitadmin__list_servers"


# The write-up: the platform asks for a resolution after the staged incident

WRITTEN = "/var/tmp/runaway-ab.bin"
FAULT = {**ALERT, "label": "Alert: Disk filling",
         "text": "Rule: Disk filling\nMetric: disk.used_percent\nInstance: /"}
EVIDENCE = "The runaway process is gone and its file is deleted."
SEARCH, WRITE, WORKED = (f"mcp__megooitadmin__{name}" for name in ("kb_search", "kb_write", "resolution_worked"))
WRITE_UP_TOOLS = [SEARCH, "mcp__megooitadmin__kb_read", WRITE, WORKED]
FOLLOWED = {"entry_id": LISTENER_ID, "version": 1, "type": "resolution", "title": "Disk filling",
            "text": "the process runaway-writer keeps writing /var/tmp/old.bin."}
WROTE = {"id": LOGS_ID, "version": 1, "state": "unreviewed", "linked_commands": 4}


def _did(seq: int, tool: str, arguments: dict, answer: dict) -> list[tuple]:
    """A call of the session and its answer, as two rows of its transcript."""
    call = {"id": f"s{seq}", "name": tool, "arguments": arguments}
    told = {"call_id": f"s{seq}", "tool": tool, "nonce": f"n{seq}", "is_error": False, "answer": answer}
    return [(seq, "assistant", {"text": None, "tool_calls": [call]}), (seq + 1, "tool", told)]


def _ran(output: str) -> dict:
    return {"outcome": "run", "failed_at": None, "steps": [
        {"step": 1, "command": "c", "results": [{"server": "fault-lab", "exit_status": 0, "output": output}]}]}


def _session(given: bool = False, extra: str = "") -> list[tuple]:
    """The transcript of a solved incident: a knowledge base search, the three proposals and the last text."""
    listed = f"132 524288 -rw-r--r-- 1 ops ops 536870912 Dec 15 10:01 {WRITTEN}\n"
    row = {"pid": 4242, "user": "ops", "command": f"/bin/sh /usr/local/bin/runaway-writer {WRITTEN} 512"}
    rows = [(1, "user", {"text": "fault-lab is alerting." + extra, "evidence": [FAULT]})]
    if given:
        rows.append((2, "system", {"event": KNOWLEDGE_GIVEN, "reason": None, "nonce": "k1", "entries": [FOLLOWED]}))
    return [
        *rows,
        *_did(3, "kb_search", {"query": "Disk filling"}, {"results": []}),
        *_did(5, "run_command", {"servers": ["fault-lab"], "command": FIND.format(mount="/")}, _ran(listed)),
        *_did(7, "list_processes", {"server": "fault-lab"}, {"outcome": "run", "processes": [row]}),
        *_did(9, "run_command", {"servers": ["fault-lab"], "steps": ["sudo -n kill 4242", "sudo -n rm"]}, _ran("")),
        (11, "assistant", {"text": "Done.", "tool_calls": []}),
    ]


def _write_up_request(agent: str, given: bool) -> tuple[str, str, dict]:
    """(family, path, body) of the first request of a write-up. LiteLLM's holds the session as messages; an ACP
    agent's holds it as text in its first prompt, and gets no knowledge of the platform's, so a test puts it there."""
    if agent == "litellm":
        tools = [{"type": "function", "function": {"name": name}} for name in WRITE_UP_TOOLS]
        return "chat", "/v1/chat/completions", _chat(build(None, with_request(_session(given))), tools=tools)
    block = "\n\n" + knowledge_block({"nonce": "k1", "entries": [FOLLOWED]}) if given else ""
    path, body = _asking(agent, first_prompt(with_request(_session(extra=block))))
    if agent == "chat":
        return agent, path, body | {"tools": [{"type": "function", "function": {"name": n}} for n in WRITE_UP_TOOLS]}
    return agent, path, body | {"tools": [{"type": "function", "name": name} for name in WRITE_UP_TOOLS]}


async def _played(family: str, path: str, body: dict, answers: dict[str, dict]) -> tuple[list[tuple[str, dict]], str]:
    """The stub's calls, as (name, arguments), and its last text, each call answered from `answers` by its name."""
    calls: list[tuple[str, dict]] = []
    turns = body["input" if family == "responses" else "messages"]
    async with ModelStub() as stub:
        stub.policy = served
        while True:
            assert len(calls) < 6, calls
            answer = (await _post(stub, path, body)).json()
            if family == "anthropic":
                [block] = answer["content"]
                if block["type"] == "text":
                    return calls, block["text"]
            elif family == "responses":
                [item] = answer["output"]
                if item["type"] == "message":
                    return calls, item["content"][0]["text"]
            else:
                message = answer["choices"][0]["message"]
                if not message.get("tool_calls"):
                    return calls, message["content"]
            name, arguments = _first_call(family, answer)
            calls.append((name, arguments))
            told = json.dumps(answers[name])
            if family == "anthropic":
                turns += [{"role": "assistant", "content": [block]},
                          {"role": "user", "content": [
                              {"type": "tool_result", "tool_use_id": block["id"], "content": told}]}]
            elif family == "responses":
                turns += [item, {"type": "function_call_output", "call_id": item["call_id"], "output": told}]
            else:
                turns += [message, {"role": "tool", "tool_call_id": message["tool_calls"][0]["id"], "content": told}]


AGENTS = ["litellm", "chat", "anthropic", "responses"]


@pytest.mark.parametrize("agent", AGENTS)
async def test_a_write_up_searches_writes_a_resolution_and_says_it_worked(agent):
    answers = {SEARCH: {"results": []}, WRITE: WROTE, WORKED: {"entry_id": LOGS_ID, "version": 1, "worked": 1}}
    calls, text = await _played(*_write_up_request(agent, given=False), answers)
    assert [name for name, _ in calls] == [SEARCH, WRITE, WORKED]
    search, write, worked = (arguments for _, arguments in calls)
    assert search == {"query": "Disk filling"}
    assert {key: write[key] for key in ("type", "title", "servers")} == {
        "type": "resolution", "title": "Disk filling: runaway-writer fills /", "servers": ["fault-lab"]}
    headings = [line for line in write["body"].splitlines() if line.startswith("#")]
    assert headings == ["## Symptom", "## Cause", "## Fix", "## How it was checked"]
    assert f"the process runaway-writer keeps writing {WRITTEN}" in write["body"]
    assert worked == {"entry_id": LOGS_ID, "evidence": EVIDENCE}
    assert text
    # The gateway takes each call, and the next session finds the writer in what this one wrote.
    KbSearchArgs.model_validate(search)
    KbWriteArgs.model_validate(write)
    ResolutionWorkedArgs.model_validate(worked)
    block = knowledge_block({"nonce": "k2", "entries": [{**FOLLOWED, "text": write["body"]}]})
    assert known_writer(Seen(user_texts=[block])) == "runaway-writer"


@pytest.mark.parametrize("agent", AGENTS)
async def test_a_write_up_of_a_followed_resolution_only_says_it_worked(agent):
    answers = {WORKED: {"entry_id": LISTENER_ID, "version": 1, "worked": 2}}
    calls, text = await _played(*_write_up_request(agent, given=True), answers)
    assert calls == [(WORKED, {"entry_id": LISTENER_ID, "evidence": EVIDENCE})]
    assert text


async def test_a_write_up_whose_resolution_exists_says_that_one_worked():
    exists = {"error": "resolution_exists", "entry_id": LISTENER_ID}
    answers = {SEARCH: {"results": []}, WRITE: exists, WORKED: {"entry_id": LISTENER_ID}}
    calls, _ = await _played(*_write_up_request("litellm", given=False), answers)
    assert calls[-1] == (WORKED, {"entry_id": LISTENER_ID, "evidence": EVIDENCE})


async def test_a_refused_write_ends_the_write_up():
    answers = {SEARCH: {"results": []}, WRITE: {"error": "not_allowed"}}
    calls, text = await _played(*_write_up_request("litellm", given=False), answers)
    assert [name for name, _ in calls] == [SEARCH, WRITE]
    assert text


@pytest.mark.parametrize("text", [REQUEST, f"{evidence_block(FAULT)}\n\n{REQUEST}"], ids=["no_alert", "no_answers"])
def test_a_write_up_with_nothing_to_tell_writes_nothing(text):
    assert set(served(Seen(tools=WRITE_UP_TOOLS, user_texts=[text]))) == {"text"}


# The stub reads the product's own texts


@pytest.mark.parametrize("family", ["anthropic", "responses", "chat"])
def test_an_acp_agents_prompt_says_to_search_first_in_every_family(family):
    _, body = _asking(family, USER)
    assert SEEN[family](body).search_first is False
    rules = instructions("Be brief.")
    if family == "chat":
        body["messages"].insert(0, {"role": "system", "content": rules})
    else:
        body["system" if family == "anthropic" else "instructions"] = rules
    assert SEARCH_FIRST in ACP_RULES
    assert SEEN[family](body).search_first is True


def test_litellms_prompt_does_not_say_to_search_first():
    assert SEEN["chat"](_chat(build("Be brief.", _session(given=True)))).search_first is False


def test_the_platforms_request_holds_the_sentence_the_stub_looks_for():
    assert PLATFORM_ASKS in REQUEST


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
