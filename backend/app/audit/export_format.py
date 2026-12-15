"""The events file of an audit export: one CSV row or one JSON line per event, and reading their numbers and hashes
back.

A JSON line is the event's hashed document with its hash added, so anyone can re-hash it. A CSV cell that a
spreadsheet would run as a formula gets one apostrophe in front; restore() takes it off again.
"""

import csv
import io
import ipaddress
import json
import re
from typing import Any, BinaryIO, Literal

from app.audit import chain
from app.audit.models import CHAINED_COLUMNS, AuditEvent

COLUMNS: tuple[str, ...] = ("seq", "time", *CHAINED_COLUMNS, "prev_hash", "hash")
FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r", "'")

_HASH = re.compile(r"[0-9a-f]{64}")

# Nothing caps an event's JSON columns, so a cell can be larger than the csv module's default limit of 128 KiB. A
# cell is never larger than its events file, whose size the export and Verify already bound.
csv.field_size_limit(2**31 - 1)


class Unreadable(ValueError):
    """An events file whose rows cannot be read back."""


def neutralise(cell: str) -> str:
    """The cell with an apostrophe in front when a spreadsheet would run it as a formula."""
    return "'" + cell if cell.startswith(FORMULA_STARTS) else cell


def restore(cell: str) -> str:
    """The text as recorded: the cell without the one apostrophe neutralise() added."""
    return cell[1:] if cell.startswith("'") else cell


def csv_header() -> list[str]:
    return list(COLUMNS)


def _cell(name: str, value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, bytes):
        return value.hex()
    if isinstance(value, dict | list):
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    if name == "source_ip":
        return str(ipaddress.ip_interface(str(value)).ip)
    return str(value)


def csv_row(event: AuditEvent) -> list[str]:
    """The event's cells in the order of COLUMNS."""
    cells = [str(event.seq), chain.time_text(event.time)]
    cells += [_cell(name, getattr(event, name)) for name in CHAINED_COLUMNS]
    cells += [event.prev_hash.hex(), event.hash.hex()]
    return [neutralise(cell) for cell in cells]


def json_line(event: AuditEvent) -> bytes:
    """The event's hashed document with its hash, as one canonical line. Nothing in it is neutralised."""
    columns = {name: getattr(event, name) for name in CHAINED_COLUMNS}
    doc = chain.document(event.seq, event.time, event.prev_hash, columns)
    return chain.canonical({**doc, "hash": event.hash.hex()}) + b"\n"


def _hash(text: Any) -> bytes:
    if not isinstance(text, str) or not _HASH.fullmatch(text):
        raise Unreadable("a hash is not 64 lowercase hex digits")
    return bytes.fromhex(text)


def _csv_rows(stream: BinaryIO) -> list[tuple[int, bytes]]:
    text = io.TextIOWrapper(stream, encoding="utf-8", newline="")
    reader = csv.reader(text)
    try:
        if next(reader, None) != list(COLUMNS):
            raise Unreadable("the header is not the export's columns")
        rows = []
        for cells in reader:
            if len(cells) != len(COLUMNS):
                raise Unreadable(f"row {reader.line_num} has {len(cells)} cells, not {len(COLUMNS)}")
            seq = restore(cells[0])
            if not (seq.isascii() and seq.isdecimal()):
                raise Unreadable(f"row {reader.line_num} has no event number")
            rows.append((int(seq), _hash(restore(cells[-1]))))
        return rows
    except (UnicodeDecodeError, csv.Error) as error:
        raise Unreadable(str(error)) from error
    finally:
        # The caller's stream stays open.
        text.detach()


def _jsonl_rows(stream: BinaryIO) -> list[tuple[int, bytes]]:
    rows = []
    for line in stream:
        if not line.strip():
            continue
        try:
            doc = json.loads(line)
        except (ValueError, RecursionError) as error:
            raise Unreadable(str(error)) from error
        if not isinstance(doc, dict):
            raise Unreadable("a line is not a JSON object")
        seq = doc.get("seq")
        if type(seq) is not int:
            raise Unreadable("a line has no event number")
        rows.append((seq, _hash(doc.get("hash"))))
    return rows


def read_rows(fmt: Literal["csv", "jsonl"], stream: BinaryIO) -> list[tuple[int, bytes]]:
    """The number and 32-byte hash of each event in the file, in file order. Unreadable when the file is not an
    events file of that format."""
    return _csv_rows(stream) if fmt == "csv" else _jsonl_rows(stream)
