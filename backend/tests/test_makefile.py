"""The Makefile's targets, run in a copy of the Makefile. Most use make -n, which prints the commands and runs
none of them. They need make, not Docker."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

MAKEFILE = Path(__file__).resolve().parents[2] / "Makefile"
UP = "up -d --wait --wait-timeout 300 --remove-orphans"
NEW_CADDY = "up -d --wait --wait-timeout 300 --no-deps --force-recreate caddy"
UP_BUILD = "up -d --build --wait --wait-timeout 300"
TARGETS = ["up", "upgrade", "down", "logs", "migrate", "shell-backend", "migration", "test", "test-security", "release-check", "setup-code", "reset-mfa", "reset-password", "ssh-public-key", "ssh-commands-key", "reindex", "fake-server-swap"]
STACK_FILES = (
    "-f docker-compose.yml -f docker-compose.build.yml -f tools/fake-server/docker-compose.stack.yml"
    " -f tools/fake-desktop/docker-compose.stack.yml -f docker-compose.sandboxes.yml"
    " -f tools/sandbox/docker-compose.stack.yml"
)
SANDBOX_FILES = "-f docker-compose.yml -f docker-compose.sandboxes.yml"


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    if shutil.which("make") is None:
        pytest.fail("make is not on PATH. Install GNU Make to run these tests.")
    shutil.copy(MAKEFILE, tmp_path / "Makefile")
    versions = tmp_path / "backend" / "migrations" / "versions"
    versions.mkdir(parents=True)
    for name in ("0001_initial.py", "0007_add_servers.py"):
        (versions / name).write_text("")
    return tmp_path


def make(workdir: Path, *args: str, path: str | None = None) -> subprocess.CompletedProcess[str]:
    # Without the caller's STACK, name, email or make flags (make test runs this suite from inside make).
    env = {k: v for k, v in os.environ.items() if k not in {"STACK", "name", "email", "MAKEFLAGS", "MAKELEVEL", "MFLAGS"}}
    if path:
        env["PATH"] = path
    return subprocess.run(["make", "--no-print-directory", *args], cwd=workdir, env=env, capture_output=True, text=True, timeout=30)


def test_plain_make_lists_the_targets(workdir):
    result = make(workdir)
    assert result.returncode == 0, result.stderr
    for target in TARGETS:
        assert target in result.stdout


def test_up_creates_env_then_starts_the_real_instance_and_waits(workdir):
    result = make(workdir, "-n", "up")
    assert result.returncode == 0, result.stderr
    assert f"docker compose {UP}" in result.stdout.splitlines()
    assert result.stdout.index("/dev/urandom") < result.stdout.index(f"docker compose {UP}")
    assert "--build" not in result.stdout
    assert not (workdir / ".env").exists()


@pytest.mark.parametrize("stack", ["dev", "e2e"])
def test_up_with_a_stack_uses_its_own_project_and_env_file_and_never_env(workdir, stack):
    result = make(workdir, "-n", "up", f"STACK={stack}")
    assert result.returncode == 0, result.stderr
    assert f"docker compose -p megooitadmin-{stack} --env-file tools/stacks/{stack}.env {STACK_FILES} {UP_BUILD}" in result.stdout.splitlines()
    assert "/dev/urandom" not in result.stdout
    assert not (workdir / ".env").exists()


def test_upgrade_completes_env_then_pulls_then_restarts_the_real_instance(workdir):
    result = make(workdir, "-n", "upgrade")
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert "docker compose pull" in lines
    assert f"docker compose {UP}" in lines
    out = result.stdout
    assert out.index("/dev/urandom") < out.index("docker compose pull") < out.index(f"docker compose {UP}")
    assert not (workdir / ".env").exists()


def test_upgrade_ends_with_a_new_caddy_container_that_reads_the_pulled_caddyfile(workdir):
    # Compose sees no change when only the content of a mounted file is new, so Caddy would keep its old settings.
    result = make(workdir, "-n", "upgrade")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-2:] == [f"docker compose {UP}", f"docker compose {NEW_CADDY}"]


@pytest.mark.parametrize("stack", ["dev", "e2e"])
def test_upgrade_with_a_stack_stops_and_runs_nothing(workdir, stack):
    bin_dir = workdir / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text('#!/bin/sh\ntouch "$(dirname "$0")/ran"\n')
    docker.chmod(0o755)
    result = make(workdir, "upgrade", f"STACK={stack}", path=f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    assert result.returncode != 0
    assert "make upgrade acts on the real instance only" in result.stderr
    assert not (bin_dir / "ran").exists()
    assert not (workdir / ".env").exists()


@pytest.mark.parametrize(
    ("target", "command"),
    [
        ("logs", "logs -f"),
        ("migrate", "exec backend alembic upgrade head"),
        ("shell-backend", "exec backend bash"),
    ],
)
def test_the_stack_targets_act_on_the_chosen_stack(workdir, target, command):
    result = make(workdir, "-n", target, "STACK=dev")
    assert f"docker compose -p megooitadmin-dev --env-file tools/stacks/dev.env {STACK_FILES} {command}" in result.stdout.splitlines()


@pytest.mark.parametrize("stack", ["dev", "e2e"])
def test_up_with_a_stack_authorizes_its_key_in_the_fake_server(workdir, stack):
    result = make(workdir, "-n", "up", f"STACK={stack}")
    assert result.returncode == 0, result.stderr
    compose = f"docker compose -p megooitadmin-{stack} --env-file tools/stacks/{stack}.env {STACK_FILES}"
    pipe = f"{compose} exec -T backend python -m app.ssh.cli public-key | {compose} exec -T fake-server authorize-key"
    assert pipe in result.stdout.splitlines()
    assert result.stdout.index(UP_BUILD) < result.stdout.index(pipe)


@pytest.mark.parametrize("target", ["up", "upgrade", "down"])
def test_the_real_instance_never_gets_a_fake_server(workdir, target):
    result = make(workdir, "-n", target)
    assert result.returncode == 0, result.stderr
    assert "fake-server" not in result.stdout


@pytest.mark.parametrize(
    ("args", "compose"),
    [
        ([], "docker compose"),
        (["STACK=dev"], f"docker compose -p megooitadmin-dev --env-file tools/stacks/dev.env {STACK_FILES}"),
    ],
)
def test_ssh_public_key_prints_the_key_of_the_chosen_stack(workdir, args, compose):
    result = make(workdir, "-n", "ssh-public-key", *args)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [f"{compose} exec -T backend python -m app.ssh.cli public-key"]


@pytest.mark.parametrize(
    ("args", "compose"),
    [
        ([], "docker compose"),
        (["STACK=dev"], f"docker compose -p megooitadmin-dev --env-file tools/stacks/dev.env {STACK_FILES}"),
    ],
)
def test_ssh_commands_key_prints_the_commands_key_of_the_chosen_stack(workdir, args, compose):
    result = make(workdir, "-n", "ssh-commands-key", *args)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [f"{compose} exec -T backend python -m app.ssh.cli public-key --commands"]


@pytest.mark.parametrize(
    ("args", "compose"),
    [
        ([], "docker compose"),
        (["STACK=dev"], f"docker compose -p megooitadmin-dev --env-file tools/stacks/dev.env {STACK_FILES}"),
    ],
)
def test_reindex_asks_for_a_rebuild_in_the_chosen_stack(workdir, args, compose):
    result = make(workdir, "-n", "reindex", *args)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [f"{compose} exec -T backend python -m app.search.cli reindex"]


@pytest.mark.parametrize("target", ["ssh-commands-key", "reindex"])
def test_help_says_the_target_acts_on_the_real_instance_without_stack(workdir, target):
    result = make(workdir)
    [line] = [line for line in result.stdout.splitlines() if line.startswith("Without STACK")]
    assert target in line


@pytest.mark.parametrize("stack", ["dev", "e2e"])
def test_fake_server_swap_swaps_in_the_chosen_stack(workdir, stack):
    result = make(workdir, "-n", "fake-server-swap", f"STACK={stack}")
    assert result.returncode == 0, result.stderr
    command = f"docker compose -p megooitadmin-{stack} --env-file tools/stacks/{stack}.env {STACK_FILES} exec -T fake-server swap-host-key"
    assert command in result.stdout.splitlines()


def test_fake_server_swap_without_a_stack_runs_nothing(workdir):
    bin_dir = workdir / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text('#!/bin/sh\ntouch "$(dirname "$0")/ran"\n')
    docker.chmod(0o755)
    result = make(workdir, "fake-server-swap", path=f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    assert result.returncode != 0
    assert "needs STACK=dev or STACK=e2e" in result.stderr
    assert not (bin_dir / "ran").exists()


@pytest.mark.parametrize(
    "env", [None, "POSTGRES_PASSWORD=abc\n", "#SANDBOXES=on\n", "SANDBOXES=off\n", "SANDBOXES=onn\n"]
)
def test_without_sandboxes_on_the_real_instance_runs_only_docker_compose_yml(workdir, env):
    if env is not None:
        (workdir / ".env").write_text(env)
    lines = make(workdir, "-n", "up").stdout.splitlines()
    assert f"docker compose {UP}" in lines
    assert "docker compose up -d --wait --wait-timeout 300 --remove-orphans" in lines
    assert "docker-compose.sandboxes.yml" not in "\n".join(lines)
    upgrade = make(workdir, "-n", "upgrade").stdout.splitlines()
    assert "docker compose pull" in upgrade
    assert f"docker compose {UP}" in upgrade
    assert "--profile" not in "\n".join(lines + upgrade)
    assert make(workdir, "-n", "down").stdout.splitlines() == ["docker compose down"]


def test_sandboxes_on_adds_the_sandboxes_file_to_the_real_instance(workdir):
    (workdir / ".env").write_text("POSTGRES_PASSWORD=abc\nSANDBOXES=on\nLAUNCHER_TOKEN=def\n")
    compose = f"docker compose {SANDBOX_FILES}"
    up = make(workdir, "-n", "up")
    assert up.returncode == 0, up.stderr
    lines = up.stdout.splitlines()
    # The agent images are on no service that runs: up pulls the missing ones, for the launcher's sandboxes.
    pull = f"{compose} --profile agents pull --policy missing"
    assert pull in lines and f"{compose} {UP}" in lines
    assert lines.index(pull) < lines.index(f"{compose} {UP}")
    upgrade = make(workdir, "-n", "upgrade").stdout.splitlines()
    assert f"{compose} --profile agents pull" in upgrade
    assert upgrade.index(f"{compose} --profile agents pull") < upgrade.index(f"{compose} {UP}")
    assert make(workdir, "-n", "down").stdout.splitlines() == [f"{compose} down"]
    assert make(workdir, "-n", "logs").stdout.splitlines() == [f"{compose} logs -f"]


def test_sandboxes_on_in_env_does_not_change_a_stack(workdir):
    (workdir / ".env").write_text("SANDBOXES=on\n")
    result = make(workdir, "-n", "down", "STACK=dev")
    compose = f"docker compose -p megooitadmin-dev --env-file tools/stacks/dev.env {STACK_FILES}"
    assert result.stdout.splitlines() == [f"{compose} down"]


@pytest.mark.parametrize("stack", ["dev", "e2e"])
def test_a_stack_never_pulls_the_agent_images(workdir, stack):
    # A stack builds its agent images from the checkout (tools/sandbox/docker-compose.stack.yml).
    (workdir / ".env").write_text("SANDBOXES=on\n")
    result = make(workdir, "-n", "up", f"STACK={stack}")
    assert result.returncode == 0, result.stderr
    assert "--profile" not in result.stdout


def test_down_keeps_the_database_volume(workdir):
    result = make(workdir, "-n", "down")
    assert result.stdout.splitlines() == ["docker compose down"]


@pytest.mark.parametrize("stack", ["prod", "dev e2e"])
def test_an_unknown_stack_stops(workdir, stack):
    result = make(workdir, "-n", "down", f"STACK={stack}")
    assert result.returncode != 0
    assert "STACK must be dev or e2e" in result.stderr


def assert_a_second_run_changes_nothing(workdir: Path) -> None:
    env_file = workdir / ".env"
    content, mtime = env_file.read_text(), env_file.stat().st_mtime_ns
    second = make(workdir, ".env")
    assert second.returncode == 0, second.stderr
    assert "Created" not in second.stdout
    assert "Added" not in second.stdout
    assert (env_file.read_text(), env_file.stat().st_mtime_ns) == (content, mtime)


COLLECTOR_LINE = r"POSTGRES_COLLECTOR_PASSWORD=[0-9a-f]{32}\n"
LOGS_LINE = r"POSTGRES_LOGS_PASSWORD=[0-9a-f]{32}\n"
EXECUTOR_LINE = r"POSTGRES_EXECUTOR_PASSWORD=[0-9a-f]{32}\n"
VAULT_TOKEN_LINES = (
    r"VAULT_TOKEN_BACKEND=[0-9a-f]{64}\nVAULT_TOKEN_COLLECTOR=[0-9a-f]{64}\nVAULT_TOKEN_LOGS=[0-9a-f]{64}\n"
)
VAULT_TOKEN_ADDED = [
    "Added VAULT_TOKEN_BACKEND to .env: the backend asks the executor's vault door with it.",
    "Added VAULT_TOKEN_COLLECTOR to .env: the collector asks the executor's vault door with it.",
    "Added VAULT_TOKEN_LOGS to .env: the logs worker asks the executor's vault door with it.",
]
COMPLETE_VAULT_TOKENS = "".join(
    f"VAULT_TOKEN_{caller}={digit * 64}\n" for caller, digit in (("BACKEND", "1"), ("COLLECTOR", "2"), ("LOGS", "3"))
)
# The gateway's role password, its session key and its vault door token come last, after the other vault tokens.
GATEWAY_LINES = (
    r"POSTGRES_GATEWAY_PASSWORD=[0-9a-f]{32}\nGATEWAY_SESSION_KEY=[0-9a-f]{64}\nVAULT_TOKEN_GATEWAY=[0-9a-f]{64}\n"
)
GATEWAY_ADDED = [
    "Added POSTGRES_GATEWAY_PASSWORD to .env: the gateway reads as the restricted role megooitadmin_gateway.",
    "Added GATEWAY_SESSION_KEY to .env: the gateway checks agent sessions' tokens with it.",
    "Added VAULT_TOKEN_GATEWAY to .env: the gateway asks the executor's vault door with it.",
]
COMPLETE_GATEWAY = f"POSTGRES_GATEWAY_PASSWORD=pqr\nGATEWAY_SESSION_KEY={'4' * 64}\nVAULT_TOKEN_GATEWAY={'5' * 64}\n"
# The executor's door token comes last of all: the gateway asks the executor to run approved commands with it.
EXECUTOR_TOKEN_LINE = r"EXECUTOR_TOKEN=[0-9a-f]{64}\n"
EXECUTOR_TOKEN_ADDED = "Added EXECUTOR_TOKEN to .env: the gateway asks the executor to run approved commands with it."
COMPLETE_EXECUTOR_TOKEN = f"EXECUTOR_TOKEN={'6' * 64}\n"
# The agent worker's role password and its vault door token come after it.
AGENT_LINES = r"POSTGRES_AGENT_PASSWORD=[0-9a-f]{32}\nVAULT_TOKEN_AGENT=[0-9a-f]{64}\n"
AGENT_ADDED = [
    "Added POSTGRES_AGENT_PASSWORD to .env: the agent worker reads sessions as the restricted role megooitadmin_agent.",
    "Added VAULT_TOKEN_AGENT to .env: the agent worker asks the executor's vault door with it.",
]
COMPLETE_AGENT = f"POSTGRES_AGENT_PASSWORD=stu\nVAULT_TOKEN_AGENT={'7' * 64}\n"
# The sandboxes' four values come next: the relay's role password, its vault door token, the relay tokens' key and the
# launcher's door token.
RELAY_LINES = (
    r"POSTGRES_RELAY_PASSWORD=[0-9a-f]{32}\nVAULT_TOKEN_RELAY=[0-9a-f]{64}\nRELAY_SESSION_KEY=[0-9a-f]{64}\n"
    r"LAUNCHER_TOKEN=[0-9a-f]{64}\n"
)
RELAY_ADDED = [
    "Added POSTGRES_RELAY_PASSWORD to .env: the model relay reads sessions as the restricted role megooitadmin_relay.",
    "Added VAULT_TOKEN_RELAY to .env: the model relay asks the executor's vault door with it.",
    "Added RELAY_SESSION_KEY to .env: the agent worker and the model relay sign and check relay tokens with it.",
    "Added LAUNCHER_TOKEN to .env: the agent worker opens sandboxes at the launcher's door with it.",
]
COMPLETE_RELAY = (
    f"POSTGRES_RELAY_PASSWORD=vwx\nVAULT_TOKEN_RELAY={'8' * 64}\nRELAY_SESSION_KEY={'9' * 64}\n"
    f"LAUNCHER_TOKEN={'a' * 64}\n"
)
# Search's three values come after them: the indexer's role password, its vault door token and Meilisearch's master key.
INDEXER_LINES = (
    r"POSTGRES_INDEXER_PASSWORD=[0-9a-f]{32}\nVAULT_TOKEN_INDEXER=[0-9a-f]{64}\nMEILI_MASTER_KEY=[0-9a-f]{64}\n"
)
INDEXER_ADDED = [
    "Added POSTGRES_INDEXER_PASSWORD to .env: the indexer reads what search shows as the restricted role megooitadmin_indexer.",
    "Added VAULT_TOKEN_INDEXER to .env: the indexer asks the executor's vault door with it.",
    "Added MEILI_MASTER_KEY to .env: Meilisearch, the backend and the indexer work out the search keys with it.",
]
COMPLETE_INDEXER = f"POSTGRES_INDEXER_PASSWORD=yza\nVAULT_TOKEN_INDEXER={'b' * 64}\nMEILI_MASTER_KEY={'c' * 64}\n"


def test_the_env_rule_writes_nine_passwords_and_twelve_tokens_and_keys_only_its_owner_can_read(workdir):
    first = make(workdir, ".env")
    assert first.returncode == 0, first.stderr
    assert "Created .env" in first.stdout
    env_file = workdir / ".env"
    # No AUTH_SECRET_KEY: the vault holds every credential, and only the re-seal of an older install reads it.
    match = re.fullmatch(
        r"POSTGRES_PASSWORD=([0-9a-f]{32})\nPOSTGRES_API_PASSWORD=([0-9a-f]{32})\n"
        r"POSTGRES_COLLECTOR_PASSWORD=([0-9a-f]{32})\nPOSTGRES_LOGS_PASSWORD=([0-9a-f]{32})\n"
        r"POSTGRES_EXECUTOR_PASSWORD=([0-9a-f]{32})\n"
        r"VAULT_TOKEN_BACKEND=([0-9a-f]{64})\nVAULT_TOKEN_COLLECTOR=([0-9a-f]{64})\nVAULT_TOKEN_LOGS=([0-9a-f]{64})\n"
        r"POSTGRES_GATEWAY_PASSWORD=([0-9a-f]{32})\nGATEWAY_SESSION_KEY=([0-9a-f]{64})\n"
        r"VAULT_TOKEN_GATEWAY=([0-9a-f]{64})\nEXECUTOR_TOKEN=([0-9a-f]{64})\n"
        r"POSTGRES_AGENT_PASSWORD=([0-9a-f]{32})\nVAULT_TOKEN_AGENT=([0-9a-f]{64})\n"
        r"POSTGRES_RELAY_PASSWORD=([0-9a-f]{32})\nVAULT_TOKEN_RELAY=([0-9a-f]{64})\n"
        r"RELAY_SESSION_KEY=([0-9a-f]{64})\nLAUNCHER_TOKEN=([0-9a-f]{64})\n"
        r"POSTGRES_INDEXER_PASSWORD=([0-9a-f]{32})\nVAULT_TOKEN_INDEXER=([0-9a-f]{64})\n"
        r"MEILI_MASTER_KEY=([0-9a-f]{64})\n",
        env_file.read_text(),
    )
    assert match
    assert len({match.group(i) for i in (1, 2, 3, 4, 5, 9, 13, 15, 19)}) == 9
    assert len({match.group(i) for i in (6, 7, 8, 10, 11, 12, 14, 16, 17, 18, 20, 21)}) == 12
    assert "AUTH_SECRET_KEY" not in first.stdout
    assert env_file.stat().st_mode & 0o777 == 0o600
    assert_a_second_run_changes_nothing(workdir)


def test_the_env_rule_adds_the_api_password_to_an_older_env(workdir):
    env_file = workdir / ".env"
    original = f"POSTGRES_PASSWORD={'a1' * 16}\nMEGOOITADMIN_HTTP_PORT=127.0.0.1:8080\n"
    env_file.write_text(original)
    env_file.chmod(0o600)
    result = make(workdir, ".env")
    assert result.returncode == 0, result.stderr
    assert "Added POSTGRES_API_PASSWORD" in result.stdout
    assert "AUTH_SECRET_KEY" not in result.stdout
    assert "Added POSTGRES_COLLECTOR_PASSWORD" in result.stdout
    assert "Added POSTGRES_LOGS_PASSWORD" in result.stdout
    assert "Added POSTGRES_EXECUTOR_PASSWORD" in result.stdout
    added_lines = [
        *VAULT_TOKEN_ADDED, *GATEWAY_ADDED, EXECUTOR_TOKEN_ADDED, *AGENT_ADDED, *RELAY_ADDED, *INDEXER_ADDED
    ]
    assert all(line in result.stdout for line in added_lines)
    content = env_file.read_text()
    assert content.startswith(original)
    added = (
        r"POSTGRES_API_PASSWORD=[0-9a-f]{32}\n" + COLLECTOR_LINE + LOGS_LINE + EXECUTOR_LINE + VAULT_TOKEN_LINES
        + GATEWAY_LINES + EXECUTOR_TOKEN_LINE + AGENT_LINES + RELAY_LINES + INDEXER_LINES
    )
    assert re.fullmatch(added, content[len(original) :])
    assert env_file.stat().st_mode & 0o777 == 0o600
    assert_a_second_run_changes_nothing(workdir)


def test_the_env_rule_adds_no_key_to_an_env_with_both_passwords(workdir):
    env_file = workdir / ".env"
    original = "POSTGRES_PASSWORD=abc\nPOSTGRES_API_PASSWORD=def\n"
    env_file.write_text(original)
    env_file.chmod(0o600)
    result = make(workdir, ".env")
    assert result.returncode == 0, result.stderr
    assert "AUTH_SECRET_KEY" not in result.stdout
    assert "Added POSTGRES_API_PASSWORD" not in result.stdout
    content = env_file.read_text()
    assert content.startswith(original)
    added = (
        COLLECTOR_LINE + LOGS_LINE + EXECUTOR_LINE + VAULT_TOKEN_LINES + GATEWAY_LINES + EXECUTOR_TOKEN_LINE
        + AGENT_LINES + RELAY_LINES + INDEXER_LINES
    )
    assert re.fullmatch(added, content[len(original) :])
    assert env_file.stat().st_mode & 0o777 == 0o600
    assert_a_second_run_changes_nothing(workdir)


def test_the_env_rule_puts_the_added_line_on_a_line_of_its_own(workdir):
    env_file = workdir / ".env"
    env_file.write_text("POSTGRES_PASSWORD=abc")
    result = make(workdir, ".env")
    assert result.returncode == 0, result.stderr
    added = (
        r"POSTGRES_API_PASSWORD=[0-9a-f]{32}\n" + COLLECTOR_LINE + LOGS_LINE + EXECUTOR_LINE + VAULT_TOKEN_LINES
        + GATEWAY_LINES + EXECUTOR_TOKEN_LINE + AGENT_LINES + RELAY_LINES + INDEXER_LINES
    )
    assert re.fullmatch(r"POSTGRES_PASSWORD=abc\n" + added, env_file.read_text())


def test_the_env_rule_adds_only_the_collector_password_to_an_env_without_it(workdir):
    env_file = workdir / ".env"
    original = f"POSTGRES_PASSWORD=abc\nPOSTGRES_API_PASSWORD=def\nAUTH_SECRET_KEY={'0f' * 32}\n"
    env_file.write_text(original)
    env_file.chmod(0o600)
    result = make(workdir, ".env")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "Added POSTGRES_COLLECTOR_PASSWORD to .env: the collector writes samples as the restricted role megooitadmin_collector.",
        "Added POSTGRES_LOGS_PASSWORD to .env: the logs worker reads servers as the restricted role megooitadmin_logs.",
        "Added POSTGRES_EXECUTOR_PASSWORD to .env: the executor opens stored secrets as the restricted role megooitadmin_executor.",
        *VAULT_TOKEN_ADDED,
        *GATEWAY_ADDED,
        EXECUTOR_TOKEN_ADDED,
        *AGENT_ADDED,
        *RELAY_ADDED,
        *INDEXER_ADDED,
    ]
    content = env_file.read_text()
    assert content.startswith(original)
    added = (
        COLLECTOR_LINE + LOGS_LINE + EXECUTOR_LINE + VAULT_TOKEN_LINES + GATEWAY_LINES + EXECUTOR_TOKEN_LINE
        + AGENT_LINES + RELAY_LINES + INDEXER_LINES
    )
    assert re.fullmatch(added, content[len(original) :])
    assert env_file.stat().st_mode & 0o777 == 0o600
    assert_a_second_run_changes_nothing(workdir)


def test_the_env_rule_adds_only_the_logs_password_to_an_env_without_it(workdir):
    env_file = workdir / ".env"
    original = f"POSTGRES_PASSWORD=abc\nPOSTGRES_API_PASSWORD=def\nPOSTGRES_COLLECTOR_PASSWORD=ghi\nAUTH_SECRET_KEY={'0f' * 32}\n"
    env_file.write_text(original)
    env_file.chmod(0o600)
    result = make(workdir, ".env")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "Added POSTGRES_LOGS_PASSWORD to .env: the logs worker reads servers as the restricted role megooitadmin_logs.",
        "Added POSTGRES_EXECUTOR_PASSWORD to .env: the executor opens stored secrets as the restricted role megooitadmin_executor.",
        *VAULT_TOKEN_ADDED,
        *GATEWAY_ADDED,
        EXECUTOR_TOKEN_ADDED,
        *AGENT_ADDED,
        *RELAY_ADDED,
        *INDEXER_ADDED,
    ]
    content = env_file.read_text()
    assert content.startswith(original)
    added = (
        LOGS_LINE + EXECUTOR_LINE + VAULT_TOKEN_LINES + GATEWAY_LINES + EXECUTOR_TOKEN_LINE + AGENT_LINES + RELAY_LINES
        + INDEXER_LINES
    )
    assert re.fullmatch(added, content[len(original) :])
    assert env_file.stat().st_mode & 0o777 == 0o600
    assert_a_second_run_changes_nothing(workdir)


def test_the_env_rule_adds_only_the_executor_password_to_an_env_without_it(workdir):
    env_file = workdir / ".env"
    original = (
        "POSTGRES_PASSWORD=abc\nPOSTGRES_API_PASSWORD=def\nPOSTGRES_COLLECTOR_PASSWORD=ghi\nPOSTGRES_LOGS_PASSWORD=jkl\n"
        f"AUTH_SECRET_KEY={'0f' * 32}\n"
    )
    env_file.write_text(original)
    env_file.chmod(0o600)
    result = make(workdir, ".env")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "Added POSTGRES_EXECUTOR_PASSWORD to .env: the executor opens stored secrets as the restricted role megooitadmin_executor.",
        *VAULT_TOKEN_ADDED,
        *GATEWAY_ADDED,
        EXECUTOR_TOKEN_ADDED,
        *AGENT_ADDED,
        *RELAY_ADDED,
        *INDEXER_ADDED,
    ]
    content = env_file.read_text()
    assert content.startswith(original)
    added = (
        EXECUTOR_LINE + VAULT_TOKEN_LINES + GATEWAY_LINES + EXECUTOR_TOKEN_LINE + AGENT_LINES + RELAY_LINES
        + INDEXER_LINES
    )
    assert re.fullmatch(added, content[len(original) :])
    assert env_file.stat().st_mode & 0o777 == 0o600
    assert_a_second_run_changes_nothing(workdir)


@pytest.mark.parametrize("missing", [0, 1, 2], ids=["backend", "collector", "logs"])
def test_the_env_rule_adds_only_the_missing_vault_token_to_an_older_env(workdir, missing):
    env_file = workdir / ".env"
    tokens = COMPLETE_VAULT_TOKENS.splitlines(keepends=True)
    name = tokens.pop(missing).split("=", 1)[0]
    original = (
        "POSTGRES_PASSWORD=abc\nPOSTGRES_API_PASSWORD=def\nPOSTGRES_COLLECTOR_PASSWORD=ghi\nPOSTGRES_LOGS_PASSWORD=jkl\n"
        f"POSTGRES_EXECUTOR_PASSWORD=mno\nAUTH_SECRET_KEY={'0f' * 32}\n" + "".join(tokens)
        + COMPLETE_GATEWAY + COMPLETE_EXECUTOR_TOKEN + COMPLETE_AGENT + COMPLETE_RELAY + COMPLETE_INDEXER
    )
    env_file.write_text(original)
    env_file.chmod(0o600)
    result = make(workdir, ".env")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [VAULT_TOKEN_ADDED[missing]]
    content = env_file.read_text()
    assert content.startswith(original)
    assert re.fullmatch(rf"{name}=[0-9a-f]{{64}}\n", content[len(original) :])
    assert env_file.stat().st_mode & 0o777 == 0o600
    assert_a_second_run_changes_nothing(workdir)


@pytest.mark.parametrize("missing", [0, 1, 2], ids=["gateway_password", "session_key", "vault_token"])
def test_the_env_rule_adds_only_the_missing_gateway_line_to_an_older_env(workdir, missing):
    env_file = workdir / ".env"
    lines = COMPLETE_GATEWAY.splitlines(keepends=True)
    name = lines.pop(missing).split("=", 1)[0]
    original = (
        "POSTGRES_PASSWORD=abc\nPOSTGRES_API_PASSWORD=def\nPOSTGRES_COLLECTOR_PASSWORD=ghi\nPOSTGRES_LOGS_PASSWORD=jkl\n"
        f"POSTGRES_EXECUTOR_PASSWORD=mno\nAUTH_SECRET_KEY={'0f' * 32}\n" + COMPLETE_VAULT_TOKENS + "".join(lines)
        + COMPLETE_EXECUTOR_TOKEN + COMPLETE_AGENT + COMPLETE_RELAY + COMPLETE_INDEXER
    )
    env_file.write_text(original)
    env_file.chmod(0o600)
    result = make(workdir, ".env")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [GATEWAY_ADDED[missing]]
    content = env_file.read_text()
    assert content.startswith(original)
    length = 32 if missing == 0 else 64
    assert re.fullmatch(rf"{name}=[0-9a-f]{{{length}}}\n", content[len(original) :])
    assert env_file.stat().st_mode & 0o777 == 0o600
    assert_a_second_run_changes_nothing(workdir)


def test_the_env_rule_adds_only_the_executor_token_to_an_env_without_it(workdir):
    env_file = workdir / ".env"
    original = (
        "POSTGRES_PASSWORD=abc\nPOSTGRES_API_PASSWORD=def\nPOSTGRES_COLLECTOR_PASSWORD=ghi\nPOSTGRES_LOGS_PASSWORD=jkl\n"
        f"POSTGRES_EXECUTOR_PASSWORD=mno\nAUTH_SECRET_KEY={'0f' * 32}\n" + COMPLETE_VAULT_TOKENS + COMPLETE_GATEWAY
        + COMPLETE_AGENT + COMPLETE_RELAY + COMPLETE_INDEXER
    )
    env_file.write_text(original)
    env_file.chmod(0o600)
    result = make(workdir, ".env")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [EXECUTOR_TOKEN_ADDED]
    content = env_file.read_text()
    assert content.startswith(original)
    assert re.fullmatch(EXECUTOR_TOKEN_LINE, content[len(original) :])
    assert env_file.stat().st_mode & 0o777 == 0o600
    assert_a_second_run_changes_nothing(workdir)


@pytest.mark.parametrize("missing", [0, 1], ids=["agent_password", "vault_token"])
def test_the_env_rule_adds_only_the_missing_agent_line_to_an_older_env(workdir, missing):
    env_file = workdir / ".env"
    lines = COMPLETE_AGENT.splitlines(keepends=True)
    name = lines.pop(missing).split("=", 1)[0]
    original = (
        "POSTGRES_PASSWORD=abc\nPOSTGRES_API_PASSWORD=def\nPOSTGRES_COLLECTOR_PASSWORD=ghi\nPOSTGRES_LOGS_PASSWORD=jkl\n"
        f"POSTGRES_EXECUTOR_PASSWORD=mno\nAUTH_SECRET_KEY={'0f' * 32}\n" + COMPLETE_VAULT_TOKENS + COMPLETE_GATEWAY
        + COMPLETE_EXECUTOR_TOKEN + "".join(lines) + COMPLETE_RELAY + COMPLETE_INDEXER
    )
    env_file.write_text(original)
    env_file.chmod(0o600)
    result = make(workdir, ".env")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [AGENT_ADDED[missing]]
    content = env_file.read_text()
    assert content.startswith(original)
    length = 32 if missing == 0 else 64
    assert re.fullmatch(rf"{name}=[0-9a-f]{{{length}}}\n", content[len(original) :])
    assert env_file.stat().st_mode & 0o777 == 0o600
    assert_a_second_run_changes_nothing(workdir)


@pytest.mark.parametrize(
    "missing", [0, 1, 2, 3], ids=["relay_password", "vault_token", "relay_session_key", "launcher_token"]
)
def test_the_env_rule_adds_only_the_missing_sandbox_line_to_an_older_env(workdir, missing):
    env_file = workdir / ".env"
    lines = COMPLETE_RELAY.splitlines(keepends=True)
    name = lines.pop(missing).split("=", 1)[0]
    original = (
        "POSTGRES_PASSWORD=abc\nPOSTGRES_API_PASSWORD=def\nPOSTGRES_COLLECTOR_PASSWORD=ghi\nPOSTGRES_LOGS_PASSWORD=jkl\n"
        f"POSTGRES_EXECUTOR_PASSWORD=mno\nAUTH_SECRET_KEY={'0f' * 32}\n" + COMPLETE_VAULT_TOKENS + COMPLETE_GATEWAY
        + COMPLETE_EXECUTOR_TOKEN + COMPLETE_AGENT + "".join(lines) + COMPLETE_INDEXER
    )
    env_file.write_text(original)
    env_file.chmod(0o600)
    result = make(workdir, ".env")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [RELAY_ADDED[missing]]
    content = env_file.read_text()
    assert content.startswith(original)
    length = 32 if missing == 0 else 64
    assert re.fullmatch(rf"{name}=[0-9a-f]{{{length}}}\n", content[len(original) :])
    assert env_file.stat().st_mode & 0o777 == 0o600
    assert_a_second_run_changes_nothing(workdir)


def test_the_env_rule_adds_the_four_sandbox_values_to_an_older_env(workdir):
    # An install from before the sandboxes: every other value is there, and only the four are appended, in order.
    env_file = workdir / ".env"
    original = (
        "POSTGRES_PASSWORD=abc\nPOSTGRES_API_PASSWORD=def\nPOSTGRES_COLLECTOR_PASSWORD=ghi\nPOSTGRES_LOGS_PASSWORD=jkl\n"
        "POSTGRES_EXECUTOR_PASSWORD=mno\n" + COMPLETE_VAULT_TOKENS + COMPLETE_GATEWAY + COMPLETE_EXECUTOR_TOKEN
        + COMPLETE_AGENT + COMPLETE_INDEXER
    )
    env_file.write_text(original)
    env_file.chmod(0o600)
    result = make(workdir, ".env")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == RELAY_ADDED
    content = env_file.read_text()
    assert content.startswith(original)
    match = re.fullmatch(
        r"POSTGRES_RELAY_PASSWORD=[0-9a-f]{32}\nVAULT_TOKEN_RELAY=([0-9a-f]{64})\n"
        r"RELAY_SESSION_KEY=([0-9a-f]{64})\nLAUNCHER_TOKEN=([0-9a-f]{64})\n",
        content[len(original) :],
    )
    assert match
    assert len(set(match.groups())) == 3
    assert env_file.stat().st_mode & 0o777 == 0o600
    assert_a_second_run_changes_nothing(workdir)


@pytest.mark.parametrize("missing", [0, 1, 2], ids=["indexer_password", "vault_token", "meili_master_key"])
def test_the_env_rule_adds_only_the_missing_search_line_to_an_older_env(workdir, missing):
    env_file = workdir / ".env"
    lines = COMPLETE_INDEXER.splitlines(keepends=True)
    name = lines.pop(missing).split("=", 1)[0]
    original = (
        "POSTGRES_PASSWORD=abc\nPOSTGRES_API_PASSWORD=def\nPOSTGRES_COLLECTOR_PASSWORD=ghi\nPOSTGRES_LOGS_PASSWORD=jkl\n"
        f"POSTGRES_EXECUTOR_PASSWORD=mno\nAUTH_SECRET_KEY={'0f' * 32}\n" + COMPLETE_VAULT_TOKENS + COMPLETE_GATEWAY
        + COMPLETE_EXECUTOR_TOKEN + COMPLETE_AGENT + COMPLETE_RELAY + "".join(lines)
    )
    env_file.write_text(original)
    env_file.chmod(0o600)
    result = make(workdir, ".env")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [INDEXER_ADDED[missing]]
    content = env_file.read_text()
    assert content.startswith(original)
    length = 32 if missing == 0 else 64
    assert re.fullmatch(rf"{name}=[0-9a-f]{{{length}}}\n", content[len(original) :])
    assert env_file.stat().st_mode & 0o777 == 0o600
    assert_a_second_run_changes_nothing(workdir)


@pytest.mark.parametrize("stack", ["dev", "e2e"])
def test_the_stack_env_files_hold_the_sandbox_values(stack):
    env_file = MAKEFILE.parent / "tools" / "stacks" / f"{stack}.env"
    values = dict(
        line.split("=", 1) for line in env_file.read_text().splitlines() if line and not line.startswith("#")
    )
    assert values["POSTGRES_RELAY_PASSWORD"].isalnum()
    assert values["POSTGRES_RELAY_PASSWORD"] != values["POSTGRES_AGENT_PASSWORD"]
    secrets = {name: value for name, value in values.items() if name.endswith(("_TOKEN", "_KEY")) or "_TOKEN_" in name}
    for name in ("VAULT_TOKEN_RELAY", "RELAY_SESSION_KEY", "LAUNCHER_TOKEN"):
        assert len(values[name]) >= 32, name
    assert len(set(secrets.values())) == len(secrets)


@pytest.mark.parametrize("stack", ["dev", "e2e"])
def test_the_stack_env_files_hold_the_search_values(stack):
    env_file = MAKEFILE.parent / "tools" / "stacks" / f"{stack}.env"
    values = dict(
        line.split("=", 1) for line in env_file.read_text().splitlines() if line and not line.startswith("#")
    )
    passwords = [value for name, value in values.items() if name.startswith("POSTGRES_")]
    assert values["POSTGRES_INDEXER_PASSWORD"].isalnum()
    assert len(set(passwords)) == len(passwords)
    secrets = [value for name, value in values.items() if name.endswith(("_TOKEN", "_KEY")) or "_TOKEN_" in name]
    for name in ("VAULT_TOKEN_INDEXER", "MEILI_MASTER_KEY"):
        assert len(values[name]) >= 32, name
    assert len(set(secrets)) == len(secrets)


def test_the_env_rule_leaves_a_complete_env_untouched(workdir):
    complete = (
        "POSTGRES_PASSWORD=abc\nPOSTGRES_API_PASSWORD=def\nPOSTGRES_COLLECTOR_PASSWORD=ghi\nPOSTGRES_LOGS_PASSWORD=jkl\n"
        f"POSTGRES_EXECUTOR_PASSWORD=mno\nAUTH_SECRET_KEY={'0f' * 32}\n" + COMPLETE_VAULT_TOKENS
        + COMPLETE_GATEWAY + COMPLETE_EXECUTOR_TOKEN + COMPLETE_AGENT + COMPLETE_RELAY + COMPLETE_INDEXER
    )
    (workdir / ".env").write_text(complete)
    assert_a_second_run_changes_nothing(workdir)
    assert (workdir / ".env").read_text() == complete


def test_the_env_rule_keeps_the_auth_secret_key_line_of_an_older_env(workdir):
    # The re-seal of an older install still reads it, once: make up never removes it.
    env_file = workdir / ".env"
    original = f"POSTGRES_PASSWORD=abc\nAUTH_SECRET_KEY={'0f' * 32}\n"
    env_file.write_text(original)
    result = make(workdir, ".env")
    assert result.returncode == 0, result.stderr
    content = env_file.read_text()
    assert content.startswith(original)
    assert content.count("AUTH_SECRET_KEY") == 1


def test_migration_takes_the_next_number_and_the_name_as_its_message(workdir):
    result = make(workdir, "-n", "migration", "name=add_users")
    assert result.returncode == 0, result.stderr
    assert "--rev-id 0008 " in result.stdout
    assert '-m "add users"' in result.stdout


@pytest.mark.parametrize("args", [[], ["name="], ["name=x;y"], ["name=1abc"], ["name=add-users"]])
def test_migration_without_a_valid_name_runs_nothing(workdir, args):
    bin_dir = workdir / "bin"
    bin_dir.mkdir()
    runner = bin_dir / "megoocolab-runner"
    runner.write_text('#!/bin/sh\ntouch "$(dirname "$0")/ran"\n')
    runner.chmod(0o755)
    result = make(workdir, "migration", *args, path=f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    assert result.returncode != 0
    assert "make migration needs a name" in result.stderr
    assert not (bin_dir / "ran").exists()


def test_test_security_runs_the_security_suites(workdir):
    result = make(workdir, "-n", "test-security")
    assert result.returncode == 0, result.stderr
    assert "cd backend && megoocolab-runner services run test -- uv run pytest -n auto tests/security" in result.stdout.splitlines()


def test_test_runs_the_backend_suite_in_parallel(workdir):
    result = make(workdir, "-n", "test")
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert "cd backend && megoocolab-runner services run test -- uv run pytest -n auto" in lines
    assert "cd backend && megoocolab-runner services run image -- uv run pytest -m docker" in lines
    assert "cd backend && megoocolab-runner services run stack -- uv run pytest -m stack" in lines


def test_setup_code_runs_the_command_in_the_chosen_stack(workdir):
    result = make(workdir, "-n", "setup-code", "STACK=dev")
    assert result.returncode == 0, result.stderr
    command = f"docker compose -p megooitadmin-dev --env-file tools/stacks/dev.env {STACK_FILES} exec backend python -m app.auth.cli setup-code"
    assert command in result.stdout.splitlines()


@pytest.mark.parametrize("target", ["reset-mfa", "reset-password"])
def test_the_reset_targets_run_their_command_in_the_chosen_stack(workdir, target):
    result = make(workdir, "-n", target, "email=a@b.c", "STACK=dev")
    assert result.returncode == 0, result.stderr
    command = f'docker compose -p megooitadmin-dev --env-file tools/stacks/dev.env {STACK_FILES} exec backend python -m app.auth.cli {target} "a@b.c"'
    assert command in result.stdout.splitlines()


@pytest.mark.parametrize("target", ["reset-mfa", "reset-password"])
@pytest.mark.parametrize("args", [[], ["email="], ["email=a;b"], ["email=a@b@c"]])
def test_a_reset_target_without_a_valid_email_runs_nothing(workdir, target, args):
    bin_dir = workdir / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text('#!/bin/sh\ntouch "$(dirname "$0")/ran"\n')
    docker.chmod(0o755)
    result = make(workdir, target, *args, path=f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    assert result.returncode != 0
    assert f"make {target} needs an email" in result.stderr
    assert not (bin_dir / "ran").exists()


def test_release_check_runs_the_version_check_then_the_release_plan(workdir):
    result = make(workdir, "-n", "release-check")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["python tools/release/versions.py check", "python tools/release/versions.py plan"]
