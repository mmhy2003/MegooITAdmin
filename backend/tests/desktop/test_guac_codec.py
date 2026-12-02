import pytest

from app.desktop.guac import MARKER, MAX_INSTRUCTION, GuacProtocolError, Instruction, Parser, encode


def test_an_instruction_is_encoded_with_length_prefixes():
    assert encode("select", "rdp") == b"6.select,3.rdp;"
    assert encode("size", "1024", "768", "96") == b"4.size,4.1024,3.768,2.96;"


def test_an_instruction_without_arguments_is_its_opcode():
    assert encode("nop") == b"3.nop;"


def test_lengths_count_code_points_not_bytes():
    raw = encode("blob", "0", "é€😀")
    assert raw == "4.blob,1.0,3.é€😀;".encode()


def test_the_marker_is_an_instruction():
    assert Parser().feed(MARKER) == [(Instruction("megoo-end", ()), MARKER)]


def test_one_frame_of_three_instructions_gives_three_with_their_raw_bytes():
    data = encode("sync", "1234") + encode("blob", "1", "é€😀") + encode("nop")
    out = Parser().feed(data)
    assert [instruction for instruction, _ in out] == [
        Instruction("sync", ("1234",)),
        Instruction("blob", ("1", "é€😀")),
        Instruction("nop", ()),
    ]
    assert b"".join(raw for _, raw in out) == data
    assert out[1][1] == encode("blob", "1", "é€😀")


def test_an_instruction_fed_one_byte_at_a_time_comes_out_once_and_whole():
    data = encode("clipboard", "2", "a😀b", "") + encode("nop")
    parser = Parser()
    out = []
    for i in range(len(data)):
        out.extend(parser.feed(data[i:i + 1]))
    assert out == [
        (Instruction("clipboard", ("2", "a😀b", "")), encode("clipboard", "2", "a😀b", "")),
        (Instruction("nop", ()), b"3.nop;"),
    ]


def test_a_partial_instruction_waits_for_the_rest():
    parser = Parser()
    assert parser.feed(b"6.sel") == []
    assert parser.feed(b"ect,3.rd") == []
    assert parser.feed(b"p;4.s") == [(Instruction("select", ("rdp",)), b"6.select,3.rdp;")]
    assert parser.feed(b"ync,1.0;") == [(Instruction("sync", ("0",)), b"4.sync,1.0;")]


def test_instruction_args_is_a_tuple_of_str():
    [(instruction, _)] = Parser().feed(b"4.size,4.1024,3.768;")
    assert isinstance(instruction.args, tuple)
    assert all(type(arg) is str for arg in instruction.args)


def test_an_element_announcing_a_length_over_the_limit_is_refused():
    with pytest.raises(GuacProtocolError):
        Parser().feed(f"{MAX_INSTRUCTION + 1}.".encode())


def test_a_length_with_too_many_digits_is_refused_before_its_dot():
    with pytest.raises(GuacProtocolError):
        Parser().feed(b"9" * 20)


def test_a_pending_instruction_over_the_limit_is_refused():
    parser = Parser(max_length=32)
    parser.feed(b"4.blob,10.0123456789,")
    with pytest.raises(GuacProtocolError):
        parser.feed(b"10.0123456789,")


def test_a_complete_instruction_over_the_limit_is_refused():
    with pytest.raises(GuacProtocolError):
        Parser(max_length=16).feed(encode("blob", "0123456789"))


def test_an_instruction_at_the_limit_passes():
    raw = encode("blob", "0123456789")
    assert Parser(max_length=len(raw)).feed(raw) == [(Instruction("blob", ("0123456789",)), raw)]


@pytest.mark.parametrize("data", [
    b"x.nop;",          # a non-digit length
    b"-1.a;",           # a sign is not a digit
    b"3nop;",           # no '.'
    b".nop;",           # an empty length
    b"3.nop:",          # a separator other than ',' or ';'
    b"3.nop 1.a;",
    b"4.blob,1.\xff;",  # invalid UTF-8
])
def test_malformed_input_is_refused(data):
    with pytest.raises(GuacProtocolError):
        Parser().feed(data)


def test_invalid_utf8_split_across_feeds_is_refused():
    parser = Parser()
    parser.feed(b"4.blob,1.\xf0\x9f")
    with pytest.raises(GuacProtocolError):
        parser.feed(b"A;")
