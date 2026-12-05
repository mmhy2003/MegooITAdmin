"""Details of one process: ports_of on its own, and the hub's details against the fake server and a real Valkey. A
details request needs the server's running feed and a process in its table; it answers with the process's listening
ports and open file count, read through megoo-ctl, or with why it cannot."""

import asyncio
from uuid import uuid4

import pytest

from app.core.valkey import valkey_client
from app.processes.protocol import REQUESTS, Details, DetailsFailed, DetailsRequest, Port, Table, encode
from app.logs.worker.links import Links
from app.processes.worker.details import Details as Reader, ports_of
from collector_helpers import eventually, pinned_server
from test_process_hub import Viewer, hub_running


@pytest.fixture
async def valkey():
    client = valkey_client()
    yield client
    await client.aclose()


SS = (
    b'LISTEN 0      128          0.0.0.0:22        0.0.0.0:*    users:(("sshd",pid=12,fd=3))\n'
    b'LISTEN 0      128             [::]:22           [::]:*    users:(("sshd",pid=12,fd=4))\n'
    b'LISTEN 0      511                *:80              *:*    users:(("nginx",pid=123,fd=6),("nginx",pid=12,fd=6))\n'
    b'LISTEN 0      4096       127.0.0.1:5432      0.0.0.0:*    users:(("postgres",pid=123,fd=7))\n'
    b'LISTEN 0      4096   [::ffff:10.0.0.1]:8080     *:*    users:(("java",pid=7,fd=9))\n'
)


def test_ports_of_reads_ipv4_ipv6_and_wildcard_addresses():
    assert ports_of(SS, 12) == [
        {"address": "0.0.0.0", "port": 22},
        {"address": "::", "port": 22},
        {"address": "*", "port": 80},
    ]


def test_ports_of_does_not_take_pid_12_for_pid_123():
    assert ports_of(SS, 123) == [{"address": "*", "port": 80}, {"address": "127.0.0.1", "port": 5432}]
    assert ports_of(SS, 1) == []


def test_ports_of_lists_a_port_once_and_reads_a_mapped_address():
    assert ports_of(SS + SS, 7) == [{"address": "::ffff:10.0.0.1", "port": 8080}]


def test_ports_of_skips_lines_it_cannot_read():
    assert ports_of(b"garbage pid=12,\n\nLISTEN 0 1 nonsense *:* users:((\"x\",pid=12,fd=1))\n", 12) == []


async def ask(valkey, viewer: Viewer, server_id, pid: int, start: int) -> Details | DetailsFailed:
    """Asks for one process's details on the viewer's channel and returns the answer."""
    request_id = uuid4().hex
    request = DetailsRequest(
        type="details", socket_id=viewer.socket_id, request_id=request_id, server_id=server_id, pid=pid, start=start
    )
    await valkey.publish(REQUESTS, encode(request))
    await eventually(lambda: any(answer.request_id == request_id for answer in viewer.answers), timeout=15)
    return next(answer for answer in viewer.answers if answer.request_id == request_id)


def sshd_of(table: Table) -> dict:
    """The listening sshd: the first sshd, the parent of the sessions."""
    return min((row for row in table.processes if row["name"] == "sshd"), key=lambda row: row["pid"])


async def test_details_of_sshd_list_port_22_and_a_file_count(clean_auth, logs_sessions, fake_server, valkey):
    server = await pinned_server(fake_server, "pdetails-sshd")

    async with hub_running(logs_sessions, valkey) as hub, Viewer(valkey) as viewer:
        table = await viewer.watch(server.id)
        assert isinstance(table, Table)
        sshd = sshd_of(table)

        answer = await ask(valkey, viewer, server.id, sshd["pid"], sshd["start"])

        assert isinstance(answer, Details)
        assert (answer.pid, answer.start) == (sshd["pid"], sshd["start"])
        assert answer.ports is not None and Port(address="0.0.0.0", port=22) in answer.ports
        assert answer.files is not None and answer.files > 0
        assert answer.read_at.tzinfo is not None
        assert list(hub.running) == [server.id]


async def test_details_of_an_unknown_start_is_process_gone(clean_auth, logs_sessions, fake_server, valkey):
    server = await pinned_server(fake_server, "pdetails-gone")

    async with hub_running(logs_sessions, valkey), Viewer(valkey) as viewer:
        table = await viewer.watch(server.id)
        assert isinstance(table, Table)
        sshd = sshd_of(table)

        answer = await ask(valkey, viewer, server.id, sshd["pid"], sshd["start"] + 1)

        assert answer == DetailsFailed(
            type="details_failed", request_id=answer.request_id, pid=sshd["pid"], start=sshd["start"] + 1,
            reason="process_gone",
        )


async def test_details_without_a_feed_is_not_watching(clean_auth, logs_sessions, fake_server, valkey):
    server = await pinned_server(fake_server, "pdetails-no-feed")

    async with hub_running(logs_sessions, valkey) as hub, Viewer(valkey) as viewer:
        answer = await ask(valkey, viewer, server.id, 1, 0)

        assert answer == DetailsFailed(
            type="details_failed", request_id=answer.request_id, pid=1, start=0, reason="not_watching"
        )
        assert hub.running == {}


async def test_without_ss_ports_is_null_and_files_still_count(clean_auth, logs_sessions, fake_server, valkey):
    server = await pinned_server(fake_server, "pdetails-no-ss")

    async with hub_running(logs_sessions, valkey), Viewer(valkey) as viewer:
        table = await viewer.watch(server.id)
        assert isinstance(table, Table)
        sshd = sshd_of(table)

        with fake_server.hidden("/usr/bin/ss"):
            answer = await ask(valkey, viewer, server.id, sshd["pid"], sshd["start"])

        assert isinstance(answer, Details)
        assert answer.ports is None
        assert answer.files is not None and answer.files > 0


async def test_ctl_1_gives_no_ports_and_no_files(clean_auth, logs_sessions, fake_server, valkey, monkeypatch):
    server = await pinned_server(fake_server, "pdetails-ctl-1")

    async with hub_running(logs_sessions, valkey) as hub, Viewer(valkey) as viewer:
        table = await viewer.watch(server.id)
        assert isinstance(table, Table)
        sshd = sshd_of(table)
        monkeypatch.setattr(hub.running[server.id], "_ctl", 1)

        answer = await ask(valkey, viewer, server.id, sshd["pid"], sshd["start"])

        assert isinstance(answer, Details)
        assert (answer.ports, answer.files) == (None, None)


async def test_stop_cancels_the_answers_still_running(valkey):
    started = asyncio.Event()

    class Hanging(Reader):
        async def answer(self, request: DetailsRequest) -> None:
            started.set()
            await asyncio.Event().wait()

    reader = Hanging(lambda server_id: None, valkey, Links())
    reader.submit(
        DetailsRequest(type="details", socket_id=uuid4().hex, request_id=uuid4().hex, server_id=uuid4(), pid=1, start=0)
    )
    await asyncio.wait_for(started.wait(), 5)

    await asyncio.wait_for(reader.stop(), 5)
