# MITA-42 plan: the executor service, with secret injection over stdin

## Goal

Add the executor: a service in the backend's image (`python -m app.executor`) that checks a request, records the use, opens the values in memory, runs one command on one server over SSH with `export` lines and the command written to a remote shell's stdin, then redacts and cuts the output and returns it. All of this is behind a token-guarded HTTP door that listens only on the `exec` network.

## Architecture

The new package `backend/app/executor/` holds the pure parts (`script.py`, `output.py`), the request and answer (`schemas.py`), the audit events (`audit.py`), the flow (`service.py`), the door (`auth.py`, `main.py`) and the process (`__main__.py`, `health.py`). asyncssh stays inside `backend/app/ssh/client.py`, which gains `shell_of()` and `run_stdin_script()`. Migration `0021` gives the executor's role what `open_connection()` needs on `servers`. Compose gets a ninth service, `executor`, on `exec` + `servers`, with the `vault_key` volume and `ssh_key` read-only.

## Conventions every step follows

- Run every command from `backend/`. Every pytest run that imports `conftest.py` needs the `test` set, including the pure tests: `megoocolab-runner services run test -- uv run pytest <files>`. The backend has no xdist, no ruff and no mypy, so there is no parallel form, lint or type check to run. The step command is the focused pytest run.
- Test files have unique basenames, because `tests/` subfolders have no `__init__.py`. Helpers live at `backend/tests/*_helpers.py`.
- Commit subjects follow `type(area): what changed` (AGENTS.md). The body says why in plain sentences and ends with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- No value, and nothing computed from one, may appear in a message, a repr, a log line, an exception or an event. Name secrets, never values.
- `record()` goes last before a commit, because it holds the audit chain lock until the commit (repo convention).

## File map

| File | Status | Responsibility |
|---|---|---|
| `backend/migrations/versions/0021_executor_servers.py` | new | GRANT SELECT on `servers`, and UPDATE on the three host-key columns, to `megooitadmin_executor` |
| `backend/app/core/config.py` | change | `executor_token`, `executor_port`, `executor_timeout_seconds`, `executor_max_timeout_seconds`, `executor_max_output_kb`, and `executor_max_output_bytes()` |
| `backend/app/ssh/client.py` | change | `ShellName`, `ShellInfo`, `shell_of()`, `StdinScriptResult`, `run_stdin_script()` |
| `backend/app/executor/__init__.py` | new | Package docstring |
| `backend/app/executor/script.py` | new | Pure: `quote()`, `build_script()`, `NotExportable` |
| `backend/app/executor/output.py` | new | Pure: `margin_for()`, `Cut`, `redact_and_cut()` |
| `backend/app/executor/schemas.py` | new | `ExecutionRequest`, `ExecutionResult` |
| `backend/app/executor/audit.py` | new | Action names and the event builders |
| `backend/app/executor/service.py` | new | `ExecutionFailed`, `Prepared`, `Executor.prepare()`, `Executor.execute()` |
| `backend/app/executor/auth.py` | new | `check_token_setting()`, the `require_token` dependency |
| `backend/app/executor/main.py` | new | `exec_address()`, `create_app()` with its two routes |
| `backend/app/executor/__main__.py` | new | Startup: token check, init-key, load the key, bind on `exec`, serve with uvicorn |
| `backend/app/executor/health.py` | new | `python -m app.executor.health` |
| `backend/Dockerfile` | change | `/var/lib/megooitadmin/vault`, mode 0700, owned by the app user |
| `docker-compose.yml`, `docker-compose.build.yml` | change | The `executor` service, the `vault_key` volume, `DATABASE_EXECUTOR_URL` for the backend |
| `Makefile`, `.env.example`, `tools/stacks/dev.env`, `tools/stacks/e2e.env` | change | `POSTGRES_EXECUTOR_PASSWORD`; a throwaway `EXECUTOR_TOKEN` in dev and e2e only |
| `megoocolab.toml`, `tools/test-services/docker-compose.image.yml` | change | Executor role URL and password, and a token for the stack set |
| `backend/tests/executor/test_executor_*.py` | new | script, output, service, door |
| `backend/tests/executor_helpers.py` | new | Stored secrets, audit and usage rows, the bash-hidden fake server |
| `backend/tests/conftest.py` | change | The `executor` fixture |
| `backend/tests/vault_helpers.py` | change | `make_secret(..., env_var=None)` |
| `backend/tests/security/test_secret_leak.py` | new | The secret-leak suite (the task's "done when") |
| Existing tests | change | `test_db_privileges`, `test_migrations`, `test_settings`, `test_ssh_client`, `test_audit_coverage`, `test_makefile`, `test_container`, `test_stack` |
| `README.md`, `docs/server-setup.md`, `AGENTS.md` | change | The new service, `.env` line, `vault_key` backup, "What the executor runs", the leak suite and the column grants |

`executor/` at the repository root keeps its `.gitkeep`.

## Shared contracts (referenced by the steps)

### C1. `ssh/client.py` additions

```python
ShellName = Literal["bash", "sh"]  # not "Shell": that name is the PTY class already
KILL_AFTER = 5       # seconds between timeout's TERM and its KILL on the server
BACKSTOP_SLACK = 10  # seconds the executor's own clock waits past timeout + KILL_AFTER
SHELL_PROBE = (
    "if command -v bash >/dev/null 2>&1; then echo bash; else echo sh; fi; "
    "if command -v timeout >/dev/null 2>&1; then echo timeout; fi"
)

@dataclass(frozen=True)
class ShellInfo:
    shell: ShellName
    has_timeout: bool

async def shell_of(conn: Connection) -> ShellInfo:
    """conn.run(SHELL_PROBE, timeout=COMMAND_TIMEOUT). asyncssh.Error, TimeoutError or output that is not one of the
    expected lines -> SshError."""

@dataclass(frozen=True)
class StdinScriptResult:
    exit_status: int | None  # None: a signal, a broken channel, or the clock ran out
    kept: bytes              # the first `keep` bytes of the output
    output_bytes: int        # everything the command printed
    clock_ran_out: bool      # the executor's own backstop fired

async def run_stdin_script(conn: Connection, shell: ShellName, script: bytes, *, timeout: int, keep: int) -> StdinScriptResult:
    """Runs `timeout -k 5 <timeout> bash --noprofile --norc -s` (or `timeout -k 5 <timeout> sh -s`) on a channel of its
    own, with error output discarded (the script merges what matters with 2>&1). Writes the script, then EOF. Reads
    the output to its end: keeps the first `keep` bytes and counts the rest. Then waits for the exit status. Within
    timeout + KILL_AFTER + BACKSTOP_SLACK seconds, otherwise it closes the channel without waiting for its close
    (as _bounded does) and returns clock_ran_out=True and exit_status=None. ValueError for a shell outside ShellName,
    a timeout that is not an int from 1 to 86400, or a keep below 1. SshError when the channel cannot start or
    breaks. A negative exit status becomes None."""
```

### C2. `executor/script.py`

```python
_ENV = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")  # secrets_env_var_check

class NotExportable(ValueError):
    """A value holds a NUL byte. The message names the variable, never the value."""

def quote(data: bytes) -> bytes:
    """One single-quoted shell word: b"'" + data.replace(b"'", b"'\\''") + b"'". NotExportable for b"\0"."""

def build_script(exports: Sequence[tuple[str, bytes]], command: str) -> bytes:
    """b"export NAME=" + quote(value) + b"\n" for each export, in order, then
    b"eval " + quote(command.encode()) + b" </dev/null 2>&1\n". ValueError for a name outside _ENV or a command with
    NUL (message without the command)."""
```

### C3. `executor/output.py`

```python
def margin_for(longest: int) -> int:
    """0 without secrets (longest == 0), else 18 * longest + 16."""

@dataclass(frozen=True, repr=False)
class Cut:
    output: bytes      # redacted, at most cap bytes
    truncated: bool
    sha256: str        # hex of output

def redact_and_cut(kept: bytes, total: int, cap: int, margin: int, redactor: Redactor | None) -> Cut:
    """1. redacted = redactor.redact_bytes(kept) if redactor else kept
       2. if total > len(kept) and margin: redacted = redacted[:max(0, len(redacted) - margin)]
       3. truncated = total > cap; out = redacted[:cap]
       4. Cut(out, truncated, sha256(out).hexdigest())"""
```

### C4. `executor/schemas.py`

```python
NAME = r"^[A-Za-z0-9_.-]{1,64}$"
TOOL = r"^[a-z][a-z0-9_]{0,63}$"

class ExecutionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    server_id: UUID
    command: str = Field(min_length=1, max_length=16384)               # validator: no "\x00"
    secrets: list[Annotated[str, StringConstraints(pattern=NAME)]] = Field(default_factory=list, max_length=16)
    # validator: no two equal without regard to case
    tool: str | None = Field(default=None, pattern=TOOL)
    timeout_seconds: int | None = Field(default=None, ge=1)
    max_output_bytes: int | None = Field(default=None, ge=1)

class ExecutionResult(BaseModel):
    execution_id: UUID
    exit_status: int | None
    output: str
    output_bytes: int
    truncated: bool
    timed_out: bool
    shell: Literal["bash", "sh"]
    duration_ms: int
```

The upper bounds that come from settings are checked in `Executor.prepare` and answer 422 before anything is recorded: `timeout_too_long` (above `executor_max_timeout_seconds`) and `output_cap_too_large` (above `executor_max_output_bytes()`).

### C5. `executor/audit.py`

```python
EXECUTOR = Actor.system("executor")
EXECUTION_STARTED = "execution.started"; EXECUTION_FINISHED = "execution.finished"
EXECUTION_REFUSED = "execution.refused"; ACCESS_DENIED = "executor.access_denied"

def server_target(server_id: UUID, name: str | None) -> Target        # Target(type="server", id=str(id), name=name)
def context(execution_id: UUID, server: Server | None) -> dict[str, str] # {"execution_id"} plus "server_group_id" when known
def started(execution_id, server, request, names, timeout, cap) -> Event
    # success; detail {command, secrets: [stored spellings], tool, timeout_seconds, max_output_bytes}
def refused(execution_id, server_id, server | None, reason, request) -> Event
    # failure; detail {reason, secrets: request.secrets as given, tool}
def finished(execution_id, server, *, exit_status, timed_out, shell, duration_ms, output_bytes, truncated, output_sha256) -> Event
    # success when exit_status == 0 and not timed_out, else failure
def finished_error(execution_id, server, reason: str) -> Event   # error; detail {reason}
def access_denied(source: Source) -> Event                       # failure; no target; the caller's address
```

### C6. `executor/service.py`

```python
logger = logging.getLogger("app.executor")

class ExecutionFailed(Exception):
    def __init__(self, status: int, reason: str) -> None: ...   # str(self) == reason

@dataclass(eq=False, repr=False)
class Prepared:          # holds values: never printed
    execution_id: UUID
    server: Server
    names: tuple[str, ...]                 # stored spellings, request order
    exports: list[tuple[str, bytes]]       # (env_var, value)
    redactor: Redactor | None
    margin: int
    cap: int
    timeout: int

class Executor:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], private_half: MasterKey, settings: Settings) -> None
    async def prepare(self, request: ExecutionRequest) -> Prepared   # flow steps 3-5
    async def execute(self, request: ExecutionRequest) -> ExecutionResult  # prepare, then steps 6-11
```

**`prepare` order:**

1. Resolve the bounds (422 `timeout_too_long` / `output_cap_too_large`, no event). Make `execution_id = uuid4()`.
2. In one session, read the server. If it is missing, record `refused(... "server_not_found")` in a session of its own, commit, and raise `ExecutionFailed(404, "server_not_found")`.
3. Server checks: `os != "linux"` gives `not_an_ssh_server`, `host_key is None` gives `host_key_not_pinned`, `host_key_changed_at is not None` gives `host_key_changed`.
4. Read the secrets with `func.lower(Secret.name).in_(lowered)`. A missing name gives `unknown_secret`, `env_var is None` gives `secret_not_exportable`, two equal `env_var`s give `duplicate_env_var`, and no `SecretGrant` row with `(secret_id, server_id)` gives `secret_not_allowed`. Each refusal in 3 and 4 records `refused()` in its own transaction (`record()` then `commit()`), logs one line and raises `ExecutionFailed(409, reason)`.
5. Record first: in one session, add one `SecretUsage(secret_id, server_id, server_name=server.name, tool=request.tool)` per secret, `record(started(...))`, `commit()`. On `AuditChainBusy`, `SQLAlchemyError` or `OSError`: log and raise `ExecutionFailed(503, "audit_unavailable")`, and nothing is opened.
6. Open the values: in a new session, `DatabaseSecretBackend(session, private_half).get(secret.id)` for each. `VaultError` gives `value_unreadable`. Then `quote()` each value to catch NUL (`value_not_exportable`), and `Redactor({name: value})` when there are secrets (`ValueTooShort` gives `value_too_short`). Each of these records `finished_error()` in its own transaction and raises 409.
7. `margin = margin_for(max(len(v) for v in values) if values else 0)`.

**`execute` after `prepare`:** start the monotonic clock, then `async with open_connection(prepared.server, actor=EXECUTOR, source=None) as conn:`. `info = await client.shell_of(conn)`; no `timeout` gives 409 `timeout_unavailable`. Then `client.run_stdin_script(conn, info.shell, build_script(prepared.exports, request.command), timeout=prepared.timeout, keep=prepared.cap + prepared.margin)`. Errors map as follows, each with `finished_error()`:

| Error | Answer |
|---|---|
| `ConnectionRefused` | 409, its `detail` |
| `client.HostKeyChanged` | 502 `host_key_changed` |
| `Unreachable` | 502 `unreachable` |
| `KeyRefused` | 502 `key_refused` |
| other `SshFailure` | 502 `ssh_error` |

Then `cut = redact_and_cut(...)`. `timed_out = result.clock_ran_out or (result.exit_status in (124, 137) and duration_ms >= timeout*1000)`. Record `finished(...)` in its own transaction; if that write fails, log it and still answer. Log one line: execution ID, server name, secret names, outcome. Answer `ExecutionResult(..., output=cut.output.decode("utf-8", "replace"))`. Drop the values and the redactor (`del`) in a `finally`.

### C7. The door

- `auth.py`: `MIN_TOKEN = 32`. `check_token_setting(settings)` raises `RuntimeError("EXECUTOR_TOKEN must be at least 32 characters, or unset to keep the door shut")` when the token is set, not empty and shorter. `require_token(request)` is a FastAPI dependency. With no token configured it logs a warning and raises 503 `no_caller_configured`. When the `Authorization` header is not exactly `Bearer <token>` (`hmac.compare_digest` on bytes), it records `access_denied(source_of(request))` with the app's sessions in their own transaction and raises 401 `invalid_token`.
- `main.py`: `exec_address(database_url) -> str` takes the host and port from `sqlalchemy.engine.make_url` (port 5432 by default), `connect`s an `AF_INET`/`SOCK_DGRAM` socket to them and returns `getsockname()[0]`. `create_app(settings=None, *, sessions=None, private_half) -> FastAPI` calls `check_token_setting`, uses `FastAPI(docs_url=None, redoc_url=None, openapi_url=None)` and stores the `Executor` and the sessions in `app.state`. Its routes are `POST /internal/executions` (dependency `require_token`; it maps `ExecutionFailed` to `HTTPException(status, reason)` and returns `ExecutionResult`) and `GET /internal/health` (`SELECT 1`; 200 `{"status": "ok"}`, or 503 `database_unavailable`). `sessions` defaults to `app.core.db.SessionLocal`. The app is not part of `app.main`.

## Steps

### Step 1. Migration 0021: the executor's role reads servers and may flag a changed host key

**Files:** new `backend/migrations/versions/0021_executor_servers.py`; change `backend/tests/security/test_db_privileges.py` and `backend/tests/test_migrations.py`.

**Tests first:**
- `test_db_privileges.py`:
  - Add `"servers": frozenset({"SELECT"})` to `EXECUTOR_GRANTS`, and update the comment above it.
  - Add `EXECUTOR_COLUMN_GRANTS = {("servers", c, "UPDATE") for c in ("host_key_changed_at", "host_key_offered", "host_key_offered_at")}`.
  - In `test_the_column_grants_are_the_declared_ones`, replace `== set()` for `EXECUTOR_ROLE` with `== EXECUTOR_COLUMN_GRANTS`.
  - Add `test_the_executor_role_may_flag_a_host_key_and_change_nothing_else_on_servers`, modelled on `test_the_collector_role_may_flag_a_host_key_and_change_nothing_else_on_servers` (line ~286), with `SET LOCAL ROLE megooitadmin_executor`.
- `test_migrations.py`: add `test_0021_goes_down_and_up_again`. Downgrade to `"0020"`, then assert `has_table_privilege('megooitadmin_executor', 'servers', 'SELECT')` is false. In a `finally`, call `upgrade_to_head()`, then assert it is true.

**Run:** `cd backend && megoocolab-runner services run test -- uv run pytest tests/security/test_db_privileges.py tests/test_migrations.py`. Expect the new and changed tests to fail on missing grants, and `test_revisions_are_numbered_consecutively_from_0001` still passes.

**Implement:** `revision = "0021"`, `down_revision = "0020"`, `EXECUTOR = "megooitadmin_executor"`.
- `upgrade()`:
  - `GRANT SELECT ON servers TO {EXECUTOR}`, with the comment "One server per execution: it checks the server and signs in through open_connection()".
  - `GRANT UPDATE (host_key_changed_at, host_key_offered, host_key_offered_at) ON servers TO {EXECUTOR}`, with the comment "open_connection() flags a changed host key: FOR UPDATE needs UPDATE on one column".
- `downgrade()`: the two matching REVOKEs, column grant first.

**Run again:** the same command, plus `megoocolab-runner services run migrate -- sh -c 'uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head'`. Expect all to pass. `test_the_models_match_the_migrations` stays green, since no table changed.

**Commit:** `feat(executor): the executor's role reads servers and may flag a changed host key`

### Step 2. The executor's five settings

**Files:** change `backend/app/core/config.py` and `backend/tests/test_settings.py`.

**Tests first:** in `test_settings.py`:
- `test_the_executor_settings_have_their_defaults`: delenv the five variables. Expect `executor_token is None`, port `8100`, timeouts `60` and `3600`, `executor_max_output_kb == 1024` and `executor_max_output_bytes() == 1048576`.
- `test_the_executor_token_is_never_in_a_repr`: with `EXECUTOR_TOKEN` set to 40 characters, the value is not in `repr(Settings(...))`.
- `test_the_executor_limits_must_be_positive`, parametrized over `EXECUTOR_TIMEOUT_SECONDS`, `EXECUTOR_MAX_TIMEOUT_SECONDS`, `EXECUTOR_MAX_OUTPUT_KB` and `EXECUTOR_PORT` set to `0`: each raises `ValidationError`.

**Run:** `cd backend && megoocolab-runner services run test -- uv run pytest tests/test_settings.py`. Expect AttributeError and no ValidationError.

**Implement:** after `vault_master_key_file`, add a commented block:
- `executor_token: str | None = Field(default=None, repr=False)`. Comment: the door's shared token; unset or empty keeps the door shut; the executor only.
- `executor_port: int = Field(default=8100, ge=1, le=65535)`
- `executor_timeout_seconds: int = Field(default=60, ge=1)`
- `executor_max_timeout_seconds: int = Field(default=3600, ge=1)`
- `executor_max_output_kb: int = Field(default=1024, ge=1)`
- `def executor_max_output_bytes(self) -> int: return self.executor_max_output_kb * 1024`

The length rule for the token lives in `app/executor/auth.py` (Step 8), so the backend's own settings never fail on it.

**Run again:** the same command passes.

**Commit:** `feat(executor): the executor's token, port, timeouts and output cap are settings`

### Step 3. SSH client: which shell a server has, and a script on stdin under timeout

**Files:** change `backend/app/ssh/client.py` (contract C1; add a sentence to the module docstring) and `backend/tests/ssh/test_ssh_client.py`; new `backend/tests/executor_helpers.py` with `without_bash` only for now.

`executor_helpers.without_bash(fake_server, user="ops")` is a context manager:
- Assert `fake_server.exec("readlink", "-f", "/bin/bash").stdout.strip() == "/usr/bin/bash"`.
- Run `fake_server.exec("usermod", "-s", "/bin/sh", user)` and assert it succeeded.
- Then `with fake_server.hidden("/usr/bin/bash"): yield`.
- In a `finally`, run `usermod -s /bin/bash user`.

Every account's login shell is `/bin/bash`, and sshd starts each command through it, so bash can be hidden only for an account whose shell is sh.

**Tests first** (fake server; connect as `megoo` unless stated):
- `test_shell_of_finds_bash_and_timeout`: expects `ShellInfo("bash", True)`.
- `test_shell_of_falls_back_to_sh_without_bash`: within `without_bash`, connect as `ops`; expects `ShellInfo("sh", True)`.
- `test_shell_of_reports_no_timeout`: within `fake_server.hidden("/usr/bin/timeout")`; expects `has_timeout is False`.
- `test_run_stdin_script_runs_the_script_and_reads_its_exit_status`: `b"echo hi\nexit 3\n"` gives kept `b"hi\n"`, exit 3 and output_bytes 3.
- `test_run_stdin_script_keeps_error_output_in_order_when_the_script_merges_it`: `b"{ echo one; echo two >&2; echo three; } 2>&1\n"` gives `b"one\ntwo\nthree\n"`.
- `test_run_stdin_script_runs_under_sh_without_bash` (as `ops` within `without_bash`): shell `"sh"` and `b"echo $0\n"`; exit 0.
- `test_the_timeout_ends_a_sleeping_command_on_the_server`: `b"sleep 30\n"`, timeout=1. Expect exit 124, `clock_ran_out` False, and afterwards `fake_server.exec("pgrep", "-f", "sleep 30").returncode == 1`.
- `test_output_past_keep_is_counted_and_the_exit_status_still_read`: `b"head -c 200000 /dev/zero\nexit 4\n"`, keep=1000. Expect `len(kept) == 1000`, output_bytes 200000 and exit 4.
- `test_run_stdin_script_refuses_bad_arguments` (no channel): shell `"zsh"`, timeout 0, timeout `1.5` and keep 0 each raise `ValueError`.

**Run:** `cd backend && megoocolab-runner services run test -- uv run pytest tests/ssh/test_ssh_client.py`. Expect ImportError.

**Implement:** C1. The command string is `f"timeout -k {KILL_AFTER} {timeout} " + ("bash --noprofile --norc -s" if shell == "bash" else "sh -s")`. Use `conn.create_process(command, encoding=None, stderr=asyncssh.DEVNULL)`. On a write error, close and raise `SshError`. Read in `SCRIPT_CHUNK` pieces inside `asyncio.timeout(timeout + KILL_AFTER + BACKSTOP_SLACK)`, then `await process.wait()`. In a `finally`, `process.close()`, and wait for `wait_closed()` (`CLOSE_TIMEOUT`) only when the clock did not run out.

**Run again:** the same command passes, and so does `tests/ssh/test_ssh_shell.py`.

**Commit:** `feat(ssh): a script runs on stdin under timeout in bash, or sh where bash is missing`

### Step 4. The script: export lines and an eval of the command

**Files:** new `backend/app/executor/__init__.py` (docstring: the executor, the only process that opens values; runs from the backend's image as `python -m app.executor`), new `backend/app/executor/script.py` (C2) and new `backend/tests/executor/test_executor_script.py`.

**Tests first:**
- `test_the_script_has_its_exact_bytes`: `build_script([("A", b"x'y")], "echo \"$A\"")` gives `b"export A='x'\\''y'\neval 'echo \"$A\"' </dev/null 2>&1\n"`.
- `test_without_exports_the_script_is_the_eval_alone`.
- `test_a_hard_value_comes_out_of_a_real_shell_unchanged`, parametrized `["sh", "bash"]`. The value is `b"a'b\"c$d\\e\nf\xff\xfe g"`. Script: `build_script([("V", value)], 'printf %s "$V"')`. `subprocess.run([shell, "-s"], input=script, capture_output=True)`, and stdout equals the value.
- `test_a_command_with_quotes_and_lines_runs_as_written`, parametrized over sh and bash: the command `"printf '%s\\n' \"it's\"\necho 'two'"` gives `b"it's\ntwo\n"`.
- `test_a_command_that_reads_stdin_reads_nothing_of_the_script`: `build_script([("V", b"secret-value-1")], "cat; echo done")` run through bash gives `b"done\n"`.
- `test_a_nul_byte_is_refused_without_the_value_in_the_message`: `NotExportable` names `V` and does not hold `secret`.
- `test_a_bad_name_is_refused`: `"1A"` and `"A-B"` raise ValueError.

**Run:** `cd backend && megoocolab-runner services run test -- uv run pytest tests/executor/test_executor_script.py`. Expect ModuleNotFoundError.

**Implement:** C2. No I/O.

**Run again:** the same command passes.

**Commit:** `feat(executor): the script exports each value and evals the command, each as one quoted word`

### Step 5. Redact, then cut

**Files:** new `backend/app/executor/output.py` (C3) and new `backend/tests/executor/test_executor_output.py`.

**Tests first:**
- `test_an_output_under_the_cap_is_returned_whole_and_redacted`: the value appears once, and the output holds `[REDACTED:DB]` and not the value.
- `test_an_output_over_the_cap_is_cut_and_marked`: no redactor, kept 100 bytes, total 500, cap 50. Expect 50 bytes and `truncated`.
- `test_no_margin_without_secrets`: `margin_for(0) == 0`, and `redact_and_cut(b"x"*60, 60, 50, 0, None).output == b"x"*50`.
- `test_margin_covers_the_longest_form`: `margin_for(10) == 196`.
- `test_a_value_at_every_offset_around_the_cap_leaves_no_part` (the core test). Value `b"s3cr3t-value-XY"`, cap 64, margin `margin_for(len(value))`. For every offset 0..cap+margin and both totals (equal to the text, and the text plus 10,000 more bytes, of which only the first `cap + margin` are kept), the text is `b"." * offset + value + b"." * 400`. Assert that no 4-byte or longer substring of the value is in `cut.output`.
- `test_the_sha256_is_of_the_returned_bytes`.

**Run:** `cd backend && megoocolab-runner services run test -- uv run pytest tests/executor/test_executor_output.py`. Expect ModuleNotFoundError.

**Implement:** C3. Its docstring says why the margin is 18 times the longest value plus 16: the longest spelling of each byte, written as `%XX`.

**Run again:** the same command passes, and so does `tests/vault/test_vault_redactor.py`.

**Commit:** `feat(executor): an output is redacted whole, then cut, so half a value never remains`

### Step 6. Request, events, and preparing an execution: checks, the record first, then the values

**Files:** new `backend/app/executor/schemas.py` (C4), `audit.py` (C5) and `service.py` (C6: `ExecutionFailed`, `Prepared`, `Executor.__init__` and `prepare`; `execute` comes in Step 7). Change `backend/tests/vault_helpers.py` (`make_secret(..., env_var: str | None = None)` inserts `env_var`), `backend/tests/executor_helpers.py` and `backend/tests/conftest.py`. New `backend/tests/executor/test_executor_service.py`.

**Fixture in `conftest.py`:** `executor(clean_vault, executor_sessions, fake_server, monkeypatch)`:
- Patch `app.inventory.connection.SessionLocal` to `executor_sessions`.
- Run `keys.init_key` in an executor session and commit.
- Return `Executor(executor_sessions, keys.load_key_file(), get_settings())`.

**Helpers added to `executor_helpers.py`:**
- `stored_secret(name, value, *, server_id=None, env_var=<name>, group_id=None) -> UUID`: `make_secret` with `env_var`, `DatabaseSecretBackend(api session).put`, and as owner a `secret_grants` row for `server_id` when it is given.
- `audit_rows(action) -> list` (owner; `action`, `result`, `result_detail`, `context`, `target_id`).
- `usage_rows(secret_id) -> list`.
- `ask(server_id, command="true", secrets=(), **fields) -> ExecutionRequest`.
- `server = collector_helpers.pinned_server`.

**Tests first** (`prepare` only):
- Refusals, parametrized: `server_not_found` (404); `not_an_ssh_server` (os windows); `host_key_not_pinned` (`pinned=False` with `host_key` NULL set as owner); `host_key_changed` (`host_key_changed_at` set); `unknown_secret`; `secret_not_exportable` (env_var None); `duplicate_env_var`; `secret_not_allowed` (no grant). Each case raises `ExecutionFailed` with the status and reason, writes one `execution.refused` with that reason and result failure, writes no `secret_usage` row and makes no SSH sign-in (`fake_server.sign_ins()` unchanged).
- `test_names_match_without_regard_to_case_and_the_stored_spelling_is_used`.
- `test_the_use_and_the_started_event_are_committed_before_any_value_is_opened`: monkeypatch `app.audit.writer.record` (as imported in `app.executor.service`) to raise `AuditChainBusy` for `execution.started`, and patch `DatabaseSecretBackend.get` to fail the test if it is called. Expect `ExecutionFailed(503, "audit_unavailable")` and no usage rows.
- `test_started_holds_the_command_names_tool_and_limits_and_usage_rows_are_written`.
- `test_a_short_value_ends_with_value_too_short_after_the_record`: the usage row exists, and `execution.finished` has result error and reason `value_too_short`.
- `test_a_value_with_nul_ends_with_value_not_exportable`.
- `test_the_bounds_are_checked_before_anything_is_written`: `timeout_seconds=3601` gives 422 `timeout_too_long` and no event.
- `test_prepared_has_no_repr_of_its_values`.

Schema tests in the same file: an extra field, a NUL in the command, 17 secrets and `"a"`/`"A"` twice each fail validation.

**Run:** `cd backend && megoocolab-runner services run test -- uv run pytest tests/executor/test_executor_service.py tests/security/test_vault_storage.py`. Expect ImportError first.

**Implement:** C4, C5 and `prepare` exactly as in C6, in that order.

**Run again:** the same command passes.

**Commit:** `feat(executor): an execution is checked, recorded, then its values are opened`

### Step 7. Running an execution: connect, send over stdin, redact, record the end

**Files:** change `backend/app/executor/service.py` (`Executor.execute`, C6) and `backend/tests/executor/test_executor_service.py`.

**Tests first** (fake server, `executor` fixture, the server pinned as `megoo` unless stated):
- `test_a_command_using_a_secret_runs_and_its_output_is_redacted`: secret `TEST_SECRET` with an 18-byte value; command `echo "$TEST_SECRET"; echo ok`. Expect exit 0, output `"[REDACTED:TEST_SECRET]\nok\n"`, shell `"bash"`, `timed_out` False, and `execution.finished` with success, `output_sha256`, `output_bytes` and `truncated` False. No row's text holds the value.
- `test_a_command_without_secrets_runs`.
- `test_error_output_is_mixed_in_where_it_was_printed`: `echo a; echo b >&2; echo c` gives `"a\nb\nc\n"`.
- `test_a_non_zero_exit_is_a_failure_event`: `exit 7` gives exit 7 and finished result failure.
- `test_a_timeout_is_reported`: `sleep 30` with `timeout_seconds=1` gives `timed_out` True, exit 124 and result failure.
- `test_a_long_output_is_cut_and_marked`: `head -c 300000 /dev/zero | tr '\0' x` with `max_output_bytes=1000` gives a 1000-byte output, `truncated` True and `output_bytes == 300000`.
- `test_sh_runs_where_bash_is_missing`: server username `ops`, within `without_bash`. Expect `shell == "sh"`, and the finished event detail shell `"sh"`.
- `test_no_timeout_command_ends_with_timeout_unavailable`: within `fake_server.hidden("/usr/bin/timeout")`. Expect 409, finished error, and the usage row kept.
- `test_a_host_key_change_flags_the_server`: the pinned key is replaced, as owner, with a generated `ssh-ed25519` line. Expect 502 `host_key_changed`, `host_key_changed_at` set and one `server.host_key_mismatch` event. This proves migration 0021 through the executor's role.
- `test_an_unreachable_server_is_502` (port of a closed socket; see `closed_port` in `test_ssh_client.py`).
- `test_the_log_holds_no_value_and_no_output` (`caplog` at DEBUG): a log line holds the execution ID and the secret name, and no line holds the value or the output.

**Run:** `cd backend && megoocolab-runner services run test -- uv run pytest tests/executor/test_executor_service.py tests/ssh/test_ssh_client.py`. Expect AttributeError on `execute`.

**Implement:** `execute` as in C6, using `open_connection`, `client.shell_of`, `build_script`, `client.run_stdin_script` and `redact_and_cut`.

**Run again:** the same command passes.

**Commit:** `feat(executor): an execution runs over SSH with its values on stdin and answers redacted output`

### Step 8. The door: POST /internal/executions behind the token, and GET /internal/health

**Files:** new `backend/app/executor/auth.py` and `backend/app/executor/main.py` (C7); new `backend/tests/executor/test_executor_door.py`; change `backend/tests/security/test_audit_coverage.py`.

**Fixture (in the test file):** `door(executor, executor_sessions)`. It builds `create_app(get_settings().model_copy(update={"executor_token": TOKEN}), sessions=executor_sessions, private_half=keys.load_key_file())`, wrapped in `httpx.AsyncClient(transport=ASGITransport(app, client=("127.0.0.1", 50000)), base_url="http://test")`. `TOKEN = "t" * 40`.

**Tests first:**
- `test_no_token_set_gives_503_and_no_event`: settings with `executor_token=None`, then again with `""`.
- `test_a_wrong_token_gives_401_and_access_denied`: a missing header, `Bearer wrong` and `Basic ...` each give one `executor.access_denied` with `source_ip` 127.0.0.1.
- `test_a_short_token_stops_the_start`: `create_app` with a 31-character token raises RuntimeError naming `EXECUTOR_TOKEN`.
- `test_health_needs_no_token`: 200 `{"status": "ok"}`.
- `test_a_request_runs_through_the_door`: `echo hi` gives 200 and the answer has the eight fields.
- `test_refusals_answer_their_status_and_reason`: an unknown server gives 404 `{"detail": "server_not_found"}`; an unknown secret gives 409; a body with an extra field gives 422; `timeout_seconds=3601` gives 422 `timeout_too_long`.
- `test_the_door_serves_no_documentation`: `/docs` and `/openapi.json` give 404.
- `test_exec_address_is_the_address_that_reaches_the_database`: `exec_address("postgresql+asyncpg://u:p@127.0.0.1:5432/x") == "127.0.0.1"`.
- In `test_audit_coverage.py`: `test_the_executor_app_has_exactly_its_two_routes`. `{f"{m} {r.path}" for r in api_routes(app) for m in r.methods} == {"POST /internal/executions", "GET /internal/health"}`, with `app = executor create_app(..., private_half=generate_master_key())`. The executor writes its events itself, in its own transactions, so `audited()` does not apply.

**Run:** `cd backend && megoocolab-runner services run test -- uv run pytest tests/executor/test_executor_door.py tests/security/test_audit_coverage.py`. Expect ImportError.

**Implement:** C7.

**Run again:** the same command passes.

**Commit:** `feat(executor): the executor's door takes requests only with its token, and stays shut without one`

### Step 9. The executor's process, its healthcheck and its key directory in the image

**Files:**
- New `backend/app/executor/__main__.py` and `backend/app/executor/health.py`.
- Change `backend/Dockerfile`: add `&& install -d -o megooitadmin -g megooitadmin -m 0700 /var/lib/megooitadmin/vault` to the RUN line, and update its comment.
- Change `tools/test-services/docker-compose.image.yml`: the backend gets `DATABASE_EXECUTOR_URL: postgresql+asyncpg://megooitadmin_executor:megooitadminexecutor@db:5432/${DB_NAME}`.
- Change `megoocolab.toml` `[services.image.env]`: add `IMAGE_EXECUTOR_DATABASE_URL = "postgresql+asyncpg://megooitadmin_executor:megooitadminexecutor@localhost:${DB_PORT}/megooitadmin"`.
- Change `backend/tests/executor/test_executor_door.py` and `backend/tests/test_container.py`.

**`__main__.main()`:**
1. Set up logging as the collector does.
2. Run `check_token_setting(settings)`.
3. `asyncio.run(_start())`. `_start` runs `keys.init_key` with `SessionLocal`, commits and logs `cli._MESSAGES[result]`. Then it loads `keys.load_key_file()`, takes `exec_address(settings.database_url)`, and serves `uvicorn.Server(uvicorn.Config(create_app(settings, private_half=key), host=address, port=settings.executor_port, proxy_headers=False, log_level="info"))`.
4. A `VaultError` or `RuntimeError` prints the message to stderr and exits 1, and any other exception is logged and exits 1, so Compose restarts the executor.

**`health.main()`:** GET `http://{exec_address(settings.database_url)}:{settings.executor_port}/internal/health` with a 2-second timeout. 0 on 200, else 1.

**Tests first:**
- Door file: `test_main_stops_with_status_1_on_a_short_token` (monkeypatch env `EXECUTOR_TOKEN` to 31 characters, `get_settings.cache_clear()`, and `pytest.raises(SystemExit)` with code 1, before any database call). `test_health_is_1_when_nothing_listens` (port of a closed socket).
- `test_container.py` (`-m docker`):
  - `test_the_executor_role_logs_in_and_is_not_a_superuser` (`IMAGE_EXECUTOR_DATABASE_URL`).
  - `test_the_image_runs_the_executor_which_makes_its_master_key_and_answers_health`. Run `docker run -d --name {project}-executor-probe --network BACKEND_NETWORK -e DATABASE_URL=<executor url on db> --entrypoint python BACKEND_IMAGE -m app.executor`. Poll `docker exec <name> python -m app.executor.health` until it returns 0 (60 s). Assert `docker exec <name> stat -c %a /var/lib/megooitadmin/vault/master.key` is `600`. In a `finally`, `docker rm -f`.

**Run:** `cd backend && megoocolab-runner services run test -- uv run pytest tests/executor/test_executor_door.py`, then `megoocolab-runner services run image -- uv run pytest -m docker`. Both fail first.

**Implement** as above.

**Run again:** both commands pass.

**Commit:** `feat(executor): python -m app.executor makes its key, binds on exec and serves the door`

### Step 10. The executor in Compose, its role's password in .env, and the stack checks

**Files:**
- `docker-compose.yml`:
  - New `executor` service: the backend's image line, `restart: unless-stopped`, `entrypoint: ["python", "-m", "app.executor"]`.
  - Its environment: `DATABASE_URL: postgresql+asyncpg://megooitadmin_executor:${POSTGRES_EXECUTOR_PASSWORD:?POSTGRES_EXECUTOR_PASSWORD is not set. Run make up or see .env.example}@db:5432/megooitadmin`, `EXECUTOR_TOKEN: ${EXECUTOR_TOKEN:-}`, `EXECUTOR_TIMEOUT_SECONDS: ${EXECUTOR_TIMEOUT_SECONDS:-60}`, `EXECUTOR_MAX_TIMEOUT_SECONDS: ${EXECUTOR_MAX_TIMEOUT_SECONDS:-3600}`, `EXECUTOR_MAX_OUTPUT_KB: ${EXECUTOR_MAX_OUTPUT_KB:-1024}`.
  - Its volumes: `vault_key:/var/lib/megooitadmin/vault` and `ssh_key:/var/lib/megooitadmin/ssh:ro`.
  - `networks: [exec, servers]`, `depends_on` a healthy backend, and the healthcheck `["CMD", "python", "-m", "app.executor.health"]` with `*healthcheck-timing`. Comments say why: the door is on `exec` only, `vault_key` holds the master key, and losing it loses every secret.
  - The backend gets `DATABASE_EXECUTOR_URL` with the same `:?` message.
  - New volume `vault_key: {}`.
- `docker-compose.build.yml`: `executor` with `image: megooitadmin-backend:${MEGOOITADMIN_VERSION:-dev}` and `pull_policy: never`.
- `Makefile` `.env` rule:
  - Creation writes `POSTGRES_EXECUTOR_PASSWORD` after `POSTGRES_LOGS_PASSWORD`. The random check becomes `[0-9a-f]{224}`, and the comment says five passwords.
  - Completion appends it when it is missing, with the message `Added POSTGRES_EXECUTOR_PASSWORD to .env: the executor opens stored secrets as the restricted role megooitadmin_executor.`
  - It never writes `EXECUTOR_TOKEN`.
- `.env.example`: a `POSTGRES_EXECUTOR_PASSWORD=` paragraph, and a commented `#EXECUTOR_TOKEN=` paragraph saying it stays unset until the gateway exists (Phase 4). Add commented lines for the three limits.
- `tools/stacks/dev.env` and `e2e.env`: `POSTGRES_EXECUTOR_PASSWORD=megooitadminexecutor` and `EXECUTOR_TOKEN=dev-executor-token-not-a-secret-0001` (e2e: `...-0002`).
- `megoocolab.toml` `[services.stack.env]`: `POSTGRES_EXECUTOR_PASSWORD = "megooitadminexecutor"` and `EXECUTOR_TOKEN = "stack-executor-token-not-a-secret-01"`.

**Tests first:**
- `test_makefile.py`: add `EXECUTOR_LINE`, and update every expected `.env` regex and every stdout list (the creation regex gets five passwords, all distinct). Add `test_the_env_rule_adds_only_the_executor_password_to_an_env_without_it` and `test_the_env_rule_never_writes_an_executor_token` (no `EXECUTOR_TOKEN` in the created or completed file).
- `test_stack.py`:
  - `NETWORKS["executor"] = {"exec", "servers"}`; rename the count test to nine services.
  - The `ssh_key` test includes the executor read-only.
  - New `test_only_the_executor_mounts_the_vault_key_volume`.
  - The two image tests and the overlay test include the executor.
  - New `test_the_executor_runs_the_backends_image_as_its_own_role`: entrypoint, `DATABASE_URL` prefix `megooitadmin_executor:`, no `AUTH_SECRET_KEY`/`DATABASE_OWNER_URL`, `depends_on` backend healthy, healthcheck.
  - New `test_the_backend_sets_the_executor_password_and_does_not_hold_it`.
  - New `test_the_backend_holds_no_executor_token` (`"EXECUTOR_TOKEN" not in _environ_of("backend")`).
  - New `test_the_backend_cannot_connect_to_the_executors_port`: `_compose("exec", "-T", "backend", "python", "-c", "import socket; socket.create_connection(('executor', 8100), timeout=3)").returncode != 0`, together with the True case that `backend` resolves `executor`.
  - Add `("executor", "db", True)` and `("executor", "valkey", False)` to the resolve cases, and the executor to `_resolves`.

**Run:** `cd backend && megoocolab-runner services run test -- uv run pytest tests/test_makefile.py tests/test_workflows.py`, then `megoocolab-runner services run stack -- uv run pytest -m stack`. Both fail first.

**Implement** as above. `test_workflows.py` must still pass unchanged: the release builds two images.

**Run again:** both commands pass.

**Commit:** `feat(executor): the executor runs as its own Compose service on exec and servers`

### Step 11. The secret-leak suite

**Files:** new `backend/tests/security/test_secret_leak.py`.

**Setup per test:** the `executor` fixture and the Step 8 door fixture. Either import `door` from a shared place, or move it into `conftest.py` as `executor_door` and update `test_executor_door.py` to use it. The canary is `b"mita42-canary-" + os.urandom(8).hex().encode()`, stored through the API's role as `TEST_SECRET` (env var `TEST_SECRET`) and allowed on a server pinned to the fake server. `forms(canary)` returns raw, base64 (both alphabets), hex (both cases), URL-encoded (`urllib.parse.quote(..., safe="")`) and JSON-escaped.

**Tests:**
- `test_the_value_is_absent_from_ps_and_cmdline_while_the_command_runs`: post `printf '%s' "$TEST_SECRET" | wc -c; sleep 4; echo "$TEST_SECRET"` as a task. While it runs, every 0.2 s read `fake_server.exec("ps", "-eo", "args")` and `fake_server.exec("sh", "-c", "cat /proc/[0-9]*/cmdline 2>/dev/null | tr '\\0' ' '")` and assert the canary is absent. Assert at least one poll saw `timeout -k 5`.
- `test_no_file_on_the_server_holds_the_value_afterwards`: `grep -rlF <canary> /home /root` returns 1. sshd's log (`docker logs <container>`) does not hold it.
- `test_the_returned_output_holds_the_marker_and_no_form_of_the_value`: the command prints the raw value, its base64 (`printf %s "$TEST_SECRET" | base64`) and its hex (`od -An -tx1 | tr -d ' \n'`). The output holds `[REDACTED:TEST_SECRET]` and no form.
- `test_no_table_holds_the_value`: as owner, `SELECT t::text FROM <table> t` for every table in `information_schema.tables` of `public` except TimescaleDB internals. No form is in any row; `audit_log` and `secret_usage` must have rows.
- `test_no_log_record_and_no_error_answer_holds_the_value`: `caplog` at DEBUG for the whole run of one success and one refusal (`secret_not_allowed` on a second server). Neither the records nor `response.text` hold a form.
- `test_a_value_printed_across_the_cap_leaves_no_part`: with `max_output_bytes=1000`, print 995 dots, then the canary, then 50,000 dots. Assert no 4-byte or longer substring of the canary is in the output, and `truncated` is True.
- `test_a_command_that_reads_stdin_prints_nothing_of_the_script`: `cat; echo done` gives output `"done\n"`.

**Run:** `cd backend && megoocolab-runner services run test -- uv run pytest tests/security/test_secret_leak.py tests/executor`. Every test should pass on the code from Steps 3 to 8. A failure is a leak: fix it in the unit at fault, with a unit test, in this step.

**Commit:** `test(security): the secret-leak suite proves a value stays out of ps, history, output, tables and logs`

### Step 12. Documentation: the executor, its .env line and its volume

**Files:**
- `README.md`:
  - "Run it" lists the executor among the services.
  - The `.env` bullet names `POSTGRES_EXECUTOR_PASSWORD` (and fixes "three random database passwords" to five).
  - A new bullet, **The vault's master key**: the `vault_key` volume holds it, back it up next to `ssh_key`, and losing it loses every stored secret.
  - "Upgrade" says `make upgrade` adds `POSTGRES_EXECUTOR_PASSWORD` and starts the `executor` service, and that its door stays shut (no `EXECUTOR_TOKEN`) until Phase 4.
- `docs/server-setup.md`: a new `## What the executor runs` section before `## Run it again`. It says:
  - The executor signs in as the server's account.
  - It runs `timeout -k 5 <seconds> bash --noprofile --norc -s` (or `sh -s` without bash) and writes the export lines and the command to its stdin, so the values never appear in a command line or a history.
  - It needs `timeout` (coreutils).
  - A command that passes a value as an argument shows it in `ps` while it runs, and the approving admin is the control.
- `AGENTS.md`:
  - "Security suites": the secret-leak suite is now part of `make test-security`, with one sentence on what it covers. "Phase 4" stays for the approval-bypass suite.
  - "Migrations": a table or column the executor needs is declared in `EXECUTOR_GRANTS`, and its column grants in `EXECUTOR_COLUMN_GRANTS`.
  - "Checks": the `image` set sets `IMAGE_EXECUTOR_DATABASE_URL`.

**Run:** `cd backend && megoocolab-runner services run test -- uv run pytest tests/test_workflows.py tests/test_makefile.py`. This step adds no test, so the command checks that nothing those files read broke.

**Commit:** `docs(executor): the executor's service, its .env line, the vault_key backup and what it runs on a server`

## Final verification

Run from `backend/`. The backend has no parallel runner (no `pytest-xdist`), so the full suite runs as AGENTS.md documents:

1. `megoocolab-runner services run test -- uv run pytest` runs the whole backend suite, including `tests/executor` and `tests/security/test_secret_leak.py`.
2. `megoocolab-runner services run image -- uv run pytest -m docker` checks the image: the executor makes its key with mode 0600 and answers health, and its role signs in.
3. `megoocolab-runner services run stack -- uv run pytest -m stack` checks the stack: nine services, the executor on `exec` and `servers` only, `vault_key` mounted only by the executor, and the backend unable to reach port 8100.
4. `cd .. && make test-security` runs the security suites, the secret-leak suite included.
5. `megoocolab-runner services run migrate -- sh -c 'uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head'` takes `0021` down and up again.
