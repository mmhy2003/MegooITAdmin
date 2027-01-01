"""The command behind make reindex. A stand-in plays the indexer: it changes the row of the request while the command
sleeps, so no test waits for real."""

import io
import json
import sys

import pytest
from approvals_helpers import as_role
from indexer_helpers import requests

from app.search import cli
from app.search.indexes import INDEXES

PROGRESS = (
    "UPDATE search_rebuilds SET state = :state, progress = CAST(:progress AS jsonb), error = :error"
    " WHERE reason = :reason"
)


class StandIn:
    """Each sleep of the command moves the clock on and does the next change, then no more."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []
        self.changes: list[tuple[str, dict, str | None]] = []
        self.earlier: list[tuple[str, dict, str | None]] = []  # of an earlier rebuild, before those of the request

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds
        reason, changes = ("first_start", self.earlier) if self.earlier else ("command", self.changes)
        if changes:
            state, progress, error = changes.pop(0)
            await as_role(
                PROGRESS, {"state": state, "progress": json.dumps(progress), "error": error, "reason": reason}
            )


@pytest.fixture
async def indexer(database_at_head, monkeypatch):
    await as_role("DELETE FROM search_rebuilds")
    stand_in = StandIn()
    monkeypatch.setattr(cli, "sleep", stand_in.sleep)
    monkeypatch.setattr(cli, "monotonic", lambda: stand_in.now)
    return stand_in


async def test_a_rebuild_shows_each_count_that_changes_and_succeeds(indexer, capsys):
    indexer.changes = [
        ("waiting", {}, None),
        ("running", {"servers": [0, 120], "kb": [0, 2]}, None),
        ("running", {"servers": [40, 120], "kb": [0, 2]}, None),
        ("running", {"servers": [40, 120], "kb": [0, 2]}, None),
        ("done", {"servers": [120, 120], "kb": [2, 2]}, None),
    ]

    assert await cli.reindex() == 0

    captured = capsys.readouterr()
    assert captured.out.splitlines() == [
        "Waiting for the indexer...",
        "servers: 0 of 120",
        "kb: 0 of 2",
        "servers: 40 of 120",
        "servers: 120 of 120",
        "kb: 2 of 2",
        "Rebuilt 7 indexes.",
    ]
    assert captured.err == ""
    assert indexer.slept == [1.0] * 5
    [request] = await requests()
    assert (request.asked_by, request.reason, request.indexes) == ("cli", "command", list(INDEXES))


async def test_a_failed_rebuild_gives_its_code_and_fails(indexer, capsys):
    indexer.changes = [("running", {"servers": [0, 3]}, None), ("failed", {"servers": [0, 3]}, "vault_unavailable")]

    assert await cli.reindex() == 1

    captured = capsys.readouterr()
    assert captured.out.splitlines() == ["Waiting for the indexer...", "servers: 0 of 3"]
    assert captured.err == "The rebuild failed: vault_unavailable\n"


async def test_a_request_nobody_takes_within_60_seconds_fails_and_stays(indexer, capsys):
    assert await cli.reindex() == 1

    assert sum(indexer.slept) == 60
    captured = capsys.readouterr()
    assert captured.out == "Waiting for the indexer...\n"
    assert captured.err.splitlines() == [
        "The indexer did not take the request. Is it running? See make logs.",
        "The request stays: the indexer rebuilds once it runs.",
    ]
    [request] = await requests()
    assert request.state == "waiting"


async def test_a_long_rebuild_that_begins_again_has_another_60_seconds(indexer, capsys):
    """An indexer that restarts puts the request back to waiting, and takes it again."""
    running = ("running", {"servers": [40, 120]}, None)
    indexer.changes = [running] * 90 + [("waiting", {}, None)] * 30 + [running, ("done", {"servers": [120, 120]}, None)]

    assert await cli.reindex() == 0

    assert capsys.readouterr().out.splitlines()[-1] == "Rebuilt 7 indexes."


async def an_earlier_rebuild_runs() -> None:
    await as_role(
        "INSERT INTO search_rebuilds (asked_by, reason, indexes, state, progress)"
        " VALUES ('indexer', 'first_start', ARRAY['servers'], 'running', '{\"servers\": [0, 90]}')"
    )


async def test_a_request_waits_for_an_earlier_rebuild_that_goes_on(indexer, capsys):
    await an_earlier_rebuild_runs()
    indexer.earlier = [("running", {"servers": [second // 30, 90]}, None) for second in range(150)]
    indexer.earlier.append(("done", {"servers": [90, 90]}, None))
    indexer.changes = [("waiting", {}, None)] * 30 + [("done", {"servers": [120, 120]}, None)]

    assert await cli.reindex() == 0

    captured = capsys.readouterr()
    assert captured.out.splitlines() == [
        "Waiting for the indexer...",
        "An earlier rebuild is still going on. This one begins after it.",
        "servers: 120 of 120",
        "Rebuilt 7 indexes.",
    ]
    assert captured.err == ""


async def test_an_earlier_rebuild_that_stands_still_for_60_seconds_ends_the_wait(indexer, capsys):
    """An indexer that was stopped leaves its rebuild running, so the command must not wait for it without end."""
    await an_earlier_rebuild_runs()
    indexer.earlier = [("running", {"servers": [40, 90]}, None)]

    assert await cli.reindex() == 1

    assert sum(indexer.slept) == 61
    assert capsys.readouterr().err.splitlines() == [
        "An earlier rebuild has not moved on for 60 seconds. Is the indexer running? See make logs.",
        "The request stays: the indexer rebuilds once it runs.",
    ]


async def test_each_line_is_shown_at_once(indexer, monkeypatch):
    """make reindex runs without a terminal, where Python would keep the lines until the end."""
    shown = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(shown))
    seen = []

    async def sleep(seconds: float) -> None:
        seen.append(shown.getvalue().decode().splitlines())
        await indexer.sleep(seconds)

    monkeypatch.setattr(cli, "sleep", sleep)
    indexer.changes = [("running", {"servers": [0, 3]}, None), ("done", {"servers": [3, 3]}, None)]

    assert await cli.reindex() == 0

    assert seen == [["Waiting for the indexer..."], ["Waiting for the indexer...", "servers: 0 of 3"]]


def test_main_runs_reindex_and_returns_its_status(monkeypatch):
    async def reindex() -> int:
        return 1

    monkeypatch.setattr(cli, "reindex", reindex)
    assert cli.main(["reindex"]) == 1
