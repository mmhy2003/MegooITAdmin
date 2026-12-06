# MITA-41 design: the output redactor, and one gap closed in `SecretValue`

## Goal

MegooITAdmin gets the redactor: shared code that replaces every form of an injected value in a text with
`[REDACTED:NAME]`, so a value never reaches an agent, the audit log or a stored document in clear. `SecretValue`,
which already exists, also refuses the one way left to read its bytes without asking for them.

Nothing a person can see changes in this task: no page, no route, no migration. Nothing calls the redactor yet; the
executor and the later phases do.

## Terms

| Term | Meaning | Avoid |
|---|---|---|
| **Value** | A secret's content in clear, as bytes (as in MITA-40). | plaintext, payload |
| **Injected value** | A value the executor put into one command. | used secret |
| **Form** | One way a value shows up in a text: raw, base64, URL-encoded, hex or JSON-escaped. | variant, encoding |
| **Raw form** | The value's own bytes, unchanged. | plain form |
| **Fixed text** | A byte string computed from a value when the redactor is built, which is then searched for as it is. | pattern, needle |
| **URL-decoded copy** | A copy of the text in which every `%XX` is turned back into its byte, with a map from each position to its place in the original. | normalised text |
| **Find** | One place in the original text where a form of one secret stands, with its start and end. | match, hit |
| **Stretch** | Finds that overlap or touch, joined into one piece of text that is replaced once. | span, region |
| **Marker** | The text `[REDACTED:NAME]` that replaces a form. NAME is the secret's name. | mask (the mask is the `***` of `SecretValue`) |
| **Boundary letter** | In base64 inside a longer encoded text: the letter just before or after the value's letters that carries 2 or 4 bits of the value. | bleed, padding |
| **Redactor** | The object built from secrets' names and values that redacts texts. | scrubber, sanitizer, filter |

## Decisions

No decision here is locked: each one is a constant or the inside of one module, and can change later without touching
stored data.

**The person's answers**

- **`SecretValue` closes its gap**: it refuses `__getstate__`, with a test. Nothing else in the type changes. Leaving it
  as it is lost because the default `__getstate__` returns the bytes to any library that reads an object's state
  itself.
- **Forms: the PRD's three (raw, base64, URL-encoded), plus hex and JSON-escaped.** "PRD forms only" lost because
  MITA-40's own canary test counts hex as a leak, and command output is often JSON. "Every cheap form" (shell-quoted,
  HTML entities, base32, double URL-encoding, base64 wrapped over lines) lost because more forms mean more false finds
  and more to maintain; those stay with the PRD's two other controls (§10.4).
- **A value under 8 bytes is refused.** Building the redactor raises an error that names the secret, so the executor
  cannot run a command that uses it. It fails closed. What it gives up: a short legacy password or a PIN cannot be
  used in an agent's command. "Under 4 bytes" lost because values like `root` or `1234` still damage the output and
  can be read from where the markers stand. "Redact every value, however short" lost for the same reason, at every
  length.
- **Whole text only.** The redactor takes a complete text. No stream form is built. What it gives up: nobody sees a
  command's output before it ends, and a later caller that redacts piece by piece would leak a value cut in two. The
  module's docstring says so.
- **Fixed texts, plus a URL-decoded copy.** Raw, base64, hex and JSON-escaped forms are fixed texts. URL-encoding has
  no list of flavours: the URL-decoded copy is searched and each find is mapped back. "Fixed texts only" lost because
  an encoder that escapes another set of characters would pass in clear. "One regular expression per secret" lost
  because it is slow on large output, weak at overlapping values, and a compiled pattern prints the value in its repr.

**My choices, inside those answers**

- The module is `backend/app/vault/redactor.py`, next to `value.py`. The vault package already runs from the backend's
  image, as the executor's vault code does (MITA-40).
- The redactor is built from `SecretValue` objects, never bare bytes, and it has no database, network or settings.
- No regular expression holds a value. The search is `bytes.find` over fixed texts.
- The 8 bytes are counted on the value **without surrounding whitespace**, and that trimmed value is searched for as
  well. A value saved with a line break at its end would otherwise pass in clear whenever it is printed inside a line.
  This goes a little past the forms the person chose; it adds no encoding, only the same value without its edges.
- A stretch gets one marker per secret, in the order their finds start. A find that lies wholly inside another find
  gives no marker, and the same name is never written twice back to back.
- Two secrets with the same value give one marker, with the name that sorts first without regard to case. Writing both
  would tell an agent that the two secrets are equal.
- A name must match the database's rule (`^[A-Za-z0-9_.-]{1,64}$`) and be unique without regard to case, or the
  redactor refuses it. So a marker can never be malformed.
- A redactor without secrets is allowed and returns every text unchanged, so a caller needs no special case.
- The redactor itself prints only its secrets' names and refuses pickle, copy and `__getstate__`, like `SecretValue`.
- The tests are unit tests in `backend/tests/vault/`. The secret-leak suite of `make test-security` needs the executor
  and comes with it; `AGENTS.md` does not change.

## Verified facts

From the repository:

- `SecretValue` exists: `backend/app/vault/value.py` (commit `fe879af`, MITA-40). It holds bytes, shows `***` for
  `str`, f-strings and `%s`, `SecretValue(***)` for `repr`, refuses pickle (`__reduce_ex__`), `copy`, `deepcopy` and
  `json.dumps`, and is unhashable. Its 8 tests are in `backend/tests/vault/test_vault_value.py`.
- `SecretValue` defines no `__getstate__`, and `backend/pyproject.toml` asks for Python 3.12 or later, where every
  object has a default one.
- `SecretBackend.get()` returns a `SecretValue` (`backend/app/vault/backend.py`).
- A value is 1 byte to 64 KiB: `MAX_VALUE_SIZE` and the check in `seal` (`backend/app/vault/crypto.py`, lines 21 and
  121). There is no minimum above 1.
- A secret's name matches `^[A-Za-z0-9_.-]{1,64}$` and is unique on `lower(name)` (`secrets_name_check` and
  `secrets_name_key` in `backend/app/vault/models.py`).
- Vault errors derive from `VaultError` (`backend/app/vault/crypto.py`).
- MITA-40's canary test searches for the raw, base64, URL-safe base64 and hex forms
  (`backend/tests/security/test_vault_storage.py`, lines 280 to 286).
- The vault's tests are named `backend/tests/vault/test_vault_*.py`; the value tests are plain sync tests without a
  database.
- `executor/`, `gateway/` and `workers/` hold only `.gitkeep`. No code calls a redactor today.
- `REDACTED = "[redacted]"` in `backend/app/audit/events.py` is another thing: it hides a secret field in an audit
  event's before-and-after. It stays as it is.
- Log lines are cut into whole lines of at most 8192 bytes and decoded with replacement characters
  (`backend/app/logs/lines.py`).
- The backend's dependencies hold no property-testing library and no error tracker (`backend/pyproject.toml`).

From the PRD (rev 6):

- §10.4: the redactor replaces every occurrence of an injected value with `[REDACTED:NAME]`, including its base64 and
  URL-encoded forms. It cannot catch a transformed value (reversed, hashed).
- §10.6: only the executor can decrypt. §8.5: every execution has a timeout and an output size cap. The PRD gives no
  minimum length for a value and says nothing about output shown while a command runs.

Not verified here: nothing was run, because the session is read-only. The plan's first test shows the gap before it
closes it: `SecretValue(b"...").__getstate__()` returns the bytes.

## Architecture

Two files change or appear in `backend/app/vault/`:

| Unit | Purpose |
|---|---|
| `value.py` (changed) | `SecretValue.__getstate__` raises `TypeError("a SecretValue has no state to read")`. |
| `redactor.py` (new) | `Redactor`, `ValueTooShort`, `MIN_VALUE_SIZE`. Pure: no database, no network, no settings. |

**Building a redactor.** `Redactor(secrets)` takes a mapping of secret name to `SecretValue`. For each secret it:

1. checks the name, and that the value without surrounding ASCII whitespace has at least `MIN_VALUE_SIZE` (8) bytes;
2. takes the value, and the trimmed value when it differs, as the two **bases**;
3. computes each base's fixed texts, and drops the repeats.

| Form | Fixed texts of one base |
|---|---|
| Raw | The base itself. |
| Hex | Lower case and upper case. |
| JSON-escaped | Only for a base that is valid UTF-8, and only where it differs from the raw form: the content of the JSON string as Python and JavaScript write it (only `"`, `\` and control characters escaped), with non-ASCII as `\uXXXX`, and as Go writes it (also `<`, `>` and `&` as `<`, `>`, `&`; `docker inspect` is Go). |
| Base64 | For each alphabet (standard `+/`, URL-safe `-_`) and each of the 3 alignments: the letters that the base alone decides, without padding. Each records whether a boundary letter stands before it and after it. |

Why three alignments: base64 turns 3 bytes into 4 letters, so the letters of a value depend on where it starts inside
the encoded text. In `Authorization: Basic …`, the base64 of `user:password`, the password starts wherever the user
name ends. With 8 bytes or more, the letters the base alone decides are at least 10, so a chance find is not a real
concern.

**Redacting a text.** `redact(text: str) -> str` and `redact_bytes(data: bytes) -> bytes` do the same work; a `str`
is searched as its UTF-8 bytes.

1. **Search the original** for every fixed text, with `bytes.find`, keeping finds that overlap each other.
2. **Search the URL-decoded copy**, only when the text holds a `%`. Every `%XX` (either case) becomes its byte. Every
   fixed text is searched there too, so a URL-encoded value in any flavour or mix is found as its raw form, and base64
   written as `%2B`, `%2F`, `%3D` is found as well. When some base holds a space, a second copy in which `+` is also a
   space is searched for the raw forms.
3. **Widen each base64 find**, in the copy it was found in: one letter before when a boundary letter stands there, one
   after likewise, then any `=` padding. So no bit of the value stays.
4. **Map every find to the original.** A find in a decoded copy covers the original from the start of its first
   character (the `%` of a `%XX`) to the end of its last.
5. **Join** finds that overlap or touch into stretches. In a `str`, a stretch grows to whole characters, so the result
   is always valid text.
6. **Replace** each stretch with its markers and return the text. A text without a find comes back unchanged.

Every search runs on the original or on a copy made from the original, never on a text that already holds a marker,
so a marker is never searched and never changed.

**Existing files touched:** `backend/app/vault/value.py`, `backend/tests/vault/test_vault_value.py`. New:
`backend/app/vault/redactor.py`, `backend/tests/vault/test_vault_redactor.py`.

## Data and interfaces

```python
# backend/app/vault/redactor.py
MIN_VALUE_SIZE = 8          # bytes, counted without surrounding ASCII whitespace

class ValueTooShort(VaultError):
    """A secret's value is too short to redact. The message names the secret, never the value."""

class Redactor:
    def __init__(self, secrets: Mapping[str, SecretValue]) -> None: ...
    @property
    def names(self) -> tuple[str, ...]: ...        # sorted, for a log line or an audit event
    def redact(self, text: str) -> str: ...
    def redact_bytes(self, data: bytes) -> bytes: ...
```

- `repr(redactor)` is `Redactor(DB_BACKUP_PASSWORD, API_TOKEN)`: names only. Pickle, `copy`, `deepcopy` and
  `__getstate__` raise `TypeError`. The fixed texts sit in private slots.
- The marker is exactly `[REDACTED:<name>]`, with the name as it was given.
- No table, migration, route, setting or audit action.

How a caller uses it (the executor, in its own task):

```python
redactor = Redactor({secret.name: await backend.get(secret.id) for secret in injected})
output = redactor.redact_bytes(collected_output)   # the whole output, once, before anything else reads it
```

## Error handling and edge cases

- **A value under 8 bytes, counted without surrounding whitespace:** `ValueTooShort("DB_PIN: a value needs at least 8
  bytes to be redacted")`. No redactor is built, so nothing runs.
- **A name the database would refuse, or two names that differ only by case:** `ValueError` that names the secret.
- **Something that is not a `SecretValue`:** `TypeError`. `redact` takes only `str`, `redact_bytes` only bytes.
- **No message, repr or exception argument ever holds a value or a fixed text.** An error inside the search is not
  wrapped with the text it was searching.
- **Two values that overlap in the text** (`abcdefgh` and `efghijkl` in `abcdefghijkl`): one stretch, two markers,
  nothing left over.
- **One value inside another** (`abcdefgh` and `abcdefghXYZ` in `abcdefghXYZ`): one marker, the longer secret's.
- **A value that overlaps itself** (`aaaaaaaa` in `aaaaaaaaaaaa`): one marker.
- **Two forms of one value side by side or overlapping:** joined like any other finds.
- **A value that is not valid UTF-8** (binary): it has no JSON-escaped form. Its raw form is found in bytes; in a
  `str` it can only stand encoded, and those forms are found.
- **A `str` with characters that are not valid Unicode text** (lone surrogates from a lenient decode): kept as they
  are.
- **A `%` that is not an escape** (`100%`): left alone. A `%41` that was never meant as an escape still decodes to
  `A`; if that completes a value, it is replaced. That is on the safe side.
- **Redacting a redacted text again** changes nothing, as long as no value is itself part of a marker's wording.
- **A text grows**: a marker can be longer than the form it replaces (at most 75 bytes for at least 8).
- **Not caught, by design** (PRD §10.4): a transformed value (reversed, hashed, shell-quoted, HTML-escaped, base32,
  URL-encoded twice, base64 broken over lines, hex with mixed case or spaces), and a **part** of a value (its first 4
  letters).

## Testing

Tests first, as `AGENTS.md` asks. Plain sync tests, no database:
`megoocolab-runner services run test -- uv run pytest tests/vault/test_vault_redactor.py tests/vault/test_vault_value.py`.

**`tests/vault/test_vault_value.py`** — one new test: `__getstate__` raises `TypeError`. It fails first, returning
the bytes.

**`tests/vault/test_vault_redactor.py`** — the task's "done when":

- **Raw:** once, several times, at the start, at the end, alone; as `str` and as bytes; a text without a value comes
  back unchanged.
- **Base64:** both alphabets, with and without padding; and inside a longer encoded text, for every prefix of 0 to 5
  bytes and every suffix of 0 to 5 bytes. Each case checks the exact result, so a boundary letter left behind fails.
- **URL-encoded:** Python's `quote` and `quote_plus`, every byte escaped, lower-case escapes, a mix of escaped and
  plain characters, `+` for a space, and a base64 form written with `%3D` and `%2B`.
- **Hex:** lower and upper case. **JSON-escaped:** `json.dumps` with and without `ensure_ascii`, the Go spelling, and
  a value inside a whole JSON document.
- **Partial overlap:** two values that overlap in the text; one value inside another; a value that overlaps itself;
  two forms that touch; two secrets with the same value.
- **Against a slow, obvious implementation:** a second redactor written in the test file in the plainest way (at each
  position, walk the value byte by byte, taking the byte itself or its `%XX`). A seeded `random.Random` makes a few
  thousand texts with forms planted at random places, overlapping on purpose, and the two must give the same result.
  This is the test for the position map.
- **The limit:** 7 bytes refused, 8 accepted; 8 bytes of which 3 are surrounding whitespace refused; the error names
  the secret and holds no byte of the value; a value with a trailing line break is found without it.
- **Names:** a bad name and a repeated name are refused; `names` is sorted.
- **Nothing leaks from the redactor:** its `repr` and `str` hold names only; pickle, copy, deepcopy and
  `__getstate__` are refused.
- **Text handling:** non-ASCII text around a value survives; a value with non-ASCII letters; lone surrogates survive;
  a binary value in bytes; a stretch in a `str` ends on whole characters; redacting twice changes nothing.
- **Size:** 1 MiB of text with 20 secrets, and 1 MiB of one repeated letter with a value of that letter, each finish
  within a loose bound (seconds, not a benchmark).

The full backend suite runs once, on the plan's last step.

## Risks

- **The redactor works only where the values are.** See Open threads: until each caller outside the executor has a
  path to it, KB writes, reports, search documents and log lines are not redacted by this task.
- **A guessable value shows through its markers.** `[REDACTED:DB_USER_PASSWORD]` standing where `postgres` is
  expected tells the value. The 8-byte limit removes the worst cases only. An agent that can choose the text (a
  command that prints many candidates, or later a KB write) could use the redactor to test guesses; the approval of
  every command that touches a secret is the control, and the callers outside the executor must weigh this when they
  are designed.
- **A text cut before it is redacted** can end with the first half of a value, which nothing can recognise. The
  executor's output cap and the 8192-byte cut of a log line both do this. The executor task must cut after redacting,
  or drop the end of a cut output. A leak-suite test with a value placed across the cap would show it.
- **Redacting piece by piece** leaks a value cut in two. Nothing in the code can stop a caller from doing it; the
  docstring says it, and the stream form is deferred, not refused.
- **The position map** is the subtle part. An error there replaces the wrong characters. The comparison with the slow
  implementation is what shows it.
- **A tool that records the local variables of stack frames** (an error tracker with that option on) would see fixed
  texts inside the redactor's functions. None is installed. Whoever adds one to the executor must leave that option
  off.
- **JSON spellings beyond the three** (another library's choice of `\u` escapes) pass in clear when the value holds a
  character that needs escaping. A value of plain letters and digits has one spelling and is always found.
- **Python cannot wipe memory.** The fixed texts live as long as the redactor does. The executor should build one per
  command and drop it.

## Deferred

- **A stream form** (feed pieces, hold back a tail, flush). Reopens when the executor shows output while a command
  runs.
- **A helper that walks a JSON document** and redacts its strings. Reopens with the first caller that holds a document
  and not a text (the indexer). Until then a caller redacts each string field.
- **The length check when a secret is created**, with the same `MIN_VALUE_SIZE`, so the admin hears it in the form and
  not when a command is refused. Reopens with the secrets API task.
- **Trimming or refusing surrounding whitespace when a secret is created.** Reopens with the secrets API task.
- **More forms** (shell-quoted, HTML entities, base32, double URL-encoding, base64 broken over lines, each line of a
  value of several lines). Reopens when the secret-leak suite or a real output shows one in clear.
- **The secret-leak suite** in `make test-security`, with canaries planted through a real command. Reopens with the
  executor task.

## Open threads

- **How the callers outside the executor reach the redactor.** PRD §10.4 wants it on KB writes, reports, search
  documents and log lines sent to an agent. Those run in the backend and the indexer, which hold no value, and §10.6
  lets only the executor decrypt. Each needs a path (most likely a request to the executor), and a rule for **which**
  secrets' values such a redactor is built from, since no command injected anything there. The person was told and
  agreed to leave it to the task that adds each caller.
- **The PRD's wording** in §10.4 names three forms and no minimum length. The design adds hex, JSON-escaped and the
  8-byte limit; the PRD should say so.

## Out of scope

Any caller of the redactor: the executor, the gateway, the logs worker, the KB, reports, the indexer. Any route, page,
table or migration. Changing how a value is stored or what `crypto.seal` accepts. The scan of the chat input and of
playbook parameters for secret-like strings (PRD §10.5). The audit log's own `[redacted]` for secret fields.