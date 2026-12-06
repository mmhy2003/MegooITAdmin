"""The members of a unit or a container (app.processes.members): the processes under its cgroup in one sample, and
the first of them that is protected."""

from collector_helpers import pinned_server
from processes_helpers import own_container_id

from app.audit import Actor
from app.inventory.connection import open_connection
from app.processes import members
from app.processes.members import Protected
from app.processes.parse import Header, Raw, Sample

ID = "ab" * 32
OTHER = "cd" * 32
HEADER = Header(hz=100, uptime=1000.0, btime=1733400000, mem_total=8 * 1024**3, hidden=False)


def proc(pid: int, cgroup: str, *, name: str = "worker", user: str = "www-data", ppid: int = 1) -> Raw:
    return Raw(
        pid=pid, ppid=ppid, state="S", threads=1, nice=0, ticks=10, start=100, rss=4096, user=user, cgroup=cgroup,
        name=name, cmdline=name,
    )


def sample(*procs: Raw) -> Sample:
    return Sample(header=HEADER, procs=list(procs), truncated=False)


def pids(found: list[Raw]) -> list[int]:
    return [raw.pid for raw in found]


def first(table: Sample, found: list[Raw], *, names: frozenset[str] = frozenset()) -> Protected | None:
    return members.first_protected(table, found, platform_user="megoo", names=names)


def test_a_unit_holds_the_processes_of_its_cgroup_and_below():
    table = sample(
        proc(10, "/system.slice/ssh.service"),
        proc(11, "/system.slice/ssh.service/sub"),
        proc(12, "/system.slice/ssh.service.d"),
        proc(13, "/system.slice/cron.service"),
        proc(14, "/user.slice/user-1000.slice/session-3.scope"),
    )

    assert pids(members.of_unit(table, "ssh.service")) == [10, 11]
    assert pids(members.of_unit(table, "cron.service")) == [13]
    assert members.of_unit(table, "nginx.service") == []


def test_a_container_holds_the_processes_of_its_cgroup_in_every_layout():
    table = sample(
        proc(20, f"/system.slice/docker-{ID}.scope"),
        proc(21, f"/docker/{ID}"),
        proc(22, f"/system.slice/docker-{ID}.scope/inner"),
        proc(23, f"/system.slice/docker-{OTHER}.scope"),
        proc(24, "/system.slice/docker.service"),
    )

    assert pids(members.of_container(table, ID)) == [20, 21, 22]
    assert pids(members.of_container(table, OTHER)) == [23]


def test_a_member_running_sshd_is_protected():
    table = sample(proc(900, "/system.slice/ssh.service", name="worker"), proc(812, "/system.slice/ssh.service",
                                                                              name="sshd", user="root"))

    found = members.of_unit(table, "ssh.service")

    assert first(table, found) == Protected(name="sshd", pid=812, protection="sshd")


def test_pid_1_is_protected():
    table = sample(proc(1, f"/system.slice/docker-{ID}.scope", name="tini", user="root", ppid=0))

    assert first(table, members.of_container(table, ID)) == Protected(name="tini", pid=1, protection="pid_1")


def test_a_name_the_group_protects():
    table = sample(proc(40, "/system.slice/app.service", name="postgres"))

    assert first(table, members.of_unit(table, "app.service"), names=frozenset({"postgres"})) == Protected(
        name="postgres", pid=40, protection="group"
    )
    assert first(table, members.of_unit(table, "app.service")) is None


def test_a_process_under_the_platform_account_is_protected_even_outside_the_unit():
    # The parent, megoo's shell, is not a member: its account still counts, read over the whole sample.
    table = sample(
        proc(50, "/user.slice/user-999.slice/session-1.scope", name="sh", user="megoo"),
        proc(51, "/system.slice/app.service", name="sudo", user="root", ppid=50),
    )

    assert first(table, members.of_unit(table, "app.service")) == Protected(name="sudo", pid=51, protection="platform")


def test_no_protected_member_gives_none():
    table = sample(proc(60, "/system.slice/app.service"), proc(61, "/system.slice/app.service", ppid=60))

    assert first(table, members.of_unit(table, "app.service")) is None
    assert first(table, []) is None


def test_members_are_checked_in_pid_order():
    table = sample(
        proc(900, "/system.slice/app.service", name="postgres"),
        proc(70, "/system.slice/app.service", name="sshd"),
    )
    found = members.of_unit(table, "app.service")

    assert first(table, found, names=frozenset({"postgres"})) == Protected(name="sshd", pid=70, protection="sshd")


def test_an_output_without_a_whole_sample_gives_none():
    assert members.sample_of(b"") is None
    assert members.sample_of(b"#S\tnot_available\n") is None
    assert members.sample_of(b"#H\t100\t1.0\t1733400000\t1024\t0\n") is None


def test_an_output_with_a_sample_gives_it():
    output = (
        b"#H\t100\t1000.5\t1733400000\t1024\t0\n"
        b"P\t1\t0\tS\t1\t0\t5\t1\t4\troot\t/\tsshd\tsshd: /usr/sbin/sshd\n"
        b"#E\t1\n"
    )

    found = members.sample_of(output)

    assert found is not None
    assert pids(found.procs) == [1]


async def test_read_sample_on_the_fake_server(clean_auth, fake_server):
    server = await pinned_server(fake_server, "members-read")
    async with open_connection(server, actor=Actor.system("test"), source=None) as conn:
        found = await members.read_sample(conn)

    assert found is not None
    assert 1 in pids(members.of_container(found, own_container_id(fake_server)))
