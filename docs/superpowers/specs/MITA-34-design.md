# MITA-34 design: SFTP file browser

## Goal

A person with an open terminal gets a Files panel beside it: they browse the server as the terminal's account, and upload, download, rename, delete and edit files over the SFTP subsystem of the terminal's own SSH connection. File transfer is a switch in each group's Remote access policy, off until the Owner turns it on. Every action is an audit event of its own with the path, the size and the file's SHA-256, linked to the session, and the session's Audit page lists them. Mockup v1 shows the six screens.

## Decisions

Your answers:

1. **A Files panel inside an open terminal, over HTTP.** It uses the terminal's SSH connection, so it works only while that terminal is open, and ends with it. Rejected: everything over the terminal's WebSocket (downloads built in the browser's memory, a much larger protocol), and a file browser of its own without a terminal (its own connection, session row and policy checks; not "the same connection").
2. **File transfer starts off** for existing and new groups. The Owner switches it on per group.
3. **The switch covers the whole panel**: with it off there is no browsing, and no action.
4. **Before a delete or a rename, the server computes the hash** with `sha256sum` over the same connection. The backend reads the file itself only when that tool is missing. No hash, no action.
5. **The largest upload or download is 1,024 MB**, one setting of the installation, `FILE_TRANSFER_MAX_MB`.
6. **The session's Audit page lists its file actions**, for Owner and Auditor. No "new folder", and only files and empty folders can be deleted.
7. Mockup v1 approved: the panel beside the terminal behind a Files button, a plain text editor, the dialogs, the switch, and the File actions list.

Decisions I made (say so if you want one changed):

8. **Only the person whose session it is uses its files**, from the browser sign-in that opened the terminal. An Owner who watches a session sees the terminal only.
9. **The switch is checked on every request**, with the group's policy as it is now. Switching it off closes the panel of open sessions too. So is Connect SSH.
10. **A file action counts as activity** for the idle timeout, and a running transfer keeps the session open. The backend tells the terminal's socket, so the countdown in the browser stays right.
11. **Opening a file in the editor is a download event** (marked "editor"), because its content leaves the server. Saving is the edit event, with the size and hash before and after.
12. **The editor is a plain text box**: UTF-8 text up to 1 MiB, no new dependency. A save writes the file in place, so its owner and mode stay. A save is refused when the file changed on the server since it was opened, unless the person chooses Overwrite.
13. **An upload goes to a temporary name in the target folder** and takes its real name only when complete, so a broken or cancelled upload leaves nothing under the real name. It never replaces a file without the person's yes, and a rename never replaces one.
14. **A download's event is recorded when its stream ends**, with the hash of the bytes that were sent. The last piece is held back until the event is stored, so no complete download exists without its event. A cancelled or broken one is a failed event with the bytes sent so far.
15. **A failed action is an event too** (permission denied, no such file, a hash that could not be computed), with its reason and without a hash.
16. **At most 3 transfers run at once per session.**
17. **Reading a folder is not audited**, like every other read in the app.
18. **The paths are the server's own.** There is no jail: what the account may read and write on the server is the limit, as in its shell.
19. **SFTP actions are not in the terminal's recording.** The events are their record.

## Architecture

### Backend

New modules in `backend/app/remote/`:

| Module | Holds |
|---|---|
| `files.py` | `SessionFiles`: the file side of one live session. It starts the SFTP client on the session's connection at first use, holds the limit of 3 transfers, and offers list, read, write, rename, delete and hash. It also holds the pure rules: a path's shape, the temporary name, what counts as text |
| `file_events.py` | Builds the five events and reads a session's file events back from `audit_log` |
| `files_router.py` | The routes below, and the guard `require_own_live_session` |

Changes to existing modules:

- `app/ssh/client.py` stays the only module that uses asyncssh. It gains `sftp(conn)` and a thin `Sftp` class: home folder, list a folder (with link targets), stat, read in pieces, write in pieces, rename without replacing, rename with replacing (for the upload's last step), remove, remove an empty folder, set the mode. Its errors become `FileRefused` with a reason: `no_such_file`, `permission_denied`, `exists`, `not_empty`, `not_a_file`, `is_a_directory`, `failure`. `file_sha256(conn, path)` runs `timeout 300 sha256sum -- <path>` through the existing `run_command`.
- `live.py`: `LiveSession` gains `files` (the `SessionFiles`), `auth_session_id`, and `touch()`, which moves the idle clock and wakes the task that tells the browser.
- `terminal.py`: `_session` makes the `SessionFiles` on the connection and closes it before the connection. `opened` carries `file_transfer`. One more task sends `active`.
- `policy.py`, `app/inventory/models.py`, `schemas.py`: `file_transfer` in the policy.
- `history.py`, `router.py`: the file-actions route.
- `app/core/config.py`: `file_transfer_max_mb` (1024).
- `app/main.py`: the new router. `docker-compose.yml`, `.env.example`: `FILE_TRANSFER_MAX_MB`.

**The guard**, on every file route: the session is live in this process, it is the caller's and from the same sign-in, the caller still holds Connect SSH in the server's current group, and the group's File transfer is on. Someone else's session answers 404, a missing grant 403 `forbidden`, the switch 403 `file_transfer_off`; each is an `access.denied` event, as for the other routes. An ended session of the caller answers 409 `not_live`, with no event.

**The hash.** Upload, download and edit are hashed by the backend as the bytes pass. For a delete, a rename and the file an upload replaces, `sha256sum` runs on the server, bounded to 300 seconds. When the tool is missing, or the path holds characters a command line cannot carry, the backend reads the file through SFTP and hashes it. When neither gives a hash the action is refused with `hash_failed`. Folders and links have no hash; the event says which kind it was, and a link's target.

**Upload.** The body is streamed into `.<name>.<random>.megoo-part` beside the target and hashed. Then the old file's mode is copied when one is replaced, the part is renamed over the target, and the event is recorded. A larger body than the limit, a cancel or a broken connection removes the part and records a failed event.

**Download.** The browser first asks the check route, so a refusal shows in the panel. Then it navigates to the stream, which the browser saves itself. The stream sends exactly the size the file had when it opened.

### Frontend

| File | Does |
|---|---|
| `src/lib/terminal/files.ts` | Types, the fetchers, an upload with progress and cancel, paths (join, parent, a relative new name), the texts of refusals |
| `src/lib/terminal/transfers.ts` | The transfers of one terminal, kept by its `TerminalSession`, so an upload goes on while the person moves between pages |
| `src/components/terminal/files-panel.tsx` | Mockup screens 1 and 4: path, Upload, Refresh, Go, the table, drop to upload, the states |
| `src/components/terminal/transfer-list.tsx` | The transfers under the table |
| `src/components/terminal/file-editor-dialog.tsx` | Mockup screen 2 |
| `src/components/terminal/file-dialogs.tsx` | Mockup screen 3: rename, delete, replace |
| `src/components/audit/file-actions.tsx` | Mockup screen 6 |

Changed: `terminal-pane.tsx` (the Files button when `file_transfer`, the split, below the terminal on a narrow screen), `lib/terminal/session.ts` and `protocol.ts` (`file_transfer`, `active`, `touch()`), `lib/terminal/policy.ts`, `session-policy-dialog.tsx` and `groups-page.tsx` (Allow file transfer, "file transfer" in the table), `audit/session-page.tsx`, `lib/remote-sessions.ts`, `lib/auth/messages.ts`.

A click on a folder opens it, on a text file up to 1 MiB the editor, on any other file a download. The editor keeps a file's CRLF line endings; a file that mixes line endings, is not UTF-8 or is too large is offered as a download instead.

## Data and interfaces

### Migration `0016_file_transfer`

`server_groups.session_file_transfer`: boolean, not null, default false. No new table. The file-actions list reads `audit_log`, which the API role may already select.

### Routes

All under `/api/remote-sessions/{id}`. "Own" means the guard above.

| Route | Who | Does | Audit |
|---|---|---|---|
| `GET /files?path=` | own | The folder, the home folder without a path: `path`, `parent`, `entries` (`name`, `kind` file, folder, link or other, `size`, `modified`, `mode`, `link_target`), `truncated` after 5,000 entries, `max_bytes` | none (read) |
| `GET /files/check?path=` | own | Whether a download can start: 200 with the size, or the refusal | `sftp.downloaded` failure on a refusal |
| `GET /files/content?path=` | own | The file as a download: `Content-Length`, `Content-Disposition: attachment`, `no-store`, `nosniff`. A request from another site is refused | `sftp.downloaded` |
| `GET /files/text?path=` | own | For the editor: `content`, `size`, `sha256`, `modified`. 413 `too_large`, 415 `not_text` | `sftp.downloaded`, `via: editor` |
| `PUT /files/content?path=&replace=` | own | Upload, the raw body. 409 `exists` without `replace`, 413 `too_large`, 429 `too_many_transfers` | `sftp.uploaded` |
| `PUT /files/text` | own | `{path, content, expected_sha256, overwrite}`. 409 `changed_on_server`, 409 `no_change` | `sftp.edited` |
| `POST /files/rename` | own | `{path, new_path}`. 409 `exists` | `sftp.renamed` |
| `POST /files/delete` | own | `{path}`. 409 `not_empty` for a folder with entries | `sftp.deleted` |
| `GET /file-actions` | Owner, Auditor | The session's file events, oldest first, at most 500, with `truncated` | none (read) |
| `PUT /api/server-groups/{id}/session-policy` | Owner | Now with `file_transfer` | unchanged, the change holds the new field |

A path is absolute, at most 4,096 bytes, without a NUL, and the backend normalizes it, so no `..` reaches the server. Server refusals: 404 `no_such_file`, 403 `permission_denied`, 409 `not_a_file` or `is_a_directory`, 502 `sftp_unavailable`, `connection_lost` or `hash_failed`.

### Socket messages

Terminal socket, backend to browser: `opened` gains `file_transfer` (the policy at open, which decides whether the Files button shows); `{"type":"active"}` when a file action moved the idle clock, at most every 10 seconds.

### Audit events

Each has the server as target, the group and `remote_session` in the context, as the session's other events, and in its detail the `account`, the `path`, the `kind`, `size` and `sha256`.

| Event | Also holds |
|---|---|
| `sftp.uploaded` | `replaced` (`size`, `sha256`) when a file was replaced |
| `sftp.downloaded` | `via: editor` when the editor opened it; on a failure `bytes_sent` |
| `sftp.edited` | `before` (`size`, `sha256`), and `overwrite` when the person overrode a change on the server |
| `sftp.renamed` | `new_path` |
| `sftp.deleted` | `link_target` for a link |

A failed one has the result failure and a `reason`, and no hash when none was computed. File contents never enter an event.

## Error handling and edge cases

- **The session ends during a transfer** (idle, Disconnect, ended by an Owner, a lost connection). The connection closes, the transfer fails, and its failed event says `session_ended`. The panel says the session ended.
- **An event cannot be recorded.** A download is cut before its last piece. For the other actions the server has already done the work: the answer is 500 and the failure is logged with the session and the path.
- **The file changes between the hash and the delete or rename.** The hash is of the file as it was read just before. The size comes from the same moment.
- **A file larger than what hashes in 300 seconds** (tens of GB) is not deleted or renamed here. The dialog says so, and the terminal is there.
- **A file that grows or shrinks during a download.** Growth is not sent. A shorter file ends the stream early, the browser reports a failed download, and the event is a failure.
- **Links.** A download or an edit follows a link. A delete or a rename acts on the link itself.
- **Devices, sockets and pipes** are listed without actions.
- **A name that is not UTF-8** is listed without actions.
- **A server without the SFTP subsystem** answers `sftp_unavailable`, and the panel says the server does not offer SFTP.
- **Policy changed during a session.** File transfer follows the group's policy at once; the Files button of an open terminal stays, and its panel says file transfer is off.
- **Backend restart.** The sessions end, as today, and part files of running uploads may stay on the server. Their name says what they are.
- **The limit of 10 open terminals, the reason, the code and the hours** are unchanged: they applied when the terminal opened.

## Testing

Tests first. Everything connects to the fake server only, whose sshd already offers SFTP; the tests make and read files there with `fake_server.exec`.

- **`tests/ssh/`**: `Sftp` on the fake server as `ops`: the home folder, a listing with a link and its target, read and write in pieces, both renames, remove, an empty and a full folder, each refusal's reason; `file_sha256` against `sha256sum` in the container, and its fallback with the tool hidden.
- **`tests/remote/`**, with an open terminal: each of the five actions works and records its event with the path, the size and the hash the container computes for the same file; the editor's load is a download with `via: editor`; a save with a stale hash is refused, and with `overwrite` recorded; an upload that is cancelled or too large leaves no file and a failed event; `replace` keeps the mode and records the replaced file; a download's bytes and hash match, and a cut download is a failure with `bytes_sent`; permission denied on each action is a failed event; a fourth transfer is refused; a file action moves the idle clock and sends `active`; the routes answer 409 after the session ended; the policy route with `file_transfer`; the file-actions list.
- **Security suites**: the new routes join the audit and permission suites (`GET` routes that record declare no `audited()`, as the replay route). The `remote-access` suite gains: another person with Connect SSH, an Owner and an Auditor cannot use a session's files, and each try is `access.denied`; with the switch off every file route answers 403 and no SFTP request reaches the server; a path with `..` is normalized before it is used; a canary written to a file appears in no audit row.
- **Migration**: `0016` goes down and up.
- **Stack test**: through Caddy, the Owner switches File transfer on, opens a terminal on the fake server, uploads a file, downloads it again with the same bytes, edits, renames and deletes it, and finds the five events with their hashes in the file-actions list.
- **Frontend (Vitest)**: paths and texts; the upload with progress and cancel on a fake request; the panel in the states of mockup screens 1 and 4; the editor (load, save, the conflict, unsaved changes, CRLF kept, a file it does not open); the three dialogs; the terminal pane with and without the Files button; the policy dialog's switch and the Groups table; the File actions list as Owner and Auditor.

Docs: `README.md` gains "File transfer" (the switch, the limit, what is recorded), and `AGENTS.md` names the file routes in the remote-access suite.

Done when `make test` and `make test-security` pass, and by hand on `make up STACK=dev`: switch File transfer on for the fake server's group, open a terminal as `ops`, do the five actions, and see each on the session's Audit page with its hash.

## Out of scope

- New folder, deleting a folder with its content, and changing a file's mode or owner.
- Uploading or downloading a folder, resuming a broken transfer, and transfers over 1,024 MB without changing the setting.
- A file browser without an open terminal, and files on Windows servers.
- Syntax colours, search and several open files in the editor.
- An Owner seeing or using another person's Files panel.
- The Audit timeline and its search (Phase 4); file events appear there once it exists.
- The clipboard and drive redirection switches, which belong to RDP.
- Scanning uploads for malware.
