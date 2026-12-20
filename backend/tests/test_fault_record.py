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
