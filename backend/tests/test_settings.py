import asyncio
import os

import pytest
from pydantic import ValidationError

from app.approvals.sweeper import ApprovalSweeper
from app.core.config import LauncherSettings, Settings, get_launcher_settings
from app.kb.facts import FactsLoop
from app.kb.summaries import SummaryLoop
from app.main import create_app
from app.ssh.client import MAX_STDIN_TIMEOUT

URL = "postgresql+asyncpg://user:secret@localhost:5432/example_test"


def test_database_url_is_required(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(ValidationError):
        Settings()


def test_a_dotenv_file_is_never_read(monkeypatch, tmp_path):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    (tmp_path / ".env").write_text(f"DATABASE_URL={URL}\n")
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValidationError):
        Settings()


def test_app_version_defaults_to_dev(monkeypatch):
    monkeypatch.delenv("APP_VERSION", raising=False)
    assert Settings(database_url=URL).app_version == "dev"


def test_alembic_url_is_the_owners_url_with_percent_signs_doubled():
    settings = Settings(
        database_url=URL, database_owner_url="postgresql+asyncpg://owner:p%40ss@localhost/example_test"
    )
    assert settings.alembic_url() == "postgresql+asyncpg://owner:p%%40ss@localhost/example_test"


def test_alembic_url_without_the_owners_url_names_the_variable(monkeypatch):
    monkeypatch.delenv("DATABASE_OWNER_URL", raising=False)
    with pytest.raises(RuntimeError, match="DATABASE_OWNER_URL"):
        Settings(database_url=URL).alembic_url()


TEST_KEY = "000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f"


def test_auth_secret_key_is_optional_and_auth_key_names_it(monkeypatch):
    monkeypatch.delenv("AUTH_SECRET_KEY", raising=False)
    settings = Settings(database_url=URL)
    assert settings.auth_secret_key is None
    with pytest.raises(RuntimeError, match="AUTH_SECRET_KEY is not set"):
        settings.auth_key()


@pytest.mark.parametrize("value", ["", None])
def test_an_empty_auth_secret_key_counts_as_unset(monkeypatch, value):
    # Compose passes ${AUTH_SECRET_KEY:-}: an installation whose .env has no key gets an empty variable.
    monkeypatch.setenv("AUTH_SECRET_KEY", "")
    settings = Settings(database_url=URL) if value is None else Settings(database_url=URL, auth_secret_key=value)
    assert settings.auth_secret_key is None


def test_the_collector_settings_have_their_defaults(monkeypatch):
    monkeypatch.delenv("DATABASE_COLLECTOR_URL", raising=False)
    monkeypatch.delenv("COLLECTOR_HEARTBEAT_FILE", raising=False)
    settings = Settings(database_url=URL)
    assert settings.database_collector_url is None
    assert settings.collector_heartbeat_file == "/tmp/megooitadmin-collector.heartbeat"


@pytest.mark.parametrize("key", ["abc", "zz" * 32, "00" * 33])
def test_auth_secret_key_must_be_64_hex_characters(key):
    with pytest.raises(ValidationError, match="AUTH_SECRET_KEY must be 64 hexadecimal characters"):
        Settings(database_url=URL, auth_secret_key=key)


def test_auth_key_is_32_bytes_and_upper_case_is_accepted():
    settings = Settings(database_url=URL, auth_secret_key=TEST_KEY.upper())
    assert settings.auth_key() == bytes(range(32))


def test_session_and_docs_settings_have_their_defaults(monkeypatch):
    for name in ("SESSION_IDLE_MINUTES", "SESSION_ABSOLUTE_MINUTES", "API_DOCS"):
        monkeypatch.delenv(name, raising=False)
    settings = Settings(database_url=URL)
    assert (settings.session_idle_minutes, settings.session_absolute_minutes, settings.api_docs) == (60, 720, False)


def test_session_settings_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("SESSION_IDLE_MINUTES", "15")
    monkeypatch.setenv("SESSION_ABSOLUTE_MINUTES", "480")
    monkeypatch.setenv("API_DOCS", "true")
    settings = Settings(database_url=URL)
    assert (settings.session_idle_minutes, settings.session_absolute_minutes, settings.api_docs) == (15, 480, True)


def test_the_key_is_not_in_the_repr():
    settings = Settings(database_url=URL, auth_secret_key=TEST_KEY)
    assert TEST_KEY not in repr(settings)
    assert "auth_secret_key" not in repr(settings)


def test_ssh_key_file_has_its_default(monkeypatch):
    monkeypatch.delenv("SSH_KEY_FILE", raising=False)
    settings = Settings(database_url=URL)
    assert settings.ssh_key_file == "/var/lib/megooitadmin/ssh/id_ed25519"


def test_valkey_url_is_optional(monkeypatch):
    monkeypatch.delenv("VALKEY_URL", raising=False)
    assert Settings(database_url=URL).valkey_url is None


def test_the_valkey_client_without_valkey_url_names_the_variable(monkeypatch):
    from app.core.valkey import valkey_client

    monkeypatch.delenv("VALKEY_URL", raising=False)
    with pytest.raises(RuntimeError, match="VALKEY_URL"):
        valkey_client(Settings(database_url=URL))


def test_the_notification_settings_have_their_defaults(monkeypatch):
    monkeypatch.delenv("NOTIFICATION_SENDER", raising=False)
    monkeypatch.delenv("WEBHOOK_ALLOW_HTTP", raising=False)
    settings = Settings(database_url=URL)
    assert settings.notification_sender is True
    assert settings.webhook_allow_http is False


def test_sandboxes_are_off_unless_the_environment_says_on(monkeypatch):
    monkeypatch.delenv("SANDBOXES_ON", raising=False)
    assert Settings(database_url=URL).sandboxes_on is False
    monkeypatch.setenv("SANDBOXES_ON", "true")
    assert Settings(database_url=URL).sandboxes_on is True


def test_the_log_stream_settings_have_their_defaults(monkeypatch):
    for name in ("LOG_STREAM_MAX_LINES_PER_SECOND", "LOG_STREAM_IDLE_MINUTES", "LOGS_HEARTBEAT_FILE"):
        monkeypatch.delenv(name, raising=False)
    settings = Settings(database_url=URL)
    assert (settings.log_stream_max_lines_per_second, settings.log_stream_idle_minutes) == (2000, 30)
    assert settings.logs_heartbeat_file == "/tmp/megooitadmin-logs.heartbeat"


VAULT_TOKENS = (
    "VAULT_TOKEN_BACKEND",
    "VAULT_TOKEN_COLLECTOR",
    "VAULT_TOKEN_LOGS",
    "VAULT_TOKEN_GATEWAY",
    "VAULT_TOKEN_AGENT",
    "VAULT_TOKEN",
)


def test_the_vault_settings_have_their_defaults(monkeypatch):
    for name in (
        "DATABASE_EXECUTOR_URL",
        "VAULT_MASTER_KEY_FILE",
        "VAULT_DOOR_PORT",
        "VAULT_DOOR_HOST",
        "VAULT_DOOR_URL",
        "VAULT_RESEAL",
        *VAULT_TOKENS,
    ):
        monkeypatch.delenv(name, raising=False)
    settings = Settings(database_url=URL)
    assert settings.database_executor_url is None
    assert settings.vault_master_key_file == "/var/lib/megooitadmin/vault/master.key"
    assert (settings.vault_door_port, settings.vault_door_host) == (8101, "vault-door")
    assert settings.vault_door_url == "http://vault-door:8101"
    assert settings.vault_reseal is True
    assert settings.vault_token_backend is None
    assert settings.vault_token_collector is None
    assert settings.vault_token_logs is None
    assert settings.vault_token_gateway is None
    assert settings.vault_token_agent is None
    assert settings.vault_token is None


def test_the_vault_tokens_are_never_in_a_repr(monkeypatch):
    tokens = {name: f"{name.lower()}-{'v' * 32}" for name in VAULT_TOKENS}
    for name, value in tokens.items():
        monkeypatch.setenv(name, value)
    settings = Settings(database_url=URL)
    assert settings.vault_token_collector == tokens["VAULT_TOKEN_COLLECTOR"]
    for name, value in tokens.items():
        assert value not in repr(settings)
        assert name.lower() not in repr(settings)


EXECUTOR_LIMITS = (
    "EXECUTOR_PORT",
    "EXECUTOR_TIMEOUT_SECONDS",
    "EXECUTOR_MAX_TIMEOUT_SECONDS",
    "EXECUTOR_MAX_OUTPUT_KB",
)


def test_the_executor_settings_have_their_defaults(monkeypatch):
    for name in ("EXECUTOR_TOKEN", *EXECUTOR_LIMITS):
        monkeypatch.delenv(name, raising=False)
    settings = Settings(database_url=URL)
    assert settings.executor_token is None
    assert (settings.executor_port, settings.executor_timeout_seconds) == (8100, 60)
    assert (settings.executor_max_timeout_seconds, settings.executor_max_output_kb) == (3600, 1024)
    assert settings.executor_max_output_bytes() == 1048576


def test_the_executor_token_is_never_in_a_repr(monkeypatch):
    token = "t" * 40
    monkeypatch.setenv("EXECUTOR_TOKEN", token)
    settings = Settings(database_url=URL)
    assert settings.executor_token == token
    assert token not in repr(settings)


def test_the_gateway_settings_have_their_defaults(monkeypatch):
    for name in ("GATEWAY_SESSION_KEY", "GATEWAY_PORT", "DATABASE_GATEWAY_URL"):
        monkeypatch.delenv(name, raising=False)
    settings = Settings(database_url=URL)
    assert (settings.gateway_session_key, settings.gateway_port, settings.database_gateway_url) == (None, 8200, None)


def test_the_gateway_session_key_is_never_in_a_repr(monkeypatch):
    key = "k" * 40
    monkeypatch.setenv("GATEWAY_SESSION_KEY", key)
    settings = Settings(database_url=URL)
    assert settings.gateway_session_key == key
    assert key not in repr(settings)


def test_the_gateway_port_must_be_a_port(monkeypatch):
    monkeypatch.setenv("GATEWAY_PORT", "0")
    with pytest.raises(ValidationError):
        Settings(database_url=URL)


RELAY_SETTINGS = (
    "RELAY_SESSION_KEY",
    "RELAY_PORT",
    "RELAY_MAX_BODY_MB",
    "RELAY_UPSTREAM_TIMEOUT_SECONDS",
    "DATABASE_RELAY_URL",
    "VAULT_TOKEN_RELAY",
    "LAUNCHER_URL",
    "LAUNCHER_TOKEN",
)


def test_the_relay_settings_have_their_defaults(monkeypatch):
    for name in RELAY_SETTINGS:
        monkeypatch.delenv(name, raising=False)
    settings = Settings(database_url=URL)
    assert (settings.relay_session_key, settings.relay_port, settings.relay_max_body_mb) == (None, 8400, 32)
    assert settings.relay_upstream_timeout_seconds == 600
    assert (settings.database_relay_url, settings.vault_token_relay) == (None, None)
    assert (settings.launcher_url, settings.launcher_token) == (None, None)
    assert settings.relay_max_body_bytes() == 32 * 1024 * 1024


def test_the_relay_port_must_be_a_port(monkeypatch):
    monkeypatch.setenv("RELAY_PORT", "0")
    with pytest.raises(ValidationError):
        Settings(database_url=URL)


def test_the_relay_and_launcher_secrets_are_never_in_a_repr(monkeypatch):
    names = ("RELAY_SESSION_KEY", "VAULT_TOKEN_RELAY", "LAUNCHER_TOKEN")
    secrets = {name: f"{name.lower()}-{'s' * 32}" for name in names}
    for name, value in secrets.items():
        monkeypatch.setenv(name, value)
    settings = Settings(database_url=URL)
    launcher = LauncherSettings()
    assert settings.relay_session_key == secrets["RELAY_SESSION_KEY"]
    assert launcher.launcher_token == secrets["LAUNCHER_TOKEN"]
    for value in secrets.values():
        assert value not in repr(settings)
        assert value not in repr(launcher)


def test_the_indexer_settings_have_their_defaults(monkeypatch):
    for name in ("DATABASE_INDEXER_URL", "VAULT_TOKEN_INDEXER", "MEILI_URL", "MEILI_KEY", "INDEXER_HEARTBEAT_FILE"):
        monkeypatch.delenv(name, raising=False)
    settings = Settings(database_url=URL)
    assert (settings.database_indexer_url, settings.vault_token_indexer) == (None, None)
    assert (settings.meili_url, settings.meili_key) == (None, None)
    assert settings.indexer_heartbeat_file == "/tmp/megooitadmin-indexer.heartbeat"


def test_the_indexers_url_and_token_and_the_search_key_are_never_in_a_repr(monkeypatch):
    names = ("DATABASE_INDEXER_URL", "VAULT_TOKEN_INDEXER", "MEILI_KEY")
    secrets = {name: f"{name.lower()}-{'s' * 32}" for name in names}
    for name, value in secrets.items():
        monkeypatch.setenv(name, value)
    settings = Settings(database_url=URL)
    assert settings.database_indexer_url == secrets["DATABASE_INDEXER_URL"]
    assert settings.vault_token_indexer == secrets["VAULT_TOKEN_INDEXER"]
    assert settings.meili_key == secrets["MEILI_KEY"]
    for value in secrets.values():
        assert value not in repr(settings)


LAUNCHER_SETTINGS = (
    "LAUNCHER_TOKEN",
    "LAUNCHER_PORT",
    "LAUNCHER_NETWORK",
    "LAUNCHER_DOCKER_URL",
    "LAUNCHER_IMAGE_PREFIX",
    "LAUNCHER_IMAGE_TAG",
    "LAUNCHER_MEMORY_MB",
    "LAUNCHER_CPUS",
    "LAUNCHER_PIDS",
    "LAUNCHER_WORKSPACE_MB",
    "LAUNCHER_MAX_SANDBOXES",
    "LAUNCHER_PROBE_AGENT",
    "LAUNCHER_TEST_AGENT",
)


def test_the_launcher_settings_have_their_defaults(monkeypatch):
    # The launcher has no database: its settings never need DATABASE_URL.
    for name in ("DATABASE_URL", *LAUNCHER_SETTINGS):
        monkeypatch.delenv(name, raising=False)
    settings = LauncherSettings()
    assert (settings.launcher_token, settings.launcher_port, settings.launcher_network) == (None, 8300, "sandbox")
    assert settings.launcher_docker_url == "unix:///var/run/docker.sock"
    assert (settings.launcher_image_prefix, settings.launcher_image_tag) == ("ghcr.io/mmhy2003/", "latest")
    assert (settings.launcher_memory_mb, settings.launcher_cpus, settings.launcher_pids) == (1024, 1.0, 256)
    assert (settings.launcher_workspace_mb, settings.launcher_max_sandboxes) == (256, 8)
    assert (settings.launcher_probe_agent, settings.launcher_test_agent) == (False, False)
    assert get_launcher_settings.__wrapped__().launcher_port == 8300


@pytest.mark.parametrize("prefix", ["ghcr.io/x", "a b/", "../"])
def test_a_launcher_image_prefix_must_be_empty_or_end_with_a_slash(monkeypatch, prefix):
    monkeypatch.setenv("LAUNCHER_IMAGE_PREFIX", prefix)
    with pytest.raises(ValidationError, match="LAUNCHER_IMAGE_PREFIX"):
        LauncherSettings()


@pytest.mark.parametrize("prefix", ["", "ghcr.io/mmhy2003/"])
def test_a_launcher_image_prefix_may_be_empty_or_a_registry_path(monkeypatch, prefix):
    monkeypatch.setenv("LAUNCHER_IMAGE_PREFIX", prefix)
    assert LauncherSettings().launcher_image_prefix == prefix


@pytest.mark.parametrize("tag", ["", "a:b", "-x", "x" * 129])
def test_a_launcher_image_tag_must_be_a_docker_tag(monkeypatch, tag):
    monkeypatch.setenv("LAUNCHER_IMAGE_TAG", tag)
    with pytest.raises(ValidationError, match="LAUNCHER_IMAGE_TAG"):
        LauncherSettings()


@pytest.mark.parametrize("name", ["LAUNCHER_MAX_SANDBOXES", "LAUNCHER_CPUS"])
def test_the_launcher_limits_must_be_positive(monkeypatch, name):
    monkeypatch.setenv(name, "0")
    with pytest.raises(ValidationError):
        LauncherSettings()


@pytest.mark.parametrize("name", EXECUTOR_LIMITS)
def test_the_executor_limits_must_be_positive(monkeypatch, name):
    monkeypatch.setenv(name, "0")
    with pytest.raises(ValidationError):
        Settings(database_url=URL)


def test_the_executor_max_timeout_stays_within_what_the_ssh_client_runs(monkeypatch):
    # run_stdin_script refuses a timeout above MAX_STDIN_TIMEOUT, so a longer maximum would pass the checks and fail.
    monkeypatch.setenv("EXECUTOR_MAX_TIMEOUT_SECONDS", str(MAX_STDIN_TIMEOUT))
    assert Settings(database_url=URL).executor_max_timeout_seconds == MAX_STDIN_TIMEOUT
    monkeypatch.setenv("EXECUTOR_MAX_TIMEOUT_SECONDS", str(MAX_STDIN_TIMEOUT + 1))
    with pytest.raises(ValidationError):
        Settings(database_url=URL)


def test_the_cap_must_be_positive(monkeypatch):
    monkeypatch.setenv("LOG_STREAM_MAX_LINES_PER_SECOND", "0")
    with pytest.raises(ValidationError):
        Settings(database_url=URL)


def test_the_process_view_idle_setting_has_its_default(monkeypatch):
    monkeypatch.delenv("PROCESS_VIEW_IDLE_MINUTES", raising=False)
    assert Settings(database_url=URL).process_view_idle_minutes == 30


def test_the_process_view_idle_setting_must_be_positive(monkeypatch):
    monkeypatch.setenv("PROCESS_VIEW_IDLE_MINUTES", "0")
    with pytest.raises(ValidationError):
        Settings(database_url=URL)


def test_the_recording_settings_have_their_defaults(monkeypatch):
    monkeypatch.delenv("RECORDING_MAX_MB", raising=False)
    monkeypatch.delenv("RECORDING_SWEEPER", raising=False)
    settings = Settings(database_url=URL)
    assert settings.recording_max_mb == 256
    assert settings.recording_max_bytes() == 256 * 1024 * 1024
    assert settings.recording_sweeper is True


def test_executor_url_defaults_to_the_door_alias(monkeypatch):
    monkeypatch.delenv("EXECUTOR_URL", raising=False)
    assert Settings(database_url=URL).executor_url == "http://executor-door:8100"


def test_approval_sweeper_is_on_by_default(monkeypatch):
    monkeypatch.delenv("APPROVAL_SWEEPER", raising=False)
    assert Settings(database_url=URL).approval_sweeper is True


@pytest.mark.parametrize("on", [True, False])
async def test_the_backend_starts_the_approval_sweeper_only_when_switched_on(database_at_head, monkeypatch, on):
    started = asyncio.Event()
    cancelled = []

    async def run(sweeper: ApprovalSweeper) -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    monkeypatch.setattr(ApprovalSweeper, "run", run)
    app = create_app(
        Settings(
            database_url=os.environ["DATABASE_URL"],
            notification_sender=False,
            recording_sweeper=False,
            vault_reseal=False,
            kb_summaries=False,
            approval_sweeper=on,
        )
    )
    async with app.router.lifespan_context(app):
        if on:
            await asyncio.wait_for(started.wait(), timeout=5)
            assert not cancelled
        else:
            await asyncio.sleep(0.05)
    assert started.is_set() is on
    assert cancelled == ([True] if on else [])


def test_the_summaries_loop_is_on_by_default(monkeypatch):
    monkeypatch.delenv("KB_SUMMARIES", raising=False)
    assert Settings(database_url=URL).kb_summaries is True


@pytest.mark.parametrize("on", [True, False])
async def test_the_backend_starts_the_summaries_loop_only_when_switched_on(database_at_head, monkeypatch, on):
    started = asyncio.Event()
    cancelled = []

    async def run(loop: SummaryLoop) -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    monkeypatch.setattr(SummaryLoop, "run", run)
    app = create_app(
        Settings(
            database_url=os.environ["DATABASE_URL"],
            notification_sender=False,
            recording_sweeper=False,
            vault_reseal=False,
            approval_sweeper=False,
            kb_summaries=on,
        )
    )
    async with app.router.lifespan_context(app):
        if on:
            await asyncio.wait_for(started.wait(), timeout=5)
            assert not cancelled
        else:
            await asyncio.sleep(0.05)
    assert started.is_set() is on
    assert cancelled == ([True] if on else [])


def test_the_facts_loop_is_on_by_default(monkeypatch):
    monkeypatch.delenv("KB_FACTS", raising=False)
    assert Settings(database_url=URL).kb_facts is True


@pytest.mark.parametrize("on", [True, False])
async def test_the_backend_starts_the_facts_loop_only_when_switched_on(database_at_head, monkeypatch, on):
    started = asyncio.Event()
    cancelled = []

    async def run(loop: FactsLoop) -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    monkeypatch.setattr(FactsLoop, "run", run)
    app = create_app(
        Settings(
            database_url=os.environ["DATABASE_URL"],
            notification_sender=False,
            recording_sweeper=False,
            vault_reseal=False,
            approval_sweeper=False,
            kb_facts=on,
        )
    )
    async with app.router.lifespan_context(app):
        if on:
            await asyncio.wait_for(started.wait(), timeout=5)
            assert not cancelled
        else:
            await asyncio.sleep(0.05)
    assert started.is_set() is on
    assert cancelled == ([True] if on else [])


def test_the_file_transfer_limit_has_its_default(monkeypatch):
    monkeypatch.delenv("FILE_TRANSFER_MAX_MB", raising=False)
    settings = Settings(database_url=URL)
    assert settings.file_transfer_max_mb == 1024
    assert settings.file_transfer_max_bytes() == 1024 * 1024 * 1024


def test_the_audit_export_limits_have_their_defaults(monkeypatch):
    monkeypatch.delenv("AUDIT_EXPORT_MAX_EVENTS", raising=False)
    monkeypatch.delenv("AUDIT_EXPORT_MAX_MB", raising=False)
    settings = Settings(database_url=URL)
    assert settings.audit_export_max_events == 100000
    assert settings.audit_export_max_mb == 512
    assert settings.audit_export_max_bytes() == 512 * 1024 * 1024


@pytest.mark.parametrize("name", ["AUDIT_EXPORT_MAX_EVENTS", "AUDIT_EXPORT_MAX_MB"])
def test_the_audit_export_limits_must_be_positive(monkeypatch, name):
    monkeypatch.setenv(name, "0")
    with pytest.raises(ValidationError):
        Settings(database_url=URL)


def test_the_file_transfer_limit_must_be_positive(monkeypatch):
    monkeypatch.setenv("FILE_TRANSFER_MAX_MB", "0")
    with pytest.raises(ValidationError):
        Settings(database_url=URL)


def test_the_recording_cap_must_be_positive(monkeypatch):
    monkeypatch.setenv("RECORDING_MAX_MB", "0")
    with pytest.raises(ValidationError):
        Settings(database_url=URL)


def test_the_desktop_settings_have_their_defaults(monkeypatch):
    for name in ("GUACD_HOST", "GUACD_PORT", "DESKTOP_RECORDING_MAX_MB", "DESKTOP_DRIVE_DIR"):
        monkeypatch.delenv(name, raising=False)
    settings = Settings(database_url=URL)
    assert (settings.guacd_host, settings.guacd_port) == ("guacd", 4822)
    assert settings.desktop_recording_max_mb == 1024
    assert settings.desktop_recording_max_bytes() == 1024 * 1024 * 1024
    assert settings.desktop_drive_dir == "/var/lib/megooitadmin/drive"


def test_the_desktop_settings_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("GUACD_HOST", "127.0.0.1")
    monkeypatch.setenv("GUACD_PORT", "14822")
    monkeypatch.setenv("DESKTOP_RECORDING_MAX_MB", "3")
    monkeypatch.setenv("DESKTOP_DRIVE_DIR", "/tmp/drive")
    settings = Settings(database_url=URL)
    assert (settings.guacd_host, settings.guacd_port, settings.desktop_drive_dir) == ("127.0.0.1", 14822, "/tmp/drive")
    assert settings.desktop_recording_max_bytes() == 3 * 1024 * 1024


def test_the_desktop_recording_cap_must_be_positive(monkeypatch):
    monkeypatch.setenv("DESKTOP_RECORDING_MAX_MB", "0")
    with pytest.raises(ValidationError):
        Settings(database_url=URL)
