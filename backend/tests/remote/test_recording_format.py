import pytest

from app.remote.recording import END, INPUT, OUTPUT, RESIZE, RecEvent, decode, encode, resize_data


@pytest.mark.parametrize(
    "event",
    [
        RecEvent(0, OUTPUT, b"hello\r\n"),
        RecEvent(12, INPUT, b"ls\r"),
        RecEvent(2**32 - 1, RESIZE, resize_data(120, 40)),
        RecEvent(5000, END, b""),
    ],
)
def test_each_kind_round_trips(event):
    assert decode(encode(event)) == [event]


def test_events_decode_in_order():
    events = [RecEvent(0, RESIZE, resize_data(80, 24)), RecEvent(3, INPUT, b"x"), RecEvent(4, OUTPUT, b"x")]
    assert decode(b"".join(encode(e) for e in events)) == events


def test_a_split_utf8_character_keeps_its_bytes():
    encoded = "é".encode()
    buf = encode(RecEvent(1, OUTPUT, encoded[:1])) + encode(RecEvent(2, OUTPUT, encoded[1:]))

    assert b"".join(e.data for e in decode(buf)).decode() == "é"


def test_a_truncated_buffer_does_not_decode():
    whole = encode(RecEvent(1, OUTPUT, b"hello"))
    with pytest.raises(ValueError):
        decode(whole[:-1])
    with pytest.raises(ValueError):
        decode(whole[:5])


def test_an_unknown_kind_does_not_decode():
    with pytest.raises(ValueError):
        decode(b"z" + encode(RecEvent(1, OUTPUT, b"a"))[1:])


def test_resize_data_is_cols_then_rows_big_endian():
    assert resize_data(80, 24) == b"\x00P\x00\x18"
