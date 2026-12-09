"""A worker's own test set. Worker gw0, and a run without -n, use the set the command was started in. Worker gwK
starts the extra set test-K of megoocolab.toml through megoocolab-runner and holds it until the worker ends.

`python worker_sets.py hold <set> <file> <worker pid>`, run inside an extra set, is the holder: it writes the set's
variables to <file> as JSON, then waits until its input ends, a stop signal arrives or the worker is gone. Standard
library only: the holder needs nothing of the app."""

import json
import os
import re
import select
import signal
import stat
import sys
import time
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "megoocolab.toml"


def services(config: Path = CONFIG) -> dict:
    return tomllib.loads(config.read_text())["services"]


def extra_sets(config: Path = CONFIG) -> list[str]:
    names = [name for name in services(config) if re.fullmatch(r"test-[1-9][0-9]*", name)]
    return sorted(names, key=lambda name: int(name.removeprefix("test-")))


def max_workers(config: Path = CONFIG) -> int:
    return 1 + len(extra_sets(config))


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
