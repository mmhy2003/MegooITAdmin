import hashlib

from app.executor.output import margin_for, redact_and_cut
from app.vault.redactor import Redactor
from app.vault.value import SecretValue

VALUE = b"s3cr3t-value-XY"


def redactor(value: bytes = VALUE) -> Redactor:
    return Redactor({"DB": SecretValue(value)})


def test_an_output_under_the_cap_is_returned_whole_and_redacted():
    text = b"user=backup password=" + VALUE + b" done\n"

    cut = redact_and_cut(text, len(text), 1000, margin_for(len(VALUE)), redactor())

    assert cut.output == b"user=backup password=[REDACTED:DB] done\n"
    assert VALUE not in cut.output
    assert cut.truncated is False


def test_an_output_over_the_cap_is_cut_and_marked():
    cut = redact_and_cut(b"a" * 100, 500, 50, 0, None)

    assert cut.output == b"a" * 50
    assert cut.truncated is True


def test_no_margin_without_secrets():
    assert margin_for(0) == 0
    assert redact_and_cut(b"x" * 60, 60, 50, 0, None).output == b"x" * 50


def test_margin_covers_the_longest_form():
    assert margin_for(10) == 196


def test_a_value_at_every_offset_around_the_cap_leaves_no_part():
    cap = 64
    margin = margin_for(len(VALUE))
    parts = {VALUE[i:j] for i in range(len(VALUE)) for j in range(i + 4, len(VALUE) + 1)}
    for offset in range(cap + margin + 1):
        text = b"." * offset + VALUE + b"." * 400
        for kept, total in ((text, len(text)), (text[: cap + margin], len(text) + 10_000)):
            cut = redact_and_cut(kept, total, cap, margin, redactor())

            assert len(cut.output) <= cap
            assert cut.truncated is True
            assert not [part for part in parts if part in cut.output], f"offset {offset}, total {total}"


def test_the_sha256_is_of_the_returned_bytes():
    text = b"before " + VALUE + b" after " + b"z" * 100

    cut = redact_and_cut(text, len(text), 30, margin_for(len(VALUE)), redactor())

    assert cut.sha256 == hashlib.sha256(cut.output).hexdigest()
    assert len(cut.output) == 30


def test_a_cut_shows_no_bytes_in_its_repr():
    cut = redact_and_cut(b"visible-output", 14, 50, 0, None)

    assert "visible-output" not in repr(cut)
