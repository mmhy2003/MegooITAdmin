"""The only module that opens SSH connections: a host key fetch for pinning, and a sign-in that trusts the pinned
host key and nothing else, and what the signed-in account may do with sudo. shell() opens the account's login shell on a
PTY (TERM=xterm-256color), as the browser terminal uses it. sftp() opens the SFTP subsystem of a connection, and
file_sha256() hashes a file on the server. run_stdin_script() writes the executor's script to the stdin of bash, or of
sh where shell_of() finds no bash, under the server's timeout, so nothing of the script is in a command line."""

import asyncio
import re
import shlex
import stat as stat_module
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass
from typing import Literal

import asyncssh

from app.ssh import hostkeys, keys
from app.vault.crypto import VaultError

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
SFTP_CHUNK = 65536  # bytes a reader returns at most
HASH_TIMEOUT = 300  # seconds sha256sum may take on the server
ShellName = Literal["bash", "sh"]  # not "Shell": that name is the PTY class
KILL_AFTER = 5  # seconds between timeout's TERM and its KILL on the server
BACKSTOP_SLACK = 10  # seconds the executor's own clock waits past timeout + KILL_AFTER
MAX_STDIN_TIMEOUT = 86400  # seconds
SHELL_PROBE = (
    "if command -v bash >/dev/null 2>&1; then echo bash; else echo sh; fi; "
    "if command -v timeout >/dev/null 2>&1; then echo timeout; fi"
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


class SftpUnavailable(SshFailure):
    reason = "sftp_unavailable"


class KeyUnavailable(SshFailure):
    """The vault door did not hand over the platform's key: nothing was connected."""

    reason = "vault_unavailable"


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
    address: str,
    port: int,
    username: str,
    pinned: str,
    *,
    keepalive: float | None = None,
    key: asyncssh.SSHKey | None = None,
) -> AsyncIterator[asyncssh.SSHClientConnection]:
    """Signs in as `username` with `key`, else the platform's key, only if the server presents the `pinned` host key.
    With `keepalive`, a keepalive goes every that many seconds, and KEEPALIVE_COUNT unanswered ones close the
    connection."""
    pinned_key = hostkeys.parse(pinned)
    # Before the try: a key the vault door does not hand over is vault_unavailable, not "unreachable".
    try:
        client_key = key or await keys.client_key()
    except VaultError:
        raise KeyUnavailable() from None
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
class ShellInfo:
    shell: ShellName
    has_timeout: bool


async def shell_of(conn: Connection) -> ShellInfo:
    """Whether the server has bash, else sh, and whether it has timeout, from SHELL_PROBE. SshError when the probe
    fails or prints anything else."""
    try:
        result = await conn.run(SHELL_PROBE, timeout=COMMAND_TIMEOUT)
    except (asyncssh.Error, TimeoutError) as error:
        raise SshError() from error
    lines = str(result.stdout).splitlines()
    if result.exit_status != 0 or lines not in (["bash"], ["sh"], ["bash", "timeout"], ["sh", "timeout"]):
        raise SshError()
    shell: ShellName = "bash" if lines[0] == "bash" else "sh"
    return ShellInfo(shell=shell, has_timeout=len(lines) == 2)


@dataclass(frozen=True)
class StdinScriptResult:
    exit_status: int | None  # None: a signal, a broken channel, or the clock ran out
    kept: bytes  # the first `keep` bytes of the output
    output_bytes: int  # everything the command printed
    clock_ran_out: bool  # the executor's own backstop fired


async def run_stdin_script(
    conn: Connection, shell: ShellName, script: bytes, *, timeout: int, keep: int
) -> StdinScriptResult:
    """Runs `timeout -k 5 <timeout> bash --noprofile --norc -s` (or `... sh -s`) on a channel of its own, with error
    output discarded (the script merges what matters with 2>&1). Writes the script, then EOF. Reads the output to its
    end: keeps the first `keep` bytes and counts the rest. Then waits for the exit status. All of it within timeout +
    KILL_AFTER + BACKSTOP_SLACK seconds; otherwise it closes the channel without waiting for its close and returns
    clock_ran_out=True. ValueError for a shell outside ShellName, a timeout that is not an int from 1 to 86400, or a
    keep below 1. SshError when the channel cannot start or breaks."""
    if shell not in ("bash", "sh"):
        raise ValueError("the shell must be bash or sh")
    if type(timeout) is not int or not 1 <= timeout <= MAX_STDIN_TIMEOUT:
        raise ValueError(f"timeout must be an int from 1 to {MAX_STDIN_TIMEOUT}, not {timeout!r}")
    if type(keep) is not int or keep < 1:
        raise ValueError(f"keep must be an int of at least 1, not {keep!r}")
    command = f"timeout -k {KILL_AFTER} {timeout} " + ("bash --noprofile --norc -s" if shell == "bash" else "sh -s")
    try:
        process = await conn.create_process(command, encoding=None, stderr=asyncssh.DEVNULL)
    except asyncssh.Error as error:
        raise SshError() from error
    clock_ran_out = False
    try:
        try:
            process.stdin.write(script)
            process.stdin.write_eof()
        except (asyncssh.Error, OSError) as error:
            raise SshError() from error
        kept = b""
        total = 0
        try:
            async with asyncio.timeout(timeout + KILL_AFTER + BACKSTOP_SLACK):
                while chunk := await process.stdout.read(SCRIPT_CHUNK):
                    if len(kept) < keep:
                        kept += chunk[: keep - len(kept)]
                    total += len(chunk)
                await process.wait()
        except TimeoutError:
            clock_ran_out = True
        except (asyncssh.Error, OSError) as error:
            raise SshError() from error
        status = None if clock_ran_out else process.exit_status
        return StdinScriptResult(
            exit_status=None if status is None or status < 0 else status,
            kept=kept,
            output_bytes=total,
            clock_ran_out=clock_ran_out,
        )
    finally:
        process.close()
        # As in _bounded: after the clock ran out, the channel closes on its own later.
        if not clock_ran_out:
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


FileReason = Literal[
    "no_such_file", "permission_denied", "exists", "not_empty", "not_a_file", "is_a_directory", "not_a_folder",
    "failure",
]
FileKind = Literal["file", "folder", "link", "other"]
_KINDS: dict[int, FileKind] = {stat_module.S_IFREG: "file", stat_module.S_IFDIR: "folder", stat_module.S_IFLNK: "link"}
# The SFTP errors that have a reason of their own; any other one is "failure". OpenSSH answers only the first two and
# FAILURE, so Sftp checks the others itself before it acts.
_REASONS: list[tuple[type[asyncssh.SFTPError], FileReason]] = [
    (asyncssh.SFTPNoSuchFile, "no_such_file"),
    (asyncssh.SFTPPermissionDenied, "permission_denied"),
    (asyncssh.SFTPFileAlreadyExists, "exists"),
    (asyncssh.SFTPFileIsADirectory, "is_a_directory"),
    (asyncssh.SFTPNotADirectory, "not_a_folder"),
    (asyncssh.SFTPDirNotEmpty, "not_empty"),
]


class FileRefused(Exception):
    """The server refused a file action, for `reason`."""

    def __init__(self, reason: FileReason) -> None:
        super().__init__(reason)
        self.reason = reason


def _refused(error: Exception) -> Exception:
    """What an asyncssh error of an SFTP call becomes: a FileRefused with its reason, or SshError for a broken
    connection."""
    if isinstance(error, asyncssh.SFTPError):
        reason = next((reason for kind, reason in _REASONS if isinstance(error, kind)), "failure")
        return FileRefused(reason)
    return SshError()


@contextmanager
def _sftp_errors() -> Iterator[None]:
    try:
        yield
    except (asyncssh.Error, OSError) as error:
        raise _refused(error) from error


@dataclass(frozen=True)
class FileStat:
    kind: FileKind
    size: int | None
    modified: int | None  # epoch seconds
    mode: int | None  # the permission bits, & 0o7777


def _stat_of(attrs: asyncssh.SFTPAttrs) -> FileStat:
    permissions = attrs.permissions
    kind = "other" if permissions is None else _KINDS.get(stat_module.S_IFMT(permissions), "other")
    return FileStat(
        kind=kind,
        size=attrs.size,
        modified=None if attrs.mtime is None else int(attrs.mtime),
        mode=None if permissions is None else permissions & 0o7777,
    )


@dataclass(frozen=True)
class FileEntry:
    name: bytes  # raw, so a name that is not UTF-8 is still listed
    stat: FileStat  # not followed: a link is "link"
    link_target: bytes | None  # a link's target, None for anything else or when it could not be read


class SftpReader:
    """The bytes of a remote file, in pieces."""

    def __init__(self, file: asyncssh.SFTPClientFile) -> None:
        self._file = file

    async def read(self, size: int = SFTP_CHUNK) -> bytes:
        """At most `size` bytes; b"" at the end of the file."""
        with _sftp_errors():
            return await self._file.read(size)


class SftpWriter:
    """Bytes into a remote file, in pieces."""

    def __init__(self, file: asyncssh.SFTPClientFile) -> None:
        self._file = file

    async def write(self, data: bytes) -> None:
        with _sftp_errors():
            await self._file.write(data)


class Sftp:
    """The SFTP subsystem of a signed-in connection. Paths are text; names in a listing are bytes. A server's refusal
    raises FileRefused with its reason, a broken connection SshError."""

    def __init__(self, client: asyncssh.SFTPClient) -> None:
        self._client = client

    async def home(self) -> str:
        """The folder the account starts in: its home folder."""
        with _sftp_errors():
            return await self._client.realpath(".")

    async def list(self, path: str, limit: int) -> tuple[list[FileEntry], bool]:
        """At most `limit` entries of the folder, without "." and "..", and whether more were left out."""
        if (await self.stat(path)).kind != "folder":
            raise FileRefused("not_a_folder")
        with _sftp_errors():
            names = await self._client.readdir(path.encode())
        entries: list[FileEntry] = []
        for name in names:
            if name.filename in (b".", b".."):
                continue
            if len(entries) == limit:
                return entries, True
            entry_stat = _stat_of(name.attrs)
            target = None
            if entry_stat.kind == "link":
                with suppress(FileRefused):
                    with _sftp_errors():
                        target = await self._client.readlink(path.encode().rstrip(b"/") + b"/" + name.filename)
            entries.append(FileEntry(name=name.filename, stat=entry_stat, link_target=target))
        return entries, False

    async def lstat(self, path: str) -> FileStat:
        """The path itself: a link is "link"."""
        with _sftp_errors():
            return _stat_of(await self._client.lstat(path))

    async def stat(self, path: str) -> FileStat:
        """What the path leads to, following links."""
        with _sftp_errors():
            return _stat_of(await self._client.stat(path))

    async def readlink(self, path: str) -> str | None:
        """A link's target; None for anything else, or when it could not be read."""
        with suppress(FileRefused):
            with _sftp_errors():
                target = await self._client.readlink(path.encode())
            return target.decode("utf-8", "replace")
        return None

    @asynccontextmanager
    async def reader(self, path: str) -> AsyncIterator[SftpReader]:
        """Opens the file for reading; FileRefused("is_a_directory") for a folder."""
        if (await self.stat(path)).kind == "folder":
            raise FileRefused("is_a_directory")
        # block_size=-1: the server's own limits (OpenSSH closes the connection on a message over 256 KB).
        with _sftp_errors():
            file = await self._client.open(path, "rb", block_size=-1)
        try:
            yield SftpReader(file)
        finally:
            with suppress(asyncssh.Error, OSError):
                await file.close()

    @asynccontextmanager
    async def writer(self, path: str, *, exclusive: bool) -> AsyncIterator[SftpWriter]:
        """Opens the file for writing. Exclusive: a new file, FileRefused("exists") when the path is taken. Otherwise
        an existing file is truncated in place, so its owner and mode stay."""
        if exclusive:
            await self._absent(path)
        with _sftp_errors():
            file = await self._client.open(path, "xb" if exclusive else "wb", block_size=-1)
        try:
            yield SftpWriter(file)
        finally:
            with suppress(asyncssh.Error, OSError):
                await file.close()

    async def rename(self, old: str, new: str) -> None:
        """Renames, and never replaces: FileRefused("exists") when `new` is taken."""
        await self._absent(new)
        with _sftp_errors():
            await self._client.rename(old, new)

    async def replace(self, old: str, new: str) -> None:
        """Renames, replacing what `new` held (posix-rename)."""
        with _sftp_errors():
            await self._client.posix_rename(old, new)

    async def remove(self, path: str) -> None:
        with _sftp_errors():
            await self._client.remove(path)

    async def rmdir(self, path: str) -> None:
        """Removes an empty folder: FileRefused("not_empty") when it holds anything."""
        entries, _ = await self.list(path, 1)
        if entries:
            raise FileRefused("not_empty")
        with _sftp_errors():
            await self._client.rmdir(path)

    async def chmod(self, path: str, mode: int) -> None:
        with _sftp_errors():
            await self._client.chmod(path, mode)

    async def close(self) -> None:
        """Ends the SFTP session, waiting at most CLOSE_TIMEOUT seconds. The connection stays open."""
        self._client.exit()
        with suppress(asyncssh.Error, OSError, TimeoutError):
            await asyncio.wait_for(self._client.wait_closed(), CLOSE_TIMEOUT)

    async def _absent(self, path: str) -> None:
        try:
            await self.lstat(path)
        except FileRefused as refused:
            if refused.reason == "no_such_file":
                return
            raise
        raise FileRefused("exists")


async def sftp(conn: Connection) -> Sftp:
    """Starts the SFTP subsystem on the connection. SftpUnavailable when the server does not offer it, SshError on a
    broken connection."""
    try:
        client = await conn.start_sftp_client()
    except (asyncssh.ChannelOpenError, asyncssh.SFTPError) as error:
        raise SftpUnavailable() from error
    except (asyncssh.Error, OSError) as error:
        raise SshError() from error
    return Sftp(client)


class HashUnavailable(Exception):
    """sha256sum did not finish on the server within HASH_TIMEOUT seconds."""


_SHA256 = re.compile(rb"\\?([0-9a-f]{64}) ")


async def file_sha256(conn: Connection, path: str) -> str | None:
    """The file's SHA-256 as sha256sum computes it on the server, as 64 hex characters. None when the server has no
    sha256sum, the path is one a command cannot carry, or it fails: the caller then hashes the file itself.
    HashUnavailable when it took longer than HASH_TIMEOUT seconds. SshError on a broken connection."""
    try:
        result = await run_command(
            conn, ["timeout", str(HASH_TIMEOUT), "sha256sum", "--", path], timeout=HASH_TIMEOUT + 10, max_output=8192
        )
    except ValueError:
        return None
    except ScriptTimeout as error:
        raise HashUnavailable() from error
    if result.exit_status == 124:
        raise HashUnavailable()
    if result.exit_status != 0:
        return None
    # A name with a backslash or a newline is escaped, and its line starts with "\".
    found = _SHA256.match(result.output)
    return found.group(1).decode() if found else None
