"""query_metrics over MCP (PRD §7.1): a window, given as `last` or as `start` and `end`, read from the finest store that
still holds it, thinned to at most `max_points` points per line and summed up per line. Raw samples are written as
the owner a few minutes in the past: the raw table needs no rollup refresh to show them."""

import math
from datetime import UTC, datetime, timedelta

import pytest
from auth_helpers import events
from conftest import owner_session
from gateway_helpers import call, gateway_settings, make_inventory, mcp_client, running
from sqlalchemy import select

from app.agents.models import ToolCall
from app.gateway.dispatch import ToolRefused
from app.gateway.main import create_app
from app.gateway.tools.metrics import choose_window, months_before
from app.metrics.samples import Reading, Sample
from app.metrics.store import write_samples


@pytest.fixture
async def world(clean_auth, gateway_sessions):
    inventory = await make_inventory()
    async with running(create_app(gateway_settings(), sessions=gateway_sessions)) as url:
        yield url, inventory


async def query(world, arguments: dict, token: str | None = None):
    url, inventory = world
    async with mcp_client(url, token or inventory.owner_token) as session:
        return await call(session, "query_metrics", {"server": "web-1", **arguments})


async def write(server_id, points: list[tuple[datetime, float]], metric="cpu.used_percent", instance=""):
    samples = [
        Sample(time=time, server_id=server_id, readings=(Reading(metric=metric, instance=instance, value=value),))
        for time, value in points
    ]
    async with owner_session() as session:
        await write_samples(session, samples)
        await session.commit()


async def tool_calls() -> list[ToolCall]:
    async with owner_session() as session:
        return list((await session.scalars(select(ToolCall).order_by(ToolCall.created_at))).all())


def a_minute_ago_floored() -> datetime:
    return datetime.now(UTC).replace(second=0, microsecond=0) - timedelta(minutes=10)


def iso(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


async def test_last_30m_reads_raw(world):
    is_error, answer = await query(world, {"metrics": ["cpu.used_percent"], "last": "30m"})

    assert not is_error
    assert answer["source"] == "raw"
    assert answer["server"] == "web-1"
    end = datetime.fromisoformat(answer["end"])
    assert datetime.fromisoformat(answer["start"]) == end - timedelta(minutes=30)
    # 1800 s in 60 points is 30 s; 40 s when the window's start is not on a 10 s step, so the steps from the floored
    # start still number at most 60.
    assert answer["step_seconds"] in (30, 40)
    assert (answer["lines"], answer["truncated"]) == ([], False)


@pytest.mark.parametrize(
    ("start", "end", "source"),
    [
        (timedelta(hours=10), timedelta(hours=9), "raw"),
        (timedelta(days=3), timedelta(days=2), "1m"),
        (timedelta(days=40), timedelta(days=39), "1h"),
    ],
)
async def test_the_finest_store_that_holds_the_window(world, start, end, source):
    now = datetime.now(UTC)
    is_error, answer = await query(
        world, {"metrics": ["cpu.used_percent"], "start": iso(now - start), "end": iso(now - end)}
    )

    assert not is_error
    assert answer["source"] == source


async def test_a_window_older_than_13_months_is_refused(world):
    now = datetime.now(UTC)
    start = months_before(now, 14)

    is_error, answer = await query(
        world, {"metrics": ["cpu.used_percent"], "start": iso(start), "end": iso(start + timedelta(days=1))}
    )

    assert (is_error, answer) == (True, {"error": "window_too_old"})
    [row] = await tool_calls()
    assert (row.state, row.detail) == ("failed", "window_too_old")


async def test_max_points_thins_the_points(world):
    _, inventory = world
    now = datetime.now(UTC)
    await write(inventory.staging.id, [(now - timedelta(seconds=10 * i + 1), float(i)) for i in range(360)])

    _, answer = await query(world, {"metrics": ["cpu.used_percent"], "last": "1h", "max_points": 10})

    [line] = answer["lines"]
    assert 0 < len(line["time"]) <= 10
    assert len(line["avg_points"]) == len(line["time"])
    assert answer["step_seconds"] % 10 == 0


async def test_max_points_defaults_to_60(world):
    _, inventory = world
    now = datetime.now(UTC)
    await write(inventory.staging.id, [(now - timedelta(seconds=10 * i + 1), float(i)) for i in range(360)])

    _, answer = await query(world, {"metrics": ["cpu.used_percent"], "last": "1h"})

    [line] = answer["lines"]
    assert 0 < len(line["time"]) <= 60
    assert answer["step_seconds"] % 10 == 0


async def test_each_line_is_summed_up(world):
    _, inventory = world
    base = a_minute_ago_floored()
    # Two samples in the first 10 s step, one in the second: a weighted average is (10 + 20 + 60) / 3 = 30, not the
    # average of the steps (15 + 60) / 2.
    await write(
        inventory.staging.id,
        [(base + timedelta(seconds=1), 10.0), (base + timedelta(seconds=2), 20.0), (base + timedelta(seconds=11), 60.0)],
    )

    is_error, answer = await query(
        world, {"metrics": ["cpu.used_percent"], "start": iso(base), "end": iso(base + timedelta(minutes=5))}
    )

    assert not is_error
    assert (answer["source"], answer["step_seconds"]) == ("raw", 10)
    assert (answer["start"], answer["end"]) == (iso(base), iso(base + timedelta(minutes=5)))
    assert answer["lines"] == [
        {
            "metric": "cpu.used_percent",
            "instance": "",
            "min": 10.0,
            "avg": 30.0,
            "max": 60.0,
            "last": 60.0,
            "time": [iso(base), iso(base + timedelta(seconds=10))],
            "avg_points": [15.0, 60.0],
        }
    ]


async def test_over_50_lines_keeps_the_first_50_and_says_truncated(world):
    _, inventory = world
    sample_time = datetime.now(UTC) - timedelta(minutes=5)
    instances = [f"/mnt/d{i:02d}" for i in range(51)]
    for instance in instances:
        await write(inventory.staging.id, [(sample_time, 50.0)], metric="disk.used_percent", instance=instance)

    _, answer = await query(world, {"metrics": ["disk.used_percent"], "last": "30m"})

    assert [line["instance"] for line in answer["lines"]] == instances[:50]
    assert answer["truncated"] is True
    [event] = await events("tool_call.run")
    assert (event.result_detail["lines"], event.result_detail["truncated"]) == (50, True)


async def test_the_instance_filter_keeps_one_line(world):
    _, inventory = world
    sample_time = datetime.now(UTC) - timedelta(minutes=5)
    for instance in ("/", "/var"):
        await write(inventory.staging.id, [(sample_time, 50.0)], metric="disk.used_percent", instance=instance)

    _, answer = await query(world, {"metrics": ["disk.used_percent"], "last": "30m", "instance": "/var"})

    assert [line["instance"] for line in answer["lines"]] == ["/var"]
    assert answer["truncated"] is False


async def test_a_run_is_recorded_with_its_server_and_its_line_count(world):
    _, inventory = world
    await write(inventory.staging.id, [(datetime.now(UTC) - timedelta(minutes=5), 1.0)])

    await query(world, {"metrics": ["cpu.used_percent"], "last": "30m"})

    [row] = await tool_calls()
    assert (row.tool, row.state, row.risk_class) == ("query_metrics", "run", "platform_read")
    [event] = await events("tool_call.run")
    assert (event.target_type, event.target_id) == ("server", str(inventory.staging.id))
    assert event.result_detail["lines"] == 1


def _future(hours: int) -> str:
    return iso(datetime.now(UTC) + timedelta(hours=hours))


def _past(hours: int) -> str:
    return iso(datetime.now(UTC) - timedelta(hours=hours))


@pytest.mark.parametrize(
    "arguments",
    [
        {"last": "1h", "start": "2026-01-01T00:00:00Z"},
        {"last": "1h", "start": "2026-01-01T00:00:00Z", "end": "2026-01-01T01:00:00Z"},
        {"start": "2026-01-01T01:00:00Z", "end": "2026-01-01T00:00:00Z"},
        {"start": "2026-01-01T01:00:00Z", "end": "2026-01-01T01:00:00Z"},
        {"start": "2026-01-01T00:00:00Z"},
        {},
        {"last": "0m"},
        {"last": "1w"},
        {"last": "1h", "max_points": 0},
        {"last": "1h", "max_points": 361},
        {"start": "2026-01-01T00:00:00", "end": "2026-01-01T01:00:00"},
    ],
)
async def test_invalid_arguments(world, arguments):
    is_error, answer = await query(world, {"metrics": ["cpu.used_percent"], **arguments})

    assert (is_error, answer) == (True, {"error": "invalid_arguments"})


async def test_an_end_in_the_future_is_invalid(world):
    is_error, answer = await query(world, {"metrics": ["cpu.used_percent"], "start": _past(1), "end": _future(1)})

    assert (is_error, answer) == (True, {"error": "invalid_arguments"})
    [row] = await tool_calls()
    assert (row.state, row.detail) == ("failed", "invalid_arguments")


async def test_an_unknown_metric_is_named(world):
    is_error, answer = await query(world, {"metrics": ["cpu.used_percent", "cpu.bogus"], "last": "1h"})

    assert (is_error, answer) == (True, {"error": "unknown_metric"})
    [row] = await tool_calls()
    assert (row.state, row.detail) == ("failed", "unknown_metric")
    [event] = await events("tool_call.failed")
    assert event.result_detail["reason"] == "unknown_metric"


async def test_too_many_metrics_are_invalid_not_unknown(world):
    is_error, answer = await query(world, {"metrics": ["cpu.used_percent"] * 17, "last": "1h"})

    assert (is_error, answer) == (True, {"error": "invalid_arguments"})


async def test_a_hidden_server_is_not_found_and_recorded_blocked(world):
    _, inventory = world

    is_error, answer = await query(
        world, {"server": "db-1", "metrics": ["cpu.used_percent"], "last": "1h"}, token=inventory.admin_token
    )

    assert (is_error, answer) == (True, {"error": "server_not_found"})
    [row] = await tool_calls()
    assert (row.state, row.detail) == ("blocked", "not_visible")


NOW = datetime(2026, 12, 8, 12, 0, 3, tzinfo=UTC)


@pytest.mark.parametrize(
    ("start", "source"),
    [
        (NOW - timedelta(hours=48), "raw"),
        (NOW - timedelta(hours=48, microseconds=1), "1m"),
        (NOW - timedelta(days=30), "1m"),
        (NOW - timedelta(days=30, microseconds=1), "1h"),
    ],
)
def test_choose_window_at_the_store_boundaries(start, source):
    chosen, _, _ = choose_window(start, start + timedelta(hours=1), NOW, 60)

    assert chosen == source


@pytest.mark.parametrize(
    ("start", "own"),
    [
        (NOW - timedelta(hours=1, seconds=7), timedelta(seconds=10)),
        (NOW - timedelta(days=3, seconds=7), timedelta(minutes=1)),
        (NOW - timedelta(days=40, seconds=7), timedelta(hours=1)),
    ],
)
@pytest.mark.parametrize("max_points", [1, 7, 60, 360])
def test_choose_window_steps_are_whole_own_steps_and_never_give_too_many_points(start, own, max_points):
    end = start + timedelta(hours=1)

    _, step, origin = choose_window(start, end, NOW, max_points)

    assert step % own == timedelta(0) and step >= own
    assert origin <= start and origin.timestamp() % own.total_seconds() == 0
    assert math.ceil((end - origin) / step) <= max_points


def test_choose_window_gives_the_smallest_step():
    start = NOW - timedelta(hours=1)
    start = start.replace(second=0)

    _, step, origin = choose_window(start, start + timedelta(hours=1), NOW, 60)

    assert (step, origin) == (timedelta(minutes=1), start)


def test_choose_window_refuses_a_start_before_13_months():
    with pytest.raises(ToolRefused) as refused:
        choose_window(months_before(NOW, 13) - timedelta(seconds=1), NOW - timedelta(days=380), NOW, 60)

    assert refused.value.reason == "window_too_old"


@pytest.mark.parametrize(
    ("now", "months", "expected"),
    [
        (datetime(2026, 12, 8, 12, tzinfo=UTC), 13, datetime(2025, 11, 8, 12, tzinfo=UTC)),
        (datetime(2026, 3, 31, tzinfo=UTC), 1, datetime(2026, 2, 28, tzinfo=UTC)),
        (datetime(2025, 3, 31, tzinfo=UTC), 13, datetime(2024, 2, 29, tzinfo=UTC)),
        (datetime(2026, 1, 15, tzinfo=UTC), 1, datetime(2025, 12, 15, tzinfo=UTC)),
    ],
)
def test_months_before_counts_calendar_months(now, months, expected):
    assert months_before(now, months) == expected
