"""The label of a process: the container or the systemd unit it belongs to, read from its cgroup path.

A container wins over a unit, since Docker, Podman and Kubernetes run each container in a scope of its own. Among
units, the deepest one wins: a session scope inside a service is that scope.
"""

import re
from collections.abc import Mapping

ID = "[0-9a-f]{12,64}"
CONTAINER_SEGMENT = re.compile(
    rf"docker-(?P<docker>{ID})\.scope|(?:libpod|cri-containerd|crio)-(?P<id>{ID})(?:\.scope)?"
)
CONTAINER_ID = re.compile(ID)
UNIT_SUFFIXES = (".service", ".scope")


def label_of(cgroup: str, containers: Mapping[str, str]) -> dict | None:
    """{"kind": "container", "name": ...} when a segment names a container (its name from `containers`, keyed by
    full id, else the first 12 characters of the id); else {"kind": "unit", "name": ...} for the deepest segment
    ending ".service" or ".scope"; else None."""
    segments = [segment for segment in cgroup.split("/") if segment]
    for index in range(len(segments) - 1, -1, -1):
        container = container_id(segments, index)
        if container:
            return {"kind": "container", "name": containers.get(container, container[:12])}
    for segment in reversed(segments):
        if segment.endswith(UNIT_SUFFIXES):
            return {"kind": "unit", "name": segment}
    return None


def container_id(segments: list[str], index: int) -> str | None:
    """The container id that segments[index] names: "docker-<id>.scope", "libpod-<id>", "cri-containerd-<id>",
    "crio-<id>" (each with or without ".scope" but docker's), or "<id>" right under "docker" (cgroup v1)."""
    segment = segments[index]
    if match := CONTAINER_SEGMENT.fullmatch(segment):
        return match["docker"] or match["id"]
    if index > 0 and segments[index - 1] == "docker" and CONTAINER_ID.fullmatch(segment):
        return segment
    return None
