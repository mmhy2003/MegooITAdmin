# MITA-42 design: the executor service, with secret injection over stdin

## Goal

MegooITAdmin gets the executor: its own service that opens stored values in memory, runs one command on one server
over SSH with the values exported through the shell's stdin, redacts the output, and records each use. A value never
appears in a command line the executor starts, in shell history, in the returned output, in the audit log or in a log
line.

Nothing a person can see changes in this task: no page, no API route of the backend. Mockup v1 is the picture of this
design.

## Terms

| Term | Meaning | Avoid |
|---|---|---|
| **Executor** | The service that opens stored values and runs commands over SSH. | vault service, runner |
| **Execution** | One command run on one server by the executor, from the request to the answer. | run, job |
| **Caller** | The service that asks the executor for an execution. The gateway from Phase 4; only tests in this task. | client |
| **The door** | The executor's HTTP route that takes a request for an execution. | endpoint (as the general word), API |
| **Value** | A secret's content in clear, as bytes (MITA-40). | plaintext, payload |
| **Injected value** | A value the executor put into one command (MITA-41). | used secret |
| **Script** | What the executor writes to the remote shell's stdin: the `export` lines, then the command. | payload, wrapper |
| **Marker** | The text `[REDACTED:NAME]` that replaces a form of a value (MITA-41). | mask |
| **Cap** | The most output, in bytes, an execution returns. | limit (alone) |
| **Master key** | The key pair that wraps every data key; its private half is a file on the executor (MITA-40). | KEK |

## Decisions

### Locked decisions

**1. The door is HTTP on `exec` with a shared token, and it stays shut until Phase 4.**

The executor serves one HTTP route, bound only to its address on the `exec` network. Every request carries
`EXECUTOR_TOKEN`, compared in constant time. With no token set, the route refuses every request. `make up` does not
write a token for the real instance; Phase 4 adds it when the gateway exists. The test, dev and e2e stacks set a
throwaway one.

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **HTTP on `exec` with a shared token, shut until Phase 4** | good | good | mixed | good |
| HTTP on `exec`, guarded by the network only | good | good | poor | good |
| A queue table in the database, no listener | mixed | mixed | good | good |
| No door yet: a Python function and tests only | — | mixed | good | good |

- **Weakest axis of the chosen option: risk.** It is a network door that runs commands. From Phase 4 until the
  executor reads the approval row itself, someone who holds the token and reaches `exec` could run a command nobody
  approved. That means "could break", not "hard to undo". Phase 4 must add the approval check inside the executor
  before a real instance gets a token (see Deferred).
- **Network only** lost because `servers` is not an internal network and the backend, the collector and the logs worker
  are on it with the executor: one binding mistake would let the browser-facing backend ask for executions.
- **The queue table** lost because it needs an `executions` table now, which Phase 4 owns together with approvals, and
  the caller would get its answer by polling. It was close: it has no inbound port at all.
- **No door yet** lost because the task asks for an internal API, and Phase 4 would have to add and prove the transport
  on top of everything else.

### Routine choices

The person's answers:

- The code lives in `backend/app/executor/` and runs from the backend's image with its own entrypoint, like the
  collector and the logs worker. `executor/` keeps its `.gitkeep`. Its own image lost because of a second lock file
  and a third release image; it can still be split out later, since nothing stored depends on the image.
- The command runs in bash where the server has it, else in sh. The executor looks first and reports which shell ran,
  in the answer and in the audit event.
- The caller gets one text: error output is mixed in where it was printed.
- When the output passes the cap, the command finishes. The executor keeps the first part, throws the rest away and
  says the output was cut.
- The timeout is 60 seconds when the caller gives none, and at most 3600 seconds. The cap is 1024 KiB. All three are
  settings.
- The audit events keep no output: only its size, whether it was cut and its SHA-256. The redacted output goes to the
  caller, and to the `executions` table from Phase 4.
- Mockup v1 was accepted without change, with the choices below that it showed as assumed.

My choices, shown in the mockup and accepted with it:

- One server per execution. A caller that targets several servers asks once per server.
- Before any value is opened, the executor checks that each secret exists, has an environment variable name
  (`secrets.env_var`) and is allowed on this server (`secret_grants.server_id`). Tool grants are not checked here:
  MITA-40 left their meaning to the gateway. The `tool` of the request is only written to `secret_usage.tool`.
- The use is recorded before the command runs: the `secret_usage` rows are committed with `execution.started`, and
  only then are the values opened. A value is never opened without a record. The cost: a use is logged even when SSH
  then fails.
- The script is `export NAME='value'` lines, then the command as one quoted word given to `eval`, with `/dev/null` as
  its stdin. A command that reads stdin can neither read the script nor wait forever.
- The timeout is enforced on the server with `timeout -k 5`, so a command cannot outlive it even when the executor
  dies. A server without the `timeout` command is refused.
- Redact, then cut: the executor keeps a little more than the cap, redacts all of it, cuts to the cap, and drops the
  end of an output it stopped keeping, so half a value can never remain.
- Names: the `vault_key` volume, port 8100, `POST /internal/executions`, `POSTGRES_EXECUTOR_PASSWORD`.

My choices, not in the mockup:

- A new SSH connection for each execution, through `open_connection()`, with the platform's SSH key from the
  `ssh_key` volume, read-only. The key moves into the vault in a later Phase 3 task.
- The executor's role gets on `servers` exactly what the collector's and the logs worker's roles have: SELECT, and
  UPDATE on the three host-key columns that `open_connection()` writes when a server presents another key.
- The service does at start what `init-key` does, so a fresh install gets its master key without a manual step.
- A wrong token writes the audit event `executor.access_denied`. A request while no token is set writes none: the
  door is shut, and the refusal is only logged.
- A request without secrets is valid. From Phase 4 every approved command goes through the executor.
- The command is stored in `execution.started` as the caller gave it. The values are not open yet at that moment, so
  it cannot be redacted; commands name secrets as `$NAME`.
- Unlimited executions at once. Each holds at most about 2.2 MiB of output in memory.

## Verified facts

From the repository:

- `executor/` holds only `.gitkeep`. The collector and the logs worker run from the backend's image with
  `entrypoint: ["python", "-m", "app.collector"]` and `["python", "-m", "app.logs.worker"]`, each with its own
  database role in `DATABASE_URL`, `depends_on` a healthy backend and a healthcheck module (`docker-compose.yml`,
  `backend/app/collector/__main__.py`, `backend/app/collector/health.py`).
- Networks: `db` is on `core` and `exec`; the backend is on `edge`, `core`, `servers` and `desktop`; the collector and
  the logs worker are on `core` and `servers`. `exec` is internal, `servers` is not (`docker-compose.yml`). So the
  executor reaches `db` only over `exec`, and shares `servers` with three other services.
- The executor's role has SELECT on `secrets`, `secret_values` and `secret_grants`, INSERT on `secret_usage`, SELECT
  and INSERT on `vault_keys`, INSERT on `audit_log`, and SELECT and UPDATE on `audit_chain_head`. It has nothing on
  `servers` (`backend/migrations/versions/0020_vault.py`, `EXECUTOR_GRANTS` in
  `backend/tests/security/test_db_privileges.py`). The newest migration is `0020`.
- The collector's and the logs worker's roles have `SELECT ON servers` and
  `UPDATE (host_key_changed_at, host_key_offered, host_key_offered_at)` for `open_connection()` (`0009_collector.py`,
  `0012_log_streams.py`).
- `open_connection()` is "the only door to a server over SSH": it refuses a server that is not Linux, has no pinned
  host key or is flagged, signs in as `connection_settings["username"]` with the platform's key, and flags a server
  that presents another key, with its audit event (`backend/app/inventory/connection.py`).
- `backend/app/ssh/client.py` is "the only module that opens SSH connections" and the only one that uses asyncssh's
  connection API. `run_script` runs `sh -s` with a script on stdin and discards error output; `_bounded` reads at most
  `max_output` bytes and then closes the channel; its docstring says closing the channel does not stop the command.
  `file_sha256` already bounds a command on the server with `timeout`.
- `DatabaseSecretBackend(session, private_half).get(secret_id)` returns a `SecretValue`; `keys.init_key` and
  `keys.load_key_file` handle the master key file, mode 0600 (`backend/app/vault/backend.py`,
  `backend/app/vault/keys.py`). `VAULT_MASTER_KEY_FILE` defaults to `/var/lib/megooitadmin/vault/master.key` and
  `DATABASE_EXECUTOR_URL` exists (`backend/app/core/config.py`). The entrypoint already sets the executor role's
  password when that variable is set (`backend/docker-entrypoint.sh`, `backend/app/core/db_roles.py`).
- `Redactor(mapping).redact_bytes(data)` takes the whole text at once; a value under 8 bytes raises `ValueTooShort`;
  its docstring says "redact first, then cut" (`backend/app/vault/redactor.py`). A value is 1 byte to 64 KiB
  (`backend/app/vault/crypto.py`).
- `secrets.env_var` may be null and matches `^[A-Za-z_][A-Za-z0-9_]{0,63}$`; a name matches
  `^[A-Za-z0-9_.-]{1,64}$` and is unique on `lower(name)`; `secret_grants.tool` matches `^[a-z][a-z0-9_]{0,63}$`
  (`backend/app/vault/models.py`).
- `record()` writes an event in the caller's transaction and `record_alone()` in its own; an event's values must be
  JSON without floats (`backend/app/audit/writer.py`, `backend/app/audit/events.py`).
- `megoo-setup.sh` creates the account with `/bin/bash` as its login shell and gives it one sudo rule, for
  `megoo-ctl` (`backend/app/ssh/megoo-setup.sh`, lines 211 and 230).
- The fake server is Debian with OpenSSH, bash, `procps` and coreutils, and the tests run commands in it as root
  through `FakeServer.exec` (`tools/fake-server/Dockerfile`, `backend/tests/fake_server.py`).
- The backend's image makes `/var/lib/megooitadmin/ssh` with mode 0700 for its user, so a new named volume mounted
  there takes that owner (`backend/Dockerfile`).
- `make up` writes a missing password line into `.env` and never changes one (`Makefile`). The release builds exactly
  the `backend` and `frontend` images, and a test keeps that list equal to `docker-compose.yml`
  (`.github/workflows/release.yml`, `backend/tests/test_workflows.py`). The stack test pins the stack's eight
  services and each one's networks (`backend/tests/test_stack.py`).
- `make test-security` runs everything in `backend/tests/security`; `AGENTS.md` says the secret-leak suite joins it
  in Phase 3. MITA-41's design left that suite, and the cut of an output, to this task.
- `fastapi` and `uvicorn` are already dependencies of the backend; `asyncssh` is pinned at 2.24.1
  (`backend/pyproject.toml`, `backend/uv.lock`).

From the PRD (rev 6): §3.6 puts the executor on `exec` and `servers` with an internal port and its own database role,
and the gateway on `core`, `sandbox` and `exec`. §8.5: every execution has a timeout and an output size cap. §10.3:
exports and the command go to a remote shell over stdin. §10.6: only the executor can decrypt. §13: the `executions`
table and its approval constraint belong to the data model that Phase 4 builds.

From asyncssh's documentation (Context7): a session can send environment variables with `env`, but "SSH servers may
restrict accepted environment variables". OpenSSH accepts none by default, which is one more reason the values go
over stdin.

Not verified here: nothing was run, because the session is read-only. The plan's first steps prove on the fake
server that bash and dash both accept the script's shape.

## Architecture

One new package, `backend/app/executor/`, one new Compose service, and two additions to `backend/app/ssh/client.py`.

| Unit | Purpose |
|---|---|
| `executor/__main__.py` | `python -m app.executor`: makes or confirms the master key, loads its private half, finds the address on `exec`, serves the app there. Any key error stops the start with status 1. |
| `executor/main.py` | `create_app()`: a FastAPI app with the two routes, no documentation routes. Not part of `app.main`. |
| `executor/auth.py` | The token check of the door. |
| `executor/schemas.py` | The request and the answer. |
| `executor/service.py` | `execute(request)`: the eleven steps below, in order. The only unit that holds values. |
| `executor/script.py` | Pure: builds the script from the environment names, the values and the command. No I/O. |
| `executor/output.py` | Pure: redact, then cut. No I/O. |
| `executor/audit.py` | The action names and the events. |
| `executor/health.py` | `python -m app.executor.health`: the Compose healthcheck. |
| `ssh/client.py` (changed) | `shell_of(conn)`: which shell the server has, and whether it has `timeout`. `run_stdin_script(conn, shell, script, timeout, keep)`: runs the shell under `timeout` with the script on stdin, keeps the first `keep` bytes of the merged output, counts the rest. asyncssh stays inside this module. |

**One execution, step by step** (the mockup's second panel):

1. **Request.** The caller sends the server, the command, the secret names, the tool and the timeout.
2. **Token.** Wrong or missing: 401. No token configured: 503.
3. **Checks, before anything is opened.** Each secret exists, has an environment variable name, no two share one, and
   each is allowed on this server. The server is Linux, its host key is pinned and it is not flagged. A failed check
   writes `execution.refused` and nothing runs.
4. **Record first.** `execution.started` and one `secret_usage` row per secret are committed in one transaction. If
   that fails, nothing runs.
5. **Open the values.** Each value is decrypted in memory, and one redactor is built for this execution. A value
   under 8 bytes, or one that holds a NUL byte, ends the execution here.
6. **Connect and look for the shell.** A new SSH connection as the server's account. bash where the server has it,
   else sh. No `timeout` command: the execution ends here.
7. **Send over stdin.** The process list on the server shows only
   `timeout -k 5 60 bash --noprofile --norc -s` (or `… sh -s`). The script goes to its stdin:

   ```sh
   export DB_BACKUP_PASSWORD='…the value…'
   eval 'mysqldump -u backup -p"$DB_BACKUP_PASSWORD" shop > /backup/shop.sql' </dev/null 2>&1
   ```

   A value and the command are each one single-quoted word, with every `'` written as `'\''`. The shell reads the
   whole script before the command starts. It is not interactive, so it writes no history.
8. **Limits.** `timeout` on the server ends the command after the timeout and kills it 5 seconds later. The
   executor's own clock, a few seconds longer, is the backstop. The executor reads the output to its end, keeps the
   first part and counts the rest.
9. **Redact, then cut.** See below.
10. **Record the end.** `execution.finished`.
11. **Answer.** The caller gets the redacted output and how the command ended. The values and the redactor are
    dropped.

**Redact, then cut.** The executor keeps the first `cap + margin` bytes. The margin is 18 times the longest injected
value plus 16 bytes: no form of a value is longer (each byte of its longest spelling, written as `%XX`). It is 0
without secrets. Then:

1. the whole kept text is redacted, as bytes;
2. when the command printed more than was kept, the last `margin` bytes of the redacted text are dropped: a value cut
   in two can only stand there;
3. the text is cut to the cap;
4. the SHA-256 is taken, and the bytes are decoded as UTF-8 with replacement characters for the answer.

**The service.** `executor` in `docker-compose.yml`: the backend's image, `entrypoint: ["python", "-m",
"app.executor"]`, networks `exec` and `servers`, `DATABASE_URL` as `megooitadmin_executor`, the `vault_key` volume at
`/var/lib/megooitadmin/vault`, the `ssh_key` volume read-only, `depends_on` a healthy backend (which migrated and set
the role's password), and the healthcheck `python -m app.executor.health`. No published port. The backend service
gets `DATABASE_EXECUTOR_URL`, so its entrypoint sets the role's password; it never gets `EXECUTOR_TOKEN` or the
`vault_key` volume.

**The address on `exec`.** The executor binds to the address its container uses to reach `db`. `db` is on no other
network of the executor, so that address is the one on `exec`. Nothing listens on its `servers` address.

**Existing files touched:** `backend/app/ssh/client.py`, `backend/app/core/config.py`, `backend/Dockerfile` (the
vault directory, mode 0700), `docker-compose.yml`, `docker-compose.build.yml`, `Makefile` (the `.env` rule),
`.env.example`, `tools/stacks/dev.env` and `e2e.env`, `megoocolab.toml` (the `stack` and `image` sets),
`tools/test-services/docker-compose.image.yml`, `README.md` (the new service, the `.env` line, backing up
`vault_key`), `docs/server-setup.md` (a section "What the executor runs", like the collector's), `AGENTS.md` (the
secret-leak suite, the executor's column grants), and the tests named under Testing.

## Data and interfaces

**Migration `0021_executor_servers.py`.** No table. `GRANT SELECT ON servers TO megooitadmin_executor` and
`GRANT UPDATE (host_key_changed_at, host_key_offered, host_key_offered_at) ON servers TO megooitadmin_executor`.
`downgrade` revokes both. `EXECUTOR_GRANTS` gains `servers`, and a new `EXECUTOR_COLUMN_GRANTS` holds the three
columns.

**`POST /internal/executions`** with `Authorization: Bearer <EXECUTOR_TOKEN>`.

| Field | Type | Notes |
|---|---|---|
| `server_id` | uuid | |
| `command` | text | 1 to 16384 characters, no NUL |
| `secrets` | list of names | 0 to 16, each `^[A-Za-z0-9_.-]{1,64}$`, matched without regard to case; the stored spelling is used |
| `tool` | text, optional | `^[a-z][a-z0-9_]{0,63}$`; written to `secret_usage.tool` |
| `timeout_seconds` | int, optional | 1 to `EXECUTOR_MAX_TIMEOUT_SECONDS`; default `EXECUTOR_TIMEOUT_SECONDS` |
| `max_output_bytes` | int, optional | 1 to the cap; default the cap |

The answer, 200, for a command that ran, whatever its exit status:

| Field | Type | Notes |
|---|---|---|
| `execution_id` | uuid | Made by the executor; ties the two audit events together |
| `exit_status` | int or null | Null without one (a signal, a broken channel) |
| `output` | text | Redacted, cut to the cap |
| `output_bytes` | int | What the command printed in all |
| `truncated` | bool | The output was cut |
| `timed_out` | bool | `timeout` ended it (status 124, or 137 after the kill), or the executor's own clock ran out |
| `shell` | `bash` or `sh` | |
| `duration_ms` | int | |

Other answers, each `{"detail": "<reason>"}`: 401 `invalid_token`; 503 `no_caller_configured`; 422 for a body that
does not fit; 404 `server_not_found`; 409 when nothing ran (`unknown_secret`, `secret_not_exportable`,
`duplicate_env_var`, `secret_not_allowed`, `not_an_ssh_server`, `host_key_not_pinned`, `host_key_changed`,
`value_too_short`, `value_not_exportable`, `value_unreadable`, `timeout_unavailable`); 502 when the server could not
be reached or the connection broke (`unreachable`, `key_refused`, `ssh_error`, `host_key_changed`).

**`GET /internal/health`**, without a token: 200 while the database answers and the master key is loaded.

**Settings** (`backend/app/core/config.py`), read by the executor only:

| Variable | Default | Notes |
|---|---|---|
| `EXECUTOR_TOKEN` | unset | Unset or empty: the door refuses every request. Set but shorter than 32 characters: the executor does not start. Never in a repr. |
| `EXECUTOR_PORT` | 8100 | |
| `EXECUTOR_TIMEOUT_SECONDS` | 60 | |
| `EXECUTOR_MAX_TIMEOUT_SECONDS` | 3600 | |
| `EXECUTOR_MAX_OUTPUT_KB` | 1024 | The cap |

`.env` gains `POSTGRES_EXECUTOR_PASSWORD`, written by `make up` like the other role passwords. `EXECUTOR_TOKEN` is
not written for the real instance; `tools/stacks/dev.env`, `e2e.env` and the `stack` set carry a throwaway one.

**Audit.** All by `Actor.system("executor")`, with the server as the target and `execution_id` and
`server_group_id` in the context.

| Action | When | Result | Detail |
|---|---|---|---|
| `execution.started` | Step 4, committed before SSH opens | success | `command`, `secrets` (names), `tool`, `timeout_seconds`, `max_output_bytes` |
| `execution.finished` | Step 10 | success for exit 0; failure for another exit or a timeout; error when it could not run or the connection broke | `exit_status`, `timed_out`, `shell`, `duration_ms`, `output_bytes`, `truncated`, `output_sha256`; or `reason` |
| `execution.refused` | Step 3, in a transaction of its own | failure | `reason`, `secrets` (the names asked for), `tool` |
| `executor.access_denied` | A wrong token | failure | The caller's address |

**`secret_usage`**: one row per secret at step 4, with `secret_id`, `server_id`, `server_name` and `tool`.

## Error handling and edge cases

- **No token set:** every request gets 503 and a log line. Health still answers.
- **The master key file is missing, readable by others or not the registered key:** the executor does not start, and
  the message says what to do (MITA-40's messages). Compose restarts it; the backend and the rest keep working.
- **`execution.started` cannot be written** (the audit chain is busy, the database is down): 503, nothing runs.
- **A failure after step 4** (a value too short, a value with a NUL byte, a value that does not decrypt, no
  `timeout`, the server unreachable): `execution.finished` with the result error and the reason. Nothing ran on the
  server. The use stays logged.
- **The connection breaks while the command runs:** `execution.finished` with error `ssh_error`, and 502. The command
  may still be running; `timeout` on the server ends it.
- **The server presents another host key:** `open_connection()` flags the server and writes
  `server.host_key_mismatch`, as for every other feature; the execution ends with `host_key_changed`.
- **A command that reads stdin** (`cat`, `read`, `mysql` without a file) gets end of file at once.
- **A command that calls `exit`** ends the shell with that status, which is the execution's exit status.
- **A command that itself exits with 124** is reported as timed out when the time was also used up; otherwise as a
  plain exit status.
- **A value with quotes, line breaks or bytes that are not UTF-8** is exported unchanged: single quotes keep every
  byte but NUL.
- **The output is not UTF-8:** it is redacted as bytes, then decoded with replacement characters.
- **A value printed across the cap:** the redact-then-cut rule removes it whole, or drops the end that holds its half.
- **The executor's log** holds the execution's ID, the server's name, the secret names and the outcome. Never the
  command's output, never a value.
- **A Windows server:** refused with `not_an_ssh_server`.

## Testing

Tests first, as `AGENTS.md` asks. Against the `test` set: the app is called in-process as the executor's role, and
the commands run on the fake server.

- **`tests/executor/test_executor_script.py`** (pure): the script's exact bytes; a value with `'`, `"`, `$`, a
  backslash, a line break and non-UTF-8 bytes comes out of a real local `sh` and `bash` unchanged; a NUL byte is
  refused; a command with quotes and several lines runs as written.
- **`tests/executor/test_executor_output.py`** (pure): an output under the cap is returned whole; one over the cap is
  cut and marked; a value placed at every offset around the cap never leaves a part behind; no margin without
  secrets.
- **`tests/ssh/test_ssh_client.py`** (additions): `shell_of` on the fake server, and with bash hidden; a script on
  stdin runs; error output arrives in order; the timeout ends a sleeping command on the server; output past `keep` is
  counted and the exit status is still read.
- **`tests/executor/test_executor_service.py`**: each refusal of step 3 with its event and no SSH sign-in; the order
  (no value is opened when the started event fails); `secret_usage` rows; the events' details; a timeout; a cut
  output; sh when bash is hidden, with `shell` in the answer; a host key change flags the server.
- **`tests/executor/test_executor_door.py`**: no token set gives 503; a wrong one 401 and `executor.access_denied`;
  a short token stops the start; health needs no token.
- **`tests/security/test_secret_leak.py`**, the new suite of `make test-security`, which holds the task's "done
  when". A canary is stored through the API's role and allowed on the fake server, then a command that uses
  `$TEST_SECRET` and sleeps runs through the door:
  - while it sleeps, no line of `ps -eo args` and no `/proc/*/cmdline` on the fake server holds the canary;
  - afterwards no file under the account's home or `/root`, history files included, holds it, and sshd's log does
    not;
  - the returned output holds the marker and no form of the canary (raw, base64, URL-encoded, hex, JSON-escaped);
  - no column of any table holds it, `audit_log` and `secret_usage` included, read as the owner;
  - no log record of the executor and no error answer holds it;
  - a canary printed across the cap leaves no part of itself;
  - a command that reads stdin prints nothing of the script.
- **`tests/security/test_db_privileges.py`**: `EXECUTOR_GRANTS` with `servers`, and `EXECUTOR_COLUMN_GRANTS`.
  **`tests/security/test_audit_coverage.py`**: the executor's app has exactly its two routes.
- **`tests/test_migrations.py`, `tests/test_settings.py`, `tests/test_makefile.py`**: `0021` down and up; the five
  settings; `make up` adds `POSTGRES_EXECUTOR_PASSWORD` and never a token.
- **`tests/test_container.py`** (`-m docker`): the image runs the executor, which makes its master key with mode 0600
  and answers health; the executor's role signs in.
- **`tests/test_stack.py`** (`-m stack`): nine services; the executor is on `exec` and `servers` only; only it mounts
  `vault_key`, and it reads `ssh_key` read-only; the build overlay gives it the backend's image; the backend's
  container cannot connect to the executor's port; the backend's environment holds no token.

The full backend suite, the image set, the stack set and `make test-security` run once, on the plan's last step.

## Risks

- **A command can show a value itself.** `mysqldump -p"$DB_BACKUP_PASSWORD"`, the PRD's own example, puts the value
  on that program's command line, where `ps` on the server shows it while it runs. The executor cannot prevent it.
  The leak suite proves "absent from `ps`" for the executor's own processes and for a command that does not pass the
  value as an argument. The approving admin is the control.
- **The environment is readable on the server.** While a command runs, the account itself and root can read the
  value in `/proc/<pid>/environ`. That is what exporting means.
- **A transformed value passes the redactor** (PRD §10.4). A command that turns on `set -x` prints values in the
  shell's own quoting, which is one such form for a value that holds a quote.
- **The door before the approval check.** See the locked decision. A real instance must not get a token before the
  executor reads the approval row; a test that `make up` writes none keeps that true in this task.
- **The binding rests on the Compose file.** If `db` ever joins `servers`, the address the executor finds could be
  the wrong one. The stack test that connects from the backend's container shows it.
- **Two shells.** The same approved command can behave differently on a server without bash. The answer and the
  event say which shell ran; the approval card cannot know it in advance.
- **Work put in the background can outlive the timeout**, when a command detaches it from its process group.
  `timeout` ends the shell and its group only.
- **The executor dies while a command runs.** The audit log then holds `execution.started` without
  `execution.finished`, and nothing tells the caller how the command ended. Phase 4's `executions` table gives that a
  state.
- **A caller that writes a value into the command text** puts it in `execution.started`. Secrets are named, never
  written, and PRD §10.5 has the scan for that; the executor cannot check it before the values are open.
- **Losing the `vault_key` volume loses every stored secret.** The README says to back it up, next to `ssh_key`.
- **The account's own shell files.** sshd starts every command through the account's login shell, which may read
  its start-up files. What the server's account is set up to do is trusted, as for every other feature.
- **Python cannot wipe memory.** The values and the redactor live until the execution ends and the memory is reused.

## Deferred

- **The approval check inside the executor**, and writing `EXECUTOR_TOKEN` for the real instance. Reopens with the
  gateway (Phase 4); the check comes first.
- **The `executions` table**, storing the redacted output, and linking `secret_usage` to an execution. Phase 4.
- **Who asked**: the agent, the person it acts for, the approval. The events are the executor's own until the
  gateway passes them. Phase 4.
- **Tool grants.** Phase 4, as MITA-40 left it.
- **Output shown while a command runs.** Reopens with the redactor's stream form (MITA-41).
- **Keeping the end of a long output** instead of its start. Reopens if agents keep missing the error at the end.
- **A limit on executions at once.** Reopens with the first real caller.
- **Refusing dangerous environment variable names** (`PATH`, `LD_PRELOAD`) when a secret is created. Reopens with the
  secrets API task.
- **The platform's SSH key in the vault.** A later Phase 3 task.
- **Redaction for callers outside the executor** (KB writes, reports, the indexer, log lines). MITA-41's open thread.
- **The executor's own image.** Reopens if the security review (Phase 8) asks for a smaller container.

## Open threads

- **What the server's account may do.** Commands run as the server's account, whose sudo rule allows only
  `megoo-ctl`. An approved `systemctl restart nginx` would fail today. How approved commands get their rights is not
  decided; it belongs to Phase 4.
- **The PRD's wording** no longer matches in three places: §3.6 and §3.8 give the executor its own build in
  `./executor`; §10.3 and §14.3 put the output in the audit log; §10.3 says "a remote shell" without naming one. The
  PRD should be revised.

## Out of scope

The gateway and any agent tool; approvals, risk classes and the allowlist; the `executions` table; the secrets API
and its page; any route of the backend; reading or writing files on a server; Windows servers; master key rotation;
any change to how the collector, the logs worker or the terminals connect.
