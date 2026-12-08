# MITA-44 plan: every credential vault-held behind one vault door, and a canary suite that proves it

## Goal

Make the platform's SSH key, desktop passwords, channel secrets, recording keys and authenticator secrets vault-held. Only the executor opens them, through a new vault door. A canary suite in `make test-security` proves that no value leaks.

## Architecture

The executor's process serves a second FastAPI app, the vault door. It listens on its address on a new internal network, `vault`, port 8101, and each of the three callers (backend, collector, logs worker) has its own token. The executor reads each sealed blob itself by ID, records the opening in `vault_openings` first, and then answers.

Each caller has a small client, `app/vault/door.py`. Callers seal new values with the public half (`app/vault/sealing.py`). A re-seal task in the backend rewrites the old `AUTH_SECRET_KEY` blobs once, and a takeover in the executor moves the old SSH key file into `platform_ssh_keys`.

## Conventions every step follows

- Commands run from `backend/` unless they start with `cd`. Backend tests: `megoocolab-runner services run test -- uv run pytest <files> -q`. Migration checks: the `migrate` set (AGENTS.md). Image tests: `megoocolab-runner services run image -- uv run pytest -m docker <file> -k <expr>`. Stack tests: `megoocolab-runner services run stack -- uv run pytest -m stack tests/test_stack.py -k <expr>`.
- The backend has no linter or type checker configured; the frontend's are `npx tsc --noEmit` and `npx eslint <files>`. `pytest-xdist` is not installed, so focused runs list their files.
- Write the test first and watch it fail, then implement (AGENTS.md).
- Commit subjects are `type(area): sentence`. The body says why. It ends with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Never print, log, put in an audit event or put in an exception message any value, code, token or key material.

## File map

| File | Responsibility |
|---|---|
| `backend/app/vault/crypto.py` (modify) | `seal_blob`, `open_blob`, `is_sealed_blob`, `blob_key_id` (C1) |
| `backend/app/vault/sealing.py` (new) | `seal_value()` for callers through their own session (C2) |
| `backend/app/vault/models.py` (modify) | `PlatformSshKey`, `VaultOpening` (C3) |
| `backend/migrations/versions/0023_vault_door.py` (new) | The two tables and all grants (C3) |
| `backend/app/core/config.py` (modify) | The vault settings (C4); `AUTH_SECRET_KEY` becomes optional, with empty counted as unset |
| `backend/app/vault/platform_key.py` (new) | The executor's side of the SSH key: store, open, make, takeover (C5) |
| `backend/app/executor/vault_auth.py` (new) | The token check, telling which caller sent the token, and `vault.access_denied` (C6) |
| `backend/app/executor/openings.py` (new) | The allow-list and the five steps of an opening (C6) |
| `backend/app/executor/vault_door.py` (new) | `create_vault_app()`: six routes and health (C6) |
| `backend/app/executor/audit.py` (modify) | `vault_access_denied()`, and the two `platform.ssh_key.*` builders |
| `backend/app/executor/__main__.py`, `main.py`, `health.py` (modify) | Takeover at start, two servers, `vault_address()`, health of both doors |
| `backend/app/vault/door.py` (new) | The callers' client (C7) and the re-seal flag |
| `backend/app/ssh/keys.py` (rewrite) | Holds the key in memory: `client_key`, `hold`, `forget`, `public_key(session)` (C8) |
| `backend/app/ssh/client.py`, `ssh/cli.py`, `inventory/server_router.py`, `collector/stream.py` (modify) | Use the holder; the new `KeyUnavailable` reason `vault_unavailable` |
| `backend/app/inventory/connection_schemas.py`, `logs/schemas.py`, `logs/protocol.py`, `processes/schemas.py`, `remote/terminal.py` (modify) | Add the `vault_unavailable` reason |
| `backend/app/desktop/accounts.py`, `desktop/socket.py` (modify); `desktop/crypto.py` (delete) | Desktop passwords through the vault |
| `backend/app/notify/service.py`, `notify/sender.py` (modify); `notify/crypto.py` (delete) | Channel secrets through the vault |
| `backend/app/remote/sessions.py`, `remote/router.py`, `remote/recording_crypto.py` (modify) | Recording keys through the vault |
| `backend/app/auth/service.py`, `auth/actions.py`, `remote/verification.py` (modify); `auth/crypto.py` (delete) | Code checks inside the executor |
| `backend/app/vault/legacy.py` (new, grows in steps 13–16) | The four old open functions, moved here. Only `reseal.py` imports it |
| `backend/app/vault/reseal.py` (new) | The re-seal pass and task (C9) |
| `backend/app/main.py`, `backend/docker-entrypoint.sh` (modify) | Re-seal task; no `AUTH_SECRET_KEY` check; no `ensure-key` |
| `docker-compose.yml`, `Makefile`, `.env.example`, `megoocolab.toml`, `tools/stacks/dev.env`, `tools/stacks/e2e.env`, `tools/test-services/docker-compose.image.yml` (modify) | The network, tokens, volumes, health and `.env` rules |
| `backend/tests/conftest.py`, `tests/vault_door_helpers.py` (new), `tests/fake_server.py` (modify) | The `vault_door` fixture, the session `platform_ssh_key` fixture, the fake server authorized with it |
| `backend/tests/security/canary.py`, `tests/security/test_canary.py` (new) | The canary suite |
| `frontend/src/lib/auth/messages.ts`, `lib/servers.ts`, `lib/terminal/protocol.ts`, `lib/desktop/protocol.ts`, `lib/logs/listing.ts`, `lib/workloads.ts`, `components/audit/recording-player.tsx` (modify) | The new texts (T1–T6) |
| `README.md`, `docs/server-setup.md`, `AGENTS.md` (modify) | Backup, upgrade, executor-down and check notes |

## Contracts (the steps refer to these)

### C1: sealed blobs (`app/vault/crypto.py`, added to)

```python
BLOB_MARKER = b"MGVAULT\x01"          # 8 bytes
PURPOSES = frozenset({"ssh-key", "desktop-password", "channel-secret", "email-password", "recording-key", "totp-secret"})
_BLOB_INFO = b"megooitadmin vault "    # HPKE info = _BLOB_INFO + label
_LENGTH_SIZE = 2                        # wrapped key length, big-endian

def _label(purpose: str, bound_to: str) -> bytes:
    """f"{purpose}:{bound_to}".encode(); ValueError for an unknown purpose or an empty bound_to."""
def is_sealed_blob(blob: bytes | None) -> bool:     # len > 26 and starts with BLOB_MARKER
def blob_key_id(blob: bytes) -> UUID:               # ValueUndecryptable if not a sealed blob
def seal_blob(public_half: hpke.MLKEM1024P384PublicKey, vault_key_id: UUID, purpose: str, bound_to: str, value: bytes) -> bytes:
    # 1..MAX_VALUE_SIZE else ValueTooLarge; data key 32 B; nonce 12 B; ct = nonce + AESGCM(data_key).encrypt(nonce, value, label)
    # wrapped = _suite().encrypt(data_key, public_half, _BLOB_INFO + label)
    # return BLOB_MARKER + vault_key_id.bytes + len(wrapped).to_bytes(2, "big") + wrapped + ct
def open_blob(key: MasterKey, purpose: str, bound_to: str, blob: bytes) -> bytes:
    # any failure (not sealed, short, bad length, InvalidTag, ValueError, data key not 32 B) -> ValueUndecryptable
```

`bound_to` is always a string: `str(uuid)` for a row, and `"notification_email"` for the email password. `open_blob` does not compare the blob's key ID with anything, because only one master key exists until rotation (deferred).

### C2: sealing (`app/vault/sealing.py`)

```python
EMAIL_ROW = "notification_email"
async def seal_value(session: AsyncSession, purpose: str, bound_to: UUID | str, value: bytes) -> bytes:
    """Seals with the active vault_keys row through the caller's session. No active row -> keys.NoMasterKey. Never commits."""
```

### C3: migration `0023_vault_door.py` and models

Models in `app/vault/models.py`, matching the migration exactly (`test_the_models_match_the_migrations`):

- `PlatformSshKey` (`platform_ssh_keys`): `id` Uuid PK (default uuid4), `public_key` Text, `sealed` LargeBinary, `origin` Text, `created_at` timestamptz `server_default=now()`. Constraints: `platform_ssh_keys_pkey`, `platform_ssh_keys_origin_check` (`origin IN ('created', 'taken_over')`), and the unique index `platform_ssh_keys_one_row_idx` on the expression `((true))`.
  - If autogenerate cannot compare an expression index, keep the index in the migration and leave it out of the model. Say so in a comment.
- `VaultOpening` (`vault_openings`): `id` Uuid PK, `kind` Text, `target_id` Uuid nullable, `caller` Text, `opened_at` timestamptz `server_default=now()`. Constraints: `vault_openings_pkey`, `vault_openings_kind_check` (the five kinds without `totp-secret`), `vault_openings_caller_check` (`backend`, `collector`, `logs`), and the index `vault_openings_opened_at_idx`.

Grants, one `op.execute` each, in the style of `0020_vault.py`:

```sql
GRANT SELECT (id, public_key, origin, created_at) ON platform_ssh_keys TO megooitadmin_api
GRANT SELECT ON vault_openings TO megooitadmin_api
GRANT SELECT, INSERT, DELETE ON platform_ssh_keys TO megooitadmin_executor
GRANT INSERT ON vault_openings TO megooitadmin_executor
GRANT SELECT (id, password) ON server_desktop_accounts TO megooitadmin_executor
GRANT SELECT (id, secret) ON notification_channels TO megooitadmin_executor
GRANT SELECT (id, password) ON notification_email TO megooitadmin_executor
GRANT SELECT (id, recording_key) ON remote_sessions TO megooitadmin_executor
GRANT SELECT (id, totp_secret, totp_pending_secret) ON users TO megooitadmin_executor
```

`downgrade()` revokes the column grants in reverse order and drops both tables. Register the models in `app/models.py` if the vault models are not already imported there.

### C4: settings (`app/core/config.py`)

```python
vault_token_backend: str | None = Field(default=None, repr=False)
vault_token_collector: str | None = Field(default=None, repr=False)
vault_token_logs: str | None = Field(default=None, repr=False)
vault_door_port: int = Field(default=8101, ge=1, le=65535)
vault_door_host: str = "vault-door"
vault_token: str | None = Field(default=None, repr=False)   # the caller's own token
vault_door_url: str = "http://vault-door:8101"
vault_reseal: bool = True
```

`tests/conftest.py` sets `VAULT_RESEAL=false`.

### C5: platform key (`app/vault/platform_key.py`, executor side)

```python
PURPOSE = "ssh-key"
CREATED, TAKEN_OVER = "platform.ssh_key.created", "platform.ssh_key.taken_over"
KEY_COMMENT = "megooitadmin"
class KeyFileError(VaultError): ...       # not a file / readable by others: today's messages from ssh/keys._check_file
class TakeoverFailed(VaultError): ...
class PlatformKeyMissing(VaultError): ...
class Outcome(StrEnum): PRESENT="present"; CREATED="created"; TAKEN_OVER="taken_over"; FILE_REMOVED="file_removed"; CONFLICT="conflict"

def check_key_file(path: Path) -> None
def fingerprint(key: asyncssh.SSHKey) -> str                       # key.get_fingerprint("sha256")
async def store(session, private_openssh: bytes, public_line: str, origin: str) -> UUID
    # new id first, sealed = await sealing.seal_value(session, PURPOSE, row_id, private_openssh); add; flush; no commit
async def read_sealed(session) -> PlatformSshKey | None
async def open_key(session, master_key: MasterKey) -> tuple[bytes, str]   # (private OpenSSH bytes, public line); PlatformKeyMissing
async def ensure(sessions: async_sessionmaker[AsyncSession], master_key: MasterKey, path: Path) -> tuple[Outcome, str]
    # the five takeover cases of the design; returns the outcome and the fingerprint
```

The takeover stores the file's bytes verbatim. The proof opens the stored row in a new session and compares the opened bytes with the file's bytes using `hmac.compare_digest`. Cases 4 and 5 instead compare public keys, `asyncssh.import_private_key(x).export_public_key("openssh")`. A key made fresh comes from `asyncssh.generate_private_key("ssh-ed25519", comment=KEY_COMMENT)`.

The events use `Actor.system("executor")`, `Target(type="platform_ssh_key", id=str(row_id))` and `result_detail={"fingerprint": fp}`.

### C6: the vault door (executor)

- **`app/executor/vault_auth.py`**
  - `CALLERS = ("backend", "collector", "logs")`
  - `check_vault_tokens(settings) -> None` raises `RuntimeError` naming the variable. Examples: `"VAULT_TOKEN_COLLECTOR must be set, at least 32 characters"`, `"VAULT_TOKEN_BACKEND and VAULT_TOKEN_LOGS must be different"`.
  - `async def caller_of(request) -> str` compares the `Authorization` header with `Bearer <token>` for all three tokens, always all three, using `hmac.compare_digest`. On no match it records `vault_access_denied(source_of(request))`, commits, and raises `HTTPException(401, "invalid_token")`.
- **`app/executor/openings.py`**

  ```python
  ALLOWED: dict[str, frozenset[str]] = {"backend": frozenset(KINDS | {"totp-check"}), "collector": frozenset({"ssh-key"}), "logs": frozenset({"ssh-key"})}
  KINDS = frozenset({"ssh-key", "desktop-password", "channel-secret", "email-password", "recording-key"})
  class OpeningFailed(Exception): status: int; detail: str
  class Openings:
      def __init__(self, sessions, master_key: MasterKey) -> None
      async def require(self, request, caller: str, kind: str) -> None      # 403 not_allowed + vault_access_denied(source, caller, kind)
      async def open(self, caller: str, kind: str, target_id: UUID | None) -> bytes
          # read blob (404 not_found if no row or NULL) -> not sealed: 409 not_resealed
          # -> INSERT vault_openings + COMMIT (SQLAlchemyError: 503 database_unavailable, nothing opened)
          # -> crypto.open_blob (ValueUndecryptable: 409 undecryptable)
      async def totp_check(self, user_id: UUID, code: str, pending: bool, last_step: int | None) -> int | None
          # reads users.totp_pending_secret if pending else totp_secret; same 404/409 rules; no row written;
          # step = totp.verify(secret, code, last_step, clock.now())   (from app.auth import clock, totp)
  ```

  Blob locations: `ssh-key` is the single `platform_ssh_keys.sealed`, bound to `str(row.id)`. `desktop-password` is `server_desktop_accounts.password`. `channel-secret` is `notification_channels.secret`. `email-password` is `notification_email.password`, bound to `"notification_email"`. `recording-key` is `remote_sessions.recording_key`. Read each with `select(Model.id, Model.column)` only, because the executor has column grants.
- **`app/executor/vault_door.py`**: `create_vault_app(settings: Settings | None = None, *, sessions=None, private_half: MasterKey) -> FastAPI`.
  - Built with `docs_url=None, redoc_url=None, openapi_url=None`, and calls `check_vault_tokens(settings)`.
  - A middleware sets `Cache-Control: no-store` on every answer.
  - Routes and bodies (pydantic, `extra="forbid"`):

    | Route | Body | Answer |
    |---|---|---|
    | `POST /internal/openings/ssh-key` | none | `{"private_key": str, "public_key": str}` |
    | `POST /internal/openings/desktop-password` | `{"account_id": UUID}` | `{"password": str}` |
    | `POST /internal/openings/channel-secret` | `{"channel_id": UUID}` | `{"secret": str}` |
    | `POST /internal/openings/email-password` | none | `{"password": str}` |
    | `POST /internal/openings/recording-key` | `{"session_id": UUID}` | `{"key": base64 str}` |
    | `POST /internal/openings/totp-check` | `{"user_id": UUID, "code": str (1..16), "pending": bool, "last_step": int \| None}` | `{"step": int \| None}` |
    | `GET /internal/health` | | 200 `{"status":"ok"}` after `SELECT 1`; 503 `database_unavailable` |

  - Logging is `logger.info("vault door: %s %s %s", caller, kind, outcome)` with logger `app.executor.vault`, and never a value.
- **`app/executor/audit.py`**
  - `VAULT_ACCESS_DENIED = "vault.access_denied"`
  - `vault_access_denied(source, caller: str | None = None, kind: str | None = None) -> Event` with actor `EXECUTOR`, result FAILURE, and `result_detail={"caller":…, "kind":…}` only when known.

### C7: the callers' client (`app/vault/door.py`)

```python
class VaultUnavailable(VaultError)      # timeout, transport error, 401, 403, 422, 5xx, no VAULT_TOKEN
class OpeningNotFound(VaultError)       # 404
class NotResealed(VaultError)           # 409 not_resealed
class OpeningUndecryptable(VaultError)  # 409 undecryptable
TIMEOUT = 5.0
class VaultDoor:
    def __init__(self, url: str, token: str | None, *, transport: httpx.AsyncBaseTransport | None = None, timeout: float = TIMEOUT)
    async def ssh_key(self) -> tuple[SecretValue, str]               # (private OpenSSH bytes, public line)
    async def desktop_password(self, account_id: UUID) -> SecretValue
    async def channel_secret(self, channel_id: UUID) -> SecretValue  # the JSON text, as bytes
    async def email_password(self) -> SecretValue
    async def recording_key(self, session_id: UUID) -> SecretValue   # raw 32 bytes (base64-decoded)
    async def totp_check(self, user_id: UUID, code: str, *, pending: bool, last_step: int | None) -> int | None
def door() -> VaultDoor            # built once from settings (vault_door_url, vault_token), unless use_door() set one
def use_door(door: VaultDoor | None) -> None
def mark_resealed() -> None; def resealed() -> bool; def unmark_resealed() -> None   # the last one is for tests
def reason_of(error: VaultError) -> str
    # VaultUnavailable -> "vault_unavailable"; NotResealed -> "undecryptable" if resealed() else "vault_unavailable";
    # OpeningUndecryptable -> "undecryptable"; OpeningNotFound -> "not_found"
```

A 401 logs at ERROR level that the vault door refused this caller's token. A 403 logs that the caller is not allowed that kind. Each call logs the kind and the outcome at DEBUG, and never a value.

### C8: the SSH key holder (`app/ssh/keys.py`, rewritten)

```python
def hold(key: asyncssh.SSHKey) -> None
def forget() -> None
async def client_key() -> asyncssh.SSHKey   # held key, else one door().ssh_key() under an asyncio.Lock, imported, held; raises VaultError
class KeyNotReady(RuntimeError)
async def public_key(session: AsyncSession) -> str   # SELECT public_key FROM platform_ssh_keys; no row -> KeyNotReady
```

`app/ssh/client.py` gains `class KeyUnavailable(SshFailure): reason = "vault_unavailable"`. In `connect()`, `client_key = await keys.client_key()` sits before the `try`, as today, wrapped as `except VaultError: raise KeyUnavailable() from None`.

### C9: the re-seal (`app/vault/reseal.py`, backend)

```python
RESEALED = "vault.resealed"
COLUMNS = (("desktop-password", ServerDesktopAccount, "password"), ("channel-secret", NotificationChannel, "secret"),
           ("email-password", NotificationEmail, "password"), ("recording-key", RemoteSession, "recording_key"),
           ("totp-secret", User, "totp_secret"), ("totp-secret", User, "totp_pending_secret"))
@dataclass class Counts: resealed: dict[str, int]; unreadable: dict[str, int]   # keyed by purpose
async def reseal_pass(sessions=SessionLocal, *, batch: int = 100) -> Counts | None   # None: no active master key
async def run(sessions=SessionLocal, *, poll: float = 5.0) -> Counts                 # waits, one pass, mark_resealed()
```

### C10: the test fixtures

`tests/vault_door_helpers.py` holds:

- `BACKEND_TOKEN = "b" * 40`, `COLLECTOR_TOKEN = "c" * 40` and `LOGS_TOKEN = "l" * 40`.
- `vault_settings()`, which copies the settings with the three tokens.
- `vault_app(executor_sessions)`, which returns `create_vault_app(vault_settings(), sessions=..., private_half=keys.load_key_file())`.
- `vault_client(app, token)`, an httpx `AsyncClient` over `ASGITransport(app, client=("127.0.0.1", 50000))`.
- `caller_door(app, token=BACKEND_TOKEN)`, a `VaultDoor("http://vault-door", token, transport=ASGITransport(app, ...))`.
- `open_column(purpose, bound_to, blob)`, which opens a blob with `keys.load_key_file()` for the tests' own asserts.
- `forget_master_key()`, which runs `DELETE FROM vault_keys` as the owner.

`conftest.py` gets:

- The function fixture `vault_door(clean_vault, executor_sessions)`. It runs `vault.keys.init_key`, then `use_door(caller_door(vault_app(...)))`, and calls `use_door(None)` on teardown. From step 11 on it also puts the session's platform key row back if the table is empty.
- The `api` fixture, which now depends on `vault_door`.
- The session fixture `platform_ssh_key(database_at_head)`. It is sync and uses `asyncio.run` with its own NullPool engine on `DATABASE_EXECUTOR_URL`. As the owner it deletes `secrets`, `vault_keys` and `platform_ssh_keys`. Then it runs `init_key`, then `platform_key.ensure(...)` with a path that does not exist, then `open_key`, then `ssh.keys.hold(...)`. It returns `TestPlatformKey(key, openssh: bytes, public_line: str)`.
- The `fake_server` fixture, which depends on `platform_ssh_key` and calls `fake_server.start(platform_ssh_key.public_line)`.

## Texts (mockup v1, section 5)

The mockup itself is not reachable from this session. These texts follow its six slots, and the reviewer should replace any that differs from the approved mockup:

- **T1, the sign-in code step and every code check:** "Your code cannot be checked right now: the vault is not answering. Try again in a moment, or use a recovery code."
- **T2, terminals, files, logs, processes and connection tests:** "The platform's SSH key cannot be read right now: the vault is not answering. Try again in a moment." Connection-reason title: "The vault is not answering".
- **T3, desktops:** "The account's password cannot be read right now: the vault is not answering. Try again in a moment."
- **T4, the recording player when the vault is unavailable:** "This recording cannot be opened right now: the vault is not answering. Try again in a moment."
- **T5, the recording player when the recording is undecryptable:** "This recording cannot be read: its key does not open in the vault." This replaces the AUTH_SECRET_KEY text.
- **T6, channel tests and the delivery list:** "The saved secret could not be read: the vault was not answering."

## Steps

### 1. Compose: the vault network, and proof that vault-door is the executor's address on it

- **Files:** `docker-compose.yml` and `backend/tests/test_stack.py`.
- **Compose:** add the network `vault: {internal: true}`. The executor joins it with `aliases: [vault-door]` (long network syntax for the executor only). `backend`, `collector` and `logs` add `vault` to their lists. Add a comment: "the vault door: only the backend, the collector and the logs worker reach the executor here."
- **Tests first,** in `test_stack.py`:
  - Update `NETWORKS`: `vault` for backend, collector, logs and executor.
  - Rename the internal test to `test_core_exec_sandbox_desktop_and_vault_are_internal_and_edge_servers_and_desktop_egress_are_not`. The set of networks gains `vault`, and so does the internal set.
  - New `test_the_vault_network_holds_exactly_the_executor_and_its_three_callers`.
  - New `test_vault_door_resolves_to_the_executors_address_on_vault`. Inside the executor, `python -c "import socket; print(socket.gethostbyname('vault-door'))"` must equal the executor container's `NetworkSettings.Networks["<project>_vault"].IPAddress` from `docker inspect`. The same name, resolved from `backend`, gives the same address.
- **Run:** `megoocolab-runner services run stack -- uv run pytest -m stack tests/test_stack.py -k "network or vault"`. Expected first: fail, no `vault`. Then pass.
- **If the alias does not resolve to the vault address,** stop and report. The design's fallback is a setting naming the address, and it is a design change.
- **Commit:** `feat(stack): a vault network joins the executor with its three callers`.

### 2. Sealed blobs and sealing through a caller's session

- **Files:** `backend/app/vault/crypto.py` (C1), the new `backend/app/vault/sealing.py` (C2), `backend/tests/vault/test_vault_crypto.py`, the new `backend/tests/vault/test_vault_sealing.py`, and the new fixture `backend/tests/fixtures/vault_blob_kat.json`.
- **Tests first,** pure, with the module `key` fixture:
  - `test_a_sealed_blob_opens_to_the_same_value`
  - `test_another_purpose_does_not_open_it`
  - `test_another_row_does_not_open_it`
  - `test_another_master_key_does_not_open_it`
  - `test_a_changed_byte_does_not_open_it`, over every 97th byte
  - `test_the_marker_and_key_id_are_read`
  - `test_an_old_blob_is_not_a_sealed_blob` (`os.urandom(12) + os.urandom(40)`, and `None`)
  - `test_an_unknown_purpose_or_empty_row_is_refused`
  - `test_an_empty_or_too_large_value_is_refused`
  - `test_the_blob_known_answer_opens`: the JSON holds `private_half`, `vault_key_id`, `purpose: "desktop-password"`, `bound_to` (a UUID string), `blob` and `value` in hex; `value == b"megooitadmin blob known answer"`. Generate it once with a short script using `generate_master_key`, `private_half_bytes` and `seal_blob`, and commit the JSON.
- **Sealing tests** (DB, `clean_vault`; use `vault_helpers.register_test_key()`, which returns the master key):
  - `test_seal_value_uses_the_active_key`: `blob_key_id` equals the active row's id, and `open_blob` gives the value back.
  - `test_seal_value_without_a_master_key_raises_no_master_key`.
  - Both run through an API-role session (`app.core.db.SessionLocal`).
- **Run:** `megoocolab-runner services run test -- uv run pytest tests/vault/test_vault_crypto.py tests/vault/test_vault_sealing.py -q`. Expected first: ImportError. Then pass.
- **Commit:** `feat(vault): a sealed blob binds its purpose and its row`.

### 3. Migration 0023: platform_ssh_keys, vault_openings and the executor's column grants

- **Files:**
  - the new `backend/migrations/versions/0023_vault_door.py`
  - `backend/app/vault/models.py` (C3)
  - `backend/tests/security/test_db_privileges.py`
  - `backend/tests/test_migrations.py`
  - `backend/tests/security/test_vault_storage.py`
- **Tests first:**
  - **`test_db_privileges.py`:**
    - `API_GRANTS`: `"platform_ssh_keys": frozenset()` and `"vault_openings": frozenset({"SELECT"})`.
    - `API_COLUMN_GRANTS`: `("platform_ssh_keys", c, "SELECT")` for `id`, `public_key`, `origin` and `created_at`.
    - `EXECUTOR_GRANTS`: `"platform_ssh_keys": {"SELECT","INSERT","DELETE"}` and `"vault_openings": {"INSERT"}`.
    - `EXECUTOR_COLUMN_GRANTS`: the SELECT column grants of C3.
  - **`test_migrations.py`:** `test_0023_goes_down_and_up_again`. After `downgrade 0022`, `to_regclass` of both tables is null and `has_column_privilege('megooitadmin_executor','users','totp_secret','SELECT')` is false. After `upgrade_to_head()` all of that holds again. Use the `try/finally` pattern of the 0021 test.
  - **`test_vault_storage.py`:**
    - `test_only_the_executor_selects_platform_ssh_keys_sealed`: the API role selecting `sealed` gets 42501, and `public_key` works.
    - `test_the_api_cannot_add_a_vault_openings_row`: 42501.
    - `test_a_second_platform_key_row_is_refused`: as the owner, a UniqueViolation.
- **Generate the migration:** `make migration name=vault_door` from the repository root. Then hand-write the grants and the named constraints.
- **Run:**
  - `megoocolab-runner services run migrate -- sh -c 'uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head'`
  - `megoocolab-runner services run test -- uv run pytest tests/security/test_db_privileges.py tests/security/test_vault_storage.py tests/test_migrations.py -q`
- **Commit:** `feat(vault): tables for the platform's SSH key and for openings`.

### 4. Settings for the vault door, its tokens and the re-seal

- **Files:** `backend/app/core/config.py` (C4), the new `backend/app/executor/vault_auth.py` (only `CALLERS` and `check_vault_tokens` in this step), `backend/tests/test_settings.py`, the new `backend/tests/executor/test_vault_auth.py`, and `backend/tests/conftest.py` (`VAULT_RESEAL=false`).
- **Tests first:**
  - `test_the_vault_settings_have_their_defaults`: port 8101, host `vault-door`, url `http://vault-door:8101`, `vault_reseal` True, tokens None.
  - `test_the_vault_tokens_are_never_in_a_repr`: neither the values nor the field names appear in `repr()`.
  - In `test_vault_auth.py`:
    - `test_three_good_tokens_pass`
    - `test_a_missing_token_stops_the_start` (parametrized over the three variables; the message names the variable)
    - `test_a_short_token_stops_the_start` (31 characters)
    - `test_two_equal_tokens_stop_the_start` (both names in the message, and no value)
- **Run:** `megoocolab-runner services run test -- uv run pytest tests/test_settings.py tests/executor/test_vault_auth.py -q`
- **Commit:** `feat(executor): settings and token rules for the vault door`.

### 5. The platform's SSH key on the executor's side: make it, take it over, open it

- **Files:** the new `backend/app/vault/platform_key.py` (C5), `backend/app/executor/audit.py` (two builders, `ssh_key_created(row_id, fp)` and `ssh_key_taken_over(row_id, fp)`), and the new `backend/tests/vault/test_platform_key.py`.
- **Tests first,** with the `executor` fixture for a registered master key, `executor_sessions`, a `tmp_path` key file written with `asyncssh.generate_private_key(...).export_private_key("openssh")` at mode 0600, and an owner `DELETE FROM platform_ssh_keys` at the start of each test:
  - `test_a_fresh_install_makes_a_key_and_records_created`: outcome CREATED; the row's origin is `created`; one `platform.ssh_key.created` event with `{"fingerprint": "SHA256:…"}`.
  - `test_a_row_and_no_file_changes_nothing`: PRESENT, and no event.
  - `test_a_file_is_taken_over_proven_and_deleted`: TAKEN_OVER; the file is gone; `open_key` gives the file's bytes; the event is recorded.
  - `test_a_failed_proof_leaves_the_file_and_no_row`: monkeypatch `platform_key.open_key` to return other bytes. Expect `TakeoverFailed`, the file still there, no row, and no event.
  - `test_a_row_and_the_same_file_deletes_the_file`: FILE_REMOVED.
  - `test_a_row_and_another_file_keeps_both_and_warns`: CONFLICT; both are kept; a WARNING record names the path and no key material.
  - `test_a_file_readable_by_others_is_refused` (0644) and `test_a_directory_is_refused`: `KeyFileError`, with today's message texts.
  - `test_the_events_hold_no_key_material`: `forms()` from `tests/security/test_secret_leak.py` of the private bytes are absent from every `audit_log` row.
  - `test_a_new_key_on_an_instance_with_servers_logs_that_every_server_needs_it`.
- **Implement** C5. `ensure` uses separate sessions for the store-and-commit and for the proof. On a failed proof it deletes the row, commits, and raises `TakeoverFailed("The takeover of {path} failed: the vault's copy did not match. The file was kept.")`.
- **Run:** `megoocolab-runner services run test -- uv run pytest tests/vault/test_platform_key.py -q`
- **Commit:** `feat(vault): the executor makes or takes over the platform's SSH key`.

### 6. The vault door app: tokens, the allow-list, health and the ssh-key opening

- **Files:**
  - the new `backend/app/executor/vault_door.py` and `backend/app/executor/openings.py` (C6, with only `ssh-key` working in this step)
  - `backend/app/executor/vault_auth.py` (`caller_of`)
  - `backend/app/executor/audit.py` (`vault_access_denied`)
  - the new `backend/tests/vault_door_helpers.py` (C10: the tokens, `vault_settings`, `vault_app`, `vault_client`)
  - the new `backend/tests/executor/test_vault_door.py`
- **Tests first** (`executor` fixture plus `executor_sessions`; seed a key with `platform_key.ensure` on a missing path):
  - `test_each_caller_opens_the_ssh_key` (parametrized over the three tokens). The answer is the private key and public line, with `Cache-Control: no-store`. One `vault_openings` row with `kind='ssh-key'`, the caller, and a null target.
  - `test_a_wrong_or_missing_token_gives_401_and_vault_access_denied`, parametrized over the same headers as `test_executor_door.py`. The event has no `caller` in its detail and the IP `127.0.0.1`.
  - `test_the_health_route_needs_no_token`
  - `test_no_platform_key_gives_404_not_found`
  - `test_the_opening_is_committed_before_the_key_is_opened`: spy on `openings.crypto.open_blob`. When it is called, an owner session already sees the row.
  - `test_a_failed_record_opens_nothing`: monkeypatch the insert to raise `SQLAlchemyError`. Expect 503 `database_unavailable` and the spy not called.
  - `test_an_old_blob_gives_409_not_resealed`: the owner writes random bytes to `sealed`.
  - `test_a_moved_blob_gives_409_undecryptable`: the owner changes the row's `id`.
  - `test_no_log_record_holds_the_key` (caplog at DEBUG, `assert_no_form`).
- **Run:** `megoocolab-runner services run test -- uv run pytest tests/executor/test_vault_door.py tests/executor/test_vault_auth.py tests/executor/test_executor_door.py -q`
- **Commit:** `feat(executor): a vault door hands the platform's SSH key to its callers`.

### 7. The vault door's other five openings

- **Files:** `backend/app/executor/openings.py`, `backend/app/executor/vault_door.py`, `backend/tests/executor/test_vault_door.py`, and `backend/tests/security/test_audit_coverage.py`.
- **Tests first.** Seed rows as the owner, with blobs from `sealing.seal_value` (C2), on rows from the existing helpers (`desktop_helpers`, `alerts_helpers`, `remote_helpers`, `auth_helpers`):
  - `test_the_backend_opens_each_kind` (parametrized over desktop-password, channel-secret, email-password and recording-key). Check the answer field, and one `vault_openings` row with the right `target_id`.
  - `test_the_collector_and_logs_worker_are_refused_every_other_kind` (parametrized over 2 callers × 5 kinds). Expect 403 `not_allowed`, a `vault.access_denied` event with `{"caller","kind"}`, and the answer containing no form of the value.
  - `test_totp_check_answers_the_step_and_writes_no_row`. Seal a pyotp secret as `totp-secret` bound to the user's ID. Use the `clock` fixture, with the code `pyotp.TOTP(secret).at(clock.now)`. Expect `step` equal to `int(clock.now.timestamp()) // 30`, and no `vault_openings` row. The answer body holds only `step`.
  - `test_totp_check_refuses_a_used_step` (`last_step` = step gives null), `test_totp_check_pending_reads_the_pending_secret`, and `test_totp_check_with_no_secret_gives_404`.
  - `test_a_body_that_does_not_fit_gives_422` (an extra field, a bad UUID).
  - `test_not_found_for_a_missing_row_or_null_value`.
  - In `test_audit_coverage.py`: `test_the_vault_door_has_exactly_its_seven_routes`, in the style of `test_the_executor_app_has_exactly_its_two_routes`, plus `test_the_execution_door_has_no_opening_route`.
- **Run:** `megoocolab-runner services run test -- uv run pytest tests/executor/test_vault_door.py tests/security/test_audit_coverage.py -q`
- **Commit:** `feat(executor): the vault door opens desktop passwords, channel secrets and recording keys, and checks codes`.

### 8. The executor's process serves both doors and takes over the key at start

- **Files:**
  - `backend/app/executor/main.py`: `vault_address(host: str) -> str` returns `socket.gethostbyname(host)`.
  - `backend/app/executor/__main__.py`
  - `backend/app/executor/health.py`
  - the new `backend/tests/executor/test_executor_process.py`
  - `backend/tests/test_container.py`
- **The start order in `__main__`:**
  1. `check_token_setting` and `check_vault_tokens`.
  2. `init_key`, then commit and `load_key_file`.
  3. `platform_key.ensure(SessionLocal, key, Path(settings.ssh_key_file))`, with the outcome logged.
  4. `app.ssh.keys.hold(asyncssh.import_private_key(open_key(...)[0]))` once C8 exists in step 11. Until then, skip this line.
  5. Two `uvicorn.Server`s, the exec app on `exec_address`:`executor_port` and `create_vault_app` on `vault_address(settings.vault_door_host)`:`vault_door_port`, run with `asyncio.wait(FIRST_COMPLETED)`. When one ends, set `should_exit` on the other, await it, and exit 1.

  `TakeoverFailed` and `KeyFileError` are `VaultError`s, so they already exit 1.
- **`health.py`:** 0 only when both `/internal/health` answer 200 (the exec address and the vault address).
- **Tests first:**
  - `test_vault_address_resolves_the_alias` (monkeypatch `socket.gethostbyname`)
  - `test_health_needs_both_doors` (monkeypatch `urllib.request.urlopen` to fail on one URL)
  - `test_main_exits_1_on_a_bad_vault_token`
  - In `test_container.py`, update `test_the_image_runs_the_executor_which_makes_its_master_key_and_answers_health` to pass the three tokens with `-e`. Add `test_the_executor_refuses_to_start_without_vault_tokens`, which expects exit 1 and the variable name.
- **Run:**
  - `megoocolab-runner services run test -- uv run pytest tests/executor -q`
  - `megoocolab-runner services run image -- uv run pytest -m docker tests/test_container.py -k executor`
- **Commit:** `feat(executor): the executor serves the vault door beside the execution door`.

### 9. Compose and .env carry the vault tokens, and the executor's health asks both doors

- **Files:** `docker-compose.yml`, `Makefile`, `.env.example`, `megoocolab.toml` (stack env: three throwaway tokens of 32 or more characters, e.g. `stack-vault-backend-token-not-a-secret`), `tools/stacks/dev.env`, `tools/stacks/e2e.env`, `backend/tests/test_makefile.py` and `backend/tests/test_stack.py`.
- **Compose:**
  - `executor` gets `VAULT_TOKEN_BACKEND`, `VAULT_TOKEN_COLLECTOR` and `VAULT_TOKEN_LOGS`, each `${…:?… is not set. Run make up or see .env.example}`.
  - `backend`, `collector` and `logs` each get `VAULT_TOKEN: ${VAULT_TOKEN_<THEIRS>:?…}` and `VAULT_DOOR_URL: http://vault-door:8101`.
  - `collector` and `logs` gain `depends_on: executor: condition: service_healthy`.
  - The executor's comment explains the second door.
- **Makefile `.env`:**
  - A new file gets the five passwords, `AUTH_SECRET_KEY` (still, until step 17), and `VAULT_TOKEN_BACKEND`, `VAULT_TOKEN_COLLECTOR` and `VAULT_TOKEN_LOGS`, each `od -An -N32 -tx1` hex (64 chars).
  - An older file gets each missing token appended, in its own `if ! grep -q '^VAULT_TOKEN_…=' .env` block, with a message "Added VAULT_TOKEN_… to .env: <caller> asks the executor's vault door with it."
  - Update the validation regex for the longer total, and update the comment above `.env:`.
- **Tests first:**
  - In `test_makefile.py`: update the new-file test's regex, plus `test_the_env_rule_adds_only_the_missing_vault_token_to_an_older_env` (parametrized over the three) and a check that a complete file stays untouched.
  - In `test_stack.py`: `test_each_caller_holds_only_its_own_vault_token` (`_environ_of`), `test_only_the_executor_holds_the_three_vault_tokens`, `test_the_collector_and_logs_worker_wait_for_a_healthy_executor`, and `test_the_executor_answers_health_on_both_doors`.
- **Run:**
  - `megoocolab-runner services run test -- uv run pytest tests/test_makefile.py -q`
  - `megoocolab-runner services run stack -- uv run pytest -m stack tests/test_stack.py -k "token or executor or vault"`
- **Commit:** `feat(stack): each caller holds its own vault door token`.

### 10. The callers' client of the vault door, and the fixtures that point it in-process

- **Files:** the new `backend/app/vault/door.py` (C7), the new `backend/tests/vault/test_vault_door_client.py`, `backend/tests/vault_door_helpers.py` (add `caller_door`, `open_column` and `forget_master_key`), and `backend/tests/conftest.py` (the `vault_door` fixture, with `api` depending on it, per C10).
- **Tests first:**
  - `test_each_method_returns_the_value_wrapped` (ssh_key, desktop_password, channel_secret, email_password, recording_key, totp_check against the in-process vault app). The repr of each answer is `SecretValue(***)`.
  - `test_a_wrong_token_is_vault_unavailable_and_logged` (an ERROR record that names no token).
  - `test_a_refused_kind_is_vault_unavailable`
  - `test_a_timeout_or_refused_connection_is_vault_unavailable` (an `httpx.MockTransport` that raises `httpx.ConnectTimeout` or `httpx.ConnectError`)
  - `test_no_token_is_vault_unavailable_without_a_request`
  - `test_404_and_409_map_to_their_errors`
  - `test_reason_of_follows_the_reseal_flag` (`NotResealed` gives `vault_unavailable` until `mark_resealed()`, then `undecryptable`; reset with `unmark_resealed()`)
- **Then fix fallout:** `grep -rn vault_not_ready tests/` lists the tests that expect no master key. Each calls `await forget_master_key()` at its start, because `api` now registers one.
- **Run:** `megoocolab-runner services run test -- uv run pytest tests/vault -q`, then the secrets suites `tests/security/test_secret_api.py tests/security/test_vault_storage.py`.
- **Commit:** `feat(vault): a client for the vault door that every caller uses`.

### 11. The SSH key comes from the vault door, held in memory by each caller

- **Files:**
  - `backend/app/ssh/keys.py` (C8, rewritten; remove `ensure_key`, `load_key` and `key_path`; `KeyFileError` moves to `platform_key`)
  - `backend/app/ssh/client.py` (`KeyUnavailable`, and `connect()` as in C8)
  - `backend/app/collector/stream.py`: replace `except KeyFileError` with `except client.KeyUnavailable`, placed before `except client.SshFailure`. It sets `self.failure = "ssh_error"`, because the `server_status` check constraint allows only that reason. It logs, throttled, "the vault door did not hand over the platform's SSH key".
  - `backend/app/inventory/connection_schemas.py` (`Reason`), `logs/schemas.py` (`ListingStatus`), `logs/protocol.py`, `processes/schemas.py` and the `remote/terminal.py` docstring: add `vault_unavailable`.
  - `backend/app/executor/__main__.py` (step 8's `hold` line)
  - `backend/tests/conftest.py`: the `platform_ssh_key` session fixture; `fake_server` depends on it; `vault_door` restores the row.
  - `backend/tests/fake_server.py`: `start(public_line: str)`.
- **Test updates:** rewrite `tests/ssh/test_ssh_keys.py`, and update `tests/ssh/test_ssh_client.py` (patch `app.ssh.keys.client_key`), `tests/ssh/test_setup_script.py`, `tests/ssh/test_fake_server.py`, `tests/security/test_access_events.py:49` and `tests/security/test_remote_access.py:168` (use `platform_ssh_key.openssh`).
- **Tests first:**
  - `test_client_key_asks_once_and_keeps_it`: a counting `VaultDoor` stub; two calls make one request. A fixture saves the held key and restores it with `hold`.
  - `test_an_unanswered_door_is_tried_again_next_time`
  - `test_connect_turns_vault_unavailable_into_key_unavailable` (reason `vault_unavailable`)
  - In `tests/collector/test_collector_stream.py`: `test_a_key_the_vault_does_not_hand_over_is_ssh_error_and_retried`.
  - In `tests/logs/test_log_hub.py` or the links tests: `test_a_key_unavailable_reaches_the_viewers_as_vault_unavailable_and_the_next_use_retries`.
  - A connection test with the door down answers `reason: "vault_unavailable"`.
- **Run:** `megoocolab-runner services run test -- uv run pytest tests/ssh tests/collector/test_collector_stream.py tests/logs/test_log_hub.py tests/inventory tests/security/test_access_events.py tests/security/test_remote_access.py -q`
- **Commit:** `feat(ssh): callers take the platform's SSH key from the vault door and keep it in memory`.

### 12. The public key comes from the table, and only the executor mounts the old key folder

- **Files:**
  - `backend/app/inventory/server_router.py`: `GET /ssh/public-key` answers `await keys.public_key(db)`, and `KeyNotReady` becomes 503 `vault_not_ready`.
  - `backend/app/ssh/cli.py`: only `public-key`, async through `SessionLocal`; `KeyNotReady` prints "The platform's SSH key is not made yet: the executor makes it at its first start." and exits 1.
  - `backend/docker-entrypoint.sh`: remove the `ensure-key` lines.
  - `docker-compose.yml`: `ssh_key` is mounted only by the executor, writable, with the comment "the old key file, read once by the takeover, then deleted". `backend`, `collector` and `logs` lose it.
  - `Makefile`: unchanged commands (the cli still prints the line). Check that the `make up STACK=` pipe works after `--wait`.
  - `backend/tests/inventory/test_host_key_pin.py:236` and `backend/tests/ssh/test_ssh_cli.py`
  - `backend/tests/test_container.py`: replace the three backend key tests. Add `test_the_backend_starts_without_a_key_file`. Add `test_the_executor_refuses_a_key_file_readable_by_others`, which runs the executor with a 0644 file mounted and expects exit 1 and "readable by others". Add `test_public_key_prints_the_executors_key_after_its_start`.
  - `backend/tests/test_stack.py`: `test_only_the_executor_mounts_the_ssh_key_volume_writable` and `test_the_old_key_folder_is_empty`.
- **Tests first:** `test_any_signed_in_person_reads_the_public_key` compares with `platform_ssh_key.public_line`, plus `test_no_platform_key_gives_503_vault_not_ready`.
- **Run:**
  - `megoocolab-runner services run test -- uv run pytest tests/inventory/test_host_key_pin.py tests/ssh/test_ssh_cli.py -q`
  - `megoocolab-runner services run image -- uv run pytest -m docker tests/test_container.py`
  - `megoocolab-runner services run stack -- uv run pytest -m stack tests/test_stack.py -k "ssh_key or key_folder or fake_server"`
- **Commit:** `feat(ssh): the platform's public key is read from the vault's table`.

### 13. Desktop passwords are vault-held

- **Files:**
  - `backend/app/desktop/accounts.py`: `password=await seal_value(db, "desktop-password", account_id, body.password.get_secret_value().encode())`. `NoMasterKey` becomes 503 `vault_not_ready`.
  - `backend/app/desktop/socket.py`: just before the `guacd` handshake, `password = (await door().desktop_password(account.id)).reveal().decode()`. A `VaultError` raises `_Failed(reason_of(error))` (`vault_unavailable` or `undecryptable`). Update the docstring list.
  - Delete `backend/app/desktop/crypto.py`. Create `backend/app/vault/legacy.py` with `class LegacyUndecryptable(Exception)`, `legacy_key()` (calls `get_settings().auth_key()`), and `open_desktop_password(blob: bytes, account_id: UUID) -> str`, a copy of `unseal`.
  - Tests: `tests/desktop/test_desktop_crypto.py` becomes `tests/vault/test_vault_legacy.py`, which keeps the old cases. Also update `tests/desktop/test_desktop_refusals.py`, `tests/desktop/test_desktop_accounts_api.py` (use `open_column`) and `tests/desktop_helpers.py`.
- **Tests first:**
  - `test_a_saved_password_is_a_sealed_blob`
  - `test_saving_without_a_master_key_gives_503_vault_not_ready`
  - `test_a_desktop_with_the_door_down_fails_vault_unavailable` (`use_door` with a `MockTransport` that raises)
  - `test_a_password_sealed_for_another_account_fails_undecryptable`
  - the existing fake-desktop sign-in tests pass through the door
- **Run:** `megoocolab-runner services run test -- uv run pytest tests/desktop tests/vault/test_vault_legacy.py tests/security/test_remote_access.py -q`
- **Commit:** `feat(desktop): desktop passwords are vault-held and opened by the executor`.

### 14. Notification channel secrets and the email password are vault-held

- **Files:**
  - `backend/app/notify/service.py`:
    - Seal with `seal_value(db, "channel-secret", channel_id, json.dumps(secret).encode())`, and `seal_value(db, "email-password", EMAIL_ROW, password.encode())`.
    - A test opens through `door().channel_secret` or `door().email_password`. A `VaultError` becomes the test result `error=reason_of(e)`.
    - An edit keeping a part asks `channel_secret`. `OpeningUndecryptable` keeps today's `saved = {}`. `VaultUnavailable` and `NotResealed` answer 503 `vault_unavailable`.
    - An edit that sends every part asks nothing.
    - `NoMasterKey` gives 503 `vault_not_ready`.
  - `backend/app/notify/sender.py`: `DeliveryFailed(reason_of(e))` with `vault_unavailable` or `undecryptable`. The retry schedule is unchanged.
  - Delete `backend/app/notify/crypto.py`. Add `open_channel_secret(blob: bytes, bound_to: bytes) -> str` to `vault/legacy.py`, and move `EMAIL_ROW` to `vault/sealing.py`.
  - Update `tests/alerts_helpers.py`, `tests/notify/test_notify_*.py` and `tests/security/test_audit_*` where they imported `notify.crypto`.
- **Tests first:**
  - `test_a_saved_channel_secret_is_a_sealed_blob`
  - `test_a_channel_test_with_the_door_down_answers_vault_unavailable`
  - `test_a_delivery_with_the_door_down_is_retried_with_vault_unavailable` (`last_error`, `next_attempt_at` moved)
  - `test_an_edit_sending_every_part_works_with_the_door_down`
  - `test_an_edit_keeping_a_part_with_the_door_down_gives_503`
  - `test_the_email_password_is_sealed_and_a_test_opens_it`
- **Run:** `megoocolab-runner services run test -- uv run pytest tests/notify tests/alerts tests/vault/test_vault_legacy.py -q`
- **Commit:** `feat(notify): channel secrets and the email password are vault-held`.

### 15. Recording keys are vault-held

- **Files:**
  - `backend/app/remote/sessions.py`: `recording_key=await seal_value(db, "recording-key", session_id, key)` inside `open_session`'s existing `SessionLocal()` block. The key stays in `Opened.key` for the recorder. `NoMasterKey` raises `VaultUnavailable`, so the socket fails `vault_unavailable`.
  - `backend/app/remote/router.py` (`replay_recording`): `key = (await door().recording_key(row.id)).reveal()`. `VaultUnavailable` gives 503 `vault_unavailable`. `NotResealed` gives `reason_of` (503 or 409). `OpeningUndecryptable` gives 409 `undecryptable`. `OpeningNotFound` gives 410 `recording_deleted`.
  - `backend/app/remote/recording_crypto.py`: keep `KEY_SIZE`, `new_key`, `seal_piece`, `open_piece` and `RecordingUndecryptable`. Move `master_key`, `wrap_key` and `unwrap_key` to `vault/legacy.py` as `open_recording_key(blob, session_id) -> bytes`.
  - Tests: `tests/remote_helpers.py` and `tests/desktop_helpers.py` use `open_column("recording-key", str(id), blob)`. Also update `tests/remote/test_recording_crypto.py`, `test_remote_replay_api.py`, `test_remote_sessions.py`, `tests/desktop/test_guac_dump.py` and `tests/security/test_remote_access.py`.
- **Tests first:**
  - `test_open_session_stores_a_sealed_key`
  - `test_a_replay_opens_the_key_through_the_door_and_records_the_opening`
  - `test_a_replay_with_the_door_down_gives_503_vault_unavailable_without_an_event`
  - `test_a_key_that_does_not_open_gives_409_undecryptable` (a blob moved from another session)
- **Run:** `megoocolab-runner services run test -- uv run pytest tests/remote tests/desktop/test_guac_dump.py tests/security/test_remote_access.py -q`
- **Commit:** `feat(remote): each recording's key is sealed to the vault`.

### 16. Authenticator codes are checked inside the executor

- **Files:**
  - `backend/app/auth/actions.py`: `VAULT_UNAVAILABLE = "vault_unavailable"`.
  - `backend/app/auth/service.py`:
    - `start_enrolment` seals `totp.new_secret()` with `seal_value(db, "totp-secret", user.id, secret.encode())`. `NoMasterKey` gives `Refusal(503, "vault_not_ready")`.
    - `check_second_factor` (totp): `step = await door().totp_check(user.id, code, pending=False, last_step=user.totp_last_step)`. A `VaultError` returns `VAULT_UNAVAILABLE` when `reason_of(e) == "vault_unavailable"`, and `UNDECRYPTABLE` otherwise. A step of None returns `WRONG_CODE`. Otherwise it sets `totp_last_step`.
    - `confirm_enrolment`: `totp_check(..., pending=True, last_step=None)`, wrapped, giving 503 `vault_unavailable` or 401 `undecryptable`. The blob move is unchanged.
    - `verify_second_factor`, `new_recovery_codes` and the `start_enrolment` proof treat `VAULT_UNAVAILABLE` like `UNDECRYPTABLE` (recorded, not counted), but answer `Refusal(503, "vault_unavailable")`.
  - `backend/app/remote/verification.py`: the same.
  - Delete `backend/app/auth/crypto.py`. Add `open_totp_secret(blob, user_id) -> str` to `vault/legacy.py`.
  - Update `tests/auth_helpers.py` (seal through `seal_value` as the owner), `tests/auth/test_crypto.py` (into `test_vault_legacy.py`) and `tests/auth/test_enrolment.py`.
- **Tests first:**
  - `test_a_code_is_checked_by_the_executor`
  - `test_a_code_check_with_the_door_down_gives_503_and_is_not_counted` (`failed_logins` unchanged)
  - `test_a_recovery_code_works_with_the_door_down`
  - `test_confirming_with_an_undecryptable_pending_secret_gives_401`
  - `test_the_pending_secret_is_a_sealed_blob`
  - `test_a_used_step_is_refused`
  - in `tests/remote/test_remote_second_factor.py`, the door-down case
- **Run:** `megoocolab-runner services run test -- uv run pytest tests/auth tests/remote/test_remote_second_factor.py tests/security/test_auth_events.py -q`
- **Commit:** `feat(auth): authenticator secrets are vault-held and codes are checked by the executor`.

### 17. The re-seal, and AUTH_SECRET_KEY becomes optional

- **Files:**
  - the new `backend/app/vault/reseal.py` (C9) and `backend/app/vault/legacy.py`
  - `backend/app/main.py`: remove the `AUTH_SECRET_KEY` check; add `if settings.vault_reseal: resealer = asyncio.create_task(reseal.run())` with the same cancel pattern as the sweeper.
  - `backend/app/core/config.py`: an empty `AUTH_SECRET_KEY` counts as unset.
  - `backend/docker-entrypoint.sh`: remove the `:?` line.
  - `docker-compose.yml`: `AUTH_SECRET_KEY: ${AUTH_SECRET_KEY:-}`.
  - `Makefile`: no longer writes or appends `AUTH_SECRET_KEY`; update the comment.
  - `.env.example`, `megoocolab.toml`, `tools/stacks/*.env` and `tools/test-services/docker-compose.image.yml`: drop `AUTH_SECRET_KEY`.
  - `backend/tests/test_settings.py`, `test_makefile.py` and `test_container.py` (`test_it_serves_without_the_auth_secret_key`).
- **The pass,** per column: select ids where the column is not null and `substring(col from 1 for 8) <> :marker`, excluding ids already found unreadable, `LIMIT batch`. For each id, `SELECT … FOR UPDATE`. If the row is still old, open it with legacy, `seal_value`, update, and commit per batch.
  - Without the key: count the rows, `logger.warning("%d values wait for AUTH_SECRET_KEY to be re-sealed", n)`, change nothing, and mark the pass as done.
  - The event `vault.resealed` (actor `system("backend")`, `result_detail={"resealed": {...}, "unreadable": {...}}`) is written only if any count is non-zero.
- **Tests first** (`tests/vault/test_reseal.py`; write old blobs with `legacy`'s inverse, kept in the test file as a small AES-GCM helper with the same HKDF info and AAD as the old modules):
  - `test_each_column_is_resealed_and_opens_to_the_same_value` (6 cases)
  - `test_an_unreadable_old_blob_is_counted_and_left`
  - `test_without_the_key_nothing_changes`
  - `test_without_a_master_key_it_waits` (`poll=0.01`; register the key later)
  - `test_a_second_pass_does_nothing_and_writes_no_event`
  - `test_the_event_counts_per_kind`
  - `test_run_marks_the_door_resealed`
  - `test_the_app_starts_without_auth_secret_key`
- **Run:**
  - `megoocolab-runner services run test -- uv run pytest tests/vault/test_reseal.py tests/vault/test_vault_legacy.py tests/test_settings.py tests/test_makefile.py -q`
  - `megoocolab-runner services run image -- uv run pytest -m docker tests/test_container.py`
- **Commit:** `feat(vault): the backend re-seals every old blob once, and AUTH_SECRET_KEY is no longer needed`.

### 18. The frontend's texts for a vault that does not answer

- **Files:**
  - `frontend/src/lib/auth/messages.ts`: `MESSAGES.vault_unavailable` = T1, `DELIVERY_ERRORS.vault_unavailable` = T6, and `CONNECTION_REASONS.vault_unavailable` = {title: "The vault is not answering", advice: T2}.
  - `frontend/src/lib/servers.ts` (`ConnectionReason`)
  - `frontend/src/lib/terminal/protocol.ts` (`FailedDetail`, and `FAILED_TEXTS` = T2)
  - `frontend/src/lib/desktop/protocol.ts` (`DesktopFailedDetail`, `DESKTOP_FAILED_TEXTS` = T3)
  - `frontend/src/lib/logs/listing.ts` and `frontend/src/lib/workloads.ts`: their status unions, and their text maps = T2
  - `frontend/src/components/audit/recording-player.tsx`: `RECORDING_TEXTS.vault_unavailable` = T4, and `undecryptable` = T5
  - the matching `__tests__` files
- **Tests first:** each test file asserts the new text for `vault_unavailable`. `recording-player.test.tsx` covers `ApiError(503, "vault_unavailable")` and the new `undecryptable` text, which no longer names AUTH_SECRET_KEY.
- **Run:** `cd frontend && npx tsc --noEmit && npx eslint <changed files> && npm test -- <changed test files>`
- **Commit:** `feat(frontend): people read why something waits for the vault`.

### 19. Canary suite, part 1: the places to look and the planted canaries

- **Files:** the new `backend/tests/security/canary.py` and the new `backend/tests/security/test_canary.py` (planting and storage only).
- **`canary.py`:**
  - `@dataclass Canary(kind: str, value: bytes)` and `fresh(kind) -> Canary` (`b"mita44-" + kind + "-" + os.urandom(8).hex()`).
  - `PLACES: list[Place]`, where `Place = Callable[[Seen], Awaitable[list[tuple[str, str]]]]` returns `(where, text)` pairs:
    - `tables` (every column of every public table, as the owner, `SELECT t::text`)
    - `audit_events`
    - `log_records` (caplog at DEBUG: `getMessage()` and `repr(args)`)
    - `api_answers` (the body and headers of every answer collected by a recording httpx event hook on `api`)
    - `door_refusals` (every answer of the vault door to a refused caller)
    - `valkey` (SCAN every key; read it by TYPE: GET, LRANGE, HGETALL, SMEMBERS, ZRANGE, XRANGE; plus every message received by a `PSUBSCRIBE *` listener started before the features)
    - `old_key_folder` (the folder must be empty)
  - `Seen` gathers the answers, caplog and Valkey messages, plus `allowed: set[str]`, the request IDs exempt by design (the enrolment answer).
  - `assert_nowhere(canaries, seen)` uses `forms()` and `assert_no_form` from `test_secret_leak.py`.
  - A comment: Phase 4 adds prompts and transcripts here, and Phase 6 the search index.
- **The SSH canary** is the session platform key's OpenSSH base64 body (whitespace removed) and its private bytes in hex.
- **Tests first** in `test_canary.py`:
  - `test_every_kind_is_stored_as_a_sealed_blob`: plant a desktop account, a webhook channel, a Telegram channel, the email password, a session recording key and an enrolled authenticator through the API.
  - `test_the_places_find_a_planted_leak`: put a canary into a log record, an audit row, a Valkey key, a table and an answer, one at a time; each must fail `assert_nowhere`. This proves the net catches leaks.
- **Run:** `megoocolab-runner services run test -- uv run pytest tests/security/test_canary.py -q`
- **Commit:** `test(security): the canary suite's places to look`.

### 20. Canary suite, part 2: every feature, every refusal, and nothing outside the vault

- **Files:** `backend/tests/security/test_canary.py` and `AGENTS.md` (the Security suites paragraph: add the canary suite and what it plants and checks).
- **`test_no_canary_leaks_through_any_feature`**, with fixtures `api`, `clock`, `vault_door`, `executor_door`, `fake_server`, `fake_desktop`, `caplog` and the webhook sink of `tests/sinks.py`:
  1. Plant all canaries, including an agent secret via `executor_helpers.stored_secret`.
  2. Sign in with a code, and enrol a second person. That enrolment's answer is the only allowed holder of the TOTP canary.
  3. Open a desktop on the fake desktop.
  4. Run a channel test and a delivery (`Sender` once).
  5. Open a terminal and replay it.
  6. Run a connection test.
  7. Run one collector `Stream` cycle (`collector_sessions`) and one log source through `Links`.
  8. Run one execution through `executor_door`.
  9. Call every opening with the collector and logs tokens (the refusals).
  10. Run `assert_nowhere`.
  11. Check the webhook sink received the URL canary. This is an allowed place, and it proves the delivery ran.
- **`test_nothing_remains_outside_the_vault`:** after the feature run, every non-null value in the six columns plus `platform_ssh_keys.sealed` is a sealed blob (`is_sealed_blob`). An AST walk of `backend/app` finds `auth_key` called only in `app/vault/legacy.py`, and `app.vault.legacy` imported only by `app/vault/reseal.py`. `backend/app/{desktop,notify,auth}/crypto.py` do not exist.
- **Run:**
  - `megoocolab-runner services run test -- uv run pytest tests/security/test_canary.py tests/security/test_secret_leak.py -q`
  - `make test-security`
- **Commit:** `test(security): a canary of every kind appears nowhere it must not`.

### 21. Stack checks for the vault door, the docs, and the final verification

- **Files:** `backend/tests/test_stack.py`, `README.md`, `docs/server-setup.md` and `AGENTS.md`.
- **Stack tests:**
  - `test_the_vault_door_answers_on_vault_and_not_on_servers_or_exec`: from `backend`, connect to `vault-door:8101`; it succeeds. From `backend`, connect to the executor's `servers` address on 8101; it fails. From `db`, which is on `exec` and not on `vault`, `vault-door` does not resolve.
  - `test_the_backend_still_cannot_connect_to_the_execution_door` (the existing test stays green)
  - `test_no_caller_holds_auth_secret_key`
  - `test_no_container_log_holds_a_canary_after_a_code_sign_in_and_a_terminal`: use the `owner` fixture (a code sign-in), pin the fake server and open a terminal over the WebSocket through Caddy. Take the canaries from the TOTP secret of the `owner` fixture's enrolment answer and from `_owner_sql("SELECT public_key FROM platform_ssh_keys")`. Then search `_compose("logs", "--no-color")` for every form of the TOTP secret, and for the platform key's base64 body read with `docker compose exec executor` through the vault door (`curl` is not in the image; use `python -c` with urllib and the executor's own `VAULT_TOKEN_BACKEND`).
- **Docs:**
  - `README.md`, Backup: the database plus the `vault_key` volume. The `ssh_key` volume is emptied by the takeover. Destroy old backups of it and of the database made before the upgrade.
  - `README.md`, Upgrading: the takeover and the re-seal happen at the first start. `AUTH_SECRET_KEY` can be deleted from `.env` once `vault.resealed` is recorded.
  - `README.md`, When the executor is down: what stops (code sign-in, desktops, replays, notifications, new SSH connections), recovery codes, `make reset-mfa`.
  - `docs/server-setup.md`: the public key comes from `make ssh-public-key`, made by the executor.
  - `AGENTS.md`: the `vault` network and the tokens in the checks text.
- **Final verification:** see the section below.
- **Commit:** `docs: the vault holds every credential; backup and upgrade notes`.

## Final verification

From `backend/`:

1. `megoocolab-runner services run test -- uv run pytest`. This is the full backend suite. `pytest-xdist` is not installed and the project documents no parallel form, so it runs serially, which takes about an hour.
2. `megoocolab-runner services run image -- uv run pytest -m docker`
3. `megoocolab-runner services run stack -- uv run pytest -m stack`
4. `cd .. && make test-security`
5. `cd ../frontend && npx tsc --noEmit && npx eslint src && npm test && megoocolab-runner services run web -- npm run test:image`
6. Migrations: `megoocolab-runner services run migrate -- sh -c 'uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head'`
