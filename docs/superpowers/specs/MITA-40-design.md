# MITA-40 design: vault storage with a sealed write, a quantum-resistant master key and an executor-only database role

## Goal

MegooITAdmin gets the place where secrets are stored: each value is encrypted under its own data key, the data key is
wrapped by a master key that is never in the database, and only the executor's database role can read the encrypted
columns. The API can store a value but can never read one back, and a copy of the database opens nothing, today or
with a quantum computer later.

Nothing a person can see changes in this task: no page, no route. Mockup v2 is the architecture picture of this design.

## Terms

| Term | Meaning | Avoid |
|---|---|---|
| **Secret** | A record with a name, a type and one value, which agents name and never see. | credential, password (as the general word) |
| **Value** | The secret's content in clear (a password, a key, a token), as bytes. | plaintext, payload |
| **Data key** | A random AES-256 key made for one value, which encrypts it with AES-256-GCM. A new value gets a new data key. | DEK, secret key |
| **Master key** | The key pair that wraps every data key: a **public half** (wraps) and a **private half** (unwraps). Never in the database, except the public half. | KEK, root key |
| **Wrapped key** | A data key encrypted with the master key's public half. | encrypted key |
| **Sealed write** | The API wraps a data key with the public half and can never unwrap it. | write-only encryption |
| **Executor role** | The database role `megooitadmin_executor`, the only one that may select the encrypted columns. | vault role |
| **Encrypted columns** | `secret_values.wrapped_key` and `secret_values.ciphertext`. | secret columns |
| **Group secret** | A secret that belongs to one server group. | scoped secret |
| **Platform secret** | A secret that belongs to no server group. | global secret |
| **Secret grant** | One row that allows a secret on one server or for one tool. "Allowed on" in sentences. | permission, ACL (role grants are a different table) |

## Decisions

### Locked decisions

**1. Sealed write, with a hybrid post-quantum master key (ML-KEM-1024 + P-384).**

The master key is a key pair. The API wraps each data key with the public half, through HPKE (RFC 9180) with the
hybrid KEM ML-KEM-1024 + P-384 and AES-256-GCM. Only the executor holds the private half, in a file. Values and data
keys stay AES-256-GCM.

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **Sealed write, hybrid ML-KEM-1024 + P-384** | good | mixed | good | good |
| The executor encrypts, AES-256 only | mixed | good | mixed | good |
| Sealed write, ML-KEM-1024 alone | good | mixed | mixed | good |
| Sealed write, RSA-4096 (the first proposal) | good | mixed | poor | good |
| The API holds the same symmetric key as the executor | good | poor | poor | good |

- **Weakest axis of the chosen option: correctness.** It departs from the PRD's wording (§10.1 describes one master
  key; here it is a key pair). The hybrid pairing rests on Internet-Drafts, not a finished RFC, so every wrapped key
  records which master key and algorithm made it, and can be rewrapped later. OpenBao's transit engine cannot hold
  this key type yet, which leaves a file or AWS KMS as the master key's home until it can.
- **The executor encrypts, AES-256 only** lost because it needs the executor service and a new path from the
  browser-facing backend into the security core before any secret can be saved, and nothing can be saved while the
  executor is down. It is the most conservative cryptography (no public-key step at all), which is why it was close.
- **ML-KEM-1024 alone** lost because nothing stands behind it if ML-KEM, or its young implementations, turn out to
  have a flaw. With the hybrid, P-384 still covers that case against today's attackers.
- **RSA-4096** lost after the research the person asked for: RSA is exactly what a quantum computer breaks, so a
  database copied today could be opened later.
- **The shared symmetric key** lost because it breaks PRD §10.6: the API must not be able to read the master key.
- X-Wing (ML-KEM-768 + X25519), the other hybrid the library offers, was not taken: ML-KEM-1024 is the size that
  matches AES-256, and the rest of the design is AES-256.

### Routine choices

- A secret belongs to one server group or to the platform (the person's answer): `secrets.server_group_id` is
  optional. A group secret can be allowed only on servers of its group, and the database refuses anything else.
- The encrypted columns live in a table of their own, `secret_values` (the person's answer), not on `secrets`.
- The executor's container, its volume and its `.env` lines come with the executor service task (the person's answer).
- The agent role is created in Phase 4. Now, a test lists every database role and fails if any role but the
  executor's can select the encrypted columns (the person's answer).
- The private half is read from a file only, never from an environment variable (the person's answer).
- A secret is allowed on single servers only, not on "every server of the group" (the person's answer).
- The public half reaches the API through a table, `vault_keys`, which only the executor role can add to. The backend
  and the executor share nothing but the database.
- The wrap algorithm is a property of the master key (`vault_keys.algorithm`), and each stored value names its master
  key (`secret_values.vault_key_id`). That is the record that allows rewrapping later.
- A secret's name is unique on the whole platform, without regard to case, so a name in an agent's request, in
  `[REDACTED:NAME]` and in the audit log always means one secret.
- A secret's group never changes: the API role has no right to update that column. Moving a secret means deleting it
  and creating it again.
- `secret_usage` rows are added by the executor role and only read by the API role, so the API cannot forge or erase
  a use.
- Registering a master key writes the audit event `vault.key.registered`, in the same transaction.
- The vault code lives in `backend/app/vault/`, like the collector and the logs worker, which run from the backend's
  image. Where the executor service's own code lives is that task's choice.
- The role gets its login as the other roles do: `DATABASE_EXECUTOR_URL` in the entrypoint's password step.

## Verified facts

From the repository:

- `executor/`, `gateway/` and `workers/*` hold only `.gitkeep`. The collector and the logs worker live in
  `backend/app/collector` and `backend/app/logs/worker` and run from the backend's image with another entrypoint
  (`docker-compose.yml`).
- The backend is on the networks `edge`, `core`, `servers` and `desktop`; `db` is on `core` and `exec`
  (`docker-compose.yml`). The backend and a future executor on `exec` share only the database.
- Roles are created without login in a migration (`0003`, `0009_collector.py`, `0012_log_streams.py`), and
  `python -m app.core.db_roles` gives each its password as a SCRAM verifier at start
  (`backend/app/core/db_roles.py`, `backend/docker-entrypoint.sh`).
- Every table's grants are declared and checked in `backend/tests/security/test_db_privileges.py` (`API_GRANTS`,
  `API_COLUMN_GRANTS`, `COLLECTOR_GRANTS`, `LOGS_GRANTS`), and `AGENTS.md` requires each new table to be declared
  there.
- The newest migration is `0019_manage_services.py`, so this one is `0020`.
- Existing encryption is AES-256-GCM with a 12-byte nonce in front, and the row's ID as associated data, so a blob
  copied to another row does not open (`backend/app/notify/crypto.py`, `backend/app/desktop/crypto.py`,
  `backend/app/remote/recording_crypto.py`). All of it uses keys derived from `AUTH_SECRET_KEY`, which the API holds.
- The platform's SSH key is a file made once with mode 0600, and a file others can read stops the start
  (`backend/app/ssh/keys.py`, `backend/app/ssh/cli.py`). Its path is `/var/lib/megooitadmin/ssh/id_ed25519`
  (`backend/app/core/config.py`).
- A server belongs to exactly one group, and an update can move it to another (`backend/app/inventory/models.py`,
  `backend/app/inventory/server_schemas.py`). A group with servers cannot be deleted
  (`backend/app/inventory/service.py`).
- Permissions are switches per person and group in `role_grants`; there is none for secrets
  (`backend/app/access/models.py`).
- The audit writer takes `Actor.system("<component>")` and writes in the caller's transaction
  (`backend/app/audit/events.py`, `backend/app/audit/writer.py`).
- `make test-security` runs everything in `backend/tests/security` (`Makefile`).
- `backend/uv.lock` pins `cryptography` 50.0.2 (`backend/pyproject.toml`: `>=50.0.2`).

From the research the person asked for:

- `cryptography` has ML-KEM-768 and ML-KEM-1024 since 47.0.0, and in its PyPI wheels since 48.0.0; the 50.0.2 wheels
  are built with OpenSSL 4.0.3 ([changelog](https://github.com/pyca/cryptography/blob/main/CHANGELOG.rst)).
- Its HPKE module for 50.0.2 lists the KEMs `MLKEM768`, `MLKEM1024`, `MLKEM768_X25519` (X-Wing) and
  `MLKEM1024_P384`, the KDFs HKDF-SHA256/384/512 and the AEAD `AES_256_GCM`; `Suite.encrypt(plaintext, public_key,
  info)` returns the encapsulated key followed by the ciphertext, and `Suite.decrypt` raises `InvalidTag`
  ([HPKE docs, 50.0.2](https://cryptography.io/en/50.0.2/hazmat/primitives/hpke/)).
- NIST's post-quantum FAQ says applications can keep using AES with 128, 192 or 256-bit keys, and that a hybrid
  stays secure while one of its parts is secure
  ([FAQ](https://csrc.nist.gov/projects/post-quantum-cryptography/faqs)). ML-KEM is NIST FIPS 203.
- X-Wing is an Internet-Draft (draft 11, September 2026), not an RFC
  ([draft](https://datatracker.ietf.org/doc/draft-connolly-cfrg-xwing-kem/)).
- AWS KMS has ML-KEM-512, -768 and -1024 keys with Encapsulate and Decapsulate, and encapsulation can be done outside
  KMS with the public key ([AWS KMS](https://docs.aws.amazon.com/kms/latest/developerguide/pqkeys.html)).
- OpenBao's transit engine has no ML-KEM encryption yet; it is a proposal
  ([roadmap](https://openbao.org/community/rfcs/pqc/), [RFC](https://openbao.org/community/rfcs/transit-mlkem/)).

Not verified here: the installed package itself (the session is read-only and could not run Python). The plan's first
step proves on 50.0.2 that the suite below builds, seals and opens.

## Architecture

One new package, `backend/app/vault/`, with small units:

| Unit | Purpose |
|---|---|
| `crypto.py` | Pure functions, no database: make a master key, write and read its two halves, `seal(public_half, secret_id, value)` and `open_sealed(private_half, secret_id, wrapped_key, ciphertext)`. |
| `keys.py` | The master key's file (create once with mode 0600, refuse a file others can read) and its row in `vault_keys` (register, read the active one, compare file and row). |
| `value.py` | `SecretValue`: holds a value in memory, prints as `***`, refuses to be serialized. |
| `backend.py` | The `SecretBackend` interface and its built-in implementation, `DatabaseSecretBackend`. |
| `models.py` | The five tables. Registered in `backend/app/models.py`. |
| `cli.py` | `python -m app.vault.cli init-key`: makes the key file if needed and registers its public half. |

**How a value is sealed** (`crypto.seal`, on the API's side):

1. A new data key: 32 random bytes.
2. `ciphertext` = 12-byte random nonce + AES-256-GCM(data key, value), with `b"secret-value:"` and the secret's ID as
   associated data.
3. `wrapped_key` = HPKE `Suite(KEM.MLKEM1024_P384, KDF.HKDF_SHA512, AEAD.AES_256_GCM).encrypt(data key, public half,
   info)`, where `info` is `b"megooitadmin vault data key:"` and the secret's ID.

Both blobs are bound to the secret's ID, so one copied to another secret does not open. Opening is the same in
reverse, with the private half, on the executor's side.

**The master key.** The private half is a file, `VAULT_MASTER_KEY_FILE` (default
`/var/lib/megooitadmin/vault/master.key`), mode 0600, holding the ML-KEM-1024 key (its 64-byte seed form) and the
P-384 key. The public half is stored in `vault_keys.public_key`: the ML-KEM-1024 public key (1568 bytes) followed by
the P-384 point. `init-key` runs as the executor role:

- no file and no active row: make the key, write the file, register the public half, write `vault.key.registered`;
- a file and no active row (a new database): register the file's public half;
- a file and an active row: they must be the same key, or the command fails;
- an active row and no file: the command fails and says to restore the file. It never makes a second key, which
  would leave every stored value unreadable.

**`SecretBackend`** is the part an external secret manager replaces later. Names, grants and usage stay in
PostgreSQL whatever the backend is.

```python
class SecretBackend(Protocol):
    async def put(self, secret_id: UUID, value: SecretValue) -> None: ...   # store, or replace
    async def get(self, secret_id: UUID) -> SecretValue: ...                # the executor only
    async def delete(self, secret_id: UUID) -> None: ...
```

`DatabaseSecretBackend(session, private_half=None)` owns `secret_values`. `put` reads the active public half and
writes one row (insert, or replace on the same secret). `get` needs the private half. `delete` has nothing to do:
the row goes with its secret (`ON DELETE CASCADE`).

**Existing files touched:** `backend/app/core/db_roles.py` (`EXECUTOR_ROLE`, `sync_executor_role_password`, a third
optional step in `main`), `backend/app/core/config.py` (`database_executor_url`, `vault_master_key_file`),
`backend/docker-entrypoint.sh` (unsets `DATABASE_EXECUTOR_URL` too), `backend/app/models.py`,
`backend/tests/conftest.py` and `megoocolab.toml` (`TEST_DATABASE_EXECUTOR_URL` in the `test` set), and `AGENTS.md`
(the test set's new variable, `EXECUTOR_GRANTS`, the new suite's name). `docker-compose.yml`, `.env.example` and the
`Makefile` do not change in this task.

## Data and interfaces

**Migration `0020_vault.py`.** Every constraint is named. IDs are UUIDs with a Python default; times are
`timestamptz`.

`vault_keys` — the master keys' public halves.

| Column | Type | Notes |
|---|---|---|
| `id` | uuid | PK |
| `algorithm` | text | Check: `'hpke-mlkem1024-p384-hkdf-sha512-aes256gcm'` |
| `public_key` | bytea | The public half |
| `created_at` | timestamptz | `now()` |
| `retired_at` | timestamptz, null | Null for the active key. A unique partial index allows one active key |

`secrets` — what a secret is, without its value.

| Column | Type | Notes |
|---|---|---|
| `id` | uuid | PK |
| `server_group_id` | uuid, null | FK `server_groups`, no cascade. Null: a platform secret |
| `name` | text | 1 to 64 of letters, digits, `_`, `-`, `.`; unique on `lower(name)` |
| `description` | text, null | |
| `type` | text | Check: `ssh_key`, `password`, `api_token`, `database_credential` |
| `env_var` | text, null | The environment variable it is exposed as: `[A-Za-z_][A-Za-z0-9_]*`, at most 64. Null when it is never exported (an SSH key) |
| `rotate_by` | date, null | The rotation date: when the value should be replaced |
| `value_set_at` | timestamptz | `now()`; set again by whoever replaces the value |
| `created_at`, `updated_at` | timestamptz | |

`secret_values` — the encrypted columns, one row per secret.

| Column | Type | Notes |
|---|---|---|
| `secret_id` | uuid | PK, FK `secrets` `ON DELETE CASCADE` |
| `vault_key_id` | uuid | FK `vault_keys`: the master key that wrapped it |
| `wrapped_key` | bytea | The data key, wrapped |
| `ciphertext` | bytea | The value, encrypted |

`secret_grants` — what a secret is allowed on.

| Column | Type | Notes |
|---|---|---|
| `id` | uuid | PK |
| `secret_id` | uuid | FK `secrets` `ON DELETE CASCADE` |
| `server_id` | uuid, null | FK `servers` `ON DELETE CASCADE` |
| `tool` | text, null | A gateway tool's name: `[a-z][a-z0-9_]*`, at most 64 |
| `created_at` | timestamptz | |

Exactly one of `server_id` and `tool` is set (check). `(secret_id, server_id)` and `(secret_id, tool)` are unique.
Two triggers keep the group rule:

- `secret_grants_server_group_check`, before insert or update on `secret_grants`: a group secret's row must name a
  server of the same group. It raises a check violation that names this constraint, so a route can map it with
  `flush_refusing` later.
- on `servers`, after an update of `server_group_id`: the moved server loses its grants from group secrets. Grants
  from platform secrets stay.

`secret_usage` — every use.

| Column | Type | Notes |
|---|---|---|
| `id` | uuid | PK |
| `secret_id` | uuid | FK `secrets` `ON DELETE CASCADE` |
| `server_id` | uuid, null | FK `servers` `ON DELETE SET NULL` |
| `server_name` | text, null | The server's name at that moment |
| `tool` | text, null | |
| `used_at` | timestamptz | `now()`; index on `(secret_id, used_at)` |

**The role and the grants.** The migration creates `megooitadmin_executor` (no login, no superuser, like `0012`) and
grants exactly this. `downgrade` drops the tables, then `DROP OWNED BY` and `DROP ROLE`.

| Table | `megooitadmin_api` | `megooitadmin_executor` | collector, logs |
|---|---|---|---|
| `secrets` | SELECT, INSERT, DELETE; UPDATE on every column except `id`, `server_group_id`, `created_at` | SELECT | none |
| `secret_values` | INSERT; SELECT on `secret_id` only; UPDATE on `vault_key_id`, `wrapped_key`, `ciphertext` | SELECT | none |
| `secret_grants` | SELECT, INSERT, DELETE | SELECT | none |
| `secret_usage` | SELECT | INSERT | none |
| `vault_keys` | SELECT | SELECT, INSERT | none |
| `audit_log` | (unchanged) | INSERT | (unchanged) |
| `audit_chain_head` | (unchanged) | SELECT, UPDATE | (unchanged) |

The executor role gets nothing else here. What the executor service needs (servers, executions) comes with its task.

**Settings.** `DATABASE_EXECUTOR_URL` (optional, the entrypoint's password step only; without it the role keeps no
login) and `VAULT_MASTER_KEY_FILE`.

**Audit.** One new action, `vault.key.registered`: actor `Actor.system("executor")`, target the `vault_keys` row,
with the SHA-256 fingerprint of the public half. Never any key material.

## Error handling and edge cases

- **No active master key:** `put` raises `NoMasterKey`. Nothing is stored half-way.
- **The key file is readable by others, or is not a file:** `init-key` and `get` fail with a message that names the
  file and the fix (`chmod 600`), as the SSH key does.
- **The file and the active row are different keys:** refused with `MasterKeyMismatch`. This also shows a public
  half that was swapped in the database.
- **Two executors run `init-key` at once:** the unique index lets one row in; the other reads it and compares.
- **A damaged or moved blob, or the wrong key:** `get` raises `ValueUndecryptable` and says nothing about the cause.
- **A secret without a row in `secret_values`:** `get` raises `SecretNotFound`.
- **`get` on the API's side:** `DatabaseSecretBackend` without a private half raises `NoPrivateKey` before any
  query; a query would be refused by the database anyway.
- **Value size:** 1 byte to 64 KiB; anything else raises `ValueTooLarge` before encryption.
- **Replacing a value:** a new data key and a new nonce every time; the old row is overwritten.
- **A deleted secret** takes its value, grants and usage rows with it. **A deleted server** takes its grants; its
  usage rows stay, with the server's name.
- **A group that still has secrets** cannot be deleted (the foreign key refuses). No route can create a secret yet,
  so no route can meet this; the secrets API task maps it to a clear refusal.
- **ML-KEM missing in the installed library:** `crypto` turns `UnsupportedAlgorithm` into one clear start-up error.

## Testing

Tests first, as `AGENTS.md` asks. All against the `test` set; the executor signs in with `TEST_DATABASE_EXECUTOR_URL`.

- **`tests/vault/test_crypto.py`:** a value comes back the same; two seals of one value differ; a wrapped key or a
  ciphertext moved to another secret's ID does not open; a changed byte does not open; another master key does not
  open; 1 byte and 64 KiB work, 0 and 64 KiB + 1 are refused. A **known-answer test** opens a stored blob with a
  throwaway key kept in the test fixtures, so a library upgrade that changes the hybrid's format fails here first.
- **`tests/vault/test_keys.py`:** the file is made once with mode 0600; a readable file, a directory and a missing
  file are refused; the four `init-key` cases above; the audit event is written, with no key material.
- **`tests/vault/test_value.py`:** `str`, `repr` and formatting give `***`; JSON and pickle are refused.
- **`tests/vault/test_backend.py`:** as the API role, `put` stores and replaces, and `get` is refused; as the
  executor role, `get` returns the value; no master key, an unknown secret, a deleted secret.
- **`tests/security/test_vault_storage.py`** (the new suite of `make test-security`), which is the task's "done when":
  - the API role gets permission denied (`42501`) on `SELECT wrapped_key` and `SELECT ciphertext`;
  - the collector and logs roles get permission denied on all five tables;
  - **every role**: a query over `pg_roles` with `has_column_privilege` finds that only the executor role (besides
    the owner and superusers) can select the encrypted columns, which covers the agent role the day it exists;
  - the executor role selects the row and decrypts the value the API role stored;
  - the API role cannot add, change or delete a `secret_usage` row, cannot add a `vault_keys` row, and cannot change
    a secret's group; the executor role cannot write `secrets`, `secret_values` or `secret_grants`;
  - a canary value is stored, then every column of the five tables is read as the owner: the canary appears nowhere,
    plain, base64 or hex;
  - the group rule: a group secret on another group's server is refused, a platform secret on any server is
    accepted, and a moved server loses its group secrets' grants and keeps the platform ones.
- **`tests/security/test_db_privileges.py`:** the new tables in `API_GRANTS` and `API_COLUMN_GRANTS`, a new
  `EXECUTOR_GRANTS`, and the executor role is no superuser and owns nothing.
- **`tests/test_db_roles.py`, `tests/test_settings.py`, `tests/test_migrations.py`:** the executor role's password
  step (set, and left alone without the variable), the two settings, and `0020` down and up again.

## Risks

- **The hybrid KEM is young.** The pairing follows drafts, and `cryptography` could change its format in a later
  release. The known-answer test shows it; `vault_keys.algorithm` and `vault_key_id` allow rewrapping to another
  algorithm without touching a value.
- **Losing the key file loses every secret.** Nothing in this task backs it up. It must be said in the operator's
  documentation when the executor's container ships, and `init-key` refuses to replace a missing file silently.
- **A swapped public half.** Someone with the owner's or the executor's database rights could put their own public
  half in `vault_keys`; values saved after that would be sealed to them. The executor's file-and-row comparison
  shows it, and the fingerprint is in the audit event. The API cannot write that table.
- **The API can replace a value** with one it chose. That is what "rotate" is; it cannot read the old one.
- **The trigger that removes a moved server's grants writes no audit event.** It only ever takes access away. The
  secrets API task removes those grants itself, with an event, before a move; the trigger is the backstop.
- **Python cannot wipe memory.** `SecretValue` stops accidental printing and serializing, not a memory dump of the
  executor.
- **Only the stored secrets are covered.** SSH and TLS connections use their own key exchange, outside this task.

## Deferred

- The executor's container, its volume for the key file, `POSTGRES_EXECUTOR_PASSWORD` in `.env` and Compose, and the
  backup note for the key file. Reopens with the executor service task.
- The secrets API, its `manage_secrets` switch, the write-only page, and the refusal when a group with secrets is
  deleted. Reopens with the secrets API task.
- Writing `secret_usage` rows and linking them to an execution. Reopens with the executor service (the rows) and
  Phase 4 (`executions`).
- Grant columns for jobs and playbooks. Reopens when those tables exist (Phase 7).
- What an empty list of tools means for a secret. This design reads the grants as "nothing is allowed unless a row
  says so"; the gateway (Phase 4) is where it is enforced and confirmed.
- "Every server of the group" as one grant. Reopens if the secrets page needs it.
- The agent role. Phase 4.
- Master key rotation and rewrapping. `retired_at` and `vault_key_id` are ready for it. Phase 8.
- An external `SecretBackend` (OpenBao, a cloud KMS). Reopens with PRD §17.2.
- Moving the platform's SSH key and the desktop passwords into the vault. A later Phase 3 task.
- The redactor and the full secret-leak suite. Later Phase 3 tasks; the canary test here is its first piece.

## Open threads

- **PRD §17.2, where the master key lives long term,** stays open. This design narrows it: the home must hold an
  ML-KEM key (AWS KMS can today; OpenBao's transit engine cannot yet), or the master key stays in a file.
- **The PRD's wording** (§10.1 "a master key", §13 "encrypted value" as columns of `secrets`) no longer matches: the
  master key is a key pair, and the encrypted columns are in `secret_values`. The PRD should be revised to say so.

## Out of scope

Any route, page or agent tool; the executor service and its container; injecting secrets into commands; redaction;
the gateway's checks; rotation of the master key; any change to how the SSH key, the desktop passwords, the
notification secrets or the recordings are encrypted today.
