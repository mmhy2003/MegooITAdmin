"""The members of a unit or a container: the processes whose cgroup path lies under its cgroup, in one sample of the
process table (feed.sh run once, as the server's account), and the first of them that is protected.

An action on a unit or a container ends or restarts its members, so one protected member refuses the action
(app.processes.protection decides, as for a process). A stopped unit or container has no members.
"""

from dataclasses import dataclass

from app.processes import parse
from app.processes.labels import container_id
from app.processes.protection import ancestor_accounts, protection_of
from app.ssh import client

MEMBERS_TIMEOUT = 15.0  # seconds feed.sh may take for one sample
MEMBERS_OUTPUT = 24 * 1024 * 1024  # bytes: 5,001 processes with command lines of up to 4,096 characters


@dataclass(frozen=True)
class Protected:
    """The member that refuses an action, and why."""

    name: str
    pid: int
    protection: str  # protection_of's rule


def sample_of(output: bytes) -> parse.Sample | None:
    """The first whole sample of the output; None when it holds none ("not_available", broken or cut short)."""
    for item in parse.Samples().feed(output):
        if isinstance(item, parse.Sample):
            return item
    return None


async def read_sample(conn: client.Connection) -> parse.Sample | None:
    """One sample of the server's process table; None when feed.sh fails or its output is cut. Raises what
    client.run_script raises (ScriptTimeout, SshError)."""
    result = await client.run_script(
        conn, parse.FEED_SCRIPT, ["once"], timeout=MEMBERS_TIMEOUT, max_output=MEMBERS_OUTPUT
    )
    if result.exit_status != 0 or result.truncated:
        return None
    return sample_of(result.output)


def _segments(cgroup: str) -> list[str]:
    return [segment for segment in cgroup.split("/") if segment]


def of_unit(sample: parse.Sample, unit: str) -> list[parse.Raw]:
    """The processes with a cgroup segment equal to the unit: its own cgroup and those below it."""
    return [raw for raw in sample.procs if unit in _segments(raw.cgroup)]


def of_container(sample: parse.Sample, container: str) -> list[parse.Raw]:
    """The processes with a cgroup segment that names the container by its full id, in any layout labels knows."""

    def holds(cgroup: str) -> bool:
        segments = _segments(cgroup)
        return any(container_id(segments, index) == container for index in range(len(segments)))

    return [raw for raw in sample.procs if holds(raw.cgroup)]


def first_protected(
    sample: parse.Sample, members: list[parse.Raw], *, platform_user: str, names: frozenset[str]
) -> Protected | None:
    """The member with the lowest PID that protection_of protects, or None. Ancestors are read over the whole sample,
    since a member's parent may lie outside the unit or the container."""
    accounts = ancestor_accounts({raw.pid: (raw.ppid, raw.user) for raw in sample.procs})
    for raw in sorted(members, key=lambda raw: raw.pid):
        protection = protection_of(
            pid=raw.pid, name=raw.name, user=raw.user, kernel=parse.kernel_of(raw.pid, raw.ppid),
            platform_user=platform_user, names=names, ancestors=accounts.get(raw.pid, frozenset()),
        )
        if protection is not None:
            return Protected(name=raw.name, pid=raw.pid, protection=protection)
    return None
