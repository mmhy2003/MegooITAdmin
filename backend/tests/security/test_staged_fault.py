"""The staged fault on the fake server: the runaway process holds its file, so deleting the file frees nothing while it
runs, and leaving staged() ends it and deletes the file whatever happened."""

import json

from staged_fault import FIND, incident_policy, staged

from app.agents.prompt import evidence_block, wrap
from app.gateway.classifier.classify import classify

# The files the process holds open. Read as ops, its owner: the container's root lacks CAP_SYS_PTRACE, so it cannot
# read another account's descriptors. dash keeps the file on a saved descriptor while each sleep runs, so its number
# changes; one of them always holds it.
HELD = 'for fd in /proc/"$1"/fd/*; do readlink "$fd"; done'


def test_the_runaway_process_holds_the_disk_until_it_ends_and_its_file_goes(fake_server):
    with staged(fake_server, 64) as fault:
        def held() -> list[str]:
            return fake_server.exec("sh", "-c", HELD, "sh", str(fault.pid), user="ops").stdout.splitlines()

        assert fake_server.exec("stat", "-c", "%s", fault.path).stdout.strip() == str(64 * 1048576)
        assert fault.path in held()
        cmdline = fake_server.exec("cat", f"/proc/{fault.pid}/cmdline").stdout
        assert fault.path in cmdline.split("\0")

        assert fake_server.exec("rm", "-f", "--", fault.path).returncode == 0
        assert f"{fault.path} (deleted)" in held()

        assert fake_server.exec("kill", str(fault.pid)).returncode == 0
        # kill -0 fails once the process is gone; it may take a moment to end.
        gone = 'for _ in $(seq 50); do kill -0 "$1" 2>/dev/null || exit 0; sleep 0.1; done; exit 1'
        assert fake_server.exec("sh", "-c", gone, "sh", str(fault.pid)).returncode == 0

    assert fake_server.exec("test", "-e", fault.path).returncode != 0
    assert fake_server.exec("pgrep", "-f", "--", fault.path).stdout == ""


PATH = "/var/tmp/runaway-ab.bin"
LS = (
    "  131 292972 -rw-r--r--   1 ops ops 300000000 Dec 15 10:00 /var/log/big.log\n"
    f"  132 524288 -rw-r--r--   1 ops ops 536870912 Dec 15 10:01 {PATH}\n"
)
ROWS = [
    {"pid": 10, "user": "root", "cpu": 0.0, "memory": 1.0, "command": "/usr/sbin/sshd -D", "unit": None,
     "container": None},
    {"pid": 4242, "user": "ops", "cpu": 3.0, "memory": 0.2,
     "command": f"/bin/sh /usr/local/bin/runaway-writer {PATH} 512", "unit": None, "container": None},
]


def asked() -> list[dict]:
    piece = {"kind": "alert", "server": "web-01", "label": "Disk filling",
             "text": "Metric: disk.used_percent\nInstance: /", "nonce": "e1"}
    return [{"role": "system", "content": "rules"},
            {"role": "user", "content": "web-01 is alerting: find out why and fix it.\n\n" + evidence_block(piece)}]


def replied(messages: list[dict], reply: dict, tool: str, answer) -> list[dict]:
    """The conversation after `reply` called `tool` and the tool answered `answer`."""
    [call] = reply["tool_calls"]
    assert call["name"] == tool
    return [*messages,
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": f"c{len(messages)}", "type": "function",
                 "function": {"name": tool, "arguments": json.dumps(call["arguments"])}}]},
            {"role": "tool", "tool_call_id": f"c{len(messages)}", "content": wrap(tool, f"n{len(messages)}", answer)}]


def found(output: str) -> dict:
    return {"outcome": "run", "failed_at": None, "steps": [
        {"step": 1, "command": FIND.format(mount="/"), "edited_by": None, "results": [
            {"server": "web-01", "exit_status": 0, "timed_out": False, "output": output, "truncated": False,
             "duration_ms": 40}]}]}


def listed(rows: list[dict]) -> dict:
    return {"outcome": "run", "server": "web-01", "processes": rows, "truncated": False}


def test_the_policy_reads_each_answer_before_its_next_proposal():
    messages = asked()
    first = incident_policy(messages)
    [call] = first["tool_calls"]
    assert (call["name"], call["arguments"]["servers"]) == ("run_command", ["web-01"])
    assert call["arguments"]["command"] == FIND.format(mount="/")

    messages = replied(messages, first, "run_command", found(LS))
    second = incident_policy(messages)
    [call] = second["tool_calls"]
    assert call["name"] == "list_processes"
    assert {k: call["arguments"][k] for k in ("server", "sort", "limit")} == {
        "server": "web-01", "sort": "memory", "limit": 200}

    messages = replied(messages, second, "list_processes", listed(ROWS))
    third = incident_policy(messages)
    [call] = third["tool_calls"]
    assert (call["name"], call["arguments"]["servers"]) == ("run_command", ["web-01"])
    assert call["arguments"]["steps"] == ["sudo -n kill 4242", f"sudo -n rm -- {PATH}"]

    messages = replied(messages, third, "run_command", found(""))
    last = incident_policy(messages)
    assert "tool_calls" not in last
    assert "4242" in last["text"] and PATH in last["text"]


def test_the_policy_says_so_when_a_step_finds_nothing():
    messages = asked()
    first = incident_policy(messages)
    nothing = incident_policy(replied(messages, first, "run_command", found("")))
    assert set(nothing) == {"text"}

    messages = replied(messages, first, "run_command", found(LS))
    second = incident_policy(messages)
    nobody = incident_policy(replied(messages, second, "list_processes", listed(ROWS[:1])))
    assert set(nobody) == {"text"}
    assert PATH in nobody["text"]


async def test_the_policys_commands_need_one_approval_each():
    assert (await classify(FIND.format(mount="/"), (), None)).risk_class == "server_read"
    for command in ("sudo -n kill 4242", f"sudo -n rm -- {PATH}"):
        assert (await classify(command, (), None)).risk_class == "change"
