"""A server's units as units.sh prints them, the unit rule, and a unit's last log lines (app.processes.listing)."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.logs.sources import JOURNAL_FIELDS
from app.processes.listing import (
    LogLine,
    Unit,
    UnitsListing,
    check_unit,
    lines_argv,
    read_lines,
    read_units,
)
from app.ssh.client import ScriptResult

OK = b'{"status":"ok"}\n'
BTIME = 1733400000
BOOT = datetime.fromtimestamp(BTIME, UTC)
FIXTURES = Path(__file__).resolve().parents[3] / "tools" / "fake-server" / "fixtures"
SHOW = (FIXTURES / "systemctl_show").read_bytes()
FILES = (FIXTURES / "systemctl_list-unit-files").read_bytes()
READ_AT = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)


def done(output: bytes, exit_status: int | None = 0, truncated: bool = False) -> ScriptResult:
    return ScriptResult(exit_status=exit_status, output=output, truncated=truncated)


def framed(show: bytes = SHOW, files: bytes = FILES, *, end: bool = True) -> bytes:
    return OK + f"#B\t{BTIME}\n".encode() + show + b"#F\n" + files + (b"#E\n" if end else b"")


def block(unit: str, *, description: str = "A unit", load: str = "loaded") -> bytes:
    return (
        f"Id={unit}\nDescription={description}\nLoadState={load}\nActiveState=active\nSubState=running\n"
        "UnitFileState=enabled\nMemoryCurrent=1024\nStateChangeTimestampMonotonic=1000000\nMainPID=10\n\n"
    ).encode()


def by_name(listing: UnitsListing) -> dict[str, Unit]:
    return {unit.unit: unit for unit in listing.units}


def test_the_fixtures_give_the_five_units_by_name() -> None:
    listing = read_units(done(framed()))

    assert isinstance(listing, UnitsListing)
    assert [unit.unit for unit in listing.units] == [
        "cron.service",
        "nginx.service",
        "rsync.service",
        "ssh.service",
        "systemd-tmpfiles-clean.service",
    ]
    assert listing.truncated is False
    units = by_name(listing)
    assert units["cron.service"] == Unit(
        unit="cron.service",
        description="Regular background program processing daemon",
        state="running",
        sub="running",
        enabled="enabled",
        memory_bytes=1048576,
        since=BOOT + timedelta(seconds=5),
        main_pid=612,
    )
    assert units["ssh.service"].state == "running"
    assert units["ssh.service"].memory_bytes == 4194304
    assert units["ssh.service"].main_pid == 812
    nginx = units["nginx.service"]
    assert (nginx.state, nginx.sub, nginx.memory_bytes, nginx.main_pid) == ("failed", "failed", None, None)
    assert nginx.since == BOOT + timedelta(seconds=9)
    tmpfiles = units["systemd-tmpfiles-clean.service"]
    assert (tmpfiles.state, tmpfiles.enabled, tmpfiles.since) == ("inactive", "static", None)
    assert tmpfiles.memory_bytes is None


def test_an_installed_unit_that_is_not_loaded_is_inactive_with_its_file_state() -> None:
    units = by_name(read_units(done(framed())))

    assert units["rsync.service"] == Unit(
        unit="rsync.service",
        description="",
        state="inactive",
        sub="dead",
        enabled="disabled",
        memory_bytes=None,
        since=None,
        main_pid=None,
    )


def test_a_template_is_left_out() -> None:
    assert "getty@.service" not in by_name(read_units(done(framed())))


def test_a_unit_that_is_not_found_is_left_out() -> None:
    listing = read_units(done(framed(SHOW + b"\n" + block("gone.service", load="not-found"), b"")))

    assert "gone.service" not in by_name(listing)


def test_a_description_with_a_control_character_becomes_empty() -> None:
    listing = read_units(done(framed(block("odd.service", description="bad\x1b[31m"), b"")))

    assert by_name(listing)["odd.service"].description == ""


def test_memory_of_systemd_s_no_value_or_not_a_number_is_none() -> None:
    show = block("a.service").replace(b"MemoryCurrent=1024", f"MemoryCurrent={2**64 - 1}".encode())
    show += block("b.service").replace(b"MemoryCurrent=1024", b"MemoryCurrent=lots")
    units = by_name(read_units(done(framed(show, b""))))

    assert units["a.service"].memory_bytes is None
    assert units["b.service"].memory_bytes is None


def test_a_state_change_too_far_from_boot_has_no_time() -> None:
    show = block("far.service").replace(
        b"StateChangeTimestampMonotonic=1000000", f"StateChangeTimestampMonotonic={10**18}".encode()
    )

    assert by_name(read_units(done(framed(show, b""))))["far.service"].since is None


def test_a_boot_time_out_of_range_fails() -> None:
    output = framed().replace(f"#B\t{BTIME}".encode(), f"#B\t{10**20}".encode())

    assert read_units(done(output)) == "failed"


def test_more_than_the_limit_gives_the_first_thousand_and_truncated() -> None:
    files = b"".join(f"unit-{i:04}.service enabled enabled\n".encode() for i in range(1001))
    listing = read_units(done(framed(b"", files)))

    assert len(listing.units) == 1000
    assert listing.units[-1].unit == "unit-0999.service"
    assert listing.truncated is True


def test_not_available_is_its_status() -> None:
    assert read_units(done(b'{"status":"not_available"}\n')) == "not_available"


def test_timeout_s_exit_status_is_a_timeout() -> None:
    assert read_units(done(framed(end=False), exit_status=124)) == "timeout"


def test_a_missing_end_mark_fails() -> None:
    assert read_units(done(framed(end=False))) == "failed"


def test_a_missing_boot_time_fails() -> None:
    assert read_units(done(OK + SHOW + b"#F\n#E\n")) == "failed"


def test_lines_after_the_end_mark_fail() -> None:
    assert read_units(done(framed() + b"more\n")) == "failed"


@pytest.mark.parametrize("unit", ["cron.service", "getty@tty1.service"])
def test_check_unit_accepts_a_service(unit: str) -> None:
    assert check_unit(unit) == unit


@pytest.mark.parametrize("unit", ["getty@.service", "cron.socket", "-x.service", "a b.service", ""])
def test_check_unit_refuses_anything_else(unit: str) -> None:
    with pytest.raises(ValueError):
        check_unit(unit)


def test_lines_argv_reads_the_unit_s_last_lines_as_json() -> None:
    assert lines_argv("cron.service") == [
        "timeout", "10", "journalctl", "--no-pager", "-o", "json", f"--output-fields={JOURNAL_FIELDS}",
        "-n", "20", "-u", "cron.service",
    ]


def test_lines_argv_checks_the_unit() -> None:
    with pytest.raises(ValueError):
        lines_argv("getty@.service")


def entry(seconds: int, priority: str, message: str) -> bytes:
    stamp = str((BTIME + seconds) * 1_000_000)
    return json.dumps({"__REALTIME_TIMESTAMP": stamp, "PRIORITY": priority, "MESSAGE": message}).encode()


def test_read_lines_reads_journal_entries_and_plain_text() -> None:
    output = entry(1, "3", "cron failed") + b"\n" + entry(2, "6", "cron started") + b"\n-- No entries --\n"

    assert read_lines(done(output), READ_AT) == [
        LogLine(time=BOOT + timedelta(seconds=1), priority="err", text="cron failed"),
        LogLine(time=BOOT + timedelta(seconds=2), priority="info", text="cron started"),
        LogLine(time=READ_AT, priority=None, text="-- No entries --"),
    ]


def test_read_lines_drops_a_cut_last_line() -> None:
    output = entry(1, "3", "whole") + b"\n" + entry(2, "3", "cut")[:20]

    assert [line.text for line in read_lines(done(output, truncated=True), READ_AT)] == ["whole"]


def test_read_lines_of_nothing_is_empty() -> None:
    assert read_lines(done(b""), READ_AT) == []


@pytest.mark.parametrize(("exit_status", "failure"), [(127, "not_available"), (124, "timeout"), (1, "failed")])
def test_read_lines_fails_as_the_exit_status_says(exit_status: int, failure: str) -> None:
    assert read_lines(done(b"", exit_status=exit_status), READ_AT) == failure
