import csv
import hashlib
import io
import json

import pytest
from audit_helpers import put_event

from app.audit import Actor, AuditEvent, Person, Target
from app.audit.chain import canonical, time_text
from app.audit.events import RiskClass, Source
from app.audit.export_format import (
    COLUMNS,
    FORMULA_STARTS,
    Unreadable,
    csv_header,
    csv_row,
    json_line,
    neutralise,
    read_rows,
    restore,
)
from app.audit.models import CHAINED_COLUMNS


async def full_event(**fields) -> AuditEvent:
    """An event with every column set."""
    fields.setdefault("reason", "nightly patching")
    return await put_event(
        actor=Actor(type="agent", id="s-1", name="ops", details={"model": "gpt", "profile": "ops"}),
        on_behalf_of=Person(id="7", name="Alice"),
        target=Target(type="server", id="db-01", name="db-01"),
        context={"session_id": "s-1", "approval_id": "a-1"},
        source=Source(ip="10.0.0.5", user_agent="curl/8", auth_method="password", mfa=True),
        change={"before": {"port": 22}, "after": {"port": 2222}},
        result_detail={"exit_code": 0, "out": "ünïcode"},
        risk_class=RiskClass.CHANGE,
        **fields,
    )


def as_dict(row: list[str]) -> dict[str, str]:
    return dict(zip(COLUMNS, row, strict=True))


def test_the_csv_columns_are_seq_time_the_chained_columns_and_the_hashes():
    assert COLUMNS[0:2] == ("seq", "time")
    assert COLUMNS[2:-2] == CHAINED_COLUMNS
    assert COLUMNS[-2:] == ("prev_hash", "hash")
    assert csv_header() == list(COLUMNS)


@pytest.mark.usefixtures("empty_audit_log")
async def test_a_csv_row_writes_every_column():
    event = await full_event()

    cells = as_dict(csv_row(event))

    assert cells["seq"] == str(event.seq)
    assert cells["time"] == time_text(event.time)
    assert cells["actor_type"] == "agent"
    assert cells["actor_details"] == '{"model":"gpt","profile":"ops"}'
    assert cells["on_behalf_of_name"] == "Alice"
    assert cells["context"] == '{"approval_id":"a-1","session_id":"s-1"}'
    assert cells["source_ip"] == "10.0.0.5"
    assert cells["mfa"] == "true"
    assert cells["reason"] == "nightly patching"
    assert cells["change"] == '{"after":{"port":2222},"before":{"port":22}}'
    assert cells["result_detail"] == '{"exit_code":0,"out":"ünïcode"}'
    assert cells["risk_class"] == "change"
    assert cells["prev_hash"] == event.prev_hash.hex()
    assert cells["hash"] == event.hash.hex()


@pytest.mark.usefixtures("empty_audit_log")
async def test_a_missing_value_is_an_empty_cell():
    event = await put_event()

    cells = as_dict(csv_row(event))

    for name in ("on_behalf_of_id", "target_type", "source_ip", "mfa", "reason", "change", "risk_class"):
        assert cells[name] == "", name


@pytest.mark.parametrize("start", FORMULA_STARTS)
def test_each_formula_start_is_neutralised_and_restored(start):
    assert neutralise(start + "1+1") == "'" + start + "1+1"
    for text in (start, start + "1+1", "plain text", ""):
        assert restore(neutralise(text)) == text
    assert neutralise("plain text") == "plain text"
    assert neutralise("") == ""


@pytest.mark.usefixtures("empty_audit_log")
async def test_a_formula_reason_is_neutralised_in_its_csv_cell():
    event = await put_event(reason="=1+1")

    assert as_dict(csv_row(event))["reason"] == "'=1+1"


@pytest.mark.usefixtures("empty_audit_log")
async def test_a_json_line_rehashes_to_its_hash():
    event = await full_event(reason="=cmd")

    line = json_line(event)

    assert line.endswith(b"\n")
    doc = json.loads(line)
    assert doc["reason"] == "=cmd"
    stated = doc.pop("hash")
    assert hashlib.sha256(canonical(doc)).hexdigest() == stated == event.hash.hex()


async def two_events() -> list[AuditEvent]:
    return [await full_event(reason="-rf"), await put_event()]


@pytest.mark.usefixtures("empty_audit_log")
async def test_read_rows_reads_back_seq_and_hash_from_csv():
    events = await two_events()
    text = io.StringIO(newline="")
    writer = csv.writer(text, lineterminator="\n")
    writer.writerow(csv_header())
    writer.writerows(csv_row(e) for e in events)

    rows = read_rows("csv", io.BytesIO(text.getvalue().encode()))

    assert rows == [(e.seq, e.hash) for e in events]


@pytest.mark.usefixtures("empty_audit_log")
async def test_read_rows_reads_back_seq_and_hash_from_json_lines():
    events = await two_events()

    rows = read_rows("jsonl", io.BytesIO(b"".join(json_line(e) for e in events)))

    assert rows == [(e.seq, e.hash) for e in events]


@pytest.mark.usefixtures("empty_audit_log")
async def test_read_rows_reads_back_a_csv_cell_larger_than_the_csv_modules_default_limit():
    event = await put_event(result_detail={"out": "x" * (131072 + 1)})
    text = io.StringIO(newline="")
    writer = csv.writer(text, lineterminator="\n")
    writer.writerow(csv_header())
    writer.writerow(csv_row(event))

    assert read_rows("csv", io.BytesIO(text.getvalue().encode())) == [(event.seq, event.hash)]


def a_csv(*rows: list[str]) -> io.BytesIO:
    text = io.StringIO(newline="")
    csv.writer(text, lineterminator="\n").writerows(rows)
    return io.BytesIO(text.getvalue().encode())


def a_row(seq: str = "1", hash: str = "ab" * 32) -> list[str]:
    return [seq, *[""] * (len(COLUMNS) - 2), hash]


@pytest.mark.parametrize(
    ("fmt", "stream"),
    [
        pytest.param("csv", a_csv(["seq", "time"], a_row()), id="wrong header"),
        pytest.param("csv", a_csv(list(COLUMNS), ["1", "x"]), id="short row"),
        pytest.param("csv", a_csv(list(COLUMNS), a_row(hash="zz" * 32)), id="bad hex"),
        pytest.param("csv", a_csv(list(COLUMNS), a_row(hash="ab" * 31)), id="31-byte hash"),
        pytest.param("csv", a_csv(list(COLUMNS), a_row(seq="one")), id="seq not a number"),
        pytest.param("csv", io.BytesIO(b"\xff\xfe"), id="not utf-8"),
        pytest.param("jsonl", io.BytesIO(b'[1, "ab"]\n'), id="line not an object"),
        pytest.param("jsonl", io.BytesIO(b"{not json\n"), id="line not json"),
        pytest.param("jsonl", io.BytesIO(b"[" * 100000 + b"\n"), id="line nested too deep"),
        pytest.param("jsonl", io.BytesIO(b'{"hash": "' + b"ab" * 32 + b'"}\n'), id="no seq"),
        pytest.param("jsonl", io.BytesIO(b'{"seq": true, "hash": "' + b"ab" * 32 + b'"}\n'), id="seq a bool"),
        pytest.param("jsonl", io.BytesIO(b'{"seq": 1, "hash": "' + b"AB" * 32 + b'"}\n'), id="hash not lower hex"),
        pytest.param("jsonl", io.BytesIO(b'{"seq": 1, "hash": "' + b"ab" * 31 + b'"}\n'), id="31-byte hash line"),
    ],
)
def test_read_rows_refuses_what_it_cannot_read(fmt, stream):
    with pytest.raises(Unreadable):
        read_rows(fmt, stream)
