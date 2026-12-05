"""The protected processes: those no action may touch, and why.

The built-in rules are the same on every server: PID 1, kernel threads, sshd (so nobody cuts the way in) and the
platform's own account. A server group adds its protected names, matched exactly against a process's name.
"""


def protection_of(
    *, pid: int, name: str, user: str, kernel: bool, platform_user: str, names: frozenset[str]
) -> str | None:
    """Why the process is protected, the first rule that holds: "pid_1", "kernel", "sshd" ("sshd" or "sshd-..."),
    "platform" (run by `platform_user`) or "group" (its name is one of the group's `names`); else None."""
    if pid == 1:
        return "pid_1"
    if kernel:
        return "kernel"
    if name == "sshd" or name.startswith("sshd-"):
        return "sshd"
    if user == platform_user:
        return "platform"
    if name in names:
        return "group"
    return None
