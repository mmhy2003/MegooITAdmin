"""The slow checks the collector runs on their own intervals, each a short script on a second channel of the stream's
SSH connection:
"""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from app.checks.models import Kind
from app.collector.checks import parse
from app.collector.checks.parse import CheckResult


@dataclass(frozen=True)
class Check:
    kind: Kind
    every: float  # seconds between two runs
    timeout: float  # seconds one run may take
    script: bytes
    parse: Callable[[list[bytes]], CheckResult]
    server_name: bool = False  # sends the server's host name as $1


def script_of(kind: str) -> bytes:
    """The script checks/<kind>.sh next to this file."""
    return Path(__file__).with_name(f"{kind}.sh").read_bytes()


CHECKS: tuple[Check, ...] = (
    Check("containers", 30, 30, script_of("containers"), parse.containers),
    Check("processes", 30, 30, script_of("processes"), parse.processes),
    Check("services", 60, 30, script_of("services"), parse.services),
    Check("logins", 300, 30, script_of("logins"), parse.logins),
    Check("updates", 3600, 60, script_of("updates"), parse.updates),
    Check("certificates", 21600, 60, script_of("certificates"), parse.certificates, server_name=True),
    Check("system", 3600, 30, script_of("system"), parse.system),
)
