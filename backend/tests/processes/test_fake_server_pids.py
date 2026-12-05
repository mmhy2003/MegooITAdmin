"""The fake server's start-with-pid (tools/fake-server): B really gets the PID A held."""

from processes_helpers import alive, kill, ps, replaced


def test_a_new_process_gets_the_pid_an_ended_one_held(fake_server):
    pid, start_a, start_b = replaced(fake_server)
    try:
        assert ps(fake_server, pid, "comm") == "perl"
        assert alive(fake_server, pid)
        assert start_b != start_a
    finally:
        kill(fake_server, pid)
