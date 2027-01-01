"""Points the app at the test database before any app module is imported.

`megoocolab-runner services run test -- uv run pytest` starts that database and sets TEST_DATABASE_URL, the URL
the app serves with, TEST_DATABASE_OWNER_URL, the owner's URL that Alembic migrates with,
TEST_DATABASE_COLLECTOR_URL, the collector role's URL, TEST_DATABASE_LOGS_URL, the logs role's URL,
TEST_DATABASE_EXECUTOR_URL, the executor role's URL, TEST_DATABASE_GATEWAY_URL, the gateway role's URL,
TEST_DATABASE_AGENT_URL, the agent worker's role's URL, TEST_DATABASE_RELAY_URL, the model relay's role's URL, and
TEST_DATABASE_INDEXER_URL, the indexer's role's URL.
The set also starts Valkey and sets TEST_VALKEY_URL, passed on as VALKEY_URL, and Meilisearch with TEST_MEILI_URL and
TEST_MEILI_MASTER_KEY, which the meili_master fixture reads. The app gets MEILI_URL and, as MEILI_KEY, the search key
worked out of that master key, as the entrypoint does. Under -n, worker gwK first takes the variables of its own extra
set test-K (see worker_sets.py), so it reads that set's TEST_* instead.
"""

import os
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import Path

import pytest

import worker_sets

RUN_TESTS = "megoocolab-runner services run test -- uv run pytest"
# The throwaway key of every test set. Never a real installation's key.
TEST_AUTH_SECRET_KEY = "000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f"
ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"


# The marker of a set without a test database, and the only file a run with that marker collects.
ONLY = {"docker": "test_container.py", "stack": "test_stack.py"}


def _own_file(config: pytest.Config) -> str | None:
    return ONLY.get(config.getoption("markexpr"))


def _required(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        pytest.exit(f"{name} is not set. Run the suite as: {RUN_TESTS}", returncode=2)
    return value


def _test_url(name: str) -> str:
    url = _required(name)
    database = url.rsplit("/", 1)[-1].split("?", 1)[0]
    if not database.endswith("_test"):
        pytest.exit(
            f"Refusing to run against {database!r} ({name}): the test database name must end in _test.", returncode=2
        )
    return url


# The extra set this worker holds (gw1 … gw7), released when the worker ends.
_held: worker_sets.Held | None = None


def _check_workers(config: pytest.Config) -> None:
    """In the controller: a run that asks for more workers than there are test sets stops before any test."""
    workers = config.getoption("numprocesses", None)
    limit = worker_sets.max_workers()
    if isinstance(workers, int) and workers > limit:
        message = f"-n {workers} asks for more than {limit} workers: megoocolab.toml has a test set for {limit}."
        pytest.exit(message, returncode=2)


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
    os.environ["DATABASE_OWNER_URL"] = _test_url("TEST_DATABASE_OWNER_URL")
    os.environ["DATABASE_COLLECTOR_URL"] = _test_url("TEST_DATABASE_COLLECTOR_URL")
    os.environ["DATABASE_LOGS_URL"] = _test_url("TEST_DATABASE_LOGS_URL")
    os.environ["DATABASE_EXECUTOR_URL"] = _test_url("TEST_DATABASE_EXECUTOR_URL")
    os.environ["DATABASE_GATEWAY_URL"] = _test_url("TEST_DATABASE_GATEWAY_URL")
    os.environ["DATABASE_AGENT_URL"] = _test_url("TEST_DATABASE_AGENT_URL")
    os.environ["DATABASE_RELAY_URL"] = _test_url("TEST_DATABASE_RELAY_URL")
    os.environ["DATABASE_INDEXER_URL"] = _test_url("TEST_DATABASE_INDEXER_URL")
    os.environ["VALKEY_URL"] = _required("TEST_VALKEY_URL")
    # Read by the meili_master fixture.
    _required("TEST_MEILI_URL")
    _required("TEST_MEILI_MASTER_KEY")
    os.environ["DB_NULL_POOL"] = "true"
    os.environ["AUTH_SECRET_KEY"] = TEST_AUTH_SECRET_KEY
    # The tests that need the sender run it themselves.
    os.environ["NOTIFICATION_SENDER"] = "false"
    # The tests that need the recording sweeper call it themselves.
    os.environ["RECORDING_SWEEPER"] = "false"
    # The tests that need the approval sweeper call it themselves.
    os.environ["APPROVAL_SWEEPER"] = "false"
    # The tests that need the interaction summaries call their pass themselves.
    os.environ["KB_SUMMARIES"] = "false"
    # The tests that need the servers' facts call their pass themselves.
    os.environ["KB_FACTS"] = "false"
    # The tests that need the re-seal call it themselves.
    os.environ["VAULT_RESEAL"] = "false"
    # Each run makes its own platform key in a fresh directory, never the image's path.
    os.environ["SSH_KEY_FILE"] = str(Path(tempfile.mkdtemp(prefix="megooitadmin-ssh-")) / "id_ed25519")
    # Each run makes its own vault master key in a fresh directory, never the image's path.
    os.environ["VAULT_MASTER_KEY_FILE"] = str(Path(tempfile.mkdtemp(prefix="megooitadmin-vault-")) / "master.key")
    # guacd of the test set, in the fake desktop's network.
    os.environ["GUACD_HOST"] = "127.0.0.1"
    os.environ["GUACD_PORT"] = _required("TEST_GUACD_PORT")
    # Each run keeps its desktops' drive folders in a fresh directory.
    os.environ["DESKTOP_DRIVE_DIR"] = tempfile.mkdtemp(prefix="megooitadmin-drive-")
    # The app searches the test set's Meilisearch with the search key alone, as the image's entrypoint sets it up.
    from app.search.keys import SEARCH, value

    os.environ["MEILI_URL"] = os.environ["TEST_MEILI_URL"]
    os.environ["MEILI_KEY"] = value(os.environ["TEST_MEILI_MASTER_KEY"], SEARCH)


def pytest_unconfigure(config: pytest.Config) -> None:
    global _held
    if _held is not None:
        worker_sets.finish(_held)
        _held = None


@pytest.hookimpl(optionalhook=True)
def pytest_xdist_auto_num_workers(config: pytest.Config) -> int:
    return worker_sets.auto_workers(worker_sets.cpus())


@pytest.hookimpl(optionalhook=True)
def pytest_xdist_make_scheduler(config: pytest.Config, log):
    """Whole files go to one worker, so tests inside a file keep today's order, unless the command names --dist."""
    if config.getoption("dist") == "load" and not any(a.startswith("--dist") for a in config.invocation_params.args):
        from xdist.scheduler import LoadFileScheduling

        return LoadFileScheduling(config, log)
    return None


def pytest_ignore_collect(collection_path: Path, config: pytest.Config) -> bool | None:
    # The image and stack sets have no test database, so a `-m docker` or `-m stack` run collects only its own file.
    own_file = _own_file(config)
    if own_file and collection_path.is_file() and collection_path.name != own_file:
        return True
    return None


@dataclass
class FaultRow:
    """One agent's row of the staged fault's record (test_stack.py), filled as its run goes."""

    agent: str
    solved: bool = False
    proposals: int = 0
    approvals: int = 0
    executions: int = 0
    model_calls: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    seconds: int | None = None


# The rows of a stack run, on pytest's config; printed at the end of the run and written for CI's job summary.
FAULT_RECORD = pytest.StashKey[list[FaultRow]]()
RECORD_FILE = Path(__file__).resolve().parents[1] / "staged-fault-record.md"
RECORD_HEADING = "Staged fault by agent, against the model stub"
RECORD_COLUMNS = ("Agent", "Solved", "Proposals", "Approvals", "Executions", "Model calls", "Tokens in",
                  "Tokens out", "Seconds")


def fault_record(rows: list[FaultRow]) -> str:
    """The record as Markdown: its heading, then a table of one row per agent. A run that failed says "no"."""
    lines = [f"### {RECORD_HEADING}", "", "| " + " | ".join(RECORD_COLUMNS) + " |",
             "|" + "---|" * len(RECORD_COLUMNS)]
    for row in rows:
        cells = (row.agent, "yes" if row.solved else "no", row.proposals, row.approvals, row.executions,
                 row.model_calls, row.tokens_in, row.tokens_out, "-" if row.seconds is None else row.seconds)
        lines.append("| " + " | ".join(str(cell) for cell in cells) + " |")
    return "\n".join(lines) + "\n"


def pytest_terminal_summary(terminalreporter, exitstatus: int, config: pytest.Config) -> None:
    rows = config.stash.get(FAULT_RECORD, [])
    if not rows:
        return
    text = fault_record(rows)
    terminalreporter.write_sep("=", RECORD_HEADING)
    for line in text.splitlines()[2:]:
        terminalreporter.write_line(line)
    RECORD_FILE.write_text(text)


@cache
def _owner_engine():
    # Imported here: DATABASE_OWNER_URL is set in pytest_configure.
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import NullPool

    return create_async_engine(os.environ["DATABASE_OWNER_URL"], poolclass=NullPool)


def owner_session():
    """A session as megooitadmin, the owner of the tables, for what the API role may not do."""
    from sqlalchemy.ext.asyncio import AsyncSession

    return AsyncSession(_owner_engine(), expire_on_commit=False)


async def owner_call(sql: str) -> None:
    """Runs, as the owner, a statement that refuses a transaction block: CALL run_job, CALL refresh_continuous_aggregate."""
    async with _owner_engine().connect() as connection:
        connection = await connection.execution_options(isolation_level="AUTOCOMMIT")
        await connection.exec_driver_sql(sql)


def upgrade_to_head() -> None:
    """Migrates as the owner, then sets the API, collector, logs, executor, gateway, agent worker, model relay
    and indexer roles' passwords, as the entrypoint does. Sync: Alembic's env.py runs its own event loop. A downgrade
    below 0003 drops the API role, one below 0009 the collector role, one below 0012 the logs role, one below 0020 the
    executor role, one below 0024 the gateway and agent worker roles, one below 0036 the relay's role and one below
    0042 the indexer's role, so every way back to head goes through here."""
    from alembic import command
    from alembic.config import Config

    from app.core.db_roles import (
        sync_agent_role_password,
        sync_api_role_password,
        sync_collector_role_password,
        sync_executor_role_password,
        sync_gateway_role_password,
        sync_indexer_role_password,
        sync_logs_role_password,
        sync_relay_role_password,
    )

    command.upgrade(Config(str(ALEMBIC_INI)), "head")
    sync_api_role_password()
    sync_collector_role_password()
    sync_logs_role_password()
    sync_executor_role_password()
    sync_gateway_role_password()
    sync_agent_role_password()
    sync_relay_role_password()
    sync_indexer_role_password()


@pytest.fixture(scope="session")
def database_at_head():
    upgrade_to_head()


METRICS_JOBS_WHERE = (
    "hypertable_name = 'metrics' OR hypertable_name IN (SELECT materialization_hypertable_name"
    " FROM timescaledb_information.continuous_aggregates WHERE view_name IN ('metrics_1m', 'metrics_1h'))"
)


@pytest.fixture
async def metrics_jobs_paused(database_at_head):
    """Stops the metrics jobs from running on their own, so a test runs them when it wants. Restored afterwards."""
    from sqlalchemy import text

    async with owner_session() as session:
        await session.execute(
            text(f"SELECT alter_job(job_id, scheduled => false) FROM timescaledb_information.jobs WHERE {METRICS_JOBS_WHERE}")
        )
        await session.commit()
    yield
    async with owner_session() as session:
        await session.execute(
            text(f"SELECT alter_job(job_id, scheduled => true) FROM timescaledb_information.jobs WHERE {METRICS_JOBS_WHERE}")
        )
        await session.commit()


@pytest.fixture
async def empty_audit_log(database_at_head):
    from sqlalchemy import text

    # The triggers refuse DELETE, so the owner switches them off for this transaction only.
    async with owner_session() as session:
        await session.execute(text("SET LOCAL session_replication_role = replica"))
        await session.execute(text("DELETE FROM audit_log"))
        await session.execute(
            text("UPDATE audit_chain_head SET seq = 0, hash = :zero, time = NULL"), {"zero": bytes(32)}
        )
        await session.commit()


@pytest.fixture
async def clean_auth(empty_audit_log):
    from sqlalchemy import text

    # The owner deletes every account (their sessions, recovery codes, grants and invites cascade), every server
    # (its tags cascade) before the server groups that hold them, and the setup code. Secrets go first: a group that
    # still holds one cannot be deleted (their values, grants and usage cascade). The agent tables go before users:
    # a person's conversations, the tool calls and messages in them, and the approvals, executions and allowlist
    # entries, do not cascade. The secret uses go before the executions they name. Knowledge base entries go first
    # (their versions and links cascade): they hold their group, their authors and their agent sessions.
    async with owner_session() as session:
        await session.execute(text("DELETE FROM auth_setup"))
        for table in (
            "kb_entries",
            "secret_usage",
            "executions",
            "approvals",
            "command_allowlist",
            "agent_messages",
            "tool_calls",
            "agent_sessions",
            "agent_profiles",
        ):
            await session.execute(text(f"DELETE FROM {table}"))
        await session.execute(text("DELETE FROM users"))
        await session.execute(text("DELETE FROM secrets"))
        await session.execute(text("DELETE FROM servers"))
        await session.execute(text("DELETE FROM server_groups"))
        await session.commit()


@pytest.fixture
async def clean_vault(clean_auth):
    from sqlalchemy import text

    # The owner deletes the secrets (their values cascade), then the master keys those values were sealed to.
    async with owner_session() as session:
        await session.execute(text("DELETE FROM secrets"))
        await session.execute(text("DELETE FROM vault_keys"))
        await session.commit()


@pytest.fixture
async def clean_alerts(clean_auth):
    from sqlalchemy import text

    # The owner deletes the proposals' dispatch marks, the deliveries, channels, events, alerts and rules (the starter
    # rules too), and puts the email settings and the App address back to their defaults.
    async with owner_session() as session:
        for table in (
            "proposal_dispatches",
            "notification_deliveries",
            "notification_channels",
            "alert_events",
            "alerts",
            "alert_rules",
        ):
            await session.execute(text(f"DELETE FROM {table}"))
        await session.execute(
            text(
                "UPDATE notification_email SET enabled = false, host = NULL, port = 587, security = 'starttls',"
                " username = NULL, password = NULL, from_name = 'MegooITAdmin', from_address = NULL,"
                " extra_addresses = '{}', min_severity = 'warning', proposal_notices = 'off'"
            )
        )
        await session.execute(text("UPDATE notification_settings SET app_url = NULL"))
        await session.commit()


@pytest.fixture
async def clean_decision_model(clean_auth):
    from sqlalchemy import text

    # The owner puts the decision model's settings back to their defaults: off, not set up, no key.
    async with owner_session() as session:
        await session.execute(
            text(
                "UPDATE decision_model SET enabled = false, model = NULL, api_base = NULL, api_key = NULL,"
                " key_changed_at = NULL, updated_at = now()"
            )
        )
        await session.commit()


@pytest.fixture
async def clean_embedding_model(clean_auth):
    from sqlalchemy import text

    # The owner puts the embedding model's settings back to their defaults, with the gateway's state of it.
    async with owner_session() as session:
        await session.execute(
            text(
                "UPDATE embedding_model SET enabled = false, model = NULL, api_base = NULL, api_key = NULL,"
                " key_changed_at = NULL, updated_at = now(), generation = 1, last_failure = NULL,"
                " last_failure_at = NULL, retry_at = NULL"
            )
        )
        await session.commit()


@pytest.fixture
async def meili_master():
    """A client of the test set's Meilisearch with the master key. Every index is deleted before the test."""
    from app.search.client import Meili

    master = Meili(os.environ["TEST_MEILI_URL"], os.environ["TEST_MEILI_MASTER_KEY"])
    try:
        for index in (await master._ask("GET", "/indexes", params={"limit": 1000}))["results"]:
            await master.wait(await master.delete_index(index["uid"]))
        yield master
    finally:
        await master.close()


@pytest.fixture
async def collector_sessions(database_at_head, monkeypatch: pytest.MonkeyPatch):
    """Sessions as megooitadmin_collector, the collector's role. open_connection flags a changed host key through
    them too, as it does in the collector's process."""
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    engine = create_async_engine(os.environ["DATABASE_COLLECTOR_URL"], poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr("app.inventory.connection.SessionLocal", sessions)
    yield sessions
    await engine.dispose()


@pytest.fixture
async def logs_sessions(database_at_head, monkeypatch: pytest.MonkeyPatch):
    """Sessions as megooitadmin_logs, the logs worker's role. open_connection flags a changed host key through them
    too, as it does in the worker's process."""
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    engine = create_async_engine(os.environ["DATABASE_LOGS_URL"], poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr("app.inventory.connection.SessionLocal", sessions)
    yield sessions
    await engine.dispose()


@pytest.fixture
async def executor_sessions(database_at_head):
    """Sessions as megooitadmin_executor, the executor's role: the only one that selects the encrypted columns."""
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    engine = create_async_engine(os.environ["DATABASE_EXECUTOR_URL"], poolclass=NullPool)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture
async def gateway_sessions(database_at_head):
    """Sessions as megooitadmin_gateway, the gateway's role."""
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    engine = create_async_engine(os.environ["DATABASE_GATEWAY_URL"], poolclass=NullPool)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture
async def relay_sessions(database_at_head):
    """Sessions as megooitadmin_relay, the model relay's role."""
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    engine = create_async_engine(os.environ["DATABASE_RELAY_URL"], poolclass=NullPool)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture
async def indexer_sessions(database_at_head):
    """Sessions as megooitadmin_indexer, the indexer's role."""
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    engine = create_async_engine(os.environ["DATABASE_INDEXER_URL"], poolclass=NullPool)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture
async def worker_sessions(database_at_head):
    """Sessions as megooitadmin_agent, the agent worker's role."""
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    engine = create_async_engine(os.environ["DATABASE_AGENT_URL"], poolclass=NullPool)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture
async def executor(clean_vault, executor_sessions, fake_server, commands_ssh_key, monkeypatch: pytest.MonkeyPatch):
    """The executor as its process runs it: its role's sessions (open_connection flags a changed host key through them
    too), this run's master key made and registered, this run's commands key stored and held, and the settings."""
    from app.core.config import get_settings
    from app.executor.service import Executor
    from app.vault import keys

    monkeypatch.setattr("app.inventory.connection.SessionLocal", executor_sessions)
    async with executor_sessions() as session:
        await keys.init_key(session)
        await session.commit()
    await keep_commands_key(executor_sessions, commands_ssh_key)
    return Executor(executor_sessions, keys.load_key_file(), get_settings())


async def keep_commands_key(executor_sessions, commands_ssh_key) -> None:
    """Stores this run's commands key, as the executor does at its start, unless it is stored already (a test may have
    emptied platform_ssh_keys or stored another), and holds it, as the executor holds the key it opened."""
    from sqlalchemy import delete, select

    from app.ssh import keys as ssh_keys
    from app.vault import platform_key
    from app.vault.models import PlatformSshKey

    async with executor_sessions() as session:
        line = await session.scalar(select(PlatformSshKey.public_key).where(PlatformSshKey.purpose == "commands"))
        if line != commands_ssh_key.public_line:
            await session.execute(delete(PlatformSshKey).where(PlatformSshKey.purpose == "commands"))
            await platform_key.store(
                session, commands_ssh_key.openssh, commands_ssh_key.public_line, "created", purpose="commands"
            )
            await session.commit()
    ssh_keys.hold_commands(commands_ssh_key.key)


@pytest.fixture
async def executor_door(executor, executor_sessions):
    """A client of the executor's door, opened with the test token (executor_helpers.DOOR_TOKEN)."""
    from executor_helpers import door_app, door_client

    async with door_client(door_app(executor_sessions)) as client:
        yield client


@pytest.fixture
async def vault_door(clean_vault, executor_sessions, platform_ssh_key, commands_ssh_key):
    """This run's master key made and registered, this run's platform key and commands key stored, a fresh audit
    export signing key stored (without its event), and every caller's door() pointed at the vault door app in-process,
    with the backend's token. Put back to the settings' door afterwards."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from sqlalchemy import delete, text
    from vault_door_helpers import caller_door, vault_app

    from app.vault import export_key, keys, platform_key
    from app.vault.models import PlatformSshKey
    from app.vault.crypto import ALGORITHM
    from app.vault.door import use_door

    # As keys.init_key does, but as the owner and without its vault.key.registered event: the registration is the
    # fixture's, not the test's. A key already registered (the executor fixture's, the same file) is kept.
    path = keys.key_path()
    key = keys.load_key_file(path) if path.exists() else keys.create_key_file(path)
    async with owner_session() as session:
        await session.execute(
            text(
                "INSERT INTO vault_keys (id, algorithm, public_key) VALUES (gen_random_uuid(), :alg, :key)"
                " ON CONFLICT DO NOTHING"
            ),
            {"alg": ALGORITHM, "key": key.public_half()},
        )
        await session.commit()
    # A test that emptied platform_ssh_keys (the 0023 migration's, the takeover's) or stored another key (the vault
    # door's) leaves the session's key out of the vault: put it back, sealed to the same master key.
    async with executor_sessions() as session:
        row = await platform_key.read_sealed(session)
        if row is None or row.public_key != platform_ssh_key.public_line:
            await session.execute(delete(PlatformSshKey).where(PlatformSshKey.purpose == "platform"))
            await platform_key.store(session, platform_ssh_key.openssh, platform_ssh_key.public_line, "created")
            await session.commit()
    await keep_commands_key(executor_sessions, commands_ssh_key)
    # One export signing key, sealed to the same master key. Stored as export_key.store does it, which records no
    # event (ensure would record audit.export_key_created), so tests that count events are unchanged.
    async with owner_session() as session:
        await session.execute(text("DELETE FROM audit_export_keys"))
        await session.commit()
    async with executor_sessions() as session:
        await export_key.store(session, Ed25519PrivateKey.generate())
        await session.commit()
    use_door(caller_door(vault_app(executor_sessions)))
    yield
    use_door(None)


@dataclass(frozen=True)
class TestPlatformKey:
    __test__ = False  # not a test class, despite its name

    key: object  # asyncssh.SSHKey
    openssh: bytes
    public_line: str


@pytest.fixture(scope="session")
def platform_ssh_key(database_at_head) -> TestPlatformKey:
    """This run's platform SSH key, made through the executor's code and held in memory, as a caller holds it once the
    vault door handed it over. The owner first empties the secrets, the master keys and the platform key."""
    import asyncio

    import asyncssh
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    from app.ssh import keys as ssh_keys
    from app.vault import keys, platform_key

    async def make() -> tuple[bytes, str]:
        owner = create_async_engine(os.environ["DATABASE_OWNER_URL"], poolclass=NullPool)
        executor = create_async_engine(os.environ["DATABASE_EXECUTOR_URL"], poolclass=NullPool)
        try:
            async with AsyncSession(owner) as session:
                for table in ("secrets", "vault_keys", "platform_ssh_keys"):
                    await session.execute(text(f"DELETE FROM {table}"))
                await session.commit()
            sessions = async_sessionmaker(executor, expire_on_commit=False)
            async with sessions() as session:
                await keys.init_key(session)
                await session.commit()
            master_key = keys.load_key_file()
            with tempfile.TemporaryDirectory() as folder:
                await platform_key.ensure(sessions, master_key, Path(folder) / "no-key-file")
            async with sessions() as session:
                return await platform_key.open_key(session, master_key)
        finally:
            await owner.dispose()
            await executor.dispose()

    openssh, public_line = asyncio.run(make())
    key = asyncssh.import_private_key(openssh)
    ssh_keys.hold(key)
    return TestPlatformKey(key=key, openssh=openssh, public_line=public_line)


@pytest.fixture(scope="session")
def commands_ssh_key() -> TestPlatformKey:
    """This run's commands key: a throwaway Ed25519 key, as the executor makes at its start. The executor and
    vault_door fixtures store it with the purpose commands and hold it."""
    import asyncssh

    key = asyncssh.generate_private_key("ssh-ed25519", comment="megooitadmin-commands")
    public_line = key.export_public_key("openssh").decode().strip()
    return TestPlatformKey(key=key, openssh=key.export_private_key("openssh"), public_line=public_line)


@pytest.fixture
def no_held_key(platform_ssh_key):
    """No key held in memory, so the next sign-in asks door(). The session's key is held again afterwards, and door()
    built from the settings again."""
    from app.ssh import keys
    from app.vault.door import use_door

    keys.forget()
    yield
    use_door(None)
    keys.hold(platform_ssh_key.key)


@pytest.fixture(scope="session")
def fake_server(platform_ssh_key, commands_ssh_key):
    """The fake sshd of the test set, prepared by megoo-setup.sh, with this run's platform key, and megoo-run with
    its commands key."""
    from fake_server import start

    return start(platform_ssh_key.public_line, commands_ssh_key.public_line)


@pytest.fixture(scope="session")
def fake_desktop():
    """The fake desktop of the test set: RDP with NLA and VNC, with guacd in its network."""
    from fake_desktop import start

    return start()


class FakeClock:
    """The time auth code reads through app.auth.clock.now(). It moves only when a test advances it."""

    def __init__(self) -> None:
        self.now = datetime(2026, 11, 23, 12, 0, 5, tzinfo=UTC)

    def advance(self, **delta: float) -> None:
        self.now += timedelta(**delta)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    fake = FakeClock()
    monkeypatch.setattr("app.auth.clock.now", lambda: fake.now)
    return fake


@pytest.fixture
async def api(clean_auth, clock, vault_door):
    """An HTTP client for the real app, from a fixed client address, with no account, the fake clock and the vault door
    in-process."""
    from httpx import ASGITransport, AsyncClient

    from app.main import create_app
    from app.search.router import close_search_client

    app = create_app()
    transport = ASGITransport(app=app, client=("127.0.0.1", 50000))
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
    # The transport runs no lifespan, which closes the client otherwise.
    await close_search_client(app)
