# MITA-35 design: RDP and VNC desktops through guacd, with recording

## Goal

A person with Connect desktop opens the desktop of a Windows server (RDP) or of a Linux server (VNC) in the browser, as a tab on the Sessions page. The platform signs in with a password it keeps, the group's Remote access policy applies, and every desktop is recorded, encrypted, and replayed at `/audit/sessions/{id}`. An Owner watches or ends a live desktop. Each group can allow the clipboard and a shared drive. Mockup v1 shows the eight screens.

## Decisions

Your answers:

1. **Everything in one design**: RDP, VNC, the clipboard, drive redirection, recording, replay, and an Owner watching live.
2. **The backend records the stream it carries, into PostgreSQL.** It reuses MITA-33's recorder, keys, per-group retention, sweeper and replay route. `guacd`'s own recorder is not used, so nothing unencrypted touches a disk.
3. **The RDP certificate is pinned, like the SSH host key.** A changed certificate blocks the server until an Owner or the group's Admin reviews it.
4. **Windows servers offer RDP, Linux servers can offer VNC.**
5. **A server holds a list of desktop accounts** (up to 8). The person picks one when connecting. An empty list means desktops are off.
6. **One clipboard switch per group**, off by default.
7. **No Windows VM for now.** The automated tests and the by-hand check use a fake desktop. See "Known gap" under Testing.
8. Mockup v1 approved.

Decisions I made (say so if you want one changed):

9. **Passwords are sealed in the database until the vault exists.** AES-256-GCM under a key derived from `AUTH_SECRET_KEY` with its own HKDF label, as the notification secrets are. They are write-only: no route returns one. Phase 3 moves them into the vault.
10. **Passwords have their own card and routes**, not the server's Edit dialog, so a password never travels in `connection_settings` or in a `server.changed` event.
11. **RDP always uses NLA.** There is no fallback to weaker security: a server without NLA fails to connect.
12. **The certificate is checked twice.** The backend reads it before each connection and compares it with the pin, so it can block the server and record `server.host_key_mismatch`. It also gives `guacd` the pinned fingerprint (`cert-fingerprints`), so `guacd` refuses another certificate at its own handshake.
13. **The certificate lives in the server's host-key columns** and goes through the same fetch, pin, review and keep routes and dialogs. The texts say "certificate" for a Windows server.
14. **VNC is allowed without encryption or server verification**, because the protocol has neither. The server page and the Edit dialog say so.
15. **The same grant, `connect_rdp`, covers RDP and VNC.** Its label becomes "Connect desktop".
16. **Keys are not recorded for desktops.** The screen and the pointer are. A password typed into a Windows dialog would otherwise be stored. This is also `guacd`'s own default.
17. **Clipboard content is kept out of the recording and out of the audit log.** Each use is an event with its direction and size.
18. **The shared drive is a folder per session**, empty at open and deleted at close. Files enter and leave the platform only through the Shared drive panel's upload and download routes, each an audit event with the SHA-256. `guacd`'s own file streams and its "Download" folder are turned off. Rejected: inspecting Guacamole file streams in the tunnel, which needs stream tracking for the same result.
19. **The browser's instructions are filtered by an allow-list.** Only pointer, key, screen-size and flow-control instructions reach `guacd`, plus clipboard ones when the group allows them. Connection parameters never come from the browser, except the screen's width, height and DPI.
20. **A watcher is a second, read-only connection to `guacd`** that joins the session. `guacd` brings it up to date, so the backend keeps no screen state. At most 5 watchers, Owner only, as for terminals.
21. **A session's row is written when `guacd` sends the first frame**, not when the handshake ends. A wrong password or an unreachable server is then a failed attempt without a row, as for terminals.
22. **A desktop has its own recording cap**, `DESKTOP_RECORDING_MAX_MB` (1024). Reaching it ends the session, as `RECORDING_MAX_MB` does for a terminal.
23. **`guacd` gets its own internal network** with the backend, instead of `core`. `guacd` takes passwords without authentication, so only the backend should reach it.
24. **No sound, no printing, no speed buttons in the replay.** The Guacamole player offers play, pause and seek.
25. **A desktop ends with its WebSocket**, as a terminal does. Windows keeps the user signed in after a disconnect, as with any RDP client.

## Architecture

### Compose

- New service `guacd`: the upstream `guacamole/guacd` image pinned to a tested version, no published port, on the new internal network `desktop` (with the backend) and on `servers`. It mounts the new volume `desktop_drive`.
- `backend`: joins `desktop`, mounts `desktop_drive`, and gets `GUACD_HOST`, `GUACD_PORT` and `DESKTOP_RECORDING_MAX_MB`.
- The dev, e2e and stack sets gain the fake desktop (below).

### Backend

New package `backend/app/desktop/`:

| Module | Holds |
|---|---|
| `guac.py` | The Guacamole protocol: encoding and an incremental parser of instructions, the handshake that opens a connection, and the one that joins a live connection read-only. The only module that talks to `guacd`, as `ssh/client.py` is for asyncssh |
| `params.py` | Pure: the `guacd` parameters of an RDP or VNC connection from the server, the account, the policy and the pinned certificate |
| `filter.py` | Pure: which instructions pass in each direction, which are recorded, and the tracking of clipboard streams |
| `certs.py` | Reads an RDP server's certificate (the RDP negotiation, then TLS), and its fingerprint, subject and expiry |
| `accounts.py`, `crypto.py`, `models.py` | Desktop accounts: the table, sealing, and add, change and remove with their events |
| `access.py` | The first refusal of an attempt, beside `remote/policy.first_refusal` |
| `socket.py` | `WS /api/ws/desktop`: admit, connect, bridge, record |
| `watch.py` | `WS /api/ws/desktop/watch` |
| `drive.py`, `drive_router.py` | A session's folder, its path rules, and the list, upload and download routes |
| `router.py` | `desktop-access` and the account routes |

Changes to existing modules:

- `remote/sessions.py`: `open_session` and the events take the protocol (`ssh`, `rdp`, `vnc`). The limit of 10 open sessions counts both kinds.
- `remote/live.py`: a live session knows its protocol and, for a desktop, its `guacd` connection id. The terminal's watch socket and Files routes refuse a desktop.
- `remote/recording.py`: the recorder takes its flush size (1 MiB for desktops). A second reader streams a desktop's recording as a plain Guacamole dump.
- `remote/policy.py`, `inventory/models.py`: `desktop_clipboard` and `desktop_drive`.
- `remote/router.py`: the replay route picks the reader by protocol; the list takes a type filter; the second-factor route accepts Connect SSH or Connect desktop.
- `remote/history.py`, `schemas.py`, `file_events.py`, `actions.py`: the protocol on a session, and drive and clipboard events in a session's action list.
- `inventory/connection.py`, `servers.py`, `server_schemas.py`: the host-key routes work for a Windows server's certificate; `connection_settings.vnc_port`; `ServerOut` gains the desktop's protocol, its account count and `can_connect_desktop`. Changing a server's address, port or OS clears a pinned certificate.
- `core/config.py`, `main.py`: the settings, the routers, and the start-up removal of leftover drive folders.

**How a desktop opens** (`socket.py`), following the terminal:

1. `@signed_in_socket` checks the Origin and the sign-in.
2. The browser sends `open` within 10 seconds: server, account id, reason, width, height, DPI.
3. The socket checks, in this order: the person sees the group, holds Connect desktop, the server offers a desktop, the certificate is pinned and not flagged (RDP), the account belongs to the server, the person has under 10 sessions, then the hours, the reason and the code. A refusal is recorded and sent as `refused`.
4. It sends `accepted`. For RDP it reads the certificate and compares it with the pin; another one flags the server and fails with `host_key_changed`. It creates the session's drive folder when the group allows the drive, then opens the `guacd` connection with the password it unsealed.
5. It waits up to 30 seconds for the first frame, holding what `guacd` sends (at most 4 MiB). An error or a close before it is a failed attempt: recorded, sent as `failed`, no row.
6. On the first frame it inserts the row with `remote_session.opened`, sends `opened`, then records and sends what it held.
7. Tasks in one TaskGroup: browser to `guacd` (filtered), `guacd` to browser (recorded, then sent), idle, the 30-second recheck, the recording flush, the watchers count, drive activity, and an Owner's request to end.
8. On any end it closes `guacd`, deletes the drive folder, writes the last piece, closes the row with `remote_session.closed`, sends `ended`.

**Recording.** What `guacd` sends is recorded before it goes to the browser, except clipboard streams. The person's pointer instructions are recorded in the same stream, so the replay shows the pointer. Pieces are sealed and stored exactly as a terminal's.

**Replay.** The existing route streams the pieces decrypted, as one Guacamole dump ending with a marker instruction. The browser reads it into a Blob and plays it with `Guacamole.SessionRecording`. A stream without the marker is a damaged recording: the player plays what arrived and says so.

**Clipboard.** With the switch off, `guacd` gets `disable-copy` and `disable-paste`, and the filter drops clipboard instructions both ways. With it on, the bridge holds each clipboard stream until it ends (at most 256 KiB), records `remote_session.clipboard`, then forwards it.

**Shared drive (RDP).** With the switch on, `guacd` gets the session's folder as a drive named MegooITAdmin, with `disable-download` and `disable-upload`. The panel's routes read and write that folder on the shared volume, hashing as they stream, behind the same guard as the terminal's Files routes: the session is live, it is the caller's and from the same sign-in, Connect desktop still held, the switch on. A path is normalized and must stay inside the folder; links are refused. `FILE_TRANSFER_MAX_MB` caps a file. A drive action counts as activity for the idle timeout.

**Watching.** The watch socket checks the Owner, joins the `guacd` connection read-only, records `remote_session.watched`, and sends the watcher only drawing instructions. Nothing a watcher sends reaches `guacd` but flow control. A watcher that falls 1 MiB behind is dropped.

### Frontend

New dependency: `guacamole-common-js`, loaded only when a desktop opens or replays.

| File | Does |
|---|---|
| `src/lib/desktop/protocol.ts` | Message types and the texts of refusals, failures and ends |
| `src/lib/desktop/tunnel.ts` | A `Guacamole.Tunnel` over the desktop socket: JSON control messages as text, instructions as binary frames |
| `src/lib/desktop/session.ts` | One desktop: its tunnel, its Guacamole client, keyboard and mouse, scaling, and its state |
| `src/lib/desktop/clipboard.ts`, `drive.ts` | The clipboard box's logic; the drive's fetchers and transfers |
| `src/lib/desktop/replay.ts`, `watch.ts` | The recording as a Blob and its player; one watched desktop |
| `src/lib/terminal/store.ts` | Holds terminals and desktops as the tabs of one list |
| `src/components/desktop/` | `desktop-connect-dialog`, `desktop-pane`, `clipboard-box`, `drive-panel` (mockup screens 3 and 4) |
| `src/components/servers/desktop-accounts-card.tsx`, `desktop-account-dialog.tsx` | Mockup screens 1 and 2 |
| `src/components/audit/desktop-player.tsx`, `desktop-watch-pane.tsx` | Mockup screens 7 and 8 |

Changed: `server-page.tsx` (Connect desktop, the certificate's alerts and field, the card), `server-dialog.tsx` (VNC port with its warning), `host-key-dialog.tsx` and `review-host-key-dialog.tsx` (certificate texts, with the PowerShell line), `sessions-page.tsx` (both kinds of tab, the RDP or VNC badge), `session-policy-dialog.tsx` and `groups-page.tsx` (the two switches), `sessions-list.tsx` (Type column and filter), `session-page.tsx` (player and watch by protocol), `file-actions.tsx` (drive and clipboard rows), `access-form.tsx` and `lib/access.ts` ("Connect desktop"), `lib/servers.ts`, `lib/remote-sessions.ts`, `lib/terminal/policy.ts`, `app-sidebar.tsx` (the count includes desktops).

The RDP screen follows the pane's size. A VNC screen keeps its size and is scaled to fit. The clipboard box always works; where the browser grants clipboard access, copy and paste also work directly.

## Data and interfaces

### Migration `0017_desktops`

- `remote_sessions.protocol` check becomes `'ssh'`, `'rdp'` or `'vnc'`.
- `server_groups` gains `session_desktop_clipboard` and `session_desktop_drive` (boolean, default false).
- `server_desktop_accounts`: `id`, `server_id` (cascade), `username` (null only for a VNC password without a user name), `domain` (null), `password` (bytea, sealed, the row's id as associated data), `created_at`, `updated_at`; unique per server on the lowercased user name and domain. API role: SELECT, INSERT, UPDATE, DELETE. It joins `API_GRANTS`.
- No new column for the certificate: `servers.host_key` holds `x509 <base64 DER>` for a Windows server.
- `connection_settings.vnc_port` is a new optional key (1 to 65535), Linux servers only.

### Routes

| Route | Who | Does | Audit |
|---|---|---|---|
| `GET /api/servers/{id}/desktop-access` | Connect desktop | Protocol, accounts (id and name), the policy's needs, clipboard and drive | none (read) |
| `GET /api/servers/{id}/desktop-accounts` | Owner, group's Admin | The accounts, never a password | none (read) |
| `POST`, `PATCH`, `DELETE /api/servers/{id}/desktop-accounts[/{account_id}]` | Owner, group's Admin | Add, change (name, domain, password), remove | `server.desktop_account_added`, `_changed`, `_removed`; a password change shows only that it changed |
| `POST /api/servers/{id}/host-key/fetch`, `PUT …/host-key`, `POST …/host-key/keep` | as today | Now also a Windows server's certificate | as today, with type `x509` |
| `PUT /api/server-groups/{id}/session-policy` | Owner | Now with `desktop_clipboard`, `desktop_drive` | unchanged |
| `GET /api/remote-sessions?type=` | Owner, Auditor | `terminal` or `desktop`; each session carries `protocol` | none |
| `GET /api/remote-sessions/{id}/recording` | Owner, Auditor | A desktop's Guacamole dump | `remote_session.recording_played` |
| `GET /api/remote-sessions/{id}/drive` | the session's person | A folder's entries | none (read) |
| `PUT`, `GET /api/remote-sessions/{id}/drive/content` | the session's person | Upload, download | `drive.uploaded`, `drive.downloaded` with path, size, SHA-256 |
| `POST /api/remote-sessions/{id}/terminate` | Owner | Unchanged, now also desktops | `remote_session.terminated` |
| `WS /api/ws/desktop` | signed in; grant checked at `open` | The desktop | below |
| `WS /api/ws/desktop/watch` | signed in; Owner checked at `watch` | Read-only view | `remote_session.watched` |

### Socket messages (`/api/ws/desktop`)

- Browser to backend: `{"type":"open","server_id","account_id","reason","width","height","dpi"}` once; then binary frames of Guacamole instructions.
- Backend to browser: `refused`, `accepted`, `failed`, `opened` (`session_id`, `protocol`, `idle_seconds`, `clipboard`, `drive`), binary frames, `watchers`, `active`, `ended` (`reason`, `duration_seconds`, `note`).
- Refused, new: `desktop_off`. The others are the terminal's (`host_key_not_pinned` and `host_key_changed` mean the certificate here).
- Failed: `unreachable`, `sign_in_refused`, `host_key_changed`, `guacd_unavailable`, `desktop_error`.
- Ended, new: `server_closed` (signed out, or ended on the server), `session_conflict` (another sign-in took the session). Not used: `exited`.
- Close codes as the terminal socket.

### Audit events

| Event | When | Holds |
|---|---|---|
| `remote_session.opened`, `.closed`, `.watched`, `.terminated`, `.recording_played`, `.recording_deleted` | as for terminals | now with `protocol` |
| `remote_session.clipboard` | each clipboard use | direction, size; never the content |
| `drive.uploaded`, `drive.downloaded` | each file, also a failed one | path, size, SHA-256, the reason of a failure |
| `server.desktop_account_added`, `_changed`, `_removed` | the card's actions | user name and domain; never the password |
| `server.host_key_*` | certificate fetch, pin, review, mismatch | fingerprints, type `x509` |

### Settings

`GUACD_HOST` (`guacd`), `GUACD_PORT` (4822), `DESKTOP_RECORDING_MAX_MB` (1024), `DESKTOP_DRIVE_DIR` (the volume's path). In `docker-compose.yml` and `.env.example`.

## Error handling and edge cases

- **`guacd` is down.** A desktop fails with `guacd_unavailable`. Terminals and the rest of the app are unaffected; the backend does not wait for `guacd` to start.
- **Wrong or expired password, locked account.** `sign_in_refused`, recorded as a failed attempt. The password is never echoed.
- **Certificate renewed** (about every 6 months for a self-signed one). The pre-check flags the server, records `server.host_key_mismatch`, and desktops are blocked until a review.
- **A server without NLA, or a VNC server that needs encryption `guacd` lacks.** `desktop_error`, with `guacd`'s message in the event.
- **An account removed, the grant lost, sign-out, the server removed or flagged.** The recheck ends the session within 30 seconds.
- **Recording cannot be written, or the cap is reached.** The session ends with `recording_failed` or `recording_limit`.
- **An audit event of a clipboard use cannot be recorded.** The content is not forwarded and the session ends.
- **Backend crash or restart.** The start-up sweep closes the rows, as today, and removes leftover drive folders. Recordings replay up to the last piece written.
- **Idle.** A key or a pointer instruction is activity, and so is a drive action. Screen updates and flow control are not.
- **A slow browser.** Each send is awaited, so `guacd` is held back and adapts its frames. Nothing is buffered without bound.
- **A slow watcher** is dropped with `too_slow`; the session goes on.
- **Drive files** lie unencrypted on the `desktop_drive` volume while their session is live, and are gone when it ends.
- **`AUTH_SECRET_KEY` changed.** Desktop passwords can no longer be read: connecting fails with `undecryptable`, and the card says to set them again.
- **Known limits.** `guacd` and the backend talk without TLS on their own internal network. VNC traffic is unencrypted between `guacd` and the server. Browser shortcuts such as Ctrl+W are not captured; the Ctrl+Alt+Del button sends that one.

## Testing

Tests first.

**Fixtures.** A fake `guacd` (a scripted asyncio server speaking the protocol) for the bridge's unit tests. A fake desktop container, `tools/fake-desktop/`: a Linux screen served over RDP with NLA and a self-signed certificate (FreeRDP's shadow server) and over VNC with a password. The test, stack, dev and e2e sets gain real `guacd` and the fake desktop.

- **`tests/desktop/`**: the parser and encoder (split frames, multi-byte text, oversize refused); the parameters for each policy; the filter in both directions, with a table of every opcode; the certificate reader against the fake desktop; account sealing (a row moved to another id fails, the key differs from `AUTH_SECRET_KEY`) and its routes; the first-refusal order.
- **The socket**: a full RDP and a full VNC session on the fake desktop, with the row and both events; every refusal and failure, each with its event and no row; a wrong password; a changed certificate flags the server; idle; the recheck; the limit of 10 across both kinds; ending by an Owner.
- **Recording and replay**: the stored pieces replay as a dump that ends with the marker; the pointer is in it; keys and clipboard text are not; a missing piece gives a stream without the marker; the cap; retention deletes it.
- **Clipboard**: off drops both directions; on forwards and records each use, end to end over VNC.
- **Drive**: the folder's life; list, upload and download with hashes and events; the guard; traversal and links; the size cap.
- **Watch**: an Owner sees frames; the person gets `watchers` 1 then 0; the sixth is refused; nothing a watcher sends reaches `guacd`.
- **Security suites**: both sockets pinned in `SOCKETS`; the new routes in the permission and audit suites. The remote-access suite gains: nobody without Connect desktop gets a desktop, and a refusal opens no `guacd` connection; a canary password appears in no response, frame, event or database row in clear; a file or pipe instruction from the browser never reaches `guacd`; a clipboard canary is in no recording piece and no event; only Owners and Auditors replay, only Owners watch and end. The host-key-pinning suite covers certificates.
- **Migration**: `0017` goes down and up; the grants.
- **Stack test**: through Caddy, the Owner registers the fake desktop, pins its certificate, adds an account, opens a desktop, gets frames, closes, and replays the recording. A second desktop is ended through the route.
- **Frontend (Vitest)**: the tunnel and the session with a fake WebSocket and a stub Guacamole client; the store with both kinds; the connect dialog; the pane in its states; the clipboard box; the drive panel; the accounts card and dialog; the certificate texts; the policy dialog; the list's Type column and filter; the player and the watch pane with stubs.

**The plan proves these first**, each with a fallback, because the rest depends on them:

1. `guacd` connects to the fake desktop with NLA and `cert-fingerprints`, and refuses another fingerprint. Fallback: another NLA-capable server for the fixture.
2. `guacd` runs under the backend's user id, so the backend can delete what `guacd` wrote in a drive folder. Fallback: a thin image on top of `guacamole/guacd`.
3. The published `guacamole-common-js` plays a recording from a Blob.
4. The `guacd` image exists for amd64 and arm64.

**Known gap.** Without a Windows VM, these are proven only against the fake desktop or by unit tests: NLA against real Windows, the drive appearing inside Windows, and the clipboard over RDP. A person should check them on a real Windows server before relying on them.

Docs: `README.md` gains "Desktops" (the `guacd` service, the settings, recording sizes, where passwords live, the drive volume). `docs/server-setup.md` gains "Windows servers" (RDP with NLA, the firewall, reading the certificate's SHA-256, renewals) and "VNC on Linux". `AGENTS.md` names the fake desktop and the new checks.

Done when `make test` and `make test-security` pass, and by hand on `make up STACK=dev`: register the fake desktop, pin its certificate, add an account, work in the desktop, watch and end it as the Owner, and replay it from `/audit/sessions/{id}`.

## Out of scope

- The check on a real Windows server (see "Known gap").
- Certificate authorities for RDP certificates, and trust on first use.
- Moving desktop passwords into the vault, and rotating their key (Phase 3).
- RDP to Linux servers and VNC to Windows servers.
- Sound, printing, microphone, multiple monitors, touch input.
- Recording keys, and speed buttons or "skip idle" in the desktop replay.
- Files in the clipboard, and a drive for VNC.
- A connection test button for desktops.
- An Owner typing into or taking over a desktop, and an Auditor watching live (the computer-use work of Phase 9 builds on this tunnel).
- Downloading or exporting a recording.
- The side-by-side Sessions workspace (MITA-36).
- TLS between the backend and `guacd`, and more than one backend process.
