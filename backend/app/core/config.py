import re
from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Settings from environment variables only. No .env file is read, so a stray file can never change a test
    or a container."""

    model_config = SettingsConfigDict(env_file=None, extra="ignore")

    # Required: a container without a database must stop, not fall back to one.
    database_url: str
    # The owner's URL, for Alembic and the entrypoint's password step only. The server never gets it.
    database_owner_url: str | None = None
    # Valkey, for live metric fan-out. Optional: nothing at start-up needs it, and the image check runs without one.
    valkey_url: str | None = None
    app_version: str = "dev"
    # The tests set it, so connections are not shared between event loops.
    db_null_pool: bool = False
    # The collector role's URL, for the entrypoint's password step only (DATABASE_COLLECTOR_URL). The API never gets it.
    database_collector_url: str | None = None
    # The logs role's URL, for the entrypoint's password step only (DATABASE_LOGS_URL). The API never gets it.
    database_logs_url: str | None = None
    # The executor role's URL (DATABASE_EXECUTOR_URL), for the entrypoint's password step and python -m app.vault.cli.
    # The API never gets it.
    database_executor_url: str | None = None
    # The private half of the vault's master key, on the executor only. Never in the database.
    vault_master_key_file: str = "/var/lib/megooitadmin/vault/master.key"
    # The executor and the gateway. The door's shared token: unset or empty keeps the door shut (app/executor/auth.py
    # checks its length, so the backend never fails on it).
    executor_token: str | None = Field(default=None, repr=False)
    # The executor's port on the exec network.
    executor_port: int = Field(default=8100, ge=1, le=65535)
    # The gateway's. Where it reaches the executor's door: the executor's alias on the exec network.
    executor_url: str = "http://executor-door:8100"
    # The executor only. The vault door's token for each caller (app/executor/vault_auth.py checks them at start).
    vault_token_backend: str | None = Field(default=None, repr=False)
    vault_token_collector: str | None = Field(default=None, repr=False)
    vault_token_logs: str | None = Field(default=None, repr=False)
    vault_token_gateway: str | None = Field(default=None, repr=False)
    vault_token_agent: str | None = Field(default=None, repr=False)
    # The vault door's port and name on the vault network.
    vault_door_port: int = Field(default=8101, ge=1, le=65535)
    vault_door_host: str = "vault-door"
    # A caller only (the backend, the collector, the logs worker, the gateway, the worker): its own vault door token,
    # and where the door is.
    vault_token: str | None = Field(default=None, repr=False)
    vault_door_url: str = "http://vault-door:8101"
    # The backend's one-time re-seal of the old AUTH_SECRET_KEY blobs. The tests turn it off and call it themselves.
    vault_reseal: bool = True
    # An execution's timeout when the caller names none, and the longest one a caller may ask for: at most a day,
    # the longest run_stdin_script (app/ssh/client.py MAX_STDIN_TIMEOUT) takes.
    executor_timeout_seconds: int = Field(default=60, ge=1)
    executor_max_timeout_seconds: int = Field(default=3600, ge=1, le=86400)
    # The most output an execution returns, in KiB; the rest is cut.
    executor_max_output_kb: int = Field(default=1024, ge=1)
    # The gateway and the worker. The key that signs agent session tokens (app/gateway/tokens.py checks its length at
    # their start).
    gateway_session_key: str | None = Field(default=None, repr=False)
    # The worker: where the gateway answers, how many turns it runs at once, how long one model call may take, how
    # long an open session may sit idle before it is ended, and the file it touches to say it is alive.
    gateway_url: str = "http://gateway-core:8200"
    agent_max_turns: int = Field(default=8, ge=1, le=64)
    agent_model_timeout_seconds: int = Field(default=120, ge=1, le=3600)
    agent_session_idle_hours: int = Field(default=24, ge=1)
    agent_heartbeat_file: str = "/tmp/megooitadmin-agent.heartbeat"
    # The gateway's port on the core and sandbox networks.
    gateway_port: int = Field(default=8200, ge=1, le=65535)
    # The gateway role's URL, for the entrypoint's password step only (DATABASE_GATEWAY_URL). The API never gets it.
    database_gateway_url: str | None = None
    # The worker's role's URL, for the entrypoint's password step only (DATABASE_AGENT_URL). The API never gets it.
    database_agent_url: str | None = None
    # The worker. Where the launcher answers on its network: unset keeps sandboxes off.
    launcher_url: str | None = None
    # The backend. Whether this instance runs sandboxes: docker-compose.sandboxes.yml sets SANDBOXES_ON.
    sandboxes_on: bool = False
    # The worker. Its token for the launcher.
    launcher_token: str | None = Field(default=None, repr=False)
    # The worker and the relay. The key that signs relay tokens (app/relay/tokens.py checks its length at their start).
    relay_session_key: str | None = Field(default=None, repr=False)
    # The relay: its port on the sandbox network, the largest request body it takes, in MiB, and how long it waits
    # for a provider's answer.
    relay_port: int = Field(default=8400, ge=1, le=65535)
    relay_max_body_mb: int = Field(default=32, ge=1, le=1024)
    relay_upstream_timeout_seconds: int = Field(default=600, ge=1, le=3600)
    # The relay role's URL, for the entrypoint's password step only (DATABASE_RELAY_URL). The API never gets it.
    database_relay_url: str | None = None
    # The executor only. The vault door's token for the relay; optional, so a stack without sandboxes needs none.
    vault_token_relay: str | None = Field(default=None, repr=False)
    # The indexer's role's URL, for the entrypoint's password step only (DATABASE_INDEXER_URL). The API never gets it.
    database_indexer_url: str | None = Field(default=None, repr=False)
    # The executor only. The vault door's token for the indexer.
    vault_token_indexer: str | None = Field(default=None, repr=False)
    # The backend and the indexer: where Meilisearch answers, and the service's own key, worked out of the master key
    # at its start (app/search/keys.py). The backend's may only search.
    meili_url: str | None = None
    meili_key: str | None = Field(default=None, repr=False)
    # Touched by the indexer while its loop turns; its healthcheck reads its age.
    indexer_heartbeat_file: str = "/tmp/megooitadmin-indexer.heartbeat"
    # Touched by the collector after each read of servers; its healthcheck reads its age.
    collector_heartbeat_file: str = "/tmp/megooitadmin-collector.heartbeat"
    # Touched by the logs worker's hub every second; its healthcheck reads its age.
    logs_heartbeat_file: str = "/tmp/megooitadmin-logs.heartbeat"
    # The most lines a log source sends each second (the logs worker); the rest are counted as skipped.
    log_stream_max_lines_per_second: int = Field(default=2000, ge=1)
    # A log stream whose viewer did nothing in the log view for this long ends (the backend's socket).
    log_stream_idle_minutes: int = Field(default=30, ge=1)
    # A process view whose viewer did nothing for this long stops (the backend's socket).
    process_view_idle_minutes: int = Field(default=30, ge=1)
    # The most terminal data a session records, in MiB; the session ends when it passes it.
    recording_max_mb: int = Field(default=256, ge=1)
    # The largest upload or download of the Files panel, in MiB.
    file_transfer_max_mb: int = Field(default=1024, ge=1)
    # The most events one audit export holds; a search that finds more is refused export_too_large.
    audit_export_max_events: int = Field(default=100000, ge=1)
    # The largest events file an export writes, and the largest package Verify takes, in MiB.
    audit_export_max_mb: int = Field(default=512, ge=1)
    # The guacd daemon that opens RDP and VNC desktops. It takes passwords without authentication, so it is on the
    # internal desktop network with the backend only.
    guacd_host: str = "guacd"
    guacd_port: int = 4822
    # The most desktop data a session records, in MiB; the session ends when it passes it.
    desktop_recording_max_mb: int = Field(default=1024, ge=1)
    # The shared drive's volume, which guacd mounts too: one folder per desktop session.
    desktop_drive_dir: str = "/var/lib/megooitadmin/drive"
    # Optional: the key the values were encrypted with before the vault held them. Only the backend's re-seal reads
    # it (app/vault/legacy.py), once, to seal those old blobs again. Empty counts as unset. The collector never gets it.
    auth_secret_key: str | None = Field(default=None, repr=False)
    session_idle_minutes: int = 60
    session_absolute_minutes: int = 720
    # /api/docs and /api/openapi.json are served only when this is on.
    api_docs: bool = False
    # The platform's SSH private key: one Ed25519 key, made by the entrypoint at the first start (Phase 3 moves it
    # into the vault).
    ssh_key_file: str = "/var/lib/megooitadmin/ssh/id_ed25519"
    # The backend's sender task, which delivers alert messages by email, to webhooks and to Telegram. The tests turn
    # it off.
    notification_sender: bool = True
    # The backend's task that deletes recordings past their group's retention. The tests turn it off.
    recording_sweeper: bool = True
    # The backend's task that expires approvals no one decided in time. The tests turn it off.
    approval_sweeper: bool = True
    # The backend's task that writes an interaction summary of each agent session that ended. The tests turn it off.
    kb_summaries: bool = True
    # The backend's task that keeps the facts of each monitored server's profile fresh. The tests turn it off.
    kb_facts: bool = True
    # Lets a webhook use http://. On in the dev, e2e and stack stacks only, whose sinks have no TLS.
    webhook_allow_http: bool = False

    @field_validator("auth_secret_key")
    @classmethod
    def _hex_key(cls, value: str | None) -> str | None:
        if not value:
            return None
        if not re.fullmatch(r"[0-9a-fA-F]{64}", value):
            raise ValueError("AUTH_SECRET_KEY must be 64 hexadecimal characters (32 bytes), or be left unset")
        return value.lower()

    def auth_key(self) -> bytes:
        if self.auth_secret_key is None:
            raise RuntimeError(
                "AUTH_SECRET_KEY is not set. Only the re-seal of values encrypted before the vault needs it"
            )
        return bytes.fromhex(self.auth_secret_key)

    def recording_max_bytes(self) -> int:
        return self.recording_max_mb * 1024 * 1024

    def desktop_recording_max_bytes(self) -> int:
        return self.desktop_recording_max_mb * 1024 * 1024

    def file_transfer_max_bytes(self) -> int:
        return self.file_transfer_max_mb * 1024 * 1024

    def audit_export_max_bytes(self) -> int:
        return self.audit_export_max_mb * 1024 * 1024

    def relay_max_body_bytes(self) -> int:
        return self.relay_max_body_mb * 1024 * 1024

    def executor_max_output_bytes(self) -> int:
        return self.executor_max_output_kb * 1024

    def alembic_url(self) -> str:
        """The owner's URL for Alembic's config, where % starts an interpolation. Never DATABASE_URL: the API role
        cannot migrate."""
        if not self.database_owner_url:
            raise RuntimeError("DATABASE_OWNER_URL is not set. Alembic connects as the owner of the tables.")
        return self.database_owner_url.replace("%", "%%")


@lru_cache
def get_settings() -> Settings:
    return Settings()


class LauncherSettings(BaseSettings):
    """The launcher's settings only: it has no database, no vault token and no Valkey."""

    model_config = SettingsConfigDict(env_file=None, extra="ignore")

    # The launcher. The token the worker must send it.
    launcher_token: str | None = Field(default=None, repr=False)
    # The launcher's port.
    launcher_port: int = Field(default=8300, ge=1, le=65535)
    # The Compose name of the sandboxes' network.
    launcher_network: str = "sandbox"
    # Where the Docker socket is; the launcher is the only service that mounts it.
    launcher_docker_url: str = "unix:///var/run/docker.sock"
    # The agent images are <prefix><name>:<tag>. The prefix is empty or ends with "/"; the tag is a Docker tag.
    launcher_image_prefix: str = "ghcr.io/mmhy2003/"
    launcher_image_tag: str = "latest"
    # Each sandbox's limits: memory in MiB, CPUs, processes, its working directory's and its agent's home's size in MiB.
    launcher_memory_mb: int = Field(default=1024, ge=64)
    launcher_cpus: float = Field(default=1.0, gt=0, le=64)
    launcher_pids: int = Field(default=256, ge=16)
    launcher_workspace_mb: int = Field(default=256, ge=1)
    launcher_home_mb: int = Field(default=256, ge=1)
    # The most sandboxes that run at once.
    launcher_max_sandboxes: int = Field(default=8, ge=1, le=256)
    # Puts the probe agent on the agent list. On in the checks only.
    launcher_probe_agent: bool = False
    # Puts the test agent on the agent list: a small ACP agent whose model is the checks' model stub. On in the checks
    # only.
    launcher_test_agent: bool = False

    @field_validator("launcher_image_prefix")
    @classmethod
    def _image_prefix(cls, value: str) -> str:
        if value and (not value.endswith("/") or ".." in value or re.search(r"\s", value)):
            raise ValueError('LAUNCHER_IMAGE_PREFIX must be empty or end with "/", without spaces or ".."')
        return value

    @field_validator("launcher_image_tag")
    @classmethod
    def _image_tag(cls, value: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", value):
            raise ValueError("LAUNCHER_IMAGE_TAG must be a Docker tag: letters, digits, _, . and -, at most 128")
        return value


@lru_cache
def get_launcher_settings() -> LauncherSettings:
    return LauncherSettings()
