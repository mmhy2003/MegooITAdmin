# MITA-37 plan: the Processes tab, with actions

## Goal

A person with View processes opens a Linux server's **Processes** tab and sees its live process table. Each process is labelled with its systemd unit or container, and a details panel shows one process. A person with Manage processes can end, kill, signal or re-prioritise one process. Every action goes through a confirmation, a start-time check, the protected processes and an audit event.

## Architecture

- **Server side.** `feed.sh` is a read-only loop sent to `sh -s 2`. It prints one sample every 2 seconds. `megoo-ctl` 2 adds `ports`, `files`, `signal` and `priority`; the last two check the start time as root.
- **Shared Python package (`backend/app/processes/`).** It parses samples, derives labels and applies the protected rules.
- **Worker.** A `ProcessHub` inside the logs worker shares the logs hub's `Links`, run id and alive message. It keeps one `RunningFeed` per watched server, publishes changes on `processes:feed:<server id>`, and answers details requests.
- **Backend.** `WS /api/ws/processes` follows the logs socket: handshake, View processes check, rechecks, idle watch, audit pair. HTTP routes run the actions and edit the protected names.
- **Frontend.** `frontend/src/lib/processes/` holds the socket, the store outside React and the pure view logic. `frontend/src/components/servers/processes/` draws the tab, table, panel, row menu and dialogs.

## Conventions every step follows

- Work on the branch `megoo/MITA-37-p2-06-process-manager-processes-tab`. Do not create another branch, and do not push.
- **Test first.** Write the test, run it, and watch it fail for the reason given. Then implement, and run it again until it passes.
- **BT `<paths>`** means, from `backend/`: `megoocolab-runner services run test -- uv run pytest <paths>`. The backend has no linter: keep lines at 120 columns by hand.
- **FT `<paths>`** means, from `frontend/`: `npx vitest run <paths>`. Every frontend step also runs `npx tsc --noEmit` and `npx eslint <changed files>`.
- **Commits.** Subject `type(area): sentence`. The body says why. The last line is `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Commit only the step's files, one commit per step. Never commit `.megoocolab/`, the plan or the design, and add no `docs/superpowers` files.
- **Backend style.**
  - Module docstrings and style follow `app/logs/allowlist.py` and `app/logs/worker/hub.py`.
  - A route calls `record()` last in its transaction. A refusal uses `record_alone()`.
  - `backend/tests/` has no `__init__.py`, so test basenames must be unique. New tests live in `backend/tests/processes/` and are named `test_process_*.py`.
  - There is no shared valkey fixture: define one per file as `tests/logs/test_log_lister.py` does.
  - Useful helpers:
    - `tests/auth_helpers.py`: `make_group`, `make_server`, `add_grant`, `signed_in`, `events`, `pin_host_key`.
    - `tests/collector_helpers.py`: `pinned_server(fake_server, name)`, `eventually`.
    - `tests/fake_server.py`: `ctl`, `exec`, `sign_ins`, `loops`, `processes`.
    - `tests/socket_helpers.py`: `serving`, `connect`, `close_code`.
    - `tests/logs_helpers.py`: `receive`, `receive_type`.
    - Fixtures: `logs_sessions`, `fake_server`, `clock`, `api`, `clean_auth`.
- **Frontend style.**
  - Client components start with `"use client"`.
  - Mock the API with `vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), apiFetch: vi.fn() }))` and `vi.mock("@/lib/auth/navigate")`, as `src/components/logs/__tests__/server-logs-tab.test.tsx` does.
  - Stub `requestAnimationFrame` to call back at once. Use `installFakeWebSocket` from `@/__tests__/helpers/fake-websocket` and `mockElementSize` from `@/__tests__/helpers/element-size`.
  - Colours come only from theme classes (`text-destructive`, `text-muted-foreground`, …). Nothing touches `localStorage`, `sessionStorage` or `document.cookie`. Text is plain sentences in sentence case.

## Plan decisions (gaps the design left to the plan)

- **D1. Total memory.** `watching` carries `memory_total` (bytes) so the RSS % column can be computed. `changes` also carries `truncated`. These are additive fields of the design's messages.
- **D2. Socket and worker.** The socket assembles `watching`. The worker answers with the table; the socket adds `server_id` and `require_reason`, which it reads as the API role. The logs role therefore needs no grant on `server_groups`.
- **D3. Audit action names.** They live in `backend/app/processes/audit.py`, because the design's `actions.py` is the action logic.
- **D4. Kernel threads.** A process is a kernel thread when `pid == 2 or ppid == 2`, the children of kthreadd. This avoids bitwise flags in awk. One function, `parse.kernel_of(pid, ppid)`, is used by the feed and by the action route.
- **D5. Exit codes of `megoo-ctl signal|priority`.**

  | Exit | Becomes |
  |---|---|
  | 0 | sent |
  | 3 | `process_gone` |
  | 1 or 2 | `denied` (sudo or megoo-ctl refused) |
  | anything else | `failed` |

  The route's own check before the call gives `pid_reused` when the start time differs.
- **D6. Details when data is missing.** `details.ports` is `null` when `ss` is missing or megoo-ctl is version 1. `details.files` is `null` on version 1. The browser knows `ctl` from `watching`, so it can tell the two cases apart.

## File map

| File | Change | Responsibility |
|---|---|---|
| `backend/app/ssh/megoo-setup.sh` | modify | megoo-ctl 2 |
| `tools/fake-server/Dockerfile` | modify | adds `iproute2` |
| `tools/fake-server/docker-compose.test.yml`, `docker-compose.stack.yml` | modify | `cgroup: host` |
| `docs/server-setup.md`, `README.md`, `.env.example`, `docker-compose.yml` | modify | megoo-ctl 2 calls, the feed, the setting, the audit actions |
| `backend/app/processes/__init__.py` | new | package |
| `backend/app/processes/feed.sh` | new | the read-only loop |
| `backend/app/processes/target.sh` | new | reads one process for an action |
| `backend/app/processes/parse.py` | new | sample → rows, CPU, `kernel_of`, `parse_target` |
| `backend/app/processes/labels.py` | new | cgroup path → label |
| `backend/app/processes/protection.py` | new | the protected rules |
| `backend/app/processes/audit.py` | new | audit action names |
| `backend/app/processes/models.py` | new | `ProtectedProcessName` |
| `backend/migrations/versions/0018_protected_process_names.py` | new | table and grants |
| `backend/app/processes/schemas.py` | new | HTTP shapes |
| `backend/app/processes/protected.py`, `protected_router.py` | new | protected-names service and routes |
| `backend/app/processes/protocol.py` | new | Valkey messages |
| `backend/app/processes/worker/__init__.py`, `feed.py`, `hub.py`, `details.py` | new | `RunningFeed`, `ProcessHub`, details |
| `backend/app/logs/worker/__main__.py` | modify | starts the `ProcessHub` beside the logs `Hub` |
| `backend/app/processes/socket.py` | new | `WS /api/ws/processes` |
| `backend/app/processes/actions.py`, `actions_router.py` | new | signal and priority |
| `backend/app/inventory/servers.py`, `server_schemas.py` | modify | `can_view_processes`, `can_manage_processes` |
| `backend/app/core/config.py` | modify | `process_view_idle_minutes` |
| `backend/app/main.py`, `backend/app/models.py` | modify | registration |
| `backend/tests/processes/*` | new | tests |
| `backend/tests/security/test_process_actions.py` | new | security suite |
| `backend/tests/security/test_socket_coverage.py`, `test_db_privileges.py`, `test_server_setup.py` | modify | registries and megoo-ctl 2 |
| `backend/tests/test_stack.py` | modify | the "done when" test |
| `frontend/src/lib/servers.ts`, `src/components/dashboard/__tests__/fixtures.ts` | modify | the two server flags |
| `frontend/src/lib/processes/format.ts`, `view.ts`, `socket.ts`, `store.ts`, `actions.ts`, `protected.ts` | new | logic |
| `frontend/src/components/servers/processes/processes-tab.tsx`, `process-toolbar.tsx`, `process-table.tsx`, `process-details.tsx`, `row-menu.tsx`, `action-dialog.tsx` | new | UI |
| `frontend/src/components/settings/protected-names-dialog.tsx` | new | protected names |
| `frontend/src/components/servers/server-page.tsx`, `settings/groups-page.tsx`, `settings/session-policy-dialog.tsx` | modify | tab, Settings button, hint |
| `frontend/src/__tests__/helpers/element-size.ts` | modify | also sizes `[data-virtual-scroll]` |

## Contracts

### C1. megoo-ctl 2 (`megoo-setup.sh`, `CTL_VERSION=2`)

| Call | Validation | Runs | Exit |
|---|---|---|---|
| `ports` | no arguments | `exec ss -H -tlnp` | ss's own; 127 when missing |
| `files <pid>` | `case ''\|*[!0-9]*\|0*` refused; at most 10 digits (PID 1 allowed) | `[ -d /proc/$p/fd ] \|\| exit 3`, then `ls -A /proc/$p/fd \| wc -l` | 0, or 3 when gone |
| `signal <TERM\|KILL\|HUP\|STOP\|CONT> <pid> <start>` | exactly 3 arguments; `pid` helper (above 1); start is digits, at most 20 | `startof` check, then `kill -s "$sig" "$p"` | 0 / 3 / kill's own |
| `priority <-20..19> <pid> <start>` | exactly 3 arguments; same priority pattern as the old `renice` | `startof` check, then `exec renice -n "$n" -p "$p"` | 0 / 3 / renice's own |

- **The `startof` helper.** It reads `/proc/$p/stat` and prints field 22, counted after the last `)`: `sed 's/^.*) //'`, then field 20 of the rest. When the file is gone or the value differs from `$start`, it exits 3 with `megoo-ctl: process $p is gone or changed` on stderr.
- **Removed calls.** `kill` and `renice` are removed, so they fall through to `unknown call`, exit 2.

### C2. `feed.sh` output

Every 2 seconds the loop prints one sample, with tab-separated fields:

```
#H  <hz> <uptime seconds, e.g. 12345.67> <btime> <mem_total_kB> <hidden 0|1>
P   <pid> <ppid> <state> <threads> <nice> <ticks utime+stime> <start> <rss_kB> <user> <cgroup> <name> <cmdline>
…   (at most 5001 P lines)
#E  <count of processes seen>
```

- **No `ps`.** If `ps` is missing, the loop prints the single line `#S\tnot_available` and exits 0.
- **Commands per sample.** One awk over `/proc/[0-9]*/stat` gives pid, ppid, state, ticks, start and the name between the parentheses. One awk over `/proc/[0-9]*/cgroup` uses `FILENAME` for the PID and picks a path: the `0::` line, else `name=systemd`, else the first. One call, `ps -e -ww -o pid=,user:32=,rss=,nlwp=,ni=,args=`, gives the rest. A last awk joins the three by PID. Nothing is run once per process.
- **Hidden processes.** `hidden` is 1 when `/proc/mounts` shows `hidepid=1|2|invisible|noaccess` for `/proc`.
- **The loop.** It ends when its output closes: `|| exit 0`, as `collector/script.sh` does. It writes nothing and needs no privilege. The interval is checked as in `collector/script.sh`.

### C3. Python shapes (`backend/app/processes/`)

```python
# parse.py
MAX_PROCESSES = 5000; MAX_CMDLINE = 4096
def kernel_of(pid: int, ppid: int) -> bool
@dataclass(frozen=True) class Header: hz: int; uptime: float; btime: int; mem_total: int  # bytes; hidden: bool
@dataclass(frozen=True) class Raw: pid; ppid; state; threads; nice; ticks; start; rss  # bytes; user; cgroup; name; cmdline
@dataclass(frozen=True) class Sample: header: Header; procs: list[Raw]; truncated: bool
class Samples:  # feed(chunk: bytes) -> list[Sample | str]; a str is "not_available" or "broken"
def rows(previous: Sample | None, sample: Sample, label: Callable[[str], dict | None],
         protect: Callable[[Raw], str | None]) -> dict[tuple[int, int], dict]   # key (pid, start) -> row dict
def diff(old: dict[key, dict], new: dict[key, dict]) -> tuple[list[dict], list[dict]]  # changed (pid, start + changed fields; whole row when new), gone [{pid, start}]
def parse_target(output: bytes) -> Target | None  # from target.sh: pid, ppid, start, name, user
# labels.py
def label_of(cgroup: str, containers: Mapping[str, str]) -> dict | None   # {"kind": "container"|"unit", "name": str}
# protection.py
def protection_of(*, pid: int, name: str, user: str, kernel: bool, platform_user: str, names: frozenset[str]) -> str | None
#   order: "pid_1", "kernel", "sshd" (== "sshd" or startswith "sshd-"), "platform", "group"; else None
```

**A row (JSON).** The fields are `pid`, `start`, `started_at` (ISO UTC: `btime + start/hz`), `ppid`, `name`, `user`, `state`, `threads`, `nice`, `cpu`, `rss`, `kernel`, `cgroup`, `label`, `cmdline`, `protected`.

- `cpu` is `null` in a process's first sample. Otherwise it is `(Δticks/hz)/Δuptime*100`, rounded to one decimal; 100 is one core.
- `name` and `user` are cleaned of control characters and cut at 255.
- `cmdline` is cut at 4,096.

**Parsing rules.**

- A sample with more than 5,000 processes keeps 5,000 and sets `truncated`.
- A sample that does not parse is `"broken"`. Three broken samples in a row end the feed with `failed`.

### C4. Valkey (`protocol.py`)

- **Channels.** `REQUESTS = "processes:requests"`. `viewer_channel(socket_id) = "processes:viewer:<id>"`. `feed_channel(server_id) = "processes:feed:<uuid>"`. Alive is the logs worker's `app.logs.protocol.WORKER` with `Alive`.
- **Requests** (discriminated on `type`):
  - `WatchRequest{type:"watch", socket_id, request_id, server_id}`
  - `DetailsRequest{type:"details", socket_id, request_id, server_id, pid, start}`
- **Sent to one viewer:**
  - `Table{type:"table", request_id, run_id, time, ctl, hidden, truncated, memory_total, processes}`
  - `Refused{type:"refused", request_id, reason}`
  - `Details{type:"details", request_id, pid, start, ports: list[{address, port}] | None, files: int | None, read_at}`
  - `DetailsFailed{type:"details_failed", request_id, pid, start, reason}`
- **Published on the feed channel:**
  - `Changes{type:"changes", time, changed, gone, truncated}`
  - `Ended{type:"ended", reason}`
- **Refusal and end reasons:**
  - Refusals: `not_found`, `not_an_ssh_server`, `host_key_not_pinned`, `host_key_changed`.
  - Ends: `not_available`, `failed`, `unreachable`, `key_refused`, `ssh_error`, `timeout`, `host_key_changed`, `not_found`.
  - Details failures: `process_gone`, `not_watching`, the SSH reasons, `timeout`, `failed`.

### C5. Browser socket (`WS /api/ws/processes`)

- **Browser to backend.** `{"type":"watch","server_id"}`, `{"type":"hold"}`, `{"type":"active"}`, `{"type":"details","pid","start"}`. Each message is at most 1 kB.
- **Backend to browser:**
  - `watching{server_id, time, ctl, hidden, require_reason, truncated, memory_total, processes}`
  - `changes{time, changed, gone, truncated}`
  - `details{pid, start, ports, files, read_at}` and `details_failed{pid, start, reason}`
  - `refused{reason}`, `stopped{reason}`, `error{detail:"invalid_message"}`
- **Reasons.**
  - `refused`: `not_found`, `forbidden`, the worker's refusals, `worker_unavailable`.
  - `stopped`: the worker's end reasons, `idle`, `forbidden`, `not_found`, `worker_unavailable`, `worker_restarted`.
- **Close codes.** 4401 when not signed in. 1013 for a slow reader (queue of 1,000). 1011 when Valkey fails or an audit event fails. A foreign Origin gets 403.
- **Audit pair.** `processes.view_opened` is recorded at the first accepted `watch` of a server on this socket. `processes.view_closed` has the detail `{duration_seconds, watched_seconds, reason}` and is recorded when the socket closes (`left` or `signed_out`), when another server is watched (`left`), or when a recheck finds a lost right (`forbidden` or `not_found`). `hold`, idle and a later `watch` of the same server add no events.

### C6. HTTP

```
POST /api/servers/{server_id}/processes/{pid}/signal    {start: int, signal: "TERM"|"KILL"|"HUP"|"STOP"|"CONT", reason: str|null ≤500}
POST /api/servers/{server_id}/processes/{pid}/priority  {start: int, priority: -20..19, reason: str|null ≤500}
  → 200 {name, pid, at}   409 {detail: process_gone|pid_reused|protected|reason_required|ctl_out_of_date|denied|failed|<ssh reason>}
  guard: require_grant(Permission.MANAGE_PROCESSES, group=group_of_server); audited(processes.signal_sent | processes.priority_changed)
GET    /api/server-groups/{group_id}/protected-processes        → {can_manage, names: [{id, name, created_at}]}   require_group_visible()
POST   /api/server-groups/{group_id}/protected-processes {name} → 201 {id, name, created_at}  require_group_admin(); 409 too_many_names | name_exists
DELETE /api/server-groups/{group_id}/protected-processes/{name_id} → 204                     require_group_admin()
```

**Audit actions (`processes/audit.py`):**

- `PROCESSES_VIEW_OPENED = "processes.view_opened"`, `PROCESSES_VIEW_CLOSED`, `PROCESSES_SIGNAL_SENT`, `PROCESSES_PRIORITY_CHANGED`
- `PROTECTED_NAME_ADDED = "protected_processes.name_added"`, `PROTECTED_NAME_REMOVED`

**Action event.**

- Target: `Target(type="server", id, name)`.
- `context={"server_group_id"}`.
- `reason=body.reason`.
- `result_detail={"pid","start","name","user","signal"|"priority","result"}`.
- The `result` is `"sent"` or the refusal. Name and user are `null` when the refusal comes before the process is read.
- No command line, ever.

### C7. Frontend types (`src/lib/processes/socket.ts`)

```ts
export type ProcessLabel = { kind: "container" | "unit"; name: string };
export type Protection = "pid_1" | "kernel" | "sshd" | "platform" | "group";
export type ProcessRow = { pid: number; start: number; started_at: string; ppid: number; name: string; user: string;
  state: string; threads: number; nice: number; cpu: number | null; rss: number; kernel: boolean; cgroup: string;
  label: ProcessLabel | null; cmdline: string; protected: Protection | null };
export type Port = { address: string; port: number };
export type ServerMessage = { type: "watching"; server_id: string; time: string; ctl: number | null; hidden: boolean;
    require_reason: boolean; truncated: boolean; memory_total: number; processes: ProcessRow[] }
  | { type: "changes"; time: string; changed: (Partial<ProcessRow> & { pid: number; start: number })[];
      gone: { pid: number; start: number }[]; truncated: boolean }
  | { type: "details"; pid: number; start: number; ports: Port[] | null; files: number | null; read_at: string }
  | { type: "details_failed"; pid: number; start: number; reason: string }
  | { type: "refused" | "stopped"; reason: string } | { type: "error"; detail: string };
export type ProcessSocketStatus = "connecting" | "live" | "reconnecting" | "closed";
export class ProcessSocket { constructor(o: { serverId: string; onMessage; onStatus; now?: () => number });
  watch(): void; hold(): void; details(pid: number, start: number): void; active(): void; close(): void }
```

```ts
// view.ts
export type SortKey = "pid"|"name"|"user"|"label"|"cpu"|"rss"|"state"|"threads"|"started"|"cmdline";
export type ViewState = { sort: SortKey; dir: "asc" | "desc"; q: string; tree: boolean; kernel: boolean };
export const DEFAULT_VIEW: ViewState = { sort: "cpu", dir: "desc", q: "", tree: false, kernel: false };
export function viewFrom(params: URLSearchParams): ViewState;   export function queryOf(view: ViewState): string; // defaults left out
export type ViewRow = { row: ProcessRow; depth: number; ancestorOnly: boolean };
export function visibleRows(rows: ProcessRow[], view: ViewState): ViewRow[];
export function keyOf(r: { pid: number; start: number }): string; // `${pid}:${start}`
export function parentChain(rows: ProcessRow[], row: ProcessRow): ProcessRow[]; // nearest parent first, stops at a missing one or a loop
// store.ts
export type ProcessSnapshot = { version: number; socket: ProcessSocketStatus; rows: ProcessRow[]; time: string | null;
  ctl: number | null; hidden: boolean; requireReason: boolean; truncated: boolean; memoryTotal: number; paused: boolean;
  stopped: string | null; refused: string | null; ended: Record<string, ProcessRow>; details: Record<string, DetailsState> };
export type DetailsState = { state: "loading" } | { state: "ok"; ports: Port[] | null; files: number | null; readAt: string }
  | { state: "failed"; reason: string };
export class ProcessStore { constructor(o?: { frame?: (cb: () => void) => void }); handle(m: ServerMessage): void;
  socketStatus(s: ProcessSocketStatus): void; pause(): void; resume(): void; askDetails(pid: number, start: number): void;
  subscribe(l: () => void): () => void; snapshot(): ProcessSnapshot; dispose(): void }
```

## Steps

### 1. megoo-ctl version 2 with start-checked signal and priority

**Files**

- Modify:
  - `backend/app/ssh/megoo-setup.sh`
  - `backend/tests/security/test_server_setup.py`
  - `backend/tests/ssh/test_setup_bundle.py`
  - `backend/tests/inventory/test_connection_test.py`
  - `tools/fake-server/Dockerfile`
  - `docs/server-setup.md`

**Tests first**

- In `test_setup_bundle.py`, rename the test to `test_the_script_installs_megoo_ctl_version_2` and assert `== 2`.
- In `test_server_setup.py`:
  - Assert `"megoo-ctl 2\n"`.
  - Add `ALLOWED` cases that reach a stub tool. `ports` cannot use the tool log because `ss` is real, so test it on its own.
  - Add to `REFUSED`:
    - `["kill","TERM","1234"]` and `["renice","5","1234"]`
    - `["signal","INT","1234","1"]`, `["signal","TERM","1","5"]`, `["signal","TERM","12"]`, `["signal","TERM","12","x"]`, `["signal","TERM","12","1","2"]`
    - `["priority","99","1234","1"]`, `["priority","5","1","1"]`
    - `["files","1;id"]`, `["files"]`, `["ports","x"]`
  - Replace `test_kill_and_renice_act_on_a_real_process` with:
    - `test_signal_and_priority_act_on_a_real_process`: start `setsid sleep 300` and read its start time with `awk '{sub(/^.*\) /,""); print $20}' /proc/<pid>/stat`. Then `priority 5` sets ni 5, `STOP` leaves the state at `T`, `CONT` resumes it, and `TERM` ends it.
    - `test_a_wrong_start_time_exits_3_and_leaves_the_process_alone`, for both `signal` and `priority` with `start+1`.
    - `test_a_gone_process_exits_3`.
    - `test_files_counts_the_open_files_of_any_process`: works for PID 1 (sshd, root) and gives a positive integer.
    - `test_ports_lists_the_listening_sockets_with_their_owner`: sshd's port 22 with `users:(("sshd",pid=1`.
- In `test_connection_test.py:95`, change the monkeypatched version `2` to `3`.
- Run BT `tests/security/test_server_setup.py tests/ssh/test_setup_bundle.py tests/inventory/test_connection_test.py`. It must fail on the version and the new calls.

**Implement**

- Implement C1 in the quoted heredoc of `ctl_text()`. Add a `startof` helper and a `start()` validator beside `pid()`, and set `CTL_VERSION=2`. Do not touch any other call.
- Add `iproute2` to the Dockerfile's apt line.
- In `docs/server-setup.md`:
  - In the calls table, replace the `kill`/`renice` rows with C1's four rows.
  - Change the version sentences (lines ~56, 62, 220, 248) to say version 2.
  - Add one sentence: servers set up before this release must run the setup script again to get actions, open ports and open files.

**Pass:** run the same BT again.

**Commit:** `feat(ssh): megoo-ctl 2 checks the start time before a signal or a priority`

### 2. Labels and protected rules as pure functions

**Files**

- Create:
  - `backend/app/processes/__init__.py` (a docstring only)
  - `labels.py`
  - `protection.py`
  - `backend/tests/processes/test_process_labels.py`
  - `backend/tests/processes/test_process_protection.py`

**Tests first.** Each fixture is a cgroup path.

- **Containers:**
  - `/system.slice/docker-<64 hex>.scope` is a container. With `{id: "web"}` it is named `web`; without it, by the first 12 hex characters.
  - `/docker/<id>` (cgroup v1) is a container.
  - `/machine.slice/libpod-<id>.scope` (Podman) and `/kubepods.slice/kubepods-burstable.slice/.../cri-containerd-<id>.scope` give a 12-character id.
  - `/kubepods/burstable/pod…/crio-<id>` is a container.
- **Units:**
  - `/system.slice/nginx.service` is the unit `nginx.service`.
  - `/user.slice/user-1000.slice/session-3.scope` is the unit `session-3.scope`.
  - `/system.slice/docker.service` is the unit `docker.service`.
- **No label:** `/` and the empty string give `None`.
- **The deepest segment wins:** `/system.slice/foo.service/bar.scope` gives `bar.scope`.

For protection, each rule in C3 gets a test, in order:

- PID 1 wins over a group name.
- A kernel thread is protected.
- `sshd` and `sshd-session` are protected; `sshdx` is not.
- The platform user is protected.
- A group name matches exactly: `postgres` protects `postgres` but not `postgresql`.
- Otherwise the result is `None`.

Run BT `tests/processes/test_process_labels.py tests/processes/test_process_protection.py`. It fails because the modules are missing.

**Implement.** Use `labels.label_of(cgroup, containers)` and `protection.protection_of(...)` exactly as in C3. Container ids match `[0-9a-f]{12,64}`.

**Pass:** run the same BT again.

**Commit:** `feat(processes): label a process by its cgroup and tell protected ones`

### 3. The feed script and its parser

**Files**

- Create:
  - `backend/app/processes/feed.sh`
  - `backend/app/processes/parse.py`
  - `backend/tests/processes/test_process_parse.py` (pure)
  - `backend/tests/processes/test_process_feed_script.py` (fake server)
- Modify:
  - `tools/fake-server/docker-compose.test.yml` and `docker-compose.stack.yml`: add `cgroup: host` to `fake-server`, with a comment that its processes then show their container's cgroup path.

**Tests first**

Pure tests (`test_process_parse.py`):

- The header and P lines of C2 give a `Sample`.
- `#S\tnot_available` gives `"not_available"`.
- A sample without `#E`, with a bad number or with a short line gives `"broken"`.
- A sample split across two chunks parses once.
- 5,001 P lines keep 5,000 and set `truncated`.
- A command line of 5,000 characters is cut to 4,096.
- Control characters are stripped from name and user.
- `rows()`: CPU is `null` in the first sample and is `(Δticks/hz)/Δuptime*100` in the next. With hz 100, 50 ticks in 2 s gives 25.0. `started_at` is `btime + start/hz`.
- `diff()` returns only the changed fields with `pid` and `start`, the whole row for a new key, and `gone` for a missing one. A reused PID with a new start time is one gone row and one new row.
- `kernel_of(2, 0)` and `kernel_of(50, 2)` are true; `kernel_of(50, 1)` is false.
- `parse_target()` handles a name with a space and a `)` inside it.

Fake-server tests (`test_process_feed_script.py`): sign in with `pinned_server` and `open_connection`, then run `client.script_output(conn, script, 2)`.

- `test_a_sample_lists_sshd_as_pid_1_with_its_fields`.
- `test_a_process_that_appears_and_ends`: start `setsid sleep 30` through `fake_server.exec`, see it in a sample, kill it, and see it missing from a later one.
- `test_every_process_has_a_cgroup_path`: a non-empty cgroup path that is not `/`.
- `test_the_loop_ends_when_its_channel_closes`: after leaving the context, `eventually(lambda: fake_server.loops() == 0)`.
- `test_no_command_runs_per_process`: read the script text and assert it contains no `while read`, and that `ps` appears once.

Run BT `tests/processes/test_process_parse.py tests/processes/test_process_feed_script.py`.

**Implement:** C2 and C3's `parse.py`. Load the script with `Path(__file__).with_name("feed.sh").read_bytes()` as `FEED_SCRIPT`.

**Pass:** run the same BT again.

**Commit:** `feat(processes): a read-only feed of the process table`

### 4. Protected names: table, routes and audit

**Files**

- Create:
  - `backend/app/processes/audit.py` (C6 names)
  - `models.py`
  - `schemas.py` (`NameIn`, `NameOut`, `ProtectedOut`)
  - `protected.py`
  - `protected_router.py`
  - `backend/migrations/versions/0018_protected_process_names.py`
  - `backend/tests/processes/test_process_protected_api.py`
- Modify:
  - `backend/app/models.py`
  - `backend/app/main.py` (include the router beside the log allowlist router)
  - `backend/tests/security/test_db_privileges.py`
  - `backend/tests/security/test_permission_coverage.py`
  - `backend/tests/security/test_audit_coverage.py`

**Model.** Copy `LogFileAllowlist` and name the constraints explicitly:

- `protected_process_names_pkey`
- `…_server_group_id_fkey` (CASCADE)
- unique `protected_process_names_server_group_id_name_key`
- check `char_length(name) BETWEEN 1 AND 15`

**Migration.**

- Copy 0013's style: revision `0018`, down revision `0017`.
- `GRANT SELECT, INSERT, DELETE … TO megooitadmin_api`.
- `GRANT SELECT … TO megooitadmin_logs`.
- The downgrade drops the table.

**Schemas.** `NameIn.name` is stripped. It must be 1 to 15 characters, with no whitespace or control characters, and no `/`.

**Service.** Copy `app/logs/allowlist.py`:

- `MAX_NAMES = 50`.
- A full group gives 409 `too_many_names`.
- `flush_unique` turns a duplicate into 409 `name_exists`.
- Events come from `auth_event(... target=Target(type="server_group"…), change={"name":{"before","after"}}, detail={"name_id"})`.
- `names_of(session, group_ids) -> dict[UUID, frozenset[str]]` is used by the worker and the action route.

**Routes.** As in C6, mirroring `app/logs/router.py`.

**Tests first**

- API (`test_process_protected_api.py`):
  - The list starts empty.
  - An Admin adds `postgres` (201, one `protected_processes.name_added` event).
  - An Operator gets 403, and a person outside the group gets 404.
  - A 16-character name and `a b` give 422.
  - A duplicate gives 409 `name_exists`.
  - The 51st name gives 409 `too_many_names`.
  - Removing a name gives 204 and a `name_removed` event.
  - An Operator's GET gives `can_manage` false.
- In `test_db_privileges.py`, add `"protected_process_names": frozenset({"SELECT","INSERT","DELETE"})` to `API_GRANTS` and `SELECT` to `LOGS_GRANTS`.
- Add a pin test like `test_the_log_allowlist_routes_need_a_visible_group_or_an_admin`.
- Add a pin test of the declared actions, like `test_the_desktop_account_and_drive_routes_declare_their_events`.

**Run**

- BT `tests/processes/test_process_protected_api.py tests/security/test_db_privileges.py tests/security/test_permission_coverage.py tests/security/test_audit_coverage.py tests/test_migrations.py`.
- From `backend/`: `megoocolab-runner services run migrate -- sh -c 'uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head'`.

**Commit:** `feat(processes): each group keeps a list of protected process names`

### 5. RunningFeed: one server's feed in the worker

**Files**

- Create:
  - `backend/app/processes/protocol.py` (C4)
  - `backend/app/processes/worker/__init__.py`
  - `backend/app/processes/worker/feed.py`
  - `backend/tests/processes/test_process_protocol.py`
  - `backend/tests/processes/test_process_running_feed.py`

**The `RunningFeed` class**

```python
class RunningFeed:
    def __init__(self, server: Server, *, links: Links, valkey: Valkey, names: frozenset[str],
                 containers: Mapping[str, str], interval: int = 2): ...
    server_id: UUID; zero_since: float | None
    def start(self, on_end: Callable[["RunningFeed"], None]) -> None
    def table(self) -> Table   # current rows, time, ctl, hidden, truncated, memory_total (request_id/run_id filled by the hub)
    def refresh(self, names: frozenset[str], containers: Mapping[str, str]) -> None  # labels and locks on the next sample
    async def ready(self) -> None   # returns after the first sample, or after the end
    async def stop(self) -> None    # closes the channel, waits
    async def end(self, reason: str) -> None  # publishes Ended, then stops
```

**What the task does**

1. It enters `links.use(server)`.
2. It reads `client.setup_of(conn).version` into `ctl`.
3. It runs `client.script_output(conn, FEED_SCRIPT, interval)` and feeds `parse.Samples`.
4. Each sample:
   - builds rows with `label_of` and `protection_of`, where `platform_user = server.connection_settings["username"]`;
   - diffs them against the current table;
   - replaces the table;
   - publishes `Changes` on `feed_channel` when anything changed or `truncated` flipped.

**How it ends**

- `ConnectionRefused` gives its detail, and `client.SshFailure` gives its reason.
- `"not_available"` ends the feed with that reason.
- Three `"broken"` samples in a row give `failed`.
- The output ending by itself gives `failed`.
- On every end, `Ended` is published and `on_end` is called.

**Tests first.** Use real Valkey and the fake server, with `pinned_server`.

- `test_the_first_table_holds_sshd_protected_as_pid_1`.
- `test_megoos_own_processes_are_locked_as_platform`: the feed's own `sh -s 2` row.
- `test_changes_are_published_on_the_feed_channel_every_2_seconds`: start a sleep, then see it in `changed`.
- `test_a_group_name_locks_on_refresh`: `refresh(frozenset({"sleep"}))`, after which the next changes give that row `protected: "group"`.
- `test_without_ps_the_feed_ends_not_available`: use `fake_server.hidden("/usr/bin/ps")`.
- `test_stop_leaves_no_loop_on_the_server`.
- `test_ctl_is_2_on_the_fake_server`.
- `test_process_protocol.py`: encode and decode round trips, and an unknown `type` is refused.

Run BT `tests/processes/test_process_protocol.py tests/processes/test_process_running_feed.py`.

**Commit:** `feat(processes): the worker runs one server's process feed`

### 6. ProcessHub inside the logs worker

**Files**

- Create:
  - `backend/app/processes/worker/hub.py`
  - `backend/tests/processes/test_process_hub.py`
- Modify:
  - `backend/app/logs/worker/__main__.py`
  - `backend/tests/logs/test_log_worker_main.py`

**The `ProcessHub` class**

```python
@dataclass(frozen=True) class Timings: count_every=1.0; close_after=5.0; recheck_every=30.0
class ProcessHub:
    def __init__(self, sessions, valkey, *, links: Links, run_id: str, timings=Timings(), details=None): ...
    running: dict[UUID, RunningFeed]
    async def run(self) -> None      # TaskGroup: _listen, _count, _recheck (no alive: the logs Hub says it)
    async def handle(self, request: WatchRequest) -> Table | Refused
    async def stop(self) -> None
```

**Behaviour.** Copy `app/logs/worker/hub.py`.

- `_check` reads `Server` and refuses with `not_found`, `not_an_ssh_server`, `host_key_not_pinned` or `host_key_changed`.
- On an open request it reads the group's names (`protected.names_of`) and the containers (`select Container.container_id, name where server_id`), and calls `refresh` on a running feed or starts a new one. It waits `await feed.ready()` (timeout 10 s) before answering `Table` on `viewer_channel`.
- `_count` uses `PUBSUB NUMSUB` on `feed_channel` and stops a feed `close_after` seconds after its last subscriber.
- `_recheck`, every 30 s:
  - ends a feed whose server is gone, with `not_found`;
  - calls `refresh(...)` on every feed with fresh names and containers.
- Requests that are `DetailsRequest` go to `details.submit(request)`. Step 7 adds that. Until then, log and skip them.

**Changes to `__main__.serve`**

```python
links = Links()
hub = Hub(SessionLocal, valkey, limits=..., links=links)
processes = ProcessHub(SessionLocal, valkey, links=links, run_id=hub.run_id)
```

- Run both tasks. Either one ending ends `serve` with its error, as now.
- `finally` stops both hubs.

**Tests first** (`test_process_hub.py`, real Valkey and the fake server, `FAST = Timings(count_every=0.1, close_after=0.5, recheck_every=0.5)`):

- `test_a_second_viewer_gets_the_table_without_a_second_feed_or_sign_in`: compare `fake_server.sign_ins()` and `loops()` before and after.
- `test_the_feed_stops_after_its_last_viewer`: unsubscribe, then `eventually(lambda: not hub.running)`.
- `test_an_unknown_server_is_refused_not_found`.
- `test_a_windows_server_is_refused`.
- `test_a_removed_server_ends_its_feed_not_found`.
- `test_a_feed_shares_the_connection_of_a_log_source`: a logs `Hub` and a `ProcessHub` with one `Links`, where a journal source plus a feed give one sign-in.
- In `test_log_worker_main.py`, add `test_serve_runs_the_process_hub_too`: publish a `WatchRequest` and get a `Table`.

Run BT `tests/processes/test_process_hub.py tests/logs/test_log_worker_main.py tests/logs/test_log_hub.py`.

**Commit:** `feat(processes): the logs worker serves process feeds`

### 7. Details: open ports and open files on request

**Files**

- Create:
  - `backend/app/processes/worker/details.py`
  - `backend/tests/processes/test_process_details.py`
- Modify:
  - `backend/app/processes/worker/hub.py`, to wire `details`.

**The `Details` class**

```python
class Details:
    def __init__(self, hub_feeds: Callable[[UUID], RunningFeed | None], valkey, links, *, timeout=10.0, slots=4): ...
    def submit(self, request: DetailsRequest) -> None   # answers in its own task
    async def stop(self) -> None
def ports_of(output: bytes, pid: int) -> list[dict]     # lines of `ss -H -tlnp` whose users hold `pid=<pid>,`; {address, port}, sorted, unique
```

**Rules**

- No running feed for the server gives `details_failed` `not_watching`.
- A `(pid, start)` that is not in the feed's table gives `process_gone`.
- `ctl < 2` gives `Details(ports=None, files=None)`.
- Otherwise, in `links.use(server)`, run `client.run_command(conn, ["sudo","-n",CTL,"ports"], timeout, max_output=1 MiB)` and `[... "files", str(pid)]`:
  - `ports` exiting 127 gives `ports=None`;
  - `files` exiting 3 gives `process_gone`;
  - any other non-zero exit gives `failed`;
  - SSH failures and timeouts give their reason.
- The answer goes on `viewer_channel(request.socket_id)` with `read_at`.

**Tests first**

- Pure tests of `ports_of`:
  - IPv4 `0.0.0.0:22`, IPv6 `[::]:22` and `*:80`;
  - two users on one line;
  - `pid=12` must not match `pid=123`.
- Fake-server tests:
  - `test_details_of_sshd_list_port_22_and_a_file_count`;
  - `test_details_of_an_unknown_start_is_process_gone`;
  - `test_details_without_a_feed_is_not_watching`;
  - `test_without_ss_ports_is_null_and_files_still_count` (`fake_server.hidden("/usr/bin/ss")`);
  - `test_ctl_1_gives_no_ports_and_no_files`: monkeypatch the feed's `ctl` to 1.

Run BT `tests/processes/test_process_details.py tests/processes/test_process_hub.py`.

**Commit:** `feat(processes): the worker reads open ports and open files of one process`

### 8. Server flags and the idle setting

**Files**

- Modify:
  - `backend/app/inventory/servers.py` (`_out`)
  - `backend/app/inventory/server_schemas.py` (`ServerOut`)
  - `backend/app/core/config.py`
  - `.env.example`
  - `docker-compose.yml` (backend env `PROCESS_VIEW_IDLE_MINUTES: ${PROCESS_VIEW_IDLE_MINUTES:-30}`)
  - `README.md`
  - `backend/tests/test_settings.py`
  - the server API tests in `backend/tests/inventory/` that assert `can_view_logs`. Find them with `rg -l can_view_logs backend/tests/inventory`.

**Implement**

- `can_view_processes=server.os == "linux" and access.allows(Permission.VIEW_PROCESSES, …)`. `can_manage_processes` is the same with `MANAGE_PROCESSES`. Each field in `ServerOut` gets a comment, as `can_view_logs` has.
- In `config.py`, add `process_view_idle_minutes: int = Field(default=30, ge=1)` with a comment.
- In `.env.example`, add a commented `#PROCESS_VIEW_IDLE_MINUTES=30` with a one-line explanation.
- In `README.md`, add one sentence beside `LOG_STREAM_IDLE_MINUTES`.

**Tests first**

- An Operator sees `can_view_processes` true and `can_manage_processes` false.
- An Admin sees both true.
- A Windows server gives both false.
- An Auditor gives both false.
- In `test_settings.py`, the default is 30 and `0` is refused.

Run BT on the touched inventory test files and `tests/test_settings.py`.

**Commit:** `feat(servers): a server says whether the person may view and manage its processes`

### 9. The processes socket

**Files**

- Create:
  - `backend/app/processes/socket.py`
  - `backend/tests/processes/test_process_socket.py`
  - `backend/tests/processes/test_process_socket_worker.py`
- Modify:
  - `backend/app/main.py`
  - `backend/tests/security/test_socket_coverage.py`, adding `"/api/ws/processes": "the live process table of one server"`.

**Implement C5.** Copy the structure of `app/logs/socket.py`:

- `_Socket` with a queue and a lock, `_Channels`, and a TaskGroup of `_reader`, `_pump`, `_sender`, `_recheck` and `_watch`.
- Use `@router.websocket("/ws/processes")` with `@signed_in_socket`.
- Constants:
  - `ROUTE = "WS /api/ws/processes"`
  - `MAX_MESSAGE_BYTES = 1024`
  - `QUEUE_LIMIT = 1000`
  - `RECHECK_EVERY = 30.0`
  - `OPEN_TIMEOUT = 5.0`
  - `ALIVE_TIMEOUT = 15.0`
  - `WATCH_EVERY = 0.5`
  - `idle_after()` from `process_view_idle_minutes`

**`watch`**

1. Read the server, its group and `session_require_reason` as the API role.
2. A server that is not visible gives `refused not_found` and `record_hidden` once.
3. A missing View processes gives `refused forbidden` and one `access.denied` with `{"required":"view_processes","route":ROUTE}`.
4. For a new server, record `view_opened` before asking the worker. A record failure closes with 1011. Close the previous server's pair with `left`.
5. Subscribe to `feed_channel` and wait for the confirmation.
6. Publish `WatchRequest`. Hold any `changes` until the `Table` arrives, then send `watching` (D2) and forward only `changes` whose `time` is later than the table's.
7. No answer within 5 s gives `stopped worker_unavailable`.

**Other messages**

- `hold`: unsubscribe and stop the watched clock.
- `details`: only while watching, one request in flight; forward the answer.
- `Ended` on the feed: `stopped <reason>`, then unsubscribe.
- Idle, worker restarted (another `run_id` on `logs:worker`) and an alive timeout: `stopped`, then unsubscribe, with no events.
- A recheck that loses View processes or the server: `stopped forbidden|not_found`, then `view_closed` with that reason.

**Tests first**

- `test_process_socket.py`, with a fake worker that answers on the viewer channel (copy `FakeWorker` in `logs_helpers.py`):
  - the handshake: a foreign Origin gets 403, and no session closes with 4401;
  - no View processes gives `refused forbidden` and an `access.denied`;
  - an unseen server gives `refused not_found`;
  - `watching` carries `require_reason` true when the group's switch is on;
  - the opened and closed pair, with `duration_seconds` and `watched_seconds`;
  - hold, then watch again: no new events;
  - idle (monkeypatch `idle_after`): `stopped idle` and no event;
  - no worker: `stopped worker_unavailable`;
  - a recheck after the grant is removed (monkeypatch `RECHECK_EVERY`): `stopped forbidden` and `view_closed`;
  - an invalid message gives `error`;
  - details are forwarded.
- `test_process_socket_worker.py`, with the real `ProcessHub` and the fake server:
  - a live table whose every row has a `label` key and whose sshd row is locked;
  - `changes` arrive;
  - details of sshd.

Run BT `tests/processes/test_process_socket.py tests/processes/test_process_socket_worker.py tests/security/test_socket_coverage.py`.

**Commit:** `feat(processes): a socket streams a server's process table to the browser`

### 10. Signal and priority routes, with the security suite

**Files**

- Create:
  - `backend/app/processes/target.sh`
  - `backend/app/processes/actions.py`
  - `backend/app/processes/actions_router.py`
  - `backend/tests/processes/test_process_actions_api.py`
  - `backend/tests/security/test_process_actions.py`
- Modify:
  - `backend/app/processes/schemas.py` (`SignalIn`, `PriorityIn`, `ActionOut`)
  - `backend/app/main.py`
  - `backend/tests/security/test_permission_coverage.py` (a pin test)

**`target.sh`**

```sh
p=$1; case $p in ''|*[!0-9]*) exit 2 ;; esac
stat=$(cat /proc/$p/stat 2>/dev/null) || exit 3
user=$(ps -o user:32= -p "$p" 2>/dev/null) || exit 3
printf '%s\n%s\n' "$stat" "$user"
```

**`actions.act(db, request, user, server_id, pid, body)`.** This follows the design's "An action, step by step" with C6 and D5.

1. Check the reason. The rule applies to TERM, KILL and STOP when the group's `session_require_reason` is on. The reason is trimmed with `clean_reason` and is at most 500 characters (`MAX_REASON` from `app.remote.terminal`).
2. Run `open_connection(server, actor=actor_of(user), source=source_of(request, auth_method="password", mfa=True))`.
3. Call `client.setup_of(conn)`. A version below 2 gives `ctl_out_of_date`.
4. Run `client.run_script(conn, TARGET_SCRIPT, [str(pid)], timeout=10, max_output=8192)`, then `parse.parse_target`. Exit 3 gives `process_gone`. A different start gives `pid_reused`.
5. Apply `protection_of(...)` with `protected.names_of`. A protected process gives `protected`, with the rule in the detail.
6. Run `run_command(["sudo","-n",CTL,"signal",sig,str(pid),str(start)])` and map its exit with D5.

On success, `record(db, event)` comes last, then commit. A refusal calls `record_alone(failure)` and raises 409.

**Tests first**

- `test_process_actions_api.py`, against fake-server processes started with `setsid sleep`:
  - TERM ends the process;
  - STOP and CONT;
  - priority 5;
  - HUP;
  - with the group switch on, TERM without a reason gives 409 `reason_required`, while HUP without one works;
  - a reason of 501 characters gives 422;
  - megoo-ctl at version 1 (monkeypatch `client.setup_of`) gives `ctl_out_of_date`;
  - a gone process gives `process_gone`;
  - each event's detail has exactly the C6 keys.
- `tests/security/test_process_actions.py`:
  - **PRD 16.1 PID reuse.** Send process A's PID with process B's start time. The answer is 409 `pid_reused`, A is still alive, and a failure event is recorded.
  - **Protected processes.** PID 1 gives `protected` with `pid_1`. A `sleep` process with the group name `sleep` gives `group`. A process of `megoo` gives `platform`. Every case is refused before megoo-ctl is called: check `fake_server.tool_log()` and confirm the process is still alive.
  - **Permissions.** An Operator without Manage processes gets 403 and an `access.denied`. An unseen server gives 404.
  - **Command lines.** Start a process whose command line holds `secret-token-xyz`, act on it, and assert the string is in no audit row (`events()` of both actions).

Run BT `tests/processes/test_process_actions_api.py tests/security/test_process_actions.py tests/security/test_permission_coverage.py tests/security/test_audit_coverage.py`.

**Commit:** `feat(processes): end, kill, signal or re-prioritise one process`

### 11. Stack proof and documentation

**Files**

- Modify:
  - `backend/tests/test_stack.py`
  - `README.md` (the audit actions of processes, beside the logs paragraph near line 302)
  - `docs/server-setup.md` ("What the logs worker runs": a row for the feed `sh -s 2`, and the details calls `ports` and `files`)

**Tests**

- `test_the_backend_has_the_process_view_idle_minutes`: the backend env `PROCESS_VIEW_IDLE_MINUTES == "30"`.
- `test_a_live_labelled_process_table_through_caddy(owner)`:
  1. Authorize and register the fake server, as `test_two_sockets_through_caddy_share_one_follower_of_a_file` does.
  2. Connect to `/api/ws/processes` with the Owner's cookie and Origin, and send `watch`.
  3. Expect `watching` with sshd at PID 1 and every process carrying a non-null `label`. With `cgroup: host`, each label is the fake server's container id, `kind` container.
  4. Receive one `changes` within 10 s.

**Run:** from `backend/`, `megoocolab-runner services run stack -- uv run pytest -m stack -k "process"`.

**Commit:** `test(processes): a live labelled table for the fake server through Caddy`

### 12. Frontend: server flags, formatting and the view logic

**Files**

- Modify:
  - `frontend/src/lib/servers.ts` (add `can_view_processes: boolean; can_manage_processes: boolean` to `Server`)
  - `frontend/src/components/dashboard/__tests__/fixtures.ts` (defaults `false`)
  - any other `Server` literal that `tsc` flags
- Create:
  - `frontend/src/lib/processes/socket.ts` (C7 types only, for now)
  - `frontend/src/lib/processes/format.ts`
  - `frontend/src/lib/processes/view.ts`
  - `frontend/src/lib/processes/__tests__/format.test.ts` and `view.test.ts`

**`format.ts`**

- `formatCpu(null)` gives `—` and `formatCpu(12.34)` gives `12.3%`.
- `formatRss(bytes, total)` gives `{ size: formatBytes(bytes) from @/lib/metrics, percent: "1.2%" }`.
- `stateText`: R Running, S Sleeping, D Waiting on disk, Z Zombie, T Stopped, t Traced, I Idle, X Dead.
- `formatStarted(iso)` gives a time today, or else a date.
- `labelText(label)`.
- `PROTECTION_TEXT`:
  - pid_1: "PID 1 is the system's first process."
  - kernel: "A kernel thread."
  - sshd: "sshd keeps you able to sign in."
  - platform: "A process of MegooITAdmin's own account."
  - group: "A protected name of this group."

**`view.ts` (C7)**

- Filter: case-insensitive match on name, user, label, cmdline and PID text.
- Rows with `kernel` are hidden unless the view's `kernel` flag is on.
- Sort is stable; the tiebreak is PID ascending.
- Tree:
  - Roots are rows whose parent is missing.
  - Children are sorted by the view's sort within their parent.
  - A row that matches the filter brings its ancestors in with `ancestorOnly: true`.
  - `depth` counts from 0.
  - A parent loop stops.

**Tests first**

- `viewFrom` and `queryOf` round trips, with defaults left out.
- Sort by each key, both directions.
- Filtering by label.
- Kernel threads hidden by default.
- The tree with ancestors of a match.
- `parentChain` stopping at a loop.
- The format cases.

Run FT `src/lib/processes/__tests__`, then `npx tsc --noEmit` and eslint.

**Commit:** `feat(processes): sort, filter and tree the process table in the browser`

### 13. Frontend: ProcessSocket and ProcessStore

**Files**

- Modify: `frontend/src/lib/processes/socket.ts`.
- Create:
  - `frontend/src/lib/processes/store.ts`
  - `frontend/src/lib/processes/__tests__/socket.test.ts` and `store.test.ts`

**`ProcessSocket` (C7)**

- URL: `${ws|wss}://host/api/ws/processes`.
- It connects in the constructor and sends `watch` on every open.
- Backoff uses `BACKOFF_MS` from `@/lib/live-socket`.
- A 4401 close stops the socket and calls `goTo('/login?next=…')`, as `lib/logs/socket.ts` does.
- On `visibilitychange`:
  - hidden: send `hold` and report nothing new;
  - visible: send `watch`.
- `active()` sends at most once per 60 s.
- `watch()` is public, for Resume after idle.
- `details(pid, start)` sends the details request.

**`ProcessStore` (C7)**

- It keeps a `Map` keyed `pid:start`.
- `watching` replaces everything.
- `changes` merges the fields and removes `gone`. A removed key that is `details`-selected goes to `ended`, with its last row.
- Notifications are batched, once per frame. `snapshot()` returns the same object until the next flush.
- `pause()` freezes the snapshot's rows while messages still apply. `resume()` shows the latest.
- `stopped` and `refused` set their fields, and a later `watching` clears them.
- `askDetails` sets `loading`. `details` and `details_failed` fill in the result.

**Tests first**

- Socket (fake WebSocket and fake timers):
  - sends `watch` on open;
  - backoff 1 s then 2 s;
  - 4401 calls `goTo`;
  - a hidden tab sends `hold`, and visible again sends `watch`;
  - `active` is throttled.
- Store:
  - `watching` then `changes` merges;
  - a reused PID becomes a new row;
  - Pause keeps the rows and Resume shows the latest;
  - one notification for two messages in a frame;
  - a selected process that ends goes to `ended`;
  - details states.

Run FT `src/lib/processes/__tests__`, then tsc and eslint.

**Commit:** `feat(processes): the browser follows a server's process feed`

### 14. Frontend: the Processes tab and its table

**Files**

- Create:
  - `frontend/src/components/servers/processes/processes-tab.tsx` (default export)
  - `process-toolbar.tsx`
  - `process-table.tsx`
  - `__tests__/processes-tab.test.tsx`
- Modify:
  - `frontend/src/components/servers/server-page.tsx` and its test
  - `frontend/src/__tests__/helpers/element-size.ts` (`isScroll` also matches `data-virtual-scroll`)

**`ProcessesTab({ server, onDialogChange })`**

- It owns one `ProcessSocket` and one `ProcessStore` in `useState`, with an effect that closes them. It reads the store with `useSyncExternalStore`.
- The view comes from `viewFrom(useSearchParams())`. A change calls `router.replace(`/servers/${id}?tab=processes` + (q ? `&${q}` : ""))`.
- Pointer, key and wheel events call `socket.active()`.

**Toolbar**

- A search input labelled "Search processes".
- A Flat/Tree toggle with `aria-pressed`.
- A "Kernel threads" switch.
- Pause/Resume.
- A status: Live, Paused, Reconnecting….
- A line under the toolbar when `truncated` ("Only the first 5,000 processes are listed."), when `hidden` ("Only megoo's processes are listed: /proc hides other accounts on this server."), when `stopped idle` ("Stopped after 30 minutes without use." with a Resume button that calls `socket.watch()`), and for other `stopped` or `refused` reasons.

**Table**

- It is virtualised with `useVirtualizer`. The scroll element carries `data-virtual-scroll`.
- Columns: PID, Name, User, Belongs to, CPU, Memory (size and %), State, Threads, Started, Command line, and a sticky "⋯" column that stays empty until step 16.
- Header buttons set the sort, with `aria-sort` on the `th`.
- Tree mode indents the Name cell by depth and dims `ancestorOnly` rows.
- A protected row shows a `Lock` icon with the `PROTECTION_TEXT` as its tooltip.
- Clicking a row selects it. The selected key lives in tab state.

**Server page**

- Add `"processes"` to `Tab`, after Overview for a Linux server with `can_view_processes`.
- Load the tab with `next/dynamic`, like `LogsTab`.
- It receives `onDialogChange={setConnecting}`, the existing pause.
- In the test's `next/dynamic` stub, render `processes tab {name}` when the prop `onDialogChange` is present.

**Tests first**

- The tab:
  - sends `watch`;
  - draws rows from `watching`;
  - sorts by CPU, highest first;
  - a header click toggles `aria-sort` and updates the address;
  - search filters;
  - tree indents;
  - kernel threads are hidden until the switch is on;
  - Pause keeps the values after `changes`;
  - the lock tooltip text;
  - the truncated, hidden and idle lines.
- The server page:
  - the tab shows only with `can_view_processes` on Linux;
  - `?tab=processes` opens it.

Run FT `src/components/servers/processes/__tests__ src/components/servers/__tests__`, then tsc and eslint.

**Commit:** `feat(processes): a live Processes tab on the server page`

### 15. Frontend: the details panel

**Files**

- Create:
  - `frontend/src/components/servers/processes/process-details.tsx`
  - `__tests__/process-details.test.tsx`
- Modify: `processes-tab.tsx`.

**Layout.** The panel is an `aside` with the label "Process details". It sits to the right of the table on wide screens (`lg:grid-cols-[1fr_24rem]`) and below it when narrow.

**What it shows**

- name, PID, user, state, threads, priority (nice), started, Belongs to, memory and CPU;
- the full command line in `font-mono`, wrapping;
- the cgroup;
- the parent chain from `parentChain`, where each entry selects that process;
- open ports and open files, with a Refresh button. It calls `store.askDetails` and `socket.details` when the panel opens or the selection changes, and on Refresh.

**Messages**

- With `ctl` below 2: "Run the setup script on this server again to use actions and to see open ports and open files."
- With `ports === null` on version 2 or later: "ss is not installed on this server."
- With no ports: "No listening TCP ports."
- A selected process in `ended`: "This process has ended." The panel keeps the last values.
- A protected process: "Protected: <PROTECTION_TEXT>".
- Never any environment variables.

**Tests first**

- Opening the panel sends `details`.
- Ports and the file count are shown.
- The ctl 1 text.
- The ss missing text.
- The parent chain selects a parent.
- The ended text.
- `details_failed` shows its reason.

Run FT `src/components/servers/processes/__tests__`, then tsc and eslint.

**Commit:** `feat(processes): a details panel with ports, open files and the parent chain`

### 16. Frontend: actions, their confirmation and the row menu

**Files**

- Create:
  - `frontend/src/lib/processes/actions.ts`
  - `frontend/src/components/servers/processes/action-dialog.tsx`
  - `row-menu.tsx`
  - `__tests__/action-dialog.test.tsx`
  - `__tests__/row-menu.test.tsx`
- Modify:
  - `process-details.tsx`
  - `process-table.tsx`
  - `processes-tab.tsx`

**`actions.ts`**

```ts
export type Action = "TERM" | "KILL" | "HUP" | "STOP" | "CONT" | "priority";
export const ACTIONS: Record<Action, { title: string; button: string; what: string; needsReason: boolean }>;
export function sendSignal(serverId: string, pid: number, body: { start: number; signal: Exclude<Action,"priority">; reason: string | null }): Promise<{ name: string; pid: number; at: string }>;
export function changePriority(serverId: string, pid: number, body: { start: number; priority: number; reason: string | null }): Promise<{ name: string; pid: number; at: string }>;
export function refusalText(detail: string, pid: number): string;
export function doneText(action: Action, name: string, pid: number, at: string, priority?: number): string;
```

- Both calls are `apiFetch` POSTs to C6's paths.
- `needsReason` is true for TERM, KILL and STOP.
- Texts:

  | Action | Button | What it does |
  |---|---|---|
  | TERM | End | Asks the process to stop (SIGTERM). Most programs tidy up and exit. |
  | KILL | Kill | Stops the process at once (SIGKILL). It cannot tidy up. |
  | HUP | Send HUP | Sends SIGHUP. Many services reload their settings; a program that does not handle it ends. |
  | STOP | Send STOP | Freezes the process (SIGSTOP) until it gets CONT. |
  | CONT | Send CONT | Lets a stopped process run again (SIGCONT). |
  | priority | Change priority | Sets the nice value: -20 runs first, 19 last. |

- `refusalText`:
  - process_gone: "The process has already ended."
  - pid_reused: "PID {pid} now belongs to another process. Nothing was sent."
  - protected: "This process is protected. Nothing was sent."
  - reason_required: "This group asks for a reason."
  - ctl_out_of_date: "Run the setup script on this server again to use actions."
  - denied: "The server refused the action."
  - anything else: `messageFor(detail)`.
- `doneText`: "End was sent to node (PID 18424) at 14:03:10." or "Priority 5 was set for node (PID 18424) at 14:03:10."

**`ActionDialog({ server, row, action, requireReason, open, onOpenChange, onDone })`**

- Built like `components/audit/end-session-dialog.tsx`, with `Dialog`, a textarea and a 500-character counter.
- It shows the name, PID, user, started, Belongs to, the full command line in mono, and the "what" sentence.
- Priority adds a number input from -20 to 19, starting at the current nice.
- The reason field is labelled "Reason (required)" when `requireReason && needsReason`, and the confirm button stays disabled until a reason is given. Otherwise it is "Reason (optional)".
- On success it closes and calls `onDone(doneText)`. A refusal stays inside the dialog as an `Alert`.

**Panel and row menu**

- The panel's Actions row has End, Kill, and a More `DropdownMenu` with HUP, STOP, CONT and Change priority.
- `RowMenu` is the "⋯" `DropdownMenu` with the label `Actions for {name}` and the same six actions, in the sticky column.
- Both appear only with `server.can_manage_processes`. They are disabled when the row is protected (with the reason), when `ctl < 2`, or when the process has ended.
- The tab shows the `onDone` line above the table with `role="status"`.
- `onDialogChange(true)` is called while a dialog is open.

**Tests first**

- End sends `{start, signal:"TERM", reason:null}` and shows the done line.
- A required reason disables confirm until it is typed.
- HUP has an optional reason even with `requireReason`.
- A 409 `pid_reused` keeps the dialog open with the text.
- Priority sends the chosen number.
- The row menu opens the same dialog.
- A protected row's actions are disabled.
- Without `can_manage_processes` there are no actions.
- With ctl 1 the actions are disabled.

Run FT `src/lib/processes/__tests__ src/components/servers/processes/__tests__`, then tsc and eslint.

**Commit:** `feat(processes): confirm and send an action on one process`

### 17. Frontend: the protected names dialog

**Files**

- Create:
  - `frontend/src/lib/processes/protected.ts`
  - `frontend/src/components/settings/protected-names-dialog.tsx`
  - `frontend/src/components/settings/__tests__/protected-names-dialog.test.tsx`
- Modify:
  - `process-toolbar.tsx`
  - `processes-tab.tsx`
  - `frontend/src/components/settings/groups-page.tsx` and its test
  - `frontend/src/components/settings/session-policy-dialog.tsx` and its test

**`protected.ts`**

- `checkName(v)`: 1 to 15 characters, no whitespace, no control characters, no `/`.
- `listNames(groupId)`, `addName(groupId, name)` and `removeName(groupId, id)` call C6's paths.

**`ProtectedNamesDialog({ group, open, onOpenChange })`**

- Built like `allowlist-dialog.tsx`, with a keyed body that re-reads on each open.
- The title is "Protected names of {group}".
- The hint reads: "A name matches the Name column exactly. Linux keeps 15 characters of a name, so postgres protects PostgreSQL and postgresql protects nothing."
- The list has the label "Protected names", and each row has a remove button labelled `Remove {name}`.
- The add form is shown only when `can_manage`. The empty text is "This group has no protected names yet."
- Errors use `messageFor`. The names `too_many_names` and `name_exists` get their own texts.

**Where it opens**

- The toolbar shows a "Protected names" button only when GET `/server-groups/{group_id}/protected-processes` says `can_manage`. The tab reads it once.
- Closing the dialog sends `watch` again, so the locks update.
- In Settings > Server groups, add a ghost icon button with a `Lock` icon and the label `Protected processes of {group}`, after "Log files of". It opens the dialog.
- In `session-policy-dialog.tsx`, give the "Require a reason" switch `aria-describedby="policy-reason-hint"` and add the hint `<p id="policy-reason-hint">`: "Also asked before End, Kill and STOP of a process."

**Tests first**

- The dialog lists names, adds one, removes one, and hides the form without `can_manage`.
- `checkName` rejects a 16-character name.
- The groups page button opens the dialog.
- The tab shows the button only for a manager.
- The session policy hint is shown.

Run FT `src/components/settings/__tests__ src/components/servers/processes/__tests__ src/lib/processes/__tests__`, then tsc and eslint.

**Commit:** `feat(processes): the Owner and group Admins edit protected process names`

## Final verification

From `backend/`:

- `megoocolab-runner services run test -- uv run pytest`. The backend suite is serial, because pytest-xdist is not a dependency.
- `megoocolab-runner services run image -- uv run pytest -m docker`
- `megoocolab-runner services run stack -- uv run pytest -m stack`
- `megoocolab-runner services run migrate -- sh -c 'uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head'`
- `make test-security`, from the repository root.

From `frontend/`:

- `npx tsc --noEmit`
- `npx eslint src`
- `npm test` (Vitest runs files in parallel by default)
- `npm run build`
- `megoocolab-runner services run web -- npm run test:image`

From the repository root:

- `uv run --project backend pytest tools/release`
- `python tools/release/versions.py check`

**By hand ("done when").** In a dev stack (`make up STACK=dev`), register `fake-server` and open its Processes tab. The table is live, and every process carries a "Belongs to" label.

**Release note.** The release must say to run the setup script again on every server, because megoo-ctl 2 is required for actions, open ports and open files.
