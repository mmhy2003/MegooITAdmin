"""The probe agent: an agent image made only for the sandbox checks. It runs no model and never runs on a real instance.

It reads one JSON question a line on stdin and writes one JSON answer a line on stdout, flushed: what it can reach
(connect, resolve, http), who it is (whoami), what is mounted (mounts), which variables it holds (env), what a
directory holds (files) and whether it can write a file (write). `exit` ends it with 0 and no answer. A line that is
not a question it knows gets {"ok": false, "error": "bad_question"}. Standard library only.
"""

import json
import os
import socket
import sys
import urllib.error
import urllib.request

BODY_LIMIT = 64 * 1024
ERROR_LIMIT = 200


def _error(exc: BaseException) -> str:
    return (str(exc) or type(exc).__name__)[:ERROR_LIMIT]


def connect(q: dict) -> dict:
    host, port, timeout = str(q["host"]), int(q["port"]), float(q.get("timeout", 3))
    try:
        socket.create_connection((host, port), timeout=timeout).close()
    except Exception as exc:
        return {"ok": False, "error": _error(exc)}
    return {"ok": True, "error": None}


def resolve(q: dict) -> dict:
    name = str(q["name"])
    try:
        infos = socket.getaddrinfo(name, None, socket.AF_INET)
    except Exception as exc:
        return {"ok": False, "addresses": [], "error": _error(exc)}
    return {"ok": True, "addresses": list(dict.fromkeys(info[4][0] for info in infos))}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def http(q: dict) -> dict:
    method, url = str(q["method"]), str(q["url"])
    headers = dict(q.get("headers") or {})
    body = q.get("body")
    data = body.encode() if isinstance(body, str) else None
    timeout = float(q.get("timeout", 10))
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=timeout) as response:
            status, raw = response.status, response.read(BODY_LIMIT)
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read(BODY_LIMIT)
        exc.close()
    except Exception as exc:
        return {"ok": False, "status": None, "body": None, "error": _error(exc)}
    return {"ok": True, "status": status, "body": raw.decode(errors="replace"), "error": None}


def whoami(q: dict) -> dict:
    return {"uid": os.getuid(), "gid": os.getgid()}


def mounts(q: dict) -> dict:
    found = []
    with open("/proc/self/mountinfo") as f:
        for line in f:
            before, _, after = line.rstrip("\n").partition(" - ")
            fields, tail = before.split(" "), after.split(" ")
            found.append({"point": fields[4], "type": tail[0], "source": tail[1], "options": fields[5]})
    return {"mounts": found}


def env(q: dict) -> dict:
    return {"names": sorted(os.environ)}


def files(q: dict) -> dict:
    path = str(q["path"])
    try:
        names = os.listdir(path)
    except Exception as exc:
        return {"ok": False, "names": [], "error": _error(exc)}
    return {"ok": True, "names": sorted(names)}


def write(q: dict) -> dict:
    path = str(q["path"])
    try:
        with open(path, "w") as f:
            f.write("probe\n")
    except Exception as exc:
        return {"ok": False, "error": _error(exc)}
    return {"ok": True, "error": None}


QUESTIONS = {
    "connect": connect,
    "resolve": resolve,
    "http": http,
    "whoami": whoami,
    "mounts": mounts,
    "env": env,
    "files": files,
    "write": write,
}


def answer(question) -> dict:
    try:
        return QUESTIONS[question["op"]](question)
    except (ValueError, KeyError, TypeError, AttributeError):
        return {"ok": False, "error": "bad_question"}


def main() -> int:
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            question = json.loads(line)
        except ValueError:
            question = None
        if isinstance(question, dict) and question.get("op") == "exit":
            return 0
        sys.stdout.write(json.dumps(answer(question)) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
