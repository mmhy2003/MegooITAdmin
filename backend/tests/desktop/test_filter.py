import base64

import pytest

from app.desktop.filter import (
    CLIPBOARD_MAX,
    MAX_SCREEN,
    WATCHER_TO_GUACD,
    BrowserFilter,
    ClipboardHold,
    GuacdFilter,
    Verdict,
    recorded_from_browser,
)
from app.desktop.guac import Instruction, encode

FORWARD, DROP, HOLD = Verdict.FORWARD, Verdict.DROP, Verdict.HOLD


def ins(opcode: str, *args: str) -> Instruction:
    return Instruction(opcode, args)


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


# Browser to guacd

BROWSER_OPCODES = [
    (ins("mouse", "10", "20", "1"), FORWARD),
    (ins("mouse", "-3", "20", "0"), FORWARD),
    (ins("key", "65307", "1"), FORWARD),
    (ins("size", "1024", "768"), FORWARD),
    (ins("size", "1024", "768", "96"), FORWARD),
    (ins("size", "1", str(MAX_SCREEN)), FORWARD),
    (ins("sync", "1234"), FORWARD),
    (ins("ack", "1", "OK", "0"), FORWARD),
    (ins("nop"), FORWARD),
    (ins("disconnect"), FORWARD),
    (ins("clipboard", "5", "text/plain"), DROP),
    (ins("blob", "5", b64(b"hi")), DROP),
    (ins("end", "5"), DROP),
    (ins("file", "2", "text/plain", "a.txt"), DROP),
    (ins("pipe", "2", "text/plain", "p"), DROP),
    (ins("put", "0", "2", "text/plain", "a.txt"), DROP),
    (ins("get", "0", "/"), DROP),
    (ins("argv", "2", "text/plain", "username"), DROP),
    (ins("audio", "2", "audio/L16;rate=44100,channels=2"), DROP),
    (ins("touch", "0", "1", "1", "1", "1", "0", "1"), DROP),
    (ins("", "1"), DROP),
    (ins("select", "rdp"), DROP),
    (ins("connect", "a", "b"), DROP),
    (ins("xyz"), DROP),
]

BAD_ARGUMENTS = [
    ins("mouse", "1.5", "20", "0"),
    ins("mouse", "a", "20", "0"),
    ins("mouse", "10", "20"),
    ins("mouse", "+1", "20", "0"),
    ins("mouse", " 1", "20", "0"),
    ins("mouse", "1_0", "20", "0"),
    ins("mouse", "١", "20", "0"),
    ins("key", "65307"),
    ins("key", "65307", "1", "0"),
    ins("key", "x", "1"),
    ins("size", "0", "768"),
    ins("size", "1024", "9000"),
    ins("size", "1024", "-768"),
    ins("size", "1024"),
    ins("size", "1024", "768", "96", "1"),
    ins("size", "1024", "768", "0"),
    ins("sync"),
    ins("sync", "abc"),
    ins("ack", "1", "OK"),
    ins("nop", "x"),
    ins("disconnect", "x"),
]


@pytest.mark.parametrize("clipboard", [False, True])
@pytest.mark.parametrize(("instruction", "verdict"), BROWSER_OPCODES)
def test_the_browser_filter_has_a_verdict_for_every_opcode(instruction, verdict, clipboard):
    if clipboard and instruction.opcode == "clipboard":
        verdict = HOLD
    assert BrowserFilter(clipboard=clipboard).check(instruction) == verdict


@pytest.mark.parametrize("instruction", BAD_ARGUMENTS)
def test_the_browser_filter_drops_bad_arguments(instruction):
    assert BrowserFilter(clipboard=True).check(instruction) == DROP


@pytest.mark.parametrize(
    ("steps",),
    [
        ([(ins("clipboard", "5", "text/plain"), HOLD), (ins("blob", "5", b64(b"hi")), HOLD),
          (ins("blob", "5", b64(b"there")), HOLD), (ins("end", "5"), HOLD)],),
        ([(ins("blob", "6", b64(b"hi")), DROP), (ins("end", "6"), DROP)],),
        ([(ins("clipboard", "7", "image/png"), DROP), (ins("blob", "7", "AAAA"), DROP), (ins("end", "7"), DROP)],),
        ([(ins("clipboard", "x", "text/plain"), DROP)],),
        ([(ins("clipboard", "05", "text/plain"), DROP)],),
        ([(ins("clipboard", "5"), DROP)],),
        ([(ins("clipboard", "5", "text/plain"), HOLD), (ins("blob", "5"), DROP), (ins("end", "5", "x"), DROP),
          (ins("end", "5"), HOLD)],),
        # one clipboard stream at a time
        ([(ins("clipboard", "5", "text/plain"), HOLD), (ins("clipboard", "6", "text/plain"), DROP),
          (ins("clipboard", "5", "text/plain"), DROP), (ins("blob", "6", "AAAA"), DROP), (ins("end", "5"), HOLD),
          (ins("clipboard", "6", "text/plain"), HOLD)],),
        # a closed stream is closed
        ([(ins("clipboard", "5", "text/plain"), HOLD), (ins("end", "5"), HOLD), (ins("blob", "5", "AAAA"), DROP),
          (ins("end", "5"), DROP)],),
        # a closed index can be opened again
        ([(ins("clipboard", "5", "text/plain"), HOLD), (ins("end", "5"), HOLD),
          (ins("clipboard", "5", "text/plain"), HOLD), (ins("blob", "5", "AAAA"), HOLD)],),
        ([(ins("clipboard", "5", "text/plain"), HOLD), (ins("file", "6", "text/plain", "a.txt"), DROP),
          (ins("blob", "6", "AAAA"), DROP), (ins("pipe", "7", "text/plain", "p"), DROP),
          (ins("blob", "7", "AAAA"), DROP), (ins("blob", "5", "AAAA"), HOLD)],),
    ],
)
def test_the_browser_filter_holds_only_text_clipboard_streams_it_saw_open(steps):
    browser = BrowserFilter(clipboard=True)
    assert [browser.check(instruction) for instruction, _ in steps] == [verdict for _, verdict in steps]


def test_the_browser_filter_drops_every_clipboard_piece_with_the_clipboard_off():
    browser = BrowserFilter(clipboard=False)
    steps = [ins("clipboard", "5", "text/plain"), ins("blob", "5", b64(b"hi")), ins("end", "5")]
    assert [browser.check(instruction) for instruction in steps] == [DROP, DROP, DROP]


@pytest.mark.parametrize(
    ("instruction", "recorded"),
    [
        (ins("mouse", "10", "20", "1"), True),
        (ins("key", "65", "1"), False),
        (ins("size", "1024", "768"), False),
        (ins("sync", "1"), False),
        (ins("clipboard", "5", "text/plain"), False),
        (ins("blob", "5", "AAAA"), False),
    ],
)
def test_only_the_pointer_is_recorded_from_the_browser(instruction, recorded):
    assert recorded_from_browser(instruction) is recorded


# guacd to the person or a watcher

DRAWING = [
    ins("arc", "0", "10", "10", "5", "0", "6.28", "0"),
    ins("cfill", "14", "0", "0", "0", "0", "255"),
    ins("clip", "0"),
    ins("close", "0"),
    ins("copy", "-1", "0", "0", "10", "10", "14", "0", "0", "0"),
    ins("cstroke", "14", "0", "1", "2", "0", "0", "0", "255"),
    ins("cursor", "0", "0", "-1", "0", "0", "11", "16"),
    ins("curve", "0", "1", "1", "2", "2", "3", "3"),
    ins("dispose", "-1"),
    ins("distort", "1", "1", "0", "0", "1", "0", "0"),
    ins("identity", "0"),
    ins("lfill", "14", "0", "-1"),
    ins("line", "0", "10", "10"),
    ins("lstroke", "14", "0", "1", "2", "-1"),
    ins("move", "1", "0", "0", "0", "0"),
    ins("pop", "0"),
    ins("push", "0"),
    ins("rect", "0", "0", "0", "10", "10"),
    ins("reset", "0"),
    ins("set", "0", "miter-limit", "10"),
    ins("shade", "1", "128"),
    ins("size", "0", "1024", "768"),
    ins("start", "0", "0", "0"),
    ins("transfer", "-1", "0", "0", "10", "10", "12", "0", "0", "0"),
    ins("transform", "0", "1", "0", "0", "1", "0", "0"),
    ins("sync", "1234", "0"),
    ins("nop"),
    ins("mouse", "10", "20", "0", "1234"),
]

ENDINGS = [ins("error", "Aborted.", "519"), ins("disconnect")]


@pytest.mark.parametrize("clipboard", [False, True])
@pytest.mark.parametrize("role", ["person", "watcher"])
@pytest.mark.parametrize("instruction", DRAWING + ENDINGS)
def test_drawing_and_endings_from_guacd_are_forwarded(instruction, role, clipboard):
    assert GuacdFilter(role=role, clipboard=clipboard).check(instruction) == FORWARD


@pytest.mark.parametrize("clipboard", [False, True])
@pytest.mark.parametrize("role", ["person", "watcher"])
def test_image_streams_from_guacd_are_forwarded(role, clipboard):
    guacd = GuacdFilter(role=role, clipboard=clipboard)
    steps = [ins("img", "1", "14", "0", "image/png", "0", "0"), ins("blob", "1", "AAAA"), ins("end", "1")]
    assert [guacd.check(instruction) for instruction in steps] == [FORWARD, FORWARD, FORWARD]


DROPPED_STREAMS = [
    ins("file", "2", "text/plain", "a.txt"),
    ins("pipe", "2", "text/plain", "p"),
    ins("argv", "2", "text/plain", "username"),
    ins("audio", "2", "audio/L16;rate=44100,channels=2"),
    ins("video", "2", "0", "video/webm"),
    ins("body", "0", "2", "text/plain", "/a.txt"),
    ins("nest", "2", "4.sync,1.1;"),
]


@pytest.mark.parametrize("clipboard", [False, True])
@pytest.mark.parametrize("role", ["person", "watcher"])
@pytest.mark.parametrize("opener", DROPPED_STREAMS)
def test_streams_other_than_images_and_their_pieces_are_dropped(opener, role, clipboard):
    guacd = GuacdFilter(role=role, clipboard=clipboard)
    steps = [opener, ins("blob", "2", "AAAA"), ins("end", "2")]
    assert [guacd.check(instruction) for instruction in steps] == [DROP, DROP, DROP]


@pytest.mark.parametrize("clipboard", [False, True])
@pytest.mark.parametrize("role", ["person", "watcher"])
@pytest.mark.parametrize(
    "instruction",
    [ins("filesystem", "0", "MegooITAdmin"), ins("required", "username", "password"), ins("blob", "9", "AAAA"),
     ins("end", "9"), ins("img"), ins("blob"), ins("end")],
)
def test_objects_prompts_and_unknown_streams_from_guacd_are_dropped(instruction, role, clipboard):
    assert GuacdFilter(role=role, clipboard=clipboard).check(instruction) == DROP


@pytest.mark.parametrize(("clipboard", "verdict"), [(False, DROP), (True, HOLD)])
def test_the_person_gets_clipboard_streams_held_only_with_the_clipboard_on(clipboard, verdict):
    guacd = GuacdFilter(role="person", clipboard=clipboard)
    steps = [ins("clipboard", "3", "text/plain"), ins("blob", "3", b64(b"hi")), ins("end", "3")]
    assert [guacd.check(instruction) for instruction in steps] == [verdict, verdict, verdict]


@pytest.mark.parametrize("clipboard", [False, True])
def test_a_watcher_never_gets_a_clipboard_stream(clipboard):
    guacd = GuacdFilter(role="watcher", clipboard=clipboard)
    steps = [ins("clipboard", "3", "text/plain"), ins("blob", "3", b64(b"hi")), ins("end", "3")]
    assert [guacd.check(instruction) for instruction in steps] == [DROP, DROP, DROP]


@pytest.mark.parametrize(
    ("instruction", "verdict"),
    [
        (ins("name", "Desktop"), FORWARD),
        (ins("ack", "5", "OK", "0"), FORWARD),
        (ins("msg", "1", "x"), FORWARD),
        (ins("undefine", "0"), FORWARD),
    ],
)
def test_the_person_gets_the_rest(instruction, verdict):
    assert GuacdFilter(role="person", clipboard=False).check(instruction) == verdict


@pytest.mark.parametrize(
    "instruction",
    [ins("name", "Desktop"), ins("ack", "5", "OK", "0"), ins("msg", "1", "x"), ins("undefine", "0"),
     ins("ready", "$id"), ins("args", "VERSION_1_5_0"), ins("xyz")],
)
def test_a_watcher_gets_nothing_but_drawing(instruction):
    assert GuacdFilter(role="watcher", clipboard=True).check(instruction) == DROP


@pytest.mark.parametrize("role", ["person", "watcher"])
def test_a_stream_index_closed_by_end_can_be_reused_by_another_opener(role):
    guacd = GuacdFilter(role=role, clipboard=True)
    steps = [
        (ins("file", "2", "text/plain", "a.txt"), DROP), (ins("end", "2"), DROP),
        (ins("img", "2", "14", "0", "image/png", "0", "0"), FORWARD), (ins("blob", "2", "AAAA"), FORWARD),
        (ins("end", "2"), FORWARD), (ins("blob", "2", "AAAA"), DROP),
        (ins("pipe", "2", "text/plain", "p"), DROP), (ins("blob", "2", "AAAA"), DROP),
    ]
    assert [guacd.check(instruction) for instruction, _ in steps] == [verdict for _, verdict in steps]


def test_an_opener_of_an_open_index_takes_it_over():
    guacd = GuacdFilter(role="person", clipboard=False)
    assert guacd.check(ins("img", "2", "14", "0", "image/png", "0", "0")) == FORWARD
    assert guacd.check(ins("file", "2", "text/plain", "a.txt")) == DROP
    assert guacd.check(ins("blob", "2", "AAAA")) == DROP


def test_a_watcher_sends_only_flow_control():
    assert WATCHER_TO_GUACD == frozenset({"sync", "ack", "nop"})


# The clipboard hold

def test_a_hold_counts_decoded_bytes_and_keeps_the_raw_instructions_in_order():
    opener = encode("clipboard", "5", "text/plain")
    hold = ClipboardHold(stream="5", mimetype="text/plain", raw=bytearray(opener), size=0)
    first, second, end = ins("blob", "5", b64(b"hello")), ins("blob", "5", b64("é😀".encode())), ins("end", "5")
    assert hold.add(first, encode("blob", *first.args))
    assert hold.add(second, encode("blob", *second.args))
    assert hold.add(end, encode("end", "5"))
    assert hold.size == len(b"hello") + len("é😀".encode())
    assert bytes(hold.raw) == (
        opener + encode("blob", *first.args) + encode("blob", *second.args) + encode("end", "5")
    )


def test_a_hold_refuses_past_the_limit():
    hold = ClipboardHold(stream="5", mimetype="text/plain", raw=bytearray(), size=0)
    assert hold.add(ins("blob", "5", b64(b"a" * CLIPBOARD_MAX)), b"x")
    assert hold.size == CLIPBOARD_MAX
    assert not hold.add(ins("blob", "5", b64(b"b")), b"y")
    assert not hold.add(ins("end", "5"), b"z")
    assert bytes(hold.raw) == b"x"


def test_a_hold_refuses_a_blob_that_is_not_base64():
    hold = ClipboardHold(stream="5", mimetype="text/plain", raw=bytearray(), size=0)
    assert not hold.add(ins("blob", "5", "abc"), b"x")
