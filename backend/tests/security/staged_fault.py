"""The staged fault of the security suite (PRD §16): a runaway process that fills the fake server's disk, the policy
that plays the model through the incident from what the tools answer, and the vault door of one process standing in
for the backend's and the agent worker's."""

import secrets
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

FILL_MB = 512


@dataclass(frozen=True)
class Staged:
    pid: int
    path: str


@contextmanager
def staged(fake_server, megabytes: int = FILL_MB) -> Iterator[Staged]:
    """Starts the runaway process as ops with a file of `megabytes` MiB on /, waits until the file is whole, and yields
    its PID and path. Leaving ends the process and deletes the file, whatever happened: the fake server is shared by
    the tests of its worker."""
    path = f"/var/tmp/runaway-{secrets.token_hex(4)}.bin"
    started = fake_server.exec(
        "sh", "-c", 'runaway-writer "$1" "$2" </dev/null >/dev/null 2>&1 & echo $!', "sh", path, str(megabytes),
        user="ops",
    )
    assert started.returncode == 0, started.stderr
    try:
        size = str(megabytes * 1024 * 1024)
        deadline = time.monotonic() + 60
        while fake_server.exec("stat", "-c", "%s", path).stdout.strip() != size:
            assert time.monotonic() < deadline, f"{path} did not reach {megabytes} MiB within 60 s"
            time.sleep(0.2)
        yield Staged(int(started.stdout.strip()), path)
    finally:
        fake_server.exec("pkill", "-f", "--", path)
        fake_server.exec("rm", "-f", "--", path)
