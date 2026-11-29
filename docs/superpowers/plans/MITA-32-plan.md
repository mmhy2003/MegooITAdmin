# MITA-32 plan: browser SSH terminal

## Goal
A person with Connect SSH opens a login shell on a Linux server from the browser, as one of the server's terminal accounts and with the platform's key. The group's policy applies, and each session is an audited `remote_sessions` row.

## Architecture
A new package `backend/app/remote/` holds the policy rules, the 10-minute code check, the session rows with their events, three REST routes and `WS /api/ws/terminal`. The socket bridges to one asyncssh PTY shell, through `client.shell()` and `open_connection(..., username=)`. In the frontend, a `TerminalStore` held by a `TerminalProvider` in `AppShell` keeps each `TerminalSession` (socket plus xterm), so terminals outlive page changes.

## Conventions
- Branch: `megoo/MITA-32-p2-01-browser-ssh-terminal-xterm-js-asyn`. Do not push.
- Work test-first.
- Commits: `type(area): sentence`, then a body, ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Never commit `.megoocolab/`, and add no new `docs/` files.
- **BT `<paths>`**, from `backend/`: `megoocolab-runner services run test -- uv run pytest <paths>`. The test set includes the fake server.
- **MIGRATE**, from `backend/`: `megoocolab-runner services run migrate -- sh -c 'uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head'`.
- **SECURITY**: `make test-security`.
- **STACK**, from `backend/`: `megoocolab-runner services run stack -- uv run pytest -m stack`.
- **FT `<paths>`**, from `frontend/`: `npx vitest run <paths>`, then `npx tsc --noEmit`, `npx eslint <changed>` and `npm test`.
- Backend code is 120 columns, with docstrings in the style of `app/logs/socket.py` and `app/ssh/client.py`.
- `client.py` stays the only asyncssh importer.
- Test basenames are unique (there is no `__init__.py`): `tests/remote/test_remote_*.py`, `tests/ssh/test_ssh_shell.py`, and helpers in `tests/remote_helpers.py`.
- Time comes from `app.auth.clock.now()`, which the `clock` fixture patches. Intervals and limits are module constants or functions that tests monkeypatch.
- The frontend matches `components/logs/*` and `settings/allowlist-dialog.tsx`: `apiFetch` and `ApiError`, texts in `lib/auth/messages.ts`, and tests with `vi.mock("@/lib/api")` and `userEvent`.

## File map
- **Fake server**: `tools/fake-server/{Dockerfile,authorize-key,sshd_config}` and `backend/tests/fake_server.py` gain an `ops` account.
- **SSH**:
  - `app/ssh/client.py`: `connect(keepalive=)`, `Shell`, `shell()`.
  - `app/inventory/connection.py`: `open_connection(username=, keepalive=)`.
- **Servers**:
  - `app/inventory/server_schemas.py`: `terminal_accounts`.
  - `app/inventory/servers.py`: settings compared in their validated form.
- **Database**:
  - `migrations/versions/0014_remote_sessions.py`
  - `app/inventory/models.py`: the policy columns.
  - `app/remote/models.py`
  - `app/models.py`
  - `pyproject.toml` and `uv.lock`: `tzdata`.
  - `tests/security/test_db_privileges.py`
- **Remote package** (`app/remote/`):
  - `policy.py`: pure rules.
  - `actions.py`
  - `schemas.py`
  - `router.py`: the 3 routes.
  - `verification.py`
  - `sessions.py`
  - `terminal.py`: the socket.
- **Other backend changes**:
  - `app/inventory/{schemas,service}.py`: `session_policy`.
  - `app/auth/service.py`: `context=` on `fail_attempt` and `_record_mfa_failed`.
  - `app/main.py`: the routers and the stale sweep.
- **Backend tests**:
  - `tests/remote/*`
  - `tests/ssh/test_ssh_shell.py`
  - `tests/security/{test_socket_coverage,test_remote_access}.py`
  - `tests/test_stack.py`
- **Frontend**:
  - `package.json`: `@xterm/xterm` and `@xterm/addon-fit`.
  - `src/__tests__/helpers/fake-websocket.ts`: binary frames.
  - `src/lib/terminal/{protocol,policy,session,store,xterm}.ts`
  - `src/components/terminal/{terminal-provider,sessions-page,terminal-pane,connect-dialog}.tsx`
  - `src/components/settings/session-policy-dialog.tsx`
  - Changed: `app-shell.tsx`, `app-sidebar.tsx`, `sessions/page.tsx`, `server-page.tsx`, `server-dialog.tsx`, `groups-page.tsx`, `lib/servers.ts`, `lib/access.ts`, `lib/auth/messages.ts`.
- **Docs**: `docs/server-setup.md`, `README.md`, `AGENTS.md`.

## Contracts

**C1 `app/ssh/client.py`**
```python
KEEPALIVE_COUNT = 3; TERM = "xterm-256color"; MAX_TERM_SIZE = 1000
async def connect(address, port, username, pinned, *, keepalive: float | None = None)
    # asyncssh.connect(..., keepalive_interval=keepalive or 0, keepalive_count_max=KEEPALIVE_COUNT)
class Shell:
    async def read(self) -> bytes        # <= SCRIPT_CHUNK; b"" at the end; SshError on a broken channel
    async def write(self, data: bytes)   # write + await stdin.drain(); SshError
    def resize(self, cols, rows)         # ValueError outside 1..MAX_TERM_SIZE; process.change_terminal_size
    async def exit_status(self) -> int | None   # wait_for(process.wait(), CLOSE_TIMEOUT); negative/None -> None
@asynccontextmanager
async def shell(conn, cols, rows) -> AsyncIterator[Shell]
    # create_process(term_type=TERM, term_size=(cols, rows), encoding=None); finally close + wait_closed (CLOSE_TIMEOUT)
```
**C2** `open_connection(server, *, actor, source, username: str | None = None, keepalive: float | None = None)`, where `username or server.connection_settings["username"]`.

**C3** `ConnectionSettings.terminal_accounts: list[TerminalAccount] = Field(default=[], max_length=8)` with `TerminalAccount = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[a-z_][a-z0-9_.-]{0,31}$")]`. A validator refuses duplicates and `root`. A stored row without the key reads as empty.

**C4 Migration 0014** (down revision 0013, `API = "megooitadmin_api"`)
- `server_groups` gets these columns:
  - `session_require_reason` and `session_require_second_factor`: bool, not null, default false.
  - `session_hours`: JSONB, null.
  - `session_idle_minutes`: smallint, not null, default 15, with the check `server_groups_session_idle_minutes_check` (BETWEEN 1 AND 240).
- `remote_sessions` has these columns:
  - `id`: uuid, primary key.
  - `protocol`: text, not null, default `'ssh'`, check `= 'ssh'`.
  - `user_id`: not null, FK users ON DELETE CASCADE. Users are never deleted; the cascade is for the tests' clean-up.
  - `server_id`: null, FK servers ON DELETE SET NULL.
  - `server_name` (text, not null) and `server_group_id` (uuid, not null, no FK).
  - `account` (text, not null) and `reason` (text, null, check `char_length 1..500`).
  - `source_ip` (text, null).
  - `started_at`: timestamptz, default `now()`.
  - `ended_at`, `end_reason` and `exit_status`, with the check `remote_sessions_ended_check`: `(ended_at IS NULL) = (end_reason IS NULL)`.
  - The partial index `remote_sessions_open_idx` on (`user_id`) `WHERE ended_at IS NULL`.
- `session_verifications` has these columns:
  - `auth_session_id`: FK auth_sessions, CASCADE.
  - `server_group_id`: FK server_groups, CASCADE.
  - `verified_at`: timestamptz, not null.
  - The primary key is (`auth_session_id`, `server_group_id`).
- Grants: SELECT, INSERT and UPDATE on both new tables, to the API role.

**C5 `app/remote/policy.py`** is pure.
```python
class SessionHours(BaseModel):  # extra forbid, populate_by_name
    days: list[Annotated[int, Field(ge=1, le=7)]] = Field(max_length=7)  # ISO, 1 = Monday; validator sorts + dedups
    from_: Annotated[str, StringConstraints(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")] = Field(alias="from")
    to: <same>; time_zone: Annotated[str, StringConstraints(min_length=1, max_length=64)]
class SessionPolicy(BaseModel):  # extra forbid
    require_reason: bool = False; require_second_factor: bool = False
    hours: SessionHours | None = None; idle_minutes: Annotated[int, Field(ge=1, le=240)] = 15
def hours_problem(h) -> "no_days" | "same_times" | "unknown_time_zone" | None   # ZoneInfoNotFoundError/ValueError -> unknown
def allowed_at(h: SessionHours | None, now) -> bool
    # None -> True. local = now.astimezone(ZoneInfo). from<to: isoweekday in days and from <= HH:MM < to.
    # from>to (overnight, belongs to the day it starts): (day in days and t >= from) or (previous day in days and t < to)
def local_time(h, now) -> str                    # "HH:MM"
def policy_of(group) -> SessionPolicy; def apply_policy(group, policy) -> None   # hours stored model_dump(by_alias=True)
def clean_reason(r: str | None) -> str | None    # trimmed, "" -> None
def first_refusal(*, server, account, open_count, max_open, policy, reason, fresh: bool, now) -> str | None
    # order: not_an_ssh_server, host_key_not_pinned, host_key_changed, account_not_allowed, too_many_sessions,
    # outside_allowed_hours, reason_required, second_factor_required
```

**C6 Routes** (`app/remote/router.py`; schemas in `app/remote/schemas.py`)
- `GET /api/servers/{server_id}/terminal-access`
  - Guard: `require_grant(CONNECT_SSH, group=group_of_server)`.
  - It answers `TerminalAccessOut{accounts, require_reason, require_second_factor, second_factor_fresh_until: datetime|None, hours: SessionHours|None, hours_allow_now: bool, local_time: str|None, idle_minutes}`.
  - A Windows server answers 409 `not_an_ssh_server`.
- `POST /api/server-groups/{group_id}/second-factor`
  - Guards: `require_grant(CONNECT_SSH)` and `audited(MFA_USED, MFA_FAILED)`.
  - Body `{code}`. It answers `{fresh_until}`.
  - 401 `wrong_code`, `locked` or `undecryptable` comes back as a returned JSONResponse (reuse `refused` from `app.auth.router`), so the event commits.
- `PUT /api/server-groups/{group_id}/session-policy`
  - Guards: `require_owner` and `audited(SERVER_GROUP_SESSION_POLICY_CHANGED)`.
  - Body `SessionPolicy`. It answers `ServerGroupOut`.
  - Errors: 404, 422 `no_days`, `same_times` or `unknown_time_zone`, and 409 `no_change`.
- `ServerGroupOut.session_policy: SessionPolicy`, which serialises with `"from"`.

**C7 `app/remote/actions.py`**: `REMOTE_SESSION_OPENED="remote_session.opened"`, `REMOTE_SESSION_CLOSED="remote_session.closed"`, `SERVER_GROUP_SESSION_POLICY_CHANGED="server_group.session_policy_changed"`, `SESSION_ACTIONS`, `ALL_ACTIONS`.

**C8 `app/remote/verification.py`**: `FRESH_FOR = timedelta(minutes=10)`.
- `verify_code(db, request, user, auth_session_id, group_id, code) -> datetime | Refusal` mirrors `service.new_recovery_codes`:
  - It takes `lock_user` and returns `locked` when the account is locked.
  - It checks with `check_second_factor(..., "totp", clock.now())`.
  - Undecryptable is not counted. A wrong code goes through `fail_attempt(context=ctx)`.
  - A right code calls `register_success`, upserts the row (pg `insert ... on_conflict_do_update`), and records `auth.mfa_used` with detail `{"method":"totp","purpose":"remote_access"}`.
  - Every event carries the context `{"server_group_id": str(group_id)}`.
- `fresh_until(db, auth_session_id, group_id) -> datetime | None`.

**C9 `app/remote/sessions.py`**: `MAX_OPEN = 10` and `SYSTEM = Actor.system("backend")`.
- `Opened` is a frozen dataclass: `id, server_id, server_name, group_id, started_at`.
- `attempt_event(server, user, *, account, reason, source, refusal) -> Event`:
  - action `remote_session.opened`, result FAILURE, target the server, context `{server_group_id}`
  - `Event.reason` holds the person's reason
  - detail `{reason: refusal, account, address, port, protocol: "ssh"}`
- `open_count(user_id) -> int`.
- `open_session(server, user, *, account, reason, source) -> Opened`:
  - In one transaction: insert the row, record the opened SUCCESS event, commit.
  - The event has context `{server_group_id, remote_session}` and detail `{account, address, port, protocol}`.
- `close_session(opened, *, end_reason, exit_status, actor, source) -> int`:
  - In one transaction: update the row WHERE it is still open, then record `remote_session.closed` with detail `{reason, duration_seconds, exit_status}`.
  - A row that is already closed records no event.
  - It returns the whole seconds.
- `close_stale() -> int` closes every open row with `backend_restarted`, by `SYSTEM`.

**C10 `app/remote/terminal.py`** follows the design's "How a terminal opens" and "Socket messages".
- Constants:
  - `ROUTE = "WS /api/ws/terminal"`
  - `OPEN_TIMEOUT = 10.0`, `RECHECK_EVERY = 30.0`, `KEEPALIVE = 30.0`, `WATCH_EVERY = 1.0`
  - `MAX_FRAME = 65_536`, `MAX_TEXT = 4096`
  - `TOO_LARGE = 1009`, `AUDIT_CLOSE = 1011`
  - `def idle_seconds(minutes) -> float: return minutes * 60.0`
- Message models, both `extra="forbid"`:
  - `OpenIn{type:"open", server_id: UUID, account (max 32), reason (max 2000) | None, cols, rows (1..1000)}`. After `clean_reason`, a reason over 500 characters is `invalid_message`.
  - `ResizeIn{type:"resize", cols, rows}`.
- The order of events is that of the design:
  1. A missing server is refused `not_found`, with no event.
  2. A hidden group is refused `not_found`, after `record_hidden`.
  3. No Connect SSH is refused `forbidden`, after an `access.denied` event recorded with `record_alone`. It has target the server, context the group, and detail `{"required":"connect_ssh","route":ROUTE}`.
  4. A refusal by `first_refusal` gets an `attempt_event` (via `record_alone`) and is sent as `refused`.
  5. The socket sends `accepted`, then calls `open_connection(..., username=account, keepalive=KEEPALIVE)` and `shell()`.
     - A `ConnectionRefused` is sent as `refused` with its detail.
     - An `SshFailure` is sent as `failed` with its reason.
     - Either records an `attempt_event`.
  6. `open_session` runs, and only then `opened`. If it fails, the shell closes and the socket closes with 1011.
  7. The TaskGroup tasks run: `_to_shell`, `_to_browser` (awaits each `send_bytes`), `_idle` and `_recheck`. Each ends the session by raising `_Ended(reason, code)`.
  8. On an end, the shell and the connection close first. Then `exit_status` (for `exited` only), `close_session`, `ended` (if the browser is still there), and the close code.

**Frontend contracts.**

**F1 `lib/terminal/protocol.ts`**:
- `TERMINAL_PATH`
- `PASTE_CHUNK = 16384`
- The detail types `RefusedDetail`, `FailedDetail` and `EndReason`: the lists in the design, plus `backend_restarted`.
- `OpenMessage`
- `ServerMessage`: the union of refused, accepted, failed, opened, binary data and ended.
- `terminalSocketUrl(location)`, which uses wss on https.
- `parseServerMessage(data) -> ServerMessage | null`.
- `chunks(bytes, size=PASTE_CHUNK)`.
- `REFUSED_TEXTS`, `FAILED_TEXTS` and `ENDED_TEXTS`, read through `refusedText`, `failedText` and `endedText`, which guard with `Object.hasOwn` and fall back to a general text.

**F2 `lib/terminal/policy.ts`**:
- The types `SessionHours`, `SessionPolicy` and `TerminalAccess`, mirroring C5 and C6.
- `DEFAULT_POLICY`.
- `daysText`: "Mon–Fri" for runs of three days or more, "Mon, Wed" otherwise, and "Every day".
- `hoursText`: "Mon–Fri, 08:00–18:00 (Africa/Cairo)", or "Any time".
- `idleLeft(lastInputAt, idleSeconds, now)`, which never goes below 0.
- `countdown(s)`, giving "4:05".
- `WARN_BEFORE_IDLE = 60`.

**F3 `lib/terminal/session.ts`**:
- `TerminalLike`: `cols` and `rows`, `open`, `write(Uint8Array|string)`, `focus`, `dispose`, `onData`, `onBinary` and `onResize`.
- `TerminalFactory = () => Promise<{terminal, fit(), dispose()}>`.
- `TerminalInfo{serverId, serverName, account, reason}`.
- `TerminalState = "connecting"|"connected"|"ended"|"refused"|"failed"`.
- `SessionSnapshot{id, info, state, detail, sessionId, idleSeconds, lastInputAt, openedAt, exitStatus, durationSeconds}`.
- `class TerminalSession(id, info, {createTerminal, onChange, location?, now?})` has these members:
  - `start(): Promise<{ok:true}|{ok:false, detail}>`. It sends `open` with 80×24 and resolves on `accepted`, `refused` or `failed`; a close first gives `unreachable`.
  - `attach(el)` moves its own host div into `el`. The first time, it opens the terminal and fits it.
  - `detach()`.
  - `fit()`, which sends `resize` when the size changed.
  - `disconnect()`.
  - `snapshot()`, which keeps its identity until a change.
  - `dispose()`.
- Behaviour:
  - `binaryType` is `"arraybuffer"`.
  - Output queues until the terminal exists.
  - Input is encoded, cut with `chunks()`, sent as binary frames, and sets `lastInputAt`.
  - A close after `opened` without `ended` gives `ended` with `disconnected`. Close code 4401 gives `signed_out`.

**F4 `lib/terminal/store.ts`**: `MAX_TERMINALS = 10`.
- `class TerminalStore({createTerminal?, newId?, location?, now?})` has these members:
  - `subscribe`.
  - `snapshot(): {version, sessions, activeId}`.
  - `open(info)`. A refused or failed start removes the tab again, and an 11th terminal answers `too_many_sessions` without opening a socket.
  - `select`.
  - `close(id)`.
  - `reconnect(id)`, which replaces the tab in place.
  - `session(id)`.
  - `connectedCount()`.
  - `dispose()`.
- `lib/terminal/xterm.ts` exports `createXterm`:
  - It loads `@xterm/xterm` and `@xterm/addon-fit` through a dynamic import.
  - The font is Geist Mono, and the theme comes from the CSS variables `--bg`, `--fg`, `--cyan`, `--pink`, `--green`, `--amber`, `--violet` and `--surface-2`.
  - A `MutationObserver` on `data-theme` re-applies the theme.

**F5 `components/terminal/terminal-provider.tsx`** (`"use client"`):
- `TerminalProvider({children, createTerminal?})` makes one store per mount and disposes it on unmount. Its `beforeunload` handler calls `preventDefault()` while `connectedCount() > 0`.
- `useTerminalStore()` throws outside the provider.
- `useTerminals()` uses `useSyncExternalStore`.
- `useOpenTerminalCount()` gives 0 outside the provider.

## Steps
The 21 steps below match the `steps` array one to one, with the same titles and details.

## Final verification
- `make test`, `make test-security` and MIGRATE pass.
- By hand, on `make up STACK=dev`, as the Owner:
  - Register `fake-server:22` and pin its key.
  - Add `ops` under Terminal accounts.
  - Connect as `ops` and run `whoami`: it prints `ops`.
  - Go to Servers and back: the tab is still there.
  - Type `exit`: the tab shows that the session ended.
  - The audit log shows `remote_session.opened` and `remote_session.closed`.
  - Set a group policy with reason and code: Connect asks for both.
