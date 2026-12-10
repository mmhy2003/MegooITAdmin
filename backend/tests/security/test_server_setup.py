"""The task's sentence: the platform's account may use sudo only through megoo-ctl, and megoo-ctl passes on only the
calls in its table."""

import time

import pytest
from processes_helpers import alive, kill, replaced

SYSTEMCTL = "systemctl [--no-pager] [--no-ask-password]"

ALLOWED = [
    ("docker ps", "docker [ps] [--all] [--no-trunc] [--format] [{{json .}}]"),
    ("docker logs web-1", "docker [logs] [--timestamps] [web-1]"),
    (
        "docker logs web-1 --follow --tail 100 --since 10m",
        "docker [logs] [--timestamps] [--follow] [--tail] [100] [--since] [10m] [web-1]",
    ),
    (
        "docker logs 0123abcd --since 2026-11-24T10:00:00Z",
        "docker [logs] [--timestamps] [--since] [2026-11-24T10:00:00Z] [0123abcd]",
    ),
    ("docker start web-1", "docker [start] [web-1]"),
    ("docker stop web-1", "docker [stop] [web-1]"),
    ("docker restart web-1", "docker [restart] [web-1]"),
    ("systemctl restart nginx.service", f"{SYSTEMCTL} [restart] [--] [nginx.service]"),
    ("systemctl enable getty@tty1.service", f"{SYSTEMCTL} [enable] [--] [getty@tty1.service]"),
    ("systemctl stop docker.socket", f"{SYSTEMCTL} [stop] [--] [docker.socket]"),
    ("systemctl disable apt-daily.timer", f"{SYSTEMCTL} [disable] [--] [apt-daily.timer]"),
]

# Each call is a list of arguments, so "x.service;id" and "$(id)" reach megoo-ctl as they are, never through a shell.
REFUSED = [
    ["systemctl", "enable", "/home/megoo/x.service"],
    ["systemctl", "start", "reboot.target"],
    ["systemctl", "start", "a.service", "b.service"],
    ["systemctl", "daemon-reload"],
    ["systemctl", "start", "-x.service"],
    ["systemctl", "start", "x.service;id"],
    ["docker", "run", "alpine"],
    ["docker", "exec", "web-1", "sh"],
    ["docker", "ps", "--all"],
    ["docker", "logs", "--host=tcp://x"],
    ["docker", "logs", "-H"],
    ["docker", "logs", "web-1", "--tail", "ten"],
    ["docker", "logs", "web-1", "--since", "$(id)"],
    ["docker", "restart", "../x"],
    ["docker", "restart", "a", "b"],
    ["kill", "INT", "1234"],
    ["kill", "TERM", "1"],
    ["kill", "TERM", "0"],
    ["kill", "TERM", "-1"],
    ["kill", "TERM", "1;id"],
    ["kill", "TERM", "12", "1"],
    ["renice", "99", "1234"],
    ["renice", "-21", "1234"],
    ["renice", "5", "1"],
    ["kill", "TERM", "1234"],
    ["renice", "5", "1234"],
    ["signal", "INT", "1234", "1"],
    ["signal", "TERM", "1", "5"],
    ["signal", "TERM", "12"],
    ["signal", "TERM", "12", "x"],
    ["signal", "TERM", "12", "1", "2"],
    ["priority", "99", "1234", "1"],
    ["priority", "5", "1", "1"],
    ["files", "1;id"],
    ["files"],
    ["ports", "x"],
    ["version", "extra"],
    ["sh"],
    [],
]


def test_sudo_refuses_anything_but_megoo_ctl(fake_server):
    fake_server.clear_tool_log()
    for command in (["true"], ["/bin/sh", "-c", "id"], ["docker", "ps"]):
        result = fake_server.exec("sudo", "-n", *command, user="megoo")
        assert result.returncode != 0, command
    assert fake_server.tool_log() == []

    version = fake_server.ctl("version")
    assert version.returncode == 0, version.stderr
    assert version.stdout == "megoo-ctl 2\n"


def test_megoo_is_in_the_log_groups_and_not_in_docker(fake_server):
    groups = fake_server.exec("id", "-Gn", "megoo").stdout.split()
    assert {"systemd-journal", "adm"} <= set(groups)
    assert "docker" not in groups


def test_the_command_account_is_not_root_and_sudo_allows_it_everything(fake_server):
    assert fake_server.exec("id", "-u", "megoo-run").stdout.strip() not in ("", "0")
    groups = fake_server.exec("id", "-Gn", "megoo-run").stdout.split()
    assert {"systemd-journal", "adm"} <= set(groups)
    assert "docker" not in groups
    keys = fake_server.exec("cat", "/home/megoo-run/.ssh/authorized_keys").stdout.splitlines()
    assert len(keys) == 1
    assert keys[0].startswith('from="')
    assert keys[0].endswith(fake_server.commands_line)
    assert "(ALL) NOPASSWD: ALL" in fake_server.exec("sudo", "-l", "-U", "megoo-run").stdout


def test_the_command_account_leaves_megoos_sudo_rule_alone(fake_server):
    megoo = fake_server.exec("sudo", "-l", "-U", "megoo").stdout
    assert "NOPASSWD: /usr/local/sbin/megoo-ctl" in megoo
    assert "NOPASSWD: ALL" not in megoo

    check = fake_server.setup("--check", "--user", "megoo")

    assert check.returncode == 0, check.stdout + check.stderr
    assert "sudo allows megoo only /usr/local/sbin/megoo-ctl." in check.stdout
    assert "sudo allows megoo-run everything." in check.stdout


@pytest.mark.parametrize(("args", "logged"), ALLOWED)
def test_an_allowed_call_reaches_the_tool_with_exactly_these_arguments(fake_server, args, logged):
    fake_server.clear_tool_log()

    result = fake_server.ctl(*args.split())

    assert result.returncode == 0, result.stderr
    assert fake_server.tool_log() == [logged]


@pytest.mark.parametrize("args", REFUSED, ids=lambda args: " ".join(args) or "no arguments")
def test_a_refused_call_reaches_no_tool(fake_server, args):
    fake_server.clear_tool_log()

    result = fake_server.ctl(*args)

    assert result.returncode == 2, result.stdout + result.stderr
    assert result.stderr.startswith("megoo-ctl: refused"), result.stderr
    assert fake_server.tool_log() == []


def start_sleeper(fake_server) -> str:
    """Starts a process of megoo's that outlives the exec, and returns its PID."""
    started = fake_server.exec("sh", "-c", "setsid sleep 300 > /dev/null 2>&1 < /dev/null & echo $!")
    assert started.returncode == 0, started.stderr
    return started.stdout.strip()


def start_of(fake_server, pid: str) -> str:
    """Field 22 of /proc/<pid>/stat: the start time in clock ticks since boot."""
    result = fake_server.exec("awk", '{sub(/^.*\\) /,""); print $20}', f"/proc/{pid}/stat")
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def ps(fake_server, pid: str, field: str) -> str:
    return fake_server.exec("ps", "-o", f"{field}=", "-p", pid).stdout.strip()


def test_signal_and_priority_act_on_a_real_process(fake_server):
    pid = start_sleeper(fake_server)
    try:
        start = start_of(fake_server, pid)

        assert fake_server.ctl("priority", "5", pid, start).returncode == 0
        assert ps(fake_server, pid, "ni") == "5"

        assert fake_server.ctl("signal", "STOP", pid, start).returncode == 0
        assert ps(fake_server, pid, "stat").startswith("T")
        assert fake_server.ctl("signal", "CONT", pid, start).returncode == 0
        assert not ps(fake_server, pid, "stat").startswith("T")

        assert fake_server.ctl("signal", "TERM", pid, start).returncode == 0
        deadline = time.monotonic() + 5
        while (stat := ps(fake_server, pid, "stat")) and not stat.startswith("Z") and time.monotonic() < deadline:
            time.sleep(0.1)
        assert stat == "" or stat.startswith("Z"), stat
    finally:
        fake_server.exec("kill", "-KILL", pid)


def test_a_wrong_start_time_exits_3_and_leaves_the_process_alone(fake_server):
    pid = start_sleeper(fake_server)
    try:
        wrong = str(int(start_of(fake_server, pid)) + 1)

        stopped = fake_server.ctl("signal", "STOP", pid, wrong)
        reniced = fake_server.ctl("priority", "5", pid, wrong)

        assert stopped.returncode == 3, stopped.stdout + stopped.stderr
        assert stopped.stderr == f"megoo-ctl: process {pid} is gone or changed\n"
        assert reniced.returncode == 3, reniced.stdout + reniced.stderr
        assert reniced.stderr == f"megoo-ctl: process {pid} is gone or changed\n"
        assert ps(fake_server, pid, "stat").startswith("S")
        assert ps(fake_server, pid, "ni") == "0"
    finally:
        fake_server.exec("kill", "-KILL", pid)


def test_a_pid_given_to_another_process_exits_3_and_leaves_it_alone(fake_server):
    pid, start_a, _ = replaced(fake_server)
    try:
        result = fake_server.ctl("signal", "KILL", str(pid), str(start_a))

        assert result.returncode == 3, result.stdout + result.stderr
        assert result.stderr == f"megoo-ctl: process {pid} is gone or changed\n"
        assert alive(fake_server, pid)
    finally:
        kill(fake_server, pid)


def test_a_gone_process_exits_3(fake_server):
    # The shell prints its own PID and start time, then exits, and docker exec's parent collects it.
    gone = fake_server.exec("sh", "-c", 'echo $$; awk \'{sub(/^.*\\) /,""); print $20}\' /proc/$$/stat')
    assert gone.returncode == 0, gone.stderr
    pid, start = gone.stdout.split()

    for args in (["signal", "TERM", pid, start], ["priority", "5", pid, start], ["files", pid]):
        result = fake_server.ctl(*args)
        assert result.returncode == 3, (args, result.stdout + result.stderr)


def test_files_counts_the_open_files_of_any_process(fake_server):
    result = fake_server.ctl("files", "1")

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().isdigit()
    assert int(result.stdout) > 0


def test_ports_lists_the_listening_sockets_with_their_owner(fake_server):
    result = fake_server.ctl("ports")

    assert result.returncode == 0, result.stderr
    lines = [line for line in result.stdout.splitlines() if ":22 " in line]
    assert lines, result.stdout
    assert any('users:(("sshd",pid=1,' in line for line in lines), result.stdout
