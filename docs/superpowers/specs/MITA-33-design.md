# MITA-33 design: SSH session recording, replay, live watch and terminate

## Goal

Every browser terminal is recorded, with what was typed and what the server printed, encrypted in the database and kept for the group's retention period. An Owner or an Auditor replays an ended session at `/audit/sessions/{id}`, the address its audit events point to, and an Owner watches or ends any live session from the same place. Mockup v2 shows the six screens.

## Decisions

Your answers:

1. **Owner and Auditor replay recordings.** Nobody else, not the group's Admins and not the person whose session it was.
2. **Watching is shown.** While an Owner watches, the person's terminal says "An Owner is watching this session."
3. **No recording, no session.** When a piece of the recording cannot be written, or the session passes the size cap, the session ends.
4. **Retention is set per group**, in the group's Remote access policy, **90 days** by default.
5. **Recordings live in PostgreSQL**, under a key derived from `AUTH_SECRET_KEY`. No new volume and no new secret.
6. **The list lives on the Audit page**, as its first real view, "Sessions" (PRD §14.4). One address per session: live opens to watch, ended opens to replay.

Decisions I made (say so if you want one changed):

7. **Changed after mockup v1: typed input is hidden until switched on, as a whole.** v1 said a password typed at a prompt that does not show it would be masked line by line. SSH does not tell the platform whether the server showed a key, so that could only be guessed. In v2 the "Typed input" switch is off at first, and on it lists everything typed, passwords included.
8. **Every terminal is recorded.** There is no switch per group or per server.
9. **Watching is read-only and Owner only.** An Auditor sees a live session in the list, and replays it once it ended.
10. **A watcher sees the last 256 KiB of output at once, then the live output.** The backend keeps that much per live session in memory. It does not send the whole session so far: a long one would be large, and its recording is there after the end.
11. **Watching and ending work inside the one backend process**, as the terminal bridge of MITA-32 does (its decision 9). No Valkey. The PRD runs one backend.
12. **Ending is two events.** The Owner's act is `remote_session.terminated`, recorded by the route. The session then closes on its usual path with `remote_session.closed` and the end reason `terminated`, so the row and the recording are finished by the same code as every other end.
13. **A session is capped at 256 MiB of terminal data** (`RECORDING_MAX_MB`). A usual session is well under 1 MB. Without a cap, one `cat` of a large file fills the database.
14. **A piece is written every 2 seconds or 64 KiB**, whichever comes first, and the bridge waits for it. A backend crash loses at most the last 2 seconds of a recording.
15. **The player is built on xterm.js**, which the app already ships with the theme's colours. Rejected: asciinema-player, a second terminal renderer and a new dependency.
16. **No download.** A recording leaves the backend only as the stream the player reads, with `Cache-Control: no-store`.
17. **Reading the list is not audited**, like every other read in the app. Playing a recording, watching and ending are. Phase 4 decides about Audit page searches.
18. **Deleting a recording is an audit event of its own**, per session, by the system actor. Deleting also removes the recording's key, so a copy of the pieces in an old backup cannot be read with the row's current state.

## Architecture

### Backend

New modules in `backend/app/remote/`:

| Module | Holds |
|---|---|
| `recording.py` | The format of a recording, the `Recorder` a session writes to, and the reader that decrypts one for replay |
| `recording_crypto.py` | The master key (HKDF-SHA256 of `AUTH_SECRET_KEY`, its own label), a recording's own key and its wrapping, a piece's encryption |
| `live.py` | The live sessions of this process: `LiveSession` (the output tail, the terminal's size, the watchers, the request to end) and the registry by session id |
| `watch.py` | `WS /api/ws/terminal/watch` |
| `history.py` | The list and one session, as the Audit page reads them |
| `retention.py` | The sweeper that deletes recordings past their group's period |

Changes to existing modules:

- `terminal.py`: the bridge writes input to the recorder before it types it into the shell, and output before it sends it to the browser. It registers a `LiveSession`, feeds it the output and the resizes, and tells the person's socket when the number of watchers changes. Two more tasks join the TaskGroup: the 2-second flush, and the wait for an Owner's request to end. New end reasons: `terminated`, `recording_failed`, `recording_limit`.
- `sessions.py`: `open_session` makes the recording's key with the row. `close_session` and `close_stale` store the recording's size, who ended the session and the Owner's note.
- `policy.py`, `app/inventory/models.py`, `schemas.py`: `recording_days` in the policy.
- `router.py`: the four routes below.
- `app/access/deps.py`: a guard for "Owner or Auditor".
- `app/core/config.py`: `recording_max_mb` (256) and `recording_sweeper` (on; the tests turn it off, as `notification_sender`).
- `app/main.py`: the new routers, and the sweeper beside the sender in the lifespan.
- `docker-compose.yml`, `.env.example`: `RECORDING_MAX_MB`.

**A recording** is a sequence of events: a time in milliseconds since the start, a kind (output, input, resize) and bytes. Bytes are kept as they were, so a UTF-8 character split between two reads survives. The first event is the terminal's size at open.

**A piece** is a run of events, compressed with zlib, then encrypted with AES-256-GCM under the recording's own 32-byte key. The session's id and the piece's number are the associated data, so a piece cannot be moved to another recording or another place. The recording's key is stored on the session's row, wrapped by the master key with the session's id as associated data.

**Replay.** The route records `remote_session.recording_played`, then streams the pieces decrypted, in order, and ends with an end marker. A piece that does not decrypt stops the stream without the marker, and the player says where the recording is damaged.

**Watching.** The socket checks the Owner, finds the `LiveSession`, records `remote_session.watched`, sends the terminal's size and the tail, then every output and resize. Each watcher has a queue of 1 MiB. A watcher that falls behind is dropped, so it never slows the session. At most 5 watchers per session.

**Ending.** The route checks the session is live in this process, records `remote_session.terminated`, asks the `LiveSession` to end, and waits up to 5 seconds for the row to close. The bridge closes the shell and the connection, writes the last piece, and closes the row.

**Retention.** Every hour and at start-up, the sweeper finds ended sessions whose recording is older than their group's `recording_days`, counted from `ended_at`. For each, in one transaction: delete the pieces, clear the key, set `recording_deleted_at`, record `remote_session.recording_deleted`. A session whose group no longer exists uses 90 days.

### Frontend

| File | Does |
|---|---|
| `src/lib/remote-sessions.ts` | Types, the fetchers, the texts of end reasons and recording states |
| `src/lib/recording/format.ts` | Reads the stream into events |
| `src/lib/recording/player.ts` | Drives an xterm from the events: play, pause, 1×/2×/4×, seek, skip idle time (a gap over 2 seconds plays as 2) |
| `src/lib/recording/keys.ts` | Typed bytes as readable text (`⏎`, `^C`, `⇥`, arrows) |
| `src/lib/terminal/watch.ts` | One watched session: its socket and a read-only xterm at the person's terminal size |
| `src/components/audit/audit-page.tsx` | The tabs (Timeline off until Phase 4, Sessions). Anyone but Owner and Auditor gets today's placeholder |
| `src/components/audit/sessions-list.tsx` | Mockup screen 1: filters, the table, Watch and End for the Owner, reloads every 10 seconds |
| `src/components/audit/session-page.tsx` | `/audit/sessions/[sessionId]`: the facts, then watch (live, Owner), "replay after it ends" (live, Auditor) or replay (ended) |
| `src/components/audit/recording-player.tsx`, `watch-pane.tsx`, `end-session-dialog.tsx` | Mockup screens 2, 3 and 4 |

Changed: `terminal-pane.tsx` (the Recorded badge, the watching banner, "An Owner ended this session" with the note), `connect-dialog.tsx` (the line "This session is recorded, with what you type."), `session-policy-dialog.tsx` and `groups-page.tsx` (Keep recordings for), `lib/terminal/protocol.ts` and `session.ts` (the `watchers` message, the note, the new end reasons), `lib/terminal/policy.ts`, `lib/terminal/xterm.ts` (a read-only terminal), `app/(app)/audit/page.tsx`, and the new `app/(app)/audit/sessions/[sessionId]/page.tsx`.

The player loads the whole stream before it plays, and shows progress. A seek resets the terminal and writes the output up to that time. The terminal takes the recorded size, and the pane scrolls when it is wider than the page.

## Data and interfaces

### Migration `0015_session_recordings`

- `server_groups.session_recording_days`: smallint, default 90, check 1 to 3650.
- `remote_sessions` gains `recording_key` (bytea, null for sessions before this release and after deletion), `recording_bytes` (bigint, stored size, set at close), `recording_deleted_at`, `ended_by_name` and `end_note` (at most 500 characters). An index on `started_at` for the list, and a partial one on rows that still hold a key for the sweeper.
- `session_recording_chunks`: `session_id` (cascade), `seq`, `data` (bytea); primary key on the first two. API role: SELECT, INSERT, DELETE. It joins `API_GRANTS` in `test_db_privileges.py`.

A recording's state is read from the row: live, available, deleted, or not recorded.

### Routes

| Route | Who | Does | Audit |
|---|---|---|---|
| `GET /api/remote-sessions` | Owner, Auditor | The list, newest first, 50 per page; filters: live or ended, person, server, since | none (read) |
| `GET /api/remote-sessions/{id}` | Owner, Auditor | One session, with its recording's state, size and last day | none (read) |
| `GET /api/remote-sessions/{id}/recording` | Owner, Auditor | The decrypted stream. 409 `still_live` or `undecryptable`, 410 `recording_deleted` or `not_recorded` | `remote_session.recording_played` |
| `POST /api/remote-sessions/{id}/terminate` | Owner | `{reason?}`, at most 500 characters. 409 `not_live` | `remote_session.terminated` |
| `PUT /api/server-groups/{id}/session-policy` | Owner | Now with `recording_days` | unchanged, the change holds the new field |
| `WS /api/ws/terminal/watch` | signed in; Owner checked at `watch` | Below | below |

### Socket messages

Terminal socket, backend to browser, new: `{"type":"watchers","count"}` whenever the count changes; `ended` gains `note`.

Watch socket:

- Browser to backend: `{"type":"watch","session_id"}` once, within 10 seconds. Anything a watcher sends after that is ignored and never reaches the shell.
- Backend to browser: `refused` (`forbidden`, `not_found`, `not_live`, `too_many_watchers`, `invalid_message`), `watching` (`cols`, `rows`), binary frames (the tail, then live output), `resize`, `ended` (`reason`, the session's end reason or `too_slow`).
- Close codes as the terminal socket. A recheck every 30 seconds ends the watch when the person signed out or is no longer an Owner.

### Audit events

| Event | When | Holds |
|---|---|---|
| `remote_session.recording_played` | the replay stream starts | server as target, group and `remote_session` in the context, the session's person |
| `remote_session.watched` | a watch opens | the same |
| `remote_session.terminated` | an Owner ends a session | the same, with the Owner's reason |
| `remote_session.closed` | every end, as today | now also `recording_bytes`; for `terminated`, who ended it |
| `remote_session.recording_deleted` | the sweeper deletes one | system actor, the group's days, the size |
| `access.denied` | a refused route or watch | as for the other routes and sockets |

Every event of a session carries `remote_session` in its context. `/audit/sessions/{that id}` is the link, and the Audit timeline of Phase 4 renders it.

## Error handling and edge cases

- **A piece cannot be written, or the cap is reached.** The session ends with `recording_failed` or `recording_limit`, and the person is told why.
- **Backend crash or restart.** The start-up sweep of MITA-32 closes the rows. Their recordings replay up to the last piece written.
- **`AUTH_SECRET_KEY` changed.** Old recordings answer `undecryptable`, and the page says so. The README says the key now also protects recordings.
- **Ending a session that just ended.** 409 `not_live`, and no event.
- **A session of a removed server, or of a deleted group.** It stays in the list with the name it had, and its recording replays.
- **Retention shortened.** Older recordings of the group go at the next sweep, within the hour. The dialog says so.
- **Passwords typed by hand** are in the recording. The controls are the ones the PRD names: encryption, Owner and Auditor only, retention; and here no download and typed input hidden until asked for.
- **Idle timeout** is unchanged. Watching is not typing.
- **Memory.** 256 KiB of tail per live session, and 1 MiB per watcher at most.
- **A large recording** is held in the browser's memory while it plays. The cap bounds it.

## Testing

Tests first. Everything connects to the fake server only.

- **`tests/remote/`**: the format (events round-trip, split UTF-8 survives); the crypto (a piece under another session's id or number fails, a wrapped key under another session fails, the master key differs from `AUTH_SECRET_KEY`); the recorder (flush by size and by time, the cap, a failed write ends the session); a full session whose replay stream holds what was typed and what came back, in order, with the resize; the list and its filters; the replay route in every state, with its event; the sweeper with the test clock (per-group days, a shortened period, a deleted group, the event, the key cleared); the policy route with `recording_days`.
- **Watch and end**: an Owner sees the tail and then live output; the person's socket gets `watchers` 1 then 0; a slow watcher is dropped and the session goes on; the sixth watcher is refused; a demoted Owner's watch ends at the recheck; ending closes the shell, the row (`terminated`, who, the note) and both events, and the person's socket gets `ended` with the note; ending twice gives 409.
- **Security suites**: `/api/ws/terminal/watch` is pinned in `SOCKETS`; the new routes join the permission and audit suites. The `remote-access` suite gains: a canary typed and printed in a session appears in no row of `session_recording_chunks`, plain or compressed; nobody but Owner and Auditor gets the list or a recording; nobody but an Owner watches or ends; nothing a watcher sends reaches the shell.
- **Migration**: `0015` goes down and up; the grants.
- **Stack test**: through Caddy, the Owner opens a terminal on the fake server, runs a command and closes; the list shows the session; its recording stream holds the command's output; `remote_session.recording_played` is recorded. A second terminal is ended through the route and its socket gets `ended` with `terminated`.
- **Frontend (Vitest)**: the format reader; the player with a stub terminal and a fake clock (play, pause, speeds, seek, skip idle, a damaged recording); typed input as text; the watch session with a fake WebSocket; the list as Owner and as Auditor; the session page in its states (watch, live as Auditor, replay, deleted, not recorded, undecryptable); the end dialog; the terminal pane with the badge, the banner and the ended-by-Owner overlay; the policy dialog's new field; the Audit page as an Admin (placeholder).

Docs: `README.md` gains "Session recordings" (where they live, the key, retention, the cap, that they are in the database backup).

Done when `make test` and `make test-security` pass, and by hand on `make up STACK=dev`: open a terminal on the fake server, watch it and end it as the Owner, then replay it from `/audit/sessions/{id}`, with the id taken from the session's audit event.

## Out of scope

- The rest of the Audit page: the timeline, the other views, filters, export (Phase 4).
- Downloading or exporting a recording, and searching inside recordings.
- RDP and VNC recording, and SFTP events.
- An Owner typing into, pausing or taking over a session, and an Auditor watching live.
- Replay for the group's Admins or for the person's own sessions.
- Masking typed passwords inside a recording.
- Rotating the recordings' master key, and moving it into the vault (Phase 3).
- More than one backend process.
- A notification when a session is ended or a recording is deleted.
