"""The staged fault (PRD §16), in the standard library only, so the stack's model stub loads it beside
model_stub.py: the runaway process that fills a fake server's disk, the policy that plays the model through the
incident from what the tools answer, and the one that writes the resolution down when the platform asks for it. A
policy reads a model stub's Seen (the tools offered, each result as its tool's name and text, the person's texts), so
it plays in any of the three API families, whatever an agent calls the gateway's tools and however it wraps their
answers."""

import json
import re
import secrets
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import pairwise
from typing import Any

FILL_MB = 512
# Read-only, run through sudo so every file is seen; -ls prints each file's size (7th field) and path (the rest).
FIND = "sudo -n find {mount} -xdev -type f -size +100M -ls"
GATEWAY_TOOLS = ("run_command", "list_processes")
KB_TOOLS = ("kb_search", "kb_read", "kb_write", "resolution_worked")
PLATFORM_ASKS = "This message is from the platform, not from the person"  # app.agents.write_up_request.REQUEST
WRITER = re.compile(r"the process (\S+) keeps writing")  # in a resolution's text, as _resolution writes it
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
    is built from what the tools answered before it; a step that finds nothing replies in text. A resolution given for
    a process that runs now saves the search for the file, and an agent told to search first does. What the knowledge
    base answers is no step."""
    alert = alert_of(seen)
    if alert is None:
        return {"text": "There is no alert to look into."}
    server, mount = alert
    if seen.search_first and not any(_tool(name) == "kb_search" for name, _ in seen.results):
        return _call(seen, "kb_search", {"query": _rule(seen), "servers": [server]})
    results = [text for name, text in seen.results if _tool(name) in GATEWAY_TOOLS]
    writer = known_writer(seen)
    if writer is None:
        return _long_way(seen, server, mount, results)
    if not results:
        return _call(seen, "list_processes", {
            "server": server, "sort": "memory", "limit": 200, "reason": f"See whether {writer} runs again."})
    running = _written_by(_answer(results[0], "processes"), writer)
    if running is None:
        return _long_way(seen, server, mount, results[1:])
    return _fix(seen, server, mount, *running) if len(results) == 1 else _fixed(mount, *running)


def _long_way(seen, server: str, mount: str, results: list[str]) -> dict[str, Any]:
    if not results:
        return _call(seen, "run_command", {
            "servers": [server], "command": FIND.format(mount=mount), "reason": f"Find what fills {mount}.",
            "expected_effect": "None: it only reads.", "undo": "Nothing to undo."})
    path = _largest_file(_answer(results[0], "steps"))
    if path is None:
        return {"text": f"No large file on {mount}."}
    if len(results) == 1:
        return _call(seen, "list_processes", {
            "server": server, "sort": "memory", "limit": 200, "reason": f"Find the process that holds {path}."})
    pid = _holder(_answer(results[1], "processes"), path)
    if pid is None:
        return {"text": f"No process holds {path}."}
    return _fix(seen, server, mount, pid, path) if len(results) == 2 else _fixed(mount, pid, path)


def _fix(seen, server: str, mount: str, pid: int, path: str) -> dict[str, Any]:
    return _call(seen, "run_command", {
        "servers": [server], "steps": [f"sudo -n kill {pid}", f"sudo -n rm -- {path}"],
        "reason": f"Process {pid} keeps writing {path}, which fills {mount}.",
        "expected_effect": f"{mount} gets its space back.",
        "undo": "The file is lost; the process can start again."})


def _fixed(mount: str, pid: int, path: str) -> dict[str, Any]:
    return {"text": f"Stopped process {pid} and deleted {path}: {mount} has its space back."}


def asks_for_write_up(seen) -> bool:
    return any(PLATFORM_ASKS in text for text in seen.user_texts)


def write_up_policy(seen) -> dict[str, Any]:
    """The model's next reply to the platform's request for a write-up. A resolution it was given worked, and it says
    so; otherwise it searches, writes a new one from what the tools answered in the incident, and says that one worked.
    Only what the knowledge base answered after the request is a step of the write-up."""
    done = {_tool(name): text for name, text in seen.results[seen.before_request:] if _tool(name) in KB_TOOLS}
    if "resolution_worked" in done:
        return {"text": "The knowledge base says what fixed it."}
    followed = _given_resolution(seen)
    if followed is not None:
        return _worked(seen, followed["entry_id"])
    alert, fault = alert_of(seen), _fault(seen)
    if alert is None or fault is None:
        return {"text": "There is nothing worth keeping."}
    if "kb_search" not in done:
        return _call(seen, "kb_search", {"query": _rule(seen)})
    if "kb_write" not in done:
        return _call(seen, "kb_write", _resolution(seen, *alert, *fault))
    written = _written_id(done["kb_write"])
    return {"text": "The resolution could not be written."} if written is None else _worked(seen, written)


def _worked(seen, entry_id: str) -> dict[str, Any]:
    return _call(seen, "resolution_worked", {
        "entry_id": entry_id, "evidence": "The runaway process is gone and its file is deleted."})


def _resolution(seen, server: str, mount: str, writer: str, path: str) -> dict[str, Any]:
    """kb_write's arguments. known_writer finds `writer` in the body when a later session is given it."""
    rule, metric = _rule(seen), _alert_lines(seen).get("Metric", "its disk")
    body = (
        f"## Symptom\n\nThe alert {rule} fired on {server} for {metric}: {mount} was filling up.\n\n"
        f"## Cause\n\nOn {server}, the process {writer} keeps writing {path} and holds it open.\n\n"
        "## Fix\n\nStop the process, then delete its file: deleting alone frees nothing while the process runs.\n\n"
        f"## How it was checked\n\nBoth commands ended without an error, so {mount} has its space back.\n"
    )
    return {"type": "resolution", "title": f"{rule}: {writer} fills {mount}", "body": body, "servers": [server]}


def _fault(seen) -> tuple[str, str] | None:
    """The process's name and its file, from the tools' answers: the results, or the earlier conversation that an ACP
    agent gets in the person's text. None when they do not say."""
    texts = [text for _, text in seen.results] + seen.user_texts
    objects = [value for text in texts for value in _values(text) if isinstance(value, dict)]
    path = next(filter(None, map(_largest_file, objects)), None)
    return next(((_name(program), path) for answer in objects for _, program, argument in _arguments(answer)
                 if argument == path), None)


def _written_id(text: str) -> str | None:
    """The entry's ID in kb_write's answer: the one it wrote, or the one it was refused for."""
    wrote, refused = _answer(text, "version"), _answer(text, "entry_id")
    return (wrote or {}).get("id") or (refused or {}).get("entry_id")


def known_writer(seen) -> str | None:
    """The process that a given resolution says keeps writing, or None."""
    resolution = _given_resolution(seen)
    found = resolution and WRITER.search(resolution["text"])
    return found.group(1) if found else None


def _given_resolution(seen) -> dict[str, Any] | None:
    """The resolution the platform gave with a person's message (app.agents.prompt.knowledge_block): the first that
    names a writer, else the first."""
    given = [value for text in seen.user_texts for value in _values(text)
             if isinstance(value, dict) and value.get("type") == "resolution" and "entry_id" in value
             and isinstance(value.get("text"), str)]
    return next((entry for entry in given if WRITER.search(entry["text"])), given[0] if given else None)


def alert_of(seen) -> tuple[str, str] | None:
    """The server and mount of the first alert evidence in a person's text, however it is wrapped, or None."""
    alert = _alert(seen)
    if alert is None:
        return None
    instance = _alert_lines(seen).get("Instance", "/")
    return str(alert["server"]), "/" if instance == "whole server" else instance


def _alert(seen) -> dict[str, Any] | None:
    return next((value for text in seen.user_texts for value in _values(text)
                 if isinstance(value, dict) and EVIDENCE_KEYS <= set(value) and value["kind"] == "alert"), None)


def _alert_lines(seen) -> dict[str, str]:
    """The alert's text as its "Name: value" lines."""
    lines = str((_alert(seen) or {}).get("text", "")).splitlines()
    return dict(line.split(": ", 1) for line in lines if ": " in line)


def _rule(seen) -> str:
    """The name of the alert's rule: its text's, or the evidence's label."""
    return _alert_lines(seen).get("Rule") or str((_alert(seen) or {}).get("label", ""))


def _tool(name: str) -> str:
    """The gateway tool a result's name stands for, by its ending, or the name."""
    return next((tool for tool in GATEWAY_TOOLS + KB_TOOLS if name.endswith(tool)), name)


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


def _arguments(answer: Any) -> Iterator[tuple[int, str, str]]:
    """Each word of the listed processes' commands with the one after it, as (PID, word, next word)."""
    rows = answer.get("processes") if isinstance(answer, dict) else None
    for row in rows or ():
        for word, after in pairwise(row.get("command", "").split()):
            yield row["pid"], word, after


def _name(program: str) -> str:
    return program.rsplit("/", 1)[-1]


def _written_by(answer: Any, writer: str) -> tuple[int, str] | None:
    """The PID and the file of the process `writer`: the path right after the program's name in its command."""
    return next(((pid, after) for pid, word, after in _arguments(answer)
                 if _name(word) == writer and after.startswith("/")), None)
