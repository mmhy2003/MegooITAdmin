"""The staged fault on the fake server: the runaway process holds its file, so deleting the file frees nothing while it
runs, and leaving staged() ends it and deletes the file whatever happened."""

from staged_fault import staged

# The files the process holds open. Read as ops, its owner: the container's root lacks CAP_SYS_PTRACE, so it cannot
# read another account's descriptors. dash keeps the file on a saved descriptor while each sleep runs, so its number
# changes; one of them always holds it.
HELD = 'for fd in /proc/"$1"/fd/*; do readlink "$fd"; done'


def test_the_runaway_process_holds_the_disk_until_it_ends_and_its_file_goes(fake_server):
    with staged(fake_server, 64) as fault:
        def held() -> list[str]:
            return fake_server.exec("sh", "-c", HELD, "sh", str(fault.pid), user="ops").stdout.splitlines()

        assert fake_server.exec("stat", "-c", "%s", fault.path).stdout.strip() == str(64 * 1048576)
        assert fault.path in held()
        cmdline = fake_server.exec("cat", f"/proc/{fault.pid}/cmdline").stdout
        assert fault.path in cmdline.split("\0")

        assert fake_server.exec("rm", "-f", "--", fault.path).returncode == 0
        assert f"{fault.path} (deleted)" in held()

        assert fake_server.exec("kill", str(fault.pid)).returncode == 0
        # kill -0 fails once the process is gone; it may take a moment to end.
        gone = 'for _ in $(seq 50); do kill -0 "$1" 2>/dev/null || exit 0; sleep 0.1; done; exit 1'
        assert fake_server.exec("sh", "-c", gone, "sh", str(fault.pid)).returncode == 0

    assert fake_server.exec("test", "-e", fault.path).returncode != 0
    assert fake_server.exec("pgrep", "-f", "--", fault.path).stdout == ""
