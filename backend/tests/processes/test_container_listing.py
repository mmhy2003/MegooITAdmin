"""A server's containers as containers.sh prints them, with CPU time and memory, and the container-id rule
(app.processes.listing)."""

from pathlib import Path

from app.processes.listing import CONTAINER_ID, ContainersListing, LiveContainer, read_containers
from app.ssh.client import ScriptResult

OK = b'{"status":"ok"}\n'
FIXTURES = Path(__file__).resolve().parents[3] / "tools" / "fake-server" / "fixtures"
DOCKER_PS = (FIXTURES / "docker_ps").read_bytes()
WEB = "1" * 64
DB = "2" * 64
GRAFANA = "3" * 64


def done(output: bytes, exit_status: int | None = 0, truncated: bool = False) -> ScriptResult:
    return ScriptResult(exit_status=exit_status, output=output, truncated=truncated)


def framed(numbers: bytes = b"", *, listed: bytes = DOCKER_PS, end: bool = True) -> bytes:
    return OK + b"#C\t12345.67\n" + listed + b"#N\n" + numbers + (b"#E\n" if end else b"")


def by_name(listing: ContainersListing) -> dict[str, LiveContainer]:
    return {container.name: container for container in listing.containers}


def test_the_fixture_gives_the_containers_and_the_numbers_of_a_running_one() -> None:
    listing = read_containers(done(framed(f"N\t{WEB}\t5000000\t104857600\t4857600\n".encode())))

    assert isinstance(listing, ContainersListing)
    assert listing.clock == 12345.67
    assert [container.name for container in listing.containers] == [
        "shop-web-1",
        "shop-db-1",
        "monitoring-grafana-1",
        "hello-adhoc",
    ]
    assert by_name(listing)["shop-web-1"] == LiveContainer(
        container_id=WEB,
        name="shop-web-1",
        image="nginx:1.27",
        compose_project="shop",
        compose_service="web",
        state="running",
        status="Up 3 days (healthy)",
        cpu_usec=5000000,
        memory_bytes=100000000,
    )


def test_a_running_container_without_numbers_has_none() -> None:
    listing = read_containers(done(framed()))

    assert isinstance(listing, ContainersListing)
    db = by_name(listing)["shop-db-1"]
    assert (db.state, db.cpu_usec, db.memory_bytes) == ("running", None, None)


def test_a_container_not_running_has_no_numbers_even_with_a_line() -> None:
    listing = read_containers(done(framed(f"N\t{GRAFANA}\t5000000\t104857600\t0\n".encode())))

    assert isinstance(listing, ContainersListing)
    grafana = by_name(listing)["monitoring-grafana-1"]
    assert (grafana.state, grafana.cpu_usec, grafana.memory_bytes) == ("exited", None, None)


def test_a_line_with_a_word_for_a_number_is_skipped() -> None:
    numbers = f"N\t{WEB}\tmany\t104857600\t0\nN\t{DB}\t7\t8\t\n".encode()

    listing = read_containers(done(framed(numbers)))

    assert isinstance(listing, ContainersListing)
    containers = by_name(listing)
    assert (containers["shop-web-1"].cpu_usec, containers["shop-web-1"].memory_bytes) == (None, None)
    assert (containers["shop-db-1"].cpu_usec, containers["shop-db-1"].memory_bytes) == (None, None)


def test_memory_is_never_below_zero() -> None:
    listing = read_containers(done(framed(f"N\t{WEB}\t1\t100\t4096\n".encode())))

    assert isinstance(listing, ContainersListing)
    assert by_name(listing)["shop-web-1"].memory_bytes == 0


def test_no_containers() -> None:
    listing = read_containers(done(framed(listed=b"")))

    assert listing == ContainersListing(clock=12345.67, containers=())


def test_the_statuses_of_the_first_line() -> None:
    assert read_containers(done(b'{"status":"denied"}\n')) == "denied"
    assert read_containers(done(b'{"status":"not_available"}\n')) == "not_available"


def test_timeout_s_exit_status_is_a_timeout() -> None:
    assert read_containers(done(b"", exit_status=124)) == "timeout"


def test_a_broken_frame_failed() -> None:
    assert read_containers(done(framed(end=False))) == "failed"
    assert read_containers(done(framed() + b"after\n")) == "failed"
    assert read_containers(done(OK + DOCKER_PS + b"#N\n#E\n")) == "failed"
    assert read_containers(done(OK + b"#C\tsoon\n#N\n#E\n")) == "failed"
    assert read_containers(done(OK + b"#C\t1.5\n#E\n")) == "failed"


def test_container_id_accepts_64_hex_only() -> None:
    assert CONTAINER_ID.fullmatch("a" * 64)
    assert not CONTAINER_ID.fullmatch("a" * 12)
    assert not CONTAINER_ID.fullmatch("a" * 65)
    assert not CONTAINER_ID.fullmatch("A" * 64)
    assert not CONTAINER_ID.fullmatch("shop-web-1")
