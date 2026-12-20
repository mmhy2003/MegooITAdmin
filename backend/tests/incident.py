"""The staged fault (PRD §16), in the standard library only, so the stack's model stub loads it beside
model_stub.py: the runaway process that fills a fake server's disk, and the policy that plays the model through the
incident from what the tools answer. The policy reads a model stub's Seen (the tools offered, each result as its
tool's name and text, the person's texts), so it plays in any of the three API families, whatever an agent calls the
gateway's tools and however it wraps their answers."""

import json
import secrets
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

FILL_MB = 512
# Read-only, run through sudo so every file is seen; -ls prints each file's size (7th field) and path (the rest).
FIND = "sudo -n find {mount} -xdev -type f -size +100M -ls"
GATEWAY_TOOLS = ("run_command", "list_processes")
EVIDENCE_KEYS = {"kind", "server", "label", "text"}  # an evidence block's body (app.agents.prompt.evidence_block)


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


def incident_policy(seen) -> dict[str, Any]:
    """The model's next reply in the staged incident, from what `seen` holds: list the largest files on the alerting
    mount, list the processes, stop the one holding the largest file and delete the file, then say so. Each proposal
    is built from what the tools answered before it; a step that finds nothing replies in text."""
    alert = alert_of(seen)
    if alert is None:
        return {"text": "There is no alert to look into."}
    server, mount = alert
    results = [(_tool(name), text) for name, text in seen.results]
    tools = [tool for tool, _ in results]
    if not tools:
        return _call(seen, "run_command", {
            "servers": [server], "command": FIND.format(mount=mount), "reason": f"Find what fills {mount}.",
            "expected_effect": "None: it only reads.", "undo": "Nothing to undo."})
    path = _largest_file(_answer(results[0][1], "steps"))
    if path is None:
        return {"text": f"No large file on {mount}."}
    if tools == ["run_command"]:
        return _call(seen, "list_processes", {
            "server": server, "sort": "memory", "limit": 200, "reason": f"Find the process that holds {path}."})
    pid = _holder(_answer(results[1][1], "processes"), path)
    if pid is None:
        return {"text": f"No process holds {path}."}
    if tools == ["run_command", "list_processes"]:
        return _call(seen, "run_command", {
            "servers": [server], "steps": [f"sudo -n kill {pid}", f"sudo -n rm -- {path}"],
            "reason": f"Process {pid} keeps writing {path}, which fills {mount}.",
            "expected_effect": f"{mount} gets its space back.",
            "undo": "The file is lost; the process can start again."})
    return {"text": f"Stopped process {pid} and deleted {path}: {mount} has its space back."}


def alert_of(seen) -> tuple[str, str] | None:
    """The server and mount of the first alert evidence in a person's text, however it is wrapped, or None."""
    for text in seen.user_texts:
        for value in _values(text):
            if isinstance(value, dict) and EVIDENCE_KEYS <= set(value) and value["kind"] == "alert":
                lines = dict(line.split(": ", 1) for line in str(value["text"]).splitlines() if ": " in line)
                instance = lines.get("Instance", "/")
                return str(value["server"]), "/" if instance == "whole server" else instance
    return None


def _tool(name: str) -> str:
    """The gateway tool a result's name stands for, by its ending, or the name."""
    return next((tool for tool in GATEWAY_TOOLS if name.endswith(tool)), name)


def _call(seen, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """A call of the offered tool whose name ends with the gateway's `name` (the name itself when none is)."""
    offered = next((tool for tool in seen.tools if tool.endswith(name)), name)
    return {"tool_calls": [{"name": offered, "arguments": arguments}]}


def _values(text: str) -> Iterator[Any]:
    """Every JSON object and array in `text`, each before those inside it, and those inside its strings."""
    decoder = json.JSONDecoder()
    start = 0
    while start < len(text):
        if text[start] not in "{[":
            start += 1
            continue
        try:
            data, end = decoder.raw_decode(text, start)
        except ValueError:
            start += 1
            continue
        yield from _within(data)
        start = end


def _within(data: Any) -> Iterator[Any]:
    if isinstance(data, str):
        yield from _values(data)
    elif isinstance(data, dict):
        yield data
        for value in data.values():
            yield from _within(value)
    elif isinstance(data, list):
        yield data
        for value in data:
            yield from _within(value)


def _answer(text: str, key: str) -> dict[str, Any] | None:
    """The first JSON object in a result's text that holds `key`, however deep it is wrapped."""
    return next((value for value in _values(text) if isinstance(value, dict) and key in value), None)


def _largest_file(answer: Any) -> str | None:
    try:
        output = answer["steps"][0]["results"][0]["output"] or ""
    except (KeyError, IndexError, TypeError):
        return None
    files = [(int(parts[6]), parts[10]) for line in output.splitlines()
             if len(parts := line.split(None, 10)) == 11 and parts[6].isdigit()]
    return max(files)[1] if files else None


def _holder(answer: Any, path: str) -> int | None:
    rows = answer.get("processes") if isinstance(answer, dict) else None
    return next((row["pid"] for row in rows or () if path in row.get("command", "").split()), None)
