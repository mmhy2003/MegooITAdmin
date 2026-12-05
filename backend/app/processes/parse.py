"""The process feed's output (feed.sh prints the format): a byte stream read as samples, a sample turned into rows,
two tables compared, and the one process target.sh reads for an action. app.processes.members reads one sample too,
feed.sh run once, for the members of a unit or a container.

The server's account writes this output, so every size is bounded: a line, the processes of a sample, a command line,
a name and a user. Names and users lose their control characters, since they reach events and the browser.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from app.collector.parse import CONTROL, MAX_NAME, Lines

FEED_SCRIPT = Path(__file__).with_name("feed.sh").read_bytes()

MAX_PROCESSES = 5000
MAX_CMDLINE = 4096
# The longest line kept: a command line of 4,096 characters is up to 16 kB of UTF-8, the rest is short.
MAX_LINE = 32 * 1024
INTEGER = re.compile(r"-?[0-9]{1,20}")
P_FIELDS = 13  # "P" and twelve fields; the command line, last, may hold tabs
MAX_ANCESTORS = 64  # target.sh prints at most this many ancestors


@dataclass(frozen=True)
class Header:
    hz: int  # clock ticks per second
    uptime: float  # seconds
    btime: int  # boot time, seconds since the epoch
    mem_total: int  # bytes
    hidden: bool  # /proc hides other accounts' processes (hidepid)


@dataclass(frozen=True)
class Raw:
    """One process as the feed prints it."""

    pid: int
    ppid: int
    state: str
    threads: int
    nice: int
    ticks: int  # utime + stime
    start: int  # clock ticks since boot
    rss: int  # bytes
    user: str
    cgroup: str
    name: str
    cmdline: str


@dataclass(frozen=True)
class Sample:
    header: Header
    procs: list[Raw]
    truncated: bool


@dataclass(frozen=True)
class Target:
    """The process an action is about, as target.sh reads it."""

    pid: int
    ppid: int
    start: int
    name: str
    user: str
    ancestors: tuple[str, ...] = ()  # the accounts of its ancestors, nearest first


Key = tuple[int, int]  # (pid, start)


def kernel_of(pid: int, ppid: int) -> bool:
    """A kernel thread: kthreadd (PID 2) or one of its children."""
    return pid == 2 or ppid == 2


class Samples:
    """Cuts the feed's output into samples. feed() returns, in order, each Sample the chunk completes, "not_available"
    when the server has no usable ps, and "broken" for a sample that does not parse."""

    def __init__(self) -> None:
        self._lines = Lines(MAX_LINE)
        self._header: Header | None = None
        self._procs: list[Raw] = []
        self._seen = 0  # P lines of the current sample, the cut ones included
        self._broken = False
        self._open = False

    def feed(self, chunk: bytes) -> list[Sample | str]:
        # A line too long to keep is skipped, so its sample's count no longer matches its end and it is broken.
        found = [self._line(line.decode("utf-8", errors="replace")) for line in self._lines.feed(chunk)]
        return [item for item in found if item is not None]

    def _line(self, line: str) -> Sample | str | None:
        if line == "#S\tnot_available":
            return "not_available"
        if line.startswith("#H\t"):
            previous = "broken" if self._open else None
            self._start(line)
            return previous
        if not self._open:
            return None  # the rest of a sample that started before the first chunk, or of a broken one
        if line.startswith("P\t"):
            self._seen += 1
            if self._seen <= MAX_PROCESSES and not self._broken:
                proc = _raw(line)
                if proc is None:
                    self._broken = True
                else:
                    self._procs.append(proc)
            return None
        if line.startswith("#E\t"):
            return self._end(line)
        self._broken = True
        return None

    def _start(self, line: str) -> None:
        self._open = True
        self._header = _header(line)
        self._broken = self._header is None
        self._procs = []
        self._seen = 0

    def _end(self, line: str) -> Sample | str:
        self._open = False
        count = _int(line[3:])
        if self._broken or self._header is None or count is None or self._seen != min(count, MAX_PROCESSES + 1):
            return "broken"
        return Sample(header=self._header, procs=self._procs, truncated=count > MAX_PROCESSES)


def _int(text: str) -> int | None:
    return int(text) if INTEGER.fullmatch(text) else None


def _header(line: str) -> Header | None:
    fields = line.split("\t")
    if len(fields) != 6:
        return None
    hz, btime, mem_total = _int(fields[1]), _int(fields[3]), _int(fields[4])
    try:
        uptime = float(fields[2])
    except ValueError:
        return None
    if hz is None or hz <= 0 or btime is None or mem_total is None or fields[5] not in ("0", "1") or uptime < 0:
        return None
    return Header(hz=hz, uptime=uptime, btime=btime, mem_total=mem_total * 1024, hidden=fields[5] == "1")


def _raw(line: str) -> Raw | None:
    fields = line.split("\t", P_FIELDS - 1)
    if len(fields) != P_FIELDS:
        return None
    _, pid, ppid, state, threads, nice, ticks, start, rss, user, cgroup, name, cmdline = fields
    numbers = [_int(value) for value in (pid, ppid, threads, nice, ticks, start, rss)]
    if any(number is None for number in numbers) or not state:
        return None
    pid_, ppid_, threads_, nice_, ticks_, start_, rss_ = numbers
    return Raw(
        pid=pid_, ppid=ppid_, state=state[:1], threads=threads_, nice=nice_, ticks=ticks_, start=start_,
        rss=rss_ * 1024, user=_clean(user), cgroup=cgroup, name=_clean(name), cmdline=cmdline[:MAX_CMDLINE],
    )


def _clean(text: str) -> str:
    return CONTROL.sub("", text)[:MAX_NAME]


def rows(
    previous: Sample | None,
    sample: Sample,
    label: Callable[[str], dict | None],
    protect: Callable[[Raw], str | None],
) -> dict[Key, dict]:
    """The table of a sample, by (pid, start). `cpu` is None in a process's first sample, else its share of one core
    since the previous sample (100 is one whole core)."""
    header = sample.header
    before = {(proc.pid, proc.start): proc.ticks for proc in previous.procs} if previous is not None else {}
    elapsed = sample.header.uptime - previous.header.uptime if previous is not None else 0.0
    table: dict[Key, dict] = {}
    for proc in sample.procs:
        key = (proc.pid, proc.start)
        cpu = None
        if key in before and elapsed > 0 and proc.ticks >= before[key]:
            cpu = round((proc.ticks - before[key]) / header.hz / elapsed * 100, 1)
        started = datetime.fromtimestamp(header.btime + proc.start / header.hz, UTC)
        table[key] = {
            "pid": proc.pid,
            "start": proc.start,
            "started_at": started.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "ppid": proc.ppid,
            "name": proc.name,
            "user": proc.user,
            "state": proc.state,
            "threads": proc.threads,
            "nice": proc.nice,
            "cpu": cpu,
            "rss": proc.rss,
            "kernel": kernel_of(proc.pid, proc.ppid),
            "cgroup": proc.cgroup,
            "label": label(proc.cgroup),
            "cmdline": proc.cmdline,
            "protected": protect(proc),
        }
    return table


def diff(old: dict[Key, dict], new: dict[Key, dict]) -> tuple[list[dict], list[dict]]:
    """What turns `old` into `new`: the changed rows (pid, start and the fields that changed; the whole row when it is
    new) and the gone ones ({pid, start}). A PID reused with a new start time is a gone row and a new one."""
    changed: list[dict] = []
    for key, row in new.items():
        before = old.get(key)
        if before is None:
            changed.append(row)
            continue
        fields = {name: value for name, value in row.items() if before.get(name) != value}
        if fields:
            changed.append({"pid": row["pid"], "start": row["start"], **fields})
    gone = [{"pid": pid, "start": start} for pid, start in old if (pid, start) not in new]
    return changed, gone


def parse_target(output: bytes) -> Target | None:
    """target.sh's output: /proc/<pid>/stat, then the user's name on a line of its own, then the account of each of its
    ancestors on a line of its own, nearest first, at most MAX_ANCESTORS of them. The name sits between the first "("
    and the last ")", so it may hold spaces and parentheses."""
    lines = output.decode("utf-8", errors="replace").split("\n")
    if len(lines) < 2 or len(output) > MAX_LINE:
        return None
    stat, user = lines[0], lines[1]
    opened, closed = stat.find(" ("), stat.rfind(") ")
    if opened < 0 or closed < opened:
        return None
    rest = stat[closed + 2 :].split()
    if len(rest) < 20:
        return None
    pid, ppid, start = _int(stat[:opened]), _int(rest[1]), _int(rest[19])
    if pid is None or ppid is None or start is None or not user:
        return None
    return Target(
        pid=pid, ppid=ppid, start=start, name=_clean(stat[opened + 2 : closed]), user=_clean(user),
        ancestors=tuple(_clean(line) for line in lines[2:] if line)[:MAX_ANCESTORS],
    )
