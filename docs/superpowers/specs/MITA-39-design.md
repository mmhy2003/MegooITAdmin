# MITA-39 design: the Services tab, and a live Containers tab with actions

## Goal

A person with View processes opens a Linux server's new **Services** tab and sees its systemd units with state, enabled flag, memory and last log lines. The **Containers** tab gains CPU, memory and a fresh state. A person with the new switch **Manage services and containers** starts, stops, restarts, reloads, enables or disables a unit, and starts, stops or restarts a container, behind a confirmation, a reason, a protection check and an audit event.

The Performance tab needs no work: MITA-28 already built everything this task lists for it. The design matches mockup v1.

## Terms

- **Unit**: one systemd service of a server, such as `nginx.service`. Avoid "service" alone for a row (Compose has services too), and "daemon".
- **Listing**: one read of a server's units, or of its containers with their numbers. Avoid "poll", "snapshot".
- **Live part**: what the Containers tab shows from a listing: fresh state, CPU and memory. The **stored list** is what the collector keeps every 30 seconds, as today.
- **Member**: a process whose cgroup path lies under a unit's or a container's cgroup. Avoid "child".
- **Protected process**: as in MITA-37 and MITA-38: PID 1, kernel threads, `sshd`, everything of the platform account or inside its sessions, and the group's protected names.
- **Verb**: Start, Stop, Restart, Reload, Enable or Disable for a unit; Start, Stop or Restart for a container. Avoid "command".
- **Manage services and containers**: the eighth switch of a group role, stored as `manage_services`.
- **megoo-ctl**: the root-owned script on each server, the only thing the platform account may run with sudo.

## Decisions

### Locked decisions

**1. Both tabs get their rows from a listing on request, run by the logs worker.** The tab asks every 5 seconds while it is open and visible, and right after each action.

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **Listing on request, while the tab is open** | good | good | mixed | mixed |
| Stored by the collector | mixed | mixed | good | good |
| A pushed feed, like Processes | good | mixed | mixed | mixed |

- Weakest axis: cost. Each open tab makes the server run a listing every 5 seconds. It stops when the tab closes or is hidden.
- Rejected, *stored by the collector*: rows would be 30 to 60 seconds old, only the row just acted on would be fresh, and it needs a migration and a much larger services result that Overview would download every 15 seconds.
- Rejected, *a pushed feed*: two more feeds and a socket protocol to maintain, for a gain of a few seconds.

**2. Actions need a new switch, Manage services and containers, and the migration gives it to every role that holds Manage processes.**

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **A new switch** | mixed | good | mixed | — |
| Manage processes covers the actions (the PRD's rule) | good | mixed | mixed | — |

Who holds it right after the upgrade:

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **Roles that hold Manage processes today** | good | good | mixed | — |
| Every Admin role | good | mixed | mixed | — |
| Nobody, until the Owner ticks it | mixed | good | good | — |

- Weakest axis: risk, in the "could break" sense. An Operator who was given Manage processes only to end runaway processes can stop and disable units after the upgrade. Unticking the switch undoes it.
- Rejected, *Manage processes covers the actions*: it would silently widen an existing switch. This departs from PRD 6.5, which names only two permissions.
- Rejected, *every Admin*: an Admin whose Manage processes was unticked on purpose would gain the right. Rejected, *nobody*: after the upgrade only the Owner could use the new buttons.
- For roles made later: choosing Admin ticks all eight switches, choosing Operator does not tick the new one, and an Operator may be given it by hand.

### Routine choices

- One design covers Services and Containers; Performance is unchanged; Windows stays out (your answer).
- A container's CPU and memory come from the kernel's cgroup files, read as the platform account. megoo-ctl stays at version 2 and no server runs the setup script again (your answer). Rejected: `docker stats` through a megoo-ctl 3, which needs the setup script on every server and about 2 seconds per read. What it gives up: a container outside Docker's four documented cgroup places shows a dash.
- A unit or a container with a protected member refuses every verb. The row shows no lock; the dialog says why (your answer). Rejected: a fixed list of unit names, which lets a group's protected names be got around; both rules; no protection.
- View processes shows the Services tab and the live part of the Containers tab. The stored container list stays open to everyone who sees the server (your answer).
- A unit's last log lines need View logs (your answer).
- With the group's "Require a reason" on, Stop and Disable of a unit and Stop of a container need a reason. Every other verb takes an optional one (your answer).
- The table shows running and failed units first, with a switch "Show stopped units". Services only, no sockets or timers. 20 log lines, read when the panel opens and on Refresh (your answers).
- From mockup v1, approved as drawn: the columns "Starts at boot" and "Since"; failed units first, then by name; the tab between Performance and Containers; the Containers tab's live table has no "Last seen" column; 100 % CPU is one core; the dialogs' wording.
- The actions work on megoo-ctl 1 and 2: both have the `systemctl` and `docker start|stop|restart` calls.
- An action runs in the backend over its own SSH sign-in, like a process action. Listings and log lines run in the logs worker on the server's shared connection.
- A listing records no audit event, like the Logs dialog's unit list. An action and a read of log lines each record one.
- Listings are background reads: they never keep an idle session alive, so the session's idle limit ends them.
- The next listing starts 5 seconds after the last answer, so a slow server is never asked faster than it answers. The worker reuses an answer for 2 seconds, so several viewers share one read.
- CPU is the growth of a container's CPU time between two listings, worked out in the browser. The first listing shows a dash.
- A container's memory is its usage minus the file cache, as `docker stats` counts it.
- The Services tab keeps its state in the address: `?tab=services&q=…&stopped=1&sort=…&dir=…&unit=…`.
- After an action the dialog closes, one line appears above the table ("Restart was sent to cron.service at 14:02:41."), and the tab lists again at once.
- A verb that cannot apply is disabled in the menu and the panel: Start on a running unit, Stop and Reload on a stopped one, Enable on an enabled one, Enable and Disable on a static or masked one. The backend does not repeat these checks; systemd answers them itself.

## Verified facts

- The Performance tab shows live CPU with a chart per core, memory and swap, load, network and disk I/O (`frontend/src/components/servers/performance/performance-tab.tsx`, `cpu-card.tsx`).
- The Containers tab lists the collector's stored rows by Compose project, with a Logs link for View logs (`frontend/src/components/servers/checks/containers-tab.tsx`). The collector lists containers every 30 seconds and counts units every 60 seconds (`backend/app/collector/checks/__init__.py`).
- megoo-ctl 2 allows `systemctl start|stop|restart|reload|enable|disable` on one `.service`, `.socket` or `.timer` unit, and `docker start|stop|restart` on one container. It checks only the shape of the name (`backend/app/ssh/megoo-setup.sh`, lines 165 and 194). No backend code calls them.
- The logs worker answers list requests from HTTP routes over Valkey, on the server's shared connection, with a cache and a limit of four at once (`backend/app/logs/listing_router.py`, `backend/app/logs/worker/lister.py`).
- A process action checks the reason rule, signs in, reads megoo-ctl's version, reads the target, applies the protection, calls megoo-ctl and records one event, a refusal included (`backend/app/processes/actions.py`).
- `protection_of` is the one implementation of the protected rules (`backend/app/processes/protection.py`). The feed's sample carries each process's PID, parent, account, cgroup path and name, and says whether `/proc` hides other accounts (`backend/app/processes/feed.sh`, lines 4 to 6).
- A role's switches are one boolean column each, off by default, in `role_grants` (`backend/app/access/models.py`, line 40). The list of switches also lives in `permissions.py`, `backend/app/users/schemas.py` and `frontend/src/lib/access.ts`. The latest migration is `0018`.
- `ApiError` keeps only the answer's `detail` string (`frontend/src/lib/api.ts`, line 4).
- `apiFetch(…, {background: true})` marks a read that does not count as activity (`frontend/src/lib/api.ts`, line 21). `useRefresh` stops while the browser tab is hidden (`frontend/src/hooks/use-refresh.ts`).
- The Logs tab opens a journal source from its address (`encodeSource` in `frontend/src/lib/logs/sources.ts`; `JournalSource` with `unit` in `backend/app/logs/sources.py`).
- The fake server has no systemd. `systemctl`, `journalctl` and `docker` are stubs that log each call and print a fixture; its Compose files join the host's cgroup namespace (`tools/fake-server/Dockerfile`, `fake-tool`, `docker-compose.test.yml`).
- Docker keeps a container's cgroup at `/sys/fs/cgroup/system.slice/docker-<id>.scope/` (cgroup v2, systemd driver, the default on current Debian, Ubuntu and Fedora), `/sys/fs/cgroup/docker/<id>/`, and two cgroup v1 places. `docker stats` counts memory as usage minus the inactive file cache (Docker documentation, through Context7).
- `systemctl show` with a pattern covers loaded units only, and `MemoryCurrent` is the unit's cgroup `memory.current`, unset when memory accounting is off (systemd source, through Context7).
- Stack tests already cover a terminal on the fake server and an RDP desktop on the fake desktop (`backend/tests/test_stack.py`, lines 1126 and 1328).

## Architecture

**On the server** (new read-only scripts in `backend/app/processes/`, sent on stdin as the platform account)

- `units.sh`: one `systemctl show '*.service'` for the loaded units (name, description, load, active and sub state, unit file state, memory, last state change, main PID) and one `systemctl list-unit-files --type=service` for the installed ones that are not loaded. Template units (`name@.service`) are left out.
- `containers.sh`: `sudo -n megoo-ctl docker ps`, then for each container the CPU time and memory from the first of the four cgroup places that exists, and the server's clock.
- `members.sh`: one sample of the process table in the feed's format.
- The last log lines use `journalctl -u <unit> -n 20 -o json`, with the Logs tab's output fields.

**Shared package `backend/app/processes/`**

- `listing.py`: the parsers and models of the two listings, with limits: 1,000 units, 500 containers, names cleaned as the checks do.
- `members.py`: the members of a unit or a container in a sample, and the first protected one, through `protection_of`. Nothing else decides protection.

**Worker (`backend/app/processes/worker/`)**

- `lister.py`: answers a listing request and a log-lines request on the server's shared connection, each in a task of its own, at most four at once, within 20 seconds. It checks the server again in the database. The `ProcessHub` passes the requests on.

**Backend**

- `listing_router.py`: the two listing routes and the log-lines route. They ask the worker and wait, as `backend/app/logs/listing_router.py` does; its `ask_worker` becomes shared.
- `workload_actions.py` and its router: the two action routes. One action, step by step: check the reason rule; sign in; check that sudo answers megoo-ctl; read the members; refuse when one is protected or when they cannot be read; call `megoo-ctl systemctl <verb> <unit>` or `megoo-ctl docker <verb> <id>`; record the event.
- `backend/app/access/`: the new permission and column. `backend/app/inventory/servers.py`: `can_manage_services`, Linux only.

**Frontend**

- `frontend/src/lib/units/`: the listing's types and read, the pure view logic (filter, sort, the stopped switch, address state), the verbs with their texts and which ones apply.
- `frontend/src/lib/containers/live.ts`: merges the stored list with a listing, and works out CPU from two listings. Pure.
- `frontend/src/components/servers/services/`: `services-tab.tsx` (loaded with `next/dynamic`), `unit-table.tsx`, `unit-details.tsx`, `unit-menu.tsx`.
- `frontend/src/components/servers/actions/confirm-dialog.tsx`: the confirmation with the reason, for units and containers. The process dialog stays as it is.
- `containers-tab.tsx`: with View processes, the live table (CPU, Memory, the "⋯" menu). Without it, today's table, unchanged.
- `server-page.tsx`: the Services tab, Linux only, shown with View processes.
- `frontend/src/lib/access.ts` and the access form: the eighth switch. `session-policy-dialog.tsx`: the hint under "Require a reason" also names Stop and Disable of a unit or a container. `ApiError` keeps the answer's other fields.

**Documentation**: `README.md` (the two tabs, eight switches), `docs/server-setup.md` (what a listing and an action run, and that megoo-ctl stays at 2), `AGENTS.md` (the security suite's new tests).

## Data and interfaces

**Migration `0019`**: `role_grants.manage_services`, boolean, off by default, then set to the row's `manage_processes`. Going down drops the column.

**Routes** (all Linux only; another server answers 409 `not_an_ssh_server`)

| Route | Needs | Answer |
|---|---|---|
| `GET /api/servers/{id}/units` | View processes | `{status, read_at, truncated, units}` |
| `GET /api/servers/{id}/containers/live` | View processes | `{status, read_at, clock, containers}` |
| `GET /api/servers/{id}/units/{unit}/log-lines` | View logs | `{status, read_at, lines}` |
| `POST /api/servers/{id}/units/{unit}/actions` `{verb, reason}` | Manage services and containers | `{name, verb, at}` |
| `POST /api/servers/{id}/containers/{container_id}/actions` `{verb, reason}` | Manage services and containers | `{name, verb, at}` |

- A unit: `unit`, `description`, `state` (running, failed, active, inactive, activating, deactivating, reloading, unknown), `sub`, `enabled` (systemd's word: enabled, disabled, static, masked or another), `memory_bytes` (null when unknown), `since`, `main_pid` (null when none).
- A live container: the stored row's fields, plus `cpu_usec` and `memory_bytes` (both null when its cgroup was not found or it is not running).
- A log line: `time`, `priority`, `text`.
- A failed listing answers 200 with its `status`: `not_available`, `denied`, `timeout`, `failed`, `worker_unavailable` or an SSH reason. Only access answers with an error status.
- `unit` must end in `.service` and pass the Logs tab's unit rule. `container_id` must pass megoo-ctl's container rule.
- A refused action answers 409 with `detail`: `reason_required`, an SSH reason, `denied`, `members_unreadable`, `protected` (with `member: {name, pid, protection}`), `unit_not_found`, `timeout` or `failed`.

**Audit actions**: `units.action_sent` (unit, verb, reason, result), `containers.action_sent` (container id and name, verb, reason, result), `logs.unit_lines_read` (unit). A `protected` refusal also holds the member's name, PID and rule. No command line is written.

**Settings**: none new.

## Error handling and edge cases

- **A protected member**: nothing is sent. The dialog says "ssh.service runs sshd (PID 812), a protected process. Nothing was sent."
- **A stopped unit or container** has no members, so it can always be started.
- **`/proc` hides other accounts, or the process table is cut at 5,000**: the members cannot be trusted, so every action answers `members_unreadable`.
- **Protected names changed while the tab is open**: the route reads them at each action, so the change counts at once.
- **systemctl or docker reports a failure** (a unit that does not start, a container that no longer exists): `failed`, with the exit status in the event. The dialog points to the unit's log lines.
- **A verb takes long**: megoo-ctl gets 60 seconds. After that the answer is `timeout` and the dialog says the action may still finish; the next listing shows the state.
- **sudo refuses megoo-ctl**: `denied`, pointing to the setup script. The containers listing answers `denied` too; the units listing needs no sudo.
- **No systemd or no Docker**: the listing answers `not_available` and the tab says so.
- **The worker is down or the server cannot be reached**: the Services tab keeps its last rows, greyed, with the reason. The Containers tab falls back to the stored list with one line: "Could not read the server. The list is from 14:01:40; CPU and memory are not known."
- **A container outside the four cgroup places, or a stopped one**: a dash for CPU and memory.
- **Memory accounting off for a unit**: a dash.
- **A container restarted between two listings**: its CPU time went down, so CPU shows a dash for that round.
- **Without View logs**: the panel says "You need View logs in <group> to see log lines." and sends no request.
- **Without the new switch**: no verbs in the menu or the panel. "Open live logs" stays for View logs.
- **A hidden browser tab** sends nothing; it lists again when it is visible.
- **A unit that disappears** (removed, or a one-shot that unloaded): its panel says it is no longer listed and keeps the last values.
- **More than 1,000 units or 500 containers**: the rest is left out and the tab says the list is cut.

## Testing

Tests first.

- **Scripts** (fake server, as the platform account): `units.sh` and `containers.sh` print what the parsers expect from the stubs' fixtures; the tool log shows exactly the calls above; `not_available` without the tool; `denied` when sudo refuses. For cgroup numbers, a `docker ps` fixture names the fake server's own container id, so the script reads real files.
- **Parsers and members** (pure): units from `show` and `list-unit-files` output, templates left out, limits, control characters; container numbers for each of the four cgroup places and for none; members of a unit and of a container from sample fixtures (nested cgroups included); the first protected member; a hidden or cut sample.
- **Worker** (real Valkey, fake server): a listing answer; two viewers within 2 seconds share one read; a server that is gone or not Linux; log lines of a unit.
- **Routes**: each listing with and without View processes; log lines with and without View logs and its event; an unseen server answers 404; a failed listing answers 200 with its reason.
- **Actions**: every verb reaches megoo-ctl with the right call (the tool log); the reason rule for Stop and Disable; each refusal with its failure event; a container whose id is the fake server's own is `protected`, because sshd is among its members; no command line in any event.
- **Security suites**: the permission-coverage suite pins the five routes with their rights; the audit-coverage suite knows the three actions; `tests/security/test_process_actions.py` gains the protected-member and unreadable-members cases.
- **Migration and access**: `0019` goes up, down and up; a role with Manage processes holds the new switch after it and one without does not; the access form's eight switches; Admin ticks all eight.
- **Frontend**: the view logic (filter, sort, the stopped switch, address state); CPU from two listings (first listing, restart, missing numbers); the merge of stored and live rows; the tab, panel, menu and dialog in each state, with disabled verbs; the Containers tab with and without View processes and after a failed listing.
- **Stack** (the task's "done when"): `test_the_owner_restarts_a_container_through_caddy`. The Owner pins the fake server, reads `/containers/live`, posts Restart with a reason, and gets 200; the tool log holds `docker [restart] [<id>]`; the server's audit events hold `containers.action_sent` with success. The same test restarts `cron.service`.
- **Runs**: focused suites per step; the full backend suite, the stack suite and `make test-security` on the last step.

## Risks

- **A listing loads a busy server.** `systemctl show` for a few hundred units every 5 seconds costs systemd some CPU. The plan measures one listing on a server with 300 units; if it is heavy, the Services tab's interval grows to 10 seconds. A slow listing would show as a late "Updated" time.
- **The cgroup test depends on the test host.** A host with another cgroup layout gives no numbers for the fake server's own container. A failing script test in CI would show it; the pure fixture tests still cover the four places.
- **Unit protection is tested on fixtures only.** The fake server has no systemd, so no real unit has members there. The container path is tested for real. A wrong cgroup assumption would show on the first real server as `ssh.service` not being refused; the plan's manual check on the dev stack cannot catch it.
- **A person waits for a refusal.** With no lock on the row, someone can type a reason and then be refused. Repeated `protected` failure events for the same unit would show it.
- **The upgrade hands out a right.** After `0019`, everyone with Manage processes can stop units and containers. The release note must say so.
- **A tab left open and visible keeps listing** until the session's idle limit signs the person out. A high `SESSION_IDLE_MINUTES` makes that long.
- **megoo-ctl is the only guard on the server.** It does not know protected members; a bug in the backend's check would not be caught there.

## Deferred

- **A lock on protected rows.** It needs the process table with every listing. Reopened if people often run into the refusal.
- **Socket and timer units.** megoo-ctl already allows them. Reopened by a request.
- **Podman, rootless Docker and custom cgroup parents.** Reopened when the Containers tab learns another runtime, or when dashes are reported.
- **megoo-ctl 3** (refusing protected targets as root, `docker stats`). Reopened when megoo-ctl is next raised for another reason.
- **An idle stop of the listings, separate from the session's.** Reopened if open tabs are seen loading servers.
- **Acting on several units or containers at once, and Compose-level actions** (a whole project up or down). Reopened by a request.

## Open threads

- **The release that carries this.** A new right handed out by a migration may deserve a note or a minor release with a warning. The choice is the Owner's at release time.

## Out of scope

- Changes to the Performance tab.
- Windows servers (`Get-Service`, `Get-Process`).
- Changes to megoo-ctl, to the sudo rule or to the setup script.
- Storing unit lists, or container CPU and memory, in the database or as metrics, and alert rules on them.
- Removing, creating or editing units and containers, and `systemctl daemon-reload`.
- A unit's or a container's full log: the Logs tab does that.
