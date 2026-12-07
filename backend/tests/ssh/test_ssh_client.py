import asyncio
import socket
import time

import asyncssh
import pytest
from executor_helpers import without_bash

from app import collector
from app.ssh.client import (
    CTL,
    HostKeyChanged,
    KeyRefused,
    KeyUnavailable,
    ScriptTimeout,
    Setup,
    ShellInfo,
    Unreachable,
    account_of,
    connect,
    fetch_host_key,
    run_command,
    run_script,
    run_stdin_script,
    script_output,
    setup_of,
    shell_of,
    sudo_commands,
)
from app.ssh.hostkeys import openssh_line
from app.ssh.setup import ctl_version
from app.vault.door import VaultUnavailable


SUDO_LIST = """Matching Defaults entries for megoo on fake:
    env_reset, mail_badpass, secure_path=/usr/local/sbin\\:/usr/local/bin

User megoo may run the following commands on fake:
    (root) NOPASSWD: /usr/local/sbin/megoo-ctl
"""


def closed_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def test_fetch_returns_the_servers_ed25519_key(fake_server):
    assert await fetch_host_key(fake_server.host, fake_server.port) == fake_server.host_key()


async def test_connect_with_the_pinned_key_signs_in_as_megoo(fake_server):
    before = fake_server.sign_ins()

    async with connect(fake_server.host, fake_server.port, "megoo", fake_server.host_key()) as conn:
        uid, groups = await account_of(conn)

    assert uid != 0
    assert "docker" not in groups
    assert fake_server.sign_ins() == before + 1


async def test_the_two_wrong_accounts(fake_server):
    async with connect(fake_server.host, fake_server.port, "megoo-root", fake_server.host_key()) as conn:
        uid, _ = await account_of(conn)
    assert uid == 0

    async with connect(fake_server.host, fake_server.port, "megoo-docker", fake_server.host_key()) as conn:
        _, groups = await account_of(conn)
    assert "docker" in groups

    for user in ("megoo-nologs", "megoo-nosudo", "megoo-wide"):
        async with connect(fake_server.host, fake_server.port, user, fake_server.host_key()) as conn:
            uid, _ = await account_of(conn)
        assert uid != 0, user


async def test_another_pinned_key_raises_host_key_changed_before_sign_in(fake_server):
    pinned = openssh_line(asyncssh.generate_private_key("ssh-ed25519"))
    before = fake_server.sign_ins()

    with pytest.raises(HostKeyChanged) as raised:
        async with connect(fake_server.host, fake_server.port, "megoo", pinned):
            pass

    assert raised.value.presented == fake_server.host_key()
    assert raised.value.reason == "host_key_changed"
    assert fake_server.sign_ins() == before


async def test_a_key_the_server_does_not_know_raises_key_refused(fake_server, monkeypatch):
    stranger = asyncssh.generate_private_key("ssh-ed25519")

    async def unknown_key():
        return stranger

    monkeypatch.setattr("app.ssh.keys.client_key", unknown_key)

    with pytest.raises(KeyRefused):
        async with connect(fake_server.host, fake_server.port, "megoo", fake_server.host_key()):
            pass


async def test_a_key_limited_to_another_address_is_refused(fake_server):
    fake_server.authorize("192.0.2.1")
    try:
        with pytest.raises(KeyRefused):
            async with connect(fake_server.host, fake_server.port, "megoo", fake_server.host_key()):
                pass
    finally:
        fake_server.authorize()

    async with connect(fake_server.host, fake_server.port, "megoo", fake_server.host_key()) as conn:
        uid, _ = await account_of(conn)
    assert uid != 0


async def test_a_closed_port_raises_unreachable(fake_server):
    port = closed_port()

    with pytest.raises(Unreachable):
        await fetch_host_key("127.0.0.1", port)
    with pytest.raises(Unreachable):
        async with connect("127.0.0.1", port, "megoo", fake_server.host_key()):
            pass


async def test_connect_turns_vault_unavailable_into_key_unavailable(fake_server, monkeypatch):
    async def unanswered():
        raise VaultUnavailable("the vault door did not answer for ssh-key")

    monkeypatch.setattr("app.ssh.keys.client_key", unanswered)

    # A closed port: the key is asked for before any connection, so the failure is the key's, not "unreachable".
    with pytest.raises(KeyUnavailable) as raised:
        async with connect("127.0.0.1", closed_port(), "megoo", fake_server.host_key()):
            pass
    assert raised.value.reason == "vault_unavailable"
    assert raised.value.__suppress_context__  # from None: the door's error stays out of the traceback


def test_sudo_commands_of_the_megoo_account():
    assert sudo_commands(SUDO_LIST) == ["/usr/local/sbin/megoo-ctl"]


def test_sudo_commands_of_a_wide_account():
    assert sudo_commands(SUDO_LIST + "    (ALL) NOPASSWD: ALL\n") == [CTL, "ALL"]


def test_sudo_commands_of_a_root_like_account():
    text = "User megoo may run the following commands on fake:\n    (ALL : ALL) ALL\n"
    assert sudo_commands(text) == ["ALL"]


def test_sudo_commands_of_another_language_is_none():
    text = "Benutzer megoo darf die folgenden Befehle ausführen:\n    (root) NOPASSWD: /usr/local/sbin/megoo-ctl\n"
    assert sudo_commands(text) is None


def test_sudo_commands_of_a_header_alone_is_empty():
    assert sudo_commands("User megoo may run the following commands on fake:\n") == []


@pytest.mark.parametrize(
    ("user", "expected"),
    [
        ("megoo", Setup(version=ctl_version(), limited=True)),
        ("megoo-nologs", Setup(version=ctl_version(), limited=True)),
        ("megoo-nosudo", Setup(version=None, limited=None)),
        ("megoo-wide", Setup(version=ctl_version(), limited=False)),
    ],
)
async def test_setup_of_each_prepared_account(fake_server, user, expected):
    async with connect(fake_server.host, fake_server.port, user, fake_server.host_key()) as conn:
        assert await setup_of(conn) == expected


async def test_run_script_returns_the_output_and_the_exit_status(fake_server):
    async with connect(fake_server.host, fake_server.port, "megoo", fake_server.host_key()) as conn:
        result = await run_script(conn, b'echo "$1"; exit 3', ("db.example.com",), timeout=5, max_output=1000)

    assert result.exit_status == 3
    assert result.output == b"db.example.com\n"
    assert result.truncated is False


async def test_run_script_refuses_an_argument_outside_the_pattern(fake_server):
    async with connect(fake_server.host, fake_server.port, "megoo", fake_server.host_key()) as conn:
        for bad in ("a;b", "", "a" * 254):
            with pytest.raises(ValueError) as raised:
                await run_script(conn, b"echo hi", ("ok", bad), timeout=5, max_output=100)
            assert "argument 1" in str(raised.value)
            assert bad == "" or bad not in str(raised.value)


async def test_run_script_refuses_before_any_channel_opens():
    class NoConnection:
        async def create_process(self, *args, **kwargs):
            raise AssertionError("a channel was opened")

    with pytest.raises(ValueError):
        await run_script(NoConnection(), b"echo hi", ("a;b",), timeout=5, max_output=100)


async def test_run_script_caps_the_output(fake_server):
    async with connect(fake_server.host, fake_server.port, "megoo", fake_server.host_key()) as conn:
        result = await run_script(conn, b"head -c 3000000 /dev/zero", timeout=10, max_output=1_000_000)

    assert result.truncated is True
    assert len(result.output) == 1_000_000


async def test_run_script_times_out(fake_server):
    async with connect(fake_server.host, fake_server.port, "megoo", fake_server.host_key()) as conn:
        started = time.monotonic()
        with pytest.raises(ScriptTimeout) as raised:
            await run_script(conn, b"exec sleep 5", timeout=1, max_output=100)

    assert time.monotonic() - started < 3
    assert raised.value.reason == "timeout"


async def test_run_script_beside_a_running_loop(fake_server):
    async with connect(fake_server.host, fake_server.port, "megoo", fake_server.host_key()) as conn:
        async with asyncio.timeout(15), script_output(conn, collector.script(), 1) as chunks:
            assert await anext(chunks)
            result = await run_script(conn, b"echo hi", timeout=5, max_output=100)

    assert result.output == b"hi\n"
    assert result.exit_status == 0


async def test_run_command_passes_each_argument_as_one_word(fake_server):
    async with connect(fake_server.host, fake_server.port, "megoo", fake_server.host_key()) as conn:
        argv = ["printf", "[%s]\\n", "a b", "it's", "*", "$HOME"]
        result = await run_command(conn, argv, timeout=5, max_output=1000)

    assert result.output == b"[a b]\n[it's]\n[*]\n[$HOME]\n"
    assert result.exit_status == 0
    assert result.truncated is False


async def test_run_command_returns_the_exit_status(fake_server):
    async with connect(fake_server.host, fake_server.port, "megoo", fake_server.host_key()) as conn:
        result = await run_command(conn, ["sh", "-c", "exit 3"], timeout=5, max_output=1000)

    assert result.exit_status == 3


async def test_run_command_discards_error_output(fake_server):
    async with connect(fake_server.host, fake_server.port, "megoo", fake_server.host_key()) as conn:
        result = await run_command(conn, ["sh", "-c", "echo out; echo err >&2"], timeout=5, max_output=1000)

    assert result.output == b"out\n"


async def test_run_command_caps_the_output(fake_server):
    async with connect(fake_server.host, fake_server.port, "megoo", fake_server.host_key()) as conn:
        result = await run_command(conn, ["head", "-c", "3000000", "/dev/zero"], timeout=10, max_output=1_000_000)

    assert result.truncated is True
    assert len(result.output) == 1_000_000


async def test_run_command_times_out(fake_server):
    async with connect(fake_server.host, fake_server.port, "megoo", fake_server.host_key()) as conn:
        started = time.monotonic()
        with pytest.raises(ScriptTimeout):
            await run_command(conn, ["sleep", "5"], timeout=0.5, max_output=100)

    assert time.monotonic() - started < 1.5


@pytest.mark.parametrize(
    "argv", [[], ["true"] * 65, ["echo", "a" * 4097], ["echo", "a\nb"], ["echo", "a\x00b"]],
    ids=["empty", "65 arguments", "4097 characters", "newline", "nul"],
)
async def test_run_command_refuses_a_bad_argv(argv):
    class NoConnection:
        async def create_process(self, *args, **kwargs):
            raise AssertionError("a channel was opened")

    with pytest.raises(ValueError):
        await run_command(NoConnection(), argv, timeout=5, max_output=100)


async def test_shell_of_finds_bash_and_timeout(fake_server):
    async with connect(fake_server.host, fake_server.port, "megoo", fake_server.host_key()) as conn:
        assert await shell_of(conn) == ShellInfo("bash", True)


async def test_shell_of_falls_back_to_sh_without_bash(fake_server):
    with without_bash(fake_server):
        async with connect(fake_server.host, fake_server.port, "ops", fake_server.host_key()) as conn:
            assert await shell_of(conn) == ShellInfo("sh", True)


async def test_shell_of_reports_no_timeout(fake_server):
    with fake_server.hidden("/usr/bin/timeout"):
        async with connect(fake_server.host, fake_server.port, "megoo", fake_server.host_key()) as conn:
            info = await shell_of(conn)

    assert info.has_timeout is False


async def test_run_stdin_script_runs_the_script_and_reads_its_exit_status(fake_server):
    async with connect(fake_server.host, fake_server.port, "megoo", fake_server.host_key()) as conn:
        result = await run_stdin_script(conn, "bash", b"echo hi\nexit 3\n", timeout=10, keep=1000)

    assert result.kept == b"hi\n"
    assert result.exit_status == 3
    assert result.output_bytes == 3
    assert result.clock_ran_out is False


async def test_run_stdin_script_keeps_error_output_in_order_when_the_script_merges_it(fake_server):
    script = b"{ echo one; echo two >&2; echo three; } 2>&1\n"
    async with connect(fake_server.host, fake_server.port, "megoo", fake_server.host_key()) as conn:
        result = await run_stdin_script(conn, "bash", script, timeout=10, keep=1000)

    assert result.kept == b"one\ntwo\nthree\n"
    assert result.exit_status == 0


async def test_run_stdin_script_runs_under_sh_without_bash(fake_server):
    with without_bash(fake_server):
        async with connect(fake_server.host, fake_server.port, "ops", fake_server.host_key()) as conn:
            result = await run_stdin_script(conn, "sh", b"echo $0\n", timeout=10, keep=1000)

    assert result.kept == b"sh\n"
    assert result.exit_status == 0


async def test_the_timeout_ends_a_sleeping_command_on_the_server(fake_server):
    async with connect(fake_server.host, fake_server.port, "megoo", fake_server.host_key()) as conn:
        started = time.monotonic()
        result = await run_stdin_script(conn, "bash", b"sleep 30\n", timeout=1, keep=1000)

    assert time.monotonic() - started < 5
    assert result.exit_status == 124
    assert result.clock_ran_out is False
    assert fake_server.exec("pgrep", "-f", "sleep 30").returncode == 1


async def test_output_past_keep_is_counted_and_the_exit_status_still_read(fake_server):
    script = b"head -c 200000 /dev/zero\nexit 4\n"
    async with connect(fake_server.host, fake_server.port, "megoo", fake_server.host_key()) as conn:
        result = await run_stdin_script(conn, "bash", script, timeout=10, keep=1000)

    assert len(result.kept) == 1000
    assert result.output_bytes == 200000
    assert result.exit_status == 4


@pytest.mark.parametrize(
    "shell, timeout, keep",
    [("zsh", 10, 1000), ("bash", 0, 1000), ("bash", 86401, 1000), ("bash", 1.5, 1000), ("bash", 10, 0)],
    ids=["zsh", "timeout 0", "timeout 86401", "timeout 1.5", "keep 0"],
)
async def test_run_stdin_script_refuses_bad_arguments(shell, timeout, keep):
    class NoConnection:
        async def create_process(self, *args, **kwargs):
            raise AssertionError("a channel was opened")

    with pytest.raises(ValueError):
        await run_stdin_script(NoConnection(), shell, b"true\n", timeout=timeout, keep=keep)
