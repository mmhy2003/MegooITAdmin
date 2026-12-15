# MITA-52 plan: Audit export with signed manifest

## Goal

An Owner or Auditor downloads the events a search finds as one signed `.zip`. The package can be checked in the app or with `sha256sum` and `openssl`, and a tampered package fails.

## Architecture

The backend reads the chain head and then the filtered events with `seq <= head.seq`, oldest first, in batches. It writes the events file to a temporary folder and builds `manifest.json`. The executor's vault door signs the manifest with an Ed25519 key that only the executor can open. The backend checks that signature against the stored public key, zips the package, records `audit.exported` last and sends the zip.

Verifying works the other way round. The route streams the uploaded zip to a temporary file with size limits, reads the manifest, signature and events file from it, runs five pure checks (`signature`, `file`, `count`, `range`, `hashes`) and records `audit.export_verified`.

The frontend adds one **Export** menu to `EventTimeline`'s filter bar, shown to platform roles only, with three dialogs.

## Conventions every step follows

- Run backend commands from `backend/`. Every pytest run goes through `megoocolab-runner services run test -- …`, because `tests/conftest.py` needs the test set even for pure tests. A focused run of a few files goes without `-n`. The backend has no linter.
- Run frontend commands from `frontend/`. Each step runs its vitest files, `npx tsc --noEmit` and `npx eslint <changed files>`.
- Keep lines to 120 columns. Docstrings and comments are plain sentences in the style of the surrounding files.
- One step is one commit. The subject is `type(area): plain sentence`, then a body that says why, then the line `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Never commit `.megoocolab/` or `docs/` plan files.
- Never change the version files.

## File map

| File | Status | Responsibility |
|---|---|---|
| `backend/app/audit/export_format.py` | new, pure | `COLUMNS`, `csv_header`, `csv_row`, `neutralise`, `restore`, `json_line`, `read_rows`, `Unreadable` |
| `backend/app/audit/manifest.py` | new, pure | `FORMAT`, `MAX_MANIFEST`, the `Manifest` model, `manifest_bytes`, `parse`, `NotAManifest`, `hashes_sha256`, `fingerprint`, `Check`, `check`, `readme`, `package_name` |
| `backend/app/audit/exports.py` | new | `export(...)`, which builds a package, and `verify(...)`, which checks an uploaded one |
| `backend/app/audit/reading.py` | modify | `count(...)` and `ascending(...)`: the filtered events up to a head, ascending, in batches |
| `backend/app/audit/actions.py` | modify | `AUDIT_EXPORTED`, `AUDIT_EXPORT_VERIFIED` |
| `backend/app/audit/schemas.py` | modify | `ExportIn`, `ExportKeyOut`, `CheckOut`, `ManifestOut`, `VerifyOut` |
| `backend/app/audit/router.py` | modify | `POST /audit/exports`, `POST /audit/exports/verify`, `GET /audit/export-key` |
| `backend/app/core/config.py` | modify | `audit_export_max_events`, `audit_export_max_mb`, `audit_export_max_bytes()` |
| `backend/app/vault/models.py` | modify | `AuditExportKey`; `OPENING_KINDS` gains `audit-export-signature` |
| `backend/app/vault/crypto.py` | modify | `PURPOSES` gains `audit-export-key` |
| `backend/app/vault/export_key.py` | new | `ALGORITHM`, `PURPOSE`, `fingerprint`, `public_pem`, `store`, `ensure`, `active`, `active_public`, `public_keys`, `sign` |
| `backend/app/vault/door.py` | modify | `VaultDoor.sign_export(manifest) -> (UUID, bytes)` |
| `backend/app/executor/audit.py` | modify | `EXPORT_KEY_CREATED`, `export_key_created(row_id, fp)` |
| `backend/app/executor/openings.py` | modify | `SIGNATURE`, which is added to `ALLOWED["backend"]`; `Openings.sign_export` |
| `backend/app/executor/vault_door.py` | modify | `POST /internal/signatures/audit-export` |
| `backend/app/executor/__main__.py` | modify | Calls `export_key.ensure` after the commands key |
| `backend/migrations/versions/0034_audit_export.py` | new | Table `audit_export_keys`, its grants, and the opening kind check |
| `backend/tests/conftest.py` | modify | The `vault_door` fixture also stores a fresh export signing key |
| `backend/tests/audit/test_export_format.py`, `test_manifest.py`, `test_exports_api.py`, `test_export_verify_api.py`, `test_export_done_when.py` | new | Unit, route and done-when tests |
| `backend/tests/vault/test_export_key.py` | new | `ensure`, `sign`, `public_keys` |
| `backend/tests/executor/test_vault_door.py`, `tests/vault/test_vault_door_client.py` | modify | The signature route and its client |
| `backend/tests/audit/test_reading.py`, `tests/test_settings.py`, `tests/test_migrations.py` | modify | `ascending`, `count`, the settings, migration 0034 |
| `backend/tests/security/test_db_privileges.py`, `test_audit_coverage.py`, `test_audit_access.py`, `test_canary.py` | modify | The security suites |
| `backend/tests/test_stack.py` | modify | A real export, checked with `sha256sum` and `openssl` |
| `frontend/src/lib/api.ts` | modify | `apiDownload`, and a `raw` Blob body for `apiFetch` |
| `frontend/src/lib/save-blob.ts` | new | `saveBlob(blob, name)` |
| `frontend/src/lib/audit/api.ts` | modify | `exportEvents`, `verifyExport`, `readExportKey` and their types |
| `frontend/src/lib/auth/messages.ts` | modify | The four new refusals |
| `frontend/src/components/audit/export-menu.tsx`, `export-dialog.tsx`, `verify-export-dialog.tsx`, `signing-key-dialog.tsx` | new | The menu and its three dialogs |
| `frontend/src/components/audit/event-timeline.tsx` | modify | Renders `ExportMenu` in the filter bar for platform roles |

## Shared contracts (all steps use these exact names)

### `app/audit/export_format.py`

```python
from app.audit.models import CHAINED_COLUMNS, AuditEvent

COLUMNS: tuple[str, ...] = ("seq", "time", *CHAINED_COLUMNS, "prev_hash", "hash")
FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r", "'")

class Unreadable(ValueError):
    """An events file whose rows cannot be read back."""

def neutralise(cell: str) -> str:  # "'" + cell when cell starts with one of FORMULA_STARTS
def restore(cell: str) -> str:     # drops one leading "'"; restore(neutralise(x)) == x for every x
def csv_header() -> list[str]:     # list(COLUMNS)
def csv_row(event: AuditEvent) -> list[str]:
    # seq as text; time via chain.time_text; dict/list as compact JSON
    # (sort_keys, separators=(",", ":"), ensure_ascii=False); bool as "true"/"false"; None as "";
    # source_ip as str(ipaddress.ip_interface(str(v)).ip); prev_hash and hash as hex; each cell passed through neutralise
def json_line(event: AuditEvent) -> bytes:
    # chain.canonical({**chain.document(e.seq, e.time, e.prev_hash, {c: getattr(e, c) for c in CHAINED_COLUMNS}),
    #                  "hash": e.hash.hex()}) + b"\n"
def read_rows(fmt: Literal["csv", "jsonl"], stream: BinaryIO) -> list[tuple[int, bytes]]:
    # (seq, 32-byte hash) of each row in file order. CSV: the header must equal COLUMNS, each row has len(COLUMNS)
    # cells, seq = int(restore(cell)), hash = bytes.fromhex(restore(cell)) of length 32. JSONL: each non-empty line
    # is a JSON object with an int "seq" and a 64-hex "hash". Anything else raises Unreadable.
```

CSV is written with `csv.writer(file, lineterminator="\n")` on a text file opened with `newline=""` and `encoding="utf-8"`.

### `app/audit/manifest.py`

```python
FORMAT = "megooitadmin.audit-export.v1"
MAX_MANIFEST = 64 * 1024

class Ref(_Frozen): seq: int = Field(ge=1); hash: str = Field(pattern=r"^[0-9a-f]{64}$")
class ChainPart(_Frozen): head: HeadRef; first: Ref | None; last: Ref | None; hashes_sha256: str (64 hex)
    # HeadRef is Ref with seq ge=0, because an empty log has head seq 0
class EventsPart(_Frozen): file: Literal["events.csv", "events.jsonl"]; format: Literal["csv", "jsonl"];
    count: int = Field(ge=0); sha256: str (64 hex)
class KeyPart(_Frozen): id: UUID; algorithm: Literal["ed25519"]; fingerprint: str
class ExportedBy(_Frozen): id: str; name: str
class Manifest(_Frozen):  # _Frozen = ConfigDict(frozen=True, extra="forbid")
    format: Literal["megooitadmin.audit-export.v1"]; export_id: UUID; exported_at: str; exported_by: ExportedBy
    reason: str | None; filters: dict[str, Any]; events: EventsPart; chain: ChainPart; key: KeyPart

class NotAManifest(ValueError): ...

def manifest_bytes(m: Manifest) -> bytes:
    return json.dumps(m.model_dump(mode="json"), sort_keys=True, indent=2, ensure_ascii=False).encode() + b"\n"
def parse(data: bytes) -> Manifest:  # NotAManifest when len > MAX_MANIFEST, not UTF-8 JSON, not an object, or invalid
def hashes_sha256(hashes: Iterable[bytes]) -> str:  # sha256 of the 32-byte hashes concatenated, hex
def fingerprint(public_raw: bytes) -> str:  # "SHA256:" + sha256(public_raw).hexdigest()

CheckName = Literal["signature", "file", "count", "range", "hashes"]
@dataclass(frozen=True)
class Check: name: CheckName; ok: bool; detail: str

def check(m: Manifest, manifest_raw: bytes, signature: bytes, keys: Mapping[UUID, bytes],
          file_sha256: str, rows: Sequence[tuple[int, bytes]] | None) -> list[Check]:
    # always the five checks, in this order:
    # signature: keys.get(m.key.id) missing -> "signed by a key this platform does not know";
    #            Ed25519PublicKey.from_public_bytes(key).verify(signature, manifest_raw) fails -> "the signature does not
    #            match the manifest"; ok -> f"signed by {fingerprint(key)}"
    # file:   file_sha256 == m.events.sha256 -> "the events file is the one the manifest names", else
    #         "the events file's SHA-256 is {file_sha256}, the manifest says {m.events.sha256}"
    # count:  rows None -> "the events file's rows cannot be read"; ok -> f"{n:,} events"; else
    #         f"{len(rows):,} in the file, the manifest says {count:,}"
    # range:  (first, last) of rows as Ref, or None for no rows, compared with m.chain.first/last;
    #         a fail names what differs, for example "the last event is 4811, the manifest says 4812"
    # hashes: hashes_sha256(h for _, h in rows) == m.chain.hashes_sha256 -> "every event's hash matches", else
    #         "the events' hashes differ from the manifest's digest"
def readme(events_file: str) -> str
def package_name(export_id: UUID, exported_at: datetime) -> str:
    # f"audit-export-{exported_at:%Y%m%dT%H%M%SZ}-{str(export_id)[:8]}.zip" (exported_at in UTC)
```

`README.txt` text (`readme("events.csv")` fills in the events file's name):

```
MegooITAdmin audit export

This package holds:
  <events file>     the exported events, oldest first
  manifest.json     what the export holds: who exported it, when, the filters, the number of events, the events
                    file's SHA-256 and the hash-chain range
  manifest.sig      the platform's Ed25519 signature of manifest.json's exact bytes
  public-key.pem    a copy of the platform's public signing key, for convenience

Check it with standard tools:
  1. sha256sum <events file>
     The hash must equal "sha256" under "events" in manifest.json.
  2. openssl pkeyutl -verify -pubin -inkey platform-key.pem -rawin -in manifest.json -sigfile manifest.sig
     It must print "Signature Verified Successfully". -rawin is needed on OpenSSL 3.0 to 3.4.

Use the public key you download from the platform (Audit page, Export, Signing key), not the copy in this package:
anyone who changed the package could have changed that copy too.

In CSV, a cell that starts with =, +, -, @, a tab, a carriage return or an apostrophe has an apostrophe added in
front, so a spreadsheet does not run it as a formula. Remove that one apostrophe to get the text as recorded. The
JSON Lines file always holds the text exactly as recorded.

A pass proves that the platform signed this manifest, that the events file is the one it names, and (in the app's
Verify) that the file holds exactly the number, range and hashes of events the manifest states. It does not compare
the events with the audit log as it is today: the audit log's own chain check does that.
```

### `app/vault/export_key.py`

```python
PURPOSE = "audit-export-key"   # sealing purpose, bound to the row's own id
ALGORITHM = "ed25519"

def fingerprint(public_raw: bytes) -> str             # re-exports manifest.fingerprint
def public_pem(public_raw: bytes) -> str              # SubjectPublicKeyInfo PEM text
async def store(session, private: Ed25519PrivateKey) -> UUID   # seal raw private bytes to the new row id, add, flush;
                                                               # never records and never commits
async def ensure(sessions) -> tuple[platform_key.Outcome, str] # PRESENT or CREATED, and the fingerprint; CREATED records
                                                               # audit.export_key_created (record() last), then commits
async def active(session) -> AuditExportKey | None    # executor: the whole newest row (created_at desc, id desc)
async def active_public(session) -> ActiveKey | None  # API: select(id, public_key, created_at) only
async def public_keys(session) -> dict[UUID, bytes]   # API: every key, select(id, public_key)
def sign(row: AuditExportKey, master_key: MasterKey, data: bytes) -> bytes   # open_blob(PURPOSE, str(row.id)), sign
```

`ActiveKey` is a frozen dataclass `(id: UUID, public_key: bytes, created_at: datetime)`. `sign` takes the row that the opening was recorded for. This is the design's `sign(session, master_key, data)` with the row read once, so the `vault_openings` row names the key that signed.

### Vault door

- Route: `POST /internal/signatures/audit-export`.
- Body: `SignatureAsked{manifest: str}`, base64, `max_length=87384`.
- Answer: `Signed{key_id: UUID, signature: str}`, base64 of 64 bytes.
- Kind: `SIGNATURE = "audit-export-signature"`, allowed to `backend` only.

`Openings.sign_export(caller, data) -> tuple[UUID, bytes]` refuses in these cases:
- 422 `not_a_manifest` when `manifest.parse` fails.
- 404 `not_found` when there is no key.
- 409 `not_the_active_key` when `parse(data).key.id != active.id`.
- 503 `database_unavailable`.
- 409 `undecryptable`.

The opening is recorded with `target_id = key id`, and committed before the blob is opened.

Client: `VaultDoor.sign_export(manifest: bytes) -> tuple[UUID, bytes]`. It raises a `VaultError` on any failure, including an answer that is not a UUID or not 64 bytes of base64.

### Routes, prefix `/api/audit`

Every route has `dependencies=[Depends(require_owner_or_auditor), …]`.

| Route | Dependencies | Body | Answer |
|---|---|---|---|
| `POST /exports` | `audited(AUDIT_EXPORTED)` | `ExportIn{format: Literal["csv","jsonl"], reason: str \| None = Field(None, max_length=500)}`, `extra="forbid"`, plus the query filters of `/events` (`EventFilters`) | `FileResponse` `application/zip`, `filename=package_name(...)`, headers `Cache-Control: no-store` and `X-Content-Type-Options: nosniff`, `background=BackgroundTask(shutil.rmtree, folder, ignore_errors=True)` |
| `POST /exports/verify` | `audited(AUDIT_EXPORT_VERIFIED)` | raw body | `VerifyOut{ok: bool, checks: list[CheckOut{name, ok, detail}], manifest: ManifestOut \| None}`. `ManifestOut` holds `export_id, exported_at, exported_by{id,name}, reason, filters, events{file,format,count,sha256}, chain{head,first,last,hashes_sha256}, key{id,algorithm,fingerprint}` |
| `GET /export-key` | none extra | none | `ExportKeyOut{id, algorithm: "ed25519", fingerprint, public_key_pem, created_at}`; 503 `signing_unavailable` when no key exists |

### Audit events

| Event | Recorded with | Actor, target, result | Reason | `result_detail` |
|---|---|---|---|---|
| `audit.exported` | `record(db, …)`, last | the person (`source_of(request, auth_method="password", mfa=True)`), target `Target(type="audit_export", id=str(export_id))` | the masked reason | `{format, filters, q, events, sha256, first_seq, last_seq, head_seq, key_id}`. `filters` is the manifest's filters without `q`; `q` is masked or None; `first_seq` and `last_seq` are None when empty |
| `audit.export_verified` (checks ran) | `record(db, …)` | target `audit_export/<export_id>`, result `success` when every check passes, else `failure` | none | `{checks: {name: ok}, key_id}` |
| `audit.export_verified` (422 `not_an_export`) | `record_alone`, then `HTTPException(422, "not_an_export")` | result `failure`; target only when a parsed manifest gave an export_id | none | `{"refused": "not_an_export"}` |
| `audit.export_key_created` | the executor | actor `EXECUTOR`, target `Target(type="audit_export_key", id=str(row_id))` | none | `{key_id, fingerprint}` |

### Settings

```python
# The most events one audit export holds; a search that finds more is refused export_too_large.
audit_export_max_events: int = Field(default=100000, ge=1)
# The largest events file an export writes, and the largest package Verify takes, in MiB.
audit_export_max_mb: int = Field(default=512, ge=1)
def audit_export_max_bytes(self) -> int: return self.audit_export_max_mb * 1024 * 1024
```

## Steps

### 1. Events file format: CSV rows, JSON lines and reading them back

**Files**
- New: `backend/app/audit/export_format.py`, with the contract above.
- New test: `backend/tests/audit/test_export_format.py`.

**Tests first.** The tests build `AuditEvent` objects with `put_event` (from `audit_helpers`, `empty_audit_log` fixture) or construct `AuditEvent(...)` directly with every column set. They cover these cases:
- `test_the_csv_columns_are_seq_time_the_chained_columns_and_the_hashes`: `COLUMNS[0:2] == ("seq","time")`, `COLUMNS[2:-2] == CHAINED_COLUMNS`, and the list ends with `prev_hash`, `hash`.
- `test_a_csv_row_writes_every_column`: an event with actor_details, context, change, result_detail, mfa True, source_ip `10.0.0.5`, risk_class and reason gives JSON as compact sorted text, `true`, the IP text, `time_text`, and hex hashes.
- `test_a_missing_value_is_an_empty_cell`.
- `test_each_formula_start_is_neutralised_and_restored`, parametrised over `= + - @ \t \r '`: a reason `"=1+1"` gives the cell `"'=1+1"`, and `restore(neutralise(x)) == x` holds for each start, for a plain text and for `""`.
- `test_a_json_line_rehashes_to_its_hash`: drop `hash` from the line, then `sha256(chain.canonical(doc)).hexdigest() == doc["hash"]` and equals `event.hash.hex()`. The line ends with `\n`, and nothing in it is neutralised (a reason `=cmd` stays `=cmd`).
- `test_read_rows_reads_back_seq_and_hash` for both formats, from a file written with `csv_header`/`csv_row` and `json_line`.
- `test_read_rows_refuses_what_it_cannot_read`: a wrong header, a short row, a bad hex, a 31-byte hash, a JSON line that is not an object, a line without `seq`. Each raises `Unreadable`.

**Run and expect the failure**: `megoocolab-runner services run test -- uv run pytest -q tests/audit/test_export_format.py` fails with `ModuleNotFoundError: app.audit.export_format`.

**Implement** the module as in the contract. Then run the same command and expect it to pass.

**Commit**: `feat(audit): an exported event has one CSV row and one JSON line that read back to its number and hash`

### 2. The manifest, its bytes and the five checks

**Files**
- New: `backend/app/audit/manifest.py`, with the contract and README text above.
- New test: `backend/tests/audit/test_manifest.py`.

**Tests first.** These are pure tests. A local `Ed25519PrivateKey.generate()` signs; `keys = {key_id: public_raw}`; `rows` is a list of `(seq, os.urandom(32))`.
- `test_the_bytes_are_sorted_indented_and_stable`: the same `Manifest` gives identical bytes twice, the bytes end with `\n`, and `parse(manifest_bytes(m)) == m`.
- `test_parse_refuses`: more than `MAX_MANIFEST` bytes, invalid UTF-8, a JSON array, another `format`, an extra field, and a missing `chain`. Each raises `NotAManifest`.
- `test_hashes_sha256_is_the_sha256_of_the_concatenated_hashes`.
- `test_fingerprint`: `fingerprint(raw) == "SHA256:" + sha256(raw).hexdigest()`.
- `test_a_matching_package_passes_all_five_checks`: the names are in order and every `ok` is true.
- One test per check that fails alone: another signature; a key ID not in `keys` (detail "signed by a key this platform does not know"); another file sha (the other four still pass); one row removed (`count`, `range` and `hashes` fail, `signature` and `file` pass; detail "1 in the file, the manifest says 2"); two rows swapped (`range` and `hashes` fail); `rows=None` (`count`, `range` and `hashes` fail with "cannot be read").
- `test_an_empty_export_passes`: count 0, first and last None, `hashes_sha256 == sha256(b"")`.
- `test_package_name`: `package_name(UUID("12345678-..."), datetime(2026,12,15,7,23,1,tzinfo=UTC)) == "audit-export-20261215T072301Z-12345678.zip"`.
- `test_the_readme_names_the_events_file_and_both_commands`.

**Run and expect the failure**: `megoocolab-runner services run test -- uv run pytest -q tests/audit/test_manifest.py` fails on the import.

**Implement.** Then run the same command and expect it to pass.

**Commit**: `feat(audit): a manifest states what an export holds, and five checks prove a package against it`

### 3. Migration 0034: the signing key's table and its opening kind

**Files**
- New: `backend/migrations/versions/0034_audit_export.py`, with `revision="0034"` and `down_revision="0033"`.
- Modified: `backend/app/vault/models.py`, `backend/app/vault/crypto.py`, `backend/tests/security/test_db_privileges.py`, `backend/tests/test_migrations.py`.

**Model** in `app/vault/models.py`:

```python
class AuditExportKey(Base):
    """The Ed25519 key that signs audit export manifests: its raw public key, and the private key as a sealed blob.
    Keys are never deleted, so old exports stay verifiable; the newest row is the active key. Only the executor's
    role selects `sealed` (migration 0034)."""
    __tablename__ = "audit_export_keys"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="audit_export_keys_pkey"),
        CheckConstraint("octet_length(public_key) = 32", name="audit_export_keys_public_key_check"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid, default=uuid.uuid4)
    public_key: Mapped[bytes] = mapped_column(LargeBinary)
    sealed: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
```

`OPENING_KINDS` gains `"audit-export-signature"`, and `crypto.PURPOSES` gains `"audit-export-key"`.

**Migration** (follow `0023_vault_door.py` and `0031_redaction_opening.py`):
- Upgrade:
  - Create the table.
  - `GRANT SELECT (id, public_key, created_at) ON audit_export_keys TO megooitadmin_api`.
  - `GRANT SELECT, INSERT ON audit_export_keys TO megooitadmin_executor`.
  - Recreate `vault_openings_kind_check` with the 0031 kinds plus `audit-export-signature`. The callers are unchanged.
- Downgrade:
  - `DELETE FROM vault_openings WHERE kind = 'audit-export-signature'`.
  - Restore the 0031 kind check.
  - Revoke both grants.
  - Drop the table.

**Tests first**
- `test_db_privileges.py`:
  - `API_GRANTS["audit_export_keys"] = frozenset()`, with a comment: "The API shows the export signing key's public half and never selects its sealed half."
  - `API_COLUMN_GRANTS` gains `("audit_export_keys", c, "SELECT")` for `id`, `public_key` and `created_at`.
  - `EXECUTOR_GRANTS["audit_export_keys"] = frozenset({"SELECT", "INSERT"})`.
  - New test `test_the_api_role_cannot_read_a_sealed_export_key`: `SET LOCAL ROLE megooitadmin_api; SELECT sealed FROM audit_export_keys` raises 42501.
  - Extend `test_the_executor_records_a_redaction_and_the_api_cannot`, or add a sibling test, so the executor may insert kind `audit-export-signature`.
- `test_migrations.py`: `test_0034_goes_down_and_up_and_takes_the_export_keys_with_it`. As the owner, insert a key row and a `vault_openings` row of the new kind. `command.downgrade(_config(), "0033")`, then check that the table is gone and the opening is deleted. `upgrade_to_head()`, then check that the table is back and empty.

**Run and expect the failure**: `megoocolab-runner services run test -- uv run pytest -q tests/security/test_db_privileges.py tests/test_migrations.py` fails on the grants and the table.

**Implement.** Then run these:
- The same pytest command.
- `megoocolab-runner services run migrate -- sh -c 'uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head'`.
- `megoocolab-runner services run migrate -- sh -c 'uv run alembic upgrade head && uv run alembic check'`, which must report no new operations.
- `uv run pytest` of `tests/vault/test_vault_crypto.py` through the same runner, in case `PURPOSES` is pinned there.

**Commit**: `feat(vault): a table holds the audit export signing key, sealed, with its public half readable by the API`

### 4. The executor makes the signing key at its start

**Files**
- New: `backend/app/vault/export_key.py`, with the contract above.
- Modified: `backend/app/executor/audit.py`, which gains `EXPORT_KEY_CREATED = "audit.export_key_created"` and `export_key_created(row_id: UUID, fp: str) -> Event` (actor `EXECUTOR`, target `audit_export_key`, `result_detail={"key_id": str(row_id), "fingerprint": fp}`).
- Modified: `backend/app/executor/__main__.py`. After the commands key is held, add `outcome, fp = await export_key.ensure(SessionLocal)` and `logger.info("The audit export signing key %s: %s.", fp, outcome)`. Update the module docstring.
- New test: `backend/tests/vault/test_export_key.py`.

**Tests first.** Use the `executor` and `executor_sessions` fixtures, plus an `autouse` fixture that deletes `audit_export_keys` as the owner.
- `test_ensure_makes_the_key_once_and_records_its_event`:
  - The first call gives `CREATED` and a `SHA256:` fingerprint.
  - The second call gives `PRESENT` and the same fingerprint.
  - There is exactly one row, and its `public_key` is 32 bytes.
  - `events("audit.export_key_created")` (from `auth_helpers`) has one event with `actor_name == "executor"` and the matching `key_id` and `fingerprint`.
- `test_the_sealed_blob_opens_only_as_this_purpose_and_row`: `crypto.open_blob(load_key_file(), "audit-export-key", str(row.id), row.sealed)` gives 32 bytes. Opening it bound to another ID raises `ValueUndecryptable`.
- `test_sign_signs_with_the_active_key`: `Ed25519PublicKey.from_public_bytes(row.public_key).verify(sign(row, key, b"x"), b"x")` passes.
- `test_the_newest_key_is_active_and_every_key_is_listed`: store two keys, with the owner backdating the first `created_at`. `active` and `active_public` (through an API-role `SessionLocal`) give the newer key. `public_keys` gives both.
- `test_active_public_reads_only_the_granted_columns`: call it through `app.core.db.SessionLocal`, which is the API role. It must not raise.

**Run and expect the failure**: `megoocolab-runner services run test -- uv run pytest -q tests/vault/test_export_key.py` fails on the import.

**Implement.** `ensure` mirrors `platform_key.ensure_commands_key`: read the active key and return `PRESENT` when one exists; otherwise generate, `store`, record the event (`record` last), commit and return `CREATED`. Then run the same command, adding `tests/executor/test_executor_basis.py` as a smoke test of the start's imports.

**Commit**: `feat(vault): the executor makes an Ed25519 key for signing audit exports at its first start`

### 5. The vault door signs an export manifest for the backend

**Files**
- Modified: `backend/app/executor/openings.py`:
  - Add `SIGNATURE = "audit-export-signature"` and add it to `ALLOWED["backend"]`.
  - Add `async def sign_export(self, caller: str, data: bytes) -> tuple[UUID, bytes]`, as described in the Vault door contract. Log `vault door: <caller> audit-export-signature signed`; never log bytes.
- Modified: `backend/app/executor/vault_door.py`:
  - Models `SignatureAsked{manifest: str = Field(max_length=87384)}` and `Signed{key_id: UUID; signature: str}`, both `extra="forbid"`.
  - Route `POST /internal/signatures/audit-export`: `openings.require(request, caller, SIGNATURE)`; base64 decode with `validate=True`, answering 422 `not_a_manifest` on `binascii.Error`; `sign_export`; answer with the base64 signature. Map `OpeningFailed` to `HTTPException` as the other routes do.
  - Update the module docstring.
- Modified: `backend/tests/executor/test_vault_door.py` and `backend/tests/security/test_audit_coverage.py`. The route-set test is renamed `test_the_vault_door_has_exactly_its_twelve_routes` and its set gains the new route.

**Tests first** in `test_vault_door.py`, with a fixture `export_key_row` that runs `export_key.ensure(executor_sessions)` and returns `active`. A helper builds a valid manifest with `manifest.Manifest(...)` whose `key.id` is the row's ID.
- `test_the_allow_list`: `ALLOWED["backend"]` now includes `"audit-export-signature"`.
- `test_the_backend_gets_a_manifest_signed_and_the_opening_recorded`: the answer is 200, the signature verifies with the row's public key over the exact bytes sent, and `opening_rows()` is `[("audit-export-signature", row.id, "backend")]`.
- `test_every_other_caller_is_refused_a_signature`, parametrised over collector, logs, gateway and agent: 403 `not_allowed`, a `vault.access_denied` event, and no opening.
- `test_bytes_that_are_not_a_manifest_of_this_format_are_refused`, parametrised: `b"hello"`, a JSON array, another `format`, 64 KiB + 1, and bad base64. Each gives 422 `not_a_manifest` and no opening.
- `test_a_manifest_naming_another_key_is_refused`: 409 `not_the_active_key`.
- `test_no_key_gives_404`.
- `test_no_log_record_holds_the_manifest_or_the_signature`: the `caplog` text holds neither the base64 manifest nor the signature.

**Run and expect the failure**: `megoocolab-runner services run test -- uv run pytest -q tests/executor/test_vault_door.py tests/security/test_audit_coverage.py` fails with 404 on the route and the route-count test failing.

**Implement.** Then run the same command and expect it to pass.

**Commit**: `feat(executor): the vault door signs an audit export manifest for the backend, and records each signature`

### 6. The backend's door client asks for a signature, and tests have a signing key

**Files**
- Modified: `backend/app/vault/door.py`, which gains this method:

```python
async def sign_export(self, manifest: bytes) -> tuple[UUID, bytes]:
    """The executor's signature of an audit export manifest's exact bytes, and the ID of the key that made it."""
    kind = "audit-export-signature"
    answer = await self._ask(kind, {"manifest": base64.b64encode(manifest).decode()},
                             path="/internal/signatures/audit-export")
    try:
        key_id = UUID(_text(answer, kind, "key_id"))
        signature = base64.b64decode(_text(answer, kind, "signature"), validate=True)
    except (ValueError, binascii.Error):
        raise _unreadable(kind) from None
    if len(signature) != 64:
        raise _unreadable(kind)
    return key_id, signature
```

- Modified: `backend/tests/conftest.py`. The `vault_door` fixture also does the following:
  - As the owner, `DELETE FROM audit_export_keys`.
  - Through `executor_sessions`, `await export_key.store(session, Ed25519PrivateKey.generate())`, then commit.
  - This records no event, so tests that count events stay unchanged. Add a comment saying so.
  - Mention the export key in its docstring.
- Modified: `backend/tests/vault/test_vault_door_client.py`.

**Tests first** in `test_vault_door_client.py`:
- `test_sign_export_returns_the_key_and_a_signature_that_verifies` (`vault_door` fixture): build a manifest naming the stored active key (read with `export_key.active_public(SessionLocal())`), call `door().sign_export(raw)`, and verify the result with the stored public key.
- `test_sign_export_errors_are_vault_errors`: a refusing door gives `VaultUnavailable`; a `MockTransport` answering `{"key_id": "x", "signature": "AA=="}` gives `VaultUnavailable`; one answering 404 gives `OpeningNotFound`.

**Run and expect the failure**: `megoocolab-runner services run test -- uv run pytest -q tests/vault/test_vault_door_client.py` fails with `AttributeError: sign_export`.

**Implement.** Then run the same command, plus `tests/audit/test_events_api.py` and `tests/security/test_canary.py::test_every_kind_is_stored_as_a_sealed_blob`, to check that the fixture change breaks no other suite.

**Commit**: `feat(vault): the backend asks the vault door to sign an export manifest`

### 7. Export settings, and reading the filtered events oldest first up to a head

**Files**
- Modified: `backend/app/core/config.py`, with the two settings and `audit_export_max_bytes()` from the contract, placed beside `file_transfer_max_mb`.
- Modified: `backend/app/audit/reading.py`, with the two functions below.
- Modified tests: `backend/tests/audit/test_reading.py` and `backend/tests/test_settings.py`.

```python
EXPORT_BATCH = 1000

async def count(db, access: Access, f: Filters, up_to: int, *, now: datetime) -> int:
    """How many events the reader may see that the filters find, numbered up to `up_to`."""

async def ascending(db, access: Access, f: Filters, up_to: int, *, now: datetime,
                    batch: int = EXPORT_BATCH) -> AsyncIterator[list[AuditEvent]]:
    """The events the reader may see that the filters find, numbered up to `up_to`, oldest first, in batches. Times
    never decrease along the chain, so seq order is (time, seq) order. Each batch is expunged from the session once
    the caller has taken it, so a large export does not keep every row in memory."""
    where = [scope(access), *conditions(f, now), AuditEvent.seq <= up_to]
    after = 0
    while True:
        query = select(AuditEvent).where(*where, AuditEvent.seq > after).order_by(AuditEvent.seq).limit(batch)
        rows = list((await db.execute(query)).scalars())
        if not rows:
            return
        yield rows
        for row in rows:
            db.expunge(row)
        after = rows[-1].seq
        if len(rows) < batch:
            return
```

**Tests first**
- `test_settings.py`: the defaults are 100000 and 512, and `audit_export_max_bytes() == 512 * 1024 * 1024`.
- `test_reading.py`, using `put_event` and the `platform` and `admin` access helpers already in `audit_helpers`:
  - `test_ascending_reads_oldest_first_in_batches_up_to_the_head`: 5 events, `batch=2`, `up_to` = the fourth event's seq; the batches give seqs `[1,2],[3,4]`.
  - `test_ascending_applies_the_filters_and_the_scope`: an `action` filter, and an Admin's scope.
  - `test_count_matches_ascending`.

**Run and expect the failure**: `megoocolab-runner services run test -- uv run pytest -q tests/audit/test_reading.py tests/test_settings.py`.

**Implement.** Then run the same command and expect it to pass.

**Commit**: `feat(audit): the filtered events can be read oldest first up to the chain's head, for exports`

### 8. POST /api/audit/exports builds, signs and records a package

**Files**
- New: `backend/app/audit/exports.py`, with `export()` only. Its outline and code are in "Step 8 code" below.
- Modified:
  - `backend/app/audit/actions.py`: `AUDIT_EXPORTED = "audit.exported"` and `AUDIT_EXPORT_VERIFIED = "audit.export_verified"`.
  - `backend/app/audit/schemas.py`: `ExportIn`.
  - `backend/app/audit/router.py`: the `create_export` route from the contract.
- New test: `backend/tests/audit/test_exports_api.py`.

**Tests first.** Use the `api` and `clock` fixtures and `signed_in(api, clock, "auditor@example.com", "auditor")`. Helpers:
- `unzip(response) -> dict[str, bytes]`.
- `rows_of(files)`: `export_format.read_rows` over the events file.

Tests:
- `test_an_auditor_exports_the_filtered_events_as_csv_and_as_jsonl` (parametrised over format):
  - The answer is 200, `content-type: application/zip`, and the `Content-Disposition` filename matches `audit-export-\d{8}T\d{6}Z-[0-9a-f]{8}\.zip`.
  - The zip members are exactly the events file, `manifest.json`, `manifest.sig`, `public-key.pem` and `README.txt`.
  - The manifest's count, sha256, first, last and head are right, and `manifest.check(...)` with `public_keys` passes all five.
  - Events are oldest first, with seqs ascending.
- `test_the_fixed_actor_type_and_filters_select_the_events`: `?actor_type=agent&action=…` gives only those.
- `test_a_relative_range_is_resolved_in_the_manifest`: `range=7d` gives `filters.range == "custom"`, `since` = exported_at − 7 days, and `until == exported_at`.
- `test_events_written_during_the_build_stay_out`: monkeypatch `reading.ascending` to wrap the original and `put_event` before its first batch. The new event's seq is above `chain.head.seq` and is absent from the file.
- `test_an_export_with_no_events_is_signed`.
- `test_more_than_the_limit_is_refused_and_nothing_is_recorded`: set `get_settings().audit_export_max_events` to 2 via monkeypatch with 3 events. The answer is 422 `export_too_large`, and `events("audit.exported") == []`.
- `test_audit_exported_holds_its_detail_and_no_search_is_recorded`: one `audit.exported` event, with target `audit_export/<manifest export_id>`, `result_detail` keys as in the contract, `key_id`, and `events("audit.searched") == []`.
- `test_a_secret_like_reason_and_search_text_are_masked`: reason `"token ghp_" + 36 letters`, and `q` the same token. Neither the manifest nor the event holds the token.
- `test_signing_unavailable_records_nothing`, parametrised:
  - `use_door(refusing_door())`.
  - No key row (delete as the owner).
  - A stand-in door whose `sign_export` returns another key's signature.
  - Each gives 503 `signing_unavailable` and no `audit.exported`.
- `test_the_temporary_folder_is_removed_after_the_answer_and_after_a_refusal`: monkeypatch `tempfile.tempdir` to a `tmp_path` subfolder; after either answer it is empty.
- `test_others_than_the_owner_and_auditors_are_refused_with_access_denied`: an Operator gets 403 and an `access.denied` event.
- `test_a_reason_over_500_characters_is_refused`: 422.

**Run and expect the failure**: `megoocolab-runner services run test -- uv run pytest -q tests/audit/test_exports_api.py tests/security/test_audit_coverage.py tests/security/test_permission_coverage.py` fails with 404 or 405.

**Implement** using "Step 8 code". Then run the same command and expect it to pass.

**Commit**: `feat(audit): an Owner or Auditor exports the events a search finds as a signed package`

### 9. GET /api/audit/export-key shows the signing key

**Files**
- Modified: `backend/app/audit/schemas.py`, which gains `ExportKeyOut`.
- Modified: `backend/app/audit/router.py`:

```python
@router.get("/export-key", dependencies=[Depends(require_owner_or_auditor)])
async def read_export_key(db: DbSession) -> ExportKeyOut:
    """The active audit export signing key's public half, which anyone may hold. Not a search: nothing is recorded."""
    key = await export_key.active_public(db)
    if key is None:
        raise HTTPException(503, "signing_unavailable")
    return ExportKeyOut(id=str(key.id), algorithm="ed25519", fingerprint=export_key.fingerprint(key.public_key),
                        public_key_pem=export_key.public_pem(key.public_key), created_at=key.created_at)
```

- Modified test: `backend/tests/audit/test_exports_api.py`.

**Tests first**
- `test_the_signing_key_is_shown_with_its_fingerprint_and_pem`: `load_pem_public_key(pem)` gives the same raw bytes as the row, and the fingerprint is `"SHA256:"` + 64 hex.
- `test_no_key_answers_signing_unavailable`.
- `test_an_operator_cannot_read_the_signing_key`: 403.

**Run and expect the failure**: `megoocolab-runner services run test -- uv run pytest -q tests/audit/test_exports_api.py -k key`.

**Implement.** Then run the same command and expect it to pass.

**Commit**: `feat(audit): Owners and Auditors read the export signing key's fingerprint and public key`

### 10. POST /api/audit/exports/verify checks an uploaded package

**Files**
- Modified: `backend/app/audit/exports.py`, which gains `verify()`. The code is in "Step 10 code" below.
- Modified: `backend/app/audit/schemas.py`, which gains `CheckOut`, `ManifestOut` and `VerifyOut`.
- Modified: `backend/app/audit/router.py`:

```python
@router.post("/exports/verify",
             dependencies=[Depends(require_owner_or_auditor), audited(actions.AUDIT_EXPORT_VERIFIED)])
async def verify_export(request: Request, db: DbSession, user: CurrentUser) -> VerifyOut:
    return await exports.verify(db, request, user)
```

- New test: `backend/tests/audit/test_export_verify_api.py`.

**Tests first.** A helper `package(client, fmt="jsonl")` exports through the route from step 8 and returns the zip bytes. A helper `rezip(files: dict[str, bytes]) -> bytes` builds the zip that is sent. Tests:
- `test_a_package_passes_and_is_recorded`: 200, `ok` true, five checks all ok, and the manifest summary is returned. `audit.export_verified` has result `success`, target `audit_export/<id>`, and `checks` all true.
- `test_a_changed_file_fails_and_is_recorded_as_a_failure`: `ok` false, `file` crossed, result `failure`.
- `test_a_body_over_the_limit_is_413`: by `Content-Length`, and by a streamed body with no length (monkeypatch `audit_export_max_mb` to 1). Each gives `package_too_large` and no event.
- `test_what_is_not_an_export_is_refused_and_recorded`, parametrised:
  - Not a zip.
  - No `manifest.json`.
  - No `manifest.sig`.
  - No events file.
  - A manifest over 64 KiB.
  - A manifest of another format.
  - An events member whose real size exceeds the limit. Monkeypatch the limit small, then write a member larger than it with `ZipInfo.file_size` declaring less.
  - Each gives 422 `not_an_export` and one failed `audit.export_verified` with `{"refused": "not_an_export"}`.
- `test_an_unknown_key_fails_signature_and_runs_the_other_checks`: re-sign the manifest with a fresh local key and change `key.id` to a new UUID. `signature` fails with "does not know", and the other four pass.
- `test_the_packages_own_public_key_is_ignored`: replace `public-key.pem` with another key; the result still passes.
- `test_unreadable_rows_fail_count_range_and_hashes`.
- `test_an_operator_is_refused`: 403.

**Run and expect the failure**: `megoocolab-runner services run test -- uv run pytest -q tests/audit/test_export_verify_api.py tests/security/test_audit_coverage.py` fails with 404.

**Implement.** Then run the same command and expect it to pass.

**Commit**: `feat(audit): an Owner or Auditor verifies an export package in the app, and each check is recorded`

### 11. Done-when test and the security suites

**Files**
- New: `backend/tests/audit/test_export_done_when.py`.
- Modified: `backend/tests/security/test_audit_access.py` and `backend/tests/security/test_canary.py`.

**Done-when test** `test_an_export_verifies_against_its_manifest_and_a_tampered_one_fails`, parametrised over csv and jsonl, through the real in-process vault door:
- Seed 6 events with `put_event`, including a reason `=HYPERLINK("x")` and a `-rf` change.
- Export as an Auditor, verify the package, and get `ok` true.
- Then each tamper below is a sub-case, with the expected crossed checks:

| Tamper | Crossed checks |
|---|---|
| One byte of the events file changed | `file` |
| A row removed, events file only | `file`, `count`, `range`, `hashes` |
| Two rows reordered | `file`, `range`, `hashes` |
| The manifest's count changed to match a removed row, the signature kept | `signature` |
| The signature swapped for another manifest's | `signature` |
| Signed by another key, with a new key ID | `signature` ("does not know") |

- Every tampered verify answers `ok` false.
- The CSV export's `-rf` and `=HYPERLINK` cells start with `'`, and the JSON Lines file holds them exactly.

**Security suites**
- `test_audit_access.py`: add `test_only_the_owner_and_auditors_export_verify_or_read_the_signing_key`, parametrised over `ROLES` with the `world` fixture.
  - For roles outside `PLATFORM`: `POST /api/audit/exports` with `WIDE` filters gives 403, `POST /api/audit/exports/verify` gives 403, `GET /api/audit/export-key` gives 403.
  - For `PLATFORM` roles: the export's rows equal every seeded seq in `world.visible`, plus the seqs recorded since (the suite's own searches and sign-ins). That is, `rows ⊇ set(world.visible)`.
- `test_canary.py`: add `test_no_secret_like_reason_leaks_through_an_export`.
  - A `Canary("github-token", b"ghp_" + os.urandom(18).hex().encode())` is used as the export reason, and as `q`.
  - Export, unzip, and assert the canary is in neither `manifest.json` nor the events file.
  - `assert_nowhere([canary], seen, [tables, audit_events, log_records])`, importing the places from `canary.py`.
  - Owner client via `signed_in`, with `seen.watch(client)` as the other tests do.

**Run and expect the failure.** Write the tests, then run them before any fix. Any failure is a real bug to fix in `exports.py`:

```
megoocolab-runner services run test -- uv run pytest -q tests/audit/test_export_done_when.py tests/security/test_audit_access.py tests/security/test_canary.py -k "export"
```

Then run `make test-security`, which uses `-n auto`.

**Commit**: `test(audit): an exported package verifies, and each kind of tamper fails by name`

### 12. Stack test: a real export checked with sha256sum and openssl

**Files**
- Modified: `backend/tests/test_stack.py`.

**Test** `test_an_export_verifies_with_sha256sum_and_openssl(owner, tmp_path)`:
- Skip unless `shutil.which("openssl")` exists and `openssl version` reports 3 or later, and `sha256sum` exists.
- `owner.post("/api/audit/exports", params={"range": "7d"}, json={"format": "jsonl", "reason": None}, timeout=60)` gives 200.
- Extract the zip to `tmp_path`.
- `owner.get("/api/audit/export-key")` gives the PEM; write it to `tmp_path / "platform-key.pem"`.
- `subprocess.run(["sha256sum", "events.jsonl"], cwd=tmp_path)`: its first field equals the manifest's `events.sha256`.
- `subprocess.run(["openssl", "pkeyutl", "-verify", "-pubin", "-inkey", "platform-key.pem", "-rawin", "-in", "manifest.json", "-sigfile", "manifest.sig"], cwd=tmp_path)` gives returncode 0.
- Flip one byte of `manifest.json` and run it again: returncode is not 0.
- POST the untouched zip to `/api/audit/exports/verify` with `content=bytes`: `ok` is true.

The stack's executor makes the key at its start, so no setup is needed.

**Run**: `megoocolab-runner services run stack -- uv run pytest -m stack tests/test_stack.py -k export`. It fails before the stack image holds steps 3 to 10. After they are in, it passes.

**Commit**: `test(stack): a real export verifies with sha256sum and openssl through Caddy`

### 13. Frontend API: download a package, upload one, read the key

**Files**
- Modified: `frontend/src/lib/api.ts`. Split the existing body into a private `send(path, options)` that returns the `Response`, and `refuse(response): Promise<never>`, which keeps today's ApiError and sign-in redirect behaviour. Then:
  - `apiFetch` gains `raw?: Blob`. When it is set, the Blob is sent as the body with `content-type: application/octet-stream`, and POST is the default method.
  - New export:

```ts
/** Calls `/api${path}` and returns its body as a Blob with the file name of its Content-Disposition. */
export async function apiDownload(path: string, options: { method?: string; body?: unknown } = {}):
  Promise<{ blob: Blob; name: string | null }>
```

  `name` is read from `filename*=UTF-8''…` (decoded) or else `filename="…"`.
- New: `frontend/src/lib/save-blob.ts`, with `saveBlob(blob: Blob, name: string): void`: an anchor with the object URL, then `click()`, then revoke after `REVOKE_AFTER_MS = 10_000`, as in `log-pane.tsx`.
- Modified: `frontend/src/lib/audit/api.ts`:
  - Types `ExportFormat`, `ExportCheck`, `ExportManifest`, `VerifyResult` and `ExportKey`, matching the backend schemas.
  - `exportEvents(q: URLSearchParams, body: { format: ExportFormat; reason: string | null })` calls `apiDownload("/audit/exports?" + q, { body })` and returns `{ blob, name: name ?? "audit-export.zip" }`.
  - `verifyExport(file: Blob)` calls `apiFetch("/audit/exports/verify", { raw: file })`.
  - `readExportKey()`.
- Modified: `frontend/src/lib/auth/messages.ts`, with these messages:

| Refusal | Message |
|---|---|
| `export_too_large` | "This search finds more than 100,000 events. Narrow the filters and export again." |
| `signing_unavailable` | "The export cannot be signed right now: the executor is not answering. Try again in a moment." |
| `package_too_large` | "This file is larger than an export can be." |
| `not_an_export` | "This file is not an audit export: it lacks its manifest, its signature or its events file." |

**Tests first**
- `frontend/src/lib/__tests__/api.test.ts`:
  - `apiDownload` returns the Blob and both filename forms.
  - It throws `ApiError` on a 422 JSON body.
  - `raw` sends the Blob with the octet-stream header.
- New `frontend/src/lib/__tests__/save-blob.test.ts`.

**Run and expect the failure**: `cd frontend && npx vitest run src/lib/__tests__/api.test.ts src/lib/__tests__/save-blob.test.ts`.

**Implement.** Then run the same command, plus `npx tsc --noEmit` and `npx eslint src/lib/api.ts src/lib/save-blob.ts src/lib/audit/api.ts src/lib/auth/messages.ts src/lib/__tests__/api.test.ts src/lib/__tests__/save-blob.test.ts`.

**Commit**: `feat(audit): the browser can download an export package, upload one and read the signing key`

### 14. Export menu and Signing key dialog, wherever the timeline shows

**Files**
- New: `frontend/src/components/audit/export-menu.tsx`, `signing-key-dialog.tsx`, and their tests in `components/audit/__tests__/`.
- Modified: `frontend/src/components/audit/event-timeline.tsx` and its test.

**ExportMenu** `({ query }: { query: () => URLSearchParams })`:
- The trigger is an outline `Button` "Export" with the lucide `Download` icon.
- The `DropdownMenu` has these items: "Export these events…", "Verify an export…", "Signing key…".
- Each item opens its dialog. Step 14 wires `SigningKeyDialog` only. The other two items open placeholders that steps 15 and 16 replace; until then those items may render disabled.
- `query` is called when an export starts, so "Today" ends at that moment.

**SigningKeyDialog** `({ open, onOpenChange })`:
- On open it calls `readExportKey()`.
- It shows "Algorithm Ed25519", the fingerprint in `font-mono`, and "Made <date>".
- A "Download public key" button calls `saveBlob(new Blob([pem], { type: "application/x-pem-file" }), "megooitadmin-audit-export-key.pem")`.
- A short paragraph gives the README's openssl command.
- A refusal shows `messageFor(detail)` in a destructive `Alert`.

**EventTimeline**: inside `FilterBar`'s children, after the saved views menu, render this:

```tsx
{reader.role !== null && <ExportMenu query={() => apiQuery(filters, JSON.parse(fixedKey) as Partial<AuditFilters>)} />}
```

This puts the menu between the saved views menu and Refresh in all five places: Timeline, Human activity and AI activity, and the server and profile Audit tabs.

**Tests first** (vitest; mock `@/lib/audit/api` as `event-timeline.test.tsx` does):
- `event-timeline.test.tsx`:
  - The Export menu shows for role `owner` and for role `auditor`, and is absent for `null`.
  - With `basePath="/servers/s1"` and `fixed={{ actor_type: "agent" }}`, the menu shows, and the query passed holds `actor_type=agent`.
- `export-menu.test.tsx`: the three items, in order.
- `signing-key-dialog.test.tsx`:
  - The fingerprint and date are shown.
  - The download calls `saveBlob` with the PEM (mock `@/lib/save-blob`).
  - 503 shows the `signing_unavailable` message.

**Run and expect the failure**: `cd frontend && npx vitest run src/components/audit/__tests__/event-timeline.test.tsx src/components/audit/__tests__/export-menu.test.tsx src/components/audit/__tests__/signing-key-dialog.test.tsx`.

**Implement.** Then run the same command, plus `npx tsc --noEmit` and `npx eslint` on the changed files.

**Commit**: `feat(audit): Owners and Auditors get an Export menu and the signing key on every event timeline`

### 15. Export dialog

**Files**
- New: `frontend/src/components/audit/export-dialog.tsx` and its test.
- Modified: `export-menu.tsx`, so that "Export these events…" opens this dialog.

**ExportDialog** `({ open, onOpenChange, query }: { …; query: () => URLSearchParams })`:
- A `RadioGroup` "Format" with "CSV" (`csv`) and "JSON Lines" (`jsonl`, selected by default).
- An optional "Reason" `<textarea>` with `maxLength={500}`, styled like `Input`.
- The note: "The export holds the events these filters find, oldest first, at most 100,000. A larger search is refused: narrow the filters."
- The states:

| State | What it shows |
|---|---|
| idle | An "Export" button |
| preparing | The button is disabled and reads "Preparing the export…" |
| done | `saveBlob(blob, name)` is called once, then "Saved <name>." and a Close button |
| refused | A destructive `Alert` with `messageFor(detail)`, for `export_too_large`, `signing_unavailable`, `audit_busy` and `bad_range`; Export stays available |

- It calls `exportEvents(query(), { format, reason: reason.trim() || null })`.
- Reopening resets the state.

**Tests first** in `export-dialog.test.tsx`:
- Choosing CSV and typing a reason calls `exportEvents` with the query and `{format: "csv", reason: "…"}`.
- An empty reason is sent as null.
- The preparing state shows while the promise is pending.
- Done calls `saveBlob` with the name.
- Each refusal shows its message.

**Run and expect the failure**: `cd frontend && npx vitest run src/components/audit/__tests__/export-dialog.test.tsx src/components/audit/__tests__/export-menu.test.tsx`.

**Implement.** Then run the same command, plus tsc and eslint on the changed files.

**Commit**: `feat(audit): the Export dialog downloads the filtered events as a signed package`

### 16. Verify dialog

**Files**
- New: `frontend/src/components/audit/verify-export-dialog.tsx` and its test.
- Modified: `export-menu.tsx`, so that "Verify an export…" opens this dialog.

**VerifyExportDialog** `({ open, onOpenChange })`:
- A file input (`accept=".zip,application/zip"`, label "Export package") and a "Verify" button, disabled until a file is chosen.
- The button calls `verifyExport(file)`.
- The result shows a headline: "This export is complete and unchanged." when `ok`, else "This export does not match its manifest."
- Then all five checks, in order, each with a green `CheckIcon` or a pink `XIcon`, its label and its `detail`:

| Check | Label |
|---|---|
| `signature` | "Signature" |
| `file` | "Events file" |
| `count` | "Number of events" |
| `range` | "First and last event" |
| `hashes` | "Every event's hash" |

- When `signature` failed, a warning `Alert` says: "The manifest is not signed by this platform's key: what it states below cannot be trusted."
- The manifest summary, when present, shows:
  - Exported by `<name>` at `<exported_at>`.
  - The reason.
  - The count.
  - The chain range "events #first to #last, chain head #head".
  - The filters as `key: value`. A person, server or group ID is shown with today's name from `readOptions()` when it still exists, and otherwise as the ID.
- All manifest text is rendered as text, never as HTML.
- A refusal (`not_an_export`, `package_too_large`, `forbidden`) shows `messageFor(detail)`.
- Choosing another file clears the result.

**Tests first** in `verify-export-dialog.test.tsx`:
- Empty state: the button is disabled.
- A pass shows five ticks and the headline.
- Each single failed check shows its cross and detail.
- A failed signature shows the untrusted warning.
- A filter server ID is shown by its name from options, and an unknown ID as the ID.
- A `not_an_export` refusal shows its message.

**Run and expect the failure**: `cd frontend && npx vitest run src/components/audit/__tests__/verify-export-dialog.test.tsx src/components/audit/__tests__/export-menu.test.tsx`.

**Implement.** Then run the same command, plus tsc and eslint on the changed files.

**Commit**: `feat(audit): the Verify dialog checks an export package and shows each of the five checks`

## Step 8 code: `exports.export`

```python
"""Audit exports: a package of the events a search finds, signed by the executor, and the check of one uploaded."""

async def export(db, request, user, access, f: reading.Filters, body: ExportIn) -> Package:
    settings = get_settings()
    now = datetime.now(UTC)
    now = now.replace(microsecond=now.microsecond // 1000 * 1000)
    since, until = reading.window(f, now)
    fixed = f.model_copy(update={"range": "custom", "since": since, "until": until or now})
    masked_q = secret_scan.mask(f.q)[0] if f.q else None
    reason = secret_scan.mask(body.reason)[0] if body.reason else None
    key = await export_key.active_public(db)
    if key is None:
        raise HTTPException(503, "signing_unavailable")
    head = (await db.execute(select(AuditChainHead).where(AuditChainHead.id == 1)
                             .execution_options(populate_existing=True))).scalar_one()
    if await reading.count(db, access, fixed, head.seq, now=now) > settings.audit_export_max_events:
        raise HTTPException(422, "export_too_large")
    folder = Path(tempfile.mkdtemp(prefix="audit-export-"))
    try:
        # write the events file batch by batch from reading.ascending: csv.writer or json_line; keep count, first,
        # last, and a hashlib.sha256() updated with each event.hash; after each batch, file.tell() > max bytes ->
        # HTTPException(422, "export_too_large")
        # file_sha256 = sha256 of the closed file, read in 1 MiB chunks
        # filters = fixed.model_dump(by_alias=True, exclude_none=True, mode="json"), with since and until replaced by
        #   chain.time_text(...) and q set to masked_q when present
        # m = Manifest(format=FORMAT, export_id=uuid4(), exported_at=time_text(now),
        #   exported_by=ExportedBy(id=str(user.id), name=user.name), reason=reason, filters=filters,
        #   events=EventsPart(...), chain=ChainPart(head=..., first=..., last=..., hashes_sha256=digest.hexdigest()),
        #   key=KeyPart(id=key.id, algorithm="ed25519", fingerprint=export_key.fingerprint(key.public_key)))
        raw = manifest_bytes(m)
        try:
            key_id, signature = await door().sign_export(raw)
        except VaultError:
            raise HTTPException(503, "signing_unavailable") from None
        if key_id != key.id or not _holds(key.public_key, signature, raw):
            raise HTTPException(503, "signing_unavailable")
        name = package_name(m.export_id, now)
        await asyncio.to_thread(_zip, folder / name, events_path, m.events.file, raw, signature,
                                export_key.public_pem(key.public_key), readme(m.events.file))
        try:
            await record(db, Event(action=AUDIT_EXPORTED, actor=actor_of(user),
                                   target=Target(type="audit_export", id=str(m.export_id)), reason=reason,
                                   source=source_of(request, auth_method="password", mfa=True),
                                   result_detail={...as in the contract...}))
        except AuditChainBusy as exc:
            raise HTTPException(503, "audit_busy") from exc
        # A failed commit means no answer is sent, so the folder goes with the rollback.
        event.listen(db.sync_session, "after_soft_rollback",
                     lambda *_: shutil.rmtree(folder, ignore_errors=True), once=True)
        return Package(folder=folder, path=folder / name, name=name)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
```

- `_holds` verifies with `Ed25519PublicKey.from_public_bytes` and returns False on `InvalidSignature`.
- `_zip` writes the zip with `ZIP_DEFLATED` in this order: the events file (`write(events_path, arcname)`), `manifest.json`, `manifest.sig`, `public-key.pem`, `README.txt`.
- `Package` is a frozen dataclass `(folder: Path, path: Path, name: str)`.
- The route is `create_export(body: ExportIn, request: Request, db: DbSession, user: CurrentUser, access: CurrentAccess, f: EventFilters) -> FileResponse`.

## Step 10 code: `exports.verify`

```python
class NotAnExport(Exception):
    def __init__(self, export_id: UUID | None = None): self.export_id = export_id

async def verify(db, request, user) -> VerifyOut:
    limit = get_settings().audit_export_max_bytes()
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > limit:
        raise HTTPException(413, "package_too_large")
    # The sign-in lookup may have moved last_seen_at: commit it, so the body's stream holds no row lock.
    await db.commit()
    folder = Path(tempfile.mkdtemp(prefix="audit-verify-"))
    try:
        # stream request.stream() into folder / "package.zip", counting; over the limit -> 413 package_too_large
        try:
            read = await asyncio.to_thread(_read_package, folder, limit)
        except NotAnExport as refused:
            await record_alone(_verified_event(request, user, refused.export_id, Result.FAILURE,
                                               {"refused": "not_an_export"}))
            raise HTTPException(422, "not_an_export") from None
        keys = await export_key.public_keys(db)
        checks = manifest.check(read.manifest, read.manifest_raw, read.signature, keys, read.file_sha256, read.rows)
        ok = all(c.ok for c in checks)
        await record(db, _verified_event(request, user, read.manifest.export_id,
                                         Result.SUCCESS if ok else Result.FAILURE,
                                         {"checks": {c.name: c.ok for c in checks}, "key_id": str(read.manifest.key.id)}))
        return VerifyOut(ok=ok, checks=[CheckOut(**asdict(c)) for c in checks],
                         manifest=ManifestOut.model_validate(read.manifest.model_dump(mode="json")))
    finally:
        shutil.rmtree(folder, ignore_errors=True)
```

`_read_package(folder, limit) -> Read` runs synchronously in a thread:
- `zipfile.ZipFile` raising `BadZipFile` → `NotAnExport()`.
- `manifest.json` and `manifest.sig` must be present.
- The manifest member is read with `.open().read(MAX_MANIFEST + 1)`; over the size → `NotAnExport`. `parse` raising `NotAManifest` → `NotAnExport`.
- The signature member is read with a 1 KiB cap. The events member named by `m.events.file` must be present, else `NotAnExport(m.export_id)`.
- The events member is copied in 1 MiB chunks into `folder / "events"` while hashing. Real bytes beyond `limit`, whatever the zip declares, give `NotAnExport(m.export_id)`.
- `rows = read_rows(m.events.format, file)`, with `Unreadable` giving `None`.
- `public-key.pem` is never read.
- `Read` is a dataclass `(manifest, manifest_raw, signature, file_sha256, rows)`.
- `_verified_event` builds `Event(action=AUDIT_EXPORT_VERIFIED, actor=actor_of(user), target=Target(type="audit_export", id=str(export_id)) if export_id else None, result=…, result_detail=…, source=source_of(request, auth_method="password", mfa=True))`.

## Requirements traced to steps

| Requirement | Steps |
|---|---|
| CSV or JSON Lines, oldest first, formula cells neutralised | 1, 7, 8 |
| Manifest fields, hash-chain range and digest, signature as a plain file | 2, 8 |
| Executor signs with its own Ed25519 key; `audit.export_key_created`; the opening is recorded | 3, 4, 5, 6 |
| Owner and Auditors only | 8, 9, 10, 11, 14 |
| Limits: 100,000 events, 512 MiB, 64 KiB manifest | 7, 8, 10 |
| `audit.exported` and `audit.export_verified`; no `audit.searched` on an export; nothing recorded on refusals | 8, 10 |
| Verify in the app: five checks, unknown key, the package's own key ignored | 2, 10, 16 |
| Verify with standard tools: README, `public-key.pem`, stack test | 2, 8, 12 |
| Menu in five places, three dialogs | 14, 15, 16 |
| Done when: an export verifies and a tampered one fails | 11 |
| Security suites: privileges, coverage, access, canary; migration down and up, `alembic check` | 3, 5, 8, 10, 11 |

## Final verification

From `backend/`:
- `megoocolab-runner services run test -- uv run pytest -q -n auto`
- `megoocolab-runner services run image -- uv run pytest -m docker`
- `megoocolab-runner services run stack -- uv run pytest -m stack`
- `make test-security`
- `megoocolab-runner services run migrate -- sh -c 'uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head && uv run alembic check'`

From `frontend/`:
- `npx tsc --noEmit`
- `npm run lint`
- `npm test`
- `megoocolab-runner services run web -- npm run test:image`

From the repository root:
- `uv run --project backend pytest tools/release`
- `python tools/release/versions.py check`
