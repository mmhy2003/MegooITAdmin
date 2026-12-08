# MITA-44 design: every credential vault-held behind one vault door, and a canary suite that proves it

## Goal

Every credential the platform keeps becomes vault-held: the platform's SSH key, desktop passwords, notification
channel secrets, recording keys and authenticator secrets. Only the executor can open one, and the backend, the
collector and the logs worker ask it through one new door. A canary suite in `make test-security` plants one value of
each kind and fails the build if it shows up anywhere it must not be.

No page or layout changes. People read a few new texts while the executor is down (mockup v1, section 5). Mockup v1 is
the architecture picture of this design.

What stays outside the vault by nature, because it starts the vault: the database passwords and the door tokens in
`.env`, and the master key file.

## Terms

| Term | Meaning | Avoid |
|---|---|---|
| **Platform credential** | A credential the platform itself uses to sign in to a managed server: the platform's SSH key, or a desktop account's password. | platform secret (that is a secret without a group, MITA-40) |
| **Kind** | One of the five sorts of value this task moves: SSH key, desktop password, channel secret, recording key, authenticator secret. | type (that is a secret's type) |
| **Vault-held** | Sealed to the master key's public half, so only the executor can open it. | encrypted (alone), in the vault table |
| **Sealed blob** | One vault-held value in one `bytea` column: a marker, the master key's ID, the wrapped data key and the ciphertext. | encrypted blob |
| **Old blob** | A value still encrypted under a key derived from `AUTH_SECRET_KEY`. | legacy value |
| **Opening** | One request to the executor to open one sealed blob, or to answer a question about it, for another service. | release, decrypt request |
| **Caller** | The service that asks for an opening: the backend, the collector or the logs worker (MITA-42's word). | client |
| **Vault door** | The executor's listener for openings, on the `vault` network. | the door (alone: that is MITA-42's execution door) |
| **Execution door** | MITA-42's door for executions, on `exec`. Unchanged. | |
| **Takeover** | The one-time step that makes an existing instance's SSH key file vault-held. | import, migration |
| **Re-seal** | The one-time rewrite of every old blob as a sealed blob, in the same column. | migration (that is an Alembic revision) |
| **Canary** | A fresh random value planted as a credential, which must appear nowhere but its allowed places. | test secret |
| **Place to look** | Somewhere the canary suite searches: tables, audit events, logs, answers, Valkey, files. | sink |

## Decisions

### Locked decisions

**1. Everything under `AUTH_SECRET_KEY` becomes vault-held, not only the platform credentials.**

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| SSH key and desktop passwords only | good | mixed | good | good |
| Also notification channel secrets | mixed | good | mixed | good |
| **Everything under `AUTH_SECRET_KEY`** | poor | poor | poor | mixed |

- **Weakest axes of the chosen option: UX and risk.** Only the executor opens a vault-held value, so while the
  executor is down nobody signs in with an authenticator code, opens a desktop, replays a recording or sends a
  notification. The risk means "could break": one service now stands behind sign-in. It is softened, not removed:
  recovery codes need no vault, open connections keep running, and saving never needs the executor.
- The person chose it against my recommendation: "no credential remains outside the vault" is then true as written,
  and `AUTH_SECRET_KEY` has nothing left to do.
- **SSH key and desktop passwords only** lost because channel secrets (put off to Phase 3 by MITA-29) and the
  recordings' key (put off by MITA-33) would stay under a key the API holds.
- **Also channel secrets** lost for the same reason, one kind less.

**2. Callers reach the executor through a vault door over HTTP, on a new internal network, with a token per caller.**

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **A vault door over HTTP** | good | mixed | mixed | good |
| Requests through the database | mixed | good | mixed | good |
| Each service gets its own key | good | poor | poor | good |

- **Weakest axis of the chosen option: correctness.** It adds a network path from the browser-facing backend into
  the security core, which MITA-40 ("the backend and the executor share nothing but the database") and MITA-42
  avoided on purpose. Its risk is "could break", not "hard to undo": a bug in the vault door is reachable from the
  backend, but the door can be replaced later without touching a stored value.
- **Requests through the database** lost because a sign-in would wait on notify-and-wait machinery that does not
  exist yet, and an error would be harder to read. It was close: it needs no network path and no token.
- **Each service gets its own key** lost because the backend could then open what it uses at any time, unrecorded,
  which is `AUTH_SECRET_KEY` under another name and breaks PRD §10.6.

**3. The takeover deletes the old SSH key file once the vault's copy is proven.**

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **Delete it once the vault's copy is proven** | good | good | mixed | good |
| Keep it until the operator deletes it | mixed | mixed | good | good |
| Keep the file as a fallback | good | poor | mixed | good |

- **Weakest axis of the chosen option: risk**, and it means "hard to undo". After the delete, losing the `vault_key`
  volume or the database loses the SSH key too, and every server then needs a new key. The proof (seal, open the
  stored copy again, compare it with the file, then delete) makes a failed takeover harmless.
- **Keep it until the operator deletes it** lost because a credential stays outside the vault until someone
  remembers to act.
- **Keep the file as a fallback** lost because the task's "done when" is then never met.

### Routine choices

The person's answers:

- One task and one design for all seven parts (the door, the five kinds, the suite). No follow-up tasks.
- Mockup v1 was accepted without change, with the seven points it showed as assumed (the next seven lines).
- All three callers may ask for the SSH key. Only the backend may ask for a desktop password, a channel secret, the
  email password, a recording key or a code check.
- Authenticator codes are checked inside the executor. The backend gets back only whether the code is right; an
  authenticator secret never leaves the executor.
- The SSH key is handed to the three callers, which keep it in memory until they restart and never write it to disk.
- Each opening that returns a value is recorded first, as one row in `vault_openings`. A refused caller is an audit
  event, `vault.access_denied`.
- The backend re-seals the old blobs at its first start after the upgrade. After that nothing reads
  `AUTH_SECRET_KEY`. `make up` stops writing it; an existing `.env` keeps its line.
- The canary suite plants one canary of each kind and looks in every table, audit events, logs, API answers, refused
  door answers, Valkey and the old key folder, with more checks on the running stack.
- The new texts of mockup v1, section 5.

My choices:

- "The remote-access bridge" is the backend plus the logs worker: PRD §3.1 counts live logs and the process manager
  as remote access.
- The four kinds that already have a column stay in it, as sealed blobs. Authenticator secrets and recording keys are
  one per person and one per session, so `secrets` and `secret_values` are the wrong home. Only the SSH key gets a
  table, `platform_ssh_keys`.
- The SSH key is not a row of `secrets`: it would show on the Secrets page, where an Owner could delete it.
- The executor reads the sealed blob itself, by ID, with column grants. A caller never sends a blob, so the door
  opens only what is stored now and cannot be used to open a blob from an old backup.
- A sealed blob names its purpose and its row in both layers, so a blob moved to another row or another kind does not
  open, and the vault door cannot open a `secret_values` row.
- An active and a pending authenticator secret share one purpose, bound to the person: confirming an enrolment moves
  the blob without an opening, as today.
- There is no recordings' master key any more: each recording's key is sealed straight to the vault's master key.
- The executor serves the vault door from its own process, as a second app on a second address. Execution routes are
  not on the vault door, and openings are not on the execution door.
- The executor finds its `vault` address by resolving its own alias on that network, `vault-door`.
- A code check writes no `vault_openings` row: no value leaves, and the backend already records every code check.
- The collector and the logs worker wait for a healthy executor. The backend cannot: the executor waits for the
  backend's migrations.
- An old blob that `AUTH_SECRET_KEY` cannot open is left as it is, never emptied. It was unreadable before, and
  emptying it would make a wrong key in `.env` permanent.
- Names: the `vault` network, port 8101, `/internal/openings/…`, `VAULT_TOKEN_BACKEND`, `VAULT_TOKEN_COLLECTOR`,
  `VAULT_TOKEN_LOGS`, `VAULT_TOKEN`, `VAULT_DOOR_URL`.

## Verified facts

From the repository:

- The SSH key is one Ed25519 key in `/var/lib/megooitadmin/ssh/id_ed25519`, made by the backend's entrypoint
  (`backend/app/ssh/keys.py`, `backend/docker-entrypoint.sh`). The backend mounts the `ssh_key` volume; the
  collector, the logs worker and the executor mount it read-only (`docker-compose.yml`). A stack test pins exactly
  that (`backend/tests/test_stack.py`).
- `client.connect()` reads the key file on every connection, and is the only place that signs in
  (`backend/app/ssh/client.py`). `open_connection()` is the only door to a server over SSH
  (`backend/app/inventory/connection.py`). Its callers are the backend (`remote/terminal.py`, `processes/actions.py`,
  `processes/workload_actions.py`, the connection test), the collector (`collector/stream.py`), the logs worker
  (`logs/worker/links.py`, which also runs the process hub, `logs/worker/__main__.py`) and the executor
  (`executor/service.py`).
- The public key is read by `GET /ssh/public-key` (`backend/app/inventory/server_router.py`), by
  `python -m app.ssh.cli public-key`, by `make ssh-public-key`, and by `make up STACK=…` to authorize the fake server
  (`Makefile`). The frontend shows it on the Platform access card (`frontend/src/components/servers/platform-access-card.tsx`).
- Four kinds are AES-256-GCM under keys derived from `AUTH_SECRET_KEY`, or under it directly:
  - desktop passwords, `server_desktop_accounts.password`: sealed in `desktop/accounts.py`, opened in
    `desktop/socket.py` for `guacd` (`backend/app/desktop/crypto.py`);
  - channel secrets, `notification_channels.secret` and `notification_email.password`: opened in
    `notify/sender.py` for each message and in `notify/service.py` for tests and when a channel is edited
    (`backend/app/notify/crypto.py`);
  - recording keys, `remote_sessions.recording_key`: wrapped in `remote/sessions.py` when a session opens, unwrapped
    in `remote/router.py` for a replay (`backend/app/remote/recording_crypto.py`);
  - authenticator secrets, `users.totp_secret` and `users.totp_pending_secret`: opened in `auth/service.py` for each
    code and at the confirmation of an enrolment (`backend/app/auth/crypto.py`).
- Nothing else uses `AUTH_SECRET_KEY`. The backend refuses to start without it (`backend/app/main.py`,
  `backend/docker-entrypoint.sh`), Compose requires it, and `make up` writes it (`docker-compose.yml`, `Makefile`).
- A recovery code is checked by its hash and needs no key (`check_second_factor` in `backend/app/auth/service.py`).
  `make reset-mfa` only clears columns.
- Only the executor holds the master key's private half, in a file in the `vault_key` volume. Anyone seals with the
  public half in `vault_keys` (`backend/app/vault/keys.py`, `backend/app/vault/backend.py`,
  `backend/app/vault/crypto.py`). Values are 1 byte to 64 KiB.
- The execution door listens only on the executor's `exec` address, found from the route to `db`
  (`exec_address` in `backend/app/executor/main.py`). The backend is not on `exec`, and
  `test_the_backend_cannot_connect_to_the_executors_port` proves it. The executor shares `servers` with the backend,
  the collector and the logs worker (`docker-compose.yml`).
- The executor's token check compares in constant time, refuses a token under 32 characters at start and records
  `executor.access_denied` (`backend/app/executor/auth.py`).
- `make up` never writes `EXECUTOR_TOKEN`, and never changes or removes a line of `.env` (`Makefile`,
  `backend/tests/test_makefile.py`).
- The notification sender retries a failed delivery on a fixed schedule, then gives up (`RETRY_DELAYS`,
  `MAX_ATTEMPTS` in `backend/app/notify/sender.py`).
- `make test-security` runs every file in `backend/tests/security`, and CI's `security` job runs it (`Makefile`,
  `.github/workflows/ci.yml`). So the suite needs a new file, not new wiring.
- Three canary suites exist: `test_secret_leak.py` (the executor; it has `forms()` and `assert_no_form()`),
  `test_secret_api.py` and `test_vault_storage.py`. The remote-access suite already checks a canary desktop password.
- The test set makes the key file through `keys.ensure_key()` and authorizes it on the fake server
  (`backend/tests/fake_server.py`, `backend/tests/conftest.py`).
- The newest migration is `0022_manage_secrets.py`. `httpx` and `pyotp` are dependencies of the backend
  (`backend/pyproject.toml`).
- Texts that name the old key or the old failure: `frontend/src/components/audit/recording-player.tsx`,
  `frontend/src/lib/auth/messages.ts`, `frontend/src/lib/desktop/protocol.ts`,
  `frontend/src/lib/terminal/protocol.ts`.

From the PRD (rev 6): §3.1 names three components that connect to servers (collector, remote access, executor).
§6.2: the connection service takes the SSH key or RDP password from the vault. §10.5: SSH keys are held only by the
executor and the collector. §10.6: the executor is the only process with decrypt rights. §16.1: the secret-leak test
runs on every build, with `make test-security` and in CI.

From asyncssh's documentation (Context7, 2.24): `client_keys` takes an already loaded `SSHKey`, or a byte string to
import, so a key that exists only in memory works.

Not verified here, because the session is read-only and nothing was run:

- that a container resolves its own network alias to its address on that network. The plan's first step proves it on
  the stack; if it fails, the fallback is a setting that names the address;
- that two uvicorn servers run in one process without trouble;
- a sealed blob's size. From the sizes in `crypto.py` it is about 1.8 KB, whatever the value's size.

## Architecture

**The vault door.** The executor's process serves a second FastAPI app, on its address on the new internal network
`vault`, port 8101. The backend, the collector and the logs worker join `vault`; nothing else does. Each caller sends
its own token. The token tells the executor who is asking, and a fixed list says what each caller may ask:

| Opening | backend | collector | logs | What comes back |
|---|---|---|---|---|
| `ssh-key` | yes | yes | yes | The platform's private key |
| `desktop-password` | yes | no | no | One account's password |
| `channel-secret` | yes | no | no | One channel's secret parts |
| `email-password` | yes | no | no | The SMTP password |
| `recording-key` | yes | no | no | One recording's key |
| `totp-check` | yes | no | no | The step the code matched, or none |

**One opening, step by step:**

1. The token: wrong or missing is 401 and `vault.access_denied`.
2. The list: an opening this caller may not ask for is 403 and `vault.access_denied`.
3. The executor reads the sealed blob by ID, as its own database role.
4. It writes one `vault_openings` row and commits. If that fails, nothing is opened.
5. It opens the blob in memory and answers. A code check skips step 4 and answers with the matched step only.

**New units:**

| Unit | Purpose |
|---|---|
| `vault/crypto.py` (added to) | `seal_blob(public_half, vault_key_id, purpose, bound_to, value)` and `open_blob(master_key, purpose, bound_to, blob)`: pure, no I/O. `is_sealed_blob(blob)` reads the marker. |
| `vault/sealing.py` | For callers: seals a value with the active public half through the caller's session. No master key registered raises `NoMasterKey`. |
| `vault/door.py` | The callers' client of the vault door: one method per opening, a 5-second limit, answers wrapped in `SecretValue`. |
| `vault/platform_key.py` | The executor's side of the SSH key: make it, take it over, open it. |
| `vault/reseal.py` | The backend's re-seal: finds old blobs, opens each with `vault/legacy.py`, seals it, updates the row. |
| `vault/legacy.py` | The four old "open" functions, moved here from their modules. Only `reseal.py` imports it. |
| `executor/vault_door.py` | `create_vault_app()`: the six routes and health. |
| `executor/openings.py` | The list above, and the five steps. The only unit outside `executor/service.py` that holds an opened value. |

**The five kinds:**

- **SSH key.** `platform_ssh_keys` holds the sealed key and its public line. The executor makes it at its first
  start, or takes over the old file. `ssh/keys.py` becomes a holder: `client_key()` asks the vault door once and
  keeps the key in memory; the executor's own process reads the table instead. The public line is read from the
  table by `GET /ssh/public-key` and `python -m app.ssh.cli public-key`. `ensure-key` goes.
- **Desktop passwords.** `desktop/accounts.py` seals with `vault/sealing.py`. `desktop/socket.py` asks for
  `desktop-password` just before the `guacd` handshake.
- **Channel secrets.** `notify/service.py` seals. `notify/sender.py` asks for `channel-secret` or `email-password`
  for each message; `service.py` asks for a test, and for an edit that keeps a secret part.
- **Recording keys.** `remote/sessions.py` makes the key, keeps it in memory for the recorder and seals it.
  `remote/router.py` asks for `recording-key` for a replay. `recording_crypto.py` keeps only the pieces' part.
- **Authenticator secrets.** `auth/service.py` seals at enrolment. `check_second_factor` and `confirm_enrolment` ask
  for `totp-check`; the backend still compares the step with `totp_last_step` and counts failed attempts.

**The takeover**, at the executor's start, after the master key:

1. A row in `platform_ssh_keys` and no file: nothing to do.
2. No row and no file (a fresh install): make an Ed25519 key, seal it, store it; `platform.ssh_key.created`.
3. No row and a file: check the file as today (a file, mode 0600), seal it, store it, read the row again, open it,
   compare the private key with the file's, then delete the file; `platform.ssh_key.taken_over` with the fingerprint.
   If the proof fails, the row is removed, the file stays and the executor exits with status 1.
4. A row and a file with the same key (a takeover interrupted before the delete): delete the file.
5. A row and a file with another key: keep both, and log a warning at every start.

**The re-seal**, a task of the backend's lifespan, like the sender and the sweeper:

1. It waits until `vault_keys` has an active key, looking every 5 seconds.
2. For each of the six columns it takes the rows whose blob has no marker, in batches, each row locked.
3. It opens the old blob with `AUTH_SECRET_KEY`, seals the value and updates the row.
4. An old blob that does not open is counted and left.
5. When a pass is done it writes `vault.resealed` once, if it changed or left anything, and stops.

Without `AUTH_SECRET_KEY` and with old blobs, it changes nothing and logs how many values wait for the key.

**Compose** (`docker-compose.yml`):

- a new network `vault`, internal;
- `executor`: also on `vault` with the alias `vault-door`; the three tokens; `ssh_key` mounted writable, only for the
  takeover;
- `backend`, `collector`, `logs`: also on `vault`; `VAULT_TOKEN`; no `ssh_key` volume;
- `collector`, `logs`: wait for a healthy executor;
- `backend`: `AUTH_SECRET_KEY` becomes optional;
- the executor's healthcheck also asks the vault door's health.

**Existing files touched:** `backend/app/ssh/keys.py`, `ssh/client.py`, `ssh/cli.py`, `inventory/server_router.py`,
`collector/stream.py`, `desktop/accounts.py`, `desktop/socket.py`, `desktop/crypto.py` (removed), `notify/service.py`,
`notify/sender.py`, `notify/crypto.py` (removed), `remote/sessions.py`, `remote/router.py`,
`remote/recording_crypto.py`, `auth/service.py`, `auth/crypto.py` (removed), `core/config.py`, `main.py`,
`executor/__main__.py`, `executor/health.py`, `backend/docker-entrypoint.sh`, `docker-compose.yml`, `Makefile`,
`.env.example`, `megoocolab.toml`, `tools/stacks/dev.env` and `e2e.env`,
`tools/test-services/docker-compose.image.yml`, the frontend's message files named under Verified facts, and
`README.md`, `docs/server-setup.md` and `AGENTS.md`.

## Data and interfaces

**The sealed blob.** An 8-byte marker, the master key's ID (16 bytes), the wrapped key's length (2 bytes), the
wrapped key, then the ciphertext (12-byte nonce, AES-256-GCM). The purpose and the row are bound into both layers:
the HPKE info is `megooitadmin vault <purpose>:<row>` and the AES associated data is `<purpose>:<row>`. The suite is
MITA-40's. `secret_values` keeps its own form.

| Purpose | Bound to | Column |
|---|---|---|
| `ssh-key` | the row's ID | `platform_ssh_keys.sealed` |
| `desktop-password` | the account's ID | `server_desktop_accounts.password` |
| `channel-secret` | the channel's ID | `notification_channels.secret` |
| `email-password` | `notification_email` | `notification_email.password` |
| `recording-key` | the session's ID | `remote_sessions.recording_key` |
| `totp-secret` | the person's ID | `users.totp_secret`, `users.totp_pending_secret` |

**Migration `0023`.** Every constraint is named.

`platform_ssh_keys` — the platform's SSH key. A unique index allows one row.

| Column | Type | Notes |
|---|---|---|
| `id` | uuid | PK |
| `public_key` | text | The `authorized_keys` line |
| `sealed` | bytea | The private key, as a sealed blob |
| `origin` | text | Check: `created`, `taken_over` |
| `created_at` | timestamptz | `now()` |

`vault_openings` — every opening that returned a value.

| Column | Type | Notes |
|---|---|---|
| `id` | uuid | PK |
| `kind` | text | Check: `ssh-key`, `desktop-password`, `channel-secret`, `email-password`, `recording-key` |
| `target_id` | uuid, null | The account, channel or session; null for the SSH key and the email password |
| `caller` | text | Check: `backend`, `collector`, `logs` |
| `opened_at` | timestamptz | `now()`; indexed |

Grants:

| Table | `megooitadmin_api` | `megooitadmin_executor` | collector, logs |
|---|---|---|---|
| `platform_ssh_keys` | SELECT on `id`, `public_key`, `origin`, `created_at` | SELECT, INSERT, DELETE | none |
| `vault_openings` | SELECT | INSERT | none |
| `server_desktop_accounts` | (unchanged) | SELECT on `id`, `password` | (unchanged) |
| `notification_channels` | (unchanged) | SELECT on `id`, `secret` | (unchanged) |
| `notification_email` | (unchanged) | SELECT on `id`, `password` | (unchanged) |
| `remote_sessions` | (unchanged) | SELECT on `id`, `recording_key` | (unchanged) |
| `users` | (unchanged) | SELECT on `id`, `totp_secret`, `totp_pending_secret` | (unchanged) |

The executor's DELETE on `platform_ssh_keys` is for a takeover whose proof failed. No column's type changes, so the
re-seal needs no schema change. `downgrade` drops the two tables and revokes the grants.

**The vault door.** `Authorization: Bearer <token>`. Every answer carries `Cache-Control: no-store`.

| Route | Body | Answer (200) |
|---|---|---|
| `POST /internal/openings/ssh-key` | none | `private_key` (OpenSSH text), `public_key` |
| `POST /internal/openings/desktop-password` | `account_id` | `password` |
| `POST /internal/openings/channel-secret` | `channel_id` | `secret` (the parts, as stored) |
| `POST /internal/openings/email-password` | none | `password` |
| `POST /internal/openings/recording-key` | `session_id` | `key` (base64) |
| `POST /internal/openings/totp-check` | `user_id`, `code`, `pending`, `last_step` | `step` (a number, or null) |
| `GET /internal/health` | | 200 while the database answers and the master key is loaded; no token |

Other answers, each `{"detail": "<reason>"}`: 401 `invalid_token`; 403 `not_allowed`; 404 `not_found` (no such row,
or no value in it); 409 `not_resealed` (an old blob); 409 `undecryptable`; 422 for a body that does not fit.

**Settings** (`backend/app/core/config.py`):

| Variable | Read by | Notes |
|---|---|---|
| `VAULT_TOKEN_BACKEND`, `VAULT_TOKEN_COLLECTOR`, `VAULT_TOKEN_LOGS` | executor | At least 32 characters each and all different, or the executor does not start. Never in a repr. |
| `VAULT_DOOR_PORT` | executor | 8101 |
| `VAULT_DOOR_HOST` | executor | `vault-door`: the alias it resolves to find its address on `vault` |
| `VAULT_TOKEN` | each caller | Its own token. Never in a repr. |
| `VAULT_DOOR_URL` | each caller | `http://vault-door:8101` |
| `VAULT_RESEAL` | backend | `true`; the tests turn the task off and call it themselves |
| `AUTH_SECRET_KEY` | backend | Optional now. Read only by the re-seal. |
| `SSH_KEY_FILE` | executor | Read only by the takeover. |

`.env`: `make up` writes the three tokens (32 random bytes each, as hex) into a new file and appends a missing one to
an older file, like the role passwords. It no longer writes `AUTH_SECRET_KEY`. The dev, e2e, stack and image sets
carry throwaway tokens and no `AUTH_SECRET_KEY`.

**Audit.**

| Action | Actor | When | Detail |
|---|---|---|---|
| `vault.access_denied` | executor | A wrong token, or an opening the caller may not ask for | The caller's address; the caller and the kind when the token was right |
| `platform.ssh_key.created` | executor | A fresh install's key was made | The fingerprint |
| `platform.ssh_key.taken_over` | executor | The takeover's proof passed and the file is gone | The fingerprint |
| `vault.resealed` | backend | A re-seal pass ended | Per kind: how many were re-sealed, how many were left unreadable |

Never any key material, value or code.

**What the backend answers.**

- `vault_unavailable`: the vault door did not answer in time, refused the token, or answered `not_resealed` while the
  re-seal is still running. It is 503 on a route, and a failure reason on a socket, a connection test and a delivery.
  A code check that ends this way is not counted as a failed attempt.
- `vault_not_ready`: a value could not be sealed because no master key is registered yet (a fresh install, before the
  executor's first start). 503, as the secrets API already answers.
- `undecryptable` keeps its meaning. The backend also answers it for `not_resealed` once the re-seal has ended.

**The texts** are those of mockup v1, section 5: one for the sign-in code step, one for terminals, files, logs,
processes and connection tests, one for desktops, two for the recording player, and one for channel tests and the
delivery list.

## Error handling and edge cases

- **The executor is down.** Open terminals, desktops, metric streams and live logs keep running. Recovery codes,
  saving an account, a channel or a new authenticator, and everything that needs no credential keep working. Sign-in
  with a code, opening a desktop, a replay and a new SSH connection from a restarted service answer
  `vault_unavailable`. A notification is tried again on the sender's schedule.
- **The executor is down longer than the sender's schedule:** the delivery fails for good, as any failed delivery
  does today, with the reason `vault_unavailable`.
- **A caller's token is wrong** (an `.env` edited by hand): every opening is 401 with an audit event, and the caller
  logs that the vault door refused its token.
- **Two tokens are the same, or one is too short:** the executor does not start, and says which variable.
- **The backend starts before the executor,** always: it serves at once, and openings answer `vault_unavailable`
  until the executor is healthy.
- **A fresh install, before the executor's first start:** `GET /ssh/public-key` answers 503 `vault_not_ready`, and so
  does anything that seals.
- **A service restarts while the executor is down:** the collector and the logs worker try the opening again on their
  own retry loops; the backend tries on the next request.
- **The takeover's proof fails:** see step 3. Nothing is lost; the executor's log says why.
- **The key file is readable by others, or is not a file:** the takeover refuses it with today's message, and the
  executor does not start.
- **No row and no file on an instance that has servers** (the database was restored from before the takeover): the
  executor makes a new key, as the backend does today for a missing file, and logs that every server needs it.
- **An old blob during the re-seal:** the vault door answers `not_resealed`, and the backend answers
  `vault_unavailable` for those few seconds.
- **`AUTH_SECRET_KEY` is another key than the one the old blobs were made with:** nothing opens, nothing is changed,
  and `vault.resealed` counts every blob as unreadable. Putting the right key back and restarting re-seals them.
- **A row changed while the re-seal holds another:** each row is locked while it is rewritten, and a row saved
  meanwhile is already a sealed blob.
- **A session that is live during the upgrade** ends with the backend's restart, as on every upgrade.
- **A blob copied to another row, or to another column:** it does not open, and the answer is `undecryptable`.
- **An edit of a channel that sends every secret part** needs no opening, so it works while the executor is down.
- **Logs.** The vault door logs the caller, the kind and the outcome. Never a value, a code or a token. A caller logs
  the kind and the outcome.

## Testing

Tests first, as `AGENTS.md` asks. Against the `test` set. The callers' door client is pointed at the vault door app
in-process, as the `executor_door` fixture does for executions, and the test run's platform key is made through the
executor's code and authorized on the fake server.

- **`tests/vault/test_crypto.py`** (additions, pure): a sealed blob comes back the same; another purpose, another
  row or another master key does not open it; a changed byte does not; the marker is read; an old blob is not taken
  for a sealed one; a known-answer blob, as MITA-40's.
- **`tests/vault/test_platform_key.py`:** the five takeover cases; the file is gone only after the proof; a failed
  proof leaves the file and no row; the two events hold a fingerprint and no key material.
- **`tests/vault/test_reseal.py`:** each of the six columns is re-sealed and still opens to the same value; an
  unreadable old blob is counted and left; no key, no change; no master key, it waits; a second pass does nothing;
  the event's counts.
- **`tests/executor/test_vault_door.py`:** each opening for each caller, allowed and refused; a wrong token; the
  `vault_openings` row is committed before the value is opened, and a failed write opens nothing; `totp-check` writes
  no row and returns no secret; `not_found`, `not_resealed`, `undecryptable`; a short or repeated token stops the
  start.
- **`tests/ssh/`, `tests/collector/`, `tests/logs/`:** a caller asks once and keeps the key; an unanswered door is
  `vault_unavailable` and is tried again.
- **`tests/auth/`, `tests/desktop/`, `tests/notify/`, `tests/remote/`:** each feature works through the door; each
  answers `vault_unavailable` when it is down; a code check that ended that way is not a failed attempt; a recovery
  code works with the door down.
- **`tests/security/test_canary.py`**, the canary suite, which holds the task's "done when". It plants a fresh canary
  of each kind: an agent's secret, the SSH private key, a desktop password, a channel secret (a webhook URL, a
  Telegram token, an SMTP password), a recording key and an authenticator secret. It then uses every feature that
  touches one (sign-in, enrolment, a desktop, a channel test and a delivery, a terminal and its replay, a connection
  test, a collector stream, a log source, an execution, every refusal of the vault door) and looks:
  - every column of every table, read as the owner;
  - every audit event;
  - every log record of every logger, at DEBUG;
  - every answer of the API;
  - every answer of the vault door to a caller that is not allowed;
  - every key and message in Valkey;
  - the old key folder, which is empty.

  A canary may be only in: the executor's memory, the vault door's answer to an allowed caller, the handshake to
  `guacd`, the outgoing message to the mail server, the webhook or Telegram, and the enrolment answer that shows a
  new authenticator secret once. Every form counts: plain, base64, hex, URL-encoded and JSON-escaped
  (`forms()` of `test_secret_leak.py`). The places to look are one list in `tests/security/canary.py`, so Phase 4
  adds prompts and transcripts and Phase 6 the search index.
- **In the same suite, "nothing remains outside the vault":** after those features ran, every value in the six
  columns is a sealed blob; in `backend/app`, only `vault/legacy.py` reads `AUTH_SECRET_KEY`'s key, and only
  `vault/reseal.py` imports it.
- **`tests/security/test_vault_storage.py`, `test_db_privileges.py`, `test_audit_coverage.py`:** only the executor's
  role selects `platform_ssh_keys.sealed`; the new tables and column grants are declared; the API cannot add a
  `vault_openings` row; the vault door has exactly its seven routes.
- **`tests/test_stack.py`** (`-m stack`): the `vault` network is internal and holds exactly four services; only the
  executor mounts `ssh_key` and `vault_key`; each caller's environment holds only its own token, and no
  `AUTH_SECRET_KEY`; the vault door answers on `vault` and not on the executor's `servers` or `exec` address; the
  backend still cannot connect to the execution door; the old key folder is empty; after the Owner signs in with a
  code, pins the fake server and opens a terminal, no container's log holds a planted canary.
- **`tests/test_container.py`** (`-m docker`), **`test_makefile.py`, `test_settings.py`, `test_migrations.py`:** the
  image starts without `AUTH_SECRET_KEY` and without a key file; `make up` writes the three tokens and no
  `AUTH_SECRET_KEY`, and appends a missing token to an older `.env`; the new settings; `0023` down and up.
- **Frontend** (vitest): each new text shows for its reason.

The full backend suite, the image set, the stack set and `make test-security` run once, on the plan's last step.

## Risks

- **Sign-in stands behind the executor.** A broken executor (a lost or mismatched master key) leaves only recovery
  codes and `make reset-mfa`. The stack test and the executor's healthcheck show a door that does not answer; the
  README says what to do.
- **The SSH key is in the memory of four processes,** the browser-facing backend among them. That is as today in
  effect (they all read the file), but it is not "only in the executor".
- **The vault door is plain HTTP on an internal network.** On one host that is the same trust as the database
  connections. A stack spread over several hosts would need TLS first.
- **Three more tokens live in `.env`** and in the containers' environments, like the database passwords. Someone who
  reads the backend's environment can ask for every opening the backend may ask for.
- **A code check is an oracle for the backend.** A compromised backend could try every code. It can already make a
  session for anyone, so this gives it nothing new.
- **Deleting is not wiping.** The old key's bytes may stay on the disk and in old backups of the `ssh_key` volume,
  and old database backups hold old blobs that the old `AUTH_SECRET_KEY` opens. The README says to destroy both.
- **A wrong `AUTH_SECRET_KEY` at the upgrade** leaves every old value unreadable until the right key is back.
  `vault.resealed` and the log show the counts.
- **A database restored from before the takeover** has no key row and no file: a new key is made and every server
  needs it. The README's backup note is the control.
- **The alias-based address is unproven.** If the vault door bound to the wrong address, the backend could not reach
  it, or another network could. The stack test that connects on each address shows it.
- **Nearly every SSH test goes through new fixtures.** A mistake there fails hundreds of tests at once, which is easy
  to see but slow to run (the backend suite takes about an hour).
- **`vault_openings` grows** by one row per notification, desktop, replay and service start. Nothing prunes it yet.
- **Python cannot wipe memory,** in the executor or in a caller.

## Deferred

- **Signing inside the executor, or short-lived SSH certificates** (PRD §4, §6.2), so the key never leaves it.
  Reopens with the security review (Phase 8).
- **Rotating the platform's SSH key,** and how callers drop the key they hold. Reopens with a rotation feature.
- **Removing `vault/legacy.py`, the `AUTH_SECRET_KEY` setting, the takeover and the `ssh_key` volume.** Reopens one
  release after this one ships, when no instance still has an old blob or a key file.
- **Pruning `vault_openings`, and showing it** on the Audit page. Reopens with the Audit page (Phase 4).
- **Taking away the API role's SELECT on the sealed columns.** They open nothing; it would need the columns in tables
  of their own. Reopens with the security review.
- **A limit on code checks at the vault door.** Reopens if the door gets a caller that does not count attempts.
- **Rewrapping sealed blobs after a master key rotation.** Each blob names its master key for that. Phase 8.
- **Prompts, transcripts and the search index as places to look.** Phases 4 and 6.
- **Model provider keys in the vault** (PRD §10.5). Phase 4, with the agent runtime.

## Open threads

- **The PRD's wording** no longer matches in four places: §10 says a value exists outside the database only in the
  executor's memory, and a caller now holds one for a moment (the SSH key for longer); §10.5 names the executor and
  the collector as the holders of SSH keys, and the backend and the logs worker hold it too; §3.6 has no `vault`
  network; §14.2 and §3.7 describe `AUTH_SECRET_KEY`. The PRD should be revised.
- **Phase 3's estimate** (two weeks) did not include moving sign-in, alerts and replay behind the executor.

## Out of scope

Any page, dialog or layout; the Secrets page and the secrets API; the form of `secret_values`; the execution door and
`EXECUTOR_TOKEN`; the gateway, approvals and the approval-bypass suite; rotating any key; the database passwords and
the master key file; Windows servers beyond their desktop passwords.
