import uuid
from datetime import UTC, datetime, timedelta

import pytest
from conftest import owner_session

from app.core.db import SessionLocal
from app.metrics.ranges import HOUR_KEPT_MONTHS, MINUTE_KEPT, RAW_KEPT
from app.metrics.samples import Reading, Sample
from app.metrics.store import WindowLine, read_window, write_samples

pytestmark = pytest.mark.usefixtures("database_at_head")


def _next_hour() -> datetime:
    # Above any refresh watermark: these rows can only be seen through the rollups' real-time part.
    return datetime.now(UTC).replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)


async def _write(server_id: uuid.UUID, points: list[tuple[datetime, float]], metric="cpu.used_percent", instance=""):
    samples = [
        Sample(time=time, server_id=server_id, readings=(Reading(metric=metric, instance=instance, value=value),))
        for time, value in points
    ]
    async with owner_session() as session:
        await write_samples(session, samples)
        await session.commit()


async def _read(server_id, start, end, source, step, metrics=("cpu.used_percent",), **kwargs) -> list[WindowLine]:
    async with SessionLocal() as session:
        return await read_window(session, server_id, list(metrics), start, end, source, step, **kwargs)


async def test_raw_steps_start_at_the_origin():
    server_id, base = uuid.uuid4(), _next_hour()
    origin = base + timedelta(seconds=3)
    seconds = [(3, 10.0), (8, 20.0), (12, 60.0), (13, 5.0), (14, 1.0)]
    await _write(server_id, [(base + timedelta(seconds=s), v) for s, v in seconds])
    lines = await _read(server_id, origin, base + timedelta(minutes=1), "raw", timedelta(seconds=10), origin=origin)
    assert lines == [
        WindowLine(
            "cpu.used_percent", "", [origin, origin + timedelta(seconds=10)],
            [30.0, 3.0], [10.0, 1.0], [60.0, 5.0], [3, 2],
        )
    ]


async def test_raw_without_a_step_returns_every_sample():
    server_id, base = uuid.uuid4(), _next_hour()
    await _write(server_id, [(base, 1.0), (base + timedelta(seconds=4), 2.0), (base + timedelta(minutes=2), 9.0)])
    lines = await _read(server_id, base, base + timedelta(minutes=1), "raw", None)
    assert lines == [
        WindowLine(
            "cpu.used_percent", "", [base, base + timedelta(seconds=4)], [1.0, 2.0], [None, None], [None, None], [1, 1]
        )
    ]


async def test_1m_is_weighted_by_samples():
    server_id, base = uuid.uuid4(), _next_hour()
    await _write(server_id, [(base, 10.0), (base + timedelta(seconds=30), 20.0), (base + timedelta(minutes=1), 60.0)])
    lines = await _read(server_id, base, base + timedelta(minutes=5), "1m", timedelta(minutes=2))
    # (10 + 20 + 60) / 3, not the average of the minutes (15 + 60) / 2.
    assert lines == [WindowLine("cpu.used_percent", "", [base], [30.0], [10.0], [60.0], [3])]
    assert type(lines[0].avg[0]) is float and type(lines[0].samples[0]) is int


async def test_only_the_asked_instance():
    server_id, base = uuid.uuid4(), _next_hour()
    metric = "diskio.busy_percent"
    await _write(server_id, [(base, 1.0)], metric=metric, instance="sda")
    await _write(server_id, [(base, 2.0)], metric=metric, instance="sdb")
    lines = await _read(server_id, base, base + timedelta(minutes=1), "raw", None, (metric,), instance="sda")
    assert [(line.instance, line.avg) for line in lines] == [("sda", [1.0])]


async def test_a_rollup_needs_a_step():
    with pytest.raises(ValueError):
        await _read(uuid.uuid4(), _next_hour(), _next_hour() + timedelta(hours=1), "1m", None)


def test_the_kept_spans_match_the_retention_policies():
    assert RAW_KEPT == timedelta(hours=48)
    assert MINUTE_KEPT == timedelta(days=30)
    assert HOUR_KEPT_MONTHS == 13
