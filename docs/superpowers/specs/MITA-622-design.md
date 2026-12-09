# MITA-622 design: the backend tests run in parallel, one test set per worker

## Goal

`megoocolab-runner services run test -- uv run pytest -q -n auto` runs the whole backend suite on up to 8 workers
and finishes in 15 minutes or less on the workstation, instead of 60–87 minutes. A run without `-n` behaves exactly
as today.

## Terms

- **Test set**: the containers `megoocolab-runner services run test` starts: PostgreSQL, Valkey, the fake server,
  the fake desktop and guacd. Avoid "stack" (that is the whole product).
- **Worker**: one pytest-xdist process, named gw0, gw1, … by xdist. Avoid "shard" and "node".
- **Extra set**: a copy of the `test` table in `megoocolab.toml` under the name `test-1`, `test-2`, …, which one
  worker starts for itself. Avoid "replica" and "instance".
- **Holder**: the small command a worker runs inside its extra set. It reports the set's variables and keeps the set
  alive until the worker lets go.

## Decisions

### Locked decisions

**1. Each worker gets a whole test set, not only a database.**

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **A whole test set per worker** | good | good | mixed | mixed |
| A database per worker, the rest pinned | mixed | mixed | poor | good |

- Weakest axis of the choice: cost. Every worker runs five containers, so a run with 8 workers holds about 40
  containers while it lasts. Its risk is "could break", not "hard to undo": tests that depend on timing may fail more
  often on a loaded machine.
- Rejected, a database per worker (what the task text says): the database is one of five things the tests share
  (see Verified facts). The tests that use the fake server, the fake desktop or the Valkey channels would all have
  to run in one worker, and the migration and role tests alone afterwards. The speed-up is then capped by that one
  worker, and a new test that is not pinned would fail now and then with no clear cause.

### Routine choices

- How a worker gets its set (your answer): worker gw0 uses the set the command was started in; every other worker gwK
  starts the extra set `test-K` through the runner. Rejected: one set with N copies of every service (all copies
  start even for `-n 2`, and a second command to learn), and waiting for a runner option (it does not exist in
  runner 0.12.0 or 0.14.0).
- Most workers in one run: 8 (your answer). `megoocolab.toml` declares `test-1` … `test-7`. `-n auto` means the
  CPU count, never above 8.
- The CI backend job runs with `-n auto` (your answer).
- `make test` and `make test-security` run the backend tests with `-n auto` (your answer).
- `[tests.full]` is left out of this task (your answer). See Deferred.
- `-n` and `-n auto` stay out of `addopts`: a run without `-n`, `-m docker` and `-m stack` stay as they are.
- Whole files go to one worker (xdist's `loadfile`), unless the command names another `--dist`. Tests inside a file
  keep today's order, so parallel runs add as little new order dependence as possible.
- A focused run of one or a few files stays without `-n`: starting extra sets costs more than it saves there.
- A failing test is fixed by making it set up its own state. No reruns, no pinning of order, no skips.

## Verified facts

- `backend/pyproject.toml`: no pytest-xdist; `addopts = "-m 'not docker and not stack'"`.
- `backend/tests/conftest.py:50`: `pytest_configure` copies `TEST_DATABASE_URL` and the five role URLs,
  `TEST_VALKEY_URL` and `TEST_GUACD_PORT` into the app's variables. `:134`, `:356`, `:410`, `:418` are the session
  fixtures (`database_at_head`, `platform_ssh_key`, `fake_server`, `fake_desktop`).
- What the tests share today, besides the database:
  - Postgres roles belong to the server. `tests/test_migrations.py` (48 tests) downgrades below 0003, 0009, 0012,
    0020 and 0024, and each of those runs `DROP ROLE` (for example `migrations/versions/0003_api_role.py:40`).
    `tests/test_db_roles.py` changes the roles' passwords. `tests/security/test_audit_tamper.py:81` runs
    `ALTER ROLE megooitadmin_api SET session_replication_role = replica`.
  - The fake server is one container. `platform_ssh_key` makes a key per pytest process and
    `tools/fake-server/authorize-key` overwrites `authorized_keys`. `tests/fake_server.py` also pauses and restarts
    the container, swaps its host key, kills sessions and counts processes. 70 test files use it.
  - The fake desktop is one container: `tests/fake_desktop.py` swaps its certificate and reads its clipboard.
    16 files.
  - Valkey channels are global: `logs:requests`, `logs:worker` (`app/logs/protocol.py:17`) and `processes:requests`
    (`app/processes/protocol.py:19`). A Valkey database number does not separate pub/sub.
- `tests/fake_server.py:180` and `tests/fake_desktop.py:65` find their containers through `SSH_PORT`, `RDP_PORT`,
  `VNC_PORT`, `TEST_GUACD_PORT` and `MEGOO_SERVICES_PROJECT`. So a worker that sets these variables to its own
  set's values needs no other change in the tests.
- `megoocolab.toml`: `[services.test]` has four Compose files, six ports and seven `env` entries.
- The runner (answer MC-Q12, the same in 0.12.0 and 0.14.0; CI pins 0.12.0 in `.github/workflows/ci.yml:19`):
  a second `services run test` in one worktree is refused with exit 125; different set names may run at once with
  no limit; a command started by `services run test` may call `services run <another set>`; that set is removed
  when its command ends and swept when its process dies; the nested run shares the record folder
  (`MEGOO_SERVICES_DIR`). Set names hold up to 20 characters.
- The runner's design (Knowledge Base, MC-52): the command gets its input and output passed through, and a stop
  signal is passed to the command before everything is removed.
- pytest-xdist (its documentation): the hook `pytest_xdist_auto_num_workers` decides what `-n auto` means; the hook
  `pytest_xdist_make_scheduler` chooses the scheduler; each worker runs its own session fixtures; a crashed worker
  is replaced by a new one.
- Tests pin the commands: `tests/test_workflows.py:18` (the CI backend command) and `tests/test_makefile.py:441`
  (the `test-security` line). `tests/test_workflows.py:104` checks that the sets CI names are in `megoocolab.toml`;
  extra sets do not break it.
- The documented command lives in `AGENTS.md` ("Checks") and `Makefile:214` and `:222`. `README.md` has no test
  command. `CLAUDE.md` only includes `AGENTS.md`.
- Recorded serial runs take 58 to 87 minutes (the organization's memory). Nothing records the time per file.

## Architecture

1. **Dependency.** `pytest-xdist` joins the `dev` group of `backend/pyproject.toml` (`uv add --dev pytest-xdist`),
   with `uv.lock`.
2. **Extra sets.** `megoocolab.toml` gains `[services.test-1]` … `[services.test-7]`. Each has the same `compose`,
   `ports` and `env` as `test`. Its description says that the tests start it themselves and that nobody runs it by
   hand (the runner shows descriptions to agents).
3. **`backend/tests/worker_sets.py`** (new, one purpose: a worker's own set). It has two sides:
   - For the worker: which extra set belongs to a worker id (none for gw0 and for a run without `-n`, `test-K` for
     gwK), the most workers allowed (1 plus the number of extra sets, read from `megoocolab.toml`, never a second
     constant), `start`, and `release`.
   - The holder, run as `megoocolab-runner services run test-K -- python worker_sets.py hold <file>`. It writes the
     set's variables to the file as JSON: every name in the set's `ports` and `env`, plus `MEGOO_SERVICES_PROJECT`.
     Then it waits until its input ends or a stop signal arrives.
4. **`backend/tests/conftest.py`.**
   - `pytest_configure`, in a worker that has an extra set: start the set and put its variables into the
     environment first. The existing lines then read `TEST_*` as today. Nothing else in the file changes meaning.
   - `pytest_unconfigure`, in that worker: release the set and wait until the runner has removed it.
   - `-n auto` means the CPU count, at most the most workers allowed.
   - A run that asks for more workers stops before any test.
   - Whole files per worker by default.
   - The xdist hooks are optional hooks, so the file still loads when xdist is switched off.
5. **Commands.**
   - `Makefile`: the backend line of `test` and the line of `test-security` get `-n auto`.
   - `.github/workflows/ci.yml`: the backend job runs `megoocolab-runner services run test -- uv run pytest -n auto`,
     and its comment gives the measured time.
   - `AGENTS.md`, "Checks": the whole suite is `megoocolab-runner services run test -- uv run pytest -q -n auto`.
     It says what the extra sets are, that 8 is the limit, that a focused run goes without `-n`, and that nobody
     starts `test-K` by hand.
6. **Repeat failures.** After the parallel run works, each file on the task's list is run under `-n auto` three
   times: `test_db_privileges.py`, `test_secret_api.py`, `test_vault_redactor.py`, `test_audit_coverage.py`,
   `test_server_secret_grants.py` and `test_makefile.py`. A failure is reproduced by running, without `-n`, the
   files its worker ran before it, in that order (`-v` prints the worker of each test). The fix makes the test, or
   the fixture it uses, set up its own state.
7. **Times.** One serial run with `--durations=50` before any change, then three parallel runs after. The times go
   into the pull request and the CI comment.
8. **Only if the suite still takes more than 15 minutes:** use the durations to act, in this order. First split a
   file that alone takes longer than the whole target. Then switch off durability for the throwaway test database
   in `tools/test-services/docker-compose.yml` (the plan first checks that the image accepts the setting).

## Data and interfaces

- `megoocolab.toml`: seven new tables `services.test-1` … `services.test-7`, each with its `env` table.
- `worker_sets.py hold <file>`: the file is JSON, one object of variable names and values. It lives in a fresh
  private temporary folder of the worker and holds only the throwaway test values of `megoocolab.toml`.
- Exit code 2, with one line, when:
  - `-n` asks for more than 8 workers: the line names the limit and `megoocolab.toml`;
  - an extra set cannot start: the line names the set and the file with the runner's output;
  - a worker has no extra set (a replacement for a crashed worker).
- No change to the app, the migrations, the Compose files or the runner.

## Error handling and edge cases

- **No `-n`, or `-n 0`:** nothing starts, nothing changes.
- **`-n 1`:** one worker, gw0, on the command's own set.
- **`-m docker` or `-m stack` with `-n`:** no extra set starts: those runs have no test database, as today.
- **`uv run pytest -n auto` without `services run`:** stops at once with today's message (`TEST_DATABASE_URL is not
  set`), before any worker starts.
- **An extra set does not start** (a build error, a container that never gets healthy, or the set is still held by
  a run that was killed): the worker stops the run and shows the runner's output. For a held set the message names
  `megoocolab-runner services clean`.
- **Start-up time:** the workers start their sets at the same time. The images were already built for the command's
  own set, so the extra builds come from Docker's cache. A set that is not ready after 10 minutes counts as failed.
- **A worker is killed:** its holder sees its input end and exits, and the runner removes the set. If that fails,
  the runner's own sweep and its end-of-run cleanup remove it.
- **Ctrl+C:** the runners get the signal too, pass it to their holders and remove their sets. Releasing a set twice
  is harmless.
- **A worker crashes and xdist replaces it:** the new worker has no extra set and stops the run with a clear line.
  The run had already failed with the crash.
- **The extra sets drift from `test`:** a test fails and names the table and the key.
- **Two parallel runs in one worktree:** impossible, as today: the runner refuses the second `services run test`.

## Testing

Tests are written first.

- `worker_sets.py`, without Docker:
  - the set of each worker id, and the limit;
  - the holder writes exactly the set's variables and ends when its input ends;
  - `start` against a fake `megoocolab-runner` on `PATH` (as `tests/test_makefile.py` fakes its programs): a set
    that starts, one refused with exit 125, and one that never reports.
- `megoocolab.toml`: every `test-K` equals `test` apart from its description, and they are numbered from 1 with no
  gap.
- The pinned commands: `tests/test_workflows.py` and `tests/test_makefile.py` expect `-n auto`.
- `-n` above the limit exits with code 2 before any worker starts.
- With real containers:
  - `-n 2` over one file that uses the fake server and one that does not: both pass, the two workers report
    different `MEGOO_SERVICES_PROJECT` values, and `docker ps -a` shows no `test-1` container afterwards;
  - a worker killed in the middle of a run leaves no container once the command has ended.
- Acceptance:
  - the whole suite with `-n auto` passes three times in a row, with the same number of passed tests as the serial
    run and no test that fails in only some of the runs;
  - the whole suite without `-n` passes;
  - `-m docker`, `-m stack` and `make test-security` pass;
  - the serial and the parallel times are recorded, and the parallel time is 15 minutes or less.

## Risks

- **The workstation cannot carry 8 sets** (its CPU count and memory could not be read in the brainstorm). Sign:
  sets that do not get healthy, or timeouts in the desktop and collector tests that pass alone. Answer: fewer
  workers, with `-n 4` or a lower limit (fewer extra sets).
- **Tests that depend on timing fail more often under load.** Known ones: collector samples while down, the log
  socket worker's cap, guacd's read-only join, the desktop watch owner, VNC garbage. Sign: a test that fails in one
  of the three runs. It is then fixed, not rerun.
- **How the runner hands input and signals to the holder** is taken from its design text, not yet from its code
  (question MC-Q14 is open). The plan's first step proves hold and release on the real runner before anything is
  built on it. If the input does not reach the holder, the holder ends on the stop signal alone and watches the
  worker's process id.
- **The CI runner has 4 CPUs.** Four sets may gain little there. Sign: the backend job is not faster than before.
  CI then goes back to a run without `-n`; the workstation keeps the gain.
- **A file that takes very long on its own** (48 migration tests in one file) bounds the whole run. The durations
  of the first run show it; step 8 of the architecture is the answer.

## Deferred

- **`[tests.full]` in `megoocolab.toml`.** Reopen when MegooColab's MC-321 ships and its shape is known (question
  MC-Q13 was withdrawn without an answer).
- **A runner option that runs one set several times** (`--instance` or similar). It would replace the seven copied
  tables. Reopen when MegooColab offers it.

## Open threads

- MC-Q14 (to MegooColab): does the holder read the runner's input directly, what the runner does on a stop signal,
  and may seven sets start at the same moment. The answer is for the plan.
- The workstation's CPU count and memory are not known to this design. The limit of 8 is your choice, not a
  measurement.

## Out of scope

- The frontend tests, and the `-m docker` and `-m stack` suites: they stay as they are.
- Changes to the app, the migrations or the runner.
- Rewriting tests so that they could share one fake server or one database server.
- A report of the slowest tests beyond the one durations list this task records.
