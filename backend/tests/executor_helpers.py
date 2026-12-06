"""Shared helpers of the executor tests: a fake server account without bash."""

from collections.abc import Iterator
from contextlib import contextmanager


@contextmanager
def without_bash(fake_server, user: str = "ops") -> Iterator[None]:
    """Hides bash on the fake server, with the account's login shell set to sh for the while. Every account's login
    shell is bash, and sshd starts each command through it, so bash can be hidden only for an account whose shell is
    sh."""
    assert fake_server.exec("readlink", "-f", "/bin/bash").stdout.strip() == "/usr/bin/bash"
    changed = fake_server.exec("usermod", "-s", "/bin/sh", user)
    assert changed.returncode == 0, changed.stderr
    try:
        with fake_server.hidden("/usr/bin/bash"):
            yield
    finally:
        restored = fake_server.exec("usermod", "-s", "/bin/bash", user)
        assert restored.returncode == 0, restored.stderr
