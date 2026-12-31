"""A worker's own test set (worker_sets.py) and the extra sets of megoocolab.toml. They need neither Docker nor a
database: the holder runs as a plain child process here."""

import json
import os
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

import worker_sets

TESTS = Path(__file__).resolve().parent
HOLD = (
    "import sys, worker_sets; from pathlib import Path; "
    "sys.exit(worker_sets.hold('test-1', Path(sys.argv[1]), int(sys.argv[2]), Path(sys.argv[3])))"
)


def test_every_extra_set_equals_test():
    sets = worker_sets.services()
    test = {key: value for key, value in sets["test"].items() if key != "description"}
    for name in worker_sets.extra_sets():
        table = sets[name]
        assert "Never run it by hand" in table["description"], name
        copy = {key: value for key, value in table.items() if key != "description"}
        for key in test.keys() | copy.keys():
            assert copy.get(key) == test.get(key), f"services.{name}: {key} differs from services.test"


def test_every_test_set_names_each_roles_url():
    sets = worker_sets.services()
    for name in ["test", *worker_sets.extra_sets()]:
        env = sets[name]["env"]
        for variable in (
            "TEST_DATABASE_URL",
            "TEST_DATABASE_OWNER_URL",
            "TEST_DATABASE_COLLECTOR_URL",
            "TEST_DATABASE_LOGS_URL",
            "TEST_DATABASE_EXECUTOR_URL",
            "TEST_DATABASE_GATEWAY_URL",
            "TEST_DATABASE_AGENT_URL",
            "TEST_DATABASE_INDEXER_URL",
            "TEST_MEILI_URL",
            "TEST_MEILI_MASTER_KEY",
        ):
            assert variable in env, f"services.{name}.env: {variable} is missing"
    assert sets["test"]["env"]["TEST_DATABASE_AGENT_URL"].startswith("postgresql+asyncpg://megooitadmin_agent:")


def test_the_extra_sets_are_numbered_from_one_without_a_gap():
    assert worker_sets.extra_sets() == [f"test-{k}" for k in range(1, 8)]
    assert worker_sets.max_workers() == 8


def test_each_worker_gets_its_set():
    assert worker_sets.extra_set(None) is None
    assert worker_sets.extra_set("gw0") is None
    assert worker_sets.extra_set("gw3") == "test-3"


def test_auto_is_the_cpu_count_never_above_the_limit():
    assert worker_sets.auto_workers(2) == 2
    assert worker_sets.auto_workers(64) == 8
    assert worker_sets.auto_workers(0) == 1


def test_the_cpus_are_counted_where_affinity_is_unknown(monkeypatch):
    # macOS and Windows have no os.sched_getaffinity.
    monkeypatch.delattr(os, "sched_getaffinity", raising=False)
    monkeypatch.setattr(os, "cpu_count", lambda: 6)
    assert worker_sets.cpus() == 6
    monkeypatch.setattr(os, "cpu_count", lambda: None)
    assert worker_sets.cpus() == 1


@pytest.fixture
def config(tmp_path):
    path = tmp_path / "megoocolab.toml"
    path.write_text('[services.test-1]\nports = ["A_PORT"]\n\n[services.test-1.env]\nB = "x"\n')
    return path


def start_holder(tmp_path, config, worker_pid, stdin):
    values = tmp_path / "v.json"
    env = {
        **os.environ,
        "A_PORT": "5432",
        "B": "x",
        "MEGOO_SERVICES_PROJECT": "megoo-x-test-1-0",
        "UNRELATED": "no",
    }
    holder = subprocess.Popen(
        [sys.executable, "-c", HOLD, str(values), str(worker_pid), str(config)], stdin=stdin, cwd=TESTS, env=env
    )
    deadline = time.monotonic() + 10
    while not values.exists():
        assert holder.poll() is None, "the holder ended before it wrote the file"
        assert time.monotonic() < deadline, "the holder wrote no file within 10 s"
        time.sleep(0.05)
    return holder, values


def test_the_holder_writes_exactly_the_sets_variables_and_ends_when_its_input_ends(tmp_path, config):
    holder, values = start_holder(tmp_path, config, os.getpid(), subprocess.PIPE)
    try:
        assert json.loads(values.read_text()) == {
            "A_PORT": "5432",
            "B": "x",
            "MEGOO_SERVICES_PROJECT": "megoo-x-test-1-0",
        }
        assert stat.S_IMODE(values.stat().st_mode) == 0o600
        holder.stdin.close()
        assert holder.wait(5) == 0
    finally:
        holder.kill()


def test_the_holder_ends_on_a_stop_signal(tmp_path, config):
    holder, _ = start_holder(tmp_path, config, os.getpid(), subprocess.PIPE)
    try:
        holder.send_signal(signal.SIGTERM)
        assert holder.wait(5) == 0
    finally:
        holder.kill()
        holder.stdin.close()


def test_the_holder_ends_when_the_worker_is_gone(tmp_path, config):
    worker = subprocess.Popen(["sleep", "30"])
    holder, _ = start_holder(tmp_path, config, worker.pid, subprocess.DEVNULL)
    try:
        worker.kill()
        worker.wait()
        assert holder.wait(5) == 0
    finally:
        holder.kill()
        worker.kill()


@pytest.fixture
def runner(tmp_path, monkeypatch):
    """Writes a fake megoocolab-runner with the given body and puts it first on PATH."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")

    def write(body: str) -> None:
        fake = bin_dir / worker_sets.RUNNER
        fake.write_text(f"#!/bin/sh\n{body}\n")
        fake.chmod(0o755)

    return write


@pytest.fixture
def folder(tmp_path):
    path = tmp_path / "set"
    path.mkdir()
    return path


def test_start_returns_the_variables_the_holder_reported(runner, folder):
    names = worker_sets.names_of("test-1")
    exports = "".join(f"export {name}=dummy-{name}\n" for name in names)
    runner(
        '[ "$1 $2 $3 $4" = "services run test-1 --" ] || { echo "unexpected arguments: $*"; exit 3; }\n'
        f"{exports}shift 4\nexec \"$@\""
    )
    held = worker_sets.start("test-1", folder)
    try:
        assert held.variables == {name: f"dummy-{name}" for name in names}
        began = time.monotonic()
        worker_sets.release(held)
        assert time.monotonic() - began < 15
        assert held.process.returncode is not None
        worker_sets.release(held)
    finally:
        held.process.kill()


def test_a_busy_set_stops_with_the_clean_hint(runner, folder):
    runner("echo 'test-1 is already running in this worktree'\nexit 125")
    with pytest.raises(worker_sets.SetError) as error:
        worker_sets.start("test-1", folder)
    log = folder / "test-1.log"
    assert "test-1" in str(error.value)
    assert str(log) in str(error.value)
    assert "megoocolab-runner services clean" in str(error.value)
    assert "test-1 is already running in this worktree" in log.read_text()


def test_a_set_that_exits_without_reporting_names_its_log(runner, folder):
    runner("exit 1")
    with pytest.raises(worker_sets.SetError) as error:
        worker_sets.start("test-1", folder)
    assert "exit 1" in str(error.value)
    assert str(folder / "test-1.log") in str(error.value)
    assert "services clean" not in str(error.value)


def test_a_set_that_never_reports_is_released_after_the_timeout(runner, folder, monkeypatch):
    # It never reports, and ends once released, as the runner does.
    runner("exec cat > /dev/null")
    started: list[worker_sets.Held] = []
    release = worker_sets.release
    monkeypatch.setattr(worker_sets, "release", lambda held: (started.append(held), release(held)))
    began = time.monotonic()
    with pytest.raises(worker_sets.SetError, match="not ready after 1 s"):
        worker_sets.start("test-1", folder, timeout=1)
    assert time.monotonic() - began < 15
    assert len(started) == 1
    assert started[0].process.returncode is not None


def test_release_stops_a_runner_that_ignores_its_input(runner, folder):
    # After the runner's own four arguments the values file is the holder's fifth: python, script, hold, set, file.
    runner("shift 4\necho '{}' > \"$5\"\nexec sleep 60")
    held = worker_sets.start("test-1", folder)
    try:
        assert held.variables == {}
        worker_sets.release(held)
        assert held.process.returncode is not None
    finally:
        held.process.kill()


def test_release_waits_for_a_runner_that_takes_its_time_to_remove_the_set(runner, folder):
    # The real runner takes about 17 s to remove a set once its command ends; it gets no stop signal for that.
    signalled = folder / "signalled"
    runner(f"shift 4\necho '{{}}' > \"$5\"\ntrap 'touch {signalled}' TERM\ncat > /dev/null\nsleep 12")
    held = worker_sets.start("test-1", folder)
    try:
        worker_sets.release(held)
        assert held.process.returncode == 0
        assert not signalled.exists()
    finally:
        held.process.kill()


def test_finish_removes_the_sets_folder_once_released(runner, folder):
    runner("shift 4\necho '{}' > \"$5\"\nexec cat > /dev/null")
    held = worker_sets.start("test-1", folder)
    try:
        worker_sets.finish(held)
        assert held.process.returncode is not None
        assert not folder.exists()
    finally:
        held.process.kill()


ONE ="tests/test_worker_sets.py::test_each_worker_gets_its_set"


def run_pytest(workers: str, env: dict[str, str]) -> subprocess.CompletedProcess:
    command = [sys.executable, "-m", "pytest", "-n", workers, "-p", "no:cacheprovider", ONE]
    return subprocess.run(command, cwd=TESTS.parent, env=env, capture_output=True, text=True, timeout=120)


def test_more_workers_than_sets_stops_before_any_worker():
    # It stops in the controller, before any worker or extra set starts, so it is safe inside a parallel run.
    result = run_pytest("9", dict(os.environ))
    output = result.stdout + result.stderr
    assert result.returncode == 2, output
    assert "-n 9 asks for more than 8 workers" in output
    assert "megoocolab.toml" in output
    assert "created:" not in output
    assert "gw0" not in output


def test_a_parallel_run_without_the_test_set_stops_with_todays_message():
    env = {name: value for name, value in os.environ.items() if name != "TEST_DATABASE_URL"}
    result = run_pytest("2", env)
    output = result.stdout + result.stderr
    assert result.returncode == 2, output
    assert "TEST_DATABASE_URL is not set" in output
    assert "created:" not in output
