"""The protected processes: those no action may touch, and why.

The built-in rules are the same on every server: PID 1, kernel threads, sshd (so nobody cuts the way in) and the
platform's own account, with everything that runs under one of its processes (a platform session's `sudo megoo-ctl`).
A server group adds its protected names, matched exactly against a process's name.
"""

from collections.abc import Collection, Mapping


def protection_of(
    *, pid: int, name: str, user: str, kernel: bool, platform_user: str, names: frozenset[str],
    ancestors: Collection[str],
) -> str | None:
    """Why the process is protected, the first rule that holds: "pid_1", "kernel", "sshd" ("sshd" or "sshd-..."),
    "platform" (run by `platform_user`, or under one of its processes: `ancestors` are the accounts of the process's
    ancestors) or "group" (its name is one of the group's `names`); else None."""
    if pid == 1:
        return "pid_1"
    if kernel:
        return "kernel"
    if name == "sshd" or name.startswith("sshd-"):
        return "sshd"
    if user == platform_user or platform_user in ancestors:
        return "platform"
    if name in names:
        return "group"
    return None


def ancestor_accounts(parents: Mapping[int, tuple[int, str]]) -> dict[int, frozenset[str]]:
    """For each PID of `parents` (PID to its parent's PID and its account), the accounts of its ancestors found there.
    A parent missing from the map ends a chain, and so does a PID seen twice in one. One pass: each PID is walked
    once, without recursion."""
    known: dict[int, frozenset[str]] = {}
    for first in parents:
        chain: list[int] = []
        seen: set[int] = set()
        pid = first
        while pid in parents and pid not in known and pid not in seen:
            seen.add(pid)
            chain.append(pid)
            pid = parents[pid][0]
        for member in reversed(chain):
            ppid = parents[member][0]
            if ppid not in parents:
                known[member] = frozenset()
            else:
                known[member] = frozenset({parents[ppid][1]}) | known.get(ppid, frozenset())
    return known
