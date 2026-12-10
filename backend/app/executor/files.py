"""A file write (MITA-47): what an approval of the file_write kind holds, and how the executor does it.

The approval's text is one canonical JSON object: the path, as_root, and the edits (1 to 20 of an old text and the
text that replaces it) or a new file's whole content. The gateway builds it with canonical() and the executor takes
only what parse() accepts, so both sides agree on every byte that was approved.

The executor reads the file on the server with file_read.sh, applies each edit where its old text stands exactly once,
and writes the result with file_write.sh, which keeps the file's owner and mode and renames a temporary file over it
only if the file still holds what was read. Both run as `sh -c` with their fixed text, under `sudo -n` when as_root.
The new content goes on stdin in base64, never in a command line. The output is the unified diff with both hashes.

No log line or exception message holds a path's content, an edit or the diff."""

import base64
import binascii
import difflib
import hashlib
import json
import math
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from app.executor.output import redact_and_cut
from app.executor.script import quote
from app.remote.files import TEXT_MAX, BadPath, clean_path
from app.ssh import client

MAX_EDITS = 20
READ_SCRIPT = Path(__file__).with_name("file_read.sh")
WRITE_SCRIPT = Path(__file__).with_name("file_write.sh")
# What the read can print: a status line, then TEXT_MAX bytes in base64 (76 characters and a newline per 57 bytes).
READ_KEEP = 4096 + (TEXT_MAX + 56) // 57 * 77
STATUS_KEEP = 4096
# What a diff says after a last line without a newline, as diff -u does.
NO_NEWLINE = "\n\\ No newline at end of file\n"
# Ends the here-document of the new content: a base64 line never holds "_".
CONTENT_END = "MEGOO_CONTENT_END"
# Without sudo rights for it, `sudo -n` cannot run the scripts: then the account may not touch the file.
SUDO_CHECK = b"sudo -n true </dev/null >/dev/null 2>&1 || { echo 'error permission_denied'; exit 0; }\n"
# A script that ended without its status line, or with one the executor does not know: it failed in a way it does
# not name.
FAILED = "file_write_failed"
# What the scripts' error lines may say.
SCRIPT_REASONS = frozenset(
    {"file_not_found", "file_exists", "not_a_regular_file", "too_large", "file_changed", "permission_denied", FAILED}
)


class BadFileWrite(ValueError):
    """The text is not a file write's canonical form. The message never holds the text."""


class FileWriteError(Exception):
    """The file write was refused or failed, for `reason`; nothing was written."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, repr=False)
class FileWrite:
    path: str
    as_root: bool
    edits: tuple[tuple[str, str], ...] | None  # (old, new), in order
    content: str | None  # a new file's whole content


@dataclass(frozen=True, repr=False)
class FileWriteResult:
    output: str  # the unified diff, cut to the cap; "" when error is set
    output_bytes: int
    truncated: bool
    error: str | None


def _dump(obj: object) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def canonical(
    path: str, as_root: bool, edits: Sequence[tuple[str, str]] | None = None, content: str | None = None
) -> str:
    """The approval's text of a file write. ValueError unless exactly one of edits and content is given."""
    if (edits is None) == (content is None):
        raise ValueError("a file write has edits or content, not both")
    obj: dict[str, object] = {"as_root": as_root, "path": path}
    if edits is not None:
        obj["edits"] = [{"new": new, "old": old} for old, new in edits]
    else:
        obj["content"] = content
    return _dump(obj)


def _text(value: object) -> str:
    """A string that holds no NUL and encodes as UTF-8. BadFileWrite otherwise."""
    if not isinstance(value, str) or "\x00" in value:
        raise BadFileWrite("not text")
    try:
        value.encode()
    except UnicodeEncodeError:
        raise BadFileWrite("not text") from None
    return value


def parse(text: str) -> FileWrite:
    """The file write the text holds. BadFileWrite unless it is exactly canonical()'s form, with an absolute normalised
    path of printable characters and 1 to 20 edits whose old texts are not empty and differ from their new ones."""
    try:
        obj = json.loads(text)
    except ValueError:
        raise BadFileWrite("not JSON") from None
    if not isinstance(obj, dict) or set(obj) not in ({"as_root", "path", "edits"}, {"as_root", "path", "content"}):
        raise BadFileWrite("not a file write")
    if not isinstance(obj["as_root"], bool):
        raise BadFileWrite("as_root is not a boolean")
    path = _text(obj["path"])
    # A control character, a newline above all, could end the scripts' status line early.
    if not path.isprintable():
        raise BadFileWrite("the path holds a control character")
    try:
        if clean_path(path) != path:
            raise BadFileWrite("the path is not normalised")
    except BadPath:
        raise BadFileWrite("the path is not absolute") from None
    edits = None
    content = None
    if "edits" in obj:
        raw = obj["edits"]
        if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_EDITS:
            raise BadFileWrite(f"a file write has 1 to {MAX_EDITS} edits")
        pairs = []
        for edit in raw:
            if not isinstance(edit, dict) or set(edit) != {"old", "new"}:
                raise BadFileWrite("an edit is not an old and a new text")
            old, new = _text(edit["old"]), _text(edit["new"])
            if not old or old == new:
                raise BadFileWrite("an edit changes nothing")
            pairs.append((old, new))
        edits = tuple(pairs)
    else:
        content = _text(obj["content"])
    if _dump(obj) != text:
        raise BadFileWrite("not the canonical form")
    return FileWrite(path=path, as_root=obj["as_root"], edits=edits, content=content)


def apply(text: str, edits: Sequence[tuple[str, str]]) -> str:
    """The text with each edit applied in order, each to the text the edits before it left. FileWriteError
    edit_not_found or edit_ambiguous when an old text does not stand exactly once (overlapping places count)."""
    for old, new in edits:
        at = text.find(old)
        if at < 0:
            raise FileWriteError("edit_not_found")
        if text.find(old, at + 1) >= 0:
            raise FileWriteError("edit_ambiguous")
        text = text[:at] + new + text[at + len(old) :]
    return text


def _invocation(script: Path, name: str, *args: str, as_root: bool) -> bytes:
    """`[sudo -n] sh -c '<script>' <name> '<arg>'…`, errors discarded: the script's status line says what failed."""
    words = [b"sudo -n sh -c" if as_root else b"sh -c", quote(script.read_bytes()), name.encode()]
    words += [quote(arg.encode()) for arg in args]
    return b" ".join(words) + b" 2>/dev/null"


def _status(output: bytes) -> tuple[list[str], bytes]:
    """The status line's words after "ok", and what follows the line. FileWriteError with the reason of an "error"
    line, or FAILED when there is no status line or its reason is not one of SCRIPT_REASONS."""
    line, _, rest = output.partition(b"\n")
    words = line.decode("utf-8", "replace").split(" ")
    if words[0] == "error":
        raise FileWriteError(words[1] if len(words) == 2 and words[1] in SCRIPT_REASONS else FAILED)
    if words[0] != "ok" or len(words) < 2:
        raise FileWriteError(FAILED)
    return words[1:], rest


def _resolved(path: str) -> str:
    """The resolved path the read printed. The script refuses one with a newline; FileWriteError FAILED for anything
    but an absolute path of printable characters, so no other text is taken for a path to write."""
    if not path.startswith("/") or not path.isprintable():
        raise FileWriteError(FAILED)
    return path


def _lines(text: str) -> list[str]:
    """The text's lines, each with its newline, split on "\\n" only: a form feed or a carriage return is text."""
    lines = [line + "\n" for line in text.split("\n")]
    lines[-1] = lines[-1][:-1]
    return lines if lines[-1] else lines[:-1]


def diff(path: str, old: str | None, new: str, old_sha: str | None, new_sha: str) -> bytes:
    """The unified diff of the two texts, with both hashes in its header. A new file's old side is /dev/null."""
    lines = difflib.unified_diff(
        _lines(old or ""),
        _lines(new),
        fromfile="/dev/null" if old is None else f"a{path}",
        tofile=f"b{path}",
        fromfiledate="" if old_sha is None else f"sha256:{old_sha}",
        tofiledate=f"sha256:{new_sha}",
    )
    return "".join(line if line.endswith("\n") else line + NO_NEWLINE for line in lines).encode()


async def write(
    conn: client.Connection, fw: FileWrite, cap: int, *, shell: client.ShellName, timeout: int
) -> FileWriteResult:
    """Reads the file, applies the edits (or takes the new content), writes it, and answers the diff cut to the cap.
    A refusal or a failure answers its reason in error, with nothing written. The read and the write together run
    within timeout seconds, give or take the last second.
    SshFailure when the connection breaks."""
    prefix = SUDO_CHECK if fw.as_root else b""
    deadline = time.monotonic() + timeout
    try:
        mode = "new" if fw.content is not None else "edit"
        script = prefix + _invocation(READ_SCRIPT, "megoo-read", fw.path, mode, as_root=fw.as_root) + b"\n"
        read = await client.run_stdin_script(conn, shell, script, timeout=timeout, keep=READ_KEEP)
        words, body = _status(read.kept)
        # The path may hold spaces: the fields after it are counted from the end.
        if fw.content is not None:
            path, _, word = " ".join(words).rpartition(" ")
            if word != "new" or body:
                raise FileWriteError(FAILED)
            resolved = _resolved(path)
            old, old_sha, expected = None, None, "new"
            new = fw.content
        else:
            fields = " ".join(words).rsplit(" ", 5)
            if len(fields) != 6 or not fields[4].isascii() or not fields[4].isdigit():
                raise FileWriteError(FAILED)
            resolved, size, old_sha = _resolved(fields[0]), int(fields[4]), fields[5]
            if size > TEXT_MAX:
                raise FileWriteError("too_large")
            try:
                data = base64.b64decode(body, validate=False)
            except binascii.Error:
                raise FileWriteError(FAILED) from None
            # What was read is what was hashed: else the file changed while it was read.
            if len(data) != size or hashlib.sha256(data).hexdigest() != old_sha:
                raise FileWriteError("file_changed")
            if b"\x00" in data:
                raise FileWriteError("not_text")
            try:
                old = data.decode()
            except UnicodeDecodeError:
                raise FileWriteError("not_text") from None
            assert fw.edits is not None
            new = apply(old, fw.edits)
            expected = old_sha
        encoded = new.encode()
        if len(encoded) > TEXT_MAX:
            raise FileWriteError("too_large")
        script = (
            prefix
            + _invocation(WRITE_SCRIPT, "megoo-write", resolved, expected, as_root=fw.as_root)
            + f" <<'{CONTENT_END}'\n".encode()
            + base64.encodebytes(encoded)
            + f"{CONTENT_END}\n".encode()
        )
        # The read and the write share the execution's time: the write gets what the read left, at least a second.
        left = max(1, math.ceil(deadline - time.monotonic()))
        written = await client.run_stdin_script(conn, shell, script, timeout=left, keep=STATUS_KEEP)
        words, _ = _status(written.kept)
        new_sha = hashlib.sha256(encoded).hexdigest()
        if words != [new_sha]:
            raise FileWriteError(FAILED)
    except FileWriteError as error:
        return FileWriteResult(output="", output_bytes=0, truncated=False, error=error.reason)
    changes = diff(resolved, old, new, old_sha, new_sha)
    cut = redact_and_cut(changes, len(changes), cap, 0, None)
    return FileWriteResult(
        output=cut.output.decode("utf-8", "replace"), output_bytes=len(changes), truncated=cut.truncated, error=None
    )
