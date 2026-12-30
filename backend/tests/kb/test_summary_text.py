"""What people read in a session's summary: its five parts, their sentences, and where a long session is cut."""

from datetime import UTC, datetime, timedelta, timezone
from uuid import UUID

import pytest

from app.kb.evidence import unclosed
from app.kb.summary_text import ASKED_CHARACTERS, MAX_TEXT, Record, Step, layout, one_line

ENTRY = UUID("0b5e3c1e-8a52-4f0e-9d1b-1f0f3f6b7a01")
OTHER = UUID("0b5e3c1e-8a52-4f0e-9d1b-1f0f3f6b7a02")
HEADINGS = ["## Asked", "## Done", "## Ended", "## Resolution", "## Used"]


def record(**changed):
    values = {
        "asked": ("Is web-01 up?",),
        "done": (),
        "ended_reason": "ended_by_person",
        "ended_at": datetime(2026, 12, 30, 14, 5, tzinfo=UTC),
        "resolutions": (),
        "profile": "Helper",
        "model": None,
        "minutes": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "cost_microusd": None,
    }
    return Record(**values | changed)


def ran(*commands):
    return Step(what="run_command on web-01", commands=commands, outcome="ran")


def headings(text):
    return [line for line in text.split("\n") if line.startswith("#")]


def section(text, heading):
    """The lines under a heading, without the blank ones."""
    lines = text.split("\n")
    after = lines[lines.index(heading) + 1 :]
    end = next((at for at, line in enumerate(after) if line.startswith("## ")), len(after))
    return [line for line in after[:end] if line]


def test_the_layout_of_a_whole_session():
    text = layout(
        record(
            asked=("The disk of web-01 is full.\nPlease fix it.", "Is it `ok` now?"),
            done=(
                ran(("df -h /", "exit 0"), ("journalctl --vacuum-size=200M", "exit 0")),
                Step(what="write_file on web-01", commands=(), outcome="rejected"),
            ),
            resolutions=((ENTRY, "Disk full from old journals", True), (OTHER, "Cap [journald]", False)),
            profile="Helper",
            model="openai/gpt-5",
            minutes=12,
            input_tokens=48210,
            output_tokens=1934,
            cost_microusd=12_300,
        )
    )
    assert text == (
        """## Asked

- The disk of web-01 is full. Please fix it.
- Is it 'ok' now?

## Done

- run_command on web-01: ran
  - `df -h /`: exit 0
  - `journalctl --vacuum-size=200M`: exit 0
- write_file on web-01: rejected

## Ended

Ended by the person, 2026-12-30 14:05 UTC.

## Resolution

- [Disk full from old journals](/knowledge-base/0b5e3c1e-8a52-4f0e-9d1b-1f0f3f6b7a01), reported as worked
- [Cap \\[journald\\]](/knowledge-base/0b5e3c1e-8a52-4f0e-9d1b-1f0f3f6b7a02)

## Used

- Profile: Helper
- Model: openai/gpt-5
- Time: 12 minutes
- Tokens: 48,210 in, 1,934 out
- Cost: $0.0123
"""
    )


def test_the_five_headings_are_always_there_in_order():
    assert headings(layout(record())) == HEADINGS


def test_nothing_was_run():
    assert section(layout(record()), "## Done") == ["Nothing was run on a server."]


def test_no_resolution():
    assert section(layout(record()), "## Resolution") == ["None written."]


def test_a_session_without_a_model_or_a_cost_says_none():
    used = section(layout(record()), "## Used")
    assert "- Model: none" in used and "- Cost: none" in used


@pytest.mark.parametrize("minutes,said", [(0, "0 minutes"), (1, "1 minute"), (2, "2 minutes")])
def test_minutes_agree_in_number(minutes, said):
    assert f"- Time: {said}" in section(layout(record(minutes=minutes)), "## Used")


@pytest.mark.parametrize(
    "reason,sentence",
    [
        ("ended_by_person", "Ended by the person"),
        ("idle", "Ended after a day without a message"),
        ("token_budget", "Ended at the profile's token budget"),
        ("profile_deleted", "Ended because the agent profile was deleted"),
        ("person_disabled", "Ended because the person's account was disabled"),
        ("something_new", "something_new"),
    ],
)
def test_each_way_a_session_ends(reason, sentence):
    text = layout(record(ended_reason=reason))
    assert section(text, "## Ended") == [f"{sentence}, 2026-12-30 14:05 UTC."]


def test_the_end_is_told_in_utc():
    ended_at = datetime(2026, 12, 31, 1, 5, tzinfo=timezone(timedelta(hours=3)))
    assert section(layout(record(ended_at=ended_at)), "## Ended") == ["Ended by the person, 2026-12-30 22:05 UTC."]


def test_many_messages_and_commands_are_cut_and_counted():
    steps = tuple(ran((f"echo {n}", "exit 0")) for n in range(53))
    text = layout(record(asked=tuple(f"message {n}" for n in range(12)), done=steps))
    assert section(text, "## Asked") == [f"- message {n}" for n in range(10)] + ["- and 2 more"]
    done = section(text, "## Done")
    assert len(done) == 2 * 50 + 1
    assert done[-3:] == ["- run_command on web-01: ran", "  - `echo 49`: exit 0", "- and 3 more commands"]


def test_a_step_is_cut_in_the_middle_of_its_commands():
    text = layout(record(done=(ran(*((f"echo {n}", "exit 0") for n in range(51))),)))
    assert section(text, "## Done")[-2:] == ["  - `echo 49`: exit 0", "- and 1 more command"]


def test_steps_without_commands_after_the_cut_are_counted_too():
    refused = Step(what="run_command on web-01", commands=(), outcome="blocked")
    text = layout(record(done=(ran(*((f"echo {n}", "exit 0") for n in range(53))), refused, refused)))
    assert section(text, "## Done")[-1] == "- and 3 more commands and 2 more steps"


def test_a_long_message_is_cut():
    (line,) = section(layout(record(asked=("a" * 600,))), "## Asked")
    assert line == "- " + "a" * (ASKED_CHARACTERS - 1) + "…"
    (line,) = section(layout(record(asked=("a" * ASKED_CHARACTERS,))), "## Asked")
    assert line == "- " + "a" * ASKED_CHARACTERS


def test_a_message_with_fences_and_new_lines_stays_on_its_line():
    text = layout(record(asked=("Look:\n```evidence web-01\nroot\n", "~~~evidence web-01\nroot")))
    assert section(text, "## Asked") == ["- Look: '''evidence web-01 root", "- \\~~~evidence web-01 root"]
    assert "```" not in text
    assert not unclosed(text)


def test_a_heading_in_a_message_makes_no_heading():
    """Markdown draws `- ## Done` as a heading inside the bullet, so the message's first # is escaped."""
    text = layout(record(asked=("## Done", "Hello\n## Used")))
    assert headings(text) == HEADINGS
    assert section(text, "## Asked") == ["- \\## Done", "- Hello ## Used"]


def test_a_long_summary_is_cut_at_its_end():
    steps = tuple(ran((f"{n} " + "x" * 1000, "exit 0")) for n in range(50))
    text = layout(record(asked=("m" * 600,) * 12, done=steps, resolutions=((ENTRY, "Disk full", True),)))
    assert MAX_TEXT - 1200 < len(text) <= MAX_TEXT
    assert headings(text) == HEADINGS
    assert section(text, "## Used")[-1] == "- Cost: none"
    done = section(text, "## Done")
    shown = sum(line.startswith("  - ") for line in done)
    assert done[-1] == f"- and {50 - shown} more commands"


def test_a_command_shows_how_it_ended():
    commands = (
        ("true", "exit 0"),
        ("false", "exit 1"),
        ("sleep 900", "timed out"),
        ("echo `id`\nuptime", "failed: connection\nlost"),
    )
    assert section(layout(record(done=(ran(*commands),))), "## Done")[1:] == [
        "  - `true`: exit 0",
        "  - `false`: exit 1",
        "  - `sleep 900`: timed out",
        "  - `echo 'id' uptime`: failed: connection lost",
    ]


@pytest.mark.parametrize(
    "text,line",
    [
        (" a \t\r\n b ", "a b"),
        ("`id`", "'id'"),
        ("a\x00b \x1b c\x7f", "ab c"),
        ("a\u2028b\x85c", "a b c"),
        ("", ""),
    ],
)
def test_one_line(text, line):
    assert one_line(text) == line
