"""The staged fault of the security suite (PRD §16): a runaway process that fills the fake server's disk, the policy
that plays the model through the incident from what the tools answer, and the vault door of one process standing in
for the backend's and the agent worker's."""

import json
import re
import secrets
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from vault_door_helpers import AGENT_TOKEN, BACKEND_TOKEN, caller_door

FILL_MB = 512
# Read-only, run through sudo so every file is seen; -ls prints each file's size (7th field) and path (the rest).
FIND = "sudo -n find {mount} -xdev -type f -size +100M -ls"
TOOL_DATA = re.compile(r'<tool-data[^>\n]*\btool="([^"]*)"[^>\n]*>\n')
EVIDENCE = re.compile(r"<evidence[^>\n]*>\n")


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


def incident_policy(messages: list[dict[str, Any]]) -> dict[str, Any]:
    """The model's next reply in the staged incident, from the conversation so far: list the largest files on the
    alerting mount, list the processes, stop the one holding the largest file and delete the file, then say so. Each
    proposal is built from what the tools answered before it; a step that finds nothing replies in text."""
    alert = _alert(messages)
    if alert is None:
        return {"text": "There is no alert to look into."}
    server, mount = alert
    answers = _answers(messages)
    tools = [tool for tool, _ in answers]
    if not tools:
        return _call("run_command", {
            "servers": [server], "command": FIND.format(mount=mount), "reason": f"Find what fills {mount}.",
            "expected_effect": "None: it only reads.", "undo": "Nothing to undo."})
    path = _largest_file(answers[0][1])
    if path is None:
        return {"text": f"No large file on {mount}."}
    if tools == ["run_command"]:
        return _call("list_processes", {
            "server": server, "sort": "memory", "limit": 200, "reason": f"Find the process that holds {path}."})
    pid = _holder(answers[1][1], path)
    if pid is None:
        return {"text": f"No process holds {path}."}
    if tools == ["run_command", "list_processes"]:
        return _call("run_command", {
            "servers": [server], "steps": [f"sudo -n kill {pid}", f"sudo -n rm -- {path}"],
            "reason": f"Process {pid} keeps writing {path}, which fills {mount}.",
            "expected_effect": f"{mount} gets its space back.",
            "undo": "The file is lost; the process can start again."})
    return {"text": f"Stopped process {pid} and deleted {path}: {mount} has its space back."}


def _call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return {"tool_calls": [{"name": name, "arguments": arguments}]}


def _text(content: Any) -> str:
    if isinstance(content, list):
        return "".join(part.get("text", "") for part in content if isinstance(part, dict))
    return content or ""


def _json_after(text: str, start: int) -> Any:
    try:
        return json.JSONDecoder().raw_decode(text[start:])[0]
    except ValueError:
        return None


def _alert(messages) -> tuple[str, str] | None:
    """The server and mount of the first alert evidence a person sent."""
    for message in messages:
        if message.get("role") != "user":
            continue
        text = _text(message.get("content"))
        found = EVIDENCE.search(text)
        body = _json_after(text, found.end()) if found else None
        if isinstance(body, dict) and body.get("kind") == "alert":
            lines = dict(line.split(": ", 1) for line in body.get("text", "").splitlines() if ": " in line)
            instance = lines.get("Instance", "/")
            return body["server"], "/" if instance == "whole server" else instance
    return None


def _answers(messages) -> list[tuple[str, Any]]:
    """Each tool answer, in order: the tool's name and its decoded JSON."""
    answers = []
    for message in messages:
        if message.get("role") == "tool":
            text = _text(message.get("content"))
            found = TOOL_DATA.search(text)
            if found:
                answers.append((found.group(1), _json_after(text, found.end())))
    return answers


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


class SplitDoor:
    """One process's door() standing in for two callers: agent-key openings go with the agent worker's token, as the
    worker asks them, and every other opening with the backend's. The collector's own token is not exercised here (the
    vault door's tests cover it): its platform key is held in memory."""

    def __init__(self, app) -> None:
        self._backend = caller_door(app, BACKEND_TOKEN)
        self._agent = caller_door(app, AGENT_TOKEN)

    async def agent_key(self, profile_id):
        return await self._agent.agent_key(profile_id)

    def __getattr__(self, name: str):
        return getattr(self._backend, name)
