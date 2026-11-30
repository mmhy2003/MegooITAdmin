# MITA-33 plan: SSH session recording, replay, live watch and terminate

**Goal.** Every browser terminal is recorded, encrypted in PostgreSQL and kept for its group's retention; an Owner or Auditor replays an ended session at `/audit/sessions/{id}`, and an Owner watches or ends a live one from there.

**Architecture.** The MITA-32 bridge (`backend/app/remote/terminal.py`) gets a `Recorder` that buffers events and writes encrypted, compressed pieces to `session_recording_chunks` every 2 s or 64 KiB, and a `LiveSession` held in an in-process registry. That registry feeds watchers (`WS /api/ws/terminal/watch`) and takes an Owner's request to end. The Audit page gets its first view, Sessions. The browser player reads the decrypted stream from `GET /api/remote-sessions/{id}/recording` into an xterm. An hourly sweeper deletes recordings that are past their group's `recording_days`.

## Commands used in the steps

- **BE** `<path>`: `cd backend && megoocolab-runner services run test -- uv run pytest <path> -q`
- **BE-ALL**: `cd backend && megoocolab-runner services run test -- uv run pytest -q`
- **SEC**: `cd backend && megoocolab-runner services run test -- uv run pytest tests/security -q`
- **STACK** `-k <expr>`: `cd backend && megoocolab-runner services run stack -- uv run pytest -m stack -k <expr>`
- **FE** `<path>`: `cd frontend && npx vitest run <path>`
- **FE-GATE**: `cd frontend && npx tsc --noEmit && npm run lint && npm test`

Style: 120-column lines, docstrings and comments in the voice of the surrounding module, no new dependencies. Commit messages are conventional (`feat(remote): …`) and end with the attribution line.

## File map

### Backend (create)
| File | Responsibility |
|---|---|
| `backend/migrations/versions/0015_session_recordings.py` | Columns, `session_recording_chunks`, indexes, grants |
| `backend/app/remote/recording_crypto.py` | Master key (HKDF of AUTH_SECRET_KEY), per-recording key, wrap/unwrap, seal/open piece (C2) |
| `backend/app/remote/recording.py` | Event format, `Recorder`, `write_piece`, `stream` reader (C1, C3) |
| `backend/app/remote/live.py` | `Watcher`, `LiveSession`, registry (C4) |
| `backend/app/remote/history.py` | List and one-session queries, recording state (C6) |
| `backend/app/remote/watch.py` | `WS /api/ws/terminal/watch` (C7) |
| `backend/app/remote/retention.py` | `sweep()` and `Sweeper` (C8) |
| `backend/tests/remote/test_recording_crypto.py`, `test_recording_format.py`, `test_recorder.py`, `test_live.py`, `test_remote_recording_session.py`, `test_remote_history_api.py`, `test_remote_replay_api.py`, `test_remote_terminate.py`, `test_remote_watch.py`, `test_recording_retention.py` | Tests |

### Backend (modify)
`app/remote/models.py` (new columns, `RecordingChunk`), `app/inventory/models.py` (`session_recording_days`), `app/remote/policy.py` (`recording_days`), `app/remote/actions.py` (four actions), `app/remote/sessions.py` (key at open, close fields, `SessionFacts`, `session_event`), `app/remote/terminal.py` (recorder, live, watchers, terminate), `app/remote/schemas.py` (list/one/terminate bodies), `app/remote/router.py` (four routes), `app/access/deps.py` (`require_owner_or_auditor`), `app/core/config.py` (`recording_max_mb`, `recording_sweeper`), `app/main.py` (watch router, sweeper), `docker-compose.yml`, `.env.example`, `tests/conftest.py` (`RECORDING_SWEEPER=false`), `tests/test_settings.py`, `tests/test_migrations.py`, `tests/security/test_db_privileges.py`, `tests/security/test_socket_coverage.py`, `tests/security/test_permission_coverage.py`, `tests/security/test_remote_access.py`, `tests/remote_helpers.py`, `tests/test_stack.py`, `README.md`, `AGENTS.md`.

### Frontend (create)
`src/lib/remote-sessions.ts`, `src/lib/recording/format.ts`, `src/lib/recording/player.ts`, `src/lib/recording/keys.ts`, `src/lib/terminal/watch.ts`, `src/components/audit/audit-page.tsx`, `sessions-list.tsx`, `session-page.tsx`, `recording-player.tsx`, `watch-pane.tsx`, `end-session-dialog.tsx`, `src/app/(app)/audit/sessions/[sessionId]/page.tsx`, and tests under `src/lib/recording/__tests__/`, `src/lib/__tests__/remote-sessions.test.ts`, `src/lib/terminal/__tests__/watch.test.ts`, `src/components/audit/__tests__/`, `src/components/terminal/__tests__/terminal-pane.test.tsx`.

### Frontend (modify)
`src/lib/terminal/protocol.ts`, `session.ts`, `policy.ts`, `xterm.ts`, `__tests__/stub-terminal.ts`, `src/components/terminal/terminal-pane.tsx`, `connect-dialog.tsx`, `src/components/settings/session-policy-dialog.tsx`, `groups-page.tsx`, `src/app/(app)/audit/page.tsx`.

## Contracts (every step uses these exact names)

### C1. Recording byte format
```
event          = kind:u8 | t_ms:u32be | len:u32be | data[len]
kind           = 0x6F 'o' output | 0x69 'i' input | 0x72 'r' resize (data = cols:u16be | rows:u16be) | 0x65 'e' end (len 0)
t_ms           = whole ms since the recorder started (time.monotonic), capped at 2**32-1
piece plain    = event*            (an event never spans two pieces; the first event of piece 0 is the open size)
stored piece   = nonce[12] | AESGCM(recording_key).encrypt(nonce, zlib.compress(plain), aad)
aad (piece)    = session_id.bytes | seq:u32be            (seq starts at 0)
wrapped key    = nonce[12] | AESGCM(master_key).encrypt(nonce, key, b"recording-key:" + session_id.bytes)
master_key     = HKDF(SHA256, length=32, salt=None, info=b"megooitadmin session recordings")(AUTH_SECRET_KEY bytes)
replay stream  = b"MRC1" | plain of piece 0 | plain of piece 1 | … | end event (kind 'e', t_ms = last t, len 0)
```
A piece that does not decrypt or decompress stops the stream with no end event.

### C2. `app/remote/recording_crypto.py`
```python
NONCE_SIZE = 12
KEY_SIZE = 32
class RecordingUndecryptable(Exception): ...
def master_key() -> bytes                      # HKDF as C1, from get_settings().auth_key()
def new_key() -> bytes                         # os.urandom(KEY_SIZE)
def wrap_key(key: bytes, session_id: UUID) -> bytes
def unwrap_key(blob: bytes, session_id: UUID) -> bytes       # RecordingUndecryptable
def seal_piece(key: bytes, session_id: UUID, seq: int, plain: bytes) -> bytes
def open_piece(key: bytes, session_id: UUID, seq: int, blob: bytes) -> bytes  # RecordingUndecryptable on InvalidTag/zlib.error/short blob
```
Follow `app/notify/crypto.py` (HKDF, AESGCM, nonce prefix).

### C3. `app/remote/recording.py`
```python
OUTPUT, INPUT, RESIZE, END = 0x6F, 0x69, 0x72, 0x65
MAGIC = b"MRC1"
FLUSH_BYTES = 65_536
FLUSH_EVERY = 2.0
STREAM_BATCH = 16          # pieces read per query while streaming

@dataclass(frozen=True)
class RecEvent:
    t_ms: int
    kind: int
    data: bytes

def encode(event: RecEvent) -> bytes
def decode(buf: bytes) -> list[RecEvent]        # ValueError on a truncated event or an unknown kind
def resize_data(cols: int, rows: int) -> bytes

class RecordingFailed(Exception): ...           # a piece could not be written
class RecordingLimit(Exception): ...            # the session passed max_bytes of terminal data

async def write_piece(session_id: UUID, seq: int, data: bytes) -> None   # INSERT one RecordingChunk, own SessionLocal

class Recorder:
    def __init__(self, session_id: UUID, key: bytes, *, max_bytes: int, cols: int, rows: int,
                 now: Callable[[], float] = time.monotonic) -> None   # adds the RESIZE event at t=0
    data_bytes: int        # input + output bytes recorded so far
    stored_bytes: int      # sum of len(stored piece) written
    async def output(self, data: bytes) -> None
    async def input(self, data: bytes) -> None
    async def resize(self, cols: int, rows: int) -> None
    async def flush(self) -> None    # no-op when nothing pending; seals pending events as the next seq and awaits
                                     # write_piece, under an asyncio.Lock; any exception -> RecordingFailed
    async def finish(self) -> int    # flush(), then returns stored_bytes

async def stream(session_id: UUID, key: bytes) -> AsyncIterator[bytes]
    # yields MAGIC, then each piece's plain in seq order (STREAM_BATCH rows per query, own SessionLocal),
    # then encode(RecEvent(last_t, END, b"")); on RecordingUndecryptable it returns without the END event.
```
`output` and `input` raise `RecordingLimit`, and do not record the event, when `data_bytes + len(data) > max_bytes`. They call `flush()` once pending plain bytes reach `FLUSH_BYTES`.

### C4. `app/remote/live.py`
```python
TAIL_BYTES = 262_144
WATCHER_QUEUE_BYTES = 1_048_576
MAX_WATCHERS = 5
class TooManyWatchers(Exception): ...

class Watcher:
    queue: asyncio.Queue           # items: ("data", bytes) | ("resize", (cols, rows)) | ("ended", reason: str)
    queued_bytes: int              # bytes of "data" items not yet taken
    dropped: bool
    def push(self, item) -> bool   # False, and dropped=True with ("ended", "too_slow") queued, once queued_bytes
                                   # would pass WATCHER_QUEUE_BYTES
    async def next(self) -> tuple  # takes one item and lowers queued_bytes

@dataclass(eq=False)
class LiveSession:
    facts: SessionFacts            # from app.remote.sessions
    cols: int
    rows: int
    tail: bytearray                # the last TAIL_BYTES of output
    watchers: set[Watcher]
    watchers_changed: asyncio.Event
    end_requested: asyncio.Event
    ended_by_name: str | None
    end_note: str | None
    closed: asyncio.Event          # set once the row is closed
    def output(self, data: bytes) -> None   # tail, then push to each watcher; drops a False one and sets watchers_changed
    def resize(self, cols: int, rows: int) -> None
    def add_watcher(self) -> Watcher        # TooManyWatchers at MAX_WATCHERS; sets watchers_changed
    def remove_watcher(self, watcher: Watcher) -> None
    def request_end(self, by_name: str, note: str | None) -> None
    def end(self, reason: str) -> None      # pushes ("ended", reason) to every watcher and clears them

def new_live(facts: SessionFacts, cols: int, rows: int) -> LiveSession
def register(live: LiveSession) -> None
def unregister(session_id: UUID) -> None
def get(session_id: UUID) -> LiveSession | None
```

### C5. `app/remote/sessions.py` additions
```python
@dataclass(frozen=True)
class SessionFacts:          # who and where, for the events of watching, replay and ending
    id: UUID
    server_id: UUID | None
    server_name: str
    group_id: UUID
    user_id: UUID
    user_name: str

def session_event(action: str, facts: SessionFacts, actor: Actor, *, source: Source | None,
                  reason: str | None = None, detail: dict | None = None, result: Result = Result.SUCCESS) -> Event
    # target server (id may be None) with its name; context {"server_group_id", "remote_session"};
    # result_detail {"user_id": str, "user_name": ...} | (detail or {})
```
`Opened` gains `key: bytes | None = field(default=None, repr=False)`. `open_session` makes the row's id with `uuid.uuid4()`, a key with `new_key()`, stores `wrap_key(key, id)` in `recording_key`, and returns the plain key in `Opened.key`. `close_session(..., recording_bytes: int | None = None, ended_by_name: str | None = None, end_note: str | None = None)` stores the three and adds `"recording_bytes"` to the closed event's result_detail, plus `"ended_by"` and `"note"` when `ended_by_name` is set. `close_stale` sets `recording_bytes` to `coalesce(sum(octet_length(data)), 0)` of the session's chunks (a correlated scalar subquery) and puts it in each event.

### C6. Routes, bodies and history (`schemas.py`, `history.py`, `router.py`)
```python
RecordingState = Literal["live", "available", "deleted", "not_recorded"]
class RemoteSessionOut(BaseModel):
    id: UUID; user_id: UUID; user_name: str
    server_id: UUID | None; server_name: str; server_group_id: UUID; group_name: str | None
    account: str; reason: str | None; source_ip: str | None
    started_at: datetime; ended_at: datetime | None; end_reason: str | None; exit_status: int | None
    ended_by_name: str | None; end_note: str | None
    recording_state: RecordingState; recording_bytes: int | None
    recording_until: date | None        # (ended_at + group's days, default 90).date() when available, else None
class RemoteSessionPerson(BaseModel): id: UUID; name: str
class RemoteSessionList(BaseModel):
    items: list[RemoteSessionOut]; has_more: bool
    people: list[RemoteSessionPerson]   # everyone with a session, by name
    servers: list[str]                  # every distinct server_name, sorted
class TerminateIn(BaseModel):            # extra="forbid"; reason trimmed with clean_reason, over 500 -> 422
    reason: Annotated[str, StringConstraints(max_length=2000)] | None = None
class TerminateOut(BaseModel): closed: bool   # whether the row closed within TERMINATE_WAIT (5 s)
```
State: `live` when `ended_at` is null; `deleted` when `recording_deleted_at` is set; `not_recorded` when `recording_key` is null; else `available`.

`history.py`: `PAGE_SIZE = 50`; `async def list_sessions(db, *, state, person, server, since, page) -> RemoteSessionList` (newest `started_at` first, the users join for the name, a left join on server_groups for the name and days; it fetches PAGE_SIZE+1 rows for has_more); `async def one_session(db, session_id) -> RemoteSessionOut | None`; `async def facts_of(db, session_id) -> tuple[RemoteSession, SessionFacts] | None`.

| Route | Guard | Errors | Audit |
|---|---|---|---|
| `GET /api/remote-sessions?state=live\|ended&person=<uuid>&server=<name>&since=<iso>&page=1` | `require_owner_or_auditor` | 422 | none |
| `GET /api/remote-sessions/{session_id}` | `require_owner_or_auditor` | 404 not_found | none |
| `GET /api/remote-sessions/{session_id}/recording` | `require_owner_or_auditor` | 404 not_found, 409 still_live / undecryptable, 410 recording_deleted / not_recorded | `remote_session.recording_played` via `record_alone` before the stream |
| `POST /api/remote-sessions/{session_id}/terminate` | `require_owner`, `audited(REMOTE_SESSION_TERMINATED)` | 409 not_live (no event), 422 | `remote_session.terminated`, `record(db, …)` then `await db.commit()` before it asks to end |

The recording answers `StreamingResponse(stream(...), media_type="application/octet-stream", headers={"Cache-Control": "no-store"})`.

### C7. Watch socket `app/remote/watch.py`
`ROUTE = "WS /api/ws/terminal/watch"`, `WATCH_TIMEOUT = 10.0`, `RECHECK_EVERY = 30.0`, `MAX_TEXT = 4096`. `@router.websocket("/ws/terminal/watch")` and `@signed_in_socket`. The steps:
1. The first message within 10 s is `{"type":"watch","session_id":"<uuid>"}` (`WatchIn`, extra forbid). Anything else gets `refused invalid_message` and no event.
2. If the person is not an Owner: an `access.denied` event (`result_detail {"required":"owner","route":ROUTE}`, target `remote_session` with that id) and `refused forbidden`.
3. If the registry has no such session: `refused not_live` when a row exists, else `refused not_found`.
4. `add_watcher`, or `refused too_many_watchers`.
5. Record `remote_session.watched` with `session_event(...)` through `record_alone` (failure: close 1011).
6. Send `{"type":"watching","cols","rows"}`, then the tail as one binary frame when it is not empty.
7. Run three tasks in a TaskGroup: the pump (`data` → binary, `resize` → `{"type":"resize","cols","rows"}`, `ended` → `{"type":"ended","reason"}` and close 1000), the receive loop that drops every frame and ends on disconnect, and the recheck every 30 s (signed out → `ended signed_out` and close 4401; not an Owner → `ended forbidden` and close 1000).
8. `finally: remove_watcher`.

Refusals close 1000 after the message, as in terminal.py.

### C8. `app/remote/retention.py`
```python
SWEEP_EVERY = 3600.0
DEFAULT_DAYS = 90
async def sweep() -> int      # now = clock.now() (app.auth.clock); returns how many recordings it deleted
class Sweeper:
    async def run(self) -> None   # sweep, log any exception, sleep SWEEP_EVERY, forever
```
Candidates are ended rows with a non-null `recording_key` and `ended_at + coalesce(g.session_recording_days, 90) days <= now` (left join on server_groups). Each one runs in its own transaction: delete its chunks; `UPDATE … SET recording_key=NULL, recording_deleted_at=now WHERE id=… AND recording_key IS NOT NULL RETURNING id` (skip it when nothing comes back); `record(db, Event(action=REMOTE_SESSION_RECORDING_DELETED, actor=sessions.SYSTEM, target=server, context={"server_group_id","remote_session"}, result_detail={"recording_days": days, "recording_bytes": bytes}))` last; commit.

### C9. Frontend types
```ts
// src/lib/terminal/protocol.ts
EndReason += "terminated" | "recording_failed" | "recording_limit"
ServerMessage += { type: "watchers"; count: number }; "ended" gains note: string | null
ENDED_TEXTS.terminated = "An Owner ended this session."
ENDED_TEXTS.recording_failed = "The session ended because its recording could not be written."
ENDED_TEXTS.recording_limit = "The session ended because its recording reached the size limit."
// src/lib/terminal/session.ts: SessionSnapshot gains watchers: number (0) and endNote: string | null

// src/lib/recording/player.ts
export interface ViewTerminal { write(data: Uint8Array | string): void; reset(): void; resize(cols: number, rows: number): void }
export const IDLE_CAP_MS = 2000;
export type Speed = 1 | 2 | 4;
export type PlayerState = { playing: boolean; positionMs: number; durationMs: number; speed: Speed; skipIdle: boolean; finished: boolean };
export class RecordingPlayer {
  constructor(terminal: ViewTerminal, recording: Recording, onChange: (state: PlayerState) => void);
  play(): void; pause(): void; setSpeed(speed: Speed): void; setSkipIdle(on: boolean): void; seek(ms: number): void;
  state(): PlayerState; dispose(): void;
}
// src/lib/terminal/xterm.ts
export type ViewTerminalHandle = { terminal: ViewTerminal & { open(el: HTMLElement): void }; dispose(): void };
export type ViewTerminalFactory = () => Promise<ViewTerminalHandle>;
export const createViewXterm: ViewTerminalFactory;   // disableStdin: true, cursorBlink: false, no fit addon, same theme

// src/lib/recording/format.ts
export type RecordingEvent = { t: number; kind: "output" | "input" | "resize"; data: Uint8Array; cols?: number; rows?: number };
export type Recording = { events: RecordingEvent[]; complete: boolean; durationMs: number; damagedAtMs: number | null };
export function readRecording(bytes: Uint8Array): Recording;   // throws Error("not_a_recording") on a bad magic

// src/lib/recording/keys.ts
export function typedText(bytes: Uint8Array): string;
export type TypedLine = { t: number; text: string };
export function typedLines(events: RecordingEvent[]): TypedLine[];

// src/lib/terminal/watch.ts
export const WATCH_PATH = "/api/ws/terminal/watch";
export type WatchState = "connecting" | "watching" | "ended" | "refused";
export type WatchSnapshot = { state: WatchState; detail: string | null; cols: number | null; rows: number | null };
export class WatchSession {
  constructor(sessionId: string, options: { createTerminal: ViewTerminalFactory; onChange: () => void; location?: Pick<Location, "protocol" | "host"> });
  start(): void; attach(el: HTMLElement): void; snapshot(): WatchSnapshot; dispose(): void;
}

// src/lib/remote-sessions.ts
export type RecordingState = "live" | "available" | "deleted" | "not_recorded";
export type RemoteSession = { /* the fields of RemoteSessionOut, dates as ISO strings */ };
export type SessionList = { items: RemoteSession[]; has_more: boolean; people: { id: string; name: string }[]; servers: string[] };
export type SessionFilters = { state?: "live" | "ended"; person?: string; server?: string; since?: string };
export function listSessions(filters: SessionFilters, page?: number, background?: boolean): Promise<SessionList>;
export function getSession(id: string): Promise<RemoteSession>;
export function terminateSession(id: string, reason: string | null): Promise<{ closed: boolean }>;
export function fetchRecording(id: string, onProgress?: (loaded: number) => void): Promise<Uint8Array>; // ApiError(status, detail)
export function endReasonLabel(reason: string | null): string;
export const RECORDING_STATE_TEXTS: Record<RecordingState, string>;
export function auditSessionHref(id: string): string;   // `/audit/sessions/${id}`
// policy.ts: SessionPolicy gains recording_days: number; DEFAULT_POLICY.recording_days = 90
```

## Steps

### 1. Migration 0015 and the models for recordings
**Files:** `backend/migrations/versions/0015_session_recordings.py`, `backend/app/remote/models.py`, `backend/app/inventory/models.py`, `backend/tests/test_migrations.py`, `backend/tests/security/test_db_privileges.py`.

1. Write the failing tests first.
   - `test_0015_goes_down_and_up_again` in `test_migrations.py`, in the style of `test_0013_goes_down_and_up_again`. A helper `_recordings_objects()` selects `to_regclass('session_recording_chunks')`, a `has_table_privilege('megooitadmin_api','session_recording_chunks','DELETE')` guarded by the regclass, and whether `server_groups.session_recording_days` exists (`information_schema.columns`). It is `(None, False, False)` after `downgrade "0014"` and `("session_recording_chunks", True, True)` after `upgrade_to_head()`.
   - `test_the_database_refuses_recording_days_of_0_and_a_long_end_note`.
   - Add `"session_recording_chunks": frozenset({"SELECT", "INSERT", "DELETE"})` to `API_GRANTS`.
2. Run **BE** `tests/test_migrations.py tests/security/test_db_privileges.py`. It fails: no revision 0015.
3. Write the migration (revision "0015", down_revision "0014"):
   - `server_groups.session_recording_days`: SmallInteger, server_default 90, not null, check `server_groups_session_recording_days_check` (`BETWEEN 1 AND 3650`).
   - `remote_sessions`: `recording_key` (LargeBinary, null), `recording_bytes` (BigInteger, null), `recording_deleted_at` (timestamptz, null), `ended_by_name` (Text, null), `end_note` (Text, null) with check `remote_sessions_end_note_check` (`char_length(end_note) BETWEEN 1 AND 500`).
   - Index `remote_sessions_started_idx` on `started_at`. Partial index `remote_sessions_recording_idx` on `ended_at` `WHERE recording_key IS NOT NULL`.
   - Table `session_recording_chunks`: `session_id` Uuid, `seq` Integer, `data` LargeBinary, all not null. PK `session_recording_chunks_pkey` (session_id, seq). FK `session_recording_chunks_session_id_fkey` to remote_sessions.id ON DELETE CASCADE.
   - `GRANT SELECT, INSERT, DELETE ON session_recording_chunks TO megooitadmin_api`, with a one-line comment.
   - A downgrade that reverses all of it.
4. Mirror it in the models with the same constraint names: the five columns on `RemoteSession` and the indexes in `__table_args__`; a new `RecordingChunk` class in `app/remote/models.py`; `session_recording_days: Mapped[int] = mapped_column(SmallInteger, server_default=text("90"))` with its check on `ServerGroup`.
5. Run **BE** `tests/test_migrations.py tests/security/test_db_privileges.py`. It passes, `test_the_models_match_the_migrations` included.

Commit: `feat(remote): migration 0015 for session recordings`

### 2. Settings: the recording cap and the sweeper switch
**Files:** `backend/app/core/config.py`, `backend/tests/conftest.py`, `backend/tests/test_settings.py`, `docker-compose.yml`, `.env.example`.
1. Write the tests in `test_settings.py`, like the `notification_sender` one: `recording_max_mb` defaults to 256 and refuses 0; `recording_sweeper` defaults to True. Run **BE** `tests/test_settings.py`: they fail.
2. Add the settings:
   - `recording_max_mb: int = Field(default=256, ge=1)`, with the comment "The most terminal data a session records, in MiB; the session ends when it passes it."
   - `recording_sweeper: bool = True`, with the comment "The backend's task that deletes recordings past their group's retention. The tests turn it off."
   - `def recording_max_bytes(self) -> int: return self.recording_max_mb * 1024 * 1024`.
3. Set `os.environ["RECORDING_SWEEPER"] = "false"` in conftest beside `NOTIFICATION_SENDER`.
4. Pass `RECORDING_MAX_MB: ${RECORDING_MAX_MB:-256}` to the backend in `docker-compose.yml`, next to `LOG_STREAM_IDLE_MINUTES`. In `.env.example`, add a commented `#RECORDING_MAX_MB=256` with a one-line explanation.
5. Run **BE** `tests/test_settings.py tests/test_makefile.py`: they pass.

Commit: `feat(config): RECORDING_MAX_MB and the recording sweeper switch`

### 3. The recordings' keys and pieces (recording_crypto.py)
**Files:** `backend/app/remote/recording_crypto.py`, `backend/tests/remote/test_recording_crypto.py`. Contract C2 and the key lines of C1.
1. Write the tests:
   - `test_a_piece_round_trips_compressed`: the sealed piece of 100 KiB of `b"a"` is smaller than 2 KiB.
   - `test_a_piece_under_another_session_does_not_open`.
   - `test_a_piece_under_another_seq_does_not_open`.
   - `test_a_damaged_piece_does_not_open`.
   - `test_a_wrapped_key_unwraps_only_for_its_session`.
   - `test_the_master_key_is_not_auth_secret_key_nor_the_notification_key`: compare with `get_settings().auth_key()` and `app.notify.crypto.notification_key()`.
   - `test_new_keys_differ`.
   Each failure raises `RecordingUndecryptable`.
2. Run **BE** `tests/remote/test_recording_crypto.py`: ImportError.
3. Implement C2 with AESGCM, HKDF and zlib (level 6). `open_piece` maps `InvalidTag`, `zlib.error` and a blob of at most NONCE_SIZE bytes to `RecordingUndecryptable`.
4. Run it again: it passes.

Commit: `feat(remote): encryption of session recordings under a key derived from AUTH_SECRET_KEY`

### 4. The recording format, the Recorder and the stream reader (recording.py)
**Files:** `backend/app/remote/recording.py`, `backend/tests/remote/test_recording_format.py`, `backend/tests/remote/test_recorder.py`. Contracts C1 and C3.
1. Write `test_recording_format.py`:
   - Events of each kind round-trip through `encode` and `decode`.
   - A UTF-8 `é` split over two output events keeps its bytes: joined, they decode to `é`.
   - `decode` of a truncated buffer raises ValueError.
   - `resize_data(80, 24)` is `b"\x00P\x00\x18"`.
2. Write `test_recorder.py`. It needs the database (`clean_auth` and a session row from `open_session`, as in `test_remote_sessions.py`'s `setting` fixture), and a fake `now` that the test moves.
   - `test_the_first_event_is_the_open_size`.
   - `test_it_flushes_at_64_kib` (one piece after 64 KiB of output, none before).
   - `test_flush_writes_pending_as_the_next_seq`.
   - `test_the_cap_raises_recording_limit_and_keeps_what_came_before`.
   - `test_a_failed_write_raises_recording_failed` (monkeypatch `recording.write_piece` to raise).
   - `test_finish_returns_the_stored_size` (equals `sum(octet_length(data))`).
   - `test_stream_yields_magic_events_and_end_in_order`: input `ls\r`, output, resize 100x30, across three pieces; join the stream and `decode` it after the MAGIC.
   - `test_stream_stops_without_end_at_a_damaged_piece`: overwrite piece 1's data as the owner with `owner_session()`; the stream holds piece 0 and no END.
3. Run **BE** `tests/remote/test_recording_format.py tests/remote/test_recorder.py`: ImportError.
4. Implement C3. `write_piece` opens `SessionLocal()`, adds a `RecordingChunk`, commits. `stream` keeps the last `t_ms` it decoded for the END event.
5. Run them again: they pass.

Commit: `feat(remote): the recording format, its recorder and its reader`

### 5. Retention in the group's policy (recording_days)
**Files:** `backend/app/remote/policy.py`, `backend/tests/remote/test_remote_policy_api.py`, `backend/tests/remote/test_remote_policy.py`.
1. Write the tests in `test_remote_policy_api.py`:
   - The Owner's PUT with `recording_days: 30` stores it, answers `session_policy.recording_days == 30`, and the change event holds `recording_days`.
   - 0 and 3651 are refused with 422.
   - A group without a PUT reads 90.
   In `test_remote_policy.py`, `policy_of` and `apply_policy` round-trip `recording_days`.
2. Run **BE** `tests/remote/test_remote_policy_api.py tests/remote/test_remote_policy.py`: they fail.
3. Add `recording_days: Annotated[int, Field(ge=1, le=3650)] = 90` to `SessionPolicy`, map it to `group.session_recording_days` in `policy_of` and `apply_policy`, and fix any test that compares a whole policy dict.
4. Run them, then **BE** `tests/inventory`: they pass.

Commit: `feat(remote): a group's recording retention in its remote access policy`

### 6. Session rows: the recording key, the close fields and session events
**Files:** `backend/app/remote/actions.py`, `backend/app/remote/sessions.py`, `backend/tests/remote/test_remote_sessions.py`. Contract C5.
1. Write the tests:
   - `test_open_session_stores_a_wrapped_key`: the row's `recording_key` unwraps to `opened.key` with `unwrap_key`.
   - `test_close_session_stores_size_ender_and_note`: the row and the closed event's `result_detail` hold `recording_bytes`, `ended_by` and `note`.
   - `test_close_stale_stores_the_chunks_size`: insert two chunks of 10 and 5 bytes, then `recording_bytes == 15` on the row and in the event.
   - `test_session_event_carries_the_session_and_its_person`.
2. Run **BE** `tests/remote/test_remote_sessions.py`: they fail.
3. Add the actions to `actions.py`:
   - `REMOTE_SESSION_RECORDING_PLAYED = "remote_session.recording_played"`, `REMOTE_SESSION_WATCHED = "remote_session.watched"`, `REMOTE_SESSION_TERMINATED = "remote_session.terminated"`, `REMOTE_SESSION_RECORDING_DELETED = "remote_session.recording_deleted"`.
   - `RECORDING_ACTIONS` as their frozenset, and `ALL_ACTIONS` gains them.
4. Implement C5 in `sessions.py`.
5. Run them, then **BE** `tests/remote`: they pass.

Commit: `feat(remote): a session row holds its recording key, its size and who ended it`

### 7. Live sessions in this process (live.py)
**Files:** `backend/app/remote/live.py`, `backend/tests/remote/test_live.py`. Contract C4.
1. Write the tests (no database):
   - `test_the_tail_keeps_the_last_256_kib`.
   - `test_a_watcher_gets_output_and_resizes_in_order`.
   - `test_a_slow_watcher_is_dropped_with_too_slow_and_the_others_go_on`: push more than 1 MiB without taking.
   - `test_the_sixth_watcher_is_refused`.
   - `test_adding_and_removing_sets_watchers_changed`.
   - `test_end_tells_every_watcher_the_reason`.
   - `test_request_end_sets_the_event_with_name_and_note`.
   - `test_the_registry_registers_gets_and_unregisters`.
2. Run **BE** `tests/remote/test_live.py`: ImportError.
3. Implement C4. `output` never awaits.
4. Run it again: it passes.

Commit: `feat(remote): the live sessions of the backend, for watching and ending`

### 8. The bridge records, registers, tells watchers and obeys an end
**Files:** `backend/app/remote/terminal.py`, `backend/tests/remote_helpers.py`, `backend/tests/remote/test_remote_recording_session.py`. Full detail is in the step entry.

Commit: `feat(remote): every terminal is recorded and can be watched and ended`

### 9. Owner-or-Auditor guard and the session list
**Files:** `backend/app/access/deps.py`, `backend/app/remote/history.py`, `backend/app/remote/schemas.py`, `backend/app/remote/router.py`, `backend/tests/remote/test_remote_history_api.py`, `backend/tests/security/test_permission_coverage.py`.

Commit: `feat(remote): Owners and Auditors list terminal sessions`

### 10. The replay stream route
**Files:** `backend/app/remote/router.py`, `backend/tests/remote/test_remote_replay_api.py`.

Commit: `feat(remote): an Owner or Auditor replays a recording, and it is audited`

### 11. An Owner ends a live session
**Files:** `backend/app/remote/router.py`, `backend/app/remote/schemas.py`, `backend/tests/remote/test_remote_terminate.py`.

Commit: `feat(remote): an Owner ends a live terminal session`

### 12. The watch socket
**Files:** `backend/app/remote/watch.py`, `backend/app/main.py`, `backend/tests/remote/test_remote_watch.py`, `backend/tests/security/test_socket_coverage.py`.

Commit: `feat(remote): an Owner watches a live terminal session`

### 13. The retention sweeper
**Files:** `backend/app/remote/retention.py`, `backend/app/main.py`, `backend/tests/remote/test_recording_retention.py`.

Commit: `feat(remote): recordings are deleted after their group's retention`

### 14. Security suite: the remote-access additions
**Files:** `backend/tests/security/test_remote_access.py`.

Commit: `test(security): recordings are encrypted, and only Owners watch, end and Auditors replay`

### 15. Stack test: record, list, replay and end through Caddy
**Files:** `backend/tests/test_stack.py`.

Commit: `test(stack): a terminal is recorded, replayed and ended through Caddy`

### 16. Frontend: the terminal knows it is recorded, watched and ended by an Owner
**Files:** `frontend/src/lib/terminal/protocol.ts`, `session.ts`, `__tests__/protocol.test.ts`, `__tests__/session.test.ts`, `frontend/src/components/terminal/terminal-pane.tsx`, `__tests__/terminal-pane.test.tsx`, `connect-dialog.tsx`, `__tests__/connect-dialog.test.tsx`.

Commit: `feat(frontend): the terminal shows it is recorded, watched, or ended by an Owner`

### 17. Frontend: Keep recordings for, in the policy dialog and the groups page
**Files:** `frontend/src/lib/terminal/policy.ts`, `frontend/src/components/settings/session-policy-dialog.tsx`, `groups-page.tsx` and their tests.

Commit: `feat(frontend): the Owner sets how long a group keeps recordings`

### 18. Frontend: the session API, the stream reader and typed input as text
**Files:** `frontend/src/lib/remote-sessions.ts`, `frontend/src/lib/recording/format.ts`, `keys.ts`, `__tests__/format.test.ts`, `__tests__/keys.test.ts`, `frontend/src/lib/__tests__/remote-sessions.test.ts`.

Commit: `feat(frontend): read recordings and the session API`

### 19. Frontend: the recording player and the read-only xterm
**Files:** `frontend/src/lib/recording/player.ts`, `__tests__/player.test.ts`, `frontend/src/lib/terminal/xterm.ts`, `frontend/src/lib/terminal/__tests__/stub-terminal.ts`.

Commit: `feat(frontend): a player that drives an xterm from a recording`

### 20. Frontend: one watched session (watch.ts)
**Files:** `frontend/src/lib/terminal/watch.ts`, `__tests__/watch.test.ts`.

Commit: `feat(frontend): watch a live terminal over its socket`

### 21. Frontend: Audit → Sessions
**Files:** `frontend/src/components/audit/audit-page.tsx`, `sessions-list.tsx`, `end-session-dialog.tsx`, their tests, `frontend/src/app/(app)/audit/page.tsx`.

Commit: `feat(frontend): the Audit page lists terminal sessions`

### 22. Frontend: the session page with replay and watch
**Files:** `frontend/src/components/audit/session-page.tsx`, `recording-player.tsx`, `watch-pane.tsx`, their tests, `frontend/src/app/(app)/audit/sessions/[sessionId]/page.tsx`.

Commit: `feat(frontend): replay or watch a session at /audit/sessions/{id}`

### 23. Docs and the full check
**Files:** `README.md`, `AGENTS.md`.

Commit: `docs: session recordings, replay, watching and retention`

(Steps 8–23 are written out in full in their `steps` entries, which the build agents read. The text below repeats them.)

## Final verification

- `make test`: the backend suite, `tsc` and the frontend tests, the image tests, `npm run test:image`, and the stack tests (with the step 15 test) all pass.
- `make test-security`: audit coverage, permission coverage (the new guard and routes), socket coverage (`/api/ws/terminal/watch` pinned), db privileges (`session_recording_chunks`) and remote-access (the canary, roles, watcher input) all pass.
- `cd backend && megoocolab-runner services run migrate -- uv run alembic upgrade head && … downgrade 0014 && … upgrade head` work, through `test_0015_goes_down_and_up_again`.
- By hand on `make up STACK=dev`:
  1. As the Owner, open a terminal on the fake server as `ops`. It shows "Recorded".
  2. In a second browser tab, open Audit → Sessions and click Watch. The first tab shows "An Owner is watching this session.", and the watch shows its output.
  3. End the session with a note. The terminal shows "An Owner ended this session." with the note.
  4. Take the id from the `remote_session.terminated` event's `remote_session` context, open `/audit/sessions/{id}`, and replay it. The typed input switch lists what was typed, and a `remote_session.recording_played` event is recorded.
  5. Say which parts could not be done.
