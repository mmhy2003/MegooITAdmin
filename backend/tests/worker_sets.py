"""A worker's own test set. Worker gw0, and a run without -n, use the set the command was started in. Worker gwK
starts the extra set test-K of megoocolab.toml through megoocolab-runner and holds it until the worker ends.

`python worker_sets.py hold <set> <file> <worker pid>`, run inside an extra set, is the holder: it writes the set's
variables to <file> as JSON, then waits until its input ends, a stop signal arrives or the worker is gone. Standard
library only: the holder needs nothing of the app."""

import json
import os
import re
import select
import shutil
import signal
import stat
import subprocess
import sys
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "megoocolab.toml"
RUNNER = "megoocolab-runner"
# A set that is not ready after 10 minutes counts as failed.
START_TIMEOUT = 600.0
RELEASE_TIMEOUT = 120.0
# The runner takes about 17 s to remove a set once its command ends; only a runner slower than this gets a stop signal.
STOP_WAIT = 30.0
# The runner's exit code for a set that already runs in this worktree.
BUSY = 125


class SetError(Exception):
    """An extra set that could not start. The message is the one line the run stops with."""


def services(config: Path = CONFIG) -> dict:
    return tomllib.loads(config.read_text())["services"]


def extra_sets(config: Path = CONFIG) -> list[str]:
    names = [name for name in services(config) if re.fullmatch(r"test-[1-9][0-9]*", name)]
    return sorted(names, key=lambda name: int(name.removeprefix("test-")))


def max_workers(config: Path = CONFIG) -> int:
    return 1 + len(extra_sets(config))


def cpus() -> int:
    """The CPUs this process may use. macOS and Windows have no affinity, so there it is the CPU count."""
    if hasattr(os, "sched_getaffinity"):
        return len(os.sched_getaffinity(0))
    return os.cpu_count() or 1


def auto_workers(cpus: int, config: Path = CONFIG) -> int:
    """What -n auto means: the CPU count, never above the limit."""
    return max(1, min(cpus, max_workers(config)))


def extra_set(worker_id: str | None) -> str | None:
    """The extra set of a worker: none for gw0 and for a run without -n (None), test-K for gwK."""
    if not worker_id or worker_id == "gw0":
        return None
    return f"test-{int(worker_id.removeprefix('gw'))}"


def names_of(name: str, config: Path = CONFIG) -> list[str]:
    """The variables a set gives its command: its ports, its env and MEGOO_SERVICES_PROJECT."""
    table = services(config)[name]
    return [*table.get("ports", []), *table.get("env", {}), "MEGOO_SERVICES_PROJECT"]


@dataclass
class Held:
    name: str
    process: subprocess.Popen
    log: Path
    variables: dict[str, str]


def start(name: str, folder: Path, timeout: float = START_TIMEOUT) -> Held:
    """Starts the extra set through the runner and returns once its holder reported the variables."""
    values, log = folder / f"{name}.json", folder / f"{name}.log"
    command = [RUNNER, "services", "run", name, "--", sys.executable, str(Path(__file__).resolve()), "hold", name,
               str(values), str(os.getpid())]
    with log.open("wb") as out:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=out, stderr=subprocess.STDOUT,
                                   cwd=ROOT / "backend")
    held = Held(name, process, log, {})
    deadline = time.monotonic() + timeout
    while not values.exists():
        code = process.poll()
        if code is not None:
            process.stdin.close()
            hint = f" It is still held by an earlier run: run {RUNNER} services clean." if code == BUSY else ""
            raise SetError(f"The extra set {name} did not start (exit {code}); the runner's output is in {log}.{hint}")
        if time.monotonic() > deadline:
            release(held)
            raise SetError(
                f"The extra set {name} was not ready after {timeout:.0f} s; the runner's output is in {log}."
            )
        time.sleep(0.5)
    held.variables = json.loads(values.read_text())
    return held


def release(held: Held, timeout: float = RELEASE_TIMEOUT) -> None:
    """Lets the set go and waits until the runner has removed it. Releasing twice is harmless."""
    if held.process.poll() is not None:
        return
    try:
        held.process.stdin.close()
    except OSError:
        pass
    try:
        held.process.wait(STOP_WAIT)
        return
    except subprocess.TimeoutExpired:
        # The runner passes the stop signal to the holder, then removes the set.
        held.process.terminate()
    try:
        held.process.wait(timeout)
    except subprocess.TimeoutExpired:
        held.process.kill()
        held.process.wait()


def finish(held: Held) -> None:
    """Releases the set and removes its folder (the values and the runner's log). A set that did not start never
    gets here, so its log stays for the error message that names it."""
    release(held)
    shutil.rmtree(held.log.parent, ignore_errors=True)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def hold(name: str, values: Path, worker_pid: int, config: Path = CONFIG) -> int:
    variables = {key: os.environ[key] for key in names_of(name, config)}
    partial = values.with_suffix(".partial")
    partial.write_text(json.dumps(variables))
    partial.chmod(0o600)
    # Renamed into place, so the worker never reads half a file.
    partial.replace(values)
    stop: list[int] = []
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda number, frame: stop.append(number))
    # Input that is a pipe ends when the worker lets go or dies. Any other input (/dev/null) is not watched.
    watch_input = stat.S_ISFIFO(os.fstat(0).st_mode)
    while not stop and _alive(worker_pid):
        if watch_input:
            ready, _, _ = select.select([0], [], [], 1.0)
            if ready and not os.read(0, 4096):
                break
        else:
            time.sleep(1.0)
    return 0


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "hold":
        sys.exit(hold(sys.argv[2], Path(sys.argv[3]), int(sys.argv[4])))
    sys.exit("usage: worker_sets.py hold <set> <file> <worker pid>")
