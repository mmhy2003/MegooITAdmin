"""What a session's interaction summary says: what was asked, what was done, how it ended, the resolution and what it
used, laid out from the session's records without a model. Pure."""

import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

MAX_ASKED = 10
ASKED_CHARACTERS = 500
MAX_COMMANDS = 50
MAX_TEXT = 30_000

ENDED = {
    "ended_by_person": "Ended by the person",
    "idle": "Ended after a day without a message",
    "token_budget": "Ended at the profile's token budget",
    "profile_deleted": "Ended because the agent profile was deleted",
    "person_disabled": "Ended because the person's account was disabled",
}

_REST = 100  # characters kept free for Done's last line, which counts what was cut
_IN_A_LINK = str.maketrans({"\\": "\\\\", "[": "\\[", "]": "\\]"})


@dataclass(frozen=True)
class Step:
    what: str  # "run_command on web-01"
    commands: tuple[tuple[str, str], ...]  # (command, "exit 0" | "timed out" | "failed: <error>")
    outcome: str  # "ran" | "rejected" | "blocked" | "failed"


@dataclass(frozen=True)
class Record:
    asked: tuple[str, ...]  # the person's messages, oldest first
    done: tuple[Step, ...]
    ended_reason: str
    ended_at: datetime
    resolutions: tuple[tuple[UUID, str, bool], ...]  # (entry ID, title, whether it worked in this session)
    profile: str
    model: str | None
    minutes: int
    input_tokens: int
    output_tokens: int
    cost_microusd: int | None


def one_line(text: str) -> str:
    """The text on one line and without a backtick, so it can neither open a fence nor break a code span."""
    kept = "".join(c for c in text if c.isspace() or unicodedata.category(c) != "Cc")
    return " ".join(kept.split()).replace("`", "'")


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def _message(text: str) -> str:
    line = one_line(text)
    if len(line) > ASKED_CHARACTERS:
        line = line[: ASKED_CHARACTERS - 1] + "…"
    # Markdown reads a heading or a fence at the start of a bullet too
    return "\\" + line if line.startswith(("#", "~~~")) else line


def _asked(messages: Sequence[str]) -> str:
    lines = [f"- {_message(text)}" for text in messages[:MAX_ASKED]]
    if len(messages) > MAX_ASKED:
        lines.append(f"- and {len(messages) - MAX_ASKED} more")
    return "\n".join(lines)


def _units(steps: Sequence[Step]) -> list[tuple[str, bool]]:
    """Done's text in the parts it may be cut between, and whether each is a command. A step's own line comes with its
    first command."""
    units = []
    for step in steps:
        head = f"- {one_line(step.what)}: {one_line(step.outcome)}"
        if not step.commands:
            units.append((head, False))
        for number, (command, result) in enumerate(step.commands):
            line = f"  - `{one_line(command)}`: {one_line(result)}"
            units.append((f"{head}\n{line}" if number == 0 else line, True))
    return units


def _done(steps: Sequence[Step], room: int) -> str:
    """The first MAX_COMMANDS commands, fewer when they don't fit in `room` characters, and how much was left out."""
    if not steps:
        return "Nothing was run on a server."
    units = _units(steps)
    lines: list[str] = []
    commands, left = 0, room - _REST
    for text, is_command in units:
        left -= len(text) + 1
        if left < 0 or (is_command and commands == MAX_COMMANDS):
            break
        lines.append(text)
        commands += is_command
    cut = [is_command for _, is_command in units[len(lines) :]]
    counted = [(sum(cut), "more command"), (len(cut) - sum(cut), "more step")]
    if cut:
        lines.append("- and " + " and ".join(_count(number, noun) for number, noun in counted if number))
    return "\n".join(lines)


def _ended(reason: str, at: datetime) -> str:
    return f"{ENDED.get(reason) or one_line(reason)}, {at.astimezone(UTC):%Y-%m-%d %H:%M} UTC."


def _resolution(resolutions: Sequence[tuple[UUID, str, bool]]) -> str:
    return "\n".join(
        f"- [{one_line(title).translate(_IN_A_LINK)}](/knowledge-base/{entry_id})"
        + (", reported as worked" if worked else "")
        for entry_id, title, worked in resolutions
    ) or "None written."


def _used(record: Record) -> str:
    cost = "none" if record.cost_microusd is None else f"${record.cost_microusd / 1_000_000:.4f}"
    return "\n".join((
        f"- Profile: {one_line(record.profile)}",
        f"- Model: {one_line(record.model or 'none')}",
        f"- Time: {_count(record.minutes, 'minute')}",
        f"- Tokens: {record.input_tokens:,} in, {record.output_tokens:,} out",
        f"- Cost: {cost}",
    ))


def layout(record: Record) -> str:
    """The summary as Markdown, at most MAX_TEXT characters: a long one gives up the end of Done first."""
    before = f"## Asked\n\n{_asked(record.asked)}\n\n## Done\n\n"
    after = (
        f"\n\n## Ended\n\n{_ended(record.ended_reason, record.ended_at)}"
        f"\n\n## Resolution\n\n{_resolution(record.resolutions)}"
        f"\n\n## Used\n\n{_used(record)}\n"
    )
    done = _done(record.done, MAX_TEXT - len(before) - len(after))
    return (before + done + after)[:MAX_TEXT]
