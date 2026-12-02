"""Which Guacamole instructions pass in each direction, which are recorded, and the clipboard streams held. Pure.

The browser's instructions pass an allow-list: the pointer, keys, the screen's size and flow control, each with
well-formed arguments, and with the clipboard on, text clipboard streams the browser opened, one at a time. Nothing
else reaches guacd: no file, pipe or object, no connection parameter.

What guacd sends the person passes unless it is a stream other than an image or a clipboard (file, pipe, argv, audio,
video, an object's body, a nested one), a filesystem object, or a prompt for parameters. A watcher gets drawing and
flow control only. A clipboard stream is held, not forwarded, by the bridge, which forwards it whole once it ends.

guacd and the browser each number the streams they open; an index is free again once its stream ends.
"""

import base64
import binascii
import re
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal

from app.desktop.guac import Instruction

CLIPBOARD_MAX = 262_144              # decoded bytes of one clipboard stream
MAX_SCREEN = 8192                    # pixels of a side, and the largest DPI
CLIPBOARD_TYPE = "text/plain"

WATCHER_TO_GUACD = frozenset({"sync", "ack", "nop"})

_DRAWING = frozenset({
    "arc", "cfill", "clip", "close", "copy", "cstroke", "cursor", "curve", "dispose", "distort", "identity", "img",
    "lfill", "line", "lstroke", "move", "pop", "push", "rect", "reset", "set", "shade", "size", "start", "transfer",
    "transform", "sync", "nop", "mouse", "error", "disconnect",
})
# The instructions of guacd that open a stream, and the position of the stream's index among their arguments.
_OPENERS = {"img": 0, "clipboard": 0, "file": 0, "pipe": 0, "audio": 0, "video": 0, "argv": 0, "nest": 0, "body": 1}
_PERSON_DROPS = frozenset({"file", "pipe", "argv", "audio", "video", "nest", "body", "filesystem", "required"})

_INTEGER = re.compile(r"-?[0-9]{1,10}")
_INDEX = re.compile(r"0|[1-9][0-9]{0,9}")


class Verdict(StrEnum):
    FORWARD = "forward"
    DROP = "drop"
    HOLD = "hold"                    # a clipboard stream's piece, for the bridge to hold


def _integers(args: tuple[str, ...]) -> list[int] | None:
    if not all(_INTEGER.fullmatch(arg) for arg in args):
        return None
    return [int(arg) for arg in args]


def _is_index(value: str) -> bool:
    return _INDEX.fullmatch(value) is not None


class BrowserFilter:
    """What the person's browser sends."""

    def __init__(self, *, clipboard: bool) -> None:
        self._clipboard = clipboard
        self._open: str | None = None          # the index of the clipboard stream the browser has open

    def check(self, ins: Instruction) -> Verdict:
        opcode, args = ins.opcode, ins.args
        if opcode in ("clipboard", "blob", "end"):
            return self._clipboard_piece(ins) if self._clipboard else Verdict.DROP
        values = _integers(args) if opcode in ("mouse", "key", "size", "sync") else None
        match opcode:
            case "mouse":
                allowed = values is not None and len(values) == 3
            case "key":
                allowed = values is not None and len(values) == 2
            case "size":
                allowed = values is not None and len(values) in (2, 3) and all(1 <= v <= MAX_SCREEN for v in values)
            case "sync":
                allowed = values is not None and len(values) == 1
            case "ack":
                allowed = len(args) == 3
            case "nop" | "disconnect":
                allowed = not args
            case _:
                allowed = False
        return Verdict.FORWARD if allowed else Verdict.DROP

    def _clipboard_piece(self, ins: Instruction) -> Verdict:
        opcode, args = ins.opcode, ins.args
        if opcode == "clipboard":
            if self._open is None and len(args) == 2 and _is_index(args[0]) and args[1] == CLIPBOARD_TYPE:
                self._open = args[0]
                return Verdict.HOLD
            return Verdict.DROP
        if self._open is None or not args or args[0] != self._open or len(args) != (2 if opcode == "blob" else 1):
            return Verdict.DROP
        if opcode == "end":
            self._open = None
        return Verdict.HOLD


def recorded_from_browser(ins: Instruction) -> bool:
    """Whether a browser instruction goes into the recording: the pointer, so the replay shows it. Keys never do."""
    return ins.opcode == "mouse"


class GuacdFilter:
    """What guacd sends, for the person or a watcher."""

    def __init__(self, *, role: Literal["person", "watcher"], clipboard: bool) -> None:
        self._role = role
        self._clipboard = clipboard
        self._streams: dict[str, str] = {}     # stream index -> the opcode that opened it

    def check(self, ins: Instruction) -> Verdict:
        opcode, args = ins.opcode, ins.args
        if opcode in ("blob", "end"):
            opener = self._streams.get(args[0]) if args else None
            if opener is not None and opcode == "end":
                del self._streams[args[0]]
        elif opcode in _OPENERS:
            position = _OPENERS[opcode]
            if len(args) <= position:
                return Verdict.DROP
            opener = self._streams[args[position]] = opcode
        else:
            opener = None
            if self._role == "watcher":
                return Verdict.FORWARD if opcode in _DRAWING else Verdict.DROP
            return Verdict.DROP if opcode in _PERSON_DROPS else Verdict.FORWARD
        return self._stream_verdict(opener)

    def _stream_verdict(self, opener: str | None) -> Verdict:
        if opener == "img":
            return Verdict.FORWARD
        if opener == "clipboard" and self._role == "person" and self._clipboard:
            return Verdict.HOLD
        return Verdict.DROP


@dataclass
class ClipboardHold:
    """One clipboard stream held until it ends: its instructions' exact bytes, and the decoded size of its blobs."""

    stream: str
    mimetype: str
    raw: bytearray = field(default_factory=bytearray)
    size: int = 0
    refused: bool = field(default=False, init=False)

    def add(self, ins: Instruction, raw: bytes) -> bool:
        """Adds a blob or the end. False, and nothing added from then on, once the size passes CLIPBOARD_MAX or a blob
        is not base64."""
        if not self.refused and ins.opcode == "blob":
            try:
                self.size += len(base64.b64decode(ins.args[1], validate=True))
            except (binascii.Error, IndexError):
                self.refused = True
            self.refused = self.refused or self.size > CLIPBOARD_MAX
        if self.refused:
            return False
        self.raw += raw
        return True
