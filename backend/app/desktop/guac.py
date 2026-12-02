"""The Guacamole protocol, which guacd speaks. This module is the only one that talks to guacd.

An instruction is its opcode and then its arguments, each element written as <length>.<value>, separated by ',' and
ended by ';': "6.select,3.rdp;" is select("rdp"). A length is decimal digits and counts the value's Unicode code
points, not its bytes, and the whole is UTF-8 on the wire. An instruction has at most MAX_INSTRUCTION code points,
prefixes and separators included; a longer one, or any malformed input, is a GuacProtocolError.

MARKER is an instruction no one else sends; it ends a complete desktop recording dump.

open_connection and join_connection do guacd's handshake and return once guacd says "ready". The remote desktop is
not up yet then: guacd first sends a cursor, a mouse and a sync of its own, and only then either the remote screen (a
size of layer 0 and its img streams) or an "error" with a message and a status. A sync alone is not a frame.

The statuses of guacd 1.6.0's "error", as tested against the fake desktop, and what the desktop socket makes of them
before the first frame:

- 0x0301 CLIENT_UNAUTHORIZED (RDP: a wrong password, "Authentication failure") and 0x0303 CLIENT_FORBIDDEN:
  sign_in_refused.
- 0x0207 UPSTREAM_NOT_FOUND (RDP: a certificate other than cert-fingerprints, "SSL/TLS connection failed"; VNC: a
  wrong password or an unreachable server alike, "Aborted. See logs."), 0x0202 and 0x0208: unreachable. For RDP the
  socket compares the certificate itself before it connects, so a changed one is host_key_changed first.
- Any other: desktop_error.

After it: 0x0209 is session_conflict; 0x020B, 0x0206, a "disconnect" instruction or the end of the stream are
server_closed; any other status is connection_lost.
"""

import asyncio
import codecs
from collections import deque
from dataclasses import dataclass
from typing import Literal

MAX_INSTRUCTION = 65_536          # characters of one instruction, opcode and args with their prefixes
HANDSHAKE_TIMEOUT = 10.0           # seconds: the TCP connection, then the handshake up to "ready"
CLOSE_TIMEOUT = 2.0                # seconds: sending "disconnect" when closing
MARKER = b"9.megoo-end;"           # ends a complete desktop recording dump
READ_SIZE = 65_536                 # bytes read from guacd at a time
IMAGE_TYPES = ("image/png", "image/jpeg", "image/webp")

_DIGITS = "0123456789"


class GuacProtocolError(ValueError):
    """Malformed or oversize input."""


class GuacdUnavailable(Exception):
    """No TCP connection to guacd, or no answer to the handshake within HANDSHAKE_TIMEOUT."""


class GuacdClosed(Exception):
    """guacd closed the connection, or it broke."""


class GuacdError(Exception):
    """An "error" instruction guacd sent during the handshake: its message and its status."""

    def __init__(self, message: str, status: int) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


@dataclass(frozen=True)
class Instruction:
    opcode: str
    args: tuple[str, ...]


def encode(opcode: str, *args: str) -> bytes:
    """The instruction in UTF-8, each element prefixed by its length in code points."""
    return (",".join(f"{len(element)}.{element}" for element in (opcode, *args)) + ";").encode()


class Parser:
    """Splits a byte stream into instructions.

    feed returns each complete instruction with its exact raw bytes, and keeps a partial one, a split multi-byte
    character too, for the next feed. After a GuacProtocolError the parser is not to be fed again.
    """

    def __init__(self, max_length: int = MAX_INSTRUCTION) -> None:
        self._max_length = max_length
        self._max_digits = len(str(max_length))
        self._decoder = codecs.getincrementaldecoder("utf-8")()
        self._buffer = ""

    def feed(self, data: bytes) -> list[tuple[Instruction, bytes]]:
        try:
            self._buffer += self._decoder.decode(data)
        except UnicodeDecodeError as exc:
            raise GuacProtocolError("invalid UTF-8") from exc
        out = []
        while (taken := self._take()) is not None:
            instruction, text = taken
            out.append((instruction, text.encode()))
        if len(self._buffer) > self._max_length:
            raise GuacProtocolError("instruction too long")
        return out

    def _take(self) -> tuple[Instruction, str] | None:
        """The first complete instruction of the buffer and its text, removed from it, or None if there is none."""
        buffer, size = self._buffer, len(self._buffer)
        elements: list[str] = []
        position = 0
        while True:
            dot = position
            while dot < size and buffer[dot] in _DIGITS:
                dot += 1
            if dot - position > self._max_digits:
                raise GuacProtocolError("length too long")
            if dot == size:
                return None
            if dot == position or buffer[dot] != ".":
                raise GuacProtocolError("malformed length")
            end = dot + 1 + int(buffer[position:dot])
            if end + 1 > self._max_length:
                raise GuacProtocolError("instruction too long")
            if end >= size:
                return None
            elements.append(buffer[dot + 1:end])
            separator = buffer[end]
            if separator == ";":
                self._buffer = buffer[end + 1:]
                return Instruction(elements[0], tuple(elements[1:])), buffer[:end + 1]
            if separator != ",":
                raise GuacProtocolError("malformed separator")
            position = end + 1


@dataclass(frozen=True)
class ScreenSize:
    width: int
    height: int
    dpi: int


class GuacdConnection:
    """One TCP connection to guacd after its handshake, with connection_id the id "ready" gave ("$…").

    read() returns guacd's instructions one at a time with their raw bytes, those that came with "ready" first.
    """

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connection_id = ""
        self._reader = reader
        self._writer = writer
        self._parser = Parser()
        self._pending: deque[tuple[Instruction, bytes]] = deque()
        self._closed = False

    async def read(self) -> tuple[Instruction, bytes]:
        while not self._pending:
            if self._closed:
                raise GuacdClosed("closed")
            try:
                data = await self._reader.read(READ_SIZE)
            except OSError as exc:
                raise GuacdClosed(str(exc)) from exc
            if not data:
                raise GuacdClosed("guacd closed the connection")
            self._pending.extend(self._parser.feed(data))
        return self._pending.popleft()

    async def write(self, raw: bytes) -> None:
        if self._closed or self._writer.is_closing():
            raise GuacdClosed("closed")
        try:
            self._writer.write(raw)
            await self._writer.drain()
        except OSError as exc:
            raise GuacdClosed(str(exc)) from exc

    async def close(self) -> None:
        """Sends "disconnect" when it can, then closes. Idempotent."""
        if self._closed:
            return
        self._closed = True
        if not self._writer.is_closing():
            try:
                self._writer.write(encode("disconnect"))
                await asyncio.wait_for(self._writer.drain(), CLOSE_TIMEOUT)
            except (OSError, TimeoutError):
                pass
        self._writer.close()
        try:
            await asyncio.wait_for(self._writer.wait_closed(), CLOSE_TIMEOUT)
        except (OSError, TimeoutError):
            pass

    async def _expect(self, opcode: str) -> Instruction:
        """The next instruction, which must be this opcode. An "error" is a GuacdError."""
        instruction, _ = await self.read()
        if instruction.opcode == "error":
            message, status = (*instruction.args, "", "")[:2]
            raise GuacdError(message, int(status) if status.isdigit() else 0)
        if instruction.opcode != opcode:
            raise GuacProtocolError(f"expected {opcode!r} from guacd, got {instruction.opcode!r}")
        return instruction


async def open_connection(protocol: Literal["rdp", "vnc"], params: dict[str, str], size: ScreenSize, *,
                          host: str, port: int) -> GuacdConnection:
    """A new RDP or VNC connection through guacd with these parameters, past "ready"."""
    return await _handshake(protocol, params, size, host=host, port=port)


async def join_connection(connection_id: str, size: ScreenSize, *, host: str, port: int) -> GuacdConnection:
    """A read-only connection joining the live connection with this id. guacd brings it up to date."""
    return await _handshake(connection_id, {"read-only": "true"}, size, host=host, port=port)


async def _handshake(selector: str, params: dict[str, str], size: ScreenSize, *, host: str,
                     port: int) -> GuacdConnection:
    """select; guacd answers "args" (its protocol version, then the names of its parameters); size, audio, video and
    image; connect with the version echoed, then each named parameter's value or ""; guacd answers "ready" with the
    connection's id."""
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), HANDSHAKE_TIMEOUT)
    except (OSError, TimeoutError) as exc:
        raise GuacdUnavailable(f"no connection to guacd at {host}:{port}") from exc
    connection = GuacdConnection(reader, writer)
    try:
        async with asyncio.timeout(HANDSHAKE_TIMEOUT):
            await connection.write(encode("select", selector))
            names = list((await connection._expect("args")).args)
            values = [names.pop(0)] if names and names[0].startswith("VERSION_") else []
            values += [params.get(name, "") for name in names]
            await connection.write(
                encode("size", str(size.width), str(size.height), str(size.dpi))
                + encode("audio")
                + encode("video")
                + encode("image", *IMAGE_TYPES)
                + encode("connect", *values)
            )
            connection.connection_id = (await connection._expect("ready")).args[0]
    except TimeoutError as exc:
        await connection.close()
        raise GuacdUnavailable("guacd did not finish the handshake") from exc
    except BaseException:
        await connection.close()
        raise
    return connection
