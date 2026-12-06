import base64
import copy
import json
import pickle
from urllib.parse import quote, quote_plus

import pytest

from app.vault.crypto import VaultError
from app.vault.redactor import MIN_VALUE_SIZE, Redactor, ValueTooShort
from app.vault.value import SecretValue

VALUE = b"hunter2-canary"
JSON_VALUE = 'pa"ss\\w\nörd<&>'
URL_VALUE = b"p@ss/w0rd?&=+ x"


def secrets(**values: bytes) -> Redactor:
    return Redactor({name: SecretValue(value) for name, value in values.items()})


def MARKER(name: str) -> bytes:
    return f"[REDACTED:{name}]".encode()


B64_VALUES = [b"canary-8", b"canary-09", b"canary-010", bytes([0xFB, 0xFF, 0xBF]) + b"-canary"]


def expected_base64(prefix: bytes, value: bytes, suffix: bytes, encode, padded: bool) -> bytes:
    """Letters wholly decided by the prefix stay, letters wholly decided by the suffix (and their padding) stay,
    everything between, boundary letters included, is the marker."""
    encoded = encode(prefix + value + suffix)
    if not padded:
        encoded = encoded.rstrip(b"=")
    letters = len(encoded.rstrip(b"="))
    head = len(prefix) * 8 // 6
    tail = -(-(len(prefix) + len(value)) * 8 // 6)
    return encoded[:head] + MARKER("X") + (encoded[tail:] if tail < letters else b"")


def test_a_raw_value_is_replaced():
    redactor = secrets(CANARY=VALUE)
    cases = [
        ("hunter2-canary", "[REDACTED:CANARY]"),
        ("hunter2-canary is here", "[REDACTED:CANARY] is here"),
        ("password: hunter2-canary", "password: [REDACTED:CANARY]"),
        ("a=hunter2-canary;b=1", "a=[REDACTED:CANARY];b=1"),
        ("a hunter2-canary b hunter2-canary", "a [REDACTED:CANARY] b [REDACTED:CANARY]"),
    ]
    for text, expected in cases:
        assert redactor.redact(text) == expected
        assert redactor.redact_bytes(text.encode()) == expected.encode()


def test_a_text_without_a_value_comes_back_unchanged():
    redactor = secrets(CANARY=VALUE)
    text = "nothing to see: hunter2 canary"
    data = text.encode()
    assert redactor.redact(text) is text
    assert redactor.redact_bytes(data) is data


def test_a_redactor_without_secrets_changes_nothing():
    redactor = Redactor({})
    text = "hunter2-canary"
    data = text.encode()
    assert redactor.names == ()
    assert redactor.redact(text) is text
    assert redactor.redact_bytes(data) is data


def test_values_that_overlap_give_one_stretch_with_two_markers():
    redactor = secrets(A=b"abcdefgh", B=b"efghijkl")
    assert redactor.redact("x abcdefghijkl y") == "x [REDACTED:A][REDACTED:B] y"
    assert redactor.redact_bytes(b"x abcdefghijkl y") == b"x " + MARKER("A") + MARKER("B") + b" y"


def test_values_that_touch_are_joined():
    redactor = secrets(A=b"abcdefgh", B=b"efghijkl")
    assert redactor.redact("abcdefghefghijkl") == "[REDACTED:A][REDACTED:B]"
    assert redactor.redact_bytes(b"abcdefghefghijkl") == MARKER("A") + MARKER("B")


def test_a_value_inside_another_gives_the_longer_ones_marker():
    redactor = secrets(SHORT=b"abcdefgh", LONG=b"abcdefghXYZ")
    assert redactor.redact("abcdefghXYZ") == "[REDACTED:LONG]"
    assert redactor.redact("abcdefgh!") == "[REDACTED:SHORT]!"
    assert redactor.redact_bytes(b"abcdefghXYZ") == MARKER("LONG")


def test_a_value_that_overlaps_itself_gives_one_marker():
    redactor = secrets(Z=b"zzzzzzzz")
    assert redactor.redact("z" * 12) == "[REDACTED:Z]"
    assert redactor.redact("zzzzzzzz-zzzzzzzz") == "[REDACTED:Z]-[REDACTED:Z]"
    assert redactor.redact_bytes(b"z" * 12) == MARKER("Z")


def test_two_secrets_with_the_same_value_give_one_marker():
    assert Redactor({"b_token": SecretValue(VALUE), "A_TOKEN": SecretValue(VALUE)}).redact(
        "t=hunter2-canary") == "t=[REDACTED:A_TOKEN]"
    assert Redactor({"a_token": SecretValue(VALUE), "B_TOKEN": SecretValue(VALUE)}).redact(
        "t=hunter2-canary") == "t=[REDACTED:a_token]"


def test_a_value_under_eight_bytes_is_refused():
    assert MIN_VALUE_SIZE == 8
    assert issubclass(ValueTooShort, VaultError)
    secrets(DB_PIN=b"12345678")
    for value in (b"1234567", b"  abcde\n"):
        with pytest.raises(ValueTooShort) as raised:
            secrets(DB_PIN=value)
        message = str(raised.value)
        assert message == "DB_PIN: a value needs at least 8 bytes to be redacted"
        assert value.strip().decode() not in message


def test_a_value_with_a_trailing_line_break_is_found_without_it():
    redactor = secrets(X=b"hunter2-canary\n")
    assert redactor.redact("user=hunter2-canary;") == "user=[REDACTED:X];"
    assert redactor.redact("user=hunter2-canary\n") == "user=[REDACTED:X]"


def test_names_are_checked():
    value = SecretValue(VALUE)
    for bad in ("", "bad name", "x" * 65, "é"):
        with pytest.raises(ValueError):
            Redactor({bad: value})
    with pytest.raises(ValueError):
        Redactor({"Token": value, "TOKEN": SecretValue(b"other-canary")})
    with pytest.raises(TypeError):
        Redactor({1: value})  # type: ignore[dict-item]
    with pytest.raises(TypeError):
        Redactor({"TOKEN": VALUE})  # type: ignore[dict-item]
    with pytest.raises(TypeError):
        Redactor([("TOKEN", value)])  # type: ignore[arg-type]
    redactor = secrets(b=b"bbbbbbbb", A=b"aaaaaaaa", C=b"cccccccc")
    assert redactor.names == ("A", "C", "b")
    Redactor({"a.b-c_9" + "x" * 57: value})


def test_only_str_and_bytes_are_accepted():
    redactor = secrets(CANARY=VALUE)
    with pytest.raises(TypeError):
        redactor.redact(b"x")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        redactor.redact_bytes("x")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        redactor.redact_bytes(bytearray(b"x"))  # type: ignore[arg-type]


def test_nothing_leaks_from_the_redactor():
    redactor = secrets(B_TOKEN=VALUE, A_TOKEN=b"another-canary")
    assert repr(redactor) == "Redactor(A_TOKEN, B_TOKEN)"
    assert str(redactor) == "Redactor(A_TOKEN, B_TOKEN)"
    for protocol in range(pickle.HIGHEST_PROTOCOL + 1):
        with pytest.raises(TypeError):
            pickle.dumps(redactor, protocol=protocol)
    with pytest.raises(TypeError):
        copy.copy(redactor)
    with pytest.raises(TypeError):
        copy.deepcopy(redactor)
    with pytest.raises(TypeError):
        redactor.__getstate__()


def test_text_handling():
    redactor = secrets(CANARY=VALUE)
    assert redactor.redact("пароль: hunter2-canary 🔑") == "пароль: [REDACTED:CANARY] 🔑"
    assert secrets(CANARY="pässwört-canary".encode()).redact("é pässwört-canary ü") == "é [REDACTED:CANARY] ü"
    assert redactor.redact("\udc80 hunter2-canary \ud800") == "\udc80 [REDACTED:CANARY] \ud800"
    binary = b"\x00\xff\xfe-binary-\x01"
    assert secrets(BIN=binary).redact_bytes(b"\xff" + binary + b"\x00") == b"\xff" + MARKER("BIN") + b"\x00"


def test_a_stretch_in_a_str_ends_on_whole_characters():
    assert secrets(X=b"\xa4ssw\xc3\xb6rt-canary").redact("pässwört-canary!") == "p[REDACTED:X]!"
    assert secrets(X=b"canary-p\xc3").redact("canary-pä.") == "[REDACTED:X]."


def test_redacting_twice_changes_nothing():
    redactor = secrets(A=b"abcdefgh", B=b"efghijkl", CANARY=VALUE)
    once = redactor.redact("x abcdefghijkl y hunter2-canary")
    assert redactor.redact(once) == once
    once_bytes = redactor.redact_bytes(b"abcdefghefghijkl")
    assert redactor.redact_bytes(once_bytes) == once_bytes


def test_hex_is_replaced():
    redactor = secrets(CANARY=VALUE)
    for spelling in (VALUE.hex(), VALUE.hex().upper()):
        assert redactor.redact(f"sum={spelling};") == "sum=[REDACTED:CANARY];"
        assert redactor.redact_bytes(f"sum={spelling};".encode()) == b"sum=" + MARKER("CANARY") + b";"


def test_json_spellings_are_replaced():
    redactor = secrets(DB=JSON_VALUE.encode())
    spellings = [
        json.dumps(JSON_VALUE)[1:-1],
        json.dumps(JSON_VALUE, ensure_ascii=False)[1:-1],
        r'pa\"ss\\w\nörd' + "".join(f"\\u{ord(character):04x}" for character in "<&>"),  # Go
    ]
    for spelling in spellings:
        assert redactor.redact(f"x={spelling};") == "x=[REDACTED:DB];"


def test_a_value_inside_a_whole_json_document():
    redactor = secrets(DB=JSON_VALUE.encode())
    for ensure_ascii in (True, False):
        document = json.dumps({"Env": [f"DB_PASSWORD={JSON_VALUE}"], "Name": "db"}, ensure_ascii=ensure_ascii)
        result = redactor.redact(document)
        assert json.loads(result)["Env"][0] == "DB_PASSWORD=[REDACTED:DB]"


def test_a_binary_value_has_no_json_form_and_still_works():
    binary = b"\xff\xfe\x00binary!"
    redactor = secrets(BIN=binary)
    assert redactor.redact_bytes(b"a " + binary + b" b") == b"a " + MARKER("BIN") + b" b"
    assert redactor.redact(f"a {binary.hex()} b") == "a [REDACTED:BIN] b"


def test_the_fourth_base64_value_uses_each_alphabets_own_letters():
    value = B64_VALUES[3]
    assert {ord("+"), ord("/")} & set(base64.b64encode(value))
    assert {ord("-"), ord("_")} & set(base64.urlsafe_b64encode(value))


@pytest.mark.parametrize("padded", [True, False])
@pytest.mark.parametrize("encode", [base64.b64encode, base64.urlsafe_b64encode])
@pytest.mark.parametrize("suffix_size", range(6))
@pytest.mark.parametrize("prefix_size", range(6))
@pytest.mark.parametrize("value", B64_VALUES)
def test_base64_inside_a_longer_encoded_text(value, prefix_size, suffix_size, encode, padded):
    prefix, suffix = b"PREFIX"[:prefix_size], b"suffix"[:suffix_size]
    text = encode(prefix + value + suffix)
    if not padded:
        text = text.rstrip(b"=")
    assert secrets(X=value).redact_bytes(text) == expected_base64(prefix, value, suffix, encode, padded)


def test_basic_authorization_header():
    header = b"Authorization: Basic "
    credentials = base64.b64encode(b"admin:" + VALUE)
    head = credentials[:len(b"admin:") * 8 // 6]
    assert secrets(CANARY=VALUE).redact_bytes(header + credentials) == header + head + MARKER("CANARY")


def every_byte_escaped(value: bytes) -> str:
    return "".join(f"%{byte:02X}" for byte in value)


URL_FORMS = [
    quote(URL_VALUE),
    quote(URL_VALUE, safe=""),
    quote_plus(URL_VALUE),
    every_byte_escaped(URL_VALUE),
    every_byte_escaped(URL_VALUE).lower(),
    "".join(f"%{byte:02X}" if index % 2 else chr(byte) for index, byte in enumerate(URL_VALUE)),
    "".join("+" if byte == 0x20 else f"%{byte:02X}" for byte in URL_VALUE),
]


@pytest.mark.parametrize("form", URL_FORMS)
def test_url_encoded_forms_are_replaced(form):
    text = b"token=" + form.encode() + b"&x=1"
    assert secrets(WEB=URL_VALUE).redact_bytes(text) == b"token=" + MARKER("WEB") + b"&x=1"


def test_plus_for_a_space_without_any_escape():
    redactor = secrets(HORSE=b"correct horse battery")
    assert redactor.redact_bytes(b"pass=correct+horse+battery;") == b"pass=" + MARKER("HORSE") + b";"


def test_base64_written_with_escapes():
    value = b"canary-\xfb\xff\xbf\xfe"
    encoded = base64.b64encode(value)
    assert {ord("+"), ord("/")} & set(encoded) and encoded.endswith(b"=")
    escaped = quote(encoded, safe="").encode()
    assert b"%3D" in escaped and (b"%2B" in escaped or b"%2F" in escaped)
    assert secrets(X=value).redact_bytes(b"auth=" + escaped + b"&") == b"auth=" + MARKER("X") + b"&"


def test_a_percent_that_is_no_escape_is_left_alone():
    assert secrets(CANARY=VALUE).redact("100% done hunter2-canary") == "100% done [REDACTED:CANARY]"


def test_a_neighbouring_escape_is_kept():
    redactor = secrets(CANARY=VALUE)
    assert redactor.redact_bytes(b"%41" + quote(VALUE, safe="").encode()) == b"%41" + MARKER("CANARY")
    assert redactor.redact_bytes(b"%41" + every_byte_escaped(VALUE).encode()) == b"%41" + MARKER("CANARY")


def test_a_url_encoded_value_in_a_str_with_non_ascii_around_it():
    text = f"пароль={quote(URL_VALUE, safe='')} 🔑 ü"
    assert secrets(WEB=URL_VALUE).redact(text) == "пароль=[REDACTED:WEB] 🔑 ü"
