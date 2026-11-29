"""The only module that opens SSH connections: a host key fetch for pinning, and a sign-in that trusts the pinned
host key and nothing else, and what the signed-in account may do with sudo. shell() opens the account's login shell on a
PTY (TERM=xterm-256color), as the browser terminal uses it."""

import asyncio
import re
import shlex
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import Literal

import asyncssh

from app.ssh import hostkeys
from app.ssh.keys import load_key

CONNECT_TIMEOUT = 10  # seconds: TCP and key exchange
LOGIN_TIMEOUT = 10  # seconds: sign-in
COMMAND_TIMEOUT = 5  # seconds: the account check
SCRIPT_CHUNK = 65536  # bytes read from a script's output at a time
CLOSE_TIMEOUT = 5  # seconds: waiting for a script's channel to close
KEEPALIVE_COUNT = 3  # unanswered keepalives before a connection counts as broken
TERM = "xterm-256color"  # the terminal type a shell's PTY announces
MAX_TERM_SIZE = 1000  # columns or rows of a shell's PTY
# What a fetch accepts, best first. No "ssh-rsa" (SHA-1): such servers fail with ssh_error.
HOST_KEY_ALGS = [
    "ssh-ed25519",
    "ecdsa-sha2-nistp256",
    "ecdsa-sha2-nistp384",
    "ecdsa-sha2-nistp521",
    "rsa-sha2-512",
    "rsa-sha2-256",
]
CTL = "/usr/local/sbin/megoo-ctl"
_SUDO_HEADER = re.compile(r"^User \S+ may run the following commands on ")
_RUNAS = re.compile(r"^\([^)]*\)\s*")
_TAGS = re.compile(r"^(?:[A-Z_]+:\s*)+")
_SCRIPT_ARG = re.compile(r"[A-Za-z0-9.-]{1,253}")  # a host name, a number or a word: nothing a shell reads
FOLLOW_ERRORS = 4096  # bytes of error output kept for the reason of an end
FOLLOW_MAX_ARGS = 32
COMMAND_MAX_ARGS = 64
FOLLOW_MAX_ARG = 4096  # characters of one argument
# $0 is megoo-follow, "$@" the command. The command gets no stdin. A background cat reads the channel's stdin: when the
# channel closes it gets EOF and ends the command, so nothing stays on the server, also for a quiet tail -F.
FOLLOW_WRAPPER = (
    'exec 3<&0; "$@" 3<&- < /dev/null & c=$!; '
    '{ cat <&3 > /dev/null 2>&1; kill -TERM "$c" 2> /dev/null; } > /dev/null 2>&1 & w=$!; '
    'wait "$c"; s=$?; kill "$w" 2> /dev/null; exit "$s"'
)


# A signed-in connection, the type other modules name so that only this one uses asyncssh's connection API.
Connection = asyncssh.SSHClientConnection


class SshFailure(Exception):
    reason = "ssh_error"


class Unreachable(SshFailure):
    reason = "unreachable"


class KeyRefused(SshFailure):
    reason = "key_refused"


class SshError(SshFailure):
    reason = "ssh_error"


class ScriptTimeout(SshFailure):
    reason = "timeout"


class AccountCheckFailed(SshFailure):
    reason = "account_check_failed"


class HostKeyChanged(SshFailure):
    reason = "host_key_changed"

    def __init__(self, presented: str | None) -> None:
        """`presented` is the key the server presented as an OpenSSH line, or None when it could not be read."""
        super().__init__("the server presented another host key")
        self.presented = presented


class _PinnedClient(asyncssh.SSHClient):
    """Remembers the key a server presented when it was not the pinned one; trusts nothing else."""

    def __init__(self) -> None:
        self.presented: asyncssh.SSHKey | None = None

    def validate_host_public_key(self, host: str, addr: str, port: int, key: asyncssh.SSHKey) -> bool:
        self.presented = key
        return False


async def fetch_host_key(address: str, port: int) -> str:
    """The server's host key as an OpenSSH line: key exchange only, no sign-in."""
    try:
        # get_server_host_key takes its connect timeout from the options only.
        options = asyncssh.SSHClientConnectionOptions(config=None, connect_timeout=CONNECT_TIMEOUT)
        key = await asyncssh.get_server_host_key(
            address, port, server_host_key_algs=HOST_KEY_ALGS, config=None, options=options
        )
    except (OSError, TimeoutError) as error:
        raise Unreachable() from error
    except asyncssh.Error as error:
        raise SshError() from error
    if key is None:
        raise SshError()
    return hostkeys.openssh_line(key)


@asynccontextmanager
async def connect(
    address: str, port: int, username: str, pinned: str, *, keepalive: float | None = None
) -> AsyncIterator[asyncssh.SSHClientConnection]:
    """Signs in as `username` with the platform's key, only if the server presents the `pinned` host key. With
    `keepalive`, a keepalive goes every that many seconds, and KEEPALIVE_COUNT unanswered ones close the connection."""
    pinned_key = hostkeys.parse(pinned)
    client_key = load_key()  # before the try: a missing key file is a 500, not "unreachable"
    client = _PinnedClient()
    try:
        conn = await asyncssh.connect(
            address,
            port,
            username=username,
            client_keys=[client_key],
            # The pinned key is the only trusted key; asyncssh then offers only its algorithms.
            known_hosts=([pinned_key], [], []),
            client_factory=lambda: client,
            agent_path=None,
            preferred_auth="publickey",
            password=None,
            config=None,
            connect_timeout=CONNECT_TIMEOUT,
            login_timeout=LOGIN_TIMEOUT,
            keepalive_interval=keepalive or 0,
            keepalive_count_max=KEEPALIVE_COUNT,
        )
    # The order matters: HostKeyNotVerifiable and PermissionDenied are asyncssh.Errors.
    except asyncssh.HostKeyNotVerifiable as error:
        presented = None if client.presented is None else hostkeys.openssh_line(client.presented)
        raise HostKeyChanged(presented) from error
    except asyncssh.PermissionDenied as error:
        raise KeyRefused() from error
    except (OSError, TimeoutError) as error:
        raise Unreachable() from error
    except asyncssh.Error as error:
        raise SshError() from error
    async with conn:
        yield conn


async def account_of(conn: asyncssh.SSHClientConnection) -> tuple[int, list[str]]:
    """The signed-in account's uid and group names, from `id -u; id -Gn`."""
    try:
        result = await conn.run("id -u; id -Gn", check=True, timeout=COMMAND_TIMEOUT)
        uid, groups = str(result.stdout).splitlines()
        return int(uid), groups.split()
    except (asyncssh.Error, TimeoutError, ValueError) as error:
        raise AccountCheckFailed() from error


@dataclass(frozen=True)
class Setup:
    """What the setup script left on the server, as the signed-in account sees it."""

    version: int | None  # megoo-ctl's version through sudo; None when it did not answer
    limited: bool | None  # True: sudo allows only megoo-ctl; False: it allows more; None: the list could not be read


def sudo_commands(text: str) -> list[str] | None:
    """The commands of `sudo -l` (LC_ALL=C), or None when the text is not that list."""
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines) if _SUDO_HEADER.match(line)), None)
    if start is None:
        return None
    commands: list[str] = []
    for line in lines[start + 1 :]:
        if not line.strip():
            continue
        if not line[0].isspace():
            break
        entry = _TAGS.sub("", _RUNAS.sub("", line.strip()))
        commands += [command.strip() for command in entry.split(",") if command.strip()]
    return commands


async def setup_of(conn: asyncssh.SSHClientConnection) -> Setup:
    """megoo-ctl's version and whether sudo allows the account only megoo-ctl. Only an integer and a yes/no leave
    this function: what the server printed never reaches a response or an event."""
    try:
        version = await conn.run(f"sudo -n {CTL} version", timeout=COMMAND_TIMEOUT)
        listed = await conn.run("LC_ALL=C sudo -n -l", timeout=COMMAND_TIMEOUT)
    except (asyncssh.Error, TimeoutError) as error:
        raise AccountCheckFailed() from error
    found = re.fullmatch(r"megoo-ctl (\d{1,6})", str(version.stdout).strip()) if version.exit_status == 0 else None
    commands = sudo_commands(str(listed.stdout)) if listed.exit_status == 0 else None
    limited = None if not commands else all(command == CTL for command in commands)
    return Setup(version=int(found.group(1)) if found else None, limited=limited)


@asynccontextmanager
async def script_output(conn: Connection, script: bytes, interval: int) -> AsyncIterator[AsyncIterator[bytes]]:
    """Runs `sh -s <interval>` with the script on stdin and its errors discarded, and yields its output as chunks of
    bytes. Leaving closes the channel. Raises SshError when the channel cannot start or breaks."""
    if type(interval) is not int or not 1 <= interval <= 10:
        raise ValueError(f"interval must be an int from 1 to 10, not {interval!r}")
    try:
        # Stderr is discarded: unread, it would fill the channel's window and stall stdout.
        process = await conn.create_process(f"sh -s {interval}", encoding=None, stderr=asyncssh.DEVNULL)
    except asyncssh.Error as error:
        raise SshError() from error
    try:
        try:
            process.stdin.write(script)
            process.stdin.write_eof()
        except (asyncssh.Error, OSError) as error:
            raise SshError() from error
        yield _chunks(process)
    finally:
        process.close()
        with suppress(asyncssh.Error, OSError, TimeoutError):
            await asyncio.wait_for(process.wait_closed(), CLOSE_TIMEOUT)


async def _chunks(process: asyncssh.SSHClientProcess[bytes]) -> AsyncIterator[bytes]:
    while True:
        try:
            chunk = await process.stdout.read(SCRIPT_CHUNK)
        except (asyncssh.Error, OSError) as error:
            raise SshError() from error
        if not chunk:
            return
        yield chunk


def _term_size(cols: int, rows: int) -> tuple[int, int]:
    for name, value in (("cols", cols), ("rows", rows)):
        if type(value) is not int or not 1 <= value <= MAX_TERM_SIZE:
            raise ValueError(f"{name} must be an int from 1 to {MAX_TERM_SIZE}, not {value!r}")
    return cols, rows


class Shell:
    """A login shell on a PTY: bytes in, bytes out. Its error output comes through the PTY, with the output."""

    def __init__(self, process: asyncssh.SSHClientProcess[bytes]) -> None:
        self._process = process

    async def read(self) -> bytes:
        """At most SCRIPT_CHUNK bytes of output, as they come; b"" once the shell ended. SshError on a broken
        channel."""
        try:
            return await self._process.stdout.read(SCRIPT_CHUNK)
        except (asyncssh.Error, OSError) as error:
            raise SshError() from error

    async def write(self, data: bytes) -> None:
        """Types `data` into the shell, and waits while the channel's window is full. SshError on a broken channel."""
        try:
            self._process.stdin.write(data)
            await self._process.stdin.drain()
        except (asyncssh.Error, OSError) as error:
            raise SshError() from error

    def resize(self, cols: int, rows: int) -> None:
        """Tells the PTY its new size. ValueError for a size outside 1 to MAX_TERM_SIZE."""
        cols, rows = _term_size(cols, rows)
        try:
            self._process.change_terminal_size(cols, rows)
        except (asyncssh.Error, OSError) as error:
            raise SshError() from error

    async def exit_status(self) -> int | None:
        """How the shell ended, within CLOSE_TIMEOUT seconds; None without an exit status (a signal, a broken
        channel or no answer)."""
        with suppress(asyncssh.Error, OSError, TimeoutError):
            await asyncio.wait_for(self._process.wait(), CLOSE_TIMEOUT)
        status = self._process.exit_status
        return None if status is None or status < 0 else status


@asynccontextmanager
async def shell(conn: Connection, cols: int, rows: int) -> AsyncIterator[Shell]:
    """Opens the account's login shell on a PTY of `cols` by `rows`. ValueError for a size outside 1 to
    MAX_TERM_SIZE. Leaving closes the channel, which hangs up the shell and what it runs. Raises SshError when the
    channel cannot start."""
    term_size = _term_size(cols, rows)
    try:
        process = await conn.create_process(term_type=TERM, term_size=term_size, encoding=None)
    except (asyncssh.Error, OSError) as error:
        raise SshError() from error
    try:
        yield Shell(process)
    finally:
        process.close()
        with suppress(asyncssh.Error, OSError, TimeoutError):
            await asyncio.wait_for(process.wait_closed(), CLOSE_TIMEOUT)


@dataclass(frozen=True)
class ScriptResult:
    exit_status: int | None
    output: bytes
    truncated: bool  # output reached max_output, and the rest was not read


async def run_script(
    conn: Connection, script: bytes, args: Sequence[str] = (), *, timeout: float, max_output: int
) -> ScriptResult:
    """Runs `sh -s [args]` with the script on stdin and its errors discarded, on a channel of its own, and returns at
    most `max_output` bytes of its output. Raises ScriptTimeout after `timeout` seconds and SshError when the channel
    cannot start or breaks. Closing the channel does not stop a command the script started, so check scripts bound
    theirs with `timeout`."""
    for position, arg in enumerate(args):
        if not _SCRIPT_ARG.fullmatch(arg):
            raise ValueError(f"argument {position} is not a host name, a number or a word")
    try:
        process = await conn.create_process(" ".join(["sh", "-s", *args]), encoding=None, stderr=asyncssh.DEVNULL)
    except asyncssh.Error as error:
        raise SshError() from error
    try:
        process.stdin.write(script)
        process.stdin.write_eof()
    except (asyncssh.Error, OSError) as error:
        process.close()
        raise SshError() from error
    return await _bounded(process, timeout=timeout, max_output=max_output)


async def run_command(conn: Connection, argv: Sequence[str], *, timeout: float, max_output: int) -> ScriptResult:
    """Runs argv, each part shlex.quote'd, on a channel of its own, with no stdin and its errors discarded, and returns
    at most `max_output` bytes of its output. ValueError for an empty argv, more than 64 arguments, or an argument that
    is longer than 4096 or not printable (follow's rule). Raises ScriptTimeout after `timeout` seconds and SshError
    when the channel cannot start or breaks. Closing the channel does not stop the command: bound it with `timeout`
    on the server."""
    if not 1 <= len(argv) <= COMMAND_MAX_ARGS:
        raise ValueError(f"a command takes 1 to {COMMAND_MAX_ARGS} arguments, not {len(argv)}")
    for position, arg in enumerate(argv):
        if not isinstance(arg, str) or len(arg) > FOLLOW_MAX_ARG or not arg.isprintable():
            raise ValueError(f"argument {position} is not printable text of at most {FOLLOW_MAX_ARG} characters")
    try:
        process = await conn.create_process(" ".join(map(shlex.quote, argv)), encoding=None, stderr=asyncssh.DEVNULL)
    except asyncssh.Error as error:
        raise SshError() from error
    try:
        process.stdin.write_eof()
    except (asyncssh.Error, OSError) as error:
        process.close()
        raise SshError() from error
    return await _bounded(process, timeout=timeout, max_output=max_output)


async def _bounded(process: asyncssh.SSHClientProcess[bytes], *, timeout: float, max_output: int) -> ScriptResult:
    """Reads at most `max_output` bytes of the process's output within `timeout` seconds, then closes its channel."""
    timed_out = False
    try:
        try:
            output = b""
            truncated = False
            async with asyncio.timeout(timeout):
                while chunk := await process.stdout.read(SCRIPT_CHUNK):
                    output += chunk
                    if len(output) >= max_output:
                        output, truncated = output[:max_output], True
                        break
                if not truncated:
                    await process.wait()
        except TimeoutError as error:
            timed_out = True
            raise ScriptTimeout() from error
        except (asyncssh.Error, OSError) as error:
            raise SshError() from error
        return ScriptResult(exit_status=process.exit_status, output=output, truncated=truncated)
    finally:
        process.close()
        # The server confirms the close only when the command holding the output ends: after a timeout, that is the
        # command that ran late, so the channel closes on its own later instead of making the caller wait.
        if not timed_out:
            with suppress(asyncssh.Error, OSError, TimeoutError):
                await asyncio.wait_for(process.wait_closed(), CLOSE_TIMEOUT)


@dataclass(frozen=True)
class Exit:
    status: int | None  # None: no exit status (a signal, or a broken channel)
    errors: bytes  # the first FOLLOW_ERRORS bytes of its error output


Stream = Literal["out", "err"]


class Follower:
    """The chunks of a followed command's output and error output, as they come, until both streams end. Then `exit`
    holds how it ended."""

    def __init__(self, process: asyncssh.SSHClientProcess[bytes]) -> None:
        self.exit: Exit | None = None
        self._process = process
        self._errors = b""
        self._open = 2
        # Bounded: a reader waits while chunks are not taken, so the channel's window holds the command back.
        self._queue: asyncio.Queue[tuple[Stream, bytes | Exception]] = asyncio.Queue(maxsize=8)
        self._readers = [
            asyncio.create_task(self._read("out", process.stdout)),
            asyncio.create_task(self._read("err", process.stderr)),
        ]

    async def _read(self, stream: Stream, reader: asyncssh.SSHReader[bytes]) -> None:
        try:
            while chunk := await reader.read(SCRIPT_CHUNK):
                await self._queue.put((stream, chunk))
        except (asyncssh.Error, OSError) as error:
            await self._queue.put((stream, error))
            return
        await self._queue.put((stream, b""))

    def __aiter__(self) -> "Follower":
        return self

    async def __anext__(self) -> tuple[Stream, bytes]:
        while self._open:
            stream, chunk = await self._queue.get()
            if isinstance(chunk, Exception):
                raise SshError() from chunk
            if not chunk:
                self._open -= 1
                continue
            if stream == "err" and len(self._errors) < FOLLOW_ERRORS:
                self._errors = (self._errors + chunk)[:FOLLOW_ERRORS]
            return stream, chunk
        if self.exit is None:
            with suppress(asyncssh.Error, OSError, TimeoutError):
                await asyncio.wait_for(self._process.wait(), CLOSE_TIMEOUT)
            status = self._process.exit_status
            self.exit = Exit(status=None if status is None or status < 0 else status, errors=self._errors)
        raise StopAsyncIteration

    async def _stop(self) -> None:
        for reader in self._readers:
            reader.cancel()
        await asyncio.gather(*self._readers, return_exceptions=True)


@asynccontextmanager
async def follow(conn: Connection, argv: Sequence[str]) -> AsyncIterator[Follower]:
    """Runs argv under FOLLOW_WRAPPER on a channel of its own: `sh -c <wrapper> megoo-follow <argv…>`, each part
    shlex.quote'd. ValueError for an empty argv, more than 32 arguments, or an argument that is longer than 4096 or not
    printable. Leaving closes the channel, which ends the command. Raises SshError when the channel cannot start or
    breaks."""
    if not 1 <= len(argv) <= FOLLOW_MAX_ARGS:
        raise ValueError(f"a followed command takes 1 to {FOLLOW_MAX_ARGS} arguments, not {len(argv)}")
    for position, arg in enumerate(argv):
        if not isinstance(arg, str) or len(arg) > FOLLOW_MAX_ARG or not arg.isprintable():
            raise ValueError(f"argument {position} is not printable text of at most {FOLLOW_MAX_ARG} characters")
    command = " ".join(["sh", "-c", shlex.quote(FOLLOW_WRAPPER), "megoo-follow", *map(shlex.quote, argv)])
    try:
        # Stdin stays open: its EOF is what ends the command. Stderr is read, so it cannot stall stdout.
        process = await conn.create_process(command, encoding=None)
    except asyncssh.Error as error:
        raise SshError() from error
    follower = Follower(process)
    try:
        yield follower
    finally:
        await follower._stop()
        process.close()
        with suppress(asyncssh.Error, OSError, TimeoutError):
            await asyncio.wait_for(process.wait_closed(), CLOSE_TIMEOUT)
