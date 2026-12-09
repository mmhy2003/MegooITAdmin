# MITA-622 plan: the backend tests run in parallel, one test set per worker

**Goal:** `megoocolab-runner services run test -- uv run pytest -q -n auto` runs the whole backend suite on up to 8 pytest-xdist workers, each with its own test set, in 15 minutes or less. A run without `-n` behaves exactly as today.

**Architecture:** worker gw0, and a run without `-n`, use the set the command started in. Every other worker gwK starts the extra set `test-K` (a copy of `[services.test]` in `megoocolab.toml`) by running `megoocolab-runner services run test-K -- <python> tests/worker_sets.py hold test-K <file> <worker pid>`. The holder writes that set's variables to `<file>` as JSON and waits. `pytest_configure` in `conftest.py` puts those variables into `os.environ` before the existing lines read `TEST_*`, and `pytest_unconfigure` releases the set. xdist hooks in `conftest.py` cap `-n auto` at 1 plus the number of extra sets, refuse a larger `-n`, and hand each whole file to one worker (`loadfile`).

## File map

| File | Change | Responsibility |
|---|---|---|
| `backend/pyproject.toml`, `backend/uv.lock` | modify | `pytest-xdist` in the `dev` group (`uv add --dev pytest-xdist`). `addopts` unchanged. |
| `megoocolab.toml` | modify | `[services.test-1]` … `[services.test-7]`, each a copy of `test` (compose, ports, env) with its own description. |
| `backend/tests/worker_sets.py` | create | A worker's own set: which set a worker id gets, the worker limit, `start`, `release`, and the holder (`hold`). Standard library only. |
| `backend/tests/test_worker_sets.py` | create | Tests of `worker_sets.py` without Docker (a fake `megoocolab-runner` on `PATH`), of the `megoocolab.toml` copies and of the `-n` limit. |
| `backend/tests/conftest.py` | modify | Start and release the worker's set. `pytest_xdist_auto_num_workers`, `pytest_xdist_make_scheduler`, the limit check. |
| Test files on the task's repeat-failure list | modify only if they fail | Make the test or its fixture set up its own state. |
| `Makefile` | modify | `-n auto` on the backend line of `test` and on `test-security`. |
| `.github/workflows/ci.yml` | modify | The backend job runs `... -- uv run pytest -n auto`. Its comment gives the measured time. |
| `backend/tests/test_workflows.py`, `backend/tests/test_makefile.py` | modify | The pinned commands expect `-n auto`. |
| `AGENTS.md` ("Checks") | modify | The documented whole-suite command, the extra sets, the limit of 8, focused runs without `-n`. |
| `tools/test-services/docker-compose.yml` | modify **only if** step 6 measures more than 15 min | Durability off for the throwaway database. |

## Shared code (referenced by the steps)

### A. `backend/tests/worker_sets.py`

```python
"""A worker's own test set. Worker gw0, and a run without -n, use the set the command was started in. Worker gwK
starts the extra set test-K of megoocolab.toml through megoocolab-runner and holds it until the worker ends.

`python worker_sets.py hold <set> <file> <worker pid>`, run inside an extra set, is the holder: it writes the set's
variables to <file> as JSON, then waits until its input ends, a stop signal arrives or the worker is gone. Standard
library only: the holder needs nothing of the app."""

import json
import os
import re
import select
import signal
import stat
import subprocess
import sys
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "megoocolab.toml"
RUNNER = "megoocolab-runner"
# A set that is not ready after 10 minutes counts as failed.
START_TIMEOUT = 600.0
RELEASE_TIMEOUT = 120.0
# The runner's exit code for a set that already runs in this worktree.
BUSY = 125


class SetError(Exception):
    """An extra set that could not start. The message is the one line the run stops with."""


def services(config: Path = CONFIG) -> dict:
    return tomllib.loads(config.read_text())["services"]


def extra_sets(config: Path = CONFIG) -> list[str]:
    names = [name for name in services(config) if re.fullmatch(r"test-[1-9][0-9]*", name)]
    return sorted(names, key=lambda name: int(name.removeprefix("test-")))


def max_workers(config: Path = CONFIG) -> int:
    return 1 + len(extra_sets(config))


def auto_workers(cpus: int, config: Path = CONFIG) -> int:
    """What -n auto means: the CPU count, never above the limit."""
    return max(1, min(cpus, max_workers(config)))


def extra_set(worker_id: str | None) -> str | None:
    """The extra set of a worker: none for gw0 and for a run without -n (None), test-K for gwK."""
    if not worker_id or worker_id == "gw0":
        return None
    return f"test-{int(worker_id.removeprefix('gw'))}"


def names_of(name: str, config: Path = CONFIG) -> list[str]:
    """The variables a set gives its command: its ports, its env and MEGOO_SERVICES_PROJECT."""
    table = services(config)[name]
    return [*table.get("ports", []), *table.get("env", {}), "MEGOO_SERVICES_PROJECT"]


@dataclass
class Held:
    name: str
    process: subprocess.Popen
    log: Path
    variables: dict[str, str]


def start(name: str, folder: Path, timeout: float = START_TIMEOUT) -> Held:
    """Starts the extra set through the runner and returns once its holder reported the variables."""
    values, log = folder / f"{name}.json", folder / f"{name}.log"
    command = [RUNNER, "services", "run", name, "--", sys.executable, str(Path(__file__).resolve()), "hold", name,
               str(values), str(os.getpid())]
    with log.open("wb") as out:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=out, stderr=subprocess.STDOUT,
                                   cwd=ROOT / "backend")
    held = Held(name, process, log, {})
    deadline = time.monotonic() + timeout
    while not values.exists():
        code = process.poll()
        if code is not None:
            hint = f" It is still held by an earlier run: run {RUNNER} services clean." if code == BUSY else ""
            raise SetError(f"The extra set {name} did not start (exit {code}); the runner's output is in {log}.{hint}")
        if time.monotonic() > deadline:
            release(held)
            raise SetError(f"The extra set {name} was not ready after {timeout:.0f} s; the runner's output is in {log}.")
        time.sleep(0.5)
    held.variables = json.loads(values.read_text())
    return held


def release(held: Held, timeout: float = RELEASE_TIMEOUT) -> None:
    """Lets the set go and waits until the runner has removed it. Releasing twice is harmless."""
    if held.process.poll() is not None:
        return
    try:
        held.process.stdin.close()
    except OSError:
        pass
    try:
        held.process.wait(10)
        return
    except subprocess.TimeoutExpired:
        # The runner passes the stop signal to the holder, then removes the set.
        held.process.terminate()
    try:
        held.process.wait(timeout)
    except subprocess.TimeoutExpired:
        held.process.kill()
        held.process.wait()


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def hold(name: str, values: Path, worker_pid: int, config: Path = CONFIG) -> int:
    variables = {key: os.environ[key] for key in names_of(name, config)}
    partial = values.with_suffix(".partial")
    partial.write_text(json.dumps(variables))
    partial.chmod(0o600)
    # Renamed into place, so the worker never reads half a file.
    partial.replace(values)
    stop: list[int] = []
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda number, frame: stop.append(number))
    # Input that is a pipe ends when the worker lets go or dies. Any other input (/dev/null) is not watched.
    watch_input = stat.S_ISFIFO(os.fstat(0).st_mode)
    while not stop and _alive(worker_pid):
        if watch_input:
            ready, _, _ = select.select([0], [], [], 1.0)
            if ready and not os.read(0, 4096):
                break
        else:
            time.sleep(1.0)
    return 0


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "hold":
        sys.exit(hold(sys.argv[2], Path(sys.argv[3]), int(sys.argv[4])))
    sys.exit("usage: worker_sets.py hold <set> <file> <worker pid>")
```

Step 1 creates the holder half (`ROOT`, `CONFIG`, `services`, `extra_sets`, `max_workers`, `auto_workers`, `extra_set`, `names_of`, `_alive`, `hold`, `__main__`). Step 2 adds `RUNNER`, the timeouts, `BUSY`, `SetError`, `Held`, `start` and `release`. The holder takes the set's name and the worker's pid as well as the file, which the design's `hold <file>` leaves out: the name picks the variables to write, and the pid lets the holder notice a killed worker even when the runner does not pass its input through (MC-Q14 is open).

### B. `megoocolab.toml`: one extra set (repeat for K = 1 … 7)

```toml
[services.test-1]
description = "A copy of test for pytest-xdist worker gw1: the tests start it themselves under -n. Never run it by hand"
compose = [ …exactly the four files of services.test, same order… ]
ports = [ …exactly the six names of services.test, same order… ]

[services.test-1.env]
…exactly the eight entries of services.test.env…
```

### C. `backend/tests/conftest.py` additions

```python
import worker_sets  # with the other imports; tests/ is importable as for fake_server

# The extra set this worker holds (gw1 … gw7), released when the worker ends.
_held: worker_sets.Held | None = None


def _check_workers(config: pytest.Config) -> None:
    """In the controller: a run that asks for more workers than there are test sets stops before any test."""
    workers = config.getoption("numprocesses", None)
    limit = worker_sets.max_workers()
    if isinstance(workers, int) and workers > limit:
        pytest.exit(
            f"-n {workers} asks for more than {limit} workers: megoocolab.toml has a test set for {limit}.", returncode=2
        )


def _use_own_set(config: pytest.Config) -> None:
    """In worker gwK: start the extra set test-K and take its variables, so the lines below read its TEST_*."""
    global _held
    worker = os.environ.get("PYTEST_XDIST_WORKER")
    name = worker_sets.extra_set(worker)
    if name is None:
        return
    if int(worker.removeprefix("gw")) >= config.workerinput["workercount"] or name not in worker_sets.extra_sets():
        pytest.exit(f"Worker {worker} has no extra set: it replaced a worker that crashed.", returncode=2)
    try:
        _held = worker_sets.start(name, Path(tempfile.mkdtemp(prefix="megooitadmin-set-")))
    except worker_sets.SetError as error:
        pytest.exit(str(error), returncode=2)
    os.environ.update(_held.variables)


def pytest_configure(config: pytest.Config) -> None:
    if _own_file(config):
        return
    if hasattr(config, "workerinput"):
        _use_own_set(config)
    else:
        _check_workers(config)
    os.environ["DATABASE_URL"] = _test_url("TEST_DATABASE_URL")
    # …the existing lines, unchanged…


def pytest_unconfigure(config: pytest.Config) -> None:
    global _held
    if _held is not None:
        worker_sets.release(_held)
        _held = None


@pytest.hookimpl(optionalhook=True)
def pytest_xdist_auto_num_workers(config: pytest.Config) -> int:
    return worker_sets.auto_workers(len(os.sched_getaffinity(0)))


@pytest.hookimpl(optionalhook=True)
def pytest_xdist_make_scheduler(config: pytest.Config, log):
    """Whole files go to one worker, so tests inside a file keep today's order, unless the command names --dist."""
    if config.getoption("dist") == "load" and not any(a.startswith("--dist") for a in config.invocation_params.args):
        from xdist.scheduler import LoadFileScheduling

        return LoadFileScheduling(config, log)
    return None
```

xdist resolves `-n auto` (through `pytest_xdist_auto_num_workers`) in its `pytest_cmdline_main`, before `pytest_configure`, so `numprocesses` is an int when `_check_workers` reads it. The module docstring of `conftest.py` gains one sentence: under `-n`, worker gwK takes the variables of its own extra set `test-K` (see `worker_sets.py`).

## Steps

### 1. pytest-xdist and the extra sets, with the holder proved on the real runner

**Before any change**, record the serial baseline (the design's one serial run with `--durations=50`): from `backend/`, `time megoocolab-runner services run test -- uv run pytest -q --durations=50`. Put the wall time, the passed count and the 50 durations in the step report (`record_tests`). They go into the PR. Do not commit them.

Files: `backend/pyproject.toml` and `backend/uv.lock`, `megoocolab.toml`, `backend/tests/worker_sets.py` (new, holder half), `backend/tests/test_worker_sets.py` (new).

1. `cd backend && uv add --dev pytest-xdist`. `addopts` stays `-m 'not docker and not stack'`, with no `-n`.
2. Tests first, in `backend/tests/test_worker_sets.py` (no Docker, no database fixture):
   - `test_every_extra_set_equals_test`: for every name in `worker_sets.extra_sets()`, the table without `description` equals `services.test` without `description`. On a mismatch the assert message names the table and the key. Each description contains "Never run it by hand".
   - `test_the_extra_sets_are_numbered_from_one_without_a_gap`: `extra_sets() == [f"test-{k}" for k in range(1, 8)]` and `max_workers() == 8`.
   - `test_each_worker_gets_its_set`: `extra_set(None) is None`, `extra_set("gw0") is None`, `extra_set("gw3") == "test-3"`.
   - `test_auto_is_the_cpu_count_never_above_the_limit`: `auto_workers(2) == 2`, `auto_workers(64) == 8`, `auto_workers(0) == 1`.
   - `test_the_holder_writes_exactly_the_sets_variables_and_ends_when_its_input_ends`: write a `megoocolab.toml` in `tmp_path` with a set `test-1` (`ports = ["A_PORT"]`, `env = {B = "x"}`). Start the holder with `subprocess.Popen([sys.executable, "-c", "import sys, worker_sets; from pathlib import Path; sys.exit(worker_sets.hold('test-1', Path(sys.argv[1]), int(sys.argv[2]), Path(sys.argv[3])))", values, str(os.getpid()), config], stdin=PIPE, cwd=tests dir, env=…)`, with `A_PORT`, `B`, `MEGOO_SERVICES_PROJECT` and one unrelated variable in its environment. Wait up to 10 s for the file. Assert the JSON holds exactly `A_PORT`, `B` and `MEGOO_SERVICES_PROJECT` and the file mode is `0o600`. Close stdin: the holder exits 0 within 5 s.
   - `test_the_holder_ends_on_a_stop_signal`: the same, then SIGTERM: exits 0 within 5 s.
   - `test_the_holder_ends_when_the_worker_is_gone`: the pid of a `sleep 30` child as the worker pid, with `stdin=DEVNULL`. Kill the sleep: the holder exits within 5 s.

   Run `megoocolab-runner services run test -- uv run pytest -q tests/test_worker_sets.py`. Expected: fails (no module `worker_sets`, no `test-K` tables).
3. Implement the holder half of plan section A, and add `[services.test-1]` … `[services.test-7]` to `megoocolab.toml` as in section B (compose, ports and env copied verbatim from `test`).
4. Run the command again: passes. `megoocolab-runner services run test -- uv run pytest -q tests/test_workflows.py` passes too.
5. Prove hold and release on the real runner (design risk, MC-Q14), from `backend/`. With a short `python -c` script, start `megoocolab-runner services run test-1 -- uv run python tests/worker_sets.py hold test-1 /tmp/mita622/v.json <the script's own pid>` with `stdin=PIPE`. Check: `v.json` appears with `DB_PORT`, `TEST_DATABASE_URL` … and a `MEGOO_SERVICES_PROJECT` that contains `test-1`. Closing stdin ends the run, and `docker ps -a --filter label=com.docker.compose.project=<project>` is empty afterwards. Repeat once, releasing with SIGTERM to the runner instead. Put both outcomes in the step report. If the input does not reach the holder, say so: SIGTERM and the pid watch already cover it.

Commit: `test(backend): extra test sets for parallel workers, and the holder that keeps one alive`

### 2. A worker starts and releases its extra set (fake runner tests)

Files: `backend/tests/worker_sets.py` (add `RUNNER`, the timeouts, `BUSY`, `SetError`, `Held`, `start`, `release`, as in plan section A), `backend/tests/test_worker_sets.py`.

Tests first, with a fake `megoocolab-runner` (a shell script in `tmp_path / "bin"`, as `tests/test_makefile.py` fakes its programs) put first on `PATH` with `monkeypatch.setenv`:
- `test_start_returns_the_variables_the_holder_reported`: the fake checks that `$1 $2 $3 $4` are `services run test-1 --`, exports every name of `names_of("test-1")` with dummy values and `MEGOO_SERVICES_PROJECT`, then `shift 4; exec "$@"`. Assert `held.variables` has exactly those names. `release(held)` returns within 15 s and `held.process.returncode is not None`. A second `release(held)` is harmless.
- `test_a_busy_set_stops_with_the_clean_hint`: the fake prints `test-1 is already running in this worktree` and exits 125. `start` raises `SetError` whose message contains `test-1`, the log path and `megoocolab-runner services clean`. The log file holds the fake's line.
- `test_a_set_that_exits_without_reporting_names_its_log`: the fake exits 1. The `SetError` names `exit 1` and the log path, and has no `services clean`.
- `test_a_set_that_never_reports_is_released_after_the_timeout`: the fake runs `exec sleep 60`. `start(name, folder, timeout=1)` raises a `SetError` containing `not ready after 1 s` within about 15 s, and the fake's process has ended.
- `test_release_stops_a_runner_that_ignores_its_input`: the fake writes `{}` to the values file (its 8th argument), then runs `sleep 60`. `release` terminates it and `returncode` is set.

Run `megoocolab-runner services run test -- uv run pytest -q tests/test_worker_sets.py`. Expected: the new tests fail (`AttributeError` on `start` / `SetError`). Implement. Run again: passes.

Commit: `test(backend): a worker starts its own extra set through the runner and releases it`

### 3. conftest: each worker on its own set, the -n limit and whole files per worker

Files: `backend/tests/conftest.py` (plan section C), `backend/tests/test_worker_sets.py`.

Tests first, in `test_worker_sets.py`:
- `test_more_workers_than_sets_stops_before_any_worker`: `subprocess.run([sys.executable, "-m", "pytest", "-n", "9", "-p", "no:cacheprovider", "tests/test_worker_sets.py::test_each_worker_gets_its_set"], cwd=<backend>, capture_output=True, text=True, timeout=120)`. Assert returncode 2, the output contains `-n 9 asks for more than 8 workers` and `megoocolab.toml`, and it has no `created:` and no `gw0` (no worker started). It starts no set, so it is safe inside a parallel run.
- `test_a_parallel_run_without_the_test_set_stops_with_todays_message`: the same with `-n 2` and an environment without `TEST_DATABASE_URL`: returncode 2 and `TEST_DATABASE_URL is not set`.

Run `megoocolab-runner services run test -- uv run pytest -q tests/test_worker_sets.py`. Expected: the limit test fails (the run starts instead of exiting 2).

Implement plan section C: `import worker_sets`, `_held`, `_check_workers` (controller) and `_use_own_set` (worker: `hasattr(config, "workerinput")`), called in `pytest_configure` after the `_own_file` return and before the existing `DATABASE_URL` line; `pytest_unconfigure`; `pytest_xdist_auto_num_workers`; `pytest_xdist_make_scheduler`; both xdist hooks with `@pytest.hookimpl(optionalhook=True)`; one sentence in the module docstring. A run without `-n` never calls `worker_sets.start`. Run again: passes. `megoocolab-runner services run test -- uv run pytest -q -p no:xdist tests/test_worker_sets.py -k "not workers_than_sets and not parallel_run"` also loads (the hooks are optional).

Real-container checks (outputs in the step report, nothing committed for them):
1. Pick one file that uses the fake server (`grep -l fake_server tests/ssh/*.py`). Run `megoocolab-runner services run test -- uv run pytest -v -n 2 tests/test_worker_sets.py <that file>`: passes, and `-v` shows gw0 and gw1. Show that the two workers report different `MEGOO_SERVICES_PROJECT` values with a throwaway local test that prints it under `-s` (not committed). Afterwards `docker ps -a --filter name=test-1` is empty.
2. `-n auto` prints `created: N/N workers` with N = min(CPUs, 8).
3. Start the same `-n 2` run and `kill -9` the gw1 worker in the middle of it. Once the command has ended, `docker ps -a --filter name=test-1` is empty. Report what xdist shows for the replacement worker.
4. Without `-n`: `megoocolab-runner services run test -- uv run pytest -q tests/test_worker_sets.py tests/security/test_db_privileges.py` passes as before.
5. `megoocolab-runner services run image -- uv run pytest -m docker -n 2` starts no extra set (no `test-1` container during it).

Commit: `test(backend): each pytest-xdist worker runs on its own test set`

### 4. The task's repeat failures under -n auto

Files: only the tests or fixtures that fail here. Candidates: `backend/tests/security/test_db_privileges.py`, `backend/tests/security/test_secret_api.py`, `backend/tests/vault/test_vault_redactor.py`, `backend/tests/security/test_audit_coverage.py`, `backend/tests/inventory/test_server_secret_grants.py`, `backend/tests/test_makefile.py`, and the `conftest.py` fixtures they use.

1. Parallel, three times: `megoocolab-runner services run test -- uv run pytest -q -n auto -v tests/security/test_db_privileges.py tests/security/test_secret_api.py tests/vault/test_vault_redactor.py tests/security/test_audit_coverage.py tests/inventory/test_server_secret_grants.py tests/test_makefile.py`.
2. Leftovers from the files that change shared state, serially, in an order a worker can get them (one session, one database): `megoocolab-runner services run test -- uv run pytest -q tests/test_migrations.py tests/test_db_roles.py tests/security/test_audit_tamper.py tests/security/test_db_privileges.py tests/inventory/test_server_secret_grants.py tests/security/test_audit_coverage.py tests/security/test_secret_api.py`. `test_migrations.py` downgrades and comes back through `conftest.upgrade_to_head()`, `test_db_roles.py` changes role passwords, and `test_audit_tamper.py:81` runs `ALTER ROLE megooitadmin_api SET session_replication_role`.
3. For each failure: reproduce it with the smallest ordered list of files (from `-v`: the files its worker ran before it), and write that command into the step report. Fix it by making the failing test, or the fixture it uses, set up its own state (for example a fixture that resets what the test depends on, or a state-changing test that restores what it changed in a `finally` or after its `yield`). No reruns, no order pinning, no skips, no xfail.
4. Run each fix's reproducing command until it passes, then commands 1 and 2 once more.

If everything passes three times, and command 2 passes, with no change: put the outputs in the step report and make no commit.

Commit (only if a fix was made), one per independent fix: `fix(tests): <the test> sets up its own <state>`

### 5. The documented and CI commands run with -n auto

Files: `Makefile`, `.github/workflows/ci.yml`, `backend/tests/test_workflows.py`, `backend/tests/test_makefile.py`, `AGENTS.md`.

Tests first:
- `backend/tests/test_workflows.py`: `JOBS["backend"]` becomes `("backend", ["megoocolab-runner services run test -- uv run pytest -n auto"])`. `test_every_set_a_job_names_is_in_megoocolab_toml` stays as is.
- `backend/tests/test_makefile.py`: `test_test_security_runs_the_security_suites` expects `cd backend && megoocolab-runner services run test -- uv run pytest -n auto tests/security`. New `test_test_runs_the_backend_suite_in_parallel`: the lines of `make -n test` contain `cd backend && megoocolab-runner services run test -- uv run pytest -n auto`, and the `-m docker` and `-m stack` lines stay without `-n`.

Run `megoocolab-runner services run test -- uv run pytest -q tests/test_workflows.py tests/test_makefile.py`. Expected: those tests fail.

Implement:
- `Makefile`: the backend line of `test:` becomes `cd backend && $(RUNNER) services run test -- uv run pytest -n auto`, and `test-security:` becomes `cd backend && $(RUNNER) services run test -- uv run pytest -n auto tests/security`.
- `ci.yml`, backend job: `- run: megoocolab-runner services run test -- uv run pytest -n auto`. Its comment says: each pytest-xdist worker starts its own test set (`test-1` … `test-7` in `megoocolab.toml`); on this 4-CPU runner `-n auto` means 4 workers; serially the suite took about <the serial minutes of step 1> minutes on the workstation. Step 6 adds the parallel time. `timeout-minutes` stays 30.
- `AGENTS.md`, "Checks", the Backend bullet: the whole suite is `megoocolab-runner services run test -- uv run pytest -q -n auto`. Add, within 120 columns a line: under `-n` each worker past gw0 starts its own copy of the test set (`test-1` … `test-7` in `megoocolab.toml`), so 8 workers at most (a larger `-n` stops before any test); whole files go to one worker; a focused run of one or a few files goes without `-n`; nobody starts a `test-K` set by hand, and one left held by a killed run is removed with `megoocolab-runner services clean`; `make test-security` runs with `-n auto` too. The image and stack sentences stay.

Run the test command again: passes. `megoocolab-runner services run test -- uv run pytest -q tests/test_worker_sets.py` passes.

Commit: `chore(tests): the documented, make and CI backend commands run with -n auto`

### 6. Measure the parallel suite and record the times

This is the last step: it runs the whole suite, as the acceptance needs.

1. From `backend/`, three times in a row: `time megoocolab-runner services run test -- uv run pytest -q -n auto --durations=50`. Record each wall time, passed count and the durations. Acceptance: all three pass with the same passed count, equal to the serial baseline of step 1; no test fails in only some runs; each takes 15 minutes or less. A test that fails in one run is fixed with step 4's procedure (its own state, no reruns), then the three runs start again.
2. The serial run still works: `megoocolab-runner services run test -- uv run pytest -q`.
3. `megoocolab-runner services run image -- uv run pytest -m docker`, `megoocolab-runner services run stack -- uv run pytest -m stack` and, from the root, `make test-security` pass.
4. `docker ps -a --filter name=test-` shows no container afterwards.

Only if the parallel time is over 15 minutes, act in this order and measure again after each:
- a. A file that alone takes longer than 15 minutes (sum its durations; `tests/test_migrations.py` is the likely one): split it by subject, for example `tests/test_migrations_roles.py` for the downgrades that drop roles (below 0003, 0009, 0012, 0020, 0024) and `tests/test_migrations.py` for the rest. Each test's body stays as it is, and both files keep the autouse session fixture that calls `upgrade_to_head()`. Commit `test(migrations): split the migration tests so workers share them`.
- b. Durability off for the throwaway database. First `docker image inspect timescale/timescaledb-ha:pg18 --format '{{json .Config.Entrypoint}} {{json .Config.Cmd}}'`. Then set `command:` in `tools/test-services/docker-compose.yml` to that Cmd followed by `-c fsync=off -c synchronous_commit=off -c full_page_writes=off`, and check that `SHOW fsync` returns `off` in the test set. Its comment says it is a throwaway database (the `migrate` and `image` sets use the same file). Commit `perf(tests): the throwaway test database skips durability`.
- If neither brings the run under 15 minutes, stop and report the durations instead of changing more.

5. Put the measured parallel time into the backend comment of `ci.yml` (for example: "about N minutes with -n auto on the workstation, M serially"). Commit `docs(ci): the backend job's measured parallel time`.
6. Put the serial time, the three parallel times, the workstation's CPU count and the top durations in the step report for the PR.

## Final verification

From `backend/`:
- `megoocolab-runner services run test -- uv run pytest -q -n auto`, three times in a row: all pass, the same passed count each time and as the serial run, no test failing in only some runs, each 15 minutes or less (`time`).
- `megoocolab-runner services run test -- uv run pytest -q` (the serial run still works).
- `megoocolab-runner services run image -- uv run pytest -m docker` and `megoocolab-runner services run stack -- uv run pytest -m stack`.
- From the root: `make test-security`.
- `docker ps -a --filter name=test-` shows nothing after the runs.
