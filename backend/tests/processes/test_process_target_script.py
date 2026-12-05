"""target.sh on the fake server: the target, then its ancestors' accounts."""

from collector_helpers import pinned_server
from processes_helpers import end_session, kill, platform_session, start_process

from app.audit import Actor
from app.inventory.connection import open_connection
from app.processes.actions import TARGET_OUTPUT, TARGET_SCRIPT, TARGET_TIMEOUT
from app.processes.parse import parse_target
from app.ssh import client


async def read(fake_server, name: str, pid: int) -> client.ScriptResult:
    """target.sh's answer for this PID, as the server's account reads it."""
    server = await pinned_server(fake_server, name)
    async with open_connection(server, actor=Actor.system("test"), source=None) as conn:
        return await client.run_script(
            conn, TARGET_SCRIPT, [str(pid)], timeout=TARGET_TIMEOUT, max_output=TARGET_OUTPUT
        )


async def test_the_root_processes_of_a_platform_session_have_megoo_above_them(clean_auth, fake_server):
    shell, root = platform_session(fake_server)
    try:
        depths = []
        for pid in root:
            result = await read(fake_server, f"target-session-{pid}", pid)
            assert result.exit_status == 0, result
            target = parse_target(result.output)
            assert target is not None and target.user == "root"
            # The shell of megoo's is the last ancestor: sudo sits right under it, the rest under sudo.
            assert target.ancestors[-1] == "megoo"
            assert set(target.ancestors[:-1]) <= {"root"}
            depths.append(len(target.ancestors))
        assert min(depths) == 1 and max(depths) >= 2
    finally:
        end_session(fake_server, shell, root)


async def test_a_process_under_pid_1_has_no_ancestors(clean_auth, fake_server):
    pid = start_process(fake_server)
    try:
        result = await read(fake_server, "target-orphan", pid)
        assert result.exit_status == 0, result
        target = parse_target(result.output)
        assert target is not None and target.pid == pid
        assert target.ancestors == ()
    finally:
        kill(fake_server, pid)


async def test_a_gone_process_exits_3(clean_auth, fake_server):
    result = await read(fake_server, "target-gone", 2**22 - 1)

    assert result.exit_status == 3
