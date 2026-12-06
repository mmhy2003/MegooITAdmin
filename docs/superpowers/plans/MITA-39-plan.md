# MITA-39 plan: the Services tab, and a live Containers tab with actions

## Goal

A person with View processes sees a Linux server's systemd units on a new Services tab and fresh state, CPU and memory on the Containers tab; a person with the new switch **Manage services and containers** starts, stops, restarts, reloads, enables or disables a unit and starts, stops or restarts a container, behind a confirmation, a reason rule, a protected-member check and an audit event.

## Architecture

- **On the server**: two new read-only scripts sent on stdin as the platform account (`backend/app/processes/units.sh`, `containers.sh`), `journalctl -u <unit> -n 20 -o json` for log lines, and the existing process feed run once (`feed.sh once`) to read a unit's or container's members before an action. Actions call megoo-ctl's existing `systemctl <verb> <unit>` and `docker <verb> <id>` (version 1 and 2; megoo-ctl is not changed).
- **Worker**: a new `processes/worker/lister.py` inside the `ProcessHub` answers listing and log-line requests on the server's shared connection (2 s cache, 4 at once, 20 s each). **Backend**: GET routes ask it over Valkey through a shared `app/core/ask.py` (extracted from the logs listing route); POST action routes sign in themselves, as process actions do, and record one audit event each, a refusal included.
- **Frontend**: pure libraries (`lib/units/`, `lib/containers/`, `lib/workloads.ts`), a `useListing` hook (next read 5 s after the last answer, nothing while hidden), the Services tab components, a shared confirmation dialog, and a live part of the Containers tab.

## Notes on how the design is realized (no change to what it decides)

1. **`members.sh` is `feed.sh` run once.** The design names a script "one sample of the process table in the feed's format". Copying feed.sh's 70 lines of awk would leave two copies of the process-table code to keep in step, so `feed.sh` accepts the interval `once`: it prints one sample and exits. `members.py` sends it with `run_script(FEED_SCRIPT, ["once"])`.
2. **The two listing answers also carry `require_reason`** (the group's "Require a reason" switch), as the Processes socket does, so the dialog knows whether Stop and Disable need a reason before it is sent.
3. **`container_id` in the action route must be a full 64-hex id.** That passes megoo-ctl's container rule, and it stops a container *name* from dodging the member check (members are found by the id in the cgroup path).
4. **`containers.sh` reads `MEGOO_CGROUP_ROOT`** (default `/sys/fs/cgroup`) so the script tests can lay out the four documented cgroup places under `/tmp` on the fake server. Nothing sets it on a real server.
5. **Refusals with a member**: a 409 body is `{"detail": "protected", "member": {"name", "pid", "protection"}}`. An exception handler registered in `create_app` renders it, because a route that *returns* a response without a recorded event is rolled back by the `audited()` guard; the refusal event is recorded alone, as process actions do.
6. **The risk measurement** (one `systemctl show '*.service'` on a server with 300 units) cannot run in the checks: the fake server has no systemd and the rules forbid real servers. It is listed under Final verification as a manual check for the Owner.

## Conventions every step follows

- Backend tests always run through the test set, from `backend/`: `megoocolab-runner services run test -- uv run pytest <files> -q`. The backend has no linter or type checker configured and no pytest-xdist.
- Frontend checks, from `frontend/`: `npx vitest run <paths>`, `npx tsc --noEmit`, `npx eslint <changed files>`.
- Write the test first, run it, see it fail for the stated reason, implement, run again.
- Docstrings and comments follow the surrounding modules: a module docstring that says what it does and why, plain sentences, British-neutral wording, constants with a trailing comment on their unit.
- Commit subjects `type(area): a plain sentence`, a body saying why, and the trailer `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Names, signatures and payloads are the ones in this plan; later steps rely on them.

## File map

**Backend, created**
- `backend/migrations/versions/0019_manage_services.py`: the column, copied from `manage_processes`.
- `backend/app/processes/members.py`: reads one sample (`feed.sh once`), finds a unit's or container's members and the first protected one.
- `backend/app/processes/units.sh`, `backend/app/processes/containers.sh`: the listing scripts (Appendix A1, A3).
- `backend/app/processes/listing.py`: the scripts' bytes, the models `Unit`, `LiveContainer`, `LogLine`, `UnitsListing`, `ContainersListing`, their parsers, the unit and container-id rules, the log-lines argv and parser.
- `backend/app/processes/worker/lister.py`: the worker side of listings and log lines.
- `backend/app/core/ask.py`: ask a worker over Valkey and wait for the answer (shared by logs and processes).
- `backend/app/processes/listing_router.py`: `GET /units`, `GET /containers/live`, `GET /units/{unit}/log-lines`.
- `backend/app/processes/workload_actions.py`, `backend/app/processes/workload_actions_router.py`: the two action routes.
- `tools/fake-server/fixtures/systemctl_show`, `tools/fake-server/fixtures/systemctl_list-unit-files` (Appendix A2).
- Tests: `backend/tests/processes/test_process_members.py`, `test_unit_listing.py`, `test_unit_listing_script.py`, `test_container_listing.py`, `test_container_listing_script.py`, `test_process_lister.py`, `test_listing_api.py`, `test_unit_actions_api.py`, `test_container_actions_api.py`.

**Backend, modified**
- `backend/app/access/permissions.py`, `access/models.py`, `users/schemas.py`, `inventory/server_schemas.py`, `inventory/servers.py`: the eighth switch and `can_manage_services`.
- `backend/app/processes/feed.sh`, `parse.py` (docstring), `protocol.py`, `schemas.py`, `audit.py`, `worker/hub.py`; `backend/app/logs/listing_router.py` (uses `ask`), `backend/app/logs/actions.py` (`LOGS_UNIT_LINES_READ`); `backend/app/main.py` (routers, exception handler).
- `backend/tests/processes_helpers.py` (helpers), `tests/test_migrations.py`, `tests/access/test_permissions.py`, `tests/auth/test_me_access.py`, `tests/users/test_set_access.py`, `tests/users/test_users_invite.py`, `tests/inventory/test_server_register.py`, `tests/security/test_permission_coverage.py`, `test_audit_coverage.py`, `test_process_actions.py`, `tests/test_stack.py`.

**Frontend, created**
- `frontend/src/hooks/use-listing.ts`; `frontend/src/lib/workloads.ts`; `frontend/src/lib/units/listing.ts`, `view.ts`, `actions.ts`; `frontend/src/lib/containers/live.ts`, `actions.ts`.
- `frontend/src/components/servers/actions/confirm-dialog.tsx`.
- `frontend/src/components/servers/services/services-tab.tsx`, `unit-table.tsx`, `unit-details.tsx`, `unit-menu.tsx`.
- `frontend/src/components/servers/checks/live-containers.tsx`.
- Tests beside each in `__tests__/`.

**Frontend, modified**
- `src/lib/api.ts` (`ApiError.body`), `src/lib/access.ts`, `src/lib/servers.ts`, `src/lib/checks.ts` (`groupContainers` generic), `src/lib/processes/actions.ts` (export `clock`), `src/components/settings/session-policy-dialog.tsx`, `src/components/servers/checks/containers-tab.tsx`, `src/components/servers/server-page.tsx`, `src/components/dashboard/__tests__/fixtures.ts`.

**Docs**: `README.md`, `docs/server-setup.md`, `AGENTS.md`.

## Steps

### 1. The eighth switch, Manage services and containers, and its migration

**Files**: `backend/app/access/permissions.py`, `backend/app/access/models.py`, `backend/app/users/schemas.py`, `backend/migrations/versions/0019_manage_services.py` (new), `backend/app/inventory/server_schemas.py`, `backend/app/inventory/servers.py`; tests `backend/tests/test_migrations.py`, `backend/tests/access/test_permissions.py`, `backend/tests/auth/test_me_access.py`, `backend/tests/users/test_set_access.py`, `backend/tests/users/test_users_invite.py`, `backend/tests/inventory/test_server_register.py`, `backend/tests/inventory/test_server_list.py`.

**Tests first**
- `test_migrations.py`: `test_0019_goes_down_and_up_again_and_copies_manage_processes`. Downgrade to `0018`; with `_insert_user` and a probe group (as `test_an_operator_cannot_hold_manage_playbooks` does) insert two `role_grants` (`admin` with `manage_processes` true, `operator` with false); `command.upgrade(_config(), "0019")`; assert `manage_services` is true for the first and false for the second; downgrade to `0018` and assert the column is gone (`information_schema.columns`); `finally`: delete the rows and `upgrade_to_head()`.
- `test_permissions.py`: `Permission.MANAGE_SERVICES == "manage_services"`; `USUAL[ADMIN]` holds it, `USUAL[OPERATOR]` does not, `ALLOWED[OPERATOR]` does; `GRANT_FIELDS` lists it right after `manage_processes`.
- `test_server_register.py` and `test_server_list.py`: add `can_manage_services` to the field list; a Linux server gives `can_manage_services` true for an Admin, false for an Operator and for a Windows server.
- Update every expected switch dict: `grep -rln '"manage_playbooks"' backend/tests` gives `test_me_access.py`, `test_set_access.py`, `test_users_invite.py`; add `"manage_services"` with the value the role's switches give.

Run: `cd backend && megoocolab-runner services run test -- uv run pytest tests/test_migrations.py tests/access tests/auth/test_me_access.py tests/users tests/inventory/test_server_register.py tests/inventory/test_server_list.py -q`. Expected: fail (no `MANAGE_SERVICES`, no revision 0019).

**Implement**
- `Permission.MANAGE_SERVICES = "manage_services"` after `MANAGE_PROCESSES`; docstrings "seven" become "eight" in permissions.py, models.py, users/schemas.py. `USUAL[OPERATOR]` unchanged, so Admin ticks all eight and Operator does not get it.
- `RoleGrant.manage_services: Mapped[bool] = _switch()` after `manage_processes`; `GrantIn.manage_services: bool = False`.
- Migration `0019_manage_services.py` (revision `"0019"`, down `"0018"`), message "manage services: the eighth switch of a group role":
  `op.add_column("role_grants", sa.Column("manage_services", sa.Boolean(), server_default=sa.text("false"), nullable=False))`, then `op.execute("UPDATE role_grants SET manage_services = manage_processes")`. Downgrade: `op.drop_column("role_grants", "manage_services")`. The API role already has UPDATE on `role_grants`: no grant change.
- `ServerOut.can_manage_services: bool` (comment: "Whether the person may act on its units and containers: a Linux server and Manage services and containers in its group.") and `can_manage_services=server.os == "linux" and access.allows(Permission.MANAGE_SERVICES, server.server_group_id)` in `servers.py`.
- Check the migration on the scratch database: `megoocolab-runner services run migrate -- sh -c 'uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head'`.

Run the same pytest command: passes, `test_the_models_match_the_migrations` included.

Commit: `feat(access): a group role gains the switch Manage services and containers`. Body: actions on units and containers need their own right; the upgrade gives it to every role that holds Manage processes today.

### 2. Read a unit's or a container's members and its first protected one

**Files**: `backend/app/processes/feed.sh`, `backend/app/processes/members.py` (new), `backend/app/processes/parse.py` (docstring only); tests `backend/tests/processes/test_process_members.py` (new), `backend/tests/processes/test_process_feed_script.py`.

**Tests first**
- `test_process_feed_script.py`: `test_once_prints_one_sample_and_exits`: on a pinned fake server, `client.run_script(conn, FEED_SCRIPT, ["once"], timeout=15, max_output=8 * 1024 * 1024)` exits 0 and `Samples().feed(output)` gives exactly one `Sample` with PID 1 named `sshd`.
- `test_process_members.py` (pure, build `parse.Sample`/`parse.Raw` by hand):
  - `of_unit(sample, "ssh.service")` keeps procs whose cgroup has a segment equal to the unit (`/system.slice/ssh.service`, and nested `/system.slice/ssh.service/sub`), not `/system.slice/ssh.service.d` or `/user.slice/...`.
  - `of_container(sample, ID64)` keeps `/system.slice/docker-<id>.scope`, `/docker/<id>`, `/system.slice/docker-<id>.scope/inner`, and leaves out another id.
  - `first_protected` returns `Protected(name="sshd", pid=812, protection="sshd")` for a unit holding sshd; `pid_1` for PID 1; `"group"` for a group name; `"platform"` for a process under the platform account (ancestors from the whole sample); `None` when no member is protected; members are checked by PID order.
  - `sample_of(b"")` and a `#S\tnot_available` output give `None`.
  - `test_read_sample_on_the_fake_server`: `read_sample(conn)` gives a sample whose `of_container(sample, own_id)` holds PID 1 (add `own_container_id(fake_server)` to `processes_helpers.py`: the 64-hex id in `/proc/1/cgroup` of the fake server, `docker-([0-9a-f]{64})\.scope`).

Run: `cd backend && megoocolab-runner services run test -- uv run pytest tests/processes/test_process_members.py tests/processes/test_process_feed_script.py -q`. Expected: `once` is refused by the usage check; `app.processes.members` missing.

**Implement**
- `feed.sh`: `case $interval in [1-9]|10|once) ;;`, usage `sh -s <1-10|once>`, and `[ "$interval" = once ] && exit 0` before `sleep`. Header comment: `once` prints one sample and exits, for an action's read of members (app.processes.members).
- `members.py` (Appendix B1): `MEMBERS_TIMEOUT = 15.0`, `MEMBERS_OUTPUT = 24 * 1024 * 1024`, `@dataclass(frozen=True) class Protected(name, pid, protection)`, `sample_of(output: bytes) -> parse.Sample | None`, `async read_sample(conn) -> parse.Sample | None` (exit status not 0 or truncated output: None), `of_unit`, `of_container` (uses `labels.container_id` on each segment, full-id equality), `first_protected(sample, members, *, platform_user, names) -> Protected | None` (uses `ancestor_accounts` over the whole sample and `protection_of`; nothing else decides protection).

Run again: passes; `tests/processes` still passes (`megoocolab-runner services run test -- uv run pytest tests/processes -q`).

Commit: `feat(processes): read the members of a unit or a container and their protection`.

### 3. List a server's units and a unit's last log lines

**Files**: `backend/app/processes/units.sh` (new, Appendix A1), `backend/app/processes/listing.py` (new), `tools/fake-server/fixtures/systemctl_show` and `systemctl_list-unit-files` (new, Appendix A2); tests `backend/tests/processes/test_unit_listing.py`, `test_unit_listing_script.py` (new).

**Tests first**
- `test_unit_listing.py` (pure, `ScriptResult` built by hand): the A2 fixtures (behind a status line, `#B\t1733400000`, `#F`, `#E`) give, by name, cron (running, enabled, 1048576, since = btime + 5 s, main_pid 612), nginx (failed, memory None, main_pid None), rsync.service (not loaded: inactive, sub `dead`, enabled `disabled`, description "", memory/since/main_pid None), ssh, systemd-tmpfiles-clean (`static`, since None); `getty@.service` (template) left out; a `not-found` load state left out; a description with a control character becomes ""; 1,001 units give 1,000 and `truncated=True`; `{"status":"not_available"}` gives `"not_available"`; exit 124 gives `"timeout"`; a missing `#E` gives `"failed"`.
- `check_unit`: accepts `cron.service`, `getty@tty1.service`; refuses `getty@.service`, `cron.socket`, `-x.service`, `a b.service`.
- Log lines: `lines_argv("cron.service") == ["timeout", "10", "journalctl", "--no-pager", "-o", "json", f"--output-fields={JOURNAL_FIELDS}", "-n", "20", "-u", "cron.service"]`; `read_lines` turns two JSON entries into `LogLine(time, priority="err", text=...)` (via `app.logs.lines.parse("journal", ...)`), a non-JSON line into text with `read_at`; exit 127 gives `"not_available"`.
- `test_unit_listing_script.py` (fake server, platform account): `run_script(conn, UNITS_SCRIPT, timeout=20, max_output=MAX_OUTPUT)` with the image's fixtures parses to the five units; the tool log holds exactly `systemctl [show] [--no-pager] [--property=...] [--] [*.service]` and `systemctl [list-unit-files] [--type=service] [--no-legend] [--no-pager]`; with `/usr/local/bin/systemctl` hidden (`fake_server.exec("mv", ...)` and back in `finally`, as the logs listing script tests do) it is `not_available`.

Run: `cd backend && megoocolab-runner services run test -- uv run pytest tests/processes/test_unit_listing.py tests/processes/test_unit_listing_script.py -q`. Expected: import errors. (The fake-server image is rebuilt by the runner with the new fixtures.)

**Implement** `listing.py` per Appendix B2: `UNITS_SCRIPT`, `MAX_OUTPUT = 2 * 1024 * 1024`, `MAX_UNITS = 1000`, `LINES = 20`, `check_unit`, models `Unit`, `UnitsListing(CheckResult)`, `LogLine`, `parse_units(lines)`, `read_units(result)`, `lines_argv(unit)`, `read_lines(result, read_at)`. Reuse `unit_state`, `failure_of` (app.logs.listing), `UNIT`, `JOURNAL_FIELDS` (app.logs.sources), `read`, `clean`, `CheckResult` (app.collector.checks.parse).

Run again: passes, and `tests/logs/test_log_listing_script.py tests/collector` still pass.

Commit: `feat(processes): list a server's units and a unit's last log lines`.

### 4. List a server's containers with their CPU time and memory

**Files**: `backend/app/processes/containers.sh` (new, Appendix A3), `backend/app/processes/listing.py`; tests `backend/tests/processes/test_container_listing.py`, `test_container_listing_script.py` (new).

**Tests first**
- `test_container_listing.py` (pure): an output with status, `#C\t12345.67`, the image's `docker_ps` lines, `#N`, `N\t1111…\t5000000\t104857600\t4857600`, `#E` gives `ContainersListing(clock=12345.67, ...)`: shop-web-1 `cpu_usec=5000000`, `memory_bytes=100000000`; shop-db-1 (running, no N line) both None; monitoring-grafana-1 (exited) None even with an N line; an N line with a non-number is skipped; memory never below 0; `denied` and `not_available` statuses; exit 124 `timeout`; missing `#E` `failed`; `CONTAINER_ID` accepts 64 hex only.
- `test_container_listing_script.py` (fake server; runs the script with `fake_server.exec("env", "MEGOO_CGROUP_ROOT=/tmp/cg-N", "sh", "-s", input=script, user="megoo")` and parses the bytes with `read_containers`):
  - each of the four places (`system.slice/docker-<id>.scope/{cpu.stat,memory.current,memory.stat}`, `docker/<id>/...` with v2 names; `cpuacct/<p>/cpuacct.usage` in ns plus `memory/<p>/{memory.usage_in_bytes,memory.stat}` with `total_inactive_file` for both v1 parts) made under `/tmp/cg-N` with a `docker_ps` fixture naming one running container `<id>`: the numbers come out (v1 ns divided by 1000); none of them: None;
  - the real place: `docker_ps` fixture naming `own_container_id(fake_server)` running, run through `run_script(CONTAINERS_SCRIPT)` as megoo: `cpu_usec > 0`, `memory_bytes > 0`;
  - account `megoo-nosudo`: `denied`; `docker` hidden: `not_available`; the tool log holds `docker [ps] [--all] [--no-trunc] [--format] [{{json .}}]`.

Run: `cd backend && megoocolab-runner services run test -- uv run pytest tests/processes/test_container_listing.py tests/processes/test_container_listing_script.py -q`. Expected: import errors.

**Implement** in `listing.py` (Appendix B2): `CONTAINERS_SCRIPT`, `CONTAINER_ID = re.compile(r"[0-9a-f]{64}")`, `LiveContainer`, `ContainersListing(CheckResult)`, `parse_containers(lines)` (JSON lines through `app.collector.checks.parse.containers`, so names, states and the 500 limit match the checks), `read_containers(result)`.

Run again: passes.

Commit: `feat(processes): list containers with CPU time and memory from their cgroup`.

### 5. The worker answers listing and log-line requests

**Files**: `backend/app/processes/protocol.py`, `backend/app/processes/worker/lister.py` (new), `backend/app/processes/worker/hub.py`; tests `backend/tests/processes/test_process_lister.py` (new), `backend/tests/processes/test_process_hub.py`.

**Tests first** (`test_process_lister.py`, real Valkey and fake server, following `tests/logs/test_log_lister.py`: its `valkey` fixture, `Clock`, a `subscribed`/`published` pair on `listing_channel`):
- a units request for a pinned server answers `UnitsListed` with the fixture units and a `read_at`, published on `processes:listing:<request_id>`;
- a containers request answers `ContainersListed` with `clock` and the four fixture containers;
- a log-lines request for `cron.service` with a `journalctl` fixture of two JSON lines answers `UnitLinesRead` with two lines;
- two units requests within 2 s (the fake `Clock`) share one read: the tool log holds one `systemctl [show]…` call; after `clock.now += 2.1` a third reads again;
- an unknown server: `ListingFailed(reason="not_found")`; a Windows server: `not_an_ssh_server`; an unpinned key: `host_key_not_pinned`; with `systemctl` hidden: `not_available`;
- `stop()` cancels a listing still running.
- `test_process_hub.py`: a `ListingRequest` published on `processes:requests` reaches the hub's lister and is answered (through `hub_running`).

Run: `cd backend && megoocolab-runner services run test -- uv run pytest tests/processes/test_process_lister.py tests/processes/test_process_hub.py -q`. Expected: import errors.

**Implement**
- `protocol.py` (Appendix B3): `ListingRequest`, `UnitLinesRequest`, `UnitsListed`, `ContainersListed`, `UnitLinesRead`, `ListingFailed`, `listing_channel(request_id) -> f"processes:listing:{request_id}"`, `LISTING` adapter; `REQUEST` gains the two request types. Update the module docstring.
- `worker/lister.py` (Appendix B4): `Lister(sessions, valkey, links, *, max_listings=4, cache_for=2.0, timeout=20.0, clock=time.monotonic)` with `submit`, `answer`, `stop`, the logs Lister's flight and cache pattern keyed by `(server_id, what, unit)`; `refusal_of(server)` moves here from `hub._refusal` (the hub imports it).
- `hub.py`: `ProcessHub(..., lister: Lister | None = None)`, default `Lister(sessions, valkey, links)`; `_listen` passes `ListingRequest` and `UnitLinesRequest` to `self._lister.submit`; `stop()` also awaits `self._lister.stop()`. Docstring mentions the lister.

Run again: passes, and `tests/processes/test_process_socket_worker.py tests/logs/test_log_worker_main.py` still pass.

Commit: `feat(processes): the worker lists units and containers and reads a unit's log lines`.

### 6. The listing routes, with a shared way to ask a worker

**Files**: `backend/app/core/ask.py` (new), `backend/app/logs/listing_router.py`, `backend/app/processes/listing_router.py` (new), `backend/app/processes/schemas.py`, `backend/app/logs/actions.py`, `backend/app/main.py`; tests `backend/tests/processes/test_listing_api.py` (new), `backend/tests/security/test_permission_coverage.py`.

**Tests first**
- `test_listing_api.py` (fake server, real worker through the `ProcessHub` running as in `test_process_socket_worker.py`):
  - `GET /api/servers/{id}/units`: Admin gets `{status:"ok", read_at, truncated:false, require_reason:false, units:[...]}`; with the group's `session_require_reason` on, `require_reason:true`; an Operator without View processes (`add_grant(..., view_processes=False)`) gets 403; a server the person does not see gets 404; a Windows server 409 `not_an_ssh_server`; no worker running: 200 `{status:"worker_unavailable", units:[]}` (monkeypatch `app.processes.listing_router.ANSWER_TIMEOUT` to 0.5 as the logs test does).
  - `GET /api/servers/{id}/containers/live`: ok with `clock` and the fixture containers; 403 without View processes.
  - `GET /api/servers/{id}/units/cron.service/log-lines`: lines with View logs, and one `logs.unit_lines_read` event (`result_detail == {"unit": "cron.service", "status": "ok"}`, target the server); 403 without View logs; `getty@.service` and `cron.socket` give 422.
  - no audit event for the two listings.
- `test_permission_coverage.py`: `test_the_unit_and_container_listings_need_view_processes` (`/api/servers/{server_id}/units`, `/containers/live`) and `test_the_unit_log_lines_need_view_logs`.

Run: `cd backend && megoocolab-runner services run test -- uv run pytest tests/processes/test_listing_api.py tests/security/test_permission_coverage.py tests/logs/test_log_listing_api.py -q`. Expected: 404s and import errors.

**Implement**
- `core/ask.py` (Appendix B5): `ask(requests, channel, request, answers, *, request_id, timeout) -> T | None`, with `CONFIRM_TIMEOUT = 5.0`. `logs/listing_router.ask_worker` keeps its signature and behaviour and calls it, passing its module-level `ANSWER_TIMEOUT` at call time (the logs test monkeypatches it).
- `processes/schemas.py`: `ListingStatus`, `LISTING_STATUSES`, `UnitsOut`, `LiveContainersOut`, `UnitLinesOut` (Appendix B6).
- `logs/actions.py`: `LOGS_UNIT_LINES_READ = "logs.unit_lines_read"`.
- `processes/listing_router.py` (Appendix B6): the three routes, `_linux` → 409, `_ask(request)` mapping, `require_reason` from the server's group, the log-lines event with `record(db, ...)` (success when ok, failure otherwise).
- `main.py`: include the router.

Run again: passes.

Commit: `feat(processes): routes list a server's units and live containers and a unit's log lines`.

### 7. Act on a unit: start, stop, restart, reload, enable, disable

**Files**: `backend/app/processes/schemas.py`, `backend/app/processes/audit.py`, `backend/app/processes/workload_actions.py` (new), `backend/app/processes/workload_actions_router.py` (new), `backend/app/main.py`; tests `backend/tests/processes/test_unit_actions_api.py` (new), `backend/tests/security/test_audit_coverage.py`, `test_permission_coverage.py`.

**Tests first** (`test_unit_actions_api.py`, using `acting` from `processes_helpers.py` and `fake_server.clear_tool_log()`):
- each of the six verbs on `cron.service` answers 200 `{name:"cron.service", verb, at}` and the tool log holds `systemctl [--no-pager] [--no-ask-password] [<verb>] [--] [cron.service]`; one `units.action_sent` success event each, `result_detail == {"unit": "cron.service", "verb": verb, "result": "sent"}`, reason kept trimmed;
- with `session_require_reason` on: `stop` and `disable` without a reason are 409 `reason_required` with a failure event and no systemctl call; `restart` without one is 200;
- the `systemctl` fixture with exit 5: 409 `unit_not_found`; exit 1: 409 `failed` and the event holds `exit_status: 1`;
- `client.run_command` monkeypatched to raise `client.ScriptTimeout()` for megoo-ctl calls: 409 `timeout`;
- account `megoo-nosudo` (`pinned_server(..., username="megoo-nosudo")`): 409 `denied`;
- `app.processes.parse.MAX_PROCESSES` monkeypatched to 3: 409 `members_unreadable`, nothing sent;
- `members.read_sample` monkeypatched to return a sample whose `ssh.service` member is `sshd` PID 812: 409 body `{"detail":"protected","member":{"name":"sshd","pid":812,"protection":"sshd"}}`, the event holds that member;
- an Operator (no `manage_services`) gets 403; `cron.socket` and a verb `kill` give 422; no event ever holds a command line (`"systemctl"` not in any `result_detail` value).
- `test_audit_coverage.py`: POST `/api/servers/{server_id}/units/{unit}/actions` declares `{"units.action_sent"}`. `test_permission_coverage.py`: it needs `manage_services`.

Run: `cd backend && megoocolab-runner services run test -- uv run pytest tests/processes/test_unit_actions_api.py tests/security/test_audit_coverage.py tests/security/test_permission_coverage.py -q`. Expected: 404/405.

**Implement** (Appendix B7)
- `schemas.py`: `_Reasoned` (the reason field and validator moved out of `_ActionIn`, which now extends it), `UnitActionIn`, `ContainerActionIn`, `WorkloadActionOut`.
- `audit.py`: `UNITS_ACTION_SENT`, `CONTAINERS_ACTION_SENT`, `WORKLOAD_ACTIONS`.
- `workload_actions.py`: `ActionRefused`, `refused_response`, `_Workload`, `_act`, `act_on_unit` (`act_on_container` lands in step 8 on the same `_act`).
- `workload_actions_router.py`: `POST /servers/{server_id}/units/{unit}/actions` with `require_grant(Permission.MANAGE_SERVICES, group=group_of_server)` and `audited(audit.UNITS_ACTION_SENT)`; `unit` validated with `check_unit` (422).
- `main.py`: include the router; `app.add_exception_handler(ActionRefused, refused_response)`.

Run again: passes; `tests/processes/test_process_actions_api.py` still passes.

Commit: `feat(processes): start, stop, restart, reload, enable or disable a unit`.

### 8. Act on a container, and the security suites learn both actions

**Files**: `backend/app/processes/workload_actions.py`, `workload_actions_router.py`; tests `backend/tests/processes/test_container_actions_api.py` (new), `backend/tests/security/test_process_actions.py`, `test_audit_coverage.py`, `test_permission_coverage.py`.

**Tests first**
- `test_container_actions_api.py`: start/stop/restart on `1111…` (64 ones) answer 200 and the tool log holds `docker [<verb>] [1111…]`; the event `containers.action_sent` holds `{"container_id", "name", "verb", "result": "sent"}` with `name` from the stored `Container` row when there is one (insert one) and `None` otherwise, while the answer's `name` falls back to the id's first 12 characters; `stop` without a reason under `session_require_reason` is 409 `reason_required`; `restart` without one is 200; the `docker_restart` fixture with exit 1 gives 409 `failed` with `exit_status`; an id of 63 hex or a name gives 422; an Operator gets 403.
- `security/test_process_actions.py` (update its docstring):
  - `test_a_container_with_a_protected_member_is_refused`: restart on `own_container_id(fake_server)` answers 409 with `member.name == "sshd"`, `member.pid == 1`, `member.protection == "pid_1"`; the tool log has no `docker [restart]`; one failure event holding the member;
  - `test_a_unit_action_is_refused_when_members_cannot_be_read`: `parse.MAX_PROCESSES` set to 3: 409 `members_unreadable` and no systemctl call;
  - `test_the_workload_routes_need_manage_services`: a person with Manage processes but `manage_services=False` gets 403 on both, recorded as `access.denied` with `required == "manage_services"` (as `test_without_manage_processes_is_403_and_recorded`);
  - no event of either action holds the secret reason's text outside `reason` and no command line.
- `test_audit_coverage.py` / `test_permission_coverage.py`: the container route declares `{"containers.action_sent"}` and needs `manage_services`.

Run: `cd backend && megoocolab-runner services run test -- uv run pytest tests/processes/test_container_actions_api.py tests/security/test_process_actions.py tests/security/test_audit_coverage.py tests/security/test_permission_coverage.py -q`. Expected: 404/405.

**Implement**: `act_on_container` (Appendix B7) on the shared `_act`; `POST /servers/{server_id}/containers/{container_id}/actions` with `Annotated[str, Path(pattern="^[0-9a-f]{64}$")]`, the same guard and `audited(audit.CONTAINERS_ACTION_SENT)`.

Run again: passes; then `cd backend && megoocolab-runner services run test -- uv run pytest tests/security -q` passes.

Commit: `feat(processes): start, stop or restart a container, refused when a protected process runs in it`.

### 9. Frontend groundwork: the eighth switch, can_manage_services, ApiError's other fields, the reason hint

**Files**: `frontend/src/lib/api.ts`, `src/lib/access.ts`, `src/lib/servers.ts`, `src/components/dashboard/__tests__/fixtures.ts`, `src/components/settings/session-policy-dialog.tsx`; tests `src/lib/__tests__/api.test.ts`, `src/lib/__tests__/access.test.ts`, `src/components/settings/__tests__/access-form.test.tsx`, the session policy dialog's test (`grep -rl "policy-reason" src`), `src/components/profile/__tests__/profile-page.test.tsx` when it lists switches.

**Tests first**
- `api.test.ts`: a 409 `{"detail":"protected","member":{"name":"sshd","pid":812,"protection":"sshd"}}` throws `ApiError` with `detail === "protected"` and `body.member` equal to the member; a 409 with only `detail` gives `body` `{detail: ...}`; a non-JSON error gives `body` `{}`.
- `access.test.ts`: `PERMISSIONS` has eight entries with `manage_services` after `manage_processes`; `PERMISSION_LABELS.manage_services === "Manage services and containers"`; `switchesFor("admin")` ticks all eight; `switchesFor("operator").manage_services === false`; an Operator `canHold` it.
- `access-form.test.tsx`: the form shows "Manage services and containers in <group>"; choosing Admin ticks it, Operator does not; it can be ticked by hand for an Operator.
- Session policy dialog: the hint reads "Also asked before End, Kill and STOP of a process, Stop and Disable of a unit, and Stop of a container."

Run: `cd frontend && npx vitest run src/lib/__tests__/api.test.ts src/lib/__tests__/access.test.ts src/components/settings src/components/profile`. Expected: failures on the missing switch, body and hint.

**Implement**
- `ApiError`: `constructor(readonly status: number, readonly detail: string, readonly body: Record<string, unknown> = {})`; `apiFetch` passes the parsed JSON when it is a plain object, else `{}`.
- `access.ts`: add `"manage_services"` after `"manage_processes"` in `PERMISSIONS`, its label; `USUAL.operator` unchanged.
- `servers.ts`: `can_manage_services: boolean` after `can_manage_processes` (doc comment as the backend's); the dashboard test fixture's `server()` sets `can_manage_services: false`. Fix every other `Server` literal `tsc` reports.
- The hint text above.

Run again, plus `npx tsc --noEmit` and `npx eslint` on the changed files: pass.

Commit: `feat(access): the access form shows Manage services and containers`.

### 10. Pure unit logic, the listing hook and the shared action texts

**Files**: `frontend/src/hooks/use-listing.ts`, `src/lib/workloads.ts`, `src/lib/units/listing.ts`, `src/lib/units/view.ts`, `src/lib/units/actions.ts` (all new), `src/lib/processes/actions.ts` (export `clock`); tests `src/hooks/__tests__/use-listing.test.ts`, `src/lib/__tests__/workloads.test.ts`, `src/lib/units/__tests__/view.test.ts`, `actions.test.ts`, `listing.test.ts`.

**Tests first**
- `use-listing.test.ts` (fake timers, `renderHook`): reads at once when active; the next read starts 5 s after the answer, not before, even when the read takes 3 s; a hidden document reads nothing and reads at once when visible again; `again()` reads now; inactive reads nothing; a rejection keeps the last answer and sets `failed` to the `ApiError` detail; an answer of an older read never replaces a newer one.
- `listing.test.ts`: `readUnits` calls `apiFetch("/servers/<id>/units", {background: true})`; `readUnitLines` calls `/servers/<id>/units/getty%40tty1.service/log-lines` without `background`.
- `view.test.ts`: `unitViewFrom`/`unitQueryOf` round-trip and drop defaults (`?q=ng&stopped=1&sort=memory&dir=desc&unit=nginx.service`); unknown values fall back; `visibleUnits` shows running, failed, activating, deactivating and reloading at first and everything with `stopped`; `q` matches name and description ignoring case; the default sort puts failed first then by name; memory and since sort with null last.
- `actions.test.ts`: `unitVerbsAllowed` per Appendix C1; `sendUnitAction` posts `{verb, reason}` to `/servers/<id>/units/<encoded>/actions`.
- `workloads.test.ts`: `refusalText("protected", "ssh.service", {name:"sshd", pid:812, protection:"sshd"}) === "ssh.service runs sshd (PID 812), a protected process. Nothing was sent."`; every refusal of Appendix C2; `doneText("Restart", "cron.service", "2026-12-05T14:02:41")` is `"Restart was sent to cron.service at 14:02:41."` in local time; `memberOf` reads `ApiError.body.member` and returns null for a malformed one; `listingText` for each status.

Run: `cd frontend && npx vitest run src/hooks/__tests__/use-listing.test.ts src/lib/__tests__/workloads.test.ts src/lib/units`. Expected: modules missing.

**Implement** per Appendix C1–C3. `useListing<T>(read, active, everyMs = LISTING_EVERY_MS)` returns `{ answer: T | null; failed: string | null; again: () => void }`. `clock` in `processes/actions.ts` gains `export` and `doneText` in `workloads.ts` uses it.

Run again, `npx tsc --noEmit`, `npx eslint` on the new files: pass.

Commit: `feat(services): the view logic, verbs and listing reads of the Services tab`.

### 11. Pure container logic: live rows, CPU between two listings, container verbs

**Files**: `frontend/src/lib/containers/live.ts`, `src/lib/containers/actions.ts` (new), `src/lib/checks.ts`; tests `src/lib/containers/__tests__/live.test.ts`, `actions.test.ts`, `src/lib/__tests__/checks.test.ts`.

**Tests first**
- `live.test.ts`:
  - `cpuBetween(null, next)` gives null for every container; with two answers 2 s apart on `clock` and `cpu_usec` grown by 1,000,000 it gives 50 (one core = 100); a smaller `cpu_usec` (restart) gives null; a missing or null number gives null; a non-ok answer gives an empty map.
  - `liveRows(stored, answer, cpu)`: an ok answer gives its containers with `cpu` from the map and `memory_bytes`, `live: true`; a failed answer or none gives the stored rows with `cpu` and `memory_bytes` null, `live: false`.
  - `readLive` calls `apiFetch("/servers/<id>/containers/live", {background: true})`.
- `actions.test.ts`: `containerVerbsAllowed("running")` disables Start; `"exited"`, `"created"` and `"dead"` disable Stop; `"restarting"` allows all; `sendContainerAction` posts to `/servers/<id>/containers/<id>/actions`; `CONTAINER_VERB_TEXTS.stop.needsReason` is true, start and restart false.
- `checks.test.ts`: `groupContainers` also groups `LiveRow`s (type-level: call it with them) and still sorts with no project last.

Run: `cd frontend && npx vitest run src/lib/containers src/lib/__tests__/checks.test.ts`. Expected: modules missing.

**Implement** per Appendix C4. `groupContainers<T extends { compose_project: string | null; name: string }>(containers: T[]): { project: string | null; containers: T[] }[]` (`ContainerGroup` becomes generic with default `Container`; `byName` takes `{ name: string }`).

Run again, `npx tsc --noEmit`, `npx eslint`: pass.

Commit: `feat(containers): live rows with CPU and memory, and the container verbs`.

### 12. One confirmation dialog for units and containers

**Files**: `frontend/src/components/servers/actions/confirm-dialog.tsx` (new); test `src/components/servers/actions/__tests__/confirm-dialog.test.tsx`.

**Tests first** (props of Appendix C5; `send` is a `vi.fn`):
- shows the title, what the verb does, the facts as a list, "Reason (optional)" and the verb's button; with `reasonRequired` the label is "Reason (required)" and the button stays disabled until a non-blank reason is typed;
- 501 characters disable the button and show "At most 500 characters.";
- confirming calls `send("reason text")` (trimmed; `null` when blank), then `onDone(done)` and `onOpenChange(false)`;
- a refusal `new ApiError(409, "protected", {detail: "protected", member: {name: "sshd", pid: 812, protection: "sshd"}})` shows "ssh.service runs sshd (PID 812), a protected process. Nothing was sent." and keeps the dialog open with the button enabled again;
- `timeout` shows the "may still finish" text; reopening for another target shows no earlier reason or refusal (content keyed by `targetName` + `title`, unmounted when closed);
- the button is destructive when `destructive`.

Run: `cd frontend && npx vitest run src/components/servers/actions`. Expected: module missing.

**Implement** `ConfirmDialog` following `processes/action-dialog.tsx`: same `Dialog` parts, the same reason textarea markup and counter (`MAX_REASON = 500`), `refusalText(e.detail, targetName, memberOf(e))` from `lib/workloads.ts`.

Run again, `npx tsc --noEmit`, `npx eslint`: pass.

Commit: `feat(servers): a confirmation with a reason for unit and container actions`.

### 13. The unit table, row menu and details panel

**Files**: `frontend/src/components/servers/services/unit-menu.tsx`, `unit-table.tsx`, `unit-details.tsx` (new); tests in `src/components/servers/services/__tests__/`.

**Tests first**
- `unit-menu.test.tsx`: with `canManage`, six items; Start disabled on a running unit, Stop and Reload on an inactive one, Enable on an enabled one, Enable and Disable on a static or masked one; selecting calls `onVerb(verb)`; with `canViewLogs` an "Open in Logs" link to `/servers/<id>?tab=logs&src=<encodeSource({kind:"journal", server_id, unit, priority:null, this_boot:false})>`; without `canManage` and without `canViewLogs` there is no menu button; the click never selects the row.
- `unit-table.test.tsx`: columns Unit, Description, State, Starts at boot, Memory, Since, menu; failed rows show a pink badge; memory shows `formatBytes` or a dash; Since shows `formatStarted`; clicking a header calls `onSort(key)` and the sorted header has `aria-sort`; clicking a row calls `onSelect(unit)` and the selected row has `aria-selected`; `stale` greys the table (`opacity-60`).
- `unit-details.test.tsx`: shows State, Starts at boot, Memory, Since, Main PID and the description; verb buttons only with `canManage`, disabled by the same rules; with `canViewLogs` it calls `readUnitLines` once when it opens and again on Refresh, and lists each line's time, priority and text, with "Open in Logs"; a failed read shows `listingText`; without View logs it shows "You need View logs in <group> to see log lines." and sends no request; `gone` shows "This unit is no longer listed." and keeps the values.

Run: `cd frontend && npx vitest run src/components/servers/services`. Expected: modules missing.

**Implement** per Appendix C6, with the `Table`, `Badge`, `Button`, `DropdownMenu` components the Processes tab uses (`process-table.tsx`, `row-menu.tsx`, `process-details.tsx` as models), `formatBytes` from `lib/metrics`, `formatStarted` from `lib/processes/format`, `TONE_CLASSES` from `lib/checks`.

Run again, `npx tsc --noEmit`, `npx eslint`: pass.

Commit: `feat(services): the unit table, its row menu and the details panel`.

### 14. The Services tab on the server page

**Files**: `frontend/src/components/servers/services/services-tab.tsx` (new), `src/components/servers/server-page.tsx`; tests `src/components/servers/services/__tests__/services-tab.test.tsx`, `src/components/servers/__tests__/server-page.test.tsx`.

**Tests first**
- `services-tab.test.tsx` (`apiFetch` mocked, fake timers, `next/navigation` mocked as the Processes tab test does):
  - lists running and failed units; "Show stopped units" adds the rest and writes `stopped=1` to the address (`router.replace("/servers/<id>?tab=services&stopped=1")`); typing filters and writes `q`; a header sorts and writes `sort`/`dir`; a row opens the panel and writes `unit`; an address with these values restores them;
  - lists again 5 s after the answer, not while hidden;
  - choosing Stop on a unit with `require_reason` asks for a required reason, posts `{verb:"stop", reason}`, closes, shows "Stop was sent to nginx.service at 14:02:41." and lists again at once;
  - a refusal `protected` shows the member sentence in the dialog;
  - a failed listing keeps the last rows greyed with the reason; `not_available` before any rows says systemd is not available; `truncated` says the list is cut at 1,000 units;
  - without `can_manage_services` there are no verbs; a selected unit missing from a new listing shows "This unit is no longer listed.";
  - "Updated 14:02:41" shows the answer's `read_at`.
- `server-page.test.tsx`: a Linux server with `can_view_processes` shows tabs in the order Processes, Performance, Services, Containers; without it there is no Services tab and `?tab=services` shows Overview; a Windows server has no Services tab.

Run: `cd frontend && npx vitest run src/components/servers/services src/components/servers/__tests__/server-page.test.tsx`. Expected: failures.

**Implement**
- `services-tab.tsx` per Appendix C7: `ServicesTab({ server, onDialogChange })`, named and default export.
- `server-page.tsx`: `Tab` gains `"services"`; the `tabs` list adds it with `can_view_processes`; a `ServicesTab = dynamic(() => import("@/components/servers/services/services-tab"), { ssr: false, loading: () => <Skeleton className="h-64" /> })` with the comment "The unit table loads only when the Services tab opens."; the tab button between Performance and Containers; the panel renders `<ServicesTab server={server} onDialogChange={setConnecting} />`. Update the page's doc comment.

Run again, `npx tsc --noEmit`, `npx eslint`: pass.

Commit: `feat(services): a Services tab lists a server's units and acts on them`.

### 15. The live part of the Containers tab

**Files**: `frontend/src/components/servers/checks/live-containers.tsx` (new), `src/components/servers/checks/containers-tab.tsx`, `src/components/servers/server-page.tsx`; tests `src/components/servers/checks/__tests__/live-containers.test.tsx` (new), `containers-tab.test.tsx`.

**Tests first**
- `live-containers.test.tsx` (`apiFetch` mocked, fake timers):
  - one table per Compose project with Name, Service, Image, State, Status, CPU, Memory and the menu; no Last seen column; CPU is a dash after the first listing and a share of one core after the second (`formatCpu`); memory `formatBytes` or a dash;
  - the menu offers Start, Stop, Restart with `can_manage_services` (disabled per `containerVerbsAllowed`) and "Open live logs" with `can_view_logs` (the link `ContainersTab` builds today); without either right, no menu;
  - Restart asks for an optional reason; with `require_reason`, Stop requires one; after 200 the line "Restart was sent to shop-web-1 at 14:02:41." shows and it lists again at once;
  - a failed listing shows the stored rows with dashes and "Could not read the server. The list is from 14:01:40; CPU and memory are not known." (the containers check's `checked_at`, local `clock`);
  - "Updated 14:02:41" for an ok listing; lists every 5 s while visible.
- `containers-tab.test.tsx`: the existing cases still pass unchanged without a `server` prop; with a `server` holding `can_view_processes` it renders the live table; with `can_view_processes` false it renders today's table.

Run: `cd frontend && npx vitest run src/components/servers/checks`. Expected: failures.

**Implement**
- `live-containers.tsx` per Appendix C8: `LiveContainers({ server, stored, check, now })`.
- `ContainersTab` gains an optional `server?: Server`; when `server?.can_view_processes` it renders `<CheckCard ...><LiveContainers .../></CheckCard>` instead of today's table. Update its doc comment.
- `server-page.tsx` passes `server={server}`.

Run again, then `npx vitest run src/components/servers src/lib src/hooks`, `npx tsc --noEmit`, `npx eslint` on the changed files: pass.

Commit: `feat(containers): the Containers tab shows live CPU and memory and acts on a container`.

### 16. Stack test: the Owner restarts a container and a unit through Caddy

**Files**: `backend/tests/test_stack.py`.

**Test** `test_the_owner_restarts_a_container_through_caddy(owner)`, after `test_the_owner_ends_a_runaway_process_through_caddy`:
- the same set-up as that test (authorize the backend's public key on `fake-server`, a group `workload-actions-stack`, server `fake-server-workloads` at `fake-server:22`, fetch and pin its host key);
- `_compose_with_fake_server("exec", "-T", "fake-server", "truncate", "-s", "0", "/var/log/fake-tools.log")`;
- `owner.get(f"/api/servers/{server_id}/containers/live", timeout=30)` is 200 with `status == "ok"` and a container whose `container_id` is `"1" * 64` (the image's `docker_ps` fixture);
- `owner.post(f"/api/servers/{server_id}/containers/{'1' * 64}/actions", json={"verb": "restart", "reason": "Stack check"}, timeout=90)` is 200 with `verb == "restart"`;
- `owner.post(f"/api/servers/{server_id}/units/cron.service/actions", json={"verb": "restart", "reason": "Stack check"}, timeout=90)` is 200;
- the tool log (`exec -T fake-server cat /var/log/fake-tools.log`) holds `docker [restart] [111…1]` and `systemctl [--no-pager] [--no-ask-password] [restart] [--] [cron.service]`;
- `_audit_of_server(server_id)` holds `("containers.action_sent", "success")` and `("units.action_sent", "success")`.

Run: `cd backend && megoocolab-runner services run stack -- uv run pytest -m stack tests/test_stack.py -k "restarts_a_container or runaway" -q`. Before steps 1–15 it would 404; now it passes.

Commit: `test(stack): the owner restarts a container and a unit through Caddy`.

### 17. Documentation: the two tabs, the eighth switch, what runs on a server

**Files**: `README.md`, `docs/server-setup.md`, `AGENTS.md`.

- `README.md`: where the access section says each group role carries seven switches, make it eight and describe Manage services and containers (Admin ticks it, Operator does not, the upgrade gives it to every role holding Manage processes). In the process manager section: the Services tab (View processes; running and failed units first, "Show stopped units", the details panel with the last 20 log lines for View logs, the verbs, Stop and Disable need a reason when the group asks for one); the Containers tab's live part (View processes; CPU where 100 % is one core, memory as `docker stats` counts it; a dash outside Docker's four cgroup places, for a stopped container and on the first listing); a unit or container with a protected process refuses every action; listings are background reads that stop with the tab or the session's idle limit; audit actions `units.action_sent`, `containers.action_sent`, `logs.unit_lines_read`, and that listings record nothing.
- `docs/server-setup.md`: what a listing runs as the platform account (`systemctl show '*.service'`, `systemctl list-unit-files --type=service`, `sudo megoo-ctl docker ps`, reads of `/sys/fs/cgroup`, `journalctl -u <unit> -n 20 -o json`, one read of `/proc` before an action), what an action runs (`sudo megoo-ctl systemctl <verb> <unit>`, `sudo megoo-ctl docker <verb> <id>`), and that megoo-ctl stays at version 2 (version 1 works too): no server needs the setup script again.
- `AGENTS.md`: in the security suites paragraph, the process-actions suite now also covers unit and container actions: a protected member refuses them, unreadable members refuse them, and Manage services and containers guards both routes.

Check: `grep -n 'seven' README.md AGENTS.md docs/server-setup.md` shows no stale count of switches.

Commit: `docs: the Services tab, live containers and the switch Manage services and containers`.

## Appendix A: server-side files

### A1. `backend/app/processes/units.sh`

```sh
# MegooITAdmin's unit listing (backend/app/processes/units.sh). The logs worker sends it on stdin to `sh -s` as the
# server's account: it reads systemd's view of every service, needs no privilege and writes no file. After the
# status line of app.collector.checks.parse it prints:
#   #B <boot time, seconds since the epoch>
#   the loaded units as `systemctl show` prints them: Key=Value lines, a blank line between two units
#   #F
#   the installed unit files: <name> <state> [<preset>]
#   #E
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
LC_ALL=C
export PATH LC_ALL
command -v systemctl > /dev/null 2>&1 || { echo '{"status":"not_available"}'; exit 0; }
echo '{"status":"ok"}'
printf '#B\t%s\n' "$(awk '$1 == "btime" { print $2 }' /proc/stat)"
timeout 10 systemctl show --no-pager \
  --property=Id,Description,LoadState,ActiveState,SubState,UnitFileState,MemoryCurrent,StateChangeTimestampMonotonic,MainPID \
  -- '*.service' || exit $?
echo '#F'
timeout 10 systemctl list-unit-files --type=service --no-legend --no-pager || exit $?
echo '#E'
```

### A2. Fake-server fixtures

`tools/fake-server/fixtures/systemctl_show` (matches the `systemctl_list-units` fixture):

```
Id=cron.service
Description=Regular background program processing daemon
LoadState=loaded
ActiveState=active
SubState=running
UnitFileState=enabled
MemoryCurrent=1048576
StateChangeTimestampMonotonic=5000000
MainPID=612

Id=ssh.service
Description=OpenBSD Secure Shell server
LoadState=loaded
ActiveState=active
SubState=running
UnitFileState=enabled
MemoryCurrent=4194304
StateChangeTimestampMonotonic=4000000
MainPID=812

Id=nginx.service
Description=A high performance web server and a reverse proxy server
LoadState=loaded
ActiveState=failed
SubState=failed
UnitFileState=enabled
MemoryCurrent=[not set]
StateChangeTimestampMonotonic=9000000
MainPID=0

Id=systemd-tmpfiles-clean.service
Description=Cleanup of Temporary Directories
LoadState=loaded
ActiveState=inactive
SubState=dead
UnitFileState=static
MemoryCurrent=[not set]
StateChangeTimestampMonotonic=0
MainPID=0
```

`tools/fake-server/fixtures/systemctl_list-unit-files`:

```
cron.service                   enabled  enabled
ssh.service                    enabled  enabled
nginx.service                  enabled  enabled
systemd-tmpfiles-clean.service static   -
getty@.service                 enabled  enabled
rsync.service                  disabled enabled
```

### A3. `backend/app/processes/containers.sh`

```sh
# MegooITAdmin's live container listing (backend/app/processes/containers.sh). The logs worker sends it on stdin to
# `sh -s` as the server's account. It lists Docker's containers through megoo-ctl, the account's only sudo command,
# then reads each one's CPU time and memory from the kernel's cgroup files, which any account may read: the two
# cgroup v2 places of Docker's documentation, then the two cgroup v1 ones. Read-only. After the status line of
# app.collector.checks.parse it prints:
#   #C <seconds since boot: the clock two listings' CPU times are compared on>
#   docker ps, one JSON object per line
#   #N
#   N <id> <CPU time, µs> <memory in use, bytes> <inactive file cache, bytes>   (each container whose cgroup was found)
#   #E
# MEGOO_CGROUP_ROOT replaces /sys/fs/cgroup in the tests; nothing sets it on a server.
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
LC_ALL=C
export PATH LC_ALL
CTL=/usr/local/sbin/megoo-ctl
root=${MEGOO_CGROUP_ROOT:-/sys/fs/cgroup}
command -v docker > /dev/null 2>&1 || { echo '{"status":"not_available"}'; exit 0; }
timeout 5 sudo -n "$CTL" version > /dev/null 2>&1 || { echo '{"status":"denied"}'; exit 0; }
listed=$(timeout 15 sudo -n "$CTL" docker ps) || exit $?
echo '{"status":"ok"}'
printf '#C\t%s\n' "$(cut -d' ' -f1 /proc/uptime)"
[ -z "$listed" ] || printf '%s\n' "$listed"
echo '#N'
key() { awk -v k="$1" '$1 == k { print $2; exit }' "$2" 2> /dev/null; }
for id in $(printf '%s\n' "$listed" | sed -n 's/.*"ID":"\([0-9a-f]\{64\}\)".*/\1/p'); do
  for dir in "$root/system.slice/docker-$id.scope" "$root/docker/$id"; do
    if [ -r "$dir/cpu.stat" ] && [ -r "$dir/memory.current" ]; then
      printf 'N\t%s\t%s\t%s\t%s\n' "$id" "$(key usage_usec "$dir/cpu.stat")" "$(cat "$dir/memory.current")" \
        "$(key inactive_file "$dir/memory.stat")"
      continue 2
    fi
  done
  for part in "system.slice/docker-$id.scope" "docker/$id"; do
    cpu=$root/cpuacct/$part mem=$root/memory/$part
    if [ -r "$cpu/cpuacct.usage" ] && [ -r "$mem/memory.usage_in_bytes" ]; then
      ns=$(cat "$cpu/cpuacct.usage")
      case $ns in ''|*[!0-9]*) continue 2 ;; esac
      printf 'N\t%s\t%s\t%s\t%s\n' "$id" "$((ns / 1000))" "$(cat "$mem/memory.usage_in_bytes")" \
        "$(key total_inactive_file "$mem/memory.stat")"
      continue 2
    fi
  done
done
echo '#E'
```

## Appendix B: backend contracts

### B1. `backend/app/processes/members.py`

```python
"""The members of a unit or a container: the processes whose cgroup path lies under its cgroup, in one sample of the
process table (feed.sh run once, as the server's account), and the first of them that is protected.

An action on a unit or a container ends or restarts its members, so one protected member refuses the action
(app.processes.protection decides, as for a process). A stopped unit or container has no members."""

MEMBERS_TIMEOUT = 15.0  # seconds feed.sh may take for one sample
MEMBERS_OUTPUT = 24 * 1024 * 1024  # bytes: 5,001 processes with command lines of up to 4,096 characters

@dataclass(frozen=True)
class Protected:
    name: str
    pid: int
    protection: str  # protection_of's rule

def sample_of(output: bytes) -> parse.Sample | None: ...      # the first whole Sample of Samples().feed(output)
async def read_sample(conn: client.Connection) -> parse.Sample | None:
    # client.run_script(conn, parse.FEED_SCRIPT, ["once"], timeout=MEMBERS_TIMEOUT, max_output=MEMBERS_OUTPUT);
    # exit status not 0, or truncated output: None
def of_unit(sample: parse.Sample, unit: str) -> list[parse.Raw]: ...          # a cgroup segment equals `unit`
def of_container(sample: parse.Sample, container_id: str) -> list[parse.Raw]: ...  # labels.container_id(segments, i) == container_id for some i
def first_protected(
    sample: parse.Sample, members: list[parse.Raw], *, platform_user: str, names: frozenset[str]
) -> Protected | None: ...  # by PID; ancestors = ancestor_accounts over the whole sample
```

### B2. `backend/app/processes/listing.py`

```python
UNITS_SCRIPT = Path(__file__).with_name("units.sh").read_bytes()
CONTAINERS_SCRIPT = Path(__file__).with_name("containers.sh").read_bytes()
LIST_TIMEOUT = 20.0          # seconds, used by the worker
MAX_OUTPUT = 2 * 1024 * 1024
MAX_UNITS = 1000
LINES = 20                   # a unit's last log lines in the details panel
CONTAINER_ID = re.compile(r"[0-9a-f]{64}")
NOT_SET = 2**64 - 1          # systemd's "no value" of MemoryCurrent

def check_unit(value: str) -> str:
    """The unit when it ends with ".service", passes app.logs.sources.UNIT and is not a template ("name@.service");
    ValueError otherwise."""

class Unit(BaseModel):
    model_config = ConfigDict(frozen=True)
    unit: str
    description: str
    state: UnitState            # app.logs.listing.UnitState, through unit_state(active, sub)
    sub: str
    enabled: str                # UnitFileState as systemd says it, cleaned; "" when unknown
    memory_bytes: int | None    # None: "[not set]", NOT_SET or not a number
    since: datetime | None      # btime + StateChangeTimestampMonotonic / 1e6, UTC; None when 0
    main_pid: int | None        # None when 0

class UnitsListing(CheckResult):
    units: tuple[Unit, ...]
    truncated: bool

class LiveContainer(BaseModel):
    model_config = ConfigDict(frozen=True)
    container_id: str
    name: str
    image: str
    compose_project: str | None
    compose_service: str | None
    state: str
    status: str
    cpu_usec: int | None        # None: not running, or its cgroup was not found
    memory_bytes: int | None    # max(0, usage - inactive file); None as cpu_usec

class ContainersListing(CheckResult):
    clock: float                # the server's seconds since boot
    containers: tuple[LiveContainer, ...]

class LogLine(BaseModel):
    time: datetime
    priority: str | None        # app.logs.sources.PRIORITIES word
    text: str

def parse_units(lines: list[bytes]) -> UnitsListing          # ValueError on a broken frame
def read_units(result: ScriptResult) -> UnitsListing | str   # 124 → "timeout"; else app.collector.checks.parse.read
def parse_containers(lines: list[bytes]) -> ContainersListing
def read_containers(result: ScriptResult) -> ContainersListing | str
def lines_argv(unit: str) -> list[str]                       # check_unit first
def read_lines(result: ScriptResult, read_at: datetime) -> list[LogLine] | str  # failure_of(exit); a cut last line dropped
```

`parse_units`: the first line is `#B\t<int>`; Key=Value blocks until `#F`; file lines until `#E`, which must be last. A block is kept when its `Id` passes `check_unit` and `LoadState != "not-found"`. A file line (`split()`, at least two fields) adds a unit not already loaded, passing `check_unit`: `state="inactive"`, `sub="dead"`, `enabled=<state>`, `description=""`, the rest None. Sorted by name; `truncated` when more than `MAX_UNITS`. Descriptions and states go through `clean()` (else "").

`parse_containers`: `#C\t<float>` first; JSON lines until `#N` go through `app.collector.checks.parse.containers`; `N` lines (five tab-separated fields, all numbers but the id) until `#E`, which must be last; numbers apply only to a container whose `state == "running"`.

### B3. `backend/app/processes/protocol.py` additions

```python
def listing_channel(request_id: str) -> str:
    return f"processes:listing:{request_id}"

class ListingRequest(BaseModel):
    type: Literal["listing"]
    request_id: str = Field(pattern=HEX32)
    server_id: UUID
    what: Literal["units", "containers"]

class UnitLinesRequest(BaseModel):
    type: Literal["unit_lines"]
    request_id: str = Field(pattern=HEX32)
    server_id: UUID
    unit: str                       # field_validator: listing.check_unit

class UnitsListed(BaseModel):
    type: Literal["units_listed"]
    request_id: str
    read_at: datetime
    truncated: bool
    units: list[Unit]

class ContainersListed(BaseModel):
    type: Literal["containers_listed"]
    request_id: str
    read_at: datetime
    clock: float
    containers: list[LiveContainer]

class UnitLinesRead(BaseModel):
    type: Literal["unit_lines_read"]
    request_id: str
    read_at: datetime
    lines: list[LogLine]

class ListingFailed(BaseModel):
    type: Literal["listing_failed"]
    request_id: str
    reason: str

REQUEST = TypeAdapter(Annotated[WatchRequest | DetailsRequest | ListingRequest | UnitLinesRequest, Field(discriminator="type")])
LISTING = TypeAdapter(Annotated[UnitsListed | ContainersListed | UnitLinesRead | ListingFailed, Field(discriminator="type")])
```

### B4. `backend/app/processes/worker/lister.py`

Module docstring: the process hub's Lister answers the routes' listing and log-line requests; each request is checked again in the database (`refusal_of`); one read runs per `(server, what, unit)` however many ask, and an answer is reused for `cache_for` seconds so several viewers share one read; at most `max_listings` at once, each within `timeout`, sign-in included, on the server's shared connection (`Links.use`); the answer goes to the request's own channel.

```python
Key = tuple[UUID, str, str | None]       # server, "units" | "containers" | "lines", the unit for lines

def refusal_of(server: Server | None) -> str | None   # moved from hub._refusal, same rules

class Lister:
    def __init__(self, sessions, valkey, links, *, max_listings=4, cache_for=2.0, timeout=20.0, clock=time.monotonic): ...
    def submit(self, request: ListingRequest | UnitLinesRequest) -> None
    async def answer(self, request) -> UnitsListed | ContainersListed | UnitLinesRead | ListingFailed
    async def stop(self) -> None
    # _flight/_landed exactly as app.logs.worker.lister (shield, cache only good results, prune old entries)
    async def _read(self, server, what, unit) -> UnitsListing | ContainersListing | tuple[datetime, list[LogLine]] | str:
        # async with self._slots, asyncio.timeout(self._timeout), self._links.use(server) as conn:
        #   units:      client.run_script(conn, UNITS_SCRIPT, timeout=..., max_output=MAX_OUTPUT) → read_units
        #   containers: client.run_script(conn, CONTAINERS_SCRIPT, ...) → read_containers
        #   lines:      client.run_command(conn, lines_argv(unit), ...) → read_lines
        # TimeoutError → "timeout"; ConnectionRefused → .detail; SshFailure → .reason; other → log, "failed"
```

The cached value keeps its own `read_at`, so a shared answer says when it was read.

### B5. `backend/app/core/ask.py`

```python
"""Asking a worker over Valkey pub/sub: subscribe to the request's own channel, publish the request, wait for the
answer that carries the request's id. Shared by the log listings and the process listings."""

CONFIRM_TIMEOUT = 5.0  # seconds Valkey has to confirm the subscription

async def ask(requests: str, channel: str, request: BaseModel, answers: TypeAdapter[T], *, request_id: str,
              timeout: float) -> T | None:
    """The first message on `channel` that validates as `answers` and whose request_id is `request_id`; None when
    Valkey fails, nobody receives the request, or no answer comes within `timeout`."""
```

The body is today's `ask_worker` loop (valkey_client RuntimeError → None, subscribe confirm, publish == 0 → None, ValkeyError/OSError/TimeoutError → None, `finally` closes pubsub and client).

### B6. Listing routes and schemas

```python
# schemas.py
ListingStatus = Literal["ok", "not_available", "denied", "timeout", "failed", "worker_unavailable",
                        "host_key_not_pinned", "host_key_changed", "unreachable", "key_refused", "ssh_error"]
LISTING_STATUSES: tuple[str, ...] = get_args(ListingStatus)

class UnitsOut(BaseModel):
    status: ListingStatus
    read_at: datetime | None
    truncated: bool
    require_reason: bool      # the group's "Require a reason": Stop and Disable then need one
    units: list[Unit]

class LiveContainersOut(BaseModel):
    status: ListingStatus
    read_at: datetime | None
    clock: float | None
    require_reason: bool      # Stop then needs one
    containers: list[LiveContainer]

class UnitLinesOut(BaseModel):
    status: ListingStatus
    read_at: datetime | None
    lines: list[LogLine]
```

```python
# listing_router.py
router = APIRouter()
viewer = Depends(require_grant(Permission.VIEW_PROCESSES, group=group_of_server))
log_viewer = Depends(require_grant(Permission.VIEW_LOGS, group=group_of_server))
ANSWER_TIMEOUT = 25.0
Unit = Annotated[str, Path(...)]  # validated by check_unit in a dependency or AfterValidator → 422

@router.get("/servers/{server_id}/units", dependencies=[viewer]) -> UnitsOut
@router.get("/servers/{server_id}/containers/live", dependencies=[viewer]) -> LiveContainersOut
@router.get("/servers/{server_id}/units/{unit}/log-lines", dependencies=[log_viewer]) -> UnitLinesOut
    # records Event(action=LOGS_UNIT_LINES_READ, target server, context group, result success|failure,
    #               result_detail={"unit": unit, "status": status}) with record(db, ...)

async def _ask(request) -> UnitsListed | ContainersListed | UnitLinesRead | str:
    # ask(processes REQUESTS, listing_channel(id), request, LISTING, request_id=id, timeout=ANSWER_TIMEOUT)
    # None → "worker_unavailable"; ListingFailed → its reason when in LISTING_STATUSES and not "ok", else "failed";
    # an answer of the wrong type → "failed"
```

A failure answers 200 with the status, empty lists and `read_at` None. Only access answers with an error status.

### B7. Actions

```python
# schemas.py
class _Reasoned(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str | None = None   # the validator moved from _ActionIn

class _ActionIn(_Reasoned):     # unchanged fields: start
    ...

class UnitActionIn(_Reasoned):
    verb: Literal["start", "stop", "restart", "reload", "enable", "disable"]

class ContainerActionIn(_Reasoned):
    verb: Literal["start", "stop", "restart"]

class WorkloadActionOut(BaseModel):
    name: str        # the unit, or the container's name (else its id's first 12 characters)
    verb: str
    at: datetime
```

```python
# audit.py
UNITS_ACTION_SENT = "units.action_sent"
CONTAINERS_ACTION_SENT = "containers.action_sent"
WORKLOAD_ACTIONS = frozenset({UNITS_ACTION_SENT, CONTAINERS_ACTION_SENT})
```

```python
# workload_actions.py
CTL_TIMEOUT = 60.0
CTL_OUTPUT = 4096
UNIT_NEED_REASON = frozenset({"stop", "disable"})
CONTAINER_NEED_REASON = frozenset({"stop"})
UNIT_NOT_FOUND = 5   # systemctl's exit status for an unknown unit

class ActionRefused(Exception):
    def __init__(self, reason: str, *, member: Protected | None = None, exit_status: int | None = None): ...

async def refused_response(request: Request, refused: ActionRefused) -> JSONResponse:
    # 409 {"detail": reason} plus {"member": {"name", "pid", "protection"}} when there is one

@dataclass(frozen=True)
class _Workload:
    event: str
    name: str
    detail: dict                                     # {"unit": ...} or {"container_id": ..., "name": ...}
    members: Callable[[parse.Sample], list[parse.Raw]]
    call: list[str]                                  # after CTL: ["systemctl", verb, unit] or ["docker", verb, id]
    need_reason: bool
    not_found: int | None

async def act_on_unit(db, request, user, server_id, unit, body: UnitActionIn) -> WorkloadActionOut
async def act_on_container(db, request, user, server_id, container_id, body: ContainerActionIn) -> WorkloadActionOut
    # name: the stored Container row's name for (server_id, container_id), else None in the event and id[:12] shown

async def _act(db, request, user, server, group, workload, verb, reason) -> WorkloadActionOut:
    # 1. group.session_require_reason and workload.need_reason and reason is None → reason_required
    # 2. open_connection(server, actor=actor, source=source_of(request, auth_method="password", mfa=True))
    # 3. (await client.setup_of(conn)).version is None → denied
    # 4. sample = await members.read_sample(conn); None, sample.header.hidden or sample.truncated → members_unreadable
    # 5. names_of(db, [group.id]); first_protected(...) → protected, with the member
    # 6. client.run_command(conn, ["sudo", "-n", CTL, *workload.call], timeout=CTL_TIMEOUT, max_output=CTL_OUTPUT)
    # 7. exit 0 → sent; exit == workload.not_found → unit_not_found; else failed with exit_status
    # ConnectionRefused → .detail; SshFailure (ScriptTimeout included: "timeout") → .reason
    # refusal: record_alone(failure event) then raise ActionRefused; success: record(db, success event)
    # event: target server, context {"server_group_id"}, reason, result_detail {**detail, "verb", "result",
    #        ["exit_status"], ["member": {"name", "pid", "protection"}]}; never a command line
```

## Appendix C: frontend contracts

### C1. `frontend/src/lib/units/*`

```ts
// listing.ts
export type UnitState = "running" | "failed" | "active" | "inactive" | "activating" | "deactivating" | "reloading" | "unknown";
export type Unit = { unit: string; description: string; state: UnitState; sub: string; enabled: string;
  memory_bytes: number | null; since: string | null; main_pid: number | null };
export type UnitsAnswer = { status: ListingStatus; read_at: string | null; truncated: boolean; require_reason: boolean; units: Unit[] };
export type LogLine = { time: string; priority: string | null; text: string };
export type UnitLinesAnswer = { status: ListingStatus; read_at: string | null; lines: LogLine[] };
export function readUnits(serverId: string): Promise<UnitsAnswer>;            // background: true
export function readUnitLines(serverId: string, unit: string): Promise<UnitLinesAnswer>;

// view.ts
export type UnitSortKey = "unit" | "state" | "enabled" | "memory" | "since";
export type UnitView = { q: string; stopped: boolean; sort: UnitSortKey; dir: "asc" | "desc"; unit: string | null };
export const DEFAULT_UNIT_VIEW: UnitView = { q: "", stopped: false, sort: "unit", dir: "asc", unit: null };
export function unitViewFrom(params: URLSearchParams): UnitView;
export function unitQueryOf(view: UnitView): string;     // q, stopped=1, sort, dir, unit; defaults left out
export function shownFirst(unit: Unit): boolean;         // running, failed, activating, deactivating, reloading
export function visibleUnits(units: Unit[], view: UnitView): Unit[];  // default sort: failed first, then by name

// actions.ts
export type UnitVerb = "start" | "stop" | "restart" | "reload" | "enable" | "disable";
export const UNIT_VERBS: readonly UnitVerb[] = ["start", "stop", "restart", "reload", "enable", "disable"];
export const UNIT_VERB_TEXTS: Record<UnitVerb, { button: string; what: string; needsReason: boolean; destructive: boolean }>;
//   start "Start" "Starts the unit now."; stop "Stop" "Stops the unit and every process in it." (reason, destructive);
//   restart "Restart" "Stops the unit and starts it again."; reload "Reload" "Asks the unit to read its settings again
//   without stopping."; enable "Enable" "Starts the unit at every boot. It does not start it now."; disable "Disable"
//   "Stops starting the unit at boot. It does not stop it now." (reason)
export function unitVerbsAllowed(unit: Unit): Record<UnitVerb, boolean>;
//   up = running | active | activating | reloading; down = inactive | failed
//   start: !up; stop: !down; reload: !down; restart: true;
//   enable: enabled not in ("enabled", "static", "masked"); disable: enabled not in ("static", "masked")
export function sendUnitAction(serverId: string, unit: string, body: { verb: UnitVerb; reason: string | null }): Promise<ActionDone>;
```

Dialog title: `` `${button} ${unit}?` ``.

### C2. `frontend/src/lib/workloads.ts`

```ts
export type ListingStatus = "ok" | "not_available" | "denied" | "timeout" | "failed" | "worker_unavailable"
  | "host_key_not_pinned" | "host_key_changed" | "unreachable" | "key_refused" | "ssh_error";
export type ActionDone = { name: string; verb: string; at: string };
export type ProtectedMember = { name: string; pid: number; protection: string };
export function memberOf(error: ApiError): ProtectedMember | null;
export function refusalText(detail: string, name: string, member: ProtectedMember | null): string;
export function doneText(button: string, name: string, at: string): string;  // "<button> was sent to <name> at HH:MM:SS."
export function listingText(status: Exclude<ListingStatus, "ok">, what: "units" | "containers"): string;
```

Refusals: `protected` "<name> runs <member> (PID <pid>), a protected process. Nothing was sent." (without a member: "<name> runs a protected process. Nothing was sent."); `members_unreadable` "The server hides other accounts' processes or has too many to read, so protected processes cannot be checked. Nothing was sent."; `reason_required` "This group asks for a reason."; `denied` "The server refused megoo-ctl. Run the setup script on this server again."; `unit_not_found` "systemd does not know this unit any more."; `timeout` "The server did not answer within 60 seconds. The action may still finish; the list will show it."; `failed` "The server reported a failure. The unit's last log lines may say why."; otherwise `messageFor(detail)`.

Listing texts: `not_available` "systemd is not available on this server." / "Docker is not installed on this server."; `denied` "The server refused megoo-ctl. Run the setup script on this server again."; `worker_unavailable` "The logs worker is not running, so the server cannot be read."; `timeout` "The server did not answer in time."; others `messageFor(status)`.

### C3. `frontend/src/hooks/use-listing.ts`

```ts
export const LISTING_EVERY_MS = 5_000;
/** Reads at once while `active` and the tab is visible, then again `everyMs` after each answer, so a slow server is never
 * asked faster than it answers. A hidden tab reads nothing and reads at once when it is visible again. `again()` reads
 * now. A failed read keeps the last answer and sets `failed` (ApiError's detail, else "error"); a late answer of an older
 * read is dropped. */
export function useListing<T>(read: () => Promise<T>, active: boolean, everyMs?: number):
  { answer: T | null; failed: string | null; again: () => void };
```

### C4. `frontend/src/lib/containers/*`

```ts
// live.ts
export type LiveContainer = { container_id: string; name: string; image: string; compose_project: string | null;
  compose_service: string | null; state: string; status: string; cpu_usec: number | null; memory_bytes: number | null };
export type LiveAnswer = { status: ListingStatus; read_at: string | null; clock: number | null; require_reason: boolean;
  containers: LiveContainer[] };
export type LiveRow = Omit<LiveContainer, "cpu_usec"> & { cpu: number | null };
export function readLive(serverId: string): Promise<LiveAnswer>;   // background: true
export function cpuBetween(previous: LiveAnswer | null, next: LiveAnswer): Map<string, number | null>;
//   (next.cpu_usec - prev.cpu_usec) / ((next.clock - prev.clock) * 1e6) * 100, one decimal; null when either is
//   missing, not "ok", the clock did not advance, or the CPU time went down
export function liveRows(stored: Container[], answer: LiveAnswer | null, cpu: Map<string, number | null>):
  { rows: LiveRow[]; live: boolean };

// actions.ts
export type ContainerVerb = "start" | "stop" | "restart";
export const CONTAINER_VERBS: readonly ContainerVerb[] = ["start", "stop", "restart"];
export const CONTAINER_VERB_TEXTS: Record<ContainerVerb, { button: string; what: string; needsReason: boolean; destructive: boolean }>;
//   start "Starts the container."; stop "Stops the container and every process in it." (reason, destructive);
//   restart "Stops the container and starts it again."
export function containerVerbsAllowed(state: string): Record<ContainerVerb, boolean>;
//   start: state !== "running"; stop: !["exited", "created", "dead"].includes(state); restart: true
export function sendContainerAction(serverId: string, containerId: string, body: { verb: ContainerVerb; reason: string | null }): Promise<ActionDone>;
```

### C5. `ConfirmDialog` props

```ts
type ConfirmProps = {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;                 // "Stop nginx.service?"
  what: string;                  // the verb's text
  button: string;                // "Stop"
  destructive: boolean;
  reasonRequired: boolean;       // require_reason && the verb needs a reason
  facts: { label: string; value: string }[];   // State, Starts at boot… / Image, State, Compose project…
  targetName: string;            // for refusalText
  send: (reason: string | null) => Promise<ActionDone>;
  onDone: (done: ActionDone) => void;           // the dialog has closed by then
};
```

### C6. Services components

```ts
UnitMenu({ serverId, unit, canManage, canViewLogs, onVerb }: { serverId: string; unit: Unit; canManage: boolean;
  canViewLogs: boolean; onVerb: (verb: UnitVerb) => void })
UnitTable({ units, view, selected, stale, canManage, canViewLogs, serverId, onSort, onSelect, onVerb })
UnitDetails({ server, unit, gone, canManage, onVerb, onClose }: { server: Server; unit: Unit; gone: boolean;
  canManage: boolean; onVerb: (verb: UnitVerb) => void; onClose: () => void })
```

State badge tones: failed pink, running green, activating/deactivating/reloading amber, others muted (`TONE_CLASSES`).

### C7. `ServicesTab`

- View from `useSearchParams()` through `unitViewFrom`; changes through `router.replace(`/servers/${server.id}?tab=services` + (query ? `&${query}` : ""))`.
- `useListing(() => readUnits(server.id), true)`; keeps the last `ok` answer's units as the rows; a later non-ok answer or `failed` greys them and shows `listingText` in an Alert; before any rows it shows only the Alert.
- Toolbar: search input (label "Filter units"), Switch "Show stopped units", "Updated HH:MM:SS" from `read_at`; "The list is cut at 1,000 units." when `truncated`.
- Selected unit: `view.unit`; if it is missing from the rows the panel keeps the last values it saw with `gone`.
- A verb opens `ConfirmDialog` with `reasonRequired = answer.require_reason && UNIT_VERB_TEXTS[verb].needsReason`, `send = (reason) => sendUnitAction(server.id, unit.unit, { verb, reason })`; `onDone` shows `doneText(...)` above the table and calls `again()`. `onDialogChange` is told when the dialog opens or closes (the server page pauses its own refresh, as for Processes).
- Verbs only when `server.can_manage_services`; log lines only when `server.can_view_logs`.

### C8. `LiveContainers`

- Props `{ server: Server; stored: Container[]; check: ServerCheck<"containers">; now: Date }`.
- `useListing(() => readLive(server.id), true)`; keeps the previous ok answer in a ref for `cpuBetween`; `liveRows(stored, answer, cpu)`; `groupContainers(rows)` for the sections.
- When `live` is false and stored rows exist: "Could not read the server. The list is from HH:MM:SS; CPU and memory are not known." (`check.checked_at`); when the listing status is `not_available`/`denied`, `listingText` instead.
- Row menu: verbs with `server.can_manage_services` (disabled per `containerVerbsAllowed`), "Open live logs" with `server.can_view_logs` (same address as today's Logs link). Dialog facts: Image, State, Compose project; `reasonRequired = answer.require_reason && verb === "stop"`.

## Final verification

From the repository root:

- Backend, the full suite as the project documents it (no pytest-xdist is installed, so there is no parallel form): `cd backend && megoocolab-runner services run test -- uv run pytest`
- Container start-up: `cd backend && megoocolab-runner services run image -- uv run pytest -m docker`
- Security suites: `make test-security`
- Stack, which holds the task's "done when" (`test_the_owner_restarts_a_container_through_caddy`): `cd backend && megoocolab-runner services run stack -- uv run pytest -m stack`
- Migration round trip: `cd backend && megoocolab-runner services run migrate -- sh -c 'uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head'`
- Frontend: `cd frontend && npx tsc --noEmit && npm run lint && npm test`, then `megoocolab-runner services run web -- npm run test:image`
- Manual, for the Owner (cannot run in the checks): on a machine with systemd and about 300 units, time `systemctl show --property=Id,Description,LoadState,ActiveState,SubState,UnitFileState,MemoryCurrent,StateChangeTimestampMonotonic,MainPID -- '*.service'`. If one listing is heavy, the Services tab's interval goes to 10 seconds (`useListing(..., 10_000)`), as the design's risk says.
- Release note at release time (the design's open thread): the upgrade gives Manage services and containers to every role holding Manage processes.
