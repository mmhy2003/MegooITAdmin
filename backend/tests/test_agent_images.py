"""The four agent images, read from their files: each agents/<name>/ holds the pin of app/agents/acp_agents.py and the
start script as its entrypoint, the sandboxes file names each image for the pull, the stack file builds each from its
folder, and the launcher starts each under the same name. They need neither Docker nor a database."""

import subprocess
from pathlib import Path

import pytest
import yaml

from app.agents.acp_agents import AGENTS
from app.launcher import agents as launcher

ROOT = Path(__file__).resolve().parents[2]
NAMES = [a.name for a in AGENTS]
ENTRYPOINT = 'ENTRYPOINT ["/usr/local/bin/megoo-start"]'


def compose(path: str) -> dict:
    return yaml.safe_load((ROOT / path).read_text())["services"]


def test_the_agent_folders_are_the_agents():
    assert {p.name for p in (ROOT / "agents").iterdir() if p.is_dir()} == set(NAMES)


@pytest.mark.parametrize("agent", AGENTS, ids=NAMES)
def test_each_dockerfile_holds_the_pin_and_starts_the_start_script(agent):
    lines = (ROOT / "agents" / agent.name / "Dockerfile").read_text().splitlines()
    assert f"ARG AGENT_VERSION={agent.version}" in lines
    assert ENTRYPOINT in lines


@pytest.mark.parametrize("name", NAMES)
def test_each_start_script_is_an_executable_sh_script_in_git(name):
    path = f"agents/{name}/start.sh"
    git = subprocess.run(["git", "ls-files", "-s", path], cwd=ROOT, capture_output=True, text=True, check=True)
    staged = git.stdout
    assert staged.split(" ")[0] == "100755", staged
    assert (ROOT / path).read_text().startswith("#!/bin/sh\n")


def test_the_hermes_image_starts_from_its_pinned_tag_held_by_its_digest():
    hermes = next(a for a in AGENTS if a.name == "hermes")
    lines = (ROOT / "agents" / "hermes" / "Dockerfile").read_text().splitlines()
    [base] = [line for line in lines if line.startswith("FROM ")]
    assert base.startswith(f"FROM nousresearch/hermes-agent:v{hermes.version}@sha256:")


@pytest.mark.parametrize("name", NAMES)
def test_the_sandboxes_file_names_each_image_for_the_pull_only(name):
    service = compose("docker-compose.sandboxes.yml")[f"{name}-agent"]
    assert service == {
        "image": f"ghcr.io/mmhy2003/megooitadmin-{name}-agent:${{MEGOOITADMIN_VERSION:-latest}}",
        "profiles": ["agents"],
    }


@pytest.mark.parametrize("name", NAMES)
def test_the_stack_builds_each_image_from_its_folder_under_the_launchers_name(name):
    service = compose("tools/sandbox/docker-compose.stack.yml")[f"{name}-agent-build"]
    assert service["build"] == f"./agents/{name}"
    assert service["image"] == f"megooitadmin-{name}-agent:${{MEGOOITADMIN_VERSION:-dev}}"
    assert service["image"].split(":")[0] == launcher.AGENTS[name]
