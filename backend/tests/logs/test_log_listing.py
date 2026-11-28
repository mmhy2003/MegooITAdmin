"""The listing commands and how their output is read: the units the parser keeps and their states, the files it
keeps, the caps, cut output, the patterns the files command takes, and what an exit status means."""

from pathlib import Path

import pytest

from app.logs import listing
from app.logs.listing import FILES_SCRIPT, ListedUnit, failure_of, files_argv, parse_files, parse_units, unit_state

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = ROOT / "tools" / "fake-server" / "fixtures" / "systemctl_list-units"
NGINX = ["/var/log/nginx/*.log"]


def test_parse_units_reads_the_fixture():
    units, truncated = parse_units(FIXTURE.read_bytes())

    assert units == [
        ListedUnit(unit="cron.service", description="Regular background program processing daemon", state="running"),
        ListedUnit(
            unit="nginx.service",
            description="A high performance web server and a reverse proxy server",
            state="failed",
        ),
        ListedUnit(unit="ssh.service", description="OpenBSD Secure Shell server", state="running"),
        ListedUnit(
            unit="systemd-tmpfiles-clean.service", description="Cleanup of Temporary Directories", state="inactive"
        ),
    ]
    assert truncated is False


@pytest.mark.parametrize(
    "line",
    [
        "gone.service not-found inactive dead gone.service",
        "foo.socket loaded active listening Foo socket",
        "-x.service loaded active running Bad name",
        "short.service loaded active",
    ],
)
def test_parse_units_drops_a_line_it_does_not_keep(line):
    output = f"cron.service loaded active running Cron\n{line}\n".encode()

    units, _ = parse_units(output)

    assert [unit.unit for unit in units] == ["cron.service"]


def test_parse_units_empties_a_description_with_a_control_character():
    units, _ = parse_units(b"a.service loaded active running bad \x1b[31m red\n")

    assert units[0].description == ""


def test_parse_units_gives_an_empty_description_when_there_is_none():
    units, _ = parse_units(b"a.service loaded active running\n")

    assert units == [ListedUnit(unit="a.service", description="", state="running")]


@pytest.mark.parametrize(
    ("active", "sub", "state"),
    [
        ("active", "exited", "active"),
        ("activating", "start", "activating"),
        ("failed", "failed", "failed"),
        ("active", "running", "running"),
        ("weird", "x", "unknown"),
    ],
)
def test_unit_state(active, sub, state):
    assert unit_state(active, sub) == state
    units, _ = parse_units(f"a.service loaded {active} {sub} A\n".encode())
    assert units[0].state == state


def test_parse_units_keeps_the_first_units_by_name_when_there_are_too_many(monkeypatch):
    monkeypatch.setattr(listing, "MAX_UNITS", 3)
    output = b"".join(f"u{n}.service loaded active running U\n".encode() for n in (4, 2, 3, 1))

    units, truncated = parse_units(output)

    assert [unit.unit for unit in units] == ["u1.service", "u2.service", "u3.service"]
    assert truncated is True


def test_parse_units_drops_the_last_line_of_cut_output():
    output = b"a.service loaded active running A\nb.service loaded active running B\nc.serv"

    units, truncated = parse_units(output, cut=True)

    assert [unit.unit for unit in units] == ["a.service", "b.service"]
    assert truncated is True


def test_parse_files_keeps_the_paths_that_pass_the_rules_and_match_a_pattern():
    output = (
        b"/var/log/nginx/b.log\n/var/log/nginx/a.log\n/var/log/nginx/a b.log\n/var/log/nginx/../x.log\n"
        b"/var/log/other.log\n/var/log/nginx/sub/a.log\n/var/log/nginx/a.log\n"
    )

    files, truncated = parse_files(output, NGINX)

    assert files == ["/var/log/nginx/a.log", "/var/log/nginx/b.log"]
    assert truncated is False


def test_parse_files_keeps_the_first_files_by_name_when_there_are_too_many(monkeypatch):
    monkeypatch.setattr(listing, "MAX_FILES", 2)
    output = b"/var/log/nginx/c.log\n/var/log/nginx/a.log\n/var/log/nginx/b.log\n"

    files, truncated = parse_files(output, NGINX)

    assert files == ["/var/log/nginx/a.log", "/var/log/nginx/b.log"]
    assert truncated is True


def test_parse_files_drops_the_last_line_of_cut_output():
    files, truncated = parse_files(b"/var/log/nginx/a.log\n/var/log/nginx/b.l", NGINX, cut=True)

    assert files == ["/var/log/nginx/a.log"]
    assert truncated is True


def test_files_argv_passes_the_patterns_after_the_script():
    argv = files_argv(["/var/log/*.log"])

    assert argv == ["timeout", "10", "sh", "-c", FILES_SCRIPT, "megoo-files", "/var/log/*.log"]


@pytest.mark.parametrize("pattern", ["/var/log/a b", "/*", "/var/log/[ab].log"])
def test_files_argv_refuses_a_pattern_that_fails_the_rules(pattern):
    with pytest.raises(ValueError):
        files_argv(["/var/log/*.log", pattern])


@pytest.mark.parametrize(
    ("exit_status", "reason"),
    [(0, None), (127, "not_available"), (124, "timeout"), (1, "failed"), (None, "failed")],
)
def test_failure_of(exit_status, reason):
    assert failure_of(exit_status) == reason
