import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.checks.models import KINDS, SeenContainer
from app.collector.checks import CHECKS, parse
from app.collector.checks.parse import MAX_LINE, CheckResult, NotAvailable, Outcome, clean, read
from app.metrics.samples import Reading
from app.ssh.client import ScriptResult

OK = b'{"status":"ok"}\n'
FIXTURES = Path(__file__).resolve().parents[3] / "tools" / "fake-server" / "fixtures"
DOCKER_PS = (FIXTURES / "docker_ps").read_bytes().splitlines()


class Echo(CheckResult):
    lines: list[str]


def echo(lines: list[bytes]) -> Echo:
    return Echo(lines=[line.decode() for line in lines])


def _done(output: bytes, exit_status: int | None = 0, truncated: bool = False) -> ScriptResult:
    return ScriptResult(exit_status=exit_status, output=output, truncated=truncated)


def test_ok_gives_the_parsed_body() -> None:
    outcome = read(echo, _done(OK + b"one\ntwo\n"))

    assert outcome == Outcome("ok", Echo(lines=["one", "two"]))


def test_ok_without_a_trailing_newline_keeps_the_last_line() -> None:
    assert read(echo, _done(OK + b"one\ntwo")) == Outcome("ok", Echo(lines=["one", "two"]))


def test_ok_with_no_body_gives_no_lines() -> None:
    assert read(echo, _done(OK)) == Outcome("ok", Echo(lines=[]))


@pytest.mark.parametrize("status", ["not_available", "denied"])
def test_not_available_and_denied_do_not_call_the_parser(status: str) -> None:
    def parser(lines: list[bytes]) -> CheckResult:
        raise AssertionError("the parser was called")

    outcome = read(parser, _done(f'{{"status":"{status}"}}\n'.encode()))

    assert outcome == Outcome(status)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "result",
    [
        _done(OK + b"one\n", exit_status=1),
        _done(OK + b"one\n", exit_status=None),
        _done(OK + b"one\n", truncated=True),
        _done(b""),
        _done(b'{"status":"maybe"}\n'),
        _done(b"not json\n"),
        _done(b'{"status":"ok","extra":1}\n'),
        _done(b'["ok"]\n'),
        _done(b'{"status":"timeout"}\n'),
        _done(b"\xff\xfe\n"),
    ],
    ids=["exit-1", "no-exit", "truncated", "empty", "maybe", "not-json", "extra-key", "list", "timeout", "bad-utf8"],
)
def test_a_bad_output_fails(result: ScriptResult) -> None:
    assert read(echo, result) == Outcome("failed")


def test_a_body_line_longer_than_max_line_fails() -> None:
    assert read(echo, _done(OK + b"x" * (MAX_LINE + 1) + b"\n")) == Outcome("failed")


def test_a_body_line_of_max_line_is_read() -> None:
    outcome = read(echo, _done(OK + b"x" * MAX_LINE + b"\n"))

    assert outcome.status == "ok"


def test_the_parser_raising_not_available_gives_not_available() -> None:
    def parser(lines: list[bytes]) -> CheckResult:
        raise NotAvailable

    assert read(parser, _done(OK + b"one\n")) == Outcome("not_available")


def test_the_parser_raising_value_error_fails() -> None:
    def parser(lines: list[bytes]) -> CheckResult:
        raise ValueError("bad")

    assert read(parser, _done(OK + b"one\n")) == Outcome("failed")


def test_a_validation_error_fails() -> None:
    def parser(lines: list[bytes]) -> CheckResult:
        return Echo(lines=1)  # type: ignore[arg-type]

    assert read(parser, _done(OK + b"one\n")) == Outcome("failed")


def test_a_result_is_frozen_and_refuses_unknown_fields() -> None:
    result = Echo(lines=["a"])

    with pytest.raises(ValueError):
        Echo(lines=["a"], other=1)  # type: ignore[call-arg]
    with pytest.raises(ValueError):
        result.lines = []  # type: ignore[misc]


def test_a_result_gives_its_data_and_no_readings() -> None:
    result = Echo(lines=["a"])

    assert result.data() == {"lines": ["a"]}
    assert result.readings(datetime.now(UTC)) == ()


def test_clean() -> None:
    assert clean("a" * 256) is None
    assert clean("a" * 255) == "a" * 255
    assert clean("bad\x00") is None
    assert clean("tab\there") is None
    assert clean("nginx") == "nginx"


def test_nothing_from_the_output_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    def parser(lines: list[bytes]) -> CheckResult:
        raise ValueError(lines[0].decode())

    caplog.set_level(logging.DEBUG)

    read(parser, _done(OK + b"secret-text\n"))
    read(echo, _done(b"secret-text\n"))
    read(echo, _done(OK + b"secret-text\n", exit_status=1))

    assert "secret-text" not in caplog.text


def _container(**fields: str) -> bytes:
    row = {"ID": "a" * 64, "Names": "one", "Image": "busybox", "Labels": "", "State": "running", "Status": "Up"}
    return json.dumps(row | fields).encode()


def test_containers_reads_the_fixture() -> None:
    result = parse.containers(DOCKER_PS)

    assert result.containers == (
        SeenContainer("1" * 64, "shop-web-1", "nginx:1.27", "shop", "web", "running", "Up 3 days (healthy)"),
        SeenContainer("2" * 64, "shop-db-1", "postgres:17", "shop", "db", "running", "Up 3 days"),
        SeenContainer(
            "3" * 64,
            "monitoring-grafana-1",
            "grafana/grafana:11.3.0",
            "monitoring",
            "grafana",
            "exited",
            "Exited (0) 2 hours ago",
        ),
        SeenContainer("4" * 64, "hello-adhoc", "busybox:1.37", None, None, "restarting", "Restarting (1) 5 seconds ago"),
    )
    assert (result.total, result.running, result.not_running) == (4, 2, 2)


def test_containers_data_leaves_the_list_out() -> None:
    assert parse.containers(DOCKER_PS).data() == {"total": 4, "running": 2, "not_running": 2}


def test_containers_readings() -> None:
    assert parse.containers(DOCKER_PS).readings(datetime.now(UTC)) == (
        Reading(metric="containers.running", value=2),
        Reading(metric="containers.not_running", value=2),
    )


def test_containers_an_unknown_state_is_unknown_and_not_running() -> None:
    result = parse.containers([_container(State="weird")])

    assert result.containers[0].state == "unknown"
    assert (result.total, result.running, result.not_running) == (1, 0, 1)


def test_containers_a_state_is_lowered() -> None:
    assert parse.containers([_container(State="Paused")]).containers[0].state == "paused"


def test_containers_a_project_label_in_the_middle_is_found() -> None:
    labels = "a=b,com.docker.compose.service=api,com.docker.compose.project=shop,c=d"

    seen = parse.containers([_container(Labels=labels)]).containers[0]

    assert (seen.compose_project, seen.compose_service) == ("shop", "api")


def test_containers_a_bad_project_label_is_no_project() -> None:
    seen = parse.containers([_container(Labels="com.docker.compose.project=a b")]).containers[0]

    assert seen.compose_project is None


def test_containers_the_first_name_is_kept() -> None:
    assert parse.containers([_container(Names="one,two")]).containers[0].name == "one"


@pytest.mark.parametrize(
    "fields",
    [
        {"Names": "bad\x01name"},
        {"Image": "bad\x01image"},
        {"Image": "x" * 256},
        {"ID": "not-an-id"},
        {"ID": "a" * 11},
        {"ID": "A" * 64},
    ],
    ids=["control-in-name", "control-in-image", "long-image", "bad-id", "short-id", "upper-id"],
)
def test_containers_a_bad_container_is_dropped_but_counted(fields: dict[str, str]) -> None:
    result = parse.containers([_container(**fields), _container(ID="b" * 12, State="exited")])

    assert [seen.container_id for seen in result.containers] == ["b" * 12]
    assert (result.total, result.running, result.not_running) == (2, 1, 1)


def test_containers_a_bad_status_is_empty() -> None:
    assert parse.containers([_container(Status="bad\x01")]).containers[0].status == ""


def test_containers_an_object_without_a_string_state_is_not_counted() -> None:
    result = parse.containers([_container(State=1), _container()])  # type: ignore[arg-type]

    assert (result.total, result.running, result.not_running) == (1, 1, 0)


def test_containers_keeps_500_and_counts_every_one() -> None:
    lines = [_container(ID=f"{i:064x}") for i in range(501)]

    result = parse.containers(lines)

    assert len(result.containers) == 500
    assert (result.total, result.running, result.not_running) == (501, 501, 0)


def test_containers_with_none_is_empty() -> None:
    result = parse.containers([])

    assert result.containers == ()
    assert (result.total, result.running, result.not_running) == (0, 0, 0)


@pytest.mark.parametrize("line", [b"not json", b'["a"]', b"1", b"\xff"], ids=["not-json", "list", "number", "bad-utf8"])
def test_containers_a_line_that_is_not_an_object_fails(line: bytes) -> None:
    with pytest.raises(ValueError):
        parse.containers([_container(), line])


def test_containers_through_read() -> None:
    outcome = read(parse.containers, _done(OK + b"\n".join(DOCKER_PS) + b"\n"))

    assert outcome.status == "ok"
    assert isinstance(outcome.result, parse.ContainersResult)
    assert outcome.result.running == 2


HZ = b'{"hz":100}'


def _proc(pid: int | str, ticks: int | str = 0, rss_kb: int | str = 0, name: str = "proc", user: str = "root") -> bytes:
    return f"{pid}\t{user}\t{ticks}\t{rss_kb}\t{name}".encode()


def test_processes_reads_cpu_and_memory() -> None:
    result = parse.processes([HZ, _proc(42, ticks=150, rss_kb=2048, name="nginx", user="www-data")])

    assert result.by_cpu == (
        parse.Proc(pid=42, name="nginx", user="www-data", cpu_percent=150.0, memory_bytes=2048 * 1024),
    )
    assert result.by_memory == result.by_cpu


def test_processes_uses_hz() -> None:
    result = parse.processes([b'{"hz":250}', _proc(1, ticks=50)])

    assert result.by_cpu[0].cpu_percent == 20.0


def test_processes_orders_by_cpu_and_by_memory_with_ties_by_pid() -> None:
    lines = [
        HZ,
        _proc(9, ticks=10, rss_kb=100),
        _proc(3, ticks=30, rss_kb=100),
        _proc(5, ticks=10, rss_kb=300),
        _proc(7, ticks=0, rss_kb=200),
    ]

    result = parse.processes(lines)

    assert [proc.pid for proc in result.by_cpu] == [3, 5, 9, 7]
    assert [proc.pid for proc in result.by_memory] == [5, 7, 3, 9]


def test_processes_keeps_five() -> None:
    lines = [HZ, *(_proc(pid, ticks=pid, rss_kb=10 - pid) for pid in range(1, 7))]

    result = parse.processes(lines)

    assert [proc.pid for proc in result.by_cpu] == [6, 5, 4, 3, 2]
    assert [proc.pid for proc in result.by_memory] == [1, 2, 3, 4, 5]


@pytest.mark.parametrize(
    "line",
    [
        _proc("abc"),
        _proc(0),
        _proc(-1),
        _proc(2, ticks=-1),
        _proc(2, ticks="x"),
        _proc(2, rss_kb=-1),
        _proc(2, name="bad\x07name"),
        _proc(2, name=""),
        _proc(2, name="x" * 256),
        _proc(2, user="bad\x07user"),
        b"2\troot\t0\t0",
        b"2\troot\t0\t0\tname\textra",
        b"\xff",
    ],
    ids=[
        "letters-pid",
        "zero-pid",
        "negative-pid",
        "negative-ticks",
        "letters-ticks",
        "negative-rss",
        "control-in-name",
        "empty-name",
        "long-name",
        "control-in-user",
        "four-fields",
        "six-fields",
        "bad-utf8",
    ],
)
def test_processes_a_bad_row_is_skipped(line: bytes) -> None:
    result = parse.processes([HZ, line, _proc(1)])

    assert [proc.pid for proc in result.by_cpu] == [1]


def test_processes_a_name_with_spaces_is_kept_whole() -> None:
    result = parse.processes([HZ, _proc(1, name="kworker/0:1 events")])

    assert result.by_cpu[0].name == "kworker/0:1 events"


def test_processes_with_none_is_empty() -> None:
    result = parse.processes([HZ])

    assert (result.by_cpu, result.by_memory) == ((), ())


def test_processes_has_no_readings() -> None:
    assert parse.processes([HZ, _proc(1, ticks=5)]).readings(datetime.now(UTC)) == ()


@pytest.mark.parametrize(
    "lines",
    [[], [_proc(1)], [b'{"hz":0}'], [b'{"hz":-100}'], [b'{"hz":"100"}'], [b'{"hz":1.5}'], [b'{"hz":true}'], [b"[100]"]],
    ids=["empty", "no-hz", "zero", "negative", "string", "float", "bool", "list"],
)
def test_processes_without_a_good_hz_line_fails(lines: list[bytes]) -> None:
    with pytest.raises(ValueError):
        parse.processes(lines)


def test_processes_a_missing_hz_line_fails_through_read() -> None:
    assert read(parse.processes, _done(OK + _proc(1) + b"\n")) == Outcome("failed")


def test_processes_through_read() -> None:
    outcome = read(parse.processes, _done(OK + HZ + b"\n" + _proc(1, ticks=150) + b"\n"))

    assert outcome.status == "ok"
    assert isinstance(outcome.result, parse.ProcessesResult)
    assert outcome.result.by_cpu[0].cpu_percent == 150.0


SYSTEMCTL = (FIXTURES / "systemctl_list-units").read_bytes().splitlines()


def _unit(name: str, active: str = "active", sub: str = "running", description: str = "A unit") -> bytes:
    return f"{name} loaded {active} {sub} {description}".encode()


def test_services_reads_the_fixture() -> None:
    result = parse.services(SYSTEMCTL)

    assert (result.total, result.running, result.failed) == (4, 2, 1)
    assert result.failed_units == (
        parse.Unit(unit="nginx.service", description="A high performance web server and a reverse proxy server"),
    )


def test_services_a_line_without_a_description_is_counted() -> None:
    result = parse.services([b"broken.service loaded failed failed"])

    assert (result.total, result.running, result.failed) == (1, 0, 1)
    assert result.failed_units == (parse.Unit(unit="broken.service", description=""),)


def test_services_keeps_50_failed_units_sorted_and_counts_every_one() -> None:
    lines = [_unit(f"unit-{i:02}.service", "failed", "failed") for i in reversed(range(60))]

    result = parse.services(lines)

    assert [unit.unit for unit in result.failed_units] == [f"unit-{i:02}.service" for i in range(50)]
    assert (result.total, result.failed) == (60, 60)


@pytest.mark.parametrize(
    "line",
    [b"garbage", b"cron.service loaded active", _unit("cron.timer"), b"", b"\xff\xfe loaded active running x"],
    ids=["garbage", "three-fields", "not-a-service", "empty", "bad-utf8"],
)
def test_services_a_line_that_is_not_a_service_is_skipped(line: bytes) -> None:
    result = parse.services([line, _unit("cron.service")])

    assert (result.total, result.running, result.failed) == (1, 1, 0)


def test_services_a_failed_unit_with_a_bad_name_is_counted_but_not_listed() -> None:
    result = parse.services([_unit("bad\x01.service", "failed", "failed")])

    assert (result.total, result.failed, result.failed_units) == (1, 1, ())


def test_services_a_bad_description_is_empty() -> None:
    result = parse.services([_unit("x.service", "failed", "failed", description="bad\x07text")])

    assert result.failed_units == (parse.Unit(unit="x.service", description=""),)


def test_services_readings() -> None:
    assert parse.services(SYSTEMCTL).readings(datetime.now(UTC)) == (Reading(metric="services.failed", value=1),)


def test_services_through_read() -> None:
    outcome = read(parse.services, _done(OK + b"\n".join(SYSTEMCTL) + b"\n"))

    assert outcome.status == "ok"
    assert isinstance(outcome.result, parse.ServicesResult)
    assert outcome.result.failed == 1


def test_logins_reads_the_total_and_the_sources() -> None:
    result = parse.logins([b"total 7", b"5 203.0.113.9", b"2 2001:db8::1"])

    assert result.failed_24h == 7
    assert result.top_sources == (
        parse.Source(address="203.0.113.9", count=5),
        parse.Source(address="2001:db8::1", count=2),
    )


@pytest.mark.parametrize(
    "line",
    [b"3 not-an-ip", b"0 203.0.113.9", b"-1 203.0.113.9", b"x 203.0.113.9", b"3", b"3 203.0.113.9 extra", b"\xff 1"],
    ids=["not-an-ip", "zero", "negative", "not-a-count", "no-address", "extra-word", "bad-utf8"],
)
def test_logins_a_bad_source_is_skipped(line: bytes) -> None:
    result = parse.logins([b"total 4", line, b"1 198.51.100.7"])

    assert result.failed_24h == 4
    assert result.top_sources == (parse.Source(address="198.51.100.7", count=1),)


def test_logins_an_address_is_kept_in_its_usual_form() -> None:
    result = parse.logins([b"total 1", b"1 2001:DB8:0::1"])

    assert result.top_sources == (parse.Source(address="2001:db8::1", count=1),)


def test_logins_keeps_the_first_five_sources() -> None:
    lines = [b"total 80"] + [f"{10 - i} 192.0.2.{i}".encode() for i in range(8)]

    result = parse.logins(lines)

    assert [source.address for source in result.top_sources] == [f"192.0.2.{i}" for i in range(5)]


@pytest.mark.parametrize("lines", [[], [b"5 203.0.113.9"], [b"total x"], [b"total -1"], [b"total"]])
def test_logins_without_a_total_is_an_error(lines: list[bytes]) -> None:
    with pytest.raises(ValueError):
        parse.logins(lines)


def test_logins_without_a_total_fails_through_read() -> None:
    assert read(parse.logins, _done(OK + b"5 203.0.113.9\n")) == Outcome("failed")


def test_logins_readings() -> None:
    result = parse.logins([b"total 7"])

    assert result.readings(datetime.now(UTC)) == (Reading(metric="logins.failed_24h", value=7),)


def test_logins_through_read() -> None:
    outcome = read(parse.logins, _done(OK + b"total 7\n5 203.0.113.9\n"))

    assert outcome == Outcome(
        "ok", parse.LoginsResult(failed_24h=7, top_sources=(parse.Source(address="203.0.113.9", count=5),))
    )


APT = [b"manager apt", b"pending 2", b"security 1", b"reboot 0", b"refreshed 1764100000"]


def test_updates_reads_an_apt_body() -> None:
    result = parse.updates(APT)

    assert result == parse.UpdatesResult(
        manager="apt",
        pending=2,
        security=1,
        reboot_required=False,
        lists_refreshed_at=datetime.fromtimestamp(1764100000, UTC),
    )


@pytest.mark.parametrize("missing", [b"pending 2", b"security 1", b"reboot 0"])
def test_updates_apt_needs_pending_security_and_reboot(missing: bytes) -> None:
    with pytest.raises(ValueError):
        parse.updates([line for line in APT if line != missing])


@pytest.mark.parametrize("line", [b"pending x", b"security -1", b"reboot 2", b"reboot yes"])
def test_updates_apt_bad_values_are_errors(line: bytes) -> None:
    key = line.split(b" ")[0]
    with pytest.raises(ValueError):
        parse.updates([kept for kept in APT if not kept.startswith(key + b" ")] + [line])


@pytest.mark.parametrize("lines", [[], [b"manager yum", b"pending 1"], [b"pending 1"]])
def test_updates_needs_a_known_manager(lines: list[bytes]) -> None:
    with pytest.raises(ValueError):
        parse.updates(lines)


def test_updates_ignores_unknown_keys() -> None:
    assert parse.updates([*APT, b"colour blue", b"oddline"]) == parse.updates(APT)


def test_updates_reads_a_dnf_body_with_updates() -> None:
    result = parse.updates([b"manager dnf", b"exit 100", b"pending 3", b"security 1"])

    assert result == parse.UpdatesResult(
        manager="dnf", pending=3, security=1, reboot_required=None, lists_refreshed_at=None
    )


def test_updates_dnf_exit_0_has_nothing_pending() -> None:
    result = parse.updates([b"manager dnf", b"exit 0", b"pending 0", b"security 0"])

    assert result.pending == 0


def test_updates_dnf_exit_100_needs_a_pending_count() -> None:
    with pytest.raises(ValueError):
        parse.updates([b"manager dnf", b"exit 100"])


def test_updates_dnf_another_exit_is_not_available() -> None:
    with pytest.raises(NotAvailable):
        parse.updates([b"manager dnf", b"exit 1", b"pending 0"])


def test_updates_dnf_another_exit_is_not_available_through_read() -> None:
    assert read(parse.updates, _done(OK + b"manager dnf\nexit 1\npending 0\n")) == Outcome("not_available")


def test_updates_dnf_without_security_has_no_security_reading() -> None:
    result = parse.updates([b"manager dnf", b"exit 100", b"pending 3"])

    assert result.security is None
    assert result.readings(datetime.now(UTC)) == (Reading(metric="updates.pending", value=3),)


@pytest.mark.parametrize("value", [b"x", b"", b"1.5"])
def test_updates_a_bad_refreshed_time_is_none(value: bytes) -> None:
    lines = [line for line in APT if not line.startswith(b"refreshed")] + [b"refreshed " + value]

    assert parse.updates(lines).lists_refreshed_at is None


def test_updates_readings() -> None:
    result = parse.updates([b"manager apt", b"pending 4", b"security 2", b"reboot 1"])

    assert result.reboot_required is True
    assert result.readings(datetime.now(UTC)) == (
        Reading(metric="updates.pending", value=4),
        Reading(metric="updates.security", value=2),
        Reading(metric="updates.reboot_required", value=1.0),
    )


def test_updates_through_read() -> None:
    outcome = read(parse.updates, _done(OK + b"\n".join(APT) + b"\n"))

    assert outcome == Outcome("ok", parse.updates(APT))


def test_updates_dnf_reads_a_reboot_flag_when_there_is_one() -> None:
    assert parse.updates([b"manager dnf", b"exit 0", b"reboot 1"]).reboot_required is True


FINGERPRINT = ":".join(["AB"] * 32)


def _cert(
    port: int | str = 443,
    subject: str = "CN=example.com",
    issuer: str = "CN=Example CA,O=Example",
    not_after: str = "Nov 25 12:00:00 2027 GMT",
    fingerprint: str = FINGERPRINT,
    fingerprint_key: str = "sha256 Fingerprint",
) -> list[bytes]:
    return [
        f"port {port}".encode(),
        f"subject={subject}".encode(),
        f"issuer={issuer}".encode(),
        f"notAfter={not_after}".encode(),
        f"{fingerprint_key}={fingerprint}".encode(),
    ]


def test_certificates_reads_a_block() -> None:
    result = parse.certificates(_cert())

    assert result == parse.CertificatesResult(
        certificates=(
            parse.Cert(
                port=443,
                subject="CN=example.com",
                issuer="CN=Example CA,O=Example",
                not_after=datetime(2027, 11, 25, 12, 0, tzinfo=UTC),
                fingerprint_sha256=FINGERPRINT,
            ),
        )
    )


def test_certificates_reads_a_single_digit_day_as_utc() -> None:
    (cert,) = parse.certificates(_cert(not_after="Dec  5 12:00:00 2027 GMT")).certificates

    assert cert.not_after == datetime(2027, 12, 5, 12, 0, tzinfo=UTC)
    assert cert.not_after.utcoffset() == timedelta(0)


def test_certificates_reads_the_openssl_1_1_fingerprint_key() -> None:
    result = parse.certificates(_cert(fingerprint_key="SHA256 Fingerprint"))

    assert [cert.fingerprint_sha256 for cert in result.certificates] == [FINGERPRINT]


def test_certificates_keys_are_matched_without_regard_to_case() -> None:
    lines = [
        b"port 443",
        b"Subject=CN=a",
        b"ISSUER=CN=b",
        b"notafter=Nov 25 12:00:00 2027 GMT",
        b"SHA256 FINGERPRINT=" + FINGERPRINT.encode(),
    ]

    assert [cert.subject for cert in parse.certificates(lines).certificates] == ["CN=a"]


def test_certificates_keeps_the_fingerprint_upper_case() -> None:
    result = parse.certificates(_cert(fingerprint=FINGERPRINT.lower()))

    assert [cert.fingerprint_sha256 for cert in result.certificates] == [FINGERPRINT]


@pytest.mark.parametrize("field", ["subject=", "issuer=", "notAfter=", "sha256 Fingerprint="])
def test_certificates_a_block_without_a_field_is_dropped(field: str) -> None:
    lines = [line for line in _cert(port=443) if not line.startswith(field.encode())] + _cert(port=8443)

    assert [cert.port for cert in parse.certificates(lines).certificates] == [8443]


@pytest.mark.parametrize(
    "fields",
    [
        {"subject": "CN=bad\x1b[31m"},
        {"issuer": "CN=" + "x" * 300},
        {"not_after": "tomorrow"},
        {"fingerprint": "AB:CD"},
        {"fingerprint": ":".join(["ZZ"] * 32)},
        {"fingerprint": FINGERPRINT + ":"},
    ],
)
def test_certificates_a_bad_block_is_dropped(fields: dict[str, str]) -> None:
    lines = _cert(port=443, **fields) + _cert(port=8443)

    assert [cert.port for cert in parse.certificates(lines).certificates] == [8443]


@pytest.mark.parametrize("port", ["0", "65536", "x", "-1", "", "443 444"])
def test_certificates_lines_before_a_good_port_line_are_skipped(port: str) -> None:
    lines = _cert(port=port) + _cert(port=993)

    assert [cert.port for cert in parse.certificates(lines).certificates] == [993]


def test_certificates_keeps_the_first_16() -> None:
    lines = [line for port in range(1, 21) for line in _cert(port=port)]

    assert [cert.port for cert in parse.certificates(lines).certificates] == list(range(1, 17))


def test_certificates_with_none_is_empty() -> None:
    assert parse.certificates([]) == parse.CertificatesResult(certificates=())


def test_certificates_readings_count_whole_days_left() -> None:
    now = datetime(2026, 11, 26, 12, 0, tzinfo=UTC)
    lines = _cert(port=443, not_after="Dec  7 00:00:00 2026 GMT") + _cert(
        port=8443, not_after="Nov 25 00:00:00 2026 GMT"
    )

    readings = parse.certificates(lines).readings(now)

    assert readings == (
        Reading(metric="cert.days_left", instance="443", value=10),
        Reading(metric="cert.days_left", instance="8443", value=-2),
        Reading(metric="cert.days_left", instance="", value=-2),
    )


def test_certificates_without_any_have_no_readings() -> None:
    assert parse.certificates([]).readings(datetime.now(UTC)) == ()


def test_certificates_through_read() -> None:
    outcome = read(parse.certificates, _done(OK + b"\n".join(_cert()) + b"\n"))

    assert outcome == Outcome("ok", parse.certificates(_cert()))


SYSTEM = [
    b"os Debian GNU/Linux 13 (trixie)",
    b"kernel 6.12.48+deb13-amd64",
    b"cpus 4",
    b"memory_kb 16384000",
    b"disk 51200000 /",
    b"disk 1048576 /boot",
    b"port 0016",
    b"port 1F90",
]


def test_system_reads_a_whole_output() -> None:
    result = parse.system(SYSTEM)

    assert result == parse.SystemResult(
        os="Debian GNU/Linux 13 (trixie)",
        kernel="6.12.48+deb13-amd64",
        cpus=4,
        memory_bytes=16384000 * 1024,
        disks=(parse.Disk(mount="/", size_bytes=51200000 * 1024), parse.Disk(mount="/boot", size_bytes=1048576 * 1024)),
        ports=(22, 8080),
    )
    assert result.readings(datetime.now(UTC)) == ()


def test_system_a_port_of_two_address_families_is_listed_once() -> None:
    lines = [*SYSTEM[:4], b"port 1F90", b"port 0016", b"port 0016"]

    assert parse.system(lines).ports == (22, 8080)


def test_system_a_mount_with_a_space_is_kept_whole() -> None:
    lines = [*SYSTEM[:4], b"disk 1024 /mnt/my disk"]

    assert parse.system(lines).disks == (parse.Disk(mount="/mnt/my disk", size_bytes=1024 * 1024),)


@pytest.mark.parametrize("key", ["os", "kernel"])
def test_system_a_control_character_in_a_name_is_failed(key: str) -> None:
    lines = [line for line in SYSTEM if not line.startswith(key.encode())] + [f"{key} bad\x1b[31m".encode()]

    assert read(parse.system, _done(OK + b"\n".join(lines) + b"\n")) == Outcome("failed")


@pytest.mark.parametrize("key", ["os", "kernel", "cpus", "memory_kb"])
@pytest.mark.parametrize("value", [None, ""], ids=["missing", "empty"])
def test_system_without_a_required_key_is_failed(key: str, value: str | None) -> None:
    lines = [line for line in SYSTEM if not line.startswith(key.encode())]
    if value is not None:
        lines.append(f"{key} {value}".encode())

    assert read(parse.system, _done(OK + b"\n".join(lines) + b"\n")) == Outcome("failed")


@pytest.mark.parametrize("line", [b"cpus 0", b"cpus four", b"memory_kb -1", b"memory_kb 0"])
def test_system_a_bad_count_is_failed(line: bytes) -> None:
    key = line.split()[0]
    lines = [line, *(kept for kept in SYSTEM if not kept.startswith(key))]

    assert read(parse.system, _done(OK + b"\n".join(lines) + b"\n")) == Outcome("failed")


@pytest.mark.parametrize(
    "line",
    [
        b"disk - /mnt",
        b"disk 1024",
        b"disk 1024 ",
        b"disk 1024 /mnt/\x1b[31m",
        b"disk 1024 /" + b"x" * 300,
        b"port 0000",
        b"port 10016",
        b"port 0x16",
        b"port",
        b"colour blue",
    ],
)
def test_system_a_bad_disk_or_port_line_is_dropped(line: bytes) -> None:
    assert parse.system([*SYSTEM, line]) == parse.system(SYSTEM)


def test_system_keeps_the_first_30_disks_and_100_ports_in_order() -> None:
    disks = [f"disk 1024 /data/{n:02}".encode() for n in reversed(range(40))]
    ports = [f"port {n:04X}".encode() for n in reversed(range(1, 121))]

    result = parse.system([*SYSTEM[:4], *disks, *ports])

    assert [disk.mount for disk in result.disks] == [f"/data/{n:02}" for n in range(30)]
    assert result.ports == tuple(range(1, 101))


def test_checks_are_in_the_api_order() -> None:
    assert [check.kind for check in CHECKS] == list(KINDS)


def test_the_certificates_check_sends_the_server_name() -> None:
    check = next(check for check in CHECKS if check.kind == "certificates")

    assert (check.kind, check.every, check.timeout, check.server_name) == ("certificates", 21600, 60, True)
    assert check.parse is parse.certificates


def test_the_system_check_runs_every_hour() -> None:
    check = CHECKS[-1]

    assert (check.kind, check.every, check.timeout, check.server_name) == ("system", 3600, 30, False)
    assert check.parse is parse.system
