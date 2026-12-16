"""ACP session updates become the driver's events: message pieces are shown, the message up to a group of tool calls
becomes an assistant row when the first of those calls ends, each ended call becomes a tool row, and the end of the
prompt closes the turn with a row that has no tool call. Results and arguments are cut at 32 KiB, and the turn's two
tokens never reach an event."""

import json
import re

from app.agents.acp_events import (
    CUT_MARK,
    MAX_BYTES,
    REMOVED,
    Assembler,
    MessagePiece,
    ToolFinished,
    ToolReported,
)
from app.agents.driver import AgentSaid, AgentWriting, ToolAnswered, ToolCallAsked


def _feed(assembler: Assembler, *updates) -> list:
    events: list = []
    for update in updates:
        events.extend(assembler.feed(update))
    return events


def _said(text, *calls) -> AgentSaid:
    return AgentSaid(text, tuple(calls), 0, 0, None)


def _answered(event, call_id: str, tool: str, is_error: bool, answer) -> None:
    assert isinstance(event, ToolAnswered)
    assert (event.call_id, event.tool, event.is_error, event.answer, event.tool_call_id) == (
        call_id,
        tool,
        is_error,
        answer,
        None,
    )
    assert re.fullmatch(r"[0-9a-f]{16}", event.nonce)


def test_pieces_are_shown_and_the_reply_closes_the_turn():
    assembler = Assembler([])

    events = _feed(assembler, MessagePiece("Hello"), MessagePiece(" there"))

    assert events == [AgentWriting("Hello"), AgentWriting(" there")]
    assert assembler.close() == [_said("Hello there")]


def test_the_message_up_to_a_tool_call_becomes_a_row_when_the_call_ends():
    assembler = Assembler([])

    events = _feed(
        assembler,
        MessagePiece("Looking."),
        ToolReported("c1", "list_servers", {}),
        ToolFinished("c1", False, {"servers": []}),
    )

    assert events[:2] == [AgentWriting("Looking."), _said("Looking.", ToolCallAsked("c1", "list_servers", {}))]
    assert len(events) == 3
    _answered(events[2], "c1", "list_servers", False, {"servers": []})


def test_two_calls_in_one_group_make_one_row():
    assembler = Assembler([])

    events = _feed(
        assembler,
        ToolReported("a", "list_servers", {}),
        ToolReported("b", "list_secrets", {"server": "web-1"}),
        ToolFinished("a", False, ["web-1"]),
        ToolFinished("b", False, []),
    )

    assert events[0] == _said(
        None, ToolCallAsked("a", "list_servers", {}), ToolCallAsked("b", "list_secrets", {"server": "web-1"})
    )
    assert len(events) == 3
    _answered(events[1], "a", "list_servers", False, ["web-1"])
    _answered(events[2], "b", "list_secrets", False, [])
    assert events[1].nonce != events[2].nonce


def test_a_failed_call_is_an_error():
    assembler = Assembler([])

    events = _feed(assembler, ToolReported("c1", "run_command", {}), ToolFinished("c1", True, {"error": "refused"}))

    _answered(events[1], "c1", "run_command", True, {"error": "refused"})


def test_an_update_that_names_the_input_later_fills_the_call():
    assembler = Assembler([])

    events = _feed(
        assembler,
        ToolReported("c1", "run_command", None),
        ToolReported("c1", None, {"command": "uptime"}),
        ToolFinished("c1", False, {"state": "proposed"}),
    )

    assert events[0] == _said(None, ToolCallAsked("c1", "run_command", {"command": "uptime"}))
    _answered(events[1], "c1", "run_command", False, {"state": "proposed"})


def test_a_finish_for_an_unknown_call_is_reported_first():
    assembler = Assembler([])

    events = _feed(assembler, MessagePiece("Hm."), ToolFinished("x", False, "done"))

    assert events[1] == _said("Hm.", ToolCallAsked("x", "unknown", None))
    _answered(events[2], "x", "unknown", False, "done")


def test_close_after_an_unanswered_call_adds_an_empty_closing_row():
    assembler = Assembler([])

    assert _feed(assembler, ToolReported("c1", "list_servers", {})) == []
    assert assembler.close() == [_said(None, ToolCallAsked("c1", "list_servers", {})), _said(None)]


def test_close_with_nothing_said_gives_an_empty_row():
    assert Assembler([]).close() == [_said(None)]


def test_abandon_keeps_only_a_group_with_calls():
    bare = Assembler([])
    _feed(bare, MessagePiece("Thinking about it"))
    assert bare.abandon() == []

    called = Assembler([])
    _feed(called, MessagePiece("Checking."), ToolReported("c1", "run_command", {"command": "uptime"}))
    assert called.abandon() == [_said("Checking.", ToolCallAsked("c1", "run_command", {"command": "uptime"}))]

    answered = Assembler([])
    _feed(answered, ToolReported("c1", "list_servers", {}), ToolFinished("c1", False, []), MessagePiece("Then"))
    assert answered.abandon() == []


def test_results_and_arguments_are_cut_at_32_kib():
    assembler = Assembler([])
    big = "x" * (40 * 1024)

    events = _feed(
        assembler,
        ToolReported("c1", "run_command", {"command": big}),
        ToolFinished("c1", False, {"output": big}),
    )

    assert events[0] == _said(None, ToolCallAsked("c1", "run_command", None))
    answer = events[1].answer
    assert isinstance(answer, str)
    assert answer.endswith(CUT_MARK)
    assert len(answer.removesuffix(CUT_MARK).encode()) <= MAX_BYTES
    assert answer.startswith('{"output": "xxx')


def test_the_turns_tokens_are_removed_everywhere():
    assembler = Assembler(["tok-a", "tok-b"])

    events = _feed(
        assembler,
        MessagePiece("I hold tok-a"),
        ToolReported("c1", "run_command", {"env": {"T": "tok-b"}, "args": ["x", "tok-a"], "tok-a": 1}),
        ToolFinished("c1", False, {"seen": ["tok-b", "tok-a and tok-b"]}),
    )

    assert events[0] == AgentWriting("I hold ")  # a token at the end is held until more text comes
    assert events[1] == _said(
        f"I hold {REMOVED}",
        ToolCallAsked("c1", "run_command", {"env": {"T": REMOVED}, "args": ["x", REMOVED], REMOVED: 1}),
    )
    assert events[2].answer == {"seen": [REMOVED, f"{REMOVED} and {REMOVED}"]}
    dumped = json.dumps([repr(event) for event in events])
    assert "tok-a" not in dumped and "tok-b" not in dumped


def test_a_token_split_across_pieces_is_never_shown():
    assembler = Assembler(["tok-a"])

    events = _feed(assembler, MessagePiece("I hold tok-"), MessagePiece("a."), MessagePiece(" Then tok"))
    shown = "".join(event.text for event in events)

    assert "tok-a" not in shown
    assert shown == f"I hold {REMOVED}. Then"
    assert assembler.close() == [_said(f"I hold {REMOVED}. Then tok")]


def test_a_piece_without_a_token_is_shown_whole_when_there_are_none():
    assembler = Assembler([])

    assert _feed(assembler, MessagePiece("tok-")) == [AgentWriting("tok-")]


def test_a_second_finish_of_a_call_is_ignored():
    assembler = Assembler([])
    _feed(assembler, ToolReported("c1", "list_servers", {}), ToolFinished("c1", False, []))

    assert assembler.feed(ToolFinished("c1", True, {"error": "again"})) == []


def test_arguments_returns_what_was_reported():
    assembler = Assembler([])
    _feed(assembler, ToolReported("c1", "run_command", None), ToolReported("c1", None, {"command": "uptime"}))

    assert assembler.arguments("c1") == {"command": "uptime"}
    assert assembler.arguments("other") is None
