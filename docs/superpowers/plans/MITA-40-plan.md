# MITA-40 plan: vault storage with a sealed write, a hybrid post-quantum master key and an executor-only database role

## Goal

Store secrets so that each value is AES-256-GCM under its own data key. The data key is wrapped with HPKE (ML-KEM-1024 + P-384) to a master key whose private half exists only in a 0600 file. Only `megooitadmin_executor` may select the encrypted columns.

## Architecture

A new package, `backend/app/vault/`, holds pure crypto (`crypto.py`), the in-memory value wrapper (`value.py`), the master key's file and its `vault_keys` row (`keys.py`), the `SecretBackend` interface with its PostgreSQL implementation (`backend.py`), the five tables (`models.py`) and the `init-key` command (`cli.py`). Migration `0020_vault.py` creates the tables, the two group-rule triggers, the executor role and the exact grants. `app.core.db_roles` gives the executor role its login from `DATABASE_EXECUTOR_URL`, as it does for the collector and logs roles. The API seals with the public half it reads from `vault_keys`. Only the executor opens a value, with the private half from the file.

## Conventions every step follows

- Run every command from `backend/`. Tests run as `megoocolab-runner services run test -- uv run pytest <files>`. The repository has no linter or type checker configured (no ruff or mypy in `pyproject.toml` or CI), so a step's check is its pytest command.
- Test files have no `__init__.py`, so pytest needs basenames that are unique across the whole tree: `tests/auth/test_crypto.py` already exists. Every new vault test file is prefixed `test_vault_…`.
- Commit subjects follow `type(area): sentence` (AGENTS.md), with a body that says why, and end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Every constraint and index has an explicit name, in the model and in the migration (`alembic check` runs in `tests/test_migrations.py::test_the_models_match_the_migrations`).
- Error base: `app.vault.crypto.VaultError(RuntimeError)`. Messages never hold key material or values.

## File map

| File | Create/modify | Responsibility |
|---|---|---|
| `backend/app/vault/__init__.py` | create | Package docstring only |
| `backend/app/vault/value.py` | create | `SecretValue`: bytes in memory, prints `***`, refuses pickle/JSON/copy |
| `backend/app/vault/crypto.py` | create | `MasterKey`, generate/serialize/load halves, `fingerprint`, `seal`, `open_sealed`, errors `VaultError`, `ValueTooLarge`, `ValueUndecryptable`, `VaultUnsupported` |
| `backend/app/vault/models.py` | create | ORM: `VaultKey`, `Secret`, `SealedValue` (table `secret_values`), `SecretGrant`, `SecretUsage` |
| `backend/app/vault/keys.py` | create | Key file (create once 0600, check, load), `active_key`, `init_key` (4 cases), audit `vault.key.registered`, errors `MasterKeyFileError`, `NoMasterKey`, `MasterKeyMismatch` |
| `backend/app/vault/backend.py` | create | `SecretBackend` Protocol, `DatabaseSecretBackend`, errors `SecretNotFound`, `NoPrivateKey` |
| `backend/app/vault/cli.py` | create | `python -m app.vault.cli init-key` |
| `backend/migrations/versions/0020_vault.py` | create | Role, 5 tables, triggers, grants; downgrade |
| `backend/app/models.py` | modify | `import app.vault.models` |
| `backend/app/core/config.py` | modify | `database_executor_url`, `vault_master_key_file` |
| `backend/app/core/db_roles.py` | modify | `EXECUTOR_ROLE`, `sync_executor_role_password`, 4th step in `main` |
| `backend/docker-entrypoint.sh` | modify | echo text; `unset … DATABASE_EXECUTOR_URL` |
| `backend/tests/conftest.py` | modify | `DATABASE_EXECUTOR_URL`, `VAULT_MASTER_KEY_FILE`, `upgrade_to_head`, `clean_auth` deletes secrets, fixtures `executor_sessions`, `clean_vault` |
| `megoocolab.toml` | modify | `TEST_DATABASE_EXECUTOR_URL` in `[services.test.env]` |
| `AGENTS.md` | modify | test-set variable, `EXECUTOR_GRANTS`, vault-storage suite |
| `backend/tests/vault_helpers.py` | create | `make_group`, `make_server`, `make_secret` (owner SQL), `api_backend()` |
| `backend/tests/fixtures/vault_kat.json` | create | Known-answer vector, with a throwaway key |
| `backend/tests/vault/test_vault_value.py`, `test_vault_crypto.py`, `test_vault_keys.py`, `test_vault_cli.py`, `test_vault_backend.py` | create | Unit and DB tests |
| `backend/tests/security/test_vault_storage.py` | create | The task's "done when" suite |
| `backend/tests/security/test_db_privileges.py`, `tests/test_migrations.py`, `tests/test_db_roles.py`, `tests/test_settings.py`, `tests/test_container.py` | modify | Grants, migration, password step, settings, unset check |

`docker-compose.yml`, `.env.example` and the `Makefile` do not change (design).

## Reference code (steps point here)

### R1. `value.py`

```python
"""A secret's value in memory. It prints as *** and refuses to be pickled, copied or put in JSON, so it cannot leak
through a log line, a repr in a traceback, an exception or a cache. Python cannot wipe memory: this stops accidents,
not a memory dump."""

import hmac

MASK = "***"


class SecretValue:
    __slots__ = ("_data",)

    def __init__(self, data: bytes) -> None:
        if not isinstance(data, (bytes, bytearray)):
            raise TypeError("a SecretValue holds bytes")
        self._data = bytes(data)

    def reveal(self) -> bytes:
        return self._data

    def __len__(self) -> int: return len(self._data)
    def __str__(self) -> str: return MASK
    def __repr__(self) -> str: return f"SecretValue({MASK})"
    def __format__(self, spec: str) -> str: return MASK
    def __eq__(self, other: object) -> bool:
        return isinstance(other, SecretValue) and hmac.compare_digest(self._data, other._data)
    __hash__ = None  # type: ignore[assignment]
    def __reduce_ex__(self, protocol): raise TypeError("a SecretValue cannot be pickled")
    def __copy__(self): raise TypeError("a SecretValue cannot be copied")
    def __deepcopy__(self, memo): raise TypeError("a SecretValue cannot be copied")
```
`json.dumps(SecretValue(b"x"))` already raises `TypeError` (not serializable). The test proves it, and also proves that `json.dumps(v, default=str)` gives `"***"`.

### R2. `crypto.py` contract

```python
ALGORITHM = "hpke-mlkem1024-p384-hkdf-sha512-aes256gcm"
NONCE_SIZE = 12
DATA_KEY_SIZE = 32
MAX_VALUE_SIZE = 64 * 1024
MLKEM_SEED_SIZE = 64        # MLKEM1024PrivateKey.private_bytes_raw()
P384_SCALAR_SIZE = 48
PRIVATE_HALF_SIZE = 112     # seed || P-384 scalar (big-endian)
MLKEM_PUBLIC_SIZE = 1568
P384_POINT_SIZE = 97        # X9.62 uncompressed point
PUBLIC_HALF_SIZE = 1665     # ML-KEM-1024 public key || P-384 point
_VALUE_AD = b"secret-value:"
_WRAP_INFO = b"megooitadmin vault data key:"
_SUITE = hpke.Suite(hpke.KEM.MLKEM1024_P384, hpke.KDF.HKDF_SHA512, hpke.AEAD.AES_256_GCM)  # built lazily, see below

class VaultError(RuntimeError): ...
class VaultUnsupported(VaultError): ...      # ML-KEM-1024 missing in the installed cryptography
class ValueTooLarge(VaultError): ...         # 0 bytes or more than 64 KiB
class ValueUndecryptable(VaultError): ...    # any failure to open; message "the value cannot be decrypted"

@dataclass(frozen=True, repr=False)
class MasterKey:
    mlkem: mlkem.MLKEM1024PrivateKey
    p384: ec.EllipticCurvePrivateKey
    def __repr__(self) -> str: return "MasterKey(***)"
    def private_half(self) -> hpke.MLKEM1024P384PrivateKey        # hpke.MLKEM1024P384PrivateKey(self.mlkem, self.p384)
    def public_half(self) -> bytes                                 # public_half_bytes(...)

def generate_master_key() -> MasterKey
def private_half_bytes(key: MasterKey) -> bytes                    # 112 bytes
def load_private_half(data: bytes) -> MasterKey                    # wrong length -> ValueError("the master key file is damaged")
def public_half_bytes(key: MasterKey) -> bytes                     # 1665 bytes
def load_public_half(data: bytes) -> hpke.MLKEM1024P384PublicKey   # wrong length or bad point -> ValueError
def fingerprint(public_half: bytes) -> str                         # "sha256:" + hashlib.sha256(public_half).hexdigest()
def seal(public_half: hpke.MLKEM1024P384PublicKey, secret_id: UUID, value: bytes) -> tuple[bytes, bytes]   # (wrapped_key, ciphertext)
def open_sealed(key: MasterKey, secret_id: UUID, wrapped_key: bytes, ciphertext: bytes) -> bytes
```
Imports: `from cryptography.hazmat.primitives import hpke`, `from cryptography.hazmat.primitives.asymmetric import ec, mlkem`, `from cryptography.hazmat.primitives import serialization`, `AESGCM`, `InvalidTag`, `UnsupportedAlgorithm`.

- P-384 private from scalar: `ec.derive_private_key(int.from_bytes(scalar, "big"), ec.SECP384R1())`. To scalar: `key.private_numbers().private_value.to_bytes(48, "big")`.
- ML-KEM: `mlkem.MLKEM1024PrivateKey.generate()`, `.private_bytes_raw()`, `.from_seed_bytes(seed)`. Public bytes: `.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)`, `mlkem.MLKEM1024PublicKey.from_public_bytes(b)`.
- P-384 point: `public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)`, `ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP384R1(), b)`.
- `_suite()` builds the Suite the first time it is needed. Generating or loading an ML-KEM key inside `try/except UnsupportedAlgorithm` raises `VaultUnsupported("the installed cryptography has no ML-KEM-1024: install cryptography 50.0.2 or newer from its PyPI wheels")`.
- `seal`: check `1 <= len(value) <= MAX_VALUE_SIZE` (otherwise `ValueTooLarge(f"a value is 1 byte to {MAX_VALUE_SIZE} bytes")`). Then `data_key = os.urandom(32)`, `nonce = os.urandom(12)`, `ciphertext = nonce + AESGCM(data_key).encrypt(nonce, value, _VALUE_AD + secret_id.bytes)`, `wrapped_key = _suite().encrypt(data_key, public_half, _WRAP_INFO + secret_id.bytes)`.
- `open_sealed`: `len(ciphertext) <= NONCE_SIZE` raises `ValueUndecryptable`. `_suite().decrypt(wrapped_key, key.private_half(), info)` is wrapped in `except (InvalidTag, ValueError)`, and so is the AES-GCM decrypt. A data key that is not 32 bytes raises `ValueUndecryptable`. Every failure raises the same `ValueUndecryptable("the value cannot be decrypted")` `from None`.

### R3. Migration `0020_vault.py`

```python
revision = "0020"; down_revision = "0019"
API = "megooitadmin_api"; EXECUTOR = "megooitadmin_executor"
ALGORITHM = "hpke-mlkem1024-p384-hkdf-sha512-aes256gcm"   # app.vault.crypto.ALGORITHM when this was written
SECRET_TYPES = ("ssh_key", "password", "api_token", "database_credential")
```
Upgrade order: the role (same `DO $$ … CREATE ROLE … NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS` block as 0012), then the tables, triggers and grants.

| Table | Columns and named constraints |
|---|---|
| `vault_keys` | `id uuid` PK `vault_keys_pkey`; `algorithm text NOT NULL` check `vault_keys_algorithm_check` (`algorithm = '<ALGORITHM>'`); `public_key bytea NOT NULL`; `created_at timestamptz NOT NULL default now()`; `retired_at timestamptz NULL`; unique partial index `vault_keys_one_active_idx` on `((retired_at IS NULL))` `WHERE retired_at IS NULL` |
| `secrets` | `id uuid` PK `secrets_pkey`; `server_group_id uuid NULL` FK `secrets_server_group_id_fkey` → `server_groups.id` (no ondelete); index `secrets_server_group_id_idx`; `name text NOT NULL` check `secrets_name_check` `name ~ '^[A-Za-z0-9_.-]{1,64}$'`; unique index `secrets_name_key` on `lower(name)`; `description text NULL`; `type text NOT NULL` check `secrets_type_check` `type IN (...)`; `env_var text NULL` check `secrets_env_var_check` `env_var ~ '^[A-Za-z_][A-Za-z0-9_]{0,63}$'`; `rotate_by date NULL`; `value_set_at`, `created_at`, `updated_at` `timestamptz NOT NULL default now()` |
| `secret_values` | `secret_id uuid` PK `secret_values_pkey`, FK `secret_values_secret_id_fkey` → `secrets.id` ON DELETE CASCADE; `vault_key_id uuid NOT NULL` FK `secret_values_vault_key_id_fkey` → `vault_keys.id`; index `secret_values_vault_key_id_idx`; `wrapped_key bytea NOT NULL`; `ciphertext bytea NOT NULL` |
| `secret_grants` | `id uuid` PK `secret_grants_pkey`; `secret_id uuid NOT NULL` FK `secret_grants_secret_id_fkey` CASCADE; `server_id uuid NULL` FK `secret_grants_server_id_fkey` → `servers.id` CASCADE; `tool text NULL` check `secret_grants_tool_check` `tool ~ '^[a-z][a-z0-9_]{0,63}$'`; check `secret_grants_target_check` `(server_id IS NULL) <> (tool IS NULL)`; unique `secret_grants_secret_id_server_id_key (secret_id, server_id)`, `secret_grants_secret_id_tool_key (secret_id, tool)`; index `secret_grants_server_id_idx`; `created_at timestamptz NOT NULL default now()` |
| `secret_usage` | `id uuid` PK `secret_usage_pkey`; `secret_id uuid NOT NULL` FK `secret_usage_secret_id_fkey` CASCADE; `server_id uuid NULL` FK `secret_usage_server_id_fkey` → `servers.id` ON DELETE SET NULL; `server_name text NULL`; `tool text NULL`; `used_at timestamptz NOT NULL default now()`; index `secret_usage_secret_id_used_at_idx (secret_id, used_at)` |

Grants (exact):
```sql
GRANT SELECT, INSERT, DELETE ON secrets TO megooitadmin_api;
GRANT UPDATE (name, description, type, env_var, rotate_by, value_set_at, updated_at) ON secrets TO megooitadmin_api;
GRANT INSERT ON secret_values TO megooitadmin_api;
GRANT SELECT (secret_id) ON secret_values TO megooitadmin_api;
GRANT UPDATE (vault_key_id, wrapped_key, ciphertext) ON secret_values TO megooitadmin_api;
GRANT SELECT, INSERT, DELETE ON secret_grants TO megooitadmin_api;
GRANT SELECT ON secret_usage, vault_keys TO megooitadmin_api;
GRANT USAGE ON SCHEMA public TO megooitadmin_executor;
GRANT SELECT ON secrets, secret_values, secret_grants TO megooitadmin_executor;
GRANT INSERT ON secret_usage TO megooitadmin_executor;
GRANT SELECT, INSERT ON vault_keys TO megooitadmin_executor;
GRANT INSERT ON audit_log TO megooitadmin_executor;
GRANT SELECT, UPDATE ON audit_chain_head TO megooitadmin_executor;
```
Downgrade: drop the triggers and functions (R4), then `drop_table` for `secret_usage`, `secret_grants`, `secret_values`, `secrets`, `vault_keys`, then `DROP OWNED BY megooitadmin_executor`, `DROP ROLE megooitadmin_executor`.

### R4. Group-rule triggers (added to 0020 in step 4)

```sql
CREATE FUNCTION secret_grants_check_server_group() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    secret_group uuid;
BEGIN
    IF NEW.server_id IS NULL THEN
        RETURN NEW;
    END IF;
    SELECT server_group_id INTO secret_group FROM secrets WHERE id = NEW.secret_id;
    IF secret_group IS NOT NULL
       AND secret_group IS DISTINCT FROM (SELECT server_group_id FROM servers WHERE id = NEW.server_id) THEN
        RAISE EXCEPTION 'new row for relation "secret_grants" violates check constraint "secret_grants_server_group_check"'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'secret_grants_server_group_check',
                  TABLE = 'secret_grants', DETAIL = 'A group secret is allowed only on servers of its group.';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER secret_grants_server_group_check BEFORE INSERT OR UPDATE ON secret_grants
    FOR EACH ROW EXECUTE FUNCTION secret_grants_check_server_group();

CREATE FUNCTION servers_drop_moved_secret_grants() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    DELETE FROM secret_grants g USING secrets s
     WHERE g.server_id = NEW.id AND s.id = g.secret_id
       AND s.server_group_id IS NOT NULL AND s.server_group_id <> NEW.server_group_id;
    RETURN NULL;
END
$$;
CREATE TRIGGER servers_secret_grants_group_moved AFTER UPDATE OF server_group_id ON servers
    FOR EACH ROW WHEN (OLD.server_group_id IS DISTINCT FROM NEW.server_group_id)
    EXECUTE FUNCTION servers_drop_moved_secret_grants();
```
Both functions are SECURITY INVOKER. The API role has SELECT on `secrets` and `servers` and DELETE on `secret_grants`. The collector and logs roles never set `server_group_id`, so the `UPDATE OF` trigger never fires for them. The message quotes the constraint name, so `app.core.db.flush_refusing` can match it later. asyncpg raises `CheckViolationError`, which SQLAlchemy wraps as `IntegrityError`.

### R5. `keys.py` contract

```python
VAULT_KEY_REGISTERED = "vault.key.registered"
class MasterKeyFileError(VaultError): ...   # missing, not a file, readable by others, damaged
class NoMasterKey(VaultError): ...          # no active vault_keys row
class MasterKeyMismatch(VaultError): ...    # file and active row differ
class InitResult(StrEnum): CREATED = "created"; REGISTERED = "registered"; CONFIRMED = "confirmed"

def key_path() -> Path                                   # Path(get_settings().vault_master_key_file)
def create_key_file(path: Path) -> MasterKey             # mkdir(0o700, parents, exist_ok); os.open O_WRONLY|O_CREAT|O_EXCL 0o600; write private_half_bytes
def load_key_file(path: Path | None = None) -> MasterKey # missing / not regular / mode & 0o077 / damaged -> MasterKeyFileError
async def active_key(session) -> VaultKey | None         # select VaultKey where retired_at is None
async def register(session, key: MasterKey) -> VaultKey  # add row (algorithm=ALGORITHM, public_key=key.public_half()), flush, audit record(); never commits
async def init_key(session, path: Path | None = None) -> tuple[InitResult, str]   # (result, fingerprint); never commits
```
Messages:
- missing (load): `f"The vault's master key {path} is missing. Restore it from its backup: without it no stored secret can be opened."`
- not a file: `f"{path} is not a file"`
- readable by others: `f"The vault's master key {path} is readable by others (mode {mode:o}). Run chmod 600 on it."`
- damaged: `f"The vault's master key {path} is damaged."`
- active row, no file (init_key): `f"A master key is registered (fingerprint {fp}) but {path} is missing. Restore the file from its backup; a new key would leave every stored secret unreadable."`
- mismatch: `f"The vault's master key {path} (fingerprint {file_fp}) is not the registered one (fingerprint {row_fp})."`

`init_key` cases:
1. No file and no active row: `create_key_file`, then `register` gives `CREATED`.
2. A file and no active row: `load_key_file`, then `register` gives `REGISTERED`.
3. A file and an active row: compare `hmac.compare_digest(row.public_key, key.public_half())`. Equal gives `CONFIRMED`; otherwise `MasterKeyMismatch`.
4. An active row and no file: `MasterKeyFileError` (message above). It never creates a file.

Race: `register` runs inside `async with session.begin_nested()`. An `IntegrityError` naming `vault_keys_one_active_idx` re-reads `active_key` and falls through to case 3.

Audit event: `Event(action=VAULT_KEY_REGISTERED, actor=Actor.system("executor"), target=Target(type="vault_key", id=str(row.id)), result_detail={"algorithm": ALGORITHM, "fingerprint": fingerprint(public)})`, written with `app.audit.writer.record(session, event)`.

### R6. `backend.py` contract

```python
class SecretNotFound(VaultError): ...
class NoPrivateKey(VaultError): ...

class SecretBackend(Protocol):
    async def put(self, secret_id: UUID, value: SecretValue) -> None: ...   # store, or replace
    async def get(self, secret_id: UUID) -> SecretValue: ...                # the executor only
    async def delete(self, secret_id: UUID) -> None: ...

class DatabaseSecretBackend:
    def __init__(self, session: AsyncSession, private_half: MasterKey | None = None) -> None
    async def put(self, secret_id, value):
        active = await keys.active_key(self._session)        # None -> NoMasterKey("no master key is registered: run python -m app.vault.cli init-key on the executor")
        wrapped, ciphertext = crypto.seal(crypto.load_public_half(active.public_key), secret_id, value.reveal())
        stmt = pg_insert(SealedValue).values(secret_id=secret_id, vault_key_id=active.id, wrapped_key=wrapped, ciphertext=ciphertext)
        stmt = stmt.on_conflict_do_update(index_elements=[SealedValue.secret_id],
                                          set_={"vault_key_id": active.id, "wrapped_key": wrapped, "ciphertext": ciphertext})
        await self._session.execute(stmt)                     # no RETURNING; never commits
    async def get(self, secret_id):
        if self._private_half is None: raise NoPrivateKey("this process holds no private half: only the executor opens values")
        row = (await session.execute(select(SealedValue).where(SealedValue.secret_id == secret_id))).scalar_one_or_none()
        if row is None: raise SecretNotFound(str(secret_id))
        return SecretValue(crypto.open_sealed(self._private_half, secret_id, row.wrapped_key, row.ciphertext))
    async def delete(self, secret_id): return None            # secret_values goes with its secret (ON DELETE CASCADE)
```
`set_` uses bound values, never `excluded.*`. Reading `EXCLUDED` columns in `ON CONFLICT DO UPDATE` needs SELECT on those target columns, and the API role has SELECT on `secret_id` only.

## Steps

### 1. SecretValue keeps a value in memory and never prints or serializes it

**Files:** create `backend/app/vault/__init__.py` (docstring: `"""The secrets vault: envelope encryption under a master key the API cannot read (PRD §10)."""`), `backend/app/vault/value.py` (R1), `backend/tests/vault/test_vault_value.py`.

**Test first** (`tests/vault/test_vault_value.py`, plain sync tests, no database):
- `test_str_repr_and_format_show_three_stars`: `str(v) == "***"`, `"***" in repr(v)`, `f"{v}" == "***"`, `f"{v!r}"` holds no value byte, and `"%s" % v == "***"`.
- `test_reveal_returns_the_bytes`, `test_only_bytes_are_accepted` (str raises `TypeError`).
- `test_pickle_is_refused`: `pytest.raises(TypeError)` on `pickle.dumps(v)`.
- `test_json_is_refused`: `json.dumps(v)` raises `TypeError`; `json.dumps({"v": v}, default=str) == '{"v": "***"}'`.
- `test_copy_and_deepcopy_are_refused`.
- `test_equal_values_compare_equal_and_are_unhashable`.
- `test_an_exception_message_shows_three_stars`: `str(RuntimeError(v)) == "***"`.

**Run:** `megoocolab-runner services run test -- uv run pytest tests/vault/test_vault_value.py`. It fails first with `ModuleNotFoundError: app.vault`. Implement R1, then run again: it passes.

**Commit:** `feat(vault): a secret's value prints as three stars and refuses to be serialized`.

### 2. Values are sealed under a hybrid ML-KEM-1024 + P-384 master key

**Files:** create `backend/app/vault/crypto.py` (R2), `backend/tests/vault/test_vault_crypto.py`, `backend/tests/fixtures/vault_kat.json`.

**Test first** (no database):
- `test_the_suite_builds_on_the_installed_library`: `generate_master_key()` works, `len(public_half_bytes(k)) == 1665`, `len(private_half_bytes(k)) == 112`. This is the design's proof on cryptography 50.0.2.
- `test_a_value_comes_back_the_same`.
- `test_two_seals_of_one_value_differ` (both blobs).
- `test_a_wrapped_key_moved_to_another_secret_does_not_open` and `test_a_ciphertext_moved_to_another_secret_does_not_open`: swap a single blob between two seals made under different IDs, then use the other ID. Both raise `ValueUndecryptable`.
- `test_a_changed_byte_does_not_open`, parametrized over each blob and over the first and last byte.
- `test_another_master_key_does_not_open`.
- `test_a_short_ciphertext_does_not_open` (12 bytes).
- `test_value_sizes`: 1 byte and 65536 bytes work; 0 bytes and 65537 bytes raise `ValueTooLarge`.
- `test_the_halves_round_trip`: `load_private_half(private_half_bytes(k))` opens what `k` sealed; `load_public_half(k.public_half())` seals what `k` opens; a wrong length raises `ValueError`.
- `test_fingerprint_is_sha256_of_the_public_half`.
- `test_master_key_repr_holds_no_key`.
- `test_the_known_answer_opens`: load `tests/fixtures/vault_kat.json` (`{"algorithm", "private_half", "secret_id", "wrapped_key", "ciphertext", "value"}`, hex strings) and assert `open_sealed(load_private_half(...), UUID(...), ...) == bytes.fromhex(value)` and `algorithm == ALGORITHM`. Generate the fixture once, after the code works, with a one-off `uv run python -c` that calls `generate_master_key` and `seal` on the value `b"megooitadmin known answer"`. Add a `_comment` key: `"A throwaway key for this test only. Never a real installation's key."`
- `test_unsupported_ml_kem_is_one_clear_error`: monkeypatch `mlkem.MLKEM1024PrivateKey.generate` to raise `UnsupportedAlgorithm("x")`, then `generate_master_key()` raises `VaultUnsupported` with a message that names cryptography.

**Run:** `megoocolab-runner services run test -- uv run pytest tests/vault/test_vault_crypto.py tests/vault/test_vault_value.py`. It fails first with an import error. Implement R2 and run again: it passes.

**Commit:** `feat(vault): values are sealed with AES-256-GCM under data keys wrapped by a hybrid ML-KEM-1024 + P-384 key`.

### 3. Migration 0020 creates the vault tables, the executor role and its grants

**Files:** create `backend/migrations/versions/0020_vault.py` (R3, without the triggers), `backend/app/vault/models.py`. Modify `backend/app/models.py`, `backend/tests/security/test_db_privileges.py`, `backend/tests/test_migrations.py`, `backend/tests/conftest.py` and `AGENTS.md`.

`models.py`: classes `VaultKey` (`vault_keys`), `Secret` (`secrets`), `SealedValue` (`secret_values`), `SecretGrant` (`secret_grants`) and `SecretUsage` (`secret_usage`). They have the exact columns and named constraints of R3, in the style of `app/logs/models.py`: `__table_args__` with `PrimaryKeyConstraint`, `ForeignKeyConstraint(..., name=...)`, `CheckConstraint`, `UniqueConstraint`, and `Index("secrets_name_key", text("lower(name)"), unique=True)`. The partial index is `Index("vault_keys_one_active_idx", text("(retired_at IS NULL)"), unique=True, postgresql_where=text("retired_at IS NULL"))`. IDs use `default=uuid.uuid4`; times use `DateTime(timezone=True)` with `server_default=func.now()`; `rotate_by` is `Date`; the blobs are `LargeBinary`. `SealedValue.secret_id` is the primary key. Add `import app.vault.models  # noqa: F401` to `app/models.py`.

**Test first:**
- `test_db_privileges.py`:
  - Add to `API_GRANTS`, with comments: `"secrets": {"SELECT","INSERT","DELETE"}`, `"secret_values": {"INSERT"}`, `"secret_grants": {"SELECT","INSERT","DELETE"}`, `"secret_usage": {"SELECT"}`, `"vault_keys": {"SELECT"}`.
  - Add to `API_COLUMN_GRANTS`: `("secrets", c, "UPDATE")` for c in `name, description, type, env_var, rotate_by, value_set_at, updated_at`; `("secret_values", "secret_id", "SELECT")`; and `("secret_values", c, "UPDATE")` for `vault_key_id, wrapped_key, ciphertext`.
  - New `EXECUTOR_ROLE = "megooitadmin_executor"` (step 5 moves it to an import from db_roles) and `EXECUTOR_GRANTS` as in R3, with no column grants.
  - Add `test_the_executor_role_is_not_a_superuser_and_owns_nothing`, `test_the_executor_roles_table_grants_are_the_declared_ones`, and an `EXECUTOR` line in `test_the_column_grants_are_the_declared_ones` (expects `set()`).
  - Update the module docstring.
- `test_migrations.py`: `test_0020_goes_down_and_up_again` downgrades to `0019`. Then `to_regclass` of the five tables is null and the executor role is absent from `pg_roles`. After `upgrade_to_head()` both are back.
- `conftest.py::clean_auth`: add `DELETE FROM secrets` before `DELETE FROM servers`, because the secrets FK refuses to delete a group that still has secrets.

**Run:** `megoocolab-runner services run test -- uv run pytest tests/security/test_db_privileges.py tests/test_migrations.py`. It fails first on the missing tables, grants and role. Implement, then run again: it passes, `test_the_models_match_the_migrations` included. Also run the AGENTS.md down-and-up check: `megoocolab-runner services run migrate -- sh -c 'uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head'`.

`AGENTS.md`, Migrations section: a table the executor needs is granted to `megooitadmin_executor` in its migration and declared in `EXECUTOR_GRANTS`.

**Commit:** `feat(vault): migration 0020 adds the vault tables and the executor-only role`.

### 4. The database keeps a group secret on servers of its group

**Files:** modify `backend/migrations/versions/0020_vault.py` (add R4 to `upgrade`; `downgrade` drops trigger `servers_secret_grants_group_moved ON servers`, then both functions, before the tables). Create `backend/tests/vault_helpers.py` and `backend/tests/security/test_vault_storage.py`.

`vault_helpers.py` (owner SQL through `conftest.owner_session`, each returns a UUID and commits):
- `async def make_group(name: str) -> UUID`
- `async def make_server(group_id: UUID, name: str) -> UUID`: inserts `(id, server_group_id, name, address, port, os)` with `'10.0.0.40'`, `22`, `'linux'`, like `test_db_privileges.py`.
- `async def make_secret(name: str, group_id: UUID | None = None, type: str = "password") -> UUID`

**Test first** (`test_vault_storage.py`, `pytestmark = pytest.mark.usefixtures("clean_auth")`). Insert grants as the API role (`SessionLocal` from `app.core.db`):
- `test_a_group_secret_is_refused_on_another_groups_server`: raises `IntegrityError`, and `"secret_grants_server_group_check"` is in `str(exc.value.orig)`.
- `test_a_group_secret_is_accepted_on_its_groups_server`.
- `test_a_platform_secret_is_accepted_on_any_server`.
- `test_a_moved_server_loses_its_group_secrets_grants_and_keeps_the_platform_ones`: as the API role, `UPDATE servers SET server_group_id = :other`. Afterwards only the platform grant remains.
- `test_a_grant_names_exactly_one_server_or_tool`: both set, and neither set, each raise `secret_grants_target_check`.
- `test_a_secret_name_is_unique_without_regard_to_case`: `Db_Pass` after `db_pass` raises `secrets_name_key`.

**Run:** `megoocolab-runner services run test -- uv run pytest tests/security/test_vault_storage.py tests/test_migrations.py`. The group-rule tests fail first. Add R4 and run again: everything passes. Rerun the `migrate` down-and-up command from step 3.

**Commit:** `feat(vault): the database allows a group secret only on servers of its group`.

### 5. The entrypoint gives the executor role its login

**Files:** `backend/app/core/config.py`, `backend/app/core/db_roles.py`, `backend/docker-entrypoint.sh`, `backend/tests/conftest.py`, `megoocolab.toml`, `AGENTS.md`, `backend/tests/test_db_roles.py`, `backend/tests/test_settings.py`, `backend/tests/test_container.py`, `backend/tests/security/test_db_privileges.py`.

- `config.py`: `database_executor_url: str | None = None` (comment: "The executor role's URL (DATABASE_EXECUTOR_URL), for the entrypoint's password step and python -m app.vault.cli. The API never gets it.") and `vault_master_key_file: str = "/var/lib/megooitadmin/vault/master.key"` (comment: "The private half of the vault's master key, on the executor only. Never in the database.").
- `db_roles.py`: `EXECUTOR_ROLE = "megooitadmin_executor"` and `sync_executor_role_password(settings=None) -> bool`, shaped like `sync_logs_role_password`, with variable `DATABASE_EXECUTOR_URL`. `main()` runs it after the logs step. It prints `Set the password of megooitadmin_executor.`, or `DATABASE_EXECUTOR_URL is not set: megooitadmin_executor keeps no login, so the executor cannot sign in.` (exit 0). Update the docstring (0020).
- `docker-entrypoint.sh`: echo `Setting the passwords of the API, collector, logs and executor roles...`; `unset DATABASE_OWNER_URL DATABASE_COLLECTOR_URL DATABASE_LOGS_URL DATABASE_EXECUTOR_URL`; update the comments.
- `megoocolab.toml` `[services.test.env]`: `TEST_DATABASE_EXECUTOR_URL = "postgresql+asyncpg://megooitadmin_executor:megooitadminexecutor@localhost:${DB_PORT}/megooitadmin_test"`.
- `conftest.py`:
  - Set `DATABASE_EXECUTOR_URL` from `_test_url("TEST_DATABASE_EXECUTOR_URL")`, and `VAULT_MASTER_KEY_FILE` to a file in a fresh `tempfile.mkdtemp(prefix="megooitadmin-vault-")`.
  - `upgrade_to_head` also calls `sync_executor_role_password()`.
  - Add the fixture `executor_sessions(database_at_head)`: an `async_sessionmaker` on `DATABASE_EXECUTOR_URL` with NullPool, disposed after use.
  - Add the fixture `clean_vault(clean_auth)`: as the owner, `DELETE FROM secrets`, then `DELETE FROM vault_keys`.
  - Update the docstrings.
- `AGENTS.md` Checks: the test set also sets `TEST_DATABASE_EXECUTOR_URL` for the executor's role.
- `test_db_privileges.py`: import `EXECUTOR_ROLE` from `app.core.db_roles`.

**Test first:**
- `test_db_roles.py`: add `EXECUTOR_PASSWORD = "megooitadminexecutor"`; `_settings` takes `database_executor_url`; `restored_password` also restores the executor. New tests: `test_the_executor_role_gets_login_and_its_password`, `test_an_executor_url_with_another_user_is_refused`, `test_without_the_executor_url_the_step_says_so_and_exits_0`.
- `test_settings.py`: `test_the_vault_settings_have_their_defaults` (deletes both env vars; `database_executor_url is None`, path default).
- `test_container.py::test_the_server_holds_none_of_the_owners_the_collectors_or_the_logs_url`: add `DATABASE_EXECUTOR_URL` to the set. This test runs only in the `image` set.

**Run:** `megoocolab-runner services run test -- uv run pytest tests/test_db_roles.py tests/test_settings.py tests/security/test_db_privileges.py`. It fails first. Implement, then run again: it passes. Then `megoocolab-runner services run image -- uv run pytest -m docker`. The image set does not set `DATABASE_EXECUTOR_URL`, so the step prints its "not set" line and the start goes on.

**Commit:** `feat(vault): the entrypoint gives megooitadmin_executor its login from DATABASE_EXECUTOR_URL`.

### 6. The executor keeps the master key in a 0600 file and registers its public half

**Files:** create `backend/app/vault/keys.py` (R5) and `backend/tests/vault/test_vault_keys.py`.

**Test first:**
- File tests (no database, `tmp_path`):
  - `test_the_file_is_made_once_with_mode_0600`: a second `create_key_file` raises `FileExistsError`, and the directory is 0700.
  - `test_a_file_readable_by_others_is_refused`: chmod 0644, then `load_key_file` raises `MasterKeyFileError` with `chmod 600` and the path in the message.
  - `test_a_directory_is_refused`; `test_a_missing_file_is_refused` (message says to restore it); `test_a_damaged_file_is_refused` (10 bytes).
- DB tests with `clean_vault` and `executor_sessions`, each `init_key` in `async with executor_sessions() as s: ...; await s.commit()`:
  - `test_no_file_and_no_key_creates_and_registers`: `CREATED`; the file exists 0600; one active row equal to the file's public half.
  - `test_a_file_and_no_key_registers_the_files_key`: `REGISTERED`.
  - `test_a_file_and_its_key_are_confirmed`: `CONFIRMED`; still one row.
  - `test_a_file_and_another_key_are_refused`: register key A, file B, then `MasterKeyMismatch`.
  - `test_a_key_and_no_file_is_refused_and_makes_no_file`: `MasterKeyFileError`; the path still does not exist.
  - `test_a_second_active_key_is_refused_by_the_database`: as the owner, inserting a second row with `retired_at` NULL raises `vault_keys_one_active_idx`.
  - `test_registering_writes_the_audit_event_without_key_material` (with `empty_audit_log`): one `audit_log` row with action `vault.key.registered`, actor `("system", "executor")`, `target_type == "vault_key"`, and `result_detail["fingerprint"] == fingerprint(public)`. Neither the public half's hex nor the file's bytes' hex appears in `row::text`.
  - `test_the_api_role_cannot_register_a_key`: insert into `vault_keys` via `SessionLocal` raises `42501`.

**Run:** `megoocolab-runner services run test -- uv run pytest tests/vault/test_vault_keys.py tests/vault/test_vault_crypto.py`. It fails first. Implement R5, then run again: it passes.

**Commit:** `feat(vault): the executor keeps the master key in a 0600 file and registers its public half`.

### 7. python -m app.vault.cli init-key

**Files:** create `backend/app/vault/cli.py` and `backend/tests/vault/test_vault_cli.py`.

`cli.py`, modelled on `app/ssh/cli.py`:
- argparse prog `python -m app.vault.cli`, with the subcommand `init-key` ("Make the vault's master key if there is none and register its public half, as megooitadmin_executor").
- It reads `get_settings().database_executor_url`. When that is unset it prints `DATABASE_EXECUTOR_URL is not set: init-key runs as megooitadmin_executor.` to stderr and exits 1.
- `asyncio.run(_init())` creates an engine with NullPool, opens an `AsyncSession`, calls `keys.init_key`, commits and disposes.
- Output per result:
  - CREATED: `Created the vault's master key in {path} and registered its public half ({fp}). Back this file up: without it no stored secret can be opened.`
  - REGISTERED: `Registered the public half of the vault's master key in {path} ({fp}).`
  - CONFIRMED: `The vault's master key in {path} matches the registered one ({fp}).`
- `VaultError` prints its message to stderr and exits 1. Output never holds a URL.

**Test first** (`clean_vault`, `subprocess.run([sys.executable, "-m", "app.vault.cli", "init-key"], cwd=BACKEND, env={**os.environ, "VAULT_MASTER_KEY_FILE": str(tmp_path / "vault" / "master.key")}, ...)`):
- `test_init_key_creates_then_confirms`: the first run exits 0 with `Created`; the second exits 0 with `matches`.
- `test_init_key_without_the_file_but_with_a_key_exits_1`: after a create, delete the file. The next run exits 1, its stderr says `Restore`, and no file is made.
- `test_init_key_without_the_executor_url_exits_1`.
- `test_init_key_never_prints_the_url`: no `@localhost` in either stream.

**Run:** `megoocolab-runner services run test -- uv run pytest tests/vault/test_vault_cli.py tests/vault/test_vault_keys.py`. It fails first, then passes.

**Commit:** `feat(vault): init-key makes the master key once and registers it as the executor`.

### 8. SecretBackend and its PostgreSQL store

**Files:** create `backend/app/vault/backend.py` (R6) and `backend/tests/vault/test_vault_backend.py`. Add `async def api_backend()` (yields `DatabaseSecretBackend(SessionLocal())`) and `async def register_test_key() -> MasterKey` (generates a key and inserts its row as the owner) to `backend/tests/vault_helpers.py`.

**Test first** (`clean_vault`, `executor_sessions`):
- `test_the_api_role_stores_a_value_and_the_executor_opens_it`: `make_secret`; `put` through a `SessionLocal` session, then commit; `get` through an executor session with `private_half=key` returns `SecretValue(b"...")`. Its `vault_key_id` is the active key.
- `test_put_replaces_the_value_with_a_new_data_key`: the second put gives different `wrapped_key` and `ciphertext` (read as the owner), and `get` returns the new value.
- `test_get_on_the_api_side_is_refused_before_any_query`: `DatabaseSecretBackend(session).get(id)` raises `NoPrivateKey`. Use a session whose `execute` is monkeypatched to fail, to prove no query ran.
- `test_the_api_role_cannot_select_the_encrypted_columns`: `select(SealedValue)` as the API raises `42501`.
- `test_put_without_a_master_key_raises_no_master_key_and_stores_nothing`.
- `test_get_of_a_secret_without_a_value_raises_secret_not_found`.
- `test_a_deleted_secret_takes_its_value`: delete the secret as the API; then no `secret_values` row remains, and `delete()` returns None.
- `test_a_value_over_64_kib_is_refused_before_any_write`: raises `ValueTooLarge`.
- `test_another_master_key_cannot_open`: raises `ValueUndecryptable`.
- `test_database_secret_backend_is_a_secret_backend`: a typed assignment `backend: SecretBackend = DatabaseSecretBackend(session)` plus `hasattr` checks for put, get and delete.

**Run:** `megoocolab-runner services run test -- uv run pytest tests/vault/test_vault_backend.py tests/vault/test_vault_crypto.py tests/vault/test_vault_keys.py`. It fails first, then passes.

**Commit:** `feat(vault): SecretBackend stores sealed values that only the executor can open`.

### 9. The vault-storage security suite proves only the executor reads the encrypted columns

**Files:** extend `backend/tests/security/test_vault_storage.py`; modify `AGENTS.md`.

**Tests** (use `clean_vault`, `executor_sessions`, `vault_helpers`):
- `test_the_api_role_is_denied_the_encrypted_columns`, parametrized `wrapped_key`, `ciphertext`: `SELECT <col> FROM secret_values` as the API raises `42501`. Also `SELECT * FROM secret_values` raises `42501`.
- `test_the_collector_and_logs_roles_are_denied_every_vault_table`: parametrized over the two roles × five tables, `SET LOCAL ROLE` from an owner session, then `SELECT 1 FROM <t>` raises `42501`.
- `test_only_the_executor_role_can_select_the_encrypted_columns`: as the owner, select `rolname FROM pg_roles r WHERE NOT r.rolsuper AND r.rolname NOT LIKE 'pg\_%' AND r.oid <> (SELECT relowner FROM pg_class WHERE relname = 'secret_values' AND relnamespace = 'public'::regnamespace) AND (has_column_privilege(r.oid, 'public.secret_values', 'wrapped_key', 'SELECT') OR has_column_privilege(r.oid, 'public.secret_values', 'ciphertext', 'SELECT'))`; the result is `["megooitadmin_executor"]`. Built-in `pg_*` roles are left out; a role that is a member of `pg_read_all_data` would still show up here.
- `test_the_executor_role_decrypts_what_the_api_role_stored`: a real executor login, through `executor_sessions`.
- `test_the_api_role_cannot_forge_or_erase_a_use`: INSERT, UPDATE and DELETE on `secret_usage` each raise `42501`.
- `test_the_api_role_cannot_add_a_master_key` and `test_the_api_role_cannot_change_a_secrets_group`: `UPDATE secrets SET server_group_id` raises `42501`.
- `test_the_executor_role_cannot_write_secrets_values_or_grants`: INSERT, UPDATE and DELETE on the three tables raise `42501`.
- `test_the_executor_role_can_record_a_use`: plain SQL `INSERT` without RETURNING.
- `test_a_canary_value_appears_nowhere_in_the_database`:
  - `canary = b"mita40-canary-" + os.urandom(8).hex().encode()`; put it as the API.
  - As the owner, for each of the five tables run `SELECT t::text FROM <t> t`.
  - None of `canary`, `base64.b64encode(canary)`, `canary.hex()` or `base64.urlsafe_b64encode(canary)` (decoded to str) appears in any row.

**Run:** `megoocolab-runner services run test -- uv run pytest tests/security/test_vault_storage.py tests/security/test_db_privileges.py`. Then the whole security target: `make test-security`.

`AGENTS.md`: add "vault-storage" to the list of security suites, with one sentence. It covers: only `megooitadmin_executor` selects `secret_values.wrapped_key` and `ciphertext`; the API seals but never opens; a stored canary appears nowhere in the database; a group secret stays on its group's servers.

**Commit:** `test(security): only the executor role can read and decrypt a stored secret`.

## Final verification

From `backend/`:

1. `megoocolab-runner services run test -- uv run pytest`: the full backend suite. The project documents no parallel form, and `pytest-xdist` is not a dependency, so this is the full-suite command.
2. `make test-security` (from the repository root): every security suite, the new vault-storage one included.
3. `megoocolab-runner services run image -- uv run pytest -m docker`: the image starts with the new migration and the extra password step.
4. `megoocolab-runner services run migrate -- sh -c 'uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head'`: 0020 goes down and up.

The "done when" is met when `test_the_api_role_is_denied_the_encrypted_columns`, `test_only_the_executor_role_can_select_the_encrypted_columns` and `test_the_executor_role_decrypts_what_the_api_role_stored` pass.
