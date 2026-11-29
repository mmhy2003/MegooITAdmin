# MITA-32 design: browser SSH terminal (xterm.js ↔ asyncssh PTY)

## Goal

A person with Connect SSH opens a shell on a Linux server from the browser, as one of the accounts the server allows, and the platform signs in with its own key. Each group can require a reason, a second factor and allowed hours, every session closes when idle, and each session is a `remote_sessions` row with audited open and close. Mockup v2 shows the four screens.

## Decisions

Your answers:

1. **The person picks an allowed account when connecting.** Each server holds a list of terminal accounts, set by the Owner or an Admin of its group.
2. **The list starts empty**, on new and on existing servers. Terminals are off, and no Connect button shows, until someone adds an account. `megoo` can be added on purpose; the field then warns that Connect SSH includes `megoo-ctl` through sudo, also for people without Manage processes.
3. **Second factor:** an authenticator code once, then no code for 10 minutes on that group in that browser.
4. **Allowed hours** refuse new sessions only. An open session stays open when the hours end.
5. **Idle timeout** is 15 minutes for a group until the Owner changes it (1 to 240). Idle means the person typed nothing.
6. **The policy binds everyone**, the Owner too.
7. **A session ends with its WebSocket.** A reload or a network drop ends the shell, and Reconnect opens a new session. Terminals stay open while the person moves between pages of the app.
8. Mockup v1 approved: Connect on the server page, terminals as tabs on the Sessions page, the reason field always shown and optional unless required.

Decisions I made (say so if you want one changed):

9. **The backend process bridges the socket itself**, as the PRD says, with one SSH connection per terminal. No worker and no Valkey: keystrokes should not cross a message bus. A backend restart ends every terminal.
10. **One socket per terminal, `WS /api/ws/terminal`.** The browser's first message asks to open, and the socket checks the grant and the policy itself, as the logs socket does. Rejected: a REST route that creates a pending session the socket attaches to. It needs a ticket, an expiry and rows for sessions that never started.
11. **The code is checked by a REST route, not the socket.** `POST /api/server-groups/{id}/second-factor` follows the existing recovery-codes route (row lock, lockout count, `auth.mfa_used` / `auth.mfa_failed`). The socket only asks "was a code given in the last 10 minutes?".
12. **The policy lives in columns of `server_groups`**, edited by the Owner like the rest of a group. It is named "Remote access" so RDP can use it later.
13. **Only TOTP codes count**, not recovery codes: those are for getting back in.
14. **At most 10 open terminals per person.**
15. **A row exists only for a session whose shell opened.** A refused or failed attempt is an audit event without a row.
16. **Bytes go as binary WebSocket frames both ways**, control messages as JSON text.

## Architecture

### Backend

New package `backend/app/remote/`:

| Module | Holds |
|---|---|
| `actions.py` | `remote_session.opened`, `remote_session.closed`, `server_group.session_policy_changed` |
| `models.py` | `RemoteSession`, `SessionVerification` |
| `policy.py` | Pure rules: the policy's shape, `allowed_at(hours, now)` (weekdays, overnight windows, the group's time zone), and the first refusal of an attempt |
| `verification.py` | Checks a TOTP code for a group and keeps it fresh for 10 minutes; `fresh(auth_session, group)` |
| `sessions.py` | Opens and closes a row with its audit event in one transaction; closes stale rows at start-up |
| `router.py` | The three REST routes below |
| `terminal.py` | The socket: handshake, the open message, the bridge |

Changes to existing modules:

- `app/ssh/client.py`: `shell(conn, cols, rows)` starts a login shell on a PTY (`xterm-256color`, bytes) and offers read, write, resize and the exit status. It stays the only module that uses asyncssh. `connect()` takes an optional keepalive (30 s, 3 misses) so a dead server ends the session.
- `app/inventory/connection.py`: `open_connection(..., username=None)`. Without it, the login account as today. Host-key pinning, the block and the flagging are unchanged.
- `app/inventory/server_schemas.py`: `ConnectionSettings.terminal_accounts`, a list of 0 to 8 account names, no duplicates, never `root`. A missing key means empty, so no backfill.
- `app/inventory/models.py` and `schemas.py`: the policy columns, and `session_policy` on `ServerGroupOut`.
- `app/main.py`: the new routers, and the stale-row sweep in the lifespan.
- `pyproject.toml`: `tzdata`, so `zoneinfo` works in the slim image.

How a terminal opens (`terminal.py`):

1. `@signed_in_socket` checks the Origin and the session, as for every socket.
2. The browser sends `open` within 10 seconds: server, account, reason, columns and rows.
3. The socket loads the server and checks, in this order: the person sees the group (`not_found`), holds Connect SSH (`forbidden`), the server is Linux, pinned and not flagged, the account is in the server's list, the person has under 10 terminals, the hours allow it now, a reason is given when required, a fresh code exists when required. A refusal is recorded, sent as `refused` and the socket closes.
4. It sends `accepted`, then connects with `open_connection(server, username=account)` and starts the shell. A failure is recorded as `remote_session.opened` with result failure, sent as `failed`, and the socket closes.
5. It inserts the row and records `remote_session.opened` in one transaction. Only then does it send `opened` and start moving bytes. If the event cannot be recorded, the shell is closed and nothing was typed.
6. Tasks in one TaskGroup: browser to shell, shell to browser, the idle watch, and a recheck every 30 seconds (session still active, server still visible, Connect SSH still held, account still listed). When one ends, the others stop.
7. On any end it closes the shell and the connection, updates the row and records `remote_session.closed` in one transaction, sends `ended` and closes.

The shell-to-browser task awaits each send, so a slow browser holds the SSH window back and nothing is buffered without bound or dropped.

### Frontend

New dependencies: `@xterm/xterm` and `@xterm/addon-fit`, loaded only when a terminal opens.

| File | Does |
|---|---|
| `src/lib/terminal/protocol.ts` | Message types, and the texts of refusals and ends |
| `src/lib/terminal/session.ts` | One terminal: its WebSocket, its xterm instance and its state (connecting, connected, ended, refused) |
| `src/lib/terminal/store.ts` | The open terminals of this browser tab, read with `useSyncExternalStore` |
| `src/lib/terminal/policy.ts` | Types, "Mon–Fri, 08:00–18:00 (zone)", the idle countdown |
| `src/components/terminal/terminal-provider.tsx` | Holds the store in `AppShell`, so terminals outlive page changes. Asks before a reload while one is connected |
| `src/components/terminal/connect-dialog.tsx` | Mockup screen 1 |
| `src/components/terminal/sessions-page.tsx`, `terminal-pane.tsx` | Mockup screen 2: tabs, the info bar, the idle banner, the ended and refused overlays, the empty state |
| `src/components/settings/session-policy-dialog.tsx` | Mockup screen 3 |

Changed: `server-page.tsx` (Connect when `can_connect`, the key is pinned and the list is not empty; the "terminals are off" note for people who manage the server), `server-dialog.tsx` (Terminal accounts, with the `megoo` warning), `groups-page.tsx` (the Remote access column and button), `app-sidebar.tsx` (the count on Sessions), `sessions/page.tsx`, `lib/servers.ts`, `lib/access.ts`, `lib/auth/messages.ts`.

The Connect dialog reads `terminal-access`, posts the code first when one is needed (a wrong code shows in the dialog), then opens the socket and waits for `accepted` or `refused`. On `accepted` it closes and goes to `/sessions`. xterm takes its colours from the theme's tokens and Geist Mono, and follows the light/dark switch. A paste is sent in frames of 16 KiB.

## Data and interfaces

### Migration `0014_remote_sessions`

`server_groups` gains `session_require_reason` and `session_require_second_factor` (boolean, default false), `session_hours` (JSONB or null: `{"days":[1..7],"from":"08:00","to":"18:00","time_zone":"Africa/Cairo"}`) and `session_idle_minutes` (smallint, default 15, check 1 to 240).

`remote_sessions`: `id`, `protocol` (check `'ssh'`), `user_id`, `server_id` (set null when the server is removed), `server_name` and `server_group_id` as they were at open, `account`, `reason`, `source_ip`, `started_at`, `ended_at`, `end_reason`, `exit_status`. Check: `ended_at` and `end_reason` are set together. API role: SELECT, INSERT, UPDATE.

`session_verifications`: `auth_session_id`, `server_group_id` (both cascade), `verified_at`; primary key on the first two. API role: SELECT, INSERT, UPDATE.

Both tables join `API_GRANTS` in `test_db_privileges.py`.

### Routes

| Route | Who | Does | Audit |
|---|---|---|---|
| `GET /api/servers/{id}/terminal-access` | Connect SSH in the server's group | Accounts, what the policy requires, until when a code is fresh, whether the hours allow it now and the time there, idle minutes | none (read) |
| `POST /api/server-groups/{id}/second-factor` | Connect SSH in the group | Checks `{code}`; 401 `wrong_code`, `locked` or `undecryptable` | `auth.mfa_used` or `auth.mfa_failed`, with the group in the context |
| `PUT /api/server-groups/{id}/session-policy` | Owner | Replaces the policy. 422 for no day, equal times or an unknown time zone | `server_group.session_policy_changed` with before and after |
| `WS /api/ws/terminal` | signed in; the grant is checked at `open` | The terminal | below |

### Socket messages

Browser to backend: `{"type":"open","server_id","account","reason","cols","rows"}` once; `{"type":"resize","cols","rows"}`; binary frames of at most 64 KiB (what the person types).

Backend to browser: `refused` (detail), `accepted`, `failed` (detail), `opened` (`session_id`, `idle_seconds`), binary frames (output), `ended` (`reason`, `exit_status`, `duration_seconds`).

- Refused: `not_found`, `forbidden`, `not_an_ssh_server`, `host_key_not_pinned`, `host_key_changed`, `account_not_allowed`, `too_many_sessions`, `outside_allowed_hours`, `reason_required`, `second_factor_required`, `invalid_message`.
- Failed: `unreachable`, `key_refused`, `ssh_error`, `host_key_changed`.
- Ended: `exited`, `disconnected`, `idle`, `signed_out`, `forbidden`, `not_found`, `account_not_allowed`, `connection_lost`, `error`.
- Close codes: 4401 not signed in, 1009 a frame too large, 1011 an audit event could not be recorded, 1000 otherwise.

### Audit events

| Event | When | Holds |
|---|---|---|
| `remote_session.opened` (success) | the shell is up | server as target, group and `remote_session` in the context, the reason, the account, address and port, the source address |
| `remote_session.opened` (failure) | a policy refusal or a failed connection | the same, with `reason` in the detail, no row |
| `remote_session.closed` | every end | the end reason, `duration_seconds`, `exit_status` |
| `access.denied` | hidden group or no Connect SSH | as for the other sockets |
| `server.host_key_mismatch` | the server presents another key | unchanged, from `open_connection` |

## Error handling and edge cases

- **Backend crash or restart.** At start-up, rows still open are closed with `backend_restarted` and a `remote_session.closed` event by the system actor.
- **Sign-out, a revoked session, a lost grant, a removed account or server.** Seen by the recheck within 30 seconds, as for the other sockets.
- **Policy changed, or the server moved, during a session.** The policy applies to new sessions. The idle timeout is fixed when the session opens. The recheck uses the server's current group.
- **Hours.** The backend's clock in the group's time zone decides. `from` later than `to` is an overnight window that belongs to the day it starts.
- **A code is fresh for one browser session and one group.** Signing out removes it.
- **A reason** is trimmed and at most 500 characters.
- **A terminal account without the platform's key** fails with `key_refused`, and the tab says what to do.
- **Windows servers and Auditors** get no Connect button, and the socket refuses them.
- **The credential.** The private key is read by `app/ssh/keys.py` inside the backend and appears in no message.
- **Known limit.** A person with a shell can add a key of their own to that account's `authorized_keys`. Closing port 22 to other addresses, as `docs/server-setup.md` already says, prevents its use. Per-session certificates remove it later.

## Testing

Tests first. Everything connects to the fake server only, which gains an `ops` account with the platform's key and no sudo.

- **`tests/remote/`**: the hours rules (weekdays, overnight, time zones, a clock change); the policy route (Owner only, validation, the change event); `terminal-access`; the second-factor route (fresh for 10 minutes with the test clock, wrong codes count towards the lock, a used code is refused, another browser session is not covered).
- **`tests/ssh/`**: `shell()` on the fake server: an echo comes back, `stty size` follows a resize, the exit status, and no process is left after a close.
- **The socket**: a full session as `ops` (`whoami`), with the row and both events; `exit`; a browser that leaves; every refusal and failure above, each with its event and without a row; the idle end with a short timeout; the recheck ending a session after the grant is removed and after sign-out; the limit of 10; a late or invalid first message; the start-up sweep.
- **Security suites**: `/api/ws/terminal` is pinned in `SOCKETS`; the new routes are covered by the permission and audit suites; a new `remote-access` suite in `make test-security` proves that nobody without Connect SSH gets a shell, that a refusal opens no SSH connection, and that no frame carries the private key.
- **Stack test**: through Caddy, the Owner adds `ops` to the fake server, opens a terminal, reads `whoami`, closes, and finds both events.
- **Frontend (Vitest)**: the session and the store with a fake WebSocket and a stub terminal; the Connect dialog in the five states of the mockup and with a refusal; the Sessions page in its seven states; the policy dialog; the Terminal accounts field with the `megoo` warning; the sidebar count.

Docs: `docs/server-setup.md` gains "Terminal accounts" (how to authorize the platform's key for another account, and the known limit), and `README.md` and `AGENTS.md` name the terminal, the `ops` account and the new suite.

Done when `make test` and `make test-security` pass, and by hand on `make up STACK=dev`: add `ops` to the fake server, open a terminal, and see the session's open and close in the audit log.

## Out of scope

- Recording and replay of sessions, and the recording column of `remote_sessions`.
- SFTP, RDP and VNC.
- An Owner watching or ending someone else's session, and a list of live or past sessions.
- Per-session SSH certificates, and keys from the vault (Phase 3).
- Reattaching to a session after a reload, and a "new terminal" picker on the Sessions page.
- "Send to assistant" from the terminal, and clipboard or file-transfer policy switches.
- A script step that prepares terminal accounts: the docs describe it by hand.
