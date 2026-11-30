"""The Guacamole protocol, which guacd speaks. This module is the only one that talks to guacd.

An instruction is its opcode and then its arguments, each element written as <length>.<value>, separated by ',' and
ended by ';': "6.select,3.rdp;" is select("rdp"). A length is decimal digits and counts the value's Unicode code
points, not its bytes, and the whole is UTF-8 on the wire. An instruction has at most MAX_INSTRUCTION code points,
prefixes and separators included; a longer one, or any malformed input, is a GuacProtocolError.

MARKER is an instruction no one else sends; it ends a complete desktop recording dump.
"""

import codecs
from dataclasses import dataclass

MAX_INSTRUCTION = 65_536          # characters of one instruction, opcode and args with their prefixes
MARKER = b"9.megoo-end;"           # ends a complete desktop recording dump

_DIGITS = "0123456789"


class GuacProtocolError(ValueError):
    """Malformed or oversize input."""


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
