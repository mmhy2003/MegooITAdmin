"""The two listing commands on the fake server: the units command calls systemctl as written and its output parses,
a server without systemctl reads as not available, and the files command prints only the readable regular files
that match a pattern."""

import secrets

from app.logs import listing
from app.logs.listing import UNITS_ARGV, failure_of, files_argv, parse_files, parse_units
from app.ssh import client


async def test_the_units_command_lists_the_services(fake_server):
    fake_server.clear_tool_log()
    async with client.connect(fake_server.host, fake_server.port, "megoo", fake_server.host_key()) as conn:
        result = await client.run_command(conn, UNITS_ARGV, timeout=15, max_output=listing.MAX_OUTPUT)

    assert result.exit_status == 0
    units, truncated = parse_units(result.output)
    assert [unit.unit for unit in units] == [
        "cron.service",
        "nginx.service",
        "ssh.service",
        "systemd-tmpfiles-clean.service",
    ]
    assert truncated is False
    assert fake_server.tool_log() == [
        "systemctl [list-units] [--type=service] [--all] [--plain] [--no-legend] [--no-pager]"
    ]


async def test_the_units_command_is_not_available_without_systemctl(fake_server):
    with fake_server.hidden("/usr/local/bin/systemctl"):
        async with client.connect(fake_server.host, fake_server.port, "megoo", fake_server.host_key()) as conn:
            result = await client.run_command(conn, UNITS_ARGV, timeout=15, max_output=listing.MAX_OUTPUT)

    assert failure_of(result.exit_status) == "not_available"


async def test_the_files_command_prints_the_readable_files_that_match(fake_server):
    d = f"/var/log/megoo-tests/list-{secrets.token_hex(4)}"
    fake_server.append(f"{d}/a.log", "")
    fake_server.append(f"{d}/b.log", "")
    assert fake_server.exec("mkdir", f"{d}/dir.log").returncode == 0
    fake_server.append(f"{d}/secret.log", "")
    assert fake_server.exec("chmod", "600", f"{d}/secret.log").returncode == 0
    assert fake_server.exec("touch", f"{d}/c d.log").returncode == 0
    fake_server.append(f"{d}/.hidden.log", "")
    patterns = [f"{d}/*.log", f"{d}/none-*.txt"]

    async with client.connect(fake_server.host, fake_server.port, "megoo", fake_server.host_key()) as conn:
        result = await client.run_command(conn, files_argv(patterns), timeout=15, max_output=listing.MAX_OUTPUT)

    assert result.exit_status == 0
    assert result.output.decode().splitlines() == [f"{d}/a.log", f"{d}/b.log", f"{d}/c d.log"]
    assert parse_files(result.output, patterns) == ([f"{d}/a.log", f"{d}/b.log"], False)
