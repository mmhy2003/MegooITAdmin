"""The probe agent, run with the test's own Python: one JSON answer for each JSON question, about what it can reach,
what it holds and where it can write."""

import json
import os
import socket
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

PROBE = Path(__file__).parents[3] / "tools/sandbox/probe-agent/probe.py"


def _run(lines: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-u", str(PROBE)],
        input="".join(line + "\n" for line in lines),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def ask(*questions: dict) -> list[dict]:
    done = _run([json.dumps(q) for q in questions] + [json.dumps({"op": "exit"})])
    assert done.returncode == 0, done.stderr
    answers = [json.loads(line) for line in done.stdout.splitlines()]
    assert len(answers) == len(questions)
    return answers


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/locked":
            body = b'{"error": "who are you"}'
            self.send_response(401)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/moved":
            self.send_response(302)
            self.send_header("Location", "/locked")
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self.send_error(404)

    def log_message(self, *args):
        pass


@pytest.fixture
def http_url():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()
    thread.join()


def test_connect_reaches_a_listening_socket_and_reports_a_closed_port():
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    closed = socket.socket()
    closed.bind(("127.0.0.1", 0))
    closed_port = closed.getsockname()[1]
    closed.close()
    try:
        open_answer, closed_answer = ask(
            {"op": "connect", "host": "127.0.0.1", "port": listener.getsockname()[1]},
            {"op": "connect", "host": "127.0.0.1", "port": closed_port, "timeout": 2},
        )
    finally:
        listener.close()
    assert open_answer == {"ok": True, "error": None}
    assert closed_answer["ok"] is False
    assert closed_answer["error"] and len(closed_answer["error"]) <= 200


def test_resolve_gives_the_ipv4_addresses_once():
    (answer,) = ask({"op": "resolve", "name": "localhost"})
    assert answer["ok"] is True
    assert "127.0.0.1" in answer["addresses"]
    assert len(answer["addresses"]) == len(set(answer["addresses"]))


def test_http_reports_an_error_status_with_its_body(http_url):
    (answer,) = ask({"op": "http", "method": "GET", "url": http_url + "/locked"})
    assert answer == {"ok": True, "status": 401, "body": '{"error": "who are you"}', "error": None}


def test_http_reports_a_redirect_without_following_it(http_url):
    (answer,) = ask({"op": "http", "method": "GET", "url": http_url + "/moved"})
    assert answer["ok"] is True
    assert answer["status"] == 302


def test_whoami_gives_the_uid_and_gid():
    (answer,) = ask({"op": "whoami"})
    assert answer == {"uid": os.getuid(), "gid": os.getgid()}


def test_env_gives_the_names_of_the_variables():
    (answer,) = ask({"op": "env"})
    assert "PATH" in answer["names"]


def test_files_lists_a_directory(tmp_path):
    (tmp_path / "a.txt").write_text("a")
    (tmp_path / "b").mkdir()
    (answer,) = ask({"op": "files", "path": str(tmp_path)})
    assert answer["ok"] is True
    assert sorted(answer["names"]) == ["a.txt", "b"]


def test_write_succeeds_in_a_tmp_dir_and_fails_in_proc(tmp_path):
    ok, refused = ask({"op": "write", "path": str(tmp_path / "w")}, {"op": "write", "path": "/proc/x"})
    assert ok == {"ok": True, "error": None}
    assert (tmp_path / "w").exists()
    assert refused["ok"] is False
    assert refused["error"]


def test_mounts_holds_the_root():
    (answer,) = ask({"op": "mounts"})
    points = {m["point"]: m for m in answer["mounts"]}
    assert "/" in points
    assert set(points["/"]) == {"point", "type", "source", "options"}
    assert points["/"]["type"]


@pytest.mark.parametrize("line", ["not json", "[]", '{"op": "fly"}', '{"op": "connect"}'])
def test_a_bad_line_gives_bad_question(line):
    done = _run([line, json.dumps({"op": "exit"})])
    assert done.returncode == 0, done.stderr
    assert [json.loads(x) for x in done.stdout.splitlines()] == [{"ok": False, "error": "bad_question"}]


def test_exit_ends_with_0_and_answers_nothing_more():
    done = _run([json.dumps({"op": "exit"}), json.dumps({"op": "whoami"})])
    assert done.returncode == 0
    assert done.stdout == ""
