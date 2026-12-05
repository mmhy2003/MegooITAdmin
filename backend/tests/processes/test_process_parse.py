"""The feed's output read as samples, a sample turned into rows, two tables compared, and one process read for an
action (app/processes/parse.py). Pure: no server."""

from app.processes.parse import (
    MAX_CMDLINE,
    MAX_PROCESSES,
    Header,
    Raw,
    Sample,
    Samples,
    Target,
    diff,
    kernel_of,
    parse_target,
    rows,
)

HEADER = "#H\t100\t12345.67\t1700000000\t2048000\t0\n"


def p_line(pid: int = 1, *, ppid: int = 0, ticks: int = 50, start: int = 12, cmdline: str = "/usr/sbin/sshd -D",
           name: str = "sshd", user: str = "root", cgroup: str = "/system.slice/ssh.service", nice: str = "0") -> str:
    return f"P\t{pid}\t{ppid}\tS\t1\t{nice}\t{ticks}\t{start}\t4096\t{user}\t{cgroup}\t{name}\t{cmdline}\n"


def sample_text(*lines: str, count: int | None = None) -> bytes:
    return (HEADER + "".join(lines) + f"#E\t{len(lines) if count is None else count}\n").encode()


def raw(pid: int = 1, *, ticks: int = 0, start: int = 12, ppid: int = 0, name: str = "sshd") -> Raw:
    return Raw(pid=pid, ppid=ppid, state="S", threads=1, nice=0, ticks=ticks, start=start, rss=4096 * 1024,
               user="root", cgroup="/system.slice/ssh.service", name=name, cmdline=name)


def sample(*procs: Raw, uptime: float = 100.0) -> Sample:
    header = Header(hz=100, uptime=uptime, btime=1700000000, mem_total=2048000 * 1024, hidden=False)
    return Sample(header=header, procs=list(procs), truncated=False)


def no_label(cgroup: str) -> dict | None:
    return None


def no_protection(proc: Raw) -> str | None:
    return None


def test_a_header_and_its_process_lines_give_a_sample():
    [found] = Samples().feed(sample_text(p_line(1), p_line(42, ppid=1, nice="-5", cmdline="sleep 30")))

    assert found == Sample(
        header=Header(hz=100, uptime=12345.67, btime=1700000000, mem_total=2048000 * 1024, hidden=False),
        procs=[
            Raw(pid=1, ppid=0, state="S", threads=1, nice=0, ticks=50, start=12, rss=4096 * 1024, user="root",
                cgroup="/system.slice/ssh.service", name="sshd", cmdline="/usr/sbin/sshd -D"),
            Raw(pid=42, ppid=1, state="S", threads=1, nice=-5, ticks=50, start=12, rss=4096 * 1024, user="root",
                cgroup="/system.slice/ssh.service", name="sshd", cmdline="sleep 30"),
        ],
        truncated=False,
    )


def test_a_hidden_proc_is_told():
    [found] = Samples().feed(sample_text(p_line()).replace(b"\t0\n", b"\t1\n", 1))

    assert found.header.hidden is True


def test_a_server_without_ps_is_not_available():
    assert Samples().feed(b"#S\tnot_available\n") == ["not_available"]


def test_a_sample_without_its_end_is_broken():
    found = Samples().feed((HEADER + p_line()).encode() + sample_text(p_line()))

    assert found[0] == "broken"
    assert isinstance(found[1], Sample)


def test_a_bad_number_is_broken():
    assert Samples().feed(sample_text(p_line().replace("\t50\t", "\tfifty\t"))) == ["broken"]
    assert Samples().feed(sample_text(p_line()).replace(b"12345.67", b"soon")) == ["broken"]


def test_a_short_line_is_broken():
    assert Samples().feed(sample_text("P\t1\t0\tS\n")) == ["broken"]


def test_an_end_that_counts_other_lines_is_broken():
    assert Samples().feed(sample_text(p_line(), count=2)) == ["broken"]


def test_a_sample_split_across_two_chunks_parses_once():
    text = sample_text(p_line(1), p_line(2))
    samples = Samples()

    assert samples.feed(text[:70]) == []
    [found] = samples.feed(text[70:])
    assert [proc.pid for proc in found.procs] == [1, 2]


def test_more_than_5000_processes_keep_5000_and_are_truncated():
    lines = [p_line(pid) for pid in range(1, MAX_PROCESSES + 2)]

    [found] = Samples().feed(sample_text(*lines, count=7000))

    assert len(found.procs) == MAX_PROCESSES
    assert found.truncated is True


def test_a_long_command_line_is_cut_to_4096():
    [found] = Samples().feed(sample_text(p_line(cmdline="x" * 5000)))

    assert found.procs[0].cmdline == "x" * MAX_CMDLINE


def test_control_characters_are_stripped_from_name_and_user():
    [found] = Samples().feed(sample_text(p_line(name="ev\x1bil\x7f", user="ro\x01ot")))

    assert (found.procs[0].name, found.procs[0].user) == ("evil", "root")


def test_name_and_user_are_cut_at_255():
    [found] = Samples().feed(sample_text(p_line(name="n" * 300, user="u" * 300)))

    assert (found.procs[0].name, found.procs[0].user) == ("n" * 255, "u" * 255)


def test_cpu_is_null_first_then_the_share_of_one_core():
    first = sample(raw(1, ticks=1000), uptime=100.0)
    second = sample(raw(1, ticks=1050), raw(2, ticks=10), uptime=102.0)

    assert rows(None, first, no_label, no_protection)[(1, 12)]["cpu"] is None
    table = rows(first, second, no_label, no_protection)
    assert table[(1, 12)]["cpu"] == 25.0
    assert table[(2, 12)]["cpu"] is None


def test_a_row_carries_every_field():
    table = rows(None, sample(raw(1)), lambda cgroup: {"kind": "unit", "name": cgroup}, lambda proc: "pid_1")

    assert table == {
        (1, 12): {
            "pid": 1, "start": 12, "started_at": "2023-11-14T22:13:20.120Z", "ppid": 0, "name": "sshd",
            "user": "root", "state": "S", "threads": 1, "nice": 0, "cpu": None, "rss": 4096 * 1024,
            "kernel": False, "cgroup": "/system.slice/ssh.service",
            "label": {"kind": "unit", "name": "/system.slice/ssh.service"}, "cmdline": "sshd", "protected": "pid_1",
        }
    }


def test_a_kernel_thread_is_marked():
    table = rows(None, sample(raw(2, name="kthreadd"), raw(7, ppid=2, name="kworker/0:0")), no_label, no_protection)

    assert table[(2, 12)]["kernel"] is True
    assert table[(7, 12)]["kernel"] is True


def test_diff_gives_only_the_changed_fields_with_pid_and_start():
    old = {(1, 12): {"pid": 1, "start": 12, "cpu": None, "rss": 10, "name": "sshd"}}
    new = {(1, 12): {"pid": 1, "start": 12, "cpu": 1.5, "rss": 10, "name": "sshd"}}

    assert diff(old, new) == ([{"pid": 1, "start": 12, "cpu": 1.5}], [])


def test_diff_leaves_out_an_unchanged_row():
    row = {"pid": 1, "start": 12, "cpu": 1.5}

    assert diff({(1, 12): row}, {(1, 12): dict(row)}) == ([], [])


def test_diff_gives_a_new_row_whole_and_a_missing_one_as_gone():
    old = {(1, 12): {"pid": 1, "start": 12, "cpu": None}}
    new = {(2, 30): {"pid": 2, "start": 30, "cpu": None}}

    assert diff(old, new) == ([{"pid": 2, "start": 30, "cpu": None}], [{"pid": 1, "start": 12}])


def test_a_reused_pid_is_one_gone_row_and_one_new_row():
    old = {(5, 12): {"pid": 5, "start": 12, "name": "old"}}
    new = {(5, 99): {"pid": 5, "start": 99, "name": "new"}}

    assert diff(old, new) == ([{"pid": 5, "start": 99, "name": "new"}], [{"pid": 5, "start": 12}])


def test_kernel_threads_are_kthreadd_and_its_children():
    assert kernel_of(2, 0) is True
    assert kernel_of(50, 2) is True
    assert kernel_of(50, 1) is False


def test_a_target_name_may_hold_a_space_and_a_parenthesis():
    stat = "4242 (my (odd) name) S 1 4242 4242 0 -1 4194560 100 0 0 0 3 4 0 0 20 0 1 0 98765 1000 10 0 0\n"

    assert parse_target((stat + "megoo\n").encode()) == Target(
        pid=4242, ppid=1, start=98765, name="my (odd) name", user="megoo", ancestors=()
    )


def test_a_target_carries_its_ancestors_nearest_first():
    stat = "4242 (tail) S 4241 4242 4242 0 -1 4194560 100 0 0 0 3 4 0 0 20 0 1 0 98765 1000 10 0 0\n"

    target = parse_target((stat + "root\n" + "root\nmegoo\n").encode())

    assert target is not None
    assert target.user == "root"
    assert target.ancestors == ("root", "megoo")


def test_a_target_keeps_at_most_64_ancestors():
    stat = "4242 (tail) S 4241 4242 4242 0 -1 4194560 100 0 0 0 3 4 0 0 20 0 1 0 98765 1000 10 0 0\n"

    target = parse_target((stat + "root\n" + "root\n" * 70).encode())

    assert target is not None
    assert len(target.ancestors) == 64


def test_a_target_that_does_not_parse_is_none():
    assert parse_target(b"") is None
    assert parse_target(b"4242 (sleep) S 1\nmegoo\n") is None
    assert parse_target(b"4242 sleep S 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20 21 22\nmegoo\n") is None
