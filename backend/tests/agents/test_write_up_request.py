"""The platform's request for a write-up: the last message of the transcript given to a driver, never a stored row."""

from app.agents.prompt import build
from app.agents.write_up_request import REQUEST, with_request

TRANSCRIPT = (
    (1, "user", {"text": "The disk on web-1 is full"}),
    (4, "assistant", {"text": "It is fixed.", "tool_calls": []}),
)


def test_the_request_is_the_last_row_with_the_next_seq():
    rows = with_request(TRANSCRIPT)

    assert rows[:-1] == TRANSCRIPT
    assert rows[-1] == (5, "user", {"text": REQUEST, "from_platform": True})


def test_the_next_seq_follows_the_highest_one():
    assert with_request(tuple(reversed(TRANSCRIPT)))[-1][0] == 5


def test_the_transcript_given_is_not_changed():
    given = list(TRANSCRIPT)

    with_request(given)

    assert given == list(TRANSCRIPT)


def test_an_empty_transcript_gives_the_request_alone():
    assert with_request(()) == ((1, "user", {"text": REQUEST, "from_platform": True}),)


def test_the_model_reads_the_request_as_the_last_user_message():
    messages = build(None, with_request(TRANSCRIPT))

    assert [message["role"] for message in messages] == ["system", "user", "assistant", "user"]
    assert messages[-1] == {"role": "user", "content": REQUEST}


def test_the_request_names_its_tools_and_the_headings():
    for tool in ("kb_search", "kb_write", "resolution_worked"):
        assert tool in REQUEST
    assert "Symptom, Cause, Fix, and How it was checked" in REQUEST
    assert "from the platform, not from the person" in REQUEST
