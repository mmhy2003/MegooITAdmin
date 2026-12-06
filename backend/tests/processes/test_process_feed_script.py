"""The process feed's loop (app/processes/feed.sh) on the fake server: a sample of the whole process table every
interval, a fixed number of commands per sample, and gone once its channel closes."""

import asyncio
import re

from collector_helpers import eventually, pinned_server

from app.audit import Actor
from app.inventory.connection import open_connection
from app.processes.parse import FEED_SCRIPT, Sample, Samples
from app.ssh import client


async def samples(fake_server, name: str, count: int, *, during=None) -> list[Sample]:
    """The first `count` samples of the feed at 2 s. `during(sample)` runs after each one."""
    server = await pinned_server(fake_server, name)
    found: list[Sample] = []
    parser = Samples()
    async with (
        open_connection(server, actor=Actor.system("test"), source=None) as conn,
        asyncio.timeout(30),
        client.script_output(conn, FEED_SCRIPT, 2) as chunks,
    ):
        async for chunk in chunks:
            for item in parser.feed(chunk):
                assert isinstance(item, Sample), item
                found.append(item)
                if during is not None:
                    during(item)
                if len(found) == count:
                    return found
    raise AssertionError(f"the output ended after {len(found)} samples")


async def test_a_sample_lists_sshd_as_pid_1_with_its_fields(clean_auth, fake_server):
    first, second = await samples(fake_server, "feed-fields", 2)

    assert first.header.hz > 0
    assert first.header.mem_total > 0
    assert first.header.hidden is False
    assert 1.0 <= second.header.uptime - first.header.uptime <= 4.0
    sshd = next(proc for proc in first.procs if proc.pid == 1)
    assert (sshd.ppid, sshd.name, sshd.user) == (0, "sshd", "root")
    assert sshd.state in "RSD"
    assert sshd.threads >= 1
    assert sshd.rss > 0
    assert "sshd" in sshd.cmdline
    assert any(proc.user == "megoo" for proc in first.procs)


async def test_a_process_that_appears_and_ends(clean_auth, fake_server):
    seen: list[bool] = []
    sleeper: list[int] = []

    def watch(sample: Sample) -> None:
        if not sleeper:
            started = fake_server.exec("sh", "-c", "setsid sleep 30 >/dev/null 2>&1 & echo $!")
            sleeper.append(int(started.stdout.strip()))
            return
        here = any(proc.pid == sleeper[0] and proc.cmdline == "sleep 30" for proc in sample.procs)
        seen.append(here)
        if here:
            fake_server.exec("kill", str(sleeper[0]))

    try:
        await samples(fake_server, "feed-appears", 5, during=watch)
    finally:
        if sleeper:
            fake_server.exec("kill", "-KILL", str(sleeper[0]))

    assert seen[0] is True
    assert seen[-1] is False


async def test_a_name_with_a_percent_sign_is_printed_as_is(clean_auth, fake_server):
    fake_server.exec("cp", "/bin/sleep", "/tmp/a%sb%d")
    started = fake_server.exec("sh", "-c", "setsid /tmp/a%sb%d 30 >/dev/null 2>&1 & echo $!")
    pid = int(started.stdout.strip())
    try:
        [sample] = await samples(fake_server, "feed-percent", 1)
    finally:
        fake_server.exec("kill", "-KILL", str(pid))

    proc = next(proc for proc in sample.procs if proc.pid == pid)
    assert (proc.name, proc.cmdline) == ("a%sb%d", "/tmp/a%sb%d 30")


async def test_every_process_has_a_cgroup_path(clean_auth, fake_server):
    [sample] = await samples(fake_server, "feed-cgroups", 1)

    assert sample.procs
    assert all(proc.cgroup and proc.cgroup != "/" for proc in sample.procs), [
        (proc.pid, proc.cgroup) for proc in sample.procs
    ]


async def test_the_loop_ends_when_its_channel_closes(clean_auth, fake_server):
    await samples(fake_server, "feed-ends", 1)

    await eventually(lambda: fake_server.loops() == 0)


def test_no_command_runs_per_process():
    code = "\n".join(line for line in FEED_SCRIPT.decode().splitlines() if not line.lstrip().startswith("#"))

    assert "while read" not in code
    assert len(re.findall(r"\bps\b", code)) == 1


async def test_once_prints_one_sample_and_exits(clean_auth, fake_server):
    server = await pinned_server(fake_server, "feed-once")
    async with open_connection(server, actor=Actor.system("test"), source=None) as conn:
        result = await client.run_script(conn, FEED_SCRIPT, ["once"], timeout=15, max_output=8 * 1024 * 1024)

    assert result.exit_status == 0
    assert not result.truncated
    [sample] = Samples().feed(result.output)
    assert isinstance(sample, Sample)
    assert next(proc for proc in sample.procs if proc.pid == 1).name == "sshd"
