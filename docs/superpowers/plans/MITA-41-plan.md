# MITA-41 plan: the output redactor, and one gap closed in `SecretValue`

## Goal

Add `backend/app/vault/redactor.py`. It replaces every form of an injected value in a whole text with `[REDACTED:NAME]`. The forms are raw, hex, JSON-escaped, base64 and URL-encoded in any flavour. Also make `SecretValue.__getstate__` raise.

## Architecture

`Redactor(secrets)` is pure: no database, network or settings. It is built from a mapping of name to `SecretValue`. It checks each name and the 8-byte limit, then computes each value's **fixed texts** (raw, hex, JSON, base64 for 3 alignments × 2 alphabets) for the value and for the value without surrounding whitespace. `redact`/`redact_bytes` work in steps:

1. Search the original with `bytes.find`.
2. Search a URL-decoded copy (and a copy where `+` is a space) and map each find back through a position list.
3. Widen base64 finds by their boundary letters and `=` padding.
4. In a `str`, grow finds to whole UTF-8 characters.
5. Join finds that overlap or touch into stretches and write each stretch's markers.

## Conventions used by every step

- Commands run from `backend/`. Focused test command (plain sync tests, no database, but the repo runs pytest through the `test` service set):
  `megoocolab-runner services run test -- uv run pytest tests/vault/test_vault_redactor.py tests/vault/test_vault_value.py`
- The backend has no linter and no type checker (`backend/pyproject.toml`). Keep lines at most 120 columns. Use conventional commits, one commit per step, ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Never commit `.megoocolab/`.
- Tests first: write the step's tests, run the command, and see them fail as stated. Then implement and run again until it passes.
- No test or message may print a value. Assertions compare whole results, so a boundary letter left behind fails.

## File map

| File | Change | Responsibility |
|---|---|---|
| `backend/app/vault/value.py` | modify | `SecretValue.__getstate__` raises `TypeError`. |
| `backend/tests/vault/test_vault_value.py` | modify | One test for `__getstate__`. |
| `backend/app/vault/redactor.py` | create | `MIN_VALUE_SIZE`, `ValueTooShort`, `Redactor`, private helpers (Appendix A). |
| `backend/tests/vault/test_vault_redactor.py` | create | All redactor tests, including the slow reference implementation (Appendix B). |

Nothing else changes: no route, migration, setting, `AGENTS.md` or `megoocolab.toml`.

## Steps

### 1. SecretValue refuses to give its state

**Files:** `backend/app/vault/value.py`, `backend/tests/vault/test_vault_value.py`.

**Test first.** Add `test_reading_the_state_is_refused` to `test_vault_value.py`:
```python
def test_reading_the_state_is_refused():
    value = SecretValue(VALUE)
    with pytest.raises(TypeError):
        value.__getstate__()
```
Run the focused command (only `tests/vault/test_vault_value.py` exists so far, so pass only that path). It fails with `Failed: DID NOT RAISE <class 'TypeError'>`, because Python 3.12's default `__getstate__` returns the slots, bytes included.

**Implement.** In `SecretValue`, after `__deepcopy__`:
```python
    def __getstate__(self):
        raise TypeError("a SecretValue has no state to read")
```
Run again: all 9 tests pass. Pickle, copy and deepcopy still raise from their own methods.

**Commit:** `fix(vault): a SecretValue refuses to give its state to a library that reads it`

### 2. The redactor finds a value as it is, joins overlapping finds and writes markers

**Files:** create `backend/app/vault/redactor.py` and `backend/tests/vault/test_vault_redactor.py`.

Build the whole module skeleton from Appendix A:
- module docstring
- constants
- `ValueTooShort`
- `_Form` with all fields: `before`, `after` and `spaced` are filled but not used yet
- `Redactor` with `__init__`, `names`, `__repr__`, `__str__`, the four refusal methods, `redact`, `redact_bytes` and `_redact`
- `_whole_characters`, `_replace`, `_markers`

In this step, `_forms_of` yields **only** the raw form of each base. `Redactor._search` only runs `_find(data, form, finds, None)` over the original. In this step `_find` does not widen.

**Tests first** (`test_vault_redactor.py`; helpers `secrets(**values)` and `MARKER` from Appendix B). Use the value `b"hunter2-canary"` named `CANARY`.

Raw form:
- `test_a_raw_value_is_replaced`: alone, at the start, at the end, in the middle, twice (`"a hunter2-canary b hunter2-canary"` gives `"a [REDACTED:CANARY] b [REDACTED:CANARY]"`). Check both `redact` (str) and `redact_bytes` (bytes).
- `test_a_text_without_a_value_comes_back_unchanged`: the result `is` the same object, for str and bytes.
- `test_a_redactor_without_secrets_changes_nothing`: `Redactor({})`.

Partial overlap:
- `test_values_that_overlap_give_one_stretch_with_two_markers`: `A=abcdefgh`, `B=efghijkl`. `"x abcdefghijkl y"` gives `"x [REDACTED:A][REDACTED:B] y"`.
- `test_values_that_touch_are_joined`: `"abcdefghefghijkl"` gives `"[REDACTED:A][REDACTED:B]"`.
- `test_a_value_inside_another_gives_the_longer_ones_marker`: `SHORT=abcdefgh`, `LONG=abcdefghXYZ`. `"abcdefghXYZ"` gives `"[REDACTED:LONG]"`, and `"abcdefgh!"` gives `"[REDACTED:SHORT]!"`.
- `test_a_value_that_overlaps_itself_gives_one_marker`: `Z=b"zzzzzzzz"`. `"z"*12` gives one marker; `"zzzzzzzz-zzzzzzzz"` gives two markers around `-`.
- `test_two_secrets_with_the_same_value_give_one_marker`: `{"b_token": v, "A_TOKEN": v}` gives `[REDACTED:A_TOKEN]`, and `{"a_token": v, "B_TOKEN": v}` gives `[REDACTED:a_token]`.

The limit:
- `test_a_value_under_eight_bytes_is_refused`: 7 bytes raises `ValueTooShort`, 8 bytes builds. `b"  abcde\n"` (8 bytes, 3 of them surrounding whitespace) is refused. The message equals `"DB_PIN: a value needs at least 8 bytes to be redacted"` and holds no byte sequence of the value. `issubclass(ValueTooShort, VaultError)`.
- `test_a_value_with_a_trailing_line_break_is_found_without_it`: the value `b"hunter2-canary\n"`. `"user=hunter2-canary;"` gives `"user=[REDACTED:X];"`.

Names and types:
- `test_names_are_checked`: `ValueError` for `""`, `"bad name"`, `"x"*65`, `"é"`, and for `{"Token": v, "TOKEN": v}`. `TypeError` for a non-str name, a bytes value instead of a `SecretValue`, and a non-mapping. `Redactor` built with names `b`, `A`, `C` has `names == ("A", "C", "b")`.
- `test_only_str_and_bytes_are_accepted`: `redact(b"x")`, `redact_bytes("x")` and `redact_bytes(bytearray(b"x"))` raise `TypeError`.
- `test_nothing_leaks_from_the_redactor`: `repr` and `str` both equal `"Redactor(A_TOKEN, B_TOKEN)"`. Pickle (every protocol), `copy.copy`, `copy.deepcopy` and `__getstate__()` raise `TypeError`.

Text handling:
- `test_text_handling`:
  - Cyrillic and emoji around the value survive.
  - The non-ASCII value `"pässwört-canary".encode()` is found in a str.
  - Lone surrogates `"\udc80 hunter2-canary \ud800"` give `"\udc80 [REDACTED:CANARY] \ud800"`.
  - The binary value `b"\x00\xff\xfe-binary-\x01"` is found by `redact_bytes`.
- `test_a_stretch_in_a_str_ends_on_whole_characters`: the value `b"\xa4ssw\xc3\xb6rt-canary"` in `"pässwört-canary!"` gives `"p[REDACTED:X]!"`. The value `b"canary-p\xc3"` in `"canary-pä."` gives `"[REDACTED:X]."`.
- `test_redacting_twice_changes_nothing`.

**Run:** fails with `ModuleNotFoundError: No module named 'app.vault.redactor'`. Implement, then run again: all pass.

**Commit:** `feat(vault): the redactor replaces a value as it is with a marker naming its secret`

### 3. Hex and JSON-escaped forms

**Files:** `backend/app/vault/redactor.py`, `backend/tests/vault/test_vault_redactor.py`.

**Tests first:**
- `test_hex_is_replaced`: `VALUE.hex()` and `VALUE.hex().upper()` inside `"sum=…;"` both give `"sum=[REDACTED:CANARY];"`.
- `test_json_spellings_are_replaced`: use `JSON_VALUE = 'pa"ss\\w\nörd<&>'` as the secret `DB` (UTF-8 bytes). Check each spelling inside `"x=…;"`:
  - `json.dumps(JSON_VALUE)[1:-1]`
  - `json.dumps(JSON_VALUE, ensure_ascii=False)[1:-1]`
  - Go's `r'pa\"ss\\w\nörd<&>'`
- `test_a_value_inside_a_whole_json_document`: for `ensure_ascii` True and False, redact `json.dumps({"Env": [f"DB_PASSWORD={JSON_VALUE}"], "Name": "db"}, ensure_ascii=…)`. Then `json.loads(result)["Env"][0] == "DB_PASSWORD=[REDACTED:DB]"`.
- `test_a_binary_value_has_no_json_form_and_still_works`: `b"\xff\xfe\x00binary!"` builds, and its raw and hex forms are found.

**Run:** the new tests fail because the text comes back unchanged. **Implement** `_json_forms` and the hex and JSON lines of `_forms_of` (Appendix A). Run again: all pass.

**Commit:** `feat(vault): the redactor also replaces a value's hex and JSON-escaped forms`

### 4. Base64 forms, at any place inside a longer encoded text

**Files:** `backend/app/vault/redactor.py`, `backend/tests/vault/test_vault_redactor.py`.

**Tests first:**
- `test_base64_inside_a_longer_encoded_text`: parametrize over these choices.
  - `value`: one of `B64_VALUES`, which covers lengths 8, 9 and 10 and a value whose letters include `+/` or `-_`.
  - `prefix_size` and `suffix_size`: each in `range(6)`.
  - `encode`: `base64.b64encode` or `base64.urlsafe_b64encode`.
  - `padded`: True or False.

  The prefix is `b"PREFIX"[:prefix_size]` and the suffix is `b"suffix"[:suffix_size]`. The test calls `redact_bytes` and asserts the result equals `expected_base64(...)` exactly (Appendix B). That is 4 × 6 × 6 × 2 × 2 = 576 cases.
- `test_basic_authorization_header`: `b"Authorization: Basic " + b64encode(b"admin:" + VALUE)` gives `b"Authorization: Basic YWRtaW46" + MARKER("CANARY")`. Compute the head with the same `expected_base64` helper rather than hard-coding letters.

**Run:** fails because the text is unchanged. **Implement** `_base64_forms`, add it to `_forms_of`, and add the widening block to `_find` (before letter, after letter, then up to two `=`). Run again: all pass.

**Commit:** `feat(vault): the redactor replaces a value's base64 at any place inside an encoded text`

### 5. URL-encoded forms through a URL-decoded copy

**Files:** `backend/app/vault/redactor.py`, `backend/tests/vault/test_vault_redactor.py`.

**Tests first** (`URL_VALUE = b"p@ss/w0rd?&=+ x"`, name `WEB`, text `b"token=" + form + b"&x=1"`, expected `b"token=[REDACTED:WEB]&x=1"`). Each of these forms is caught:
- `quote(URL_VALUE)`, `quote(URL_VALUE, safe="")` and `quote_plus(URL_VALUE)`
- every byte as `%XX`
- every byte as lower-case `%xx`
- every other byte escaped (a mix)
- `+` for the space with the other bytes escaped

The tests:
- `test_url_encoded_forms_are_replaced`
- `test_plus_for_a_space_without_any_escape`: `b"correct horse battery"` written as `b"correct+horse+battery"` (no `%` in the text).
- `test_base64_written_with_escapes`: `quote(b64encode(v), safe="")` holds `%2B`/`%2F` and `%3D` and is fully replaced. Pick `v` so its encoding holds `+` or `/` and padding, and assert that it does.
- `test_a_percent_that_is_no_escape_is_left_alone`: `"100% done hunter2-canary"` gives `"100% done [REDACTED:CANARY]"`.
- `test_a_neighbouring_escape_is_kept`: `b"%41" + quote(v, safe="")` gives `b"%41" + MARKER`.
- `test_a_url_encoded_value_in_a_str_with_non_ascii_around_it`.

**Run:** fails because the text is unchanged. **Implement** `_url_decoded` and the rest of `Redactor._search` (Appendix A). Run again: all pass.

**Commit:** `feat(vault): the redactor finds a URL-encoded value in any flavour through a decoded copy`

### 6. The redactor agrees with a slow, obvious implementation and stays fast on large texts

**Files:** `backend/tests/vault/test_vault_redactor.py` only.

**Tests:**
- `test_the_redactor_agrees_with_a_slow_implementation`: use `random.Random(4141)` to make 2000 texts with `random_text`. For each, `Redactor(SLOW_SECRETS).redact_bytes(text) == slow_redact(text, SLOW_SECRETS)`. When `text` decodes as UTF-8, the same holds for `redact(text.decode())` and the decoded slow result. On a mismatch the assertion message shows the seed index and the text (test values only).
- `test_one_mib_with_twenty_secrets`: `rng = random.Random(41)`. Use 20 secrets `S00`..`S19` with `rng.randbytes(16)` values and a 1 MiB `rng.randbytes` text with each value planted 50 times at random positions (overwrite, not insert). The result holds no value, and the call finishes under 10 seconds (`time.monotonic`).
- `test_one_mib_of_one_letter`: `b"a" * 2**20` with secret `A = b"aaaaaaaa"` gives exactly `b"[REDACTED:A]"` in under 10 seconds.

**Run:** these are regression tests over steps 2 to 5 and should pass on the first run. If one fails, fix `redactor.py` (most likely `_url_decoded`'s position list or `_replace`), not the test.

**Commit:** `test(vault): the redactor agrees with a slow reference on random texts and stays fast on 1 MiB`

## Final verification

From `backend/`:
- `megoocolab-runner services run test -- uv run pytest tests/vault` for the vault tests.
- `megoocolab-runner services run test -- uv run pytest` for the full backend suite. It runs serially: the project has no parallel form, because pytest-xdist is not a dependency and `AGENTS.md` documents only the serial run.

Then `grep -rn "redactor" app` should show only `app/vault/redactor.py`, since nothing calls it yet.

---

## Appendix A: `backend/app/vault/redactor.py` (final form)

Step tags show which step adds each part.

```python
"""The redactor: it replaces every form of an injected value in a text with [REDACTED:NAME] (PRD §10.4).

A form is the value as it is, its hex (either case), its JSON-escaped spellings (Python and JavaScript, ASCII-only, Go),
its base64 (both alphabets, padded or not, at any place inside a longer encoded text) or its URL-encoding in any flavour.
The value without surrounding whitespace is searched for too. A value transformed any other way (reversed, hashed,
shell-quoted, HTML-escaped, base32, encoded twice, base64 broken over lines) is not caught; the approval of every
command that touches a secret covers that.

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
_ESCAPE = re.compile(rb"%[0-9A-Fa-f]{2}")  # step 5
_LETTERS = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
_STANDARD = frozenset(_LETTERS + b"+/")
_URLSAFE = frozenset(_LETTERS + b"-_")
_NONE: frozenset[int] = frozenset()
_PAD = ord("=")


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
        if not isinstance(text, str):
            raise TypeError("redact takes a str; use redact_bytes for bytes")
        data = text.encode("utf-8", "surrogatepass")  # a lone surrogate from a lenient decode survives
        result = self._redact(data, whole_characters=True)
        return text if result is data else result.decode("utf-8", "surrogatepass")

    def redact_bytes(self, data: bytes) -> bytes:
        if not isinstance(data, bytes):
            raise TypeError("redact_bytes takes bytes")
        return self._redact(data, whole_characters=False)

    def _redact(self, data: bytes, whole_characters: bool) -> bytes:
        if not self._forms:
            return data
        finds = self._search(data)
        if not finds:
            return data
        if whole_characters:
            finds = [(*_whole_characters(data, start, end), name) for start, end, name in finds]
        return _replace(data, finds)

    def _search(self, data: bytes) -> list[tuple[int, int, str]]:
        finds: list[tuple[int, int, str]] = []
        for form in self._forms:
            _find(data, form, finds, None)
        # step 5 from here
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
        yield base.hex().encode(), _NONE, _NONE, False  # step 3
        yield base.hex().upper().encode(), _NONE, _NONE, False  # step 3
        for text in _json_forms(base):  # step 3
            yield text, _NONE, _NONE, False
        yield from _base64_forms(base)  # step 4


def _json_forms(base: bytes) -> set[bytes]:  # step 3
    """The content of a JSON string holding the base, as Python and JavaScript write it, with non-ASCII as \\uXXXX,
    and as Go writes it. Only for a base that is valid UTF-8, and only the spellings that differ from the raw form."""
    try:
        text = base.decode("utf-8")
    except UnicodeDecodeError:
        return set()
    plain = json.dumps(text, ensure_ascii=False)[1:-1]
    ascii_only = json.dumps(text)[1:-1]
    go = plain
    for character, escape in (("<", "\\u003c"), (">", "\\u003e"), ("&", "\\u0026"), (" ", "\\u2028"),
                              (" ", "\\u2029")):
        go = go.replace(character, escape)
    return {form.encode("utf-8") for form in (plain, ascii_only, go)} - {base}


def _base64_forms(base: bytes) -> Iterator[tuple[bytes, frozenset[int], frozenset[int], bool]]:  # step 4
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
        # step 4 from here
        if form.before and first > 0 and data[first - 1] in form.before:
            first -= 1
        if form.after and end < len(data) and data[end] in form.after:
            end += 1
            padding = 0
            while padding < 2 and end < len(data) and data[end] == _PAD:
                end += 1
                padding += 1
        # step 5 from here
        if origin is not None:
            first, end = origin[first], origin[end]
        finds.append((first, end, form.name))
        start = data.find(form.text, start + 1)


def _url_decoded(data: bytes) -> tuple[bytes, list[int]]:  # step 5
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


def _replace(data: bytes, finds: list[tuple[int, int, str]]) -> bytes:
    """Joins finds that overlap or touch into stretches and writes each stretch's markers in its place. A find wholly
    inside an earlier one gives no marker; each secret is named once per stretch, in the order its finds start."""
    finds.sort(key=lambda find: (find[0], -find[1], find[2].lower()))
    pieces: list[bytes] = []
    written = stretch_start = stretch_end = 0
    names: list[str] = []
    for start, end, name in finds:
        if names and start > stretch_end:
            pieces += (data[written:stretch_start], _markers(names))
            written, names = stretch_end, []
        if not names:
            stretch_start, stretch_end = start, end
            names.append(name)
        elif end > stretch_end:  # else it lies wholly inside an earlier find of this stretch
            stretch_end = end
            if name not in names:
                names.append(name)
    pieces += (data[written:stretch_start], _markers(names), data[stretch_end:])
    return b"".join(pieces)


def _markers(names: list[str]) -> bytes:
    return "".join(f"[REDACTED:{name}]" for name in names).encode("ascii")
```

In step 2, `_forms_of` keeps only its first `yield`. `_search` stops at its first loop, and `_find` has neither the widening nor the `origin` block (keep the `origin` parameter, passed `None`). Steps 3 to 5 add the tagged lines. Line breaks may be adjusted to stay within 120 columns.

## Appendix B: test helpers in `backend/tests/vault/test_vault_redactor.py`

```python
import base64, copy, json, pickle, random, time      # one import per line in the file
from urllib.parse import quote, quote_plus

import pytest

from app.vault.crypto import VaultError
from app.vault.redactor import MIN_VALUE_SIZE, Redactor, ValueTooShort
from app.vault.value import SecretValue

VALUE = b"hunter2-canary"


def secrets(**values: bytes) -> Redactor:
    return Redactor({name: SecretValue(value) for name, value in values.items()})


def MARKER(name: str) -> bytes:
    return f"[REDACTED:{name}]".encode()


# step 4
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
```

For the base64 test, the text is `encode(prefix + value + suffix)`, with `.rstrip(b"=")` when not padded. The secret is named `X`. The 4th value's letters hold `+`/`/` in the standard alphabet and `-`/`_` in the URL-safe one; assert this once in the test so the case does not silently weaken.

```python
# step 6: the slow, obvious implementation. At each position, walk the value byte by byte, taking the byte itself, its
# %XX in either case, or "+" for a space. No value holds "%", so at most one choice fits at each byte.
SLOW_SECRETS_BYTES = {"ALPHA": b"abcdefgh", "BRAVO": b"efghijkl", "SPACED": b"a b c d e", "ZULU": b"zzzzzzzz",
                      "UMLAUT": "pässwört".encode()}
SLOW_SECRETS = {name: SecretValue(value) for name, value in SLOW_SECRETS_BYTES.items()}
FILLER = b"xyz+ -.019"  # no "%": every "%" in a text starts an escape that a form planted


def slow_finds(text: bytes) -> set[tuple[int, int, str]]:
    finds = set()
    for name, value in SLOW_SECRETS_BYTES.items():
        for start in range(len(text)):
            position = start
            for byte in value:
                if text[position:position + 1] == bytes((byte,)):
                    position += 1
                elif byte == 0x20 and text[position:position + 1] == b"+":
                    position += 1
                elif text[position:position + 3].lower() == f"%{byte:02x}".encode():
                    position += 3
                else:
                    break
            else:
                finds.add((start, position, name))
    return finds


def slow_redact(text: bytes) -> bytes:
    finds = slow_finds(text)
    covered = [False] * len(text)
    for start, end, _ in finds:
        covered[start:end] = [True] * (end - start)
    out, position = [], 0
    while position < len(text):
        if not covered[position]:
            out.append(text[position:position + 1])
            position += 1
            continue
        end = position
        while end < len(text) and covered[end]:
            end += 1
        inside = [f for f in finds if position <= f[0] and f[1] <= end]
        kept = [f for f in inside if not any(o != f and o[0] <= f[0] and f[1] <= o[1] for o in inside)]
        names = []
        for _, _, name in sorted(kept):
            if name not in names:
                names.append(name)
        out.append(b"".join(MARKER(name) for name in names))
        position = end
    return b"".join(out)


def encoded(value: bytes, rng: random.Random) -> bytes:
    out = []
    for byte in value:
        choice = rng.randrange(4)
        if byte == 0x20 and choice == 3:
            out.append(b"+")
        elif choice == 1:
            out.append(f"%{byte:02X}".encode())
        elif choice == 2:
            out.append(f"%{byte:02x}".encode())
        else:
            out.append(bytes((byte,)))
    return b"".join(out)


def random_text(rng: random.Random) -> bytes:
    """Chunks joined end to end, never inserted into one another, so a planted escape is never split."""
    chunks = []
    for _ in range(rng.randrange(1, 8)):
        kind = rng.randrange(4)
        if kind == 0:
            chunks.append(bytes(rng.choice(FILLER) for _ in range(rng.randrange(6))))
        elif kind == 1:
            chunks.append(encoded(rng.choice(list(SLOW_SECRETS_BYTES.values())), rng))
        elif kind == 2:
            chunks.append(encoded(b"abcdefghijkl", rng))  # ALPHA and BRAVO overlap
        else:
            chunks.append(encoded(b"z" * rng.randrange(8, 14), rng))  # ZULU overlaps itself
    return b"".join(chunks)
```

`slow_redact` takes only the text, and the secrets are fixed. Step 6 calls `Redactor(SLOW_SECRETS).redact_bytes(text) == slow_redact(text)`. When `text.decode("utf-8")` succeeds, it also checks `redact(text.decode()) == slow_redact(text).decode()`.

## Requirement map

| Design requirement | Step |
|---|---|
| `SecretValue.__getstate__` refused | 1 |
| Raw form, markers, stretches, partial overlap, same-value, containment, self-overlap | 2 |
| 8-byte limit on the trimmed value, `ValueTooShort`, trimmed base searched | 2 |
| Name rule, case-unique names, type checks, `names`, leak-free repr/pickle/copy/state | 2 |
| `str` via UTF-8 with surrogates kept, stretches on whole characters, empty redactor, idempotence | 2 |
| Hex, JSON (Python/JS, ASCII-only, Go) | 3 |
| Base64: both alphabets, 3 alignments, boundary letters, padding | 4 |
| URL-decoded copy with position map, `+` copy, base64 with escapes | 5 |
| Comparison with a slow implementation; 1 MiB size bounds | 6 |
| Whole-text-only warning in docstring | 2 (module docstring) |
