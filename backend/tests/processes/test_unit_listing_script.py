"""units.sh on the fake server: it calls systemctl as written, its output parses to the fixtures' units, and a server
without systemctl reads as not available."""

from app.processes.listing import LIST_TIMEOUT, MAX_OUTPUT, UNITS_SCRIPT, UnitsListing, read_units
from app.ssh import client


async def test_the_script_lists_the_units(fake_server):
    fake_server.clear_tool_log()
    async with client.connect(fake_server.host, fake_server.port, "megoo", fake_server.host_key()) as conn:
        result = await client.run_script(conn, UNITS_SCRIPT, timeout=LIST_TIMEOUT, max_output=MAX_OUTPUT)

    listing = read_units(result)
    assert isinstance(listing, UnitsListing)
    assert [unit.unit for unit in listing.units] == [
        "cron.service",
        "nginx.service",
        "rsync.service",
        "ssh.service",
        "systemd-tmpfiles-clean.service",
    ]
    assert fake_server.tool_log() == [
        "systemctl [show] [--no-pager] [--property=Id,Description,LoadState,ActiveState,SubState,UnitFileState,"
        "MemoryCurrent,StateChangeTimestampMonotonic,MainPID] [--] [*.service]",
        "systemctl [list-unit-files] [--type=service] [--no-legend] [--no-pager]",
    ]


async def test_the_script_is_not_available_without_systemctl(fake_server):
    with fake_server.hidden("/usr/local/bin/systemctl"):
        async with client.connect(fake_server.host, fake_server.port, "megoo", fake_server.host_key()) as conn:
            result = await client.run_script(conn, UNITS_SCRIPT, timeout=LIST_TIMEOUT, max_output=MAX_OUTPUT)

    assert read_units(result) == "not_available"
