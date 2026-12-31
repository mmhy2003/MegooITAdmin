"""A server's facts as lines of a label and a value, from the last good results of its checks, and their text, which
is stored, searched and read back. Pure."""

import re
from collections.abc import Mapping, Sequence
from typing import Any

from app.kb.summary_text import one_line

MAX_CONTAINERS = 30
_GIB = 1024**3
_TIB = 1024**4
# The common name in a subject of RFC 2253, where a backslash keeps a comma from ending a part.
_COMMON_NAME = re.compile(r"(?:^|(?<!\\)[,+])CN=((?:\\.|[^\\,+])+)")


def build(checks: Mapping[str, dict[str, Any] | None], containers: Sequence[tuple[str, str]]) -> list[tuple[str, str]]:
    """(label, value) lines from the last good result of each check, by its kind, and the containers' (name, image), in
    a fixed order. A check without data has none, and neither has a list with nothing in it."""
    lines = _system(checks.get("system"))
    lines.append(("Containers", _containers(containers)))
    lines.append(("Services", _services(checks.get("services"))))
    lines.append(("Pending updates", _updates(checks.get("updates"))))
    lines.append(("Certificates", _certificates(checks.get("certificates"))))
    return [(label, line) for label, value in lines if (line := one_line(value))]


def text_of(lines: Sequence[tuple[str, str]]) -> str:
    return "\n".join(f"{label}: {value}" for label, value in lines)


def lines_of(text: str) -> list[tuple[str, str]]:
    """The lines text_of() made the text from. A label holds no ": ", a value may."""
    split = [line.partition(": ") for line in text.split("\n") if line]
    return [(label, value) for label, _, value in split]


def _size(size_bytes: int) -> str:
    return f"{size_bytes / _TIB:.1f} TiB" if size_bytes >= _TIB else f"{size_bytes / _GIB:.1f} GiB"


def _named(names: Sequence[str], total: int) -> str:
    """The names, and how many of the total are not among them."""
    more = [f"and {total - len(names)} more"] if total > len(names) else []
    return ", ".join([*names, *more])


def _system(data: dict[str, Any] | None) -> list[tuple[str, str]]:
    if data is None:
        return []
    return [
        ("OS", data["os"]),
        ("Kernel", data["kernel"]),
        ("CPUs", str(data["cpus"])),
        ("Memory", _size(data["memory_bytes"])),
        ("Disks", "; ".join(f"{disk['mount']} {_size(disk['size_bytes'])}" for disk in data["disks"])),
        ("Listening TCP ports", ", ".join(str(port) for port in data["ports"])),
    ]


def _containers(containers: Sequence[tuple[str, str]]) -> str:
    first = sorted(containers)[:MAX_CONTAINERS]
    return _named([f"{name} ({image})" for name, image in first], len(containers))


def _services(data: dict[str, Any] | None) -> str:
    if data is None:
        return ""
    counted = f"{data['running']} running, {data['failed']} failed"
    units = [unit["unit"] for unit in data["failed_units"]]
    return f"{counted} ({_named(units, data['failed'])})" if units else counted


def _updates(data: dict[str, Any] | None) -> str:
    if data is None:
        return ""
    security = "" if data["security"] is None else f" ({data['security']} security)"
    return f"{data['pending']}{security}, {data['manager']}"


def _certificates(data: dict[str, Any] | None) -> str:
    return "; ".join(_certificate(held) for held in data["certificates"]) if data is not None else ""


def _certificate(held: dict[str, Any]) -> str:
    named = _COMMON_NAME.search(held["subject"])
    name = named.group(1) if named else held["subject"]
    return f"{held['port']} {name} until {held['not_after'][:10]}"  # an ISO time in UTC: its date
