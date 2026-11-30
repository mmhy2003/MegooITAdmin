# MITA-34 plan: SFTP file browser

## Goal

A person with an open terminal browses, uploads, downloads, renames, deletes and edits files over the SFTP subsystem of that terminal's own SSH connection. A per-group File transfer switch allows it, and every action is its own audit event with the path, the size and the SHA-256.

## Architecture

`app/ssh/client.py` stays the only asyncssh user and gains a thin `Sftp` wrapper and `file_sha256`. Each live terminal (`LiveSession`) owns a `SessionFiles` (`app/remote/files.py`). It starts the SFTP client lazily on the session's connection, holds 3 transfer slots, hashes files, and is closed by the bridge before the connection closes. HTTP routes in `app/remote/files_router.py` sit behind one guard: the session must be live, the caller's own, from the same sign-in, Connect SSH must still be held, and File transfer must be on. They build their events with `app/remote/file_events.py`. The frontend adds a Files panel beside the terminal, using plain `fetch`/XHR against those routes, and a File actions list on the session's Audit page.

## Conventions (every step)

- Backend tests: `cd backend && megoocolab-runner services run test -- uv run pytest <paths>`. Frontend: `cd frontend && npx vitest run <paths>`, then `npx tsc --noEmit` and `npx eslint <changed files>`.
- Lines are at most 120 columns. Docstrings and comments follow the surrounding style. No new dependency.
- Commits use conventional commits, with a body that says why, ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Never commit `.megoocolab/` or plan files.
- Write tests first: run them, see them fail, implement, run them again until green, then run the whole touched suite.

## File map

| File | Status | Responsibility |
|---|---|---|
| `backend/migrations/versions/0016_file_transfer.py` | new | `server_groups.session_file_transfer` boolean not null default false |
| `backend/app/inventory/models.py` | modify | `ServerGroup.session_file_transfer` |
| `backend/app/remote/policy.py` | modify | `SessionPolicy.file_transfer`, `policy_of`, `apply_policy` |
| `backend/app/core/config.py` | modify | `file_transfer_max_mb` (1024), `file_transfer_max_bytes()` |
| `docker-compose.yml`, `.env.example` | modify | `FILE_TRANSFER_MAX_MB` |
| `backend/app/ssh/client.py` | modify | `FileRefused`, `SftpUnavailable`, `FileStat`, `FileEntry`, `Sftp`, `sftp()`, `file_sha256()` |
| `backend/app/remote/files.py` | new | Pure path and text rules; `SessionFiles` |
| `backend/app/remote/live.py` | modify | `LiveSession.account`, `auth_session_id`, `files`, `last_active`, `activity`, `touch()`, `transfers_running()` |
| `backend/app/remote/terminal.py` | modify | SessionFiles lifecycle, `opened.file_transfer`, `_tell_active`, idle reads the LiveSession |
| `backend/app/remote/actions.py` | modify | The five `sftp.*` actions |
| `backend/app/remote/file_events.py` | new | `file_event()`, `file_actions()` reader |
| `backend/app/remote/file_schemas.py` | new | Request and response bodies of the file routes |
| `backend/app/remote/files_router.py` | new | The file routes, `require_own_live_session` |
| `backend/app/remote/router.py`, `schemas.py` | modify | `GET /remote-sessions/{id}/file-actions` |
| `backend/app/main.py` | modify | Include `files_router` |
| `backend/tests/ssh/test_ssh_sftp.py` | new | `Sftp` and `file_sha256` on the fake server |
| `backend/tests/remote/test_files_rules.py`, `test_session_files.py` | new | Pure rules; SessionFiles |
| `backend/tests/remote/files_helpers.py` | new | Open a terminal with File transfer on, and container file helpers |
| `backend/tests/remote/test_remote_files_*.py` | new | Route tests per action |
| `backend/tests/security/test_remote_access.py`, `test_permission_coverage.py` | modify | Security cases |
| `backend/tests/test_migrations.py`, `test_stack.py` | modify | 0016 down/up; stack walk-through |
| `frontend/src/lib/terminal/policy.ts`, `components/settings/session-policy-dialog.tsx`, `groups-page.tsx` | modify | The switch |
| `frontend/src/lib/terminal/protocol.ts`, `session.ts` | modify | `file_transfer`, `active`, `touch()`, `transfers` |
| `frontend/src/lib/terminal/files.ts`, `transfers.ts` | new | API client, paths, texts; uploads of one terminal |
| `frontend/src/components/terminal/files-panel.tsx`, `transfer-list.tsx`, `file-editor-dialog.tsx`, `file-dialogs.tsx` | new | Mockup screens 1–4 |
| `frontend/src/components/terminal/terminal-pane.tsx` | modify | Files button and split |
| `frontend/src/components/audit/file-actions.tsx`, `session-page.tsx`, `lib/remote-sessions.ts` | new/modify | Mockup screen 6 |
| `frontend/src/lib/auth/messages.ts` | modify | `file_transfer_off`, `not_live` |
| `README.md`, `AGENTS.md` | modify | Docs |

## Contracts

### C1. `app/ssh/client.py` additions

```python
FileReason = Literal["no_such_file", "permission_denied", "exists", "not_empty", "not_a_file", "is_a_directory",
                     "not_a_folder", "failure"]
FileKind = Literal["file", "folder", "link", "other"]
SFTP_CHUNK = 65536
HASH_TIMEOUT = 300  # seconds, on the server

class FileRefused(Exception):
    def __init__(self, reason: FileReason) -> None: ...; self.reason = reason

class SftpUnavailable(SshFailure):
    reason = "sftp_unavailable"

@dataclass(frozen=True)
class FileStat:
    kind: FileKind          # from stat.S_IFMT(attrs.permissions); unknown -> "other"
    size: int | None
    modified: int | None    # attrs.mtime, epoch seconds
    mode: int | None        # attrs.permissions & 0o7777

@dataclass(frozen=True)
class FileEntry:
    name: bytes             # raw, so a name that is not UTF-8 is still listed
    stat: FileStat          # lstat: a link is "link"
    link_target: bytes | None

class Sftp:
    def __init__(self, client: asyncssh.SFTPClient) -> None
    async def home(self) -> str                              # realpath(".")
    async def list(self, path: str, limit: int) -> tuple[list[FileEntry], bool]  # readdir(path.encode()),
                                                             # no "." / "..", readlink for links, truncated flag
    async def lstat(self, path: str) -> FileStat
    async def stat(self, path: str) -> FileStat              # follows links
    @asynccontextmanager
    async def reader(self, path: str) -> AsyncIterator[SftpReader]        # open(path, "rb")
    @asynccontextmanager
    async def writer(self, path: str, *, exclusive: bool) -> AsyncIterator[SftpWriter]
                                                             # "xb" when exclusive, else "wb" (in place: owner/mode stay)
    async def rename(self, old: str, new: str) -> None       # lstat(new) present -> FileRefused("exists"); then rename
    async def replace(self, old: str, new: str) -> None      # posix_rename
    async def remove(self, path: str) -> None
    async def rmdir(self, path: str) -> None                 # readdir first: any entry -> FileRefused("not_empty")
    async def chmod(self, path: str, mode: int) -> None
    async def close(self) -> None                            # client.exit(); await wait_closed() within CLOSE_TIMEOUT

class SftpReader:  async def read(self, size: int = SFTP_CHUNK) -> bytes   # b"" at the end
class SftpWriter:  async def write(self, data: bytes) -> None

async def sftp(conn: Connection) -> Sftp
    # conn.start_sftp_client(); asyncssh.ChannelOpenError / SFTPError at start -> SftpUnavailable

async def file_sha256(conn: Connection, path: str) -> str | None
    # run_command(["timeout", "300", "sha256sum", "--", path], timeout=HASH_TIMEOUT + 10, max_output=8192)
    # exit 0: the first 64 hex characters of the line (a leading "\" is dropped). exit 126/127 or a path run_command
    # refuses (ValueError): None (the caller falls back). ScriptTimeout or exit 124: raise HashUnavailable.
    # Any other exit status: None.
class HashUnavailable(Exception): ...
```

Error mapping inside `Sftp` (one helper `_refused(error)`): `SFTPNoSuchFile` → `no_such_file`, `SFTPPermissionDenied` → `permission_denied`, `SFTPFileAlreadyExists` → `exists`, `SFTPFileIsADirectory` → `is_a_directory`, `SFTPNotADirectory` → `not_a_folder`, `SFTPDirNotEmpty` → `not_empty`, any other `SFTPError` → `failure`. `asyncssh.Error` (not SFTP) and `OSError` → `SshError` (a broken connection).

### C2. `app/remote/files.py`

```python
MAX_TRANSFERS = 3
TEXT_MAX = 1_048_576
MAX_ENTRIES = 5000
PATH_MAX = 4096
PART_SUFFIX = ".megoo-part"

class BadPath(ValueError): ...
class SessionEnded(Exception): ...     # the session's files are closed
class TooManyTransfers(Exception): ...
class HashFailed(Exception): ...

def clean_path(raw: str) -> str
    # starts with "/", no NUL, len(raw.encode()) <= PATH_MAX, else BadPath. posixpath.normpath; a leading "//" -> "/".
def name_of(path: str) -> str          # "" for "/"
def parent_of(path: str) -> str | None # None for "/"
def part_path(target: str, token: str) -> str
    # f"{parent}/.{name[:200]}.{token}.megoo-part" (token: secrets.token_hex(4))
def text_of(data: bytes) -> str | None
    # None when not UTF-8, it holds a NUL, or it mixes "\r\n" with lone "\n"

class SessionFiles:
    def __init__(self, conn: client.Connection) -> None
    closed: bool
    running: int                       # transfers in progress
    async def sftp(self) -> client.Sftp  # starts once (asyncio.Lock); SessionEnded when closed; SftpUnavailable
    @asynccontextmanager
    async def transfer(self) -> AsyncIterator[None]   # TooManyTransfers when running == MAX_TRANSFERS
    async def sha256_of(self, path: str) -> str
        # client.file_sha256 on the server; None -> read through Sftp.reader and hash, within 300 s;
        # HashUnavailable, a FileRefused of the read, or a timeout -> HashFailed
    async def close(self) -> None      # closed = True, then Sftp.close() when started; idempotent
```

### C3. `app/remote/live.py`

`LiveSession` gains `account: str = ""`, `auth_session_id: UUID | None = None`, `files: SessionFiles | None = None`, `file_transfer_at_open: bool = False`, `last_active: float = field(default_factory=time.monotonic)` and `activity: asyncio.Event`. It also gains `touch()` (sets `last_active` and `activity`) and `transfers_running() -> int` (0 without files). `new_live(facts, cols, rows, *, account="", auth_session_id=None, files=None)`. The `SessionFiles` import is under `TYPE_CHECKING`.

### C4. Actions and events

`app/remote/actions.py`: `SFTP_UPLOADED = "sftp.uploaded"`, `SFTP_DOWNLOADED`, `SFTP_EDITED`, `SFTP_RENAMED`, `SFTP_DELETED`, `FILE_ACTIONS = frozenset({...})`, `ALL_ACTIONS` includes them.

`app/remote/file_events.py`:

```python
def file_event(action: str, live: LiveSession, user: User, source: Source, *, path: str, kind: str | None,
               size: int | None, sha256: str | None, failure: str | None = None, extra: dict | None = None) -> Event
    # sessions.session_event(action, live.facts, actor_of(user), source=source,
    #   detail={"account", "path", "kind", "size", "sha256"} | extra | ({"reason": failure} if failure else {}),
    #   result=Result.FAILURE if failure else Result.SUCCESS)

async def file_actions(db: AsyncSession, session_id: UUID, since: datetime, limit: int = 500
                       ) -> tuple[list[AuditEvent], bool]
    # audit_log rows with action in FILE_ACTIONS, context["remote_session"].astext == str(session_id),
    # time >= since, ordered by seq, limit + 1 read -> truncated
```

Extras: uploaded `replaced: {size, sha256}`; downloaded `via: "editor"`, and `bytes_sent` on a failure; edited `before: {size, sha256}`, `overwrite: true`; renamed `new_path`; deleted/renamed `link_target` for a link. File contents never enter an event.

### C5. Guard and HTTP mapping (`files_router.py`)

```python
@dataclass(frozen=True)
class Own:
    live: LiveSession
    files: SessionFiles
    user: User
    source: Source

async def require_own_live_session(session_id: UUID, request: Request, db: DbSession, session: CurrentSession,
                                   user: CurrentUser) -> Own
require_own_live_session.access_requirement = Permission.CONNECT_SSH.value
```

The checks run in this order. (1) `live.get(id)` is None: if a `remote_sessions` row with this id has `user_id == user.id`, answer 409 `not_live` with no event; otherwise `deny(..., required="own_session", status=404, detail="not_found")`. (2) `live.facts.user_id != user.id` or `live.auth_session_id != session.id` → `deny` 404 `not_found`, required `own_session`. (3) Load the server by `facts.server_id`. If it is gone → `deny` 404. Then `load_access(db, user)`. Without `CONNECT_SSH` in `server.server_group_id` → `deny` 403 `forbidden`, required `connect_ssh`, with the group id. (4) `policy_of(group).file_transfer` is false → `deny` 403 `file_transfer_off`, required `file_transfer`. (5) `live.files is None or live.files.closed` → 409 `not_live`. On success, `live.touch()`.

Refusal → status: `no_such_file` 404, `permission_denied` 403, `exists` 409, `not_empty` 409, `not_a_file` 409, `is_a_directory` 409, `not_a_folder` 409, `failure` 502 `sftp_failure`, `SftpUnavailable` 502 `sftp_unavailable`, `HashFailed` 502 `hash_failed`, `SshError` 502 `connection_lost`, `SessionEnded` (or an `SshError` while `files.closed`) 409 `not_live` with event reason `session_ended`, `BadPath` 422 `bad_path`, `TooManyTransfers` 429 `too_many_transfers`, a body over the limit 413 `too_large`, `text_of` None 415 `not_text`.

One helper does every refused action: `async def _refuse(own, action, status, detail, *, path, kind=None, size=None, extra=None) -> NoReturn`. It records `file_event(..., failure=detail)` with `record_alone`, then raises `HTTPException(status, detail)`. Successes of the state-changing routes use `record(db, event)` last, then return; those routes declare `audited(<action>)`. GET routes that record use `record_alone` and declare no `audited()`, as the replay route does.

### C6. Routes and bodies (`file_schemas.py`)

All routes are under `/api/remote-sessions/{session_id}`:

- `GET /files?path=` → `FolderOut{path, parent: str|None, entries: list[EntryOut], truncated, max_bytes}`. `EntryOut{name, kind, size, modified: datetime|None, mode: int|None, link_target: str|None, target_kind: FileKind|None, broken_name: bool}`. Folders come first, then by name. Without `path`, the home folder. `broken_name` marks a name that is not UTF-8, decoded with "replace". It is not audited.
- `GET /files/check?path=` → `DownloadCheckOut{path, name, size}`. It follows links and refuses with a `sftp.downloaded` failure.
- `GET /files/content?path=` → `StreamingResponse` with `Content-Length`, `Content-Disposition: attachment; filename*=UTF-8''<quoted>`, `Cache-Control: no-store` and `X-Content-Type-Options: nosniff`. A `Sec-Fetch-Site` that is present and not `same-origin` or `none` is refused 403 `cross_site`, with a failure event. The event is recorded when the stream ends (C7).
- `GET /files/text?path=` → `TextFileOut{path, content, size, sha256, modified}`. It records `sftp.downloaded` with `via: "editor"`.
- `PUT /files/content?path=&replace=false` → raw body → `UploadOut{path, size, sha256}`.
- `PUT /files/text` with `TextSaveIn{path, content (max 1_048_576 chars), expected_sha256 (64 hex), overwrite: bool = False}` → `TextSavedOut{path, size, sha256, modified}`.
- `POST /files/rename` with `RenameIn{path, new_path}` → `RenamedOut{path, new_path}`.
- `POST /files/delete` with `DeleteIn{path}` → `DeletedOut{path}`.
- `GET /remote-sessions/{id}/file-actions` (Owner or Auditor) → `FileActionList{items: list[FileActionOut], truncated}`. `FileActionOut{seq, time, action, result, actor_name, path, new_path, kind, size, sha256, reason, via, bytes_sent, overwrite, replaced: FileHashOut|None, before: FileHashOut|None, link_target}`, and `FileHashOut{size, sha256}`.

### C7. Download stream

The route takes a slot (`files.transfer()`), takes `stat(path)` (follows links, must be a file), and opens the reader. It answers `StreamingResponse(_body())`, where `_body` is an async generator holding the slot and the reader through an `AsyncExitStack`. The generator reads chunks of `SFTP_CHUNK` up to `size`, hashes them, calls `live.touch()` per chunk, and always yields the chunk before the newest one. When `size` bytes have been read, it records the success event with `record_alone`, then yields the last chunk. A file that ended early records a failure with `reason: "shorter"` and `bytes_sent`, then raises, which cuts the stream. If the event cannot be recorded, it logs and raises without yielding the last chunk. `GeneratorExit` or a cancel (the browser left) records the failure `cancelled` with `bytes_sent`, in `asyncio.shield(record_alone(...))` inside `finally`. An `SshError` records `connection_lost`, or `session_ended` when `files.closed`. Growth after open is not sent. A zero-byte file records and yields `b""` once.

### C8. Upload

1. Guard. `clean_path`; `/` → 422 `bad_path`.
2. A `Content-Length` over `file_transfer_max_bytes()` → 413 `too_large`, failure event.
3. `files.transfer()`: a 4th transfer gets 429 with a failure event.
4. `lstat(target)`: present and not a file → 409 `is_a_directory` or `not_a_file`. Present without `replace` → 409 `exists`. Present with `replace` → `replaced = {size, sha256: files.sha256_of(target)}` and `mode`.
5. `part = part_path(target, token_hex(4))`; `writer(part, exclusive=True)`. Each chunk of `request.stream()` is counted and hashed, and calls `live.touch()`. Past the limit → remove the part, 413. `ClientDisconnect` → remove the part, failure `cancelled`. `SshError` → failure `connection_lost` or `session_ended`; try to remove the part.
6. When replacing: `chmod(part, mode)` then `replace(part, target)`. Otherwise `rename(part, target)`; an `exists` here removes the part and answers 409 `exists`.
7. `record(db, uploaded)` and return `UploadOut`.

## Steps

Steps 1–11 are the backend, 12–17 the frontend, and 18 the docs and final verification. Each step's detail below is the full instruction.

(The step details are repeated in the steps list; see there.)

## Final verification

- `make test` (backend pytest, frontend tsc and vitest, image checks, stack tests) and `make test-security` pass.
- The migration goes down and up: `cd backend && megoocolab-runner services run migrate -- sh -c 'uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head'`.
- By hand on `make up STACK=dev`: switch File transfer on for the fake server's group, open a terminal as `ops`, open Files, then upload, download, edit, rename and delete a file. Each one appears on the session's Audit page in File actions with its SHA-256. With the switch off, the panel says file transfer is off.
