"""What the logs worker runs on a server to list what a person may pick in the Add source dialog, and how it reads
the output: the systemd services, and the files that match the group's patterns. Nothing a person typed reaches the
command line: the units command takes no argument, and the files command only the group's stored patterns, each
checked by check_pattern first."""

from collections.abc import Iterable
from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.collector.checks.parse import clean
from app.logs.allowlist import check_pattern, matches
from app.logs.sources import UNIT, check_path

SERVER_TIMEOUT = 10  # seconds, `timeout` on the server: closing a channel does not stop a command
MAX_UNITS = 1000
MAX_FILES = 500
MAX_OUTPUT = 256 * 1024  # bytes read from a listing's output
UNITS_ARGV = ("timeout", str(SERVER_TIMEOUT), "systemctl", "list-units", "--type=service", "--all", "--plain",
              "--no-legend", "--no-pager")
# "$@" are the patterns. An empty IFS: no word splitting, only the shell's globbing of "*" and "?" (a pattern holds
# no other character the shell reads). Prints each match that is a regular file the account can read; an unmatched
# pattern stays as it is and fails the test.
FILES_SCRIPT = (
    'LC_ALL=C; export LC_ALL; IFS=; '
    'for p in "$@"; do for f in $p; do test -f "$f" && test -r "$f" && printf "%s\\n" "$f"; done; done; exit 0'
)
UnitState = Literal["running", "failed", "active", "inactive", "activating", "deactivating", "reloading", "unknown"]
ACTIVE_WORDS = ("active", "inactive", "activating", "deactivating", "reloading")


class ListedUnit(BaseModel):
    model_config = ConfigDict(frozen=True)

    unit: str
    description: str
    state: UnitState


def files_argv(patterns: Iterable[str]) -> list[str]:
    """["timeout", "10", "sh", "-c", FILES_SCRIPT, "megoo-files", *patterns]; ValueError if one fails check_pattern."""
    checked = [check_pattern(pattern) for pattern in patterns]
    return ["timeout", str(SERVER_TIMEOUT), "sh", "-c", FILES_SCRIPT, "megoo-files", *checked]


def unit_state(active: str, sub: str) -> UnitState:
    """failed when active is "failed", running when sub is "running", else the active word, else unknown."""
    if active == "failed":
        return "failed"
    if sub == "running":
        return "running"
    if active in ACTIVE_WORDS:
        return active
    return "unknown"


def _lines(output: bytes, cut: bool) -> list[str]:
    """The output's lines; without the last when the output was cut, as that one may be partial."""
    lines = output.decode(errors="replace").splitlines()
    return lines[:-1] if cut else lines


def parse_units(output: bytes, *, cut: bool = False) -> tuple[list[ListedUnit], bool]:
    """Each line split(None, 4): unit, load, active, sub, description. Kept: a unit that ends with ".service", passes
    UNIT, and whose load is not "not-found". The description through the collector's clean() (else ""). Sorted by
    name, the first MAX_UNITS; truncated when more, or when `cut` (the output was cut: its last line is dropped)."""
    units: dict[str, ListedUnit] = {}
    for line in _lines(output, cut):
        fields = line.split(None, 4)
        if len(fields) < 4:
            continue
        name, load, active, sub = fields[:4]
        if not name.endswith(".service") or not UNIT.fullmatch(name) or load == "not-found" or name in units:
            continue
        description = clean(fields[4].strip()) if len(fields) == 5 else None
        units[name] = ListedUnit(unit=name, description=description or "", state=unit_state(active, sub))
    kept = [units[name] for name in sorted(units)]
    return kept[:MAX_UNITS], cut or len(kept) > MAX_UNITS


def _is_path(line: str) -> bool:
    try:
        check_path(line)
    except ValueError:
        return False
    return True


def parse_files(output: bytes, patterns: Iterable[str], *, cut: bool = False) -> tuple[list[str], bool]:
    """Kept: a line that passes check_path and matches one of the patterns. Without duplicates, sorted, the first
    MAX_FILES; truncated when more, or when `cut` (its last line is dropped)."""
    patterns = list(patterns)
    kept = sorted({line for line in _lines(output, cut) if _is_path(line) and matches(line, patterns)})
    return kept[:MAX_FILES], cut or len(kept) > MAX_FILES


def failure_of(exit_status: int | None) -> str | None:
    """None for 0; "not_available" for 127 (no systemctl, or no timeout); "timeout" for 124 (timeout's own
    status); "failed" otherwise, None (no status) included."""
    if exit_status == 0:
        return None
    if exit_status == 127:
        return "not_available"
    if exit_status == 124:
        return "timeout"
    return "failed"
