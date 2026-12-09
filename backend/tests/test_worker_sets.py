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
