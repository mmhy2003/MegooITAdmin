"""The redactor: it replaces every form of an injected value in a text with [REDACTED:NAME] (PRD §10.4).

A form is the value as it is, its hex (either case), its JSON-escaped spellings (Python and JavaScript, ASCII-only, Go),
its base64 (both alphabets, padded or not, at any place inside a longer encoded text) or its URL-encoding in any
flavour. The value without surrounding whitespace is searched for too. A value transformed any other way (reversed,
hashed, shell-quoted, HTML-escaped, base32, encoded twice, base64 broken over lines) is not caught; the approval of
every command that touches a secret covers that.

It works only where the values are, in the executor (§10.6), and it takes the WHOLE text at once. A text redacted piece
by piece leaks a value cut across two pieces, and a text cut before it is redacted can end with half a value that
nothing recognises: redact first, then cut. Build one redactor per command and drop it: Python cannot wipe memory.

No regular expression holds a value, and no message, repr or exception holds a value or anything computed from one."""

import json
import re
from base64 import b64encode, urlsafe_b64encode
from collections.abc import Iterator, Mapping
from dataclasses import dataclass

from app.vault.crypto import VaultError
from app.vault.value import SecretValue

MIN_VALUE_SIZE = 8  # bytes, counted without surrounding ASCII whitespace
_NAME = re.compile(r"[A-Za-z0-9_.-]{1,64}")  # secrets_name_check in app/vault/models.py
_ESCAPE = re.compile(rb"%[0-9A-Fa-f]{2}")
_LETTERS = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
_STANDARD = frozenset(_LETTERS + b"+/")
_URLSAFE = frozenset(_LETTERS + b"-_")
_NONE: frozenset[int] = frozenset()
_PAD = ord("=")
_GO_ESCAPED = "<>&" + chr(0x2028) + chr(0x2029)  # Go's json escapes these in strings as \uXXXX


class ValueTooShort(VaultError):
    """A secret's value is too short to redact. The message names the secret, never the value."""


@dataclass(frozen=True, slots=True, repr=False, eq=False)
class _Form:
    """One fixed text and the secret it names. repr=False: the default repr would print the text."""

    text: bytes
    name: str
    before: frozenset[int] = _NONE  # base64: letters that may stand just before and carry bits of the value
    after: frozenset[int] = _NONE  # base64: likewise just after; up to two "=" may follow that letter
    spaced: bool = False  # a raw form holding a space, also searched in the copy where "+" is a space


class Redactor:
    __slots__ = ("_names", "_forms")

    def __init__(self, secrets: Mapping[str, SecretValue]) -> None:
        if not isinstance(secrets, Mapping):
            raise TypeError("a Redactor takes a mapping of secret name to SecretValue")
        by_key: dict[str, tuple[str, SecretValue]] = {}
        for name, value in secrets.items():
            if not isinstance(name, str):
                raise TypeError("a secret's name is a str")
            if not _NAME.fullmatch(name):
                raise ValueError(f"{name!r} is not a valid secret name")
            if not isinstance(value, SecretValue):
                raise TypeError(f"{name}: a Redactor takes SecretValue objects")
            if name.lower() in by_key:
                raise ValueError(f"{name}: two secrets have this name without regard to case")
            if len(value.reveal().strip()) < MIN_VALUE_SIZE:
                raise ValueTooShort(f"{name}: a value needs at least {MIN_VALUE_SIZE} bytes to be redacted")
            by_key[name.lower()] = (name, value)
        merged: dict[bytes, tuple[str, frozenset[int], frozenset[int], bool]] = {}
        for key in sorted(by_key):  # the same fixed text from two secrets names the one that sorts first
            name, value = by_key[key]
            for text, before, after, spaced in _forms_of(value.reveal()):
                if text in merged:
                    first, was_before, was_after, was_spaced = merged[text]
                    merged[text] = (first, was_before | before, was_after | after, was_spaced or spaced)
                else:
                    merged[text] = (name, before, after, spaced)
        self._names = tuple(sorted(name for name, _ in by_key.values()))
        self._forms = tuple(_Form(text, *rest) for text, rest in merged.items())

    @property
    def names(self) -> tuple[str, ...]:
        return self._names

    def __repr__(self) -> str:
        return f"Redactor({', '.join(self._names)})"

    __str__ = __repr__

    def __reduce_ex__(self, protocol):
        raise TypeError("a Redactor cannot be pickled")

    def __copy__(self):
        raise TypeError("a Redactor cannot be copied")

    def __deepcopy__(self, memo):
        raise TypeError("a Redactor cannot be copied")

    def __getstate__(self):
        raise TypeError("a Redactor has no state to read")

    def redact(self, text: str) -> str:
        return self.redact_counted(text)[0]

    def redact_counted(self, text: str) -> tuple[str, int]:
        """The redacted text and the number of markers written in it."""
        if not isinstance(text, str):
            raise TypeError("redact takes a str; use redact_bytes for bytes")
        data = text.encode("utf-8", "surrogatepass")  # a lone surrogate from a lenient decode survives
        result, markers = self._redact(data, whole_characters=True)
        return (text if result is data else result.decode("utf-8", "surrogatepass")), markers

    def redact_bytes(self, data: bytes) -> bytes:
        if not isinstance(data, bytes):
            raise TypeError("redact_bytes takes bytes")
        return self._redact(data, whole_characters=False)[0]

    def _redact(self, data: bytes, whole_characters: bool) -> tuple[bytes, int]:
        if not self._forms:
            return data, 0
        finds = self._search(data)
        if not finds:
            return data, 0
        if whole_characters:
            finds = [(*_whole_characters(data, start, end), name) for start, end, name in finds]
        return _replace(data, finds)

    def _search(self, data: bytes) -> list[tuple[int, int, str]]:
        finds: list[tuple[int, int, str]] = []
        for form in self._forms:
            _find(data, form, finds, None)
        spaced = [form for form in self._forms if form.spaced]
        if b"%" in data:
            decoded, origin = _url_decoded(data)
            if decoded != data:
                for form in self._forms:
                    _find(decoded, form, finds, origin)
        if spaced and b"+" in data:
            plus, origin = _url_decoded(data.replace(b"+", b" "))  # same length: the map stays true
            for form in spaced:
                _find(plus, form, finds, origin)
        return finds


def _forms_of(value: bytes) -> Iterator[tuple[bytes, frozenset[int], frozenset[int], bool]]:
    for base in {value, value.strip()}:
        yield base, _NONE, _NONE, b" " in base
        yield base.hex().encode(), _NONE, _NONE, False
        yield base.hex().upper().encode(), _NONE, _NONE, False
        for text in _json_forms(base):
            yield text, _NONE, _NONE, False
        yield from _base64_forms(base)


def _json_forms(base: bytes) -> set[bytes]:
    """The content of a JSON string holding the base, as Python and JavaScript write it, with non-ASCII as \\uXXXX,
    and as Go writes it. Only for a base that is valid UTF-8, and only the spellings that differ from the raw form."""
    try:
        text = base.decode("utf-8")
    except UnicodeDecodeError:
        return set()
    plain = json.dumps(text, ensure_ascii=False)[1:-1]
    ascii_only = json.dumps(text)[1:-1]
    go = plain
    for character in _GO_ESCAPED:
        go = go.replace(character, f"\\u{ord(character):04x}")
    return {form.encode("utf-8") for form in (plain, ascii_only, go)} - {base}


def _base64_forms(base: bytes) -> Iterator[tuple[bytes, frozenset[int], frozenset[int], bool]]:
    """For each alphabet and each of the 3 places a value can start inside a group of 3 bytes: the letters the base
    alone decides, and the letters that may stand just before and after them carrying 2 or 4 bits of it."""
    for encode, letters in ((b64encode, _STANDARD), (urlsafe_b64encode, _URLSAFE)):
        for shift in range(3):
            encoded = encode(bytes(shift) + base + bytes(2))
            first = -(-8 * shift // 6)
            end_bits = 8 * (shift + len(base))
            before = letters if 8 * shift % 6 else _NONE
            after = letters if end_bits % 6 else _NONE
            yield encoded[first:end_bits // 6], before, after, False


def _find(data: bytes, form: _Form, finds: list[tuple[int, int, str]], origin: list[int] | None) -> None:
    """Appends every find of the form in data, overlapping ones included, mapped to the original through origin."""
    size = len(form.text)
    start = data.find(form.text)
    while start != -1:
        first, end = start, start + size
        if form.before and first > 0 and data[first - 1] in form.before:
            first -= 1
        if form.after and end < len(data) and data[end] in form.after:
            end += 1
            padding = 0
            while padding < 2 and end < len(data) and data[end] == _PAD:
                end += 1
                padding += 1
        if origin is not None:
            first, end = origin[first], origin[end]
        finds.append((first, end, form.name))
        start = data.find(form.text, start + 1)


def _url_decoded(data: bytes) -> tuple[bytes, list[int]]:
    """The copy with every %XX turned into its byte, and for each byte of the copy the place it starts in the original,
    with the original's length at the end: byte i of the copy covers data[origin[i]:origin[i + 1]]."""
    pieces: list[bytes] = []
    origin: list[int] = []
    position = 0
    for escape in _ESCAPE.finditer(data):
        start = escape.start()
        pieces += (data[position:start], bytes((int(data[start + 1:start + 3], 16),)))
        origin.extend(range(position, start))
        origin.append(start)
        position = start + 3
    pieces.append(data[position:])
    origin.extend(range(position, len(data)))
    origin.append(len(data))
    return b"".join(pieces), origin


def _whole_characters(data: bytes, start: int, end: int) -> tuple[int, int]:
    while start > 0 and data[start] & 0xC0 == 0x80:
        start -= 1
    while end < len(data) and data[end] & 0xC0 == 0x80:
        end += 1
    return start, end


def _replace(data: bytes, finds: list[tuple[int, int, str]]) -> tuple[bytes, int]:
    """Joins finds that overlap or touch into stretches and writes each stretch's markers in its place, and counts the
    markers. A find wholly inside an earlier one gives no marker; each secret is named once per stretch, in the order
    its finds start."""
    finds.sort(key=lambda find: (find[0], -find[1], find[2].lower()))
    pieces: list[bytes] = []
    written = stretch_start = stretch_end = 0
    names: list[str] = []
    count = 0
    for start, end, name in finds:
        if names and start > stretch_end:
            pieces += (data[written:stretch_start], _markers(names))
            written, count, names = stretch_end, count + len(names), []
        if not names:
            stretch_start, stretch_end = start, end
            names.append(name)
        elif end > stretch_end:  # else it lies wholly inside an earlier find of this stretch
            stretch_end = end
            if name not in names:
                names.append(name)
    pieces += (data[written:stretch_start], _markers(names), data[stretch_end:])
    return b"".join(pieces), count + len(names)


def _markers(names: list[str]) -> bytes:
    return "".join(f"[REDACTED:{name}]" for name in names).encode("ascii")
