# MITA-52: Audit export with signed manifest

This design goes with mockup **v1** ("Audit export: Export menu, dialogs, package and verification v1"), accepted as drawn, its assumed parts included.

## Goal

An Owner or Auditor exports the events a search finds as one `.zip`: a CSV or JSON Lines events file, a manifest that states what the file holds and where it sits in the hash chain, and the executor's Ed25519 signature of that manifest. Anyone holding the package can prove it is complete and unchanged, in the app or with `openssl` and `sha256sum`, and a tampered package fails.

## Terms

| Term | Meaning | Avoid |
|---|---|---|
| **Export** | One download of the events a search finds, as an events file with its manifest. | dump, report |
| **Events file** | `events.csv` or `events.jsonl`: the exported events, oldest first. | data file |
| **Manifest** | `manifest.json`: who exported, when, the filters, the number of events, the events file's SHA-256 and the hash-chain range. | receipt, metadata |
| **Hash-chain range** | In the manifest: the chain's head when the export was made, the first and last exported event (number and hash), and one digest over every exported event's hash in order. | — |
| **Signing key** | The Ed25519 key whose signature on the manifest proves the platform made it. | master key (that is the vault's) |
| **Package** | The one `.zip` a person downloads: events file, `manifest.json`, `manifest.sig`, `public-key.pem`, `README.txt`. | bundle, archive |
| **Verify (an export)** | Check a package against its manifest. | validate; "Verify" alone on the chain is MITA-74's button |
| **Scope**, **Event**, **View**, **Audit tab**, **Search** | As in MITA-51. | — |

## Decisions

### Locked decisions

**1. The executor signs the manifest with its own Ed25519 key.**

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **Executor signs with its own Ed25519 key** | good | good | mixed | good |
| Backend signs, key opened through the vault door | good | mixed | poor | good |
| HMAC with a new environment secret | mixed | mixed | mixed | good |
| Reuse the platform's SSH key | good | poor | poor | good |

Weakest axis: risk. An export needs the executor running, so it could break while the executor is down (the export answers "try again" and nothing is lost). Rejected: *backend signs* puts the private key in the API's memory, where a compromise copies it and forges manifests forever; *HMAC* lets only the platform check a manifest, and whoever can check can forge; *the SSH key* makes one key serve two purposes, so replacing either breaks the other.

**2. Only the Owner and Auditors export.**

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **Owner and Auditors only** | mixed | good | good | good |
| Owner, Auditors and group Admins | good | mixed | mixed | good |
| Everyone, within their scope | good | mixed | poor | good |

Weakest axis: UX. An Admin who wants their group's events as a file asks an Auditor. Rejected: both wider options make "complete" true only inside a reader's scope, so the manifest would need a scope note that a later reader can miss, and a signed file of one person's own activity can pass for proof about the whole log. With platform roles only, a manifest always means "every event of the log under these filters". This matches PRD §14.1 (Auditor: "the full audit trail, including exports").

**3. A package is verified in the app and with standard tools, so the signature is a plain file over the manifest's exact bytes.**

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **In the app, and with standard tools** | good | good | mixed | good |
| In the app only | good | mixed | mixed | good |
| With standard tools only | poor | mixed | good | good |
| In the app, and with our own command | mixed | good | mixed | good |

Weakest axis: risk. The app takes an uploaded zip from an Owner or Auditor, which could break on a huge or crafted file; size limits refuse it and nothing is stored. Rejected: *app only* cannot be checked by an outside auditor without the platform; *tools only* leaves the count and digest unchecked unless someone writes a script; *our own command* is one more tool to ship and keep in step with the format. This fixes the format: `manifest.sig` is the raw 64-byte signature of `manifest.json`, not a field inside it.

### Routine choices

- The person's answers: at most 100,000 events per export; the JSON events file is JSON Lines; CSV cells a spreadsheet would run as a formula are neutralised; the reason is optional; Export shows wherever the timeline shows (Timeline, Human activity, AI activity, both Audit tabs).
- Mockup items accepted as drawn: one **Export** menu between the saved views menu and Refresh with "Export these events…", "Verify an export…" and "Signing key…"; the file name `audit-export-<UTC time>-<first 8 of the export ID>.zip`; the manifest's field names; `public-key.pem` in the package for convenience; the Verify dialog lists all five checks, each with a tick or a cross; the Signing key dialog; events oldest first.
- One design, no follow-up tasks.
- The export is built whole in a temporary file before anything is sent: the manifest needs the finished file's hash, and `audit.exported` is recorded and committed before the answer goes out (MITA-51's rule for searches).
- A JSON line is the event in the form the chain hashes (`chain.document()`), plus its `hash`. No second shape of an event to maintain.
- An export with no events is allowed: it is a signed statement that the filters find nothing.
- An export does not also record `audit.searched`: `audit.exported` holds the filters.
- The key's creation is `audit.export_key_created`, under the existing `audit` prefix, so the catalog needs no change.
- The signing key gets its own table rather than a third purpose in `platform_ssh_keys`: it is not an SSH key and its public half is kept for as long as old exports exist.
- A refused export (too large, executor down) records no event: nothing left the platform. A refusal by role is already `access.denied`.

## Verified facts

- `verify_chain`, `document`, `canonical`, `event_hash` and `time_text` are in `backend/app/audit/chain.py`. Nothing exposes a chain check over HTTP: the Verify button and nightly check are MITA-74 (`docs/superpowers/specs/MITA-51-design.md`, Out of scope).
- The writer locks the one-row head and times never decrease along the chain (`backend/app/audit/writer.py`), so every event with `seq <= head.seq` is committed once the head is read, and (time, seq) order equals seq order.
- `reading.conditions(f, now)` builds every filter's condition and `reading.window` resolves a relative range; `filters_of` reads the filters from the query string (`backend/app/audit/reading.py`, `router.py`). Human and AI activity are the Timeline with `actor_type` fixed (`frontend/src/components/audit/audit-page.tsx`).
- The three event views and both Audit tabs are one component that receives the `reader` (`frontend/src/components/audit/event-timeline.tsx`); the filter bar takes children before Refresh (`filter-bar.tsx`).
- `require_owner_or_auditor` exists and records the refusal (`backend/app/access/deps.py`); it guards `GET /audit/agent-sessions`.
- `DbSession` commits before the response is sent (`backend/app/core/db.py`). The audit-coverage suite requires every POST route to declare `audited(...)` (`backend/app/audit/http.py`, `tests/security/test_audit_coverage.py`).
- The vault's master key has its private half on the executor only; any process seals with the public half (`backend/app/vault/sealing.py`, `core/config.py`). The executor makes its keys at start: `platform_key.ensure`, `ensure_commands_key` (`backend/app/executor/__main__.py`, `vault/platform_key.py`).
- The vault door is a FastAPI app on the executor; each caller has its own token, `ALLOWED` lists what each caller may ask, and each opening writes a `vault_openings` row whose `kind` has a CHECK (`backend/app/executor/vault_door.py`, `openings.py`, `vault_auth.py`, `vault/models.py`). The backend's client is `vault/door.py`. Sealing purposes are a fixed set (`vault/crypto.py: PURPOSES`).
- The API role reads only some columns of `platform_ssh_keys`, by column grants pinned in `backend/tests/security/test_db_privileges.py`.
- `cryptography>=50.0.2` is a backend dependency (`backend/pyproject.toml`). There is no multipart parser: uploads are read from `request.stream()` (`backend/app/remote/files_router.py`).
- The backend container has a writable `/tmp` (no `read_only`, no `tmpfs` on it in `docker-compose.yml`).
- The browser downloads generated content through a Blob and an object URL (`frontend/src/components/logs/log-pane.tsx`); `apiFetch` returns JSON only (`frontend/src/lib/api.ts`).
- The search text is masked by `secret_scan.mask` before it is recorded (`backend/app/audit/searches.py`).
- "The audit itself" is the category of the `audit` and `audit_view` prefixes (`backend/app/audit/catalog.py`).
- The latest migration is `0033_audit_page`.
- `openssl pkeyutl -verify -pubin -inkey <pem> -rawin -in <file> -sigfile <sig>` verifies an Ed25519 signature; `-rawin` is required on OpenSSL 3.0 to 3.4 and implied from 3.5 (OpenSSL's `openssl-pkeyutl` manual and its 3.5 change log, read through Context7).
- The PRD names the signed manifest and the audited export in §14.4, lists "exports, … integrity checks and their results" among audited things in §14.3, and does not say what signs the manifest.

## Architecture

**Flow of an export.** The backend reads the chain's head, then the events the filters find with `seq <= head.seq`, oldest first, in batches. It writes them to a temporary events file while hashing the file and the events' hashes, builds the manifest, and asks the executor's vault door to sign the manifest's bytes. It checks the signature with the public key, writes the package, records `audit.exported` (last, as the chain lock asks), commits and sends the `.zip`.

**Backend, `backend/app/audit/`**

| Module | Responsibility |
|---|---|
| `export_format.py` (new, pure) | An event into a CSV row or a JSON line; the CSV columns; neutralising formula cells; reading `(seq, hash)` back from each row of an events file. |
| `manifest.py` (new, pure) | The manifest and its bytes; the digest over event hashes; the five checks of a package against its manifest, given the public keys. |
| `exports.py` (new) | Builds a package (reads, writes, signs, records) and verifies an uploaded one (limits, zip reading, records). |
| `reading.py` | An ascending keyset read of the filtered events up to a head. |
| `router.py`, `schemas.py`, `actions.py` | The three routes and the new action names. |

**Vault and executor**

| Module | Change |
|---|---|
| `backend/app/vault/export_key.py` (new) | `ensure(sessions)`: makes the signing key at the executor's first start, seals it, records `audit.export_key_created`. `sign(session, master_key, data)`: opens the active key and signs. |
| `backend/app/vault/models.py`, `crypto.py` | `AuditExportKey`; sealing purpose `audit-export-key`; opening kind `audit-export-signature`. |
| `backend/app/executor/__main__.py` | Calls `export_key.ensure` after the commands key. |
| `backend/app/executor/vault_door.py`, `openings.py` | Route `POST /internal/signatures/audit-export`, allowed to the `backend` caller only; each signature writes a `vault_openings` row. |
| `backend/app/vault/door.py` | `sign_export(manifest: bytes) -> (key_id, signature)`. |

The executor signs only bytes that parse as a JSON object whose `format` is `megooitadmin.audit-export.v1` and that are at most 64 KiB, so the door cannot be used to sign anything else with this key.

**Frontend**

- `components/audit/export-menu.tsx` (the menu, shown when `reader.role !== null`), `export-dialog.tsx`, `verify-export-dialog.tsx`, `signing-key-dialog.tsx`.
- `lib/audit/api.ts`: `exportEvents` (a POST that returns a Blob and the file name), `verifyExport` (sends the file as the request body), `readExportKey`. `lib/api.ts` gains what a non-JSON answer and a raw body need.
- `event-timeline.tsx` passes the menu into the filter bar with the current filters, the fixed ones included. `lib/auth/messages.ts` gains the new refusals.

## Data and interfaces

**Migration `0034_audit_export`**

- Table `audit_export_keys`: `id` uuid, `public_key` bytea (32 raw bytes), `sealed` bytea, `created_at`. The executor's role gets SELECT and INSERT; the API role gets SELECT on `id`, `public_key`, `created_at` only. The newest row is the active key. Declared in the privilege suite.
- `vault_openings_kind_check` also allows `audit-export-signature`.

**Settings** (`core/config.py`): `audit_export_max_events` (default 100000) and `audit_export_max_mb` (default 512: the largest events file, and the largest uploaded package).

**Routes, prefix `/api/audit`, all for the Owner and Auditors**

| Route | Body | Answer | Records |
|---|---|---|---|
| `POST /exports?<the filters of /events>` | `{format: "csv" or "jsonl", reason: string or null}` (reason at most 500 characters) | the package, `application/zip`, with `Content-Disposition` | `audit.exported` |
| `POST /exports/verify` | the package's bytes | `{ok, checks: [{name, ok, detail}], manifest: {export_id, exported_at, exported_by, reason, filters, events, chain, key} or null}` | `audit.export_verified` |
| `GET /export-key` | — | `{id, algorithm, fingerprint, public_key_pem, created_at}` | — |

**Manifest** (`manifest.json`, UTF-8, keys sorted, indented; the signature covers these exact bytes)

```
format        "megooitadmin.audit-export.v1"
export_id     uuid
exported_at   UTC with milliseconds
exported_by   {id, name}
reason        text or null (masked by the secret scan)
filters       the filters set; since and until always as instants (a relative range is resolved,
              until = exported_at when open); q masked
events        {file, format, count, sha256}
chain         {head: {seq, hash}, first: {seq, hash} or null, last: {seq, hash} or null, hashes_sha256}
key           {id, algorithm: "ed25519", fingerprint}
```

`hashes_sha256` is the SHA-256 of every exported event's 32-byte hash, concatenated in file order. The fingerprint is `SHA256:` and the hex SHA-256 of the raw public key.

**Events file**

- CSV: a header and one row per event, columns `seq`, `time`, then the columns of `audit_log` in order (`actor_type` … `risk_class`), `prev_hash`, `hash`. JSON columns are compact JSON text, hashes are hex, a missing value is an empty cell. A cell that starts with `=`, `+`, `-`, `@`, a tab, a carriage return or an apostrophe gets a leading apostrophe; the README says so.
- JSON Lines: one line per event: `chain.document()` of the event with its `hash` added, in canonical form. Nothing is neutralised.

**The five checks**: `signature` (the manifest's key ID is one of the platform's keys and its signature of `manifest.json` holds), `file` (SHA-256), `count`, `range` (first and last event's number and hash), `hashes` (the digest). All five are always reported. When the file's SHA-256 matches, the last three follow; their job is to say what changed when it does not, and to tie the rows to the chain.

**Audit events**

- `audit.exported`: actor the person, target `audit_export/<export_id>`, the typed reason, `result_detail {format, filters, q, events, sha256, first_seq, last_seq, head_seq, key_id}`.
- `audit.export_verified`: target `audit_export/<export_id>` when the manifest gives one, result `success` or `failure`, `result_detail {checks: {signature, file, count, range, hashes}, key_id}`.
- `audit.export_key_created`: system actor `executor`, `result_detail {key_id, fingerprint}`.

**README.txt** holds the two commands (`sha256sum` on the events file; `openssl pkeyutl -verify -pubin -inkey … -rawin -in manifest.json -sigfile manifest.sig`), says the public key should come from the platform's Signing key dialog and not from the package, explains the CSV apostrophe, and says what a pass does and does not prove.

## Error handling and edge cases

- Not an Owner or Auditor: 403, recorded as `access.denied` by the existing guard. The menu is not shown.
- More than the limit of events, or an events file over the size limit: 422 `export_too_large`; nothing is built further or recorded. Bad filters answer as on `/events` (`bad_range`, `search_too_short`, …).
- The executor does not answer, refuses, or no signing key exists yet (the executor has not restarted since the upgrade): 503 `signing_unavailable`; nothing is recorded or sent. A signature that does not check against the stored public key answers the same.
- The chain lock busy while recording: 503 `audit_busy`, as for searches.
- Events written during an export have `seq > head.seq` and are not in it; `audit.exported` itself is never in its own export.
- The browser loses the connection after the commit: the event says exported though the file may not have arrived. The record errs on the side of saying so.
- The temporary files are deleted when the answer ends, on success and on failure.
- Verify: a body over the size limit is 413 `package_too_large`. A body that is not a zip, lacks `manifest.json`, `manifest.sig` or the events file the manifest names, has a manifest over 64 KiB or of another format, or an events file whose real size passes the limit while it is read (whatever the zip declares): 422 `not_an_export`, recorded as a failed `audit.export_verified`. The package's own `public-key.pem` is ignored.
- A manifest signed by a key the platform does not hold fails `signature` with "signed by a key this platform does not know". The other checks still run, and the dialog says the manifest's own statements cannot be trusted.
- An events file whose rows cannot be read fails `count`, `range` and `hashes`.
- The dialog shows the manifest's text as text; filter IDs are shown with today's names when they still exist, else as IDs.
- A second signing key (a later rotation) keeps old exports verifiable: keys are never deleted and the manifest names its key.

## Testing

- **Pure tests** (`export_format`, `manifest`): every column in CSV and JSON Lines, nulls, JSON columns, each neutralised first character and its way back; a JSON line re-hashes to its `hash`; the manifest's bytes are stable; each of the five checks passes and fails alone.
- **The done-when, one database test**: seed events, export as an Auditor in each format with a fake signer, verify the package and pass; then change one byte of the events file, remove a row, reorder two rows, change the manifest's count, swap the signature, and sign with another key: each fails, with the right checks crossed.
- **Export route**: the filters and the fixed `actor_type`; a relative range resolved in the manifest; events written during the build stay out; the limit; an empty export; `audit.exported` and its detail; no event on `signing_unavailable`; a masked reason and search text.
- **Verify route**: limits, a non-zip, missing members, a member larger than it declares, an unknown key; `audit.export_verified` on a pass and on a failure.
- **Executor and door**: `export_key.ensure` makes the key once and records its event; the door signs for `backend` only, refuses bytes that are not a manifest of this format, and writes its `vault_openings` row; the client's errors map to `signing_unavailable`.
- **Security suites**: the three routes in the permission-coverage and access suites (every role); the two POST routes in audit-coverage; `audit_export_keys` and its column grants in the privilege suite (the API role cannot read `sealed`); the canary suite gains an export of events and a secret-like reason; the migration goes down and up and `alembic check` stays quiet.
- **Stack test** (`-m stack`): a real export through Caddy with the real executor, then `openssl pkeyutl -verify` and `sha256sum` on the unpacked package, when `openssl` 3 is on the runner.
- **Frontend, vitest**: the menu per role and in each of the five places; the Export dialog (formats, reason, preparing, done, each refusal); the download through a Blob; the Verify dialog (empty, pass, each failed check, the untrusted-manifest warning); the Signing key dialog and its download.

## Risks

- **A large export stalls other requests**: hashing and compression run on the server's event loop unless moved to a thread. A health request timed during a 100,000-event export would show it.
- **Two or more large exports at once fill `/tmp` or the browser's memory** (the package is a Blob before it is saved). Nothing limits concurrent exports; a full disk would show as a 500 on export. A limit is deferred.
- **A proxy timeout cuts a slow export** (Caddy, the Next.js proxy). The stack test with a large seeded log would show it.
- **A compromised backend can ask the door to sign a false manifest** while it is compromised. It cannot take the key, and each signature leaves a `vault_openings` row with no matching `audit.exported`.
- **Someone with database access swaps the public key row**: the app would then trust another key. The key's fingerprint is in the hash chain (`audit.export_key_created`) and in every copy a person downloaded.
- **Master key rotation (Phase 8) must re-seal `audit_export_keys`**: forgetting it would break signing after a rotation, with `signing_unavailable`.
- **CSV neutralising changes the text of some cells**: a script reading the CSV must strip the apostrophe; the README says so and JSON Lines is exact.

## Deferred

- Comparing an uploaded package with the log as it is today (each exported event's hash against `audit_log`): reopens with MITA-74's Verify button, which already walks the chain.
- Re-hashing each event of a JSON Lines export in the Verify dialog: the line is already the hashed form, so it reopens if a person asks for a per-event result.
- A limit on exports built at once: reopens on the first full disk or slow export report.
- Exports above 100,000 events and exports built in the background: reopen with Phase 8's scheduled exports.
- Export for group Admins: reopens if the owner asks; it needs a scope statement in the manifest, so a new format version.
- Rotating or retiring the signing key from the UI: reopens with master key rotation in Phase 8.

## Open threads

- MITA-51 left "showing `vault_openings` on the Audit page" open. This design adds one more opening kind and does not show openings either.

## Out of scope

- Scheduled exports to a storage location or the SIEM, and the transactional outbox (Phase 8).
- The chain's Verify button, the nightly check and its alert (MITA-74).
- Exporting the Approvals view's stories, the Sessions lists, recordings or transcripts.
- PDF or report exports (Phase 7).
- Retention and compression of `audit_log`.
