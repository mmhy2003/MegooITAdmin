# MITA-37 design: the Processes tab, with actions

## Goal

A person with View processes opens a Linux server's new **Processes** tab and sees its process table live, each process labelled with the systemd unit or container it belongs to, with a details panel. A person with Manage processes can also end, kill, signal or re-prioritise one process from there, behind a confirmation, a start-time check, protected processes and an audit event.

The design matches mockup v2.

## Terms

- **Process feed**: the stream of one server's process table, read every 2 seconds while at least one person watches. Avoid "poll", "stream of snapshots".
- **Viewer**: one open Processes tab (one socket).
- **Label**: the systemd unit or container a process belongs to, read from its cgroup; column title "Belongs to". Avoid "group" (a server group) and "owner" (a role).
- **Details panel**: the panel beside the table for one selected process.
- **megoo-ctl**: the root-owned script on each server, the only thing the `megoo` account may run with sudo.
- **Action**: End (TERM), Kill (KILL), HUP, STOP, CONT or Change priority (renice), on one process.
- **Process identity**: a PID together with its start time (clock ticks since boot). Every row, details request and action carries both.
- **Protected process**: a process no action may touch. **Built-in** ones are the same everywhere; a group's **protected names** are process names the group adds.

## Decisions

### Locked decisions

**1. `megoo-ctl` goes to version 2.** It gains two read-only calls, `ports` and `files <pid>`, and its signal and priority calls are replaced by ones that check the start time as root.

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **Raise megoo-ctl to version 2** | good | good | mixed | good |
| Ship the panel without ports and file count | mixed | good | good | good |
| Show only what megoo can read | poor | mixed | good | good |

- Weakest axis: risk, in the "could break" sense. After the upgrade every server's Test connection reports "megoo-ctl is missing or out of date" until its setup script is run again, and until then that server has no actions, no open ports and no open file count. The table, labels, cgroup and parent chain work on version 1.
- Rejected, *without ports and file count*: it leaves out two fields the task names. Rejected, *only what megoo can read*: Linux shows an account the open files and port owners of its own processes only, so the fields would be empty for nginx, PostgreSQL, Docker and everything else worth looking at.
- The new calls are named `signal` and `priority`, and `kill` and `renice` are removed. Version 1 reads `kill TERM <pid> <start>` as two PIDs and would signal both, so the checked form must be a call version 1 refuses. Nothing calls `kill` or `renice` today.

**2. The logs worker runs the process feeds.** A second hub in the existing `logs` service, sharing each server's one SSH connection with its log sources.

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **The logs worker runs them too** | good | mixed | mixed | good |
| A new processes worker | good | good | good | mixed |
| A hub inside the backend | good | mixed | mixed | good |

- Weakest axis: correctness. A service and a role named "logs" also carry processes, and both features stop together if that worker fails ("could break", not "hard to undo").
- Rejected, *a new worker*: one more container always running, a new database role and password setting, and a second SSH sign-in per watched server. Rejected, *a hub inside the backend*: parsing would run in the API process, and this shape was rejected for logs in MITA-30.

### Routine choices

- Opening and closing the tab is audited: `processes.view_opened` and `processes.view_closed`, one pair per viewer and server (your answer).
- The details panel opens beside the table, on the right; the label column is titled "Belongs to"; kernel threads are hidden at first, with a switch; 100 % CPU is one core; a Pause button freezes the table; the feed stops after 30 minutes without interaction (your answers).
- Every action of the PRD is in this task: End, Kill, HUP, STOP, CONT, Change priority, and each group's protected names with their editor (your answer).
- End, Kill and STOP require a reason when the group's existing "Require a reason" switch is on; otherwise, and for HUP, CONT and Change priority, the reason is optional (your answer).
- The Owner and the group's Admins edit a group's protected names (your answer).
- A protected process refuses every action (your answer).
- Actions are in the details panel and in a "⋯" menu on each row (your answer).
- The tab sits after Overview, on Linux servers only, and is hidden without View processes, as Logs is without View logs.
- Sort, filter text, flat or tree and the kernel-threads switch live in the address (`?tab=processes&sort=…&dir=…&q=…&view=tree&kernel=1`). The table opens sorted by CPU, highest first.
- Open ports and open files are read when the panel opens and on Refresh, not every 2 seconds, so root is asked only on demand.
- Actions run in the backend through an HTTP route, like the Files panel's actions; the feed and the details run in the worker.
- Built-in protected: PID 1, kernel threads, a name equal to `sshd` or starting with `sshd-`, and every process of the server's platform account.
- A group's protected names match the process name exactly. Linux keeps 15 characters of a name, so a name is 1 to 15 characters; at most 50 per group; the list starts empty.
- The command line is shown in the confirmation and never written to the audit log: Auditors read the log without View processes.
- One process per action; no multi-select.
- After an action the dialog closes and one line appears above the table ("End was sent to node (PID 18424) at 14:03:10."); the app has no toasts.
- A hidden browser tab and the idle stop release the feed but keep the socket, so they add no audit events.
- A new setting, `PROCESS_VIEW_IDLE_MINUTES` (default 30), separate from the logs one.

## Verified facts

- `megoo` is not root; its only sudo rule is `megoo-ctl`, version 1, with `version`, `docker ps|logs|start|stop|restart`, `kill`, `renice` and `systemctl`; `kill` takes several PIDs and checks no start time (`backend/app/ssh/megoo-setup.sh`, lines 16, 109 to 183, 210).
- Only Test connection checks the installed version, and reports `sudo_checker_missing` below the bundled one (`backend/app/inventory/connection.py`, lines 302 and 318). `docs/server-setup.md` (lines 220, 248) says twice that it stays at version 1.
- No backend code calls `megoo-ctl kill`, `renice`, `systemctl` or `docker start|stop|restart`; only `version` and `docker logs` (`backend/app/ssh/client.py` line 206, `backend/app/logs/sources.py` line 110).
- The logs worker shares one SSH connection per server (`backend/app/logs/worker/links.py`), counts viewers with `PUBSUB NUMSUB` and stops a source 5 seconds after its last one, and says it is alive every 5 seconds (`backend/app/logs/worker/hub.py`). Its role reads `servers` and `containers` (`backend/migrations/versions/0012_log_streams.py`, line 62).
- `client.script_output(conn, script, interval)` runs a loop script as `sh -s <interval>` with an interval of 1 to 10 (`backend/app/ssh/client.py`, line 217); the collector's `script.sh` is such a loop and ends when its output closes.
- `client.run_command` discards stderr, so a caller sees the exit status only (`backend/app/ssh/client.py`, line 345).
- Sockets use `@signed_in_socket`, refuse a foreign Origin, close with 4401 without a session and recheck every 30 seconds (`backend/app/auth/socket.py`, `backend/app/logs/socket.py`). Every socket path must be in `SOCKETS` (`backend/tests/security/test_socket_coverage.py`, line 11).
- `Permission.VIEW_PROCESSES` gates the Top processes data; `Permission.MANAGE_PROCESSES` exists and nothing checks it (`backend/app/access/permissions.py`, `backend/app/checks/router.py` line 32). `Server` carries `can_view_logs` but no process flags (`backend/app/inventory/servers.py`, lines 138 to 143).
- A group has `session_require_reason` and no production flag (`backend/app/inventory/models.py`, line 44); its switch is "Require a reason" in the Owner-only Remote access dialog (`frontend/src/components/settings/session-policy-dialog.tsx`, line 129). Reasons are at most 500 characters (`backend/app/remote/terminal.py`, line 99).
- The log allowlist is the pattern for a per-group list: table, 50-row limit, `require_group_admin` writes, audited adds and removes, a dialog opened from Settings and from the Logs UI (`backend/app/logs/allowlist.py`, `backend/app/logs/router.py`, `frontend/src/components/settings/allowlist-dialog.tsx`). Settings is Owner-only (`frontend/src/app/(app)/settings/layout.tsx`, line 9).
- A route that acts on a server records success with `record()` last and a refusal with `record_alone()` (`backend/app/remote/files_router.py`, lines 170 to 187 and 639 to 663). `Target` holds only type, id and name (`backend/app/audit/events.py`, line 92).
- The server page keeps its tab in `?tab=`, mounts only the open tab and loads heavy tabs with `next/dynamic` (`frontend/src/components/servers/server-page.tsx`, lines 50 to 65, 215, 423). There is no sortable table, no Tabs component and no toast system. `@tanstack/react-virtual` is in use (`frontend/src/components/logs/log-list.tsx`).
- The fake server is a Debian container without systemd, with `procps` and without `iproute2` (`tools/fake-server/Dockerfile`, `entrypoint.sh`). The latest migration is `0017_desktops.py`.
- The Top processes check counts CPU so that 100 % is one core (`backend/app/collector/checks/parse.py`, line 202).

## Architecture

**On the server**

- `backend/app/processes/feed.sh`: a read-only loop sent to `sh -s 2`. Every 2 seconds it prints one sample: a header line (clock ticks per second, uptime, boot time, total memory, whether `/proc` hides other accounts) and one line per process. It uses a fixed number of commands per sample, never one per process, needs `ps` like the existing check, and ends when its output closes.
- `megoo-ctl` 2 in `backend/app/ssh/megoo-setup.sh` (see Data and interfaces).

**Shared package `backend/app/processes/`**

- `parse.py`: a sample to rows; CPU from the tick difference between two samples.
- `labels.py`: a cgroup path to a label. A container when the path names one (`docker-<id>.scope`, `/docker/<id>`, `libpod-`, `cri-containerd-`, `crio-`), shown by its name from the server's `containers` rows or else its 12-character id; otherwise the deepest `.service` or `.scope` segment; otherwise none.
- `protection.py`: the one implementation of the protected rules, used by the worker (the lock on a row) and by the action route (the refusal).
- `protocol.py`: the Valkey messages. `models.py`: the protected names table.

**Worker (`backend/app/processes/worker/`, started by `backend/app/logs/worker/__main__.py`)**

- `ProcessHub` listens on `processes:requests`, checks the server again in the database, keeps one `RunningFeed` per server, and stops a feed 5 seconds after its channel's last subscriber. It shares the logs hub's `Links`, run id and alive message.
- `RunningFeed` runs `feed.sh` on the shared connection, keeps the current table in memory, publishes each sample's changes on `processes:feed:<server id>`, and reads `megoo-ctl`'s version once at start. It reads the group's protected names and the container names at start, every 30 seconds, and on each open request.
- Details: on request it runs `megoo-ctl ports` and `megoo-ctl files <pid>` on a second channel and answers that one viewer.

**Backend**

- `socket.py`: `WS /api/ws/processes`, built like the logs socket: handshake, View processes check, 30-second recheck, idle watch, audit pair, bounded queue.
- `actions_router.py` and `actions.py`: the two action routes. `protected_router.py`: the protected names routes.
- `backend/app/inventory/servers.py`: `can_view_processes` and `can_manage_processes` on a server, Linux only.

**Frontend**

- `frontend/src/lib/processes/`: `socket.ts` (reconnect and 4401 like `live-socket.ts`), `store.ts` (the table outside React, one notification per frame, the Pause freeze), `view.ts` (filter, sort, tree, address state; pure), `format.ts`, `actions.ts`, `protected.ts`.
- `frontend/src/components/servers/processes/`: `processes-tab.tsx` (loaded with `next/dynamic`), `process-toolbar.tsx`, `process-table.tsx` (virtualised, `aria-sort` headers), `row-menu.tsx`, `process-details.tsx`, `action-dialog.tsx`.
- `frontend/src/components/settings/protected-names-dialog.tsx`, opened from the Processes tab's "Protected names" button and from a new icon button on Settings > Server groups.
- `server-page.tsx` gains the tab; `session-policy-dialog.tsx` gains a hint under "Require a reason": "Also asked before End, Kill and STOP of a process."

## Data and interfaces

**megoo-ctl 2**

| Call | Runs | Notes |
|---|---|---|
| `ports` | `ss -H -tlnp` | no arguments |
| `files <pid>` | counts `/proc/<pid>/fd` | numeric PID |
| `signal <TERM\|KILL\|HUP\|STOP\|CONT> <pid> <start>` | `kill -s` | PID above 1; exits 3 when the process is gone or its start time differs |
| `priority <-20..19> <pid> <start>` | `renice -n` | same check |

`kill` and `renice` are removed. Exit 2 stays "refused".

**Table `protected_process_names`** (migration `0018`): `id`, `server_group_id` (cascade), `name` (1 to 15 characters), `created_at`; unique per group and name. Grants: select, insert, delete to `megooitadmin_api`; select to `megooitadmin_logs`.

**`WS /api/ws/processes`**

- Browser to server: `watch {server_id}`, `hold`, `active`, `details {pid, start}`.
- Server to browser:
  - `watching {server_id, time, ctl, hidden, require_reason, truncated, processes}`: the whole table.
  - `changes {time, changed, gone}`: every 2 seconds; `changed` holds only the fields that changed.
  - `details {pid, start, ports, files, read_at}` or `details_failed {pid, start, reason}`.
  - `refused {reason}`, `stopped {reason}`, `error {detail}`.
- A row: `pid`, `start`, `started_at`, `ppid`, `name`, `user`, `state`, `threads`, `nice`, `cpu` (null in a process's first sample), `rss`, `kernel`, `cgroup`, `label {kind, name}`, `cmdline`, `protected` (`pid_1`, `kernel`, `sshd`, `platform`, `group` or null).

**HTTP**

- `POST /api/servers/{server_id}/processes/{pid}/signal` `{start, signal, reason}` and `POST …/priority` `{start, priority, reason}`: Manage processes in the server's group.
- `GET /api/server-groups/{group_id}/protected-processes` (anyone who sees the group) returns `{can_manage, names}`; `POST` and `DELETE …/{id}` need the Owner or the group's Admin.

**Audit actions**: `processes.view_opened`, `processes.view_closed` (duration, watched seconds, reason), `processes.signal_sent`, `processes.priority_changed` (PID, start, name, user, signal or priority, reason, result), `protected_processes.name_added`, `protected_processes.name_removed`.

**An action, step by step**: check the reason rule; sign in to the server; read `megoo-ctl`'s version and the target's start time, name, user and kernel flag as `megoo`; refuse a gone process, a different start time or a protected process; call `megoo-ctl`, which checks the start time again as root; record the event.

## Error handling and edge cases

- **Refused action** (HTTP 409, nothing sent, a failure event recorded): `process_gone` "The process has already ended."; `pid_reused` "PID 812 now belongs to another process. Nothing was sent."; `protected`; `reason_required`; `ctl_out_of_date`; `denied` (sudo refused); and the SSH reasons. The message stays inside the dialog.
- **megoo-ctl 1 on the server**: the table works; actions are disabled and the panel says "Run the setup script on this server again to use actions and to see open ports and open files."
- **No `ps`**: the feed ends with `not_available`. **No `ss`**: the panel says ss is not installed; the file count still shows.
- **`/proc` hides other accounts (hidepid)**: the tab says only megoo's processes are listed.
- **Lost right, removed or moved server**: the 30-second recheck stops the view and records the closed event with the reason.
- **Worker down or restarted, SSH lost**: `stopped` with the reason; the tab shows Reconnecting, keeps its last values and asks again with backoff. A changed host key stops it for good.
- **Opened event cannot be written**: nothing is shown and the socket closes with 1011.
- **Large or odd input**: at most 5,000 processes per sample (the tab says the list is cut); a command line is cut at 4,096 characters; names and users are cleaned of control characters; a broken sample is skipped and three in a row end the feed.
- **Pause**: the feed keeps running and Resume shows the latest table. **Hidden browser tab or idle**: the socket sends or receives a hold, the feed stops when no viewer is left, and Resume or coming back watches again.
- **A selected process that ends**: the panel says it has ended and keeps its last values.
- **Protected names changed while the tab is open**: the action route refuses at once; the lock appears on the next open request, at the latest within 30 seconds.

## Testing

- **megoo-ctl 2** (`tests/security/test_server_setup.py`): the four new calls on real processes of the fake server; `signal` and `priority` with a wrong start time exit 3 and leave the process alone; `kill` and `renice` are refused; every bad argument is refused.
- **Feed script and parser**: the script against the fake server (fields, a process that appears and ends, the loop ends when its channel closes and leaves no process behind); `parse.py`, `labels.py` (cgroup v1 and v2 fixtures for units, Docker, Podman, Kubernetes, none) and `protection.py` as pure tests.
- **Worker** (real Valkey, fake server): a second viewer gets the table without a second feed or sign-in; the feed stops 5 seconds after its last viewer; details; every refusal and end reason.
- **Socket**: handshake; no View processes and an unseen server with their `access.denied`; the opened and closed pair; hold and idle add no events; the recheck; a missing worker.
- **Actions**: each action on a real process; every refusal with its failure event; the reason rule; no command line in any event.
- **Security suite** (`tests/security/test_process_actions.py`, plus the coverage registries): the PID-reuse test of PRD 16.1, done by sending one live process's PID with another's start time, since an unprivileged container cannot force a PID to repeat; protected processes; Manage processes on every route.
- **Protected names**: routes, limits, events, and the dialog.
- **Frontend**: `view.ts` (sort, filter, tree with ancestors), the store (changes, Pause, a reused PID as a new row), the socket (backoff, hold on a hidden tab), the tab, panel, row menu and dialogs with the fake WebSocket.
- **Done when**: in the stack, through Caddy, the socket delivers a live table for the fake server in which every process carries a label. The fake server's Compose files join the host's cgroup namespace, so its processes show the cgroup path of their own container and get its id as their label. The fake server image gains `iproute2`.

## Risks

- **A wrong process is signalled.** Two checks of the start time remain a check followed by a signal, a few microseconds apart, inside `megoo-ctl`. A failing PID-reuse test, or an audit event whose name does not match what the person confirmed, would show it.
- **The feed loads a busy server.** A sample reads a few files per process every 2 seconds. A measured cost on a server with thousands of processes during the plan would show it; the 5,000 cap and the idle stop bound it.
- **Servers stay on megoo-ctl 1.** Actions and two panel fields stay off there, and Test connection reports the checker as out of date. The release note must say to run the setup script again.
- **The label test depends on the test host.** The Compose `cgroup: host` setting was not checked against current documentation, and a host with another cgroup layout could show an empty path. A failing label test in CI would show it.
- **Process names differ from what people expect.** A protected name matches the 15-character kernel name, not the command line, so "postgresql" protects nothing while "postgres" does. The dialog says so.
- **Logs and processes share a worker.** A fault in one hub ends the process and restarts both. The worker's health check and the sockets' `worker_restarted` would show it.

## Deferred

- UDP ports and listening sockets of other kinds: reopened if admins ask where a UDP service runs.
- Names for Podman and Kubernetes containers (they show a short id): reopened when the Containers tab learns those runtimes.
- A view grouped by label, and chosen or reordered columns: reopened by a request for either.
- Signalling several processes at once: reopened by a request, with its own confirmation design.

## Open threads

- **The version of the release that carries this.** `AGENTS.md` says a major release is for upgrades where an admin has to act, and running the setup script again on each server is such an act. The choice between a minor and a major release is the Owner's at release time.
- **Whether another task of the sprint already covers the process actions.** I could not list the sprint's tasks; if one exists, this design takes its work.

## Out of scope

- The Performance, Services and Containers tabs of the process manager, and service or container actions.
- Windows servers.
- The `list_processes` tool for agents, and sending processes to the assistant.
- Environment variables of a process, in any form.
- Storing process tables: they exist only in the worker's memory, on Valkey's channels and in the browser.
- A separate "require a reason" switch for process actions, and a "production" flag on groups.