"""The script: what the executor writes to the remote shell's stdin (PRD §10.3).

One `export NAME='value'` line per injected value, then the command as one single-quoted word given to `eval`. Values
therefore never appear in a command line, a process list or shell history. The command's stdin is /dev/null, so it
cannot read the rest of the script, and its stderr goes with its stdout.

No message or exception holds a value or the command. Pure: no I/O."""

import re
from collections.abc import Sequence

_ENV = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")  # secrets_env_var_check in app/vault/models.py


class NotExportable(ValueError):
    """A value holds a NUL byte. The message names the variable, never the value."""


def quote(data: bytes) -> bytes:
    """One single-quoted shell word: b"'" + data.replace(b"'", b"'\\''") + b"'". NotExportable for b"\\0"."""
    if b"\0" in data:
        raise NotExportable("the data holds a NUL byte")
    return b"'" + data.replace(b"'", b"'\\''") + b"'"


def build_script(exports: Sequence[tuple[str, bytes]], command: str) -> bytes:
    """b"export NAME=" + quote(value) + b"\\n" for each export, in order, then
    b"eval " + quote(command.encode()) + b" </dev/null 2>&1\\n". ValueError for a name outside _ENV or a command with
    NUL (message without the command)."""
    lines = []
    for name, value in exports:
        if not _ENV.fullmatch(name):
            raise ValueError(f"{name!r} is not an environment variable name")
        try:
            lines.append(b"export " + name.encode() + b"=" + quote(value) + b"\n")
        except NotExportable:
            raise NotExportable(f"the value of {name} holds a NUL byte") from None
    if "\0" in command:
        raise ValueError("the command holds a NUL byte")
    lines.append(b"eval " + quote(command.encode()) + b" </dev/null 2>&1\n")
    return b"".join(lines)
