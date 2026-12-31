"""The transcript's turn rules: which turn is owed, whether it started or a stop was asked, and the session's totals."""

from types import SimpleNamespace

import pytest

from app.agents.transcript import TurnState, is_turn_end, totals, turn_state

USER = (1, "user", {"text": "Check the disk on web-1"})
ASKED = (2, "assistant", {"text": None, "tool_calls": [{"id": "c1", "name": "list_servers", "arguments": {}}]})
ANSWERED = (3, "tool", {"call_id": "c1", "tool": "list_servers", "is_error": False, "answer": [], "nonce": "ab"})
REPLIED = (4, "assistant", {"text": "The disk is fine.", "tool_calls": []})


def note(seq: int, event: str) -> tuple[int, str, dict]:
    return (seq, "system", {"event": event})


def test_no_rows_owe_nothing():
    assert turn_state([]) == TurnState(owed=False, started=False, stop_requested=False, last_user_seq=None)


def test_a_message_alone_is_owed_and_not_started():
    assert turn_state([USER]) == TurnState(owed=True, started=False, stop_requested=False, last_user_seq=1)


def test_tool_calls_start_the_turn_and_a_reply_with_none_ends_it():
    assert turn_state([USER, ASKED]) == TurnState(owed=True, started=True, stop_requested=False, last_user_seq=1)
    assert turn_state([USER, ASKED, ANSWERED]).owed is True
    assert turn_state([USER, ASKED, ANSWERED, REPLIED]).owed is False


def test_a_reply_without_the_tool_calls_key_ends_the_turn():
    assert turn_state([USER, (2, "assistant", {"text": "Hi"})]).owed is False


def test_a_stop_request_keeps_the_turn_owed_until_it_is_stopped():
    stopping = [USER, note(2, "stop_requested")]
    assert turn_state(stopping) == TurnState(owed=True, started=False, stop_requested=True, last_user_seq=1)
    assert turn_state([*stopping, note(3, "turn_stopped")]).owed is False


@pytest.mark.parametrize("event", ["turn_failed", "limit_reached", "session_ended"])
def test_each_turn_end_note_ends_the_turn(event):
    assert is_turn_end("system", {"event": event}) is True
    assert turn_state([USER, ASKED, note(3, event)]).owed is False


def test_rows_that_are_no_turn_end():
    assert is_turn_end("system", {"event": "stop_requested"}) is False
    assert is_turn_end("assistant", ASKED[2]) is False
    assert is_turn_end("tool", ANSWERED[2]) is False
    assert is_turn_end("user", USER[2]) is False


def test_given_knowledge_neither_starts_nor_ends_the_turn():
    given = note(2, "knowledge_given")
    assert is_turn_end("system", given[2]) is False
    assert turn_state([USER, given]) == TurnState(owed=True, started=False, stop_requested=False, last_user_seq=1)
    assert turn_state([USER, given, (3, "assistant", REPLIED[2])]).owed is False


def test_a_second_message_after_an_ended_turn_is_owed_again():
    rows = [USER, ASKED, ANSWERED, REPLIED, (5, "user", {"text": "And web-2?"})]
    assert turn_state(rows) == TurnState(owed=True, started=False, stop_requested=False, last_user_seq=5)


def test_a_stop_of_an_earlier_turn_does_not_count_for_the_next():
    rows = [USER, note(2, "stop_requested"), note(3, "turn_stopped"), (4, "user", {"text": "Again"})]
    assert turn_state(rows).stop_requested is False


def test_rows_are_read_in_seq_order():
    assert turn_state([REPLIED, USER]).owed is False


def usage(input_tokens: int | None, output_tokens: int | None, cost_microusd: int | None) -> SimpleNamespace:
    return SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens, cost_microusd=cost_microusd)


def test_totals_sum_the_tokens_and_the_cost():
    rows = [usage(None, None, None), usage(100, 20, 300), usage(50, 5, None), usage(7, 1, 40)]
    assert totals(rows) == (157, 26, 340)


def test_the_cost_is_none_when_no_row_has_one():
    rows = [usage(None, None, None), usage(100, 20, None)]
    assert totals(rows) == (100, 20, None)
    assert totals([]) == (0, 0, None)
