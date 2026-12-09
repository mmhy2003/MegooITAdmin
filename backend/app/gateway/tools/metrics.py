"""query_metrics: a server's metrics over a window, from the finest store that still holds the whole window (raw
samples 48 hours, 1-minute rollups 30 days, 1-hour rollups 13 months), thinned to at most `max_points` points per
line and summed up per line. Averages are weighted by sample counts, as the charts' are."""

import calendar
import math
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Self

from pydantic import AwareDatetime, Field, StringConstraints, ValidationError, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import RiskClass
from app.gateway.dispatch import INVALID_ARGUMENTS, ToolRefused, ToolResult, ToolSpec
from app.gateway.identity import Identity
from app.gateway.tools.servers import Args, ServerRef, resolve_server
from app.metrics.overview import iso
from app.metrics.ranges import HOUR_KEPT_MONTHS, MAX_METRICS, MINUTE_KEPT, RAW_KEPT, MetricName, Source
from app.metrics.store import WindowLine, read_window

MAX_LINES = 50
UNKNOWN_METRIC = "unknown_metric"
WINDOW_TOO_OLD = "window_too_old"

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
# Each store's own step: the raw step is the charts' finest (their 1h range).
OWN_STEP: dict[Source, timedelta] = {
    "raw": timedelta(seconds=10),
    "1m": timedelta(minutes=1),
    "1h": timedelta(hours=1),
}
UNITS = {"m": "minutes", "h": "hours", "d": "days"}


class QueryMetricsArgs(Args):
    server: ServerRef
    metrics: Annotated[list[MetricName], Field(min_length=1, max_length=MAX_METRICS)]
    last: Annotated[str, StringConstraints(pattern=r"^[1-9][0-9]{0,3}[mhd]$")] | None = None
    start: AwareDatetime | None = None
    end: AwareDatetime | None = None
    max_points: Annotated[int, Field(ge=1, le=360)] = 60
    instance: Annotated[str, StringConstraints(min_length=1, max_length=200)] | None = None

    @model_validator(mode="after")
    def one_window(self) -> Self:
        if self.last is not None:
            if self.start is not None or self.end is not None:
                raise ValueError("Give either last, or start and end")
        elif self.start is None or self.end is None:
            raise ValueError("Give last, or both start and end")
        elif self.start >= self.end:
            raise ValueError("start must be before end")
        return self


def unknown_metric(error: ValidationError) -> str | None:
    """unknown_metric when every error is a metric name outside the collector's; other errors stay invalid."""
    errors = error.errors()
    if errors and all(e["loc"][:1] == ("metrics",) and e["type"] == "literal_error" for e in errors):
        return UNKNOWN_METRIC
    return None


def months_before(now: datetime, months: int) -> datetime:
    """The same day and time `months` calendar months earlier, the day clamped to that month's last."""
    years, month = divmod(now.month - 1 - months, 12)
    year = now.year + years
    day = min(now.day, calendar.monthrange(year, month + 1)[1])
    return now.replace(year=year, month=month + 1, day=day)


def choose_window(start: datetime, end: datetime, now: datetime, max_points: int) -> tuple[Source, timedelta, datetime]:
    """The store, the step and the origin of the steps for a window. The step is the smallest whole number of the
    store's own steps that gives at most `max_points` steps from the origin, `start` floored to the store's own
    step, to `end`."""
    if start < months_before(now, HOUR_KEPT_MONTHS):
        raise ToolRefused(WINDOW_TOO_OLD)
    source: Source = "raw" if start >= now - RAW_KEPT else "1m" if start >= now - MINUTE_KEPT else "1h"
    own = OWN_STEP[source]
    origin = EPOCH + ((start - EPOCH) // own) * own
    # From the origin, not the start: a floored start can add one step to the count.
    step = own * math.ceil((end - origin) / (own * max_points))
    return source, step, origin


def _summary(line: WindowLine) -> dict[str, Any]:
    mins = [value for value in line.min if value is not None]
    maxs = [value for value in line.max if value is not None]
    return {
        "metric": line.metric,
        "instance": line.instance,
        "min": min(mins) if mins else None,
        "avg": sum(a * n for a, n in zip(line.avg, line.samples, strict=True)) / sum(line.samples),
        "max": max(maxs) if maxs else None,
        "last": line.avg[-1],
        "time": [iso(t) for t in line.time],
        "avg_points": line.avg,
    }


async def query_metrics(db: AsyncSession, identity: Identity, args: QueryMetricsArgs, now: datetime) -> ToolResult:
    if args.last is not None:
        end = now
        start = now - timedelta(**{UNITS[args.last[-1]]: int(args.last[:-1])})
    else:
        start, end = args.start, args.end
    if end > now:
        raise ToolRefused(INVALID_ARGUMENTS)
    server = await resolve_server(db, identity.access, args.server)
    source, step, origin = choose_window(start, end, now, args.max_points)
    lines = await read_window(
        db, server.id, sorted(set(args.metrics)), start, end, source, step, origin=origin, instance=args.instance
    )
    truncated = len(lines) > MAX_LINES
    summaries = [_summary(line) for line in lines[:MAX_LINES]]
    return ToolResult(
        answer={
            "server": server.name,
            "start": iso(start),
            "end": iso(end),
            "step_seconds": int(step.total_seconds()),
            "source": source,
            "lines": summaries,
            "truncated": truncated,
        },
        counts={"lines": len(summaries)},
        truncated=truncated,
        server=server,
    )


QUERY_METRICS = ToolSpec(
    name="query_metrics",
    description=(
        "Reads a server's collected metrics over a window, the last minutes, hours or days or a start and an end: "
        "per metric and instance, its minimum, average, maximum and last value and at most max_points averages."
    ),
    arguments=QueryMetricsArgs,
    risk_class=RiskClass.PLATFORM_READ,
    run=query_metrics,
    refusal_of=unknown_metric,
)
