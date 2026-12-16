"""Questions to a probe sandbox of the running stack, for the stack checks.

ask() opens one real sandbox the way the agent worker does, through `python -m app.agents.sandbox_check` run in the
worker's container, with the probe agent: each question is one JSON line on its stdin, each answer one JSON line on
its stdout (see tools/sandbox/probe-agent/probe.py). The sandbox is removed when the check ends.
"""

import json
import subprocess
from pathlib import Path
from uuid import UUID

TIMEOUT_SECONDS = 300


def ask(project: str, compose_files: list[Path], session_id: UUID, questions: list[dict]) -> list[dict]:
    """The probe's answer to each question, in order, from one sandbox opened for session_id."""
    files = [arg for path in compose_files for arg in ("-f", str(path))]
    command = ["docker", "compose", "-p", project, *files, "exec", "-T", "agent",
               "python", "-m", "app.agents.sandbox_check", str(session_id), "--agent", "probe"]
    lines = "".join(json.dumps(question) + "\n" for question in [*questions, {"op": "exit"}])
    result = subprocess.run(command, input=lines, capture_output=True, text=True, timeout=TIMEOUT_SECONDS)
    assert result.returncode == 0, result.stderr
    answers = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    assert len(answers) == len(questions), result.stdout
    return answers
