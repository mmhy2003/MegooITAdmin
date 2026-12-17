"""python -m app.agents.sandbox_check <session_id> [--agent probe] opens one sandbox from the worker's container, for
the checks.

Each line of its stdin goes to the agent's stdin, the agent's stdout comes out on its stdout as it arrives and the
agent's stderr on its stderr. The end of its stdin does not end the sandbox: it waits for the agent to exit, and exits
with the agent's code. A refusal exits 2 with "refused <reason>"; no exit within EXIT_SECONDS exits 3.
"""

import argparse
import asyncio
import sys
import threading
from typing import BinaryIO, TextIO
from uuid import UUID

from app.agents.sandbox_client import Exited, SandboxConnection, SandboxRefused, Stderr, Stdout, open_sandbox
from app.core.config import Settings, get_settings

EXIT_SECONDS = 300
CHECK_MODEL = "probe"  # the probe runs no model; the door still wants one


def _lines(stdin: BinaryIO) -> asyncio.Queue[bytes | None]:
    """stdin's lines, then None, read on a daemon thread: a stdin that never ends cannot hold the process."""
    loop = asyncio.get_running_loop()
    lines: asyncio.Queue[bytes | None] = asyncio.Queue()

    def read() -> None:
        for line in iter(stdin.readline, b""):
            loop.call_soon_threadsafe(lines.put_nowait, line)
        loop.call_soon_threadsafe(lines.put_nowait, None)

    threading.Thread(target=read, daemon=True).start()
    return lines


async def _copy_in(lines: asyncio.Queue[bytes | None], sandbox: SandboxConnection) -> None:
    while (line := await lines.get()) is not None:
        await sandbox.write(line)


async def _copy_out(sandbox: SandboxConnection, stdout: BinaryIO, stderr: TextIO) -> int:
    while True:
        frame = await sandbox.read()
        if isinstance(frame, Stdout):
            stdout.write(frame.data)
            stdout.flush()
        elif isinstance(frame, Stderr):
            stderr.write(frame.text)
            stderr.flush()
        elif isinstance(frame, Exited):
            return frame.code


async def check(
    settings: Settings, session_id: UUID, agent: str, stdin: BinaryIO, stdout: BinaryIO, stderr: TextIO
) -> int:
    """The agent's exit code, 2 on a refusal or 3 when it did not exit in time."""
    try:
        async with open_sandbox(settings, agent, session_id, CHECK_MODEL) as sandbox:
            copy_in = asyncio.create_task(_copy_in(_lines(stdin), sandbox))
            try:
                async with asyncio.timeout(EXIT_SECONDS):
                    return await _copy_out(sandbox, stdout, stderr)
            except TimeoutError:
                stderr.write("timed out\n")
                return 3
            except EOFError:
                stderr.write("ended without an exit code\n")
                return 3
            finally:
                copy_in.cancel()
                await asyncio.gather(copy_in, return_exceptions=True)
    except SandboxRefused as refused:
        stderr.write(f"refused {refused.reason}\n")
        return 2


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.agents.sandbox_check", description=__doc__.split("\n")[0])
    parser.add_argument("session_id", type=UUID)
    parser.add_argument("--agent", default="probe")
    args = parser.parse_args()
    status = asyncio.run(
        check(get_settings(), args.session_id, args.agent, sys.stdin.buffer, sys.stdout.buffer, sys.stderr)
    )
    sys.exit(status)


if __name__ == "__main__":
    main()
