# MITA-354 plan: pick journal units and log files from a list

## Goal

In the log viewer's **Add source** dialog, the Unit field lists the server's systemd services and the Path field lists the server's readable files that match the group's patterns, both searchable, while typing a name that is not listed still works under today's rules.

## Architecture

Two new GET routes (`/api/servers/{id}/log-units`, `/log-files`, View logs) ask the logs worker over Valkey: the route subscribes to `logs:listing:<request id>`, publishes a `list` request on `logs:requests`, and waits up to 25 s. The worker's hub hands the request to a new `Lister`, which re-reads the server (and, for files, the group's patterns) in the database, shares one listing per (server, what, patterns), caches a good answer 15 s, runs at most 4 at once, and runs one bounded read-only command on the server's shared connection (`Links.use`) through the new `client.run_command`. Pure command building and parsing live in `app/logs/listing.py`; the route checks every entry of the answer again. The frontend adds `lib/logs/listing.ts`, a shared `PickList` combobox, and `UnitPicker` / `FilePicker` used by `SourceDialog`.

## Conventions every step follows

- Work on the branch `megoo/MITA-354-log-viewer-pick-journal-units-and-log-fi`. Do not create another branch, do not push.
- Test first: write the test, run it, watch it fail for the reason given; then implement and run it again.
- **BT `<paths>`** means, from `backend/`: `megoocolab-runner services run test -- uv run pytest <paths>`.
- **FT `<paths>`** means, from `frontend/`: `npx vitest run <paths>`. Every frontend step also runs `npx tsc --noEmit` and `npx eslint <changed files>`.
- Commits: `type(area): sentence`, a body that says why, and the last line `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Commit only the step's files. Never commit `.megoocolab/`, a plan or a design. No new `docs/` files (step 7 edits `docs/server-setup.md` and `README.md` only).
- Backend: hand-format to 120 columns; match the docstring style of `app/logs/allowlist.py`, `app/logs/worker/hub.py` and `app/ssh/client.py`. `client.py` stays the only module that imports asyncssh. `backend/tests/` has no `__init__.py`: test file basenames must be unique; new log tests go in `backend/tests/logs/` named `test_log_*.py`.
- Times and limits are module constants or constructor parameters that tests patch, so every test runs in seconds.
- Frontend: match `source-dialog.tsx` (Tailwind classes, `@/components/ui/*`, `apiFetch` from `@/lib/api`). Tests use `@testing-library/react`, `userEvent`, and `vi.mock("@/lib/api", …)` as `source-dialog.test.tsx` does.

## File map

| File | Status | Responsibility |
|---|---|---|
| `backend/app/ssh/client.py` | modify | `run_command(conn, argv, *, timeout, max_output) -> ScriptResult`; `run_script` and it share a private bounded reader. |
| `backend/app/logs/listing.py` | new | Constants, `UNITS_ARGV`, `FILES_SCRIPT`, `files_argv`, `ListedUnit`, `parse_units`, `parse_files`, `failure_of`. Pure. |
| `backend/app/logs/protocol.py` | modify | `ListRequest`, `Listed`, `ListFailed`, `listing_channel`, `REQUEST` and `LISTING` adapters, `LISTING_REASONS`. |
| `backend/app/logs/worker/lister.py` | new | `Lister`: DB check, single flight, cache, 4 slots, timeout, the answer. |
| `backend/app/logs/worker/hub.py` | modify | `_listen` reads open and list requests; `Hub` owns a `Lister`; `stop` stops it. |
| `backend/app/logs/schemas.py` | modify | `ListingStatus`, `UnitsOut`, `FilesOut`. |
| `backend/app/logs/listing_router.py` | new | The two routes and `ask_worker`. |
| `backend/app/main.py` | modify | Include the listing router. |
| `backend/tests/ssh/test_ssh_client.py` | modify | `run_command` tests. |
| `backend/tests/logs/test_log_listing.py` | new | Pure parser and argv tests. |
| `backend/tests/logs/test_log_listing_script.py` | new | The two commands on the fake server. |
| `backend/tests/logs/test_log_protocol.py` | modify | New messages. |
| `backend/tests/logs/test_log_lister.py` | new | `Lister` against the fake server and Valkey. |
| `backend/tests/logs/test_log_hub.py` | modify | `_listen` takes both kinds. |
| `backend/tests/logs/test_log_listing_api.py` | new | The routes. |
| `backend/tests/security/test_permission_coverage.py` | modify | Both routes need `view_logs`. |
| `backend/tests/test_stack.py` | modify | Both routes through Caddy. |
| `docs/server-setup.md`, `README.md` | modify | What the worker runs; the dialog lists units and files. |
| `frontend/src/lib/logs/listing.ts` | new | Types, `readUnits`, `readFiles`, `narrow`. |
| `frontend/src/lib/auth/messages.ts` | modify | `LISTING_REASONS`, `listingText`. |
| `frontend/src/components/logs/pick-list.tsx` | new | Field + listbox combobox shared by both pickers. |
| `frontend/src/components/logs/unit-picker.tsx` | new | Unit field with the services list. |
| `frontend/src/components/logs/file-picker.tsx` | new | `FilePicker` moved out of the dialog, with the files list. |
| `frontend/src/components/logs/source-dialog.tsx` | modify | Uses the two pickers. |
| `frontend/src/lib/logs/__tests__/listing.test.ts`, `frontend/src/components/logs/__tests__/{pick-list,unit-picker,file-picker}.test.tsx` | new | Tests. |
| `frontend/src/components/logs/__tests__/source-dialog.test.tsx` | modify | Mock the two new reads. |

No migration, no new grant: `megooitadmin_logs` already reads `servers` and `log_file_allowlist`.

## Shared contracts

### `app/ssh/client.py`

```python
COMMAND_MAX_ARGS = 64

async def run_command(conn: Connection, argv: Sequence[str], *, timeout: float, max_output: int) -> ScriptResult:
    """Runs argv, each part shlex.quote'd, on a channel of its own, with no stdin and its errors discarded, and returns
    at most `max_output` bytes of its output. ValueError for an empty argv, more than 64 arguments, or an argument that
    is longer than 4096 or not printable (follow's rule). Raises ScriptTimeout after `timeout` seconds and SshError
    when the channel cannot start or breaks. Closing the channel does not stop the command: bound it with `timeout`
    on the server."""
```

Implementation: validate (same loop as `follow`, with `COMMAND_MAX_ARGS`); `command = " ".join(map(shlex.quote, argv))`; `process = await conn.create_process(command, encoding=None, stderr=asyncssh.DEVNULL)`; `process.stdin.write_eof()`; then the same read/timeout/cap/close logic as `run_script`. Move that logic into a private `async def _bounded(process, *, timeout: float, max_output: int) -> ScriptResult` (it includes the `finally` close), and make `run_script` write its script then call `_bounded`, so both share it. `run_script`'s behaviour and tests do not change.

### `app/logs/listing.py`

```python
"""What the logs worker runs on a server to list what a person may pick in the Add source dialog, and how it reads
the output: the systemd services, and the files that match the group's patterns. Nothing a person typed reaches the
command line: the units command takes no argument, and the files command only the group's stored patterns, each
checked by check_pattern first."""

SERVER_TIMEOUT = 10  # seconds, `timeout` on the server: closing a channel does not stop a command
MAX_UNITS = 1000
MAX_FILES = 500
MAX_OUTPUT = 256 * 1024  # bytes read from a listing's output
UNITS_ARGV = ("timeout", str(SERVER_TIMEOUT), "systemctl", "list-units", "--type=service", "--all", "--plain",
              "--no-legend", "--no-pager")
# "$@" are the patterns. An empty IFS: no word splitting, only the shell's globbing of "*" and "?" (a pattern holds
# no other character the shell reads). Prints each match that is a regular file the account can read; an unmatched
# pattern stays as it is and fails the test.
FILES_SCRIPT = (
    'LC_ALL=C; export LC_ALL; IFS=; '
    'for p in "$@"; do for f in $p; do test -f "$f" && test -r "$f" && printf "%s\\n" "$f"; done; done; exit 0'
)
UnitState = Literal["running", "failed", "active", "inactive", "activating", "deactivating", "reloading", "unknown"]
ACTIVE_WORDS = ("active", "inactive", "activating", "deactivating", "reloading")

class ListedUnit(BaseModel):
    model_config = ConfigDict(frozen=True)
    unit: str
    description: str
    state: UnitState

def files_argv(patterns: Iterable[str]) -> list[str]:
    """["timeout", "10", "sh", "-c", FILES_SCRIPT, "megoo-files", *patterns]; ValueError when one fails check_pattern."""

def unit_state(active: str, sub: str) -> UnitState: ...  # failed > running > the active word > unknown

def parse_units(output: bytes, *, cut: bool = False) -> tuple[list[ListedUnit], bool]:
    """Each line split(None, 4): unit, load, active, sub, description. Kept: a unit that ends with ".service", passes
    UNIT, and whose load is not "not-found". The description through the collector's clean() (else ""). Sorted by
    name, the first MAX_UNITS; truncated when more, or when `cut` (the output was cut: its last line is dropped)."""

def parse_files(output: bytes, patterns: Iterable[str], *, cut: bool = False) -> tuple[list[str], bool]:
    """Kept: a line that passes check_path and matches one of the patterns. Without duplicates, sorted, the first
    MAX_FILES; truncated when more, or when `cut` (its last line is dropped)."""

def failure_of(exit_status: int | None) -> str | None:
    """None for 0; "not_available" for 127 (no systemctl, or no timeout); "timeout" for 124 (timeout's own
    status); "failed" otherwise, None (no status) included."""
```

Decode output with `errors="replace"`: a replaced character fails `UNIT` and `check_path`. `clean` is `app.collector.checks.parse.clean`.

### `app/logs/protocol.py`

```python
LISTING_REASONS = frozenset({"not_found", "not_an_ssh_server", "host_key_not_pinned", "host_key_changed",
                             "unreachable", "key_refused", "ssh_error", "timeout", "not_available", "failed"})

def listing_channel(request_id: str) -> str:
    return f"logs:listing:{request_id}"

class ListRequest(BaseModel):
    type: Literal["list"]
    request_id: str = Field(pattern=HEX32)
    server_id: UUID
    what: Literal["units", "files"]

class Listed(BaseModel):
    type: Literal["listed"]
    request_id: str
    what: Literal["units", "files"]
    units: list[ListedUnit] = []
    files: list[str] = []
    truncated: bool = False

class ListFailed(BaseModel):
    type: Literal["list_failed"]
    request_id: str
    reason: str

REQUEST: TypeAdapter[OpenRequest | ListRequest] = TypeAdapter(Annotated[OpenRequest | ListRequest, Field(discriminator="type")])
LISTING: TypeAdapter[Listed | ListFailed] = TypeAdapter(Annotated[Listed | ListFailed, Field(discriminator="type")])
```

Update the module docstring: a route asks on REQUESTS to list a server's units or files and gets the worker's answer on the request's own listing channel.

### `app/logs/worker/lister.py`

```python
LIST_TIMEOUT = 20.0  # seconds: a whole listing, sign-in included
CACHE_SECONDS = 15.0
MAX_LISTINGS = 4

@dataclass(frozen=True)
class Listing:
    units: tuple[ListedUnit, ...] = ()
    files: tuple[str, ...] = ()
    truncated: bool = False

class Lister:
    def __init__(self, sessions, valkey, links: Links, *, max_listings=MAX_LISTINGS, cache_for=CACHE_SECONDS,
                 timeout=LIST_TIMEOUT, clock=time.monotonic): ...
    def submit(self, request: ListRequest) -> None:
        """Answers the request in a task of its own; the hub never waits for it."""
    async def answer(self, request: ListRequest) -> Listed | ListFailed:
        """Checks, lists (shared and cached), publishes on listing_channel(request.request_id), returns the answer."""
    async def stop(self) -> None:
        """Cancels every answer and listing still running and waits for them."""
    async def _check(self, request) -> tuple[Server, tuple[str, ...]] | str
    async def _list(self, server: Server, what: str, patterns: tuple[str, ...]) -> Listing | str
```

- `_check` (one `self._sessions()` session): `session.get(Server, request.server_id)`; None → `not_found`; `os != "linux"` → `not_an_ssh_server`; `host_key is None` → `host_key_not_pinned`; `host_key_changed_at is not None` → `host_key_changed`. For `files`: `patterns_of(session, [group])` → tuple (sorted already); for `units`: `()`.
- `answer`: files with no pattern → `Listed(files=[])` with no connection. Otherwise key `(server.id, what, patterns)`: a cached `Listing` younger than `cache_for` (by `clock`) is used; else join the running flight in `self._flights[key]` or start one (`asyncio.create_task(self._list(...))`, done callback pops it and caches a `Listing`). Await it with `asyncio.shield`. A `str` result → `ListFailed(reason=...)`.
- `_list`: `async with self._slots` (Semaphore(max_listings)), `async with asyncio.timeout(self._timeout)`, `async with self._links.use(server) as conn`, `client.run_command(conn, argv, timeout=self._timeout, max_output=listing.MAX_OUTPUT)`. argv: `list(UNITS_ARGV)` or `files_argv(patterns)`. `TimeoutError` → `"timeout"`; `ConnectionRefused` → `.detail`; `client.SshFailure` → `.reason`; any other `Exception` → `logger.exception(...)`, `"failed"`. Then: `result.truncated` → parse with `cut=True`; else `failure_of(result.exit_status)` non-None → that reason; else parse.
- Publishing failure (Valkey) is logged; the route then times out.

### `app/logs/schemas.py`

```python
ListingStatus = Literal["ok", "host_key_not_pinned", "host_key_changed", "unreachable", "key_refused", "ssh_error",
                        "timeout", "not_available", "failed", "worker_unavailable"]
LISTING_STATUSES: tuple[str, ...] = get_args(ListingStatus)

class UnitsOut(BaseModel):
    # "ok", or why there is no list: then units is empty.
    status: ListingStatus
    # By name, at most 1,000.
    units: list[ListedUnit]
    truncated: bool

class FilesOut(BaseModel):
    status: ListingStatus
    # By path, at most 500, each matching one of the group's patterns.
    files: list[str]
    truncated: bool
```

### `app/logs/listing_router.py`

```python
"""The routes /api/servers/{server_id}/log-units and /log-files: who holds View logs in a server's group reads its
systemd services, or its files that match the group's patterns, to pick a source. The logs worker lists them on the
server: the route asks on REQUESTS and waits for the answer on the request's own channel, then checks each entry
again. A failed listing answers 200 with its reason; only access answers with an error status. A read records no
event."""

CONFIRM_TIMEOUT = 5.0
ANSWER_TIMEOUT = 25.0
router = APIRouter()
viewer = Depends(require_grant(Permission.VIEW_LOGS, group=group_of_server))

@router.get("/servers/{server_id}/log-units", dependencies=[viewer])
async def list_units(server_id: UUID, db: DbSession) -> UnitsOut:
    await _linux(db, server_id)
    answer = await ask_worker(server_id, "units")
    if isinstance(answer, str):
        return UnitsOut(status=answer, units=[], truncated=False)
    units = [unit for unit in answer.units if unit.unit.endswith(".service") and UNIT.fullmatch(unit.unit)]
    return UnitsOut(status="ok", units=units[:MAX_UNITS], truncated=answer.truncated)

@router.get("/servers/{server_id}/log-files", dependencies=[viewer])
async def list_files(server_id: UUID, db: DbSession) -> FilesOut:
    server = await _linux(db, server_id)
    patterns = (await patterns_of(db, [server.server_group_id])).get(server.server_group_id, [])
    answer = await ask_worker(server_id, "files")
    if isinstance(answer, str):
        return FilesOut(status=answer, files=[], truncated=False)
    files = [path for path in answer.files if _allowed(path, patterns)]
    return FilesOut(status="ok", files=files[:MAX_FILES], truncated=answer.truncated)

async def _linux(db, server_id) -> Server:
    """The server (the guard saw it); 409 not_an_ssh_server unless Linux."""

def _allowed(path: str, patterns: list[str]) -> bool:
    """check_path passes and the path matches one of the patterns the route read itself."""

async def ask_worker(server_id: UUID, what: str) -> Listed | str:
    """The worker's listing, or why there is none: worker_unavailable when Valkey fails, nobody receives the request,
    or no answer comes within ANSWER_TIMEOUT; a reason outside LISTING_STATUSES, not_found and not_an_ssh_server
    included, is "failed"."""
```

`ask_worker`: `valkey_client()` (a `RuntimeError` without VALKEY_URL → `worker_unavailable`), `pubsub.subscribe(listing_channel(id))`, wait up to `CONFIRM_TIMEOUT` for the `subscribe` message (as `_listening` in `socket.py`), publish `ListRequest`; `publish` returned 0 → `worker_unavailable` at once. Then read with `get_message(ignore_subscribe_messages=True, timeout=1.0)` inside `asyncio.timeout(ANSWER_TIMEOUT)`; skip what `LISTING` cannot validate or whose `request_id` differs; a `Listed` whose `what` differs → `"failed"`. `ValkeyError`, `OSError`, `TimeoutError` → `worker_unavailable`. Always close the pubsub and the client. Read the server and patterns before the round trip.

### `frontend/src/lib/logs/listing.ts`

```ts
import { apiFetch } from "@/lib/api";

export type UnitState = "running" | "failed" | "active" | "inactive" | "activating" | "deactivating" | "reloading" | "unknown";
export type ListedUnit = { unit: string; description: string; state: UnitState };
export type ListingStatus = "ok" | "host_key_not_pinned" | "host_key_changed" | "unreachable" | "key_refused" | "ssh_error"
  | "timeout" | "not_available" | "failed" | "worker_unavailable";
export type UnitsListing = { status: ListingStatus; units: ListedUnit[]; truncated: boolean };
export type FilesListing = { status: ListingStatus; files: string[]; truncated: boolean };
export const MAX_UNITS = 1000;
export const MAX_FILES = 500;

export function readUnits(serverId: string): Promise<UnitsListing> { return apiFetch(`/servers/${serverId}/log-units`); }
export function readFiles(serverId: string): Promise<FilesListing> { return apiFetch(`/servers/${serverId}/log-files`); }

/**
 * The items whose texts hold the query, without regard to case: those whose name (the first text) starts with it
 * first, then by name. An empty query keeps every item, by name.
 */
export function narrow<T>(items: T[], query: string, texts: (item: T) => string[]): T[]
```

### `frontend/src/lib/auth/messages.ts`

```ts
export const LISTING_REASONS: Record<Exclude<ListingStatus, "ok">, string> = {
  host_key_not_pinned: "The server's host key is not pinned yet.",
  host_key_changed: "The server's host key has changed. An Admin must review it.",
  unreachable: "The server is not answering.",
  key_refused: "The server refused the platform's key.",
  ssh_error: "The SSH connection failed.",
  timeout: "The server took too long to list them.",
  not_available: "The server lacks systemctl or timeout, so nothing can be listed.",
  failed: "The server could not list them.",
  worker_unavailable: "The logs worker is not answering.",
};
/** The words for a listing that failed; an unknown status reads as failed. */
export function listingText(status: string): string
```

### `frontend/src/components/logs/pick-list.tsx`

```ts
export const MAX_ROWS = 200;
export type PickRow = { value: string; detail?: string; badge?: ReactNode; disabled?: boolean; note?: string };
type Props = {
  id: string;                // the field's id; the list is `${id}-list`, a row `${id}-row-${index}`
  label: string;             // the field's label
  placeholder: string;
  value: string;
  onChange: (value: string) => void; // typing and picking both call it
  invalid: boolean;
  rows: PickRow[] | null;    // already narrowed; null: no list (reading or failed), the field alone
  status: ReactNode;         // the line under the list (count, reading, failure)
};
export function PickList(props: Props)
```

- The `Input` has `role="combobox"`, `aria-autocomplete="list"`, `aria-expanded={rows !== null && rows.length > 0}`, `aria-controls={`${id}-list`}`, `aria-activedescendant` of the active row, `maxLength={255}`, `className="font-mono"`.
- The `ul role="listbox"` (`max-h-56 overflow-y-auto`, labelled by the label) draws at most `MAX_ROWS` rows. Each `li role="option"` has `aria-selected={row.value === value}` (the row that equals the field is marked, also with a check icon), `aria-disabled` when disabled, and shows the value (mono) with the matched part in `<mark>`, the detail (muted, its match marked too), the badge, the note.
- Pointer: `onMouseDown` preventDefault (the field keeps focus), click picks unless disabled. ArrowDown/ArrowUp move the active row (clamped, starting at the first on ArrowDown), Enter on an enabled active row picks it and `preventDefault`s; typing resets the active row.
- Past `MAX_ROWS`: a line "Showing 200 of {n} matches. Type more to narrow them." below the list, before `status`.

## Steps

### 1. ssh: run_command runs a bounded argv on a channel of its own

See the step detail.

### 2. logs: the listing commands and parsers

See the step detail.

### 3. logs: the list request and its answers on Valkey

See the step detail.

### 4. logs worker: the Lister answers list requests

See the step detail.

### 5. logs worker: the hub passes list requests to the Lister

See the step detail.

### 6. logs: the log-units and log-files routes

See the step detail.

### 7. logs: the listing through the stack, and its documentation

See the step detail.

### 8. frontend: the listing client, narrowing and reason words

See the step detail.

### 9. frontend: PickList, the searchable list under a field

See the step detail.

### 10. frontend: the Unit field lists the server's services

See the step detail.

### 11. frontend: the Path field lists the files that match the patterns

See the step detail.

(Each step's detail, in the `steps` array, is the full text of that step: files, tests, commands, acceptance and commit message.)

## Final verification

From `backend/`:
- `megoocolab-runner services run test -- uv run pytest`
- `megoocolab-runner services run image -- uv run pytest -m docker`
- `megoocolab-runner services run stack -- uv run pytest -m stack`
- from the root: `make test-security`

From `frontend/`:
- `npx tsc --noEmit`, `npx eslint src`, `npm test`
- `megoocolab-runner services run web -- npm run test:image`

Manually in a dev stack (`make up STACK=dev`, fake server registered at `fake-server:22`): open Logs → Add source, choose the fake server: Journal lists cron, nginx (failed), ssh and systemd-tmpfiles-clean; File lists the readable files under the group's patterns; a typed unit or path that is not listed still adds.
