"""What the logs worker runs on a server for the Services tab, and how it reads the output: the server's units
(units.sh, as the server's account) and a unit's last log lines (journalctl). Nothing a person typed reaches the
server but a unit's name, and only after check_unit.

The server's account writes this output, so it is bounded and nothing in it is trusted: a broken frame is the status
"failed", and a name, a description or a state that is too long or holds a control character is left out or empty.
"""

from datetime import UTC, datetime, timedelta
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from app.collector.checks.parse import CheckResult, clean, read
from app.logs import lines
from app.logs.listing import SERVER_TIMEOUT, UnitState, failure_of, unit_state
from app.logs.sources import JOURNAL_FIELDS, UNIT
from app.ssh.client import ScriptResult

UNITS_SCRIPT = Path(__file__).with_name("units.sh").read_bytes()
LIST_TIMEOUT = 20.0  # seconds a listing may take, used by the worker
MAX_OUTPUT = 2 * 1024 * 1024  # bytes read from a listing's output
MAX_UNITS = 1000
LINES = 20  # a unit's last log lines in the details panel
NOT_SET = 2**64 - 1  # systemd's "no value" of MemoryCurrent


def check_unit(value: str) -> str:
    """The unit when it ends with ".service", passes app.logs.sources.UNIT and is not a template ("name@.service");
    ValueError otherwise."""
    if not value.endswith(".service") or value.endswith("@.service") or not UNIT.fullmatch(value):
        raise ValueError("not a unit")
    return value


class Unit(BaseModel):
    model_config = ConfigDict(frozen=True)

    unit: str
    description: str
    state: UnitState
    sub: str
    enabled: str  # UnitFileState as systemd says it, cleaned; "" when unknown
    memory_bytes: int | None  # None: "[not set]", NOT_SET or not a number
    since: datetime | None  # when the unit last changed state; None when systemd does not say
    main_pid: int | None  # None when 0


class UnitsListing(CheckResult):
    units: tuple[Unit, ...]
    truncated: bool


class LogLine(BaseModel):
    time: datetime
    priority: str | None  # an app.logs.sources.PRIORITIES word
    text: str


def _number(value: str | None) -> int | None:
    return int(value) if value is not None and value.isascii() and value.isdigit() else None


def _is_unit(value: str | None) -> bool:
    try:
        check_unit(value or "")
    except ValueError:
        return False
    return True


def _since(boot: datetime, value: str | None) -> datetime | None:
    """boot + the monotonic microseconds; None for 0, not a number, or a time out of range."""
    micros = _number(value)
    if not micros:
        return None
    try:
        return boot + timedelta(microseconds=micros)
    except OverflowError:
        return None


def _loaded(fields: dict[str, str], boot: datetime) -> Unit:
    memory = _number(fields.get("MemoryCurrent"))
    main_pid = _number(fields.get("MainPID"))
    return Unit(
        unit=fields["Id"],
        description=clean(fields.get("Description", "")) or "",
        state=unit_state(fields.get("ActiveState", ""), fields.get("SubState", "")),
        sub=clean(fields.get("SubState", "")) or "",
        enabled=clean(fields.get("UnitFileState", "")) or "",
        memory_bytes=memory if memory != NOT_SET else None,
        since=_since(boot, fields.get("StateChangeTimestampMonotonic")),
        main_pid=main_pid or None,
    )


def _blocks(text: list[str]) -> list[dict[str, str]]:
    """systemctl show's Key=Value lines, a blank line between two units."""
    blocks: list[dict[str, str]] = [{}]
    for line in text:
        if not line:
            blocks.append({})
            continue
        key, separator, value = line.partition("=")
        if separator:
            blocks[-1].setdefault(key, value)
    return [fields for fields in blocks if fields]


def parse_units(output: list[bytes]) -> UnitsListing:
    """#B <boot time>, systemctl show's blocks, #F, the unit files, and #E last; ValueError on a broken frame. A
    loaded unit passes check_unit and its load state is not "not-found"; an installed one not loaded is inactive
    with its file's state. Sorted by name, the first MAX_UNITS; truncated when more."""
    text = [line.decode(errors="replace") for line in output]
    first, _, btime = text[0].partition("\t") if text else ("", "", "")
    seconds = _number(btime)
    if first != "#B" or seconds is None or "#F" not in text or text[-1:] != ["#E"]:
        raise ValueError("not a unit listing")
    try:
        boot = datetime.fromtimestamp(seconds, UTC)
    except (OverflowError, OSError) as error:
        raise ValueError("a boot time out of range") from error
    files_at = text.index("#F")
    units: dict[str, Unit] = {}
    for fields in _blocks(text[1:files_at]):
        if _is_unit(fields.get("Id")) and fields.get("LoadState") != "not-found":
            units.setdefault(fields["Id"], _loaded(fields, boot))
    for line in text[files_at + 1:-1]:
        fields = line.split()
        if len(fields) < 2 or fields[0] in units or not _is_unit(fields[0]):
            continue
        units[fields[0]] = Unit(
            unit=fields[0], description="", state="inactive", sub="dead", enabled=clean(fields[1]) or "",
            memory_bytes=None, since=None, main_pid=None,
        )
    kept = [units[name] for name in sorted(units)]
    return UnitsListing(units=tuple(kept[:MAX_UNITS]), truncated=len(kept) > MAX_UNITS)


def read_units(result: ScriptResult) -> UnitsListing | str:
    """The listing, or what went wrong: "timeout" for timeout's own exit status, else the status of
    app.collector.checks.parse.read ("not_available", "denied", "failed")."""
    if result.exit_status == 124:
        return "timeout"
    outcome = read(parse_units, result)
    return outcome.result if outcome.status == "ok" else outcome.status


def lines_argv(unit: str) -> list[str]:
    """journalctl's last LINES entries of the unit, as JSON; ValueError when the unit fails check_unit."""
    return [
        "timeout", str(SERVER_TIMEOUT), "journalctl", "--no-pager", "-o", "json", f"--output-fields={JOURNAL_FIELDS}",
        "-n", str(LINES), "-u", check_unit(unit),
    ]


def read_lines(result: ScriptResult, read_at: datetime) -> list[LogLine] | str:
    """Each line through app.logs.lines.parse("journal", ...): read_at is the time of one that gives none. A cut
    last line is dropped. failure_of's word when journalctl did not exit 0."""
    failure = failure_of(result.exit_status)
    if failure is not None:
        return failure
    raw = result.output.split(b"\n")
    if result.truncated or raw[-1] == b"":
        raw.pop()
    parsed = [lines.parse("journal", line, seq=seq, read_at=read_at) for seq, line in enumerate(raw)]
    return [LogLine(time=line.time, priority=line.level, text=line.text) for line in parsed]
