import asyncio
import configparser
import re
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from conftest import owner_session, upgrade_to_head
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

BACKEND = Path(__file__).resolve().parents[1]
ALEMBIC_INI = BACKEND / "alembic.ini"
VERSIONS = BACKEND / "migrations" / "versions"
EXTENSIONS = {"timescaledb", "vector"}


def _config() -> Config:
    return Config(str(ALEMBIC_INI))


def _fetch(sql: str) -> list:
    # Alembic's env.py runs its own event loop, so these tests are sync and query through a short-lived one.
    async def run():
        async with owner_session() as session:
            return (await session.execute(text(sql))).all()

    return asyncio.run(run())


def _execute(sql: str) -> None:
    async def run():
        async with owner_session() as session:
            await session.execute(text(sql))
            await session.commit()

    asyncio.run(run())


def _head() -> str:
    return ScriptDirectory.from_config(_config()).get_current_head()


def _extensions() -> set[str]:
    return {row[0] for row in _fetch("SELECT extname FROM pg_extension")}


def _api_role() -> list:
    return _fetch("SELECT rolname, rolsuper FROM pg_roles WHERE rolname = 'megooitadmin_api'")


@pytest.fixture(scope="session", autouse=True)
def migrated():
    upgrade_to_head()


def test_upgrade_head_records_the_head_and_enables_the_extensions():
    assert [row[0] for row in _fetch("SELECT version_num FROM alembic_version")] == [_head()]
    assert EXTENSIONS <= _extensions()


def test_the_first_revision_goes_down_and_up_again():
    # Walk down to 0001, check its downgrade, and come back to head.
    command.downgrade(_config(), "0001")
    command.downgrade(_config(), "-1")
    assert not EXTENSIONS & _extensions()
    upgrade_to_head()
    assert EXTENSIONS <= _extensions()
    assert [row[0] for row in _fetch("SELECT version_num FROM alembic_version")] == [_head()]


def test_revision_files_are_named_by_number_and_slug():
    parser = configparser.RawConfigParser()
    parser.read(ALEMBIC_INI)
    assert parser.get("alembic", "file_template") == "%%(rev)s_%%(slug)s"


def test_revisions_are_numbered_consecutively_from_0001():
    script = ScriptDirectory.from_config(_config())
    files = sorted(VERSIONS.glob("*.py"))
    assert files, "migrations/versions holds no revision"
    for position, path in enumerate(files, start=1):
        number = f"{position:04d}"
        assert re.fullmatch(rf"{number}_[a-z0-9_]+\.py", path.name), f"{path.name} should be {number}_<slug>.py"
        revision = script.get_revision(number)
        assert revision is not None, f"{path.name}: revision should be {number!r}"
        assert Path(revision.path).name == path.name
        expected_down = None if position == 1 else f"{position - 1:04d}"
        assert revision.down_revision == expected_down, f"{path.name}: down_revision should be {expected_down!r}"
    assert script.get_heads() == [f"{len(files):04d}"]


def test_audit_log_is_a_hypertable_on_time():
    rows = _fetch(
        "SELECT hypertable_name FROM timescaledb_information.hypertables WHERE hypertable_name = 'audit_log'"
    )
    assert [row[0] for row in rows] == ["audit_log"]
    dimensions = _fetch(
        "SELECT column_name FROM timescaledb_information.dimensions WHERE hypertable_name = 'audit_log'"
    )
    assert [row[0] for row in dimensions] == ["time"]


def test_0002_goes_down_and_up_again_with_an_empty_chain():
    command.downgrade(_config(), "0001")
    assert _fetch("SELECT to_regclass('audit_log'), to_regclass('audit_chain_head')") == [(None, None)]
    assert _fetch("SELECT proname FROM pg_proc WHERE proname = 'audit_refuse_change'") == []
    upgrade_to_head()
    assert _fetch("SELECT id, seq, hash, time FROM audit_chain_head") == [(1, 0, bytes(32), None)]


def test_0003_goes_down_and_up_again_with_the_api_role_and_its_grants():
    command.downgrade(_config(), "0002")
    assert _api_role() == []
    upgrade_to_head()
    assert _api_role() == [("megooitadmin_api", False)]
    assert _fetch(
        "SELECT has_table_privilege('megooitadmin_api', 'audit_log', 'INSERT'),"
        " has_table_privilege('megooitadmin_api', 'audit_log', 'UPDATE'),"
        " has_table_privilege('megooitadmin_api', 'audit_chain_head', 'UPDATE')"
    ) == [(True, False, True)]


AUTH_TABLES = ("users", "auth_sessions", "recovery_codes", "auth_setup")


def _auth_tables() -> list:
    return _fetch(f"SELECT {', '.join(f'to_regclass({t!r})' for t in AUTH_TABLES)}")


def test_0004_goes_down_and_up_again_with_the_auth_tables():
    command.downgrade(_config(), "0003")
    assert _auth_tables() == [(None, None, None, None)]
    upgrade_to_head()
    assert _auth_tables() == [AUTH_TABLES]
    # Accounts are never deleted by the API; sessions and codes are.
    assert _fetch(
        "SELECT has_table_privilege('megooitadmin_api', 'users', 'DELETE'),"
        " has_table_privilege('megooitadmin_api', 'auth_sessions', 'DELETE')"
    ) == [(False, True)]


def _insert_user(email: str, extra: str = "", values: str = "") -> None:
    _execute(
        f"INSERT INTO users (id, email, name, password_hash, password_changed_at{extra})"
        f" VALUES (gen_random_uuid(), '{email}', 'Migration Probe', 'hash', now(){values})"
    )


def test_0005_goes_down_and_up_again_and_keeps_the_owner():
    command.downgrade(_config(), "0004")
    _insert_user("owner-0004@example.com", ", is_owner", ", true")
    _insert_user("other-0004@example.com", ", is_owner", ", false")
    try:
        upgrade_to_head()
        assert _fetch(
            "SELECT email, platform_role FROM users WHERE email LIKE '%-0004@example.com' ORDER BY email"
        ) == [("other-0004@example.com", None), ("owner-0004@example.com", "owner")]
        assert [row[0] for row in _fetch("SELECT key FROM roles ORDER BY position")] == [
            "owner",
            "admin",
            "operator",
            "auditor",
        ]
        command.downgrade(_config(), "0004")
        assert _fetch(
            "SELECT email, is_owner FROM users WHERE email LIKE '%-0004@example.com' ORDER BY email"
        ) == [("other-0004@example.com", False), ("owner-0004@example.com", True)]
    finally:
        upgrade_to_head()
        _execute("DELETE FROM users WHERE email LIKE '%-0004@example.com'")


def test_0005_downgrade_gives_an_invited_account_an_unusable_hash():
    _execute(
        "INSERT INTO users (id, email, name, password_changed_at)"
        " VALUES (gen_random_uuid(), 'invited-0005@example.com', 'Invited Probe', now())"
    )
    try:
        command.downgrade(_config(), "0004")
        assert _fetch("SELECT password_hash FROM users WHERE email = 'invited-0005@example.com'") == [("!",)]
    finally:
        upgrade_to_head()
        _execute("DELETE FROM users WHERE email = 'invited-0005@example.com'")


def test_an_operator_cannot_hold_manage_playbooks():
    _insert_user("operator-0005@example.com")
    _execute("INSERT INTO server_groups (id, name) VALUES (gen_random_uuid(), 'Migration probe group')")
    try:
        with pytest.raises(IntegrityError, match="role_grants_manage_playbooks_check"):
            _execute(
                "INSERT INTO role_grants (id, user_id, server_group_id, role, manage_playbooks)"
                " SELECT gen_random_uuid(), u.id, g.id, 'operator', true FROM users u, server_groups g"
                " WHERE u.email = 'operator-0005@example.com' AND g.name = 'Migration probe group'"
            )
    finally:
        _execute("DELETE FROM users WHERE email = 'operator-0005@example.com'")
        _execute("DELETE FROM server_groups WHERE name = 'Migration probe group'")


def test_an_operator_cannot_hold_manage_secrets():
    _insert_user("operator-0022-check@example.com")
    _execute("INSERT INTO server_groups (id, name) VALUES (gen_random_uuid(), 'Migration probe group 0022 check')")
    try:
        with pytest.raises(IntegrityError, match="role_grants_manage_secrets_check"):
            _execute(
                "INSERT INTO role_grants (id, user_id, server_group_id, role, manage_secrets)"
                " SELECT gen_random_uuid(), u.id, g.id, 'operator', true FROM users u, server_groups g"
                " WHERE u.email = 'operator-0022-check@example.com' AND g.name = 'Migration probe group 0022 check'"
            )
    finally:
        _execute("DELETE FROM users WHERE email = 'operator-0022-check@example.com'")
        _execute("DELETE FROM server_groups WHERE name = 'Migration probe group 0022 check'")

def test_0006_goes_down_and_up_again():
    command.downgrade(_config(), "0005")
    try:
        assert _fetch("SELECT to_regclass('servers'), to_regclass('server_tags')") == [(None, None)]
    finally:
        upgrade_to_head()
    assert _fetch("SELECT to_regclass('servers'), to_regclass('server_tags')") == [("servers", "server_tags")]


def _insert_probe_server(name: str, port: int) -> None:
    _execute(
        "INSERT INTO servers (id, server_group_id, name, address, port, os)"
        f" SELECT gen_random_uuid(), id, '{name}', '10.0.0.6', {port}, 'linux' FROM server_groups"
        " WHERE name = 'Migration probe group 0006'"
    )


def test_the_database_refuses_an_uppercase_tag_and_a_port_of_0():
    _execute("INSERT INTO server_groups (id, name) VALUES (gen_random_uuid(), 'Migration probe group 0006')")
    try:
        _insert_probe_server("probe-0006", 22)
        with pytest.raises(IntegrityError, match="server_tags_tag_check"):
            _execute("INSERT INTO server_tags (server_id, tag) SELECT id, 'Web' FROM servers WHERE name = 'probe-0006'")
        with pytest.raises(IntegrityError, match="servers_port_check"):
            _insert_probe_server("probe-0006-port", 0)
    finally:
        _execute("DELETE FROM servers WHERE name LIKE 'probe-0006%'")
        _execute("DELETE FROM server_groups WHERE name = 'Migration probe group 0006'")


HOST_KEY_COLUMNS = ["host_key_changed_at", "host_key_offered", "host_key_offered_at", "host_key_pinned_at"]


def _host_key_columns() -> list[str]:
    return [
        row[0]
        for row in _fetch(
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_name = 'servers' AND column_name LIKE 'host_key_%' ORDER BY column_name"
        )
    ]


def test_0007_goes_down_and_up_again():
    command.downgrade(_config(), "0006")
    try:
        assert _host_key_columns() == []
    finally:
        upgrade_to_head()
    assert _host_key_columns() == HOST_KEY_COLUMNS


def test_the_database_refuses_a_pin_without_its_time_and_a_block_without_a_pin():
    _execute("INSERT INTO server_groups (id, name) VALUES (gen_random_uuid(), 'Migration probe group 0007')")
    try:
        _execute(
            "INSERT INTO servers (id, server_group_id, name, address, port, os)"
            " SELECT gen_random_uuid(), id, 'probe-0007', '10.0.0.7', 22, 'linux' FROM server_groups"
            " WHERE name = 'Migration probe group 0007'"
        )
        with pytest.raises(IntegrityError, match="servers_host_key_pinned_check"):
            _execute("UPDATE servers SET host_key = 'ssh-ed25519 AAAA' WHERE name = 'probe-0007'")
        with pytest.raises(IntegrityError, match="servers_host_key_changed_check"):
            _execute("UPDATE servers SET host_key_changed_at = now() WHERE name = 'probe-0007'")
    finally:
        _execute("DELETE FROM servers WHERE name = 'probe-0007'")
        _execute("DELETE FROM server_groups WHERE name = 'Migration probe group 0007'")


METRICS_RELATIONS = ("metrics", "metrics_1m", "metrics_1h")
# Policy jobs of the three relations. For a rollup, jobs.hypertable_name is its materialization hypertable.
METRICS_JOBS_SQL = (
    "SELECT j.job_id, j.proc_name, coalesce(c.view_name, j.hypertable_name) AS relation, j.schedule_interval, j.config"
    " FROM timescaledb_information.jobs j LEFT JOIN timescaledb_information.continuous_aggregates c"
    " ON c.materialization_hypertable_name = j.hypertable_name"
    " WHERE coalesce(c.view_name, j.hypertable_name) IN ('metrics', 'metrics_1m', 'metrics_1h')"
)
# (job, relation, config key, value, runs every or None when the default is fine)
METRICS_JOBS = [
    ("policy_retention", "metrics", "drop_after", "48 hours", "1 hour"),
    ("policy_compression", "metrics", "compress_after", "1 hour", None),
    ("policy_refresh_continuous_aggregate", "metrics_1m", "start_offset", "24 hours", "1 minute"),
    ("policy_compression", "metrics_1m", "compress_after", "2 days", None),
    ("policy_retention", "metrics_1m", "drop_after", "30 days", None),
    ("policy_refresh_continuous_aggregate", "metrics_1h", "start_offset", "7 days", "1 hour"),
    ("policy_compression", "metrics_1h", "compress_after", "30 days", None),
    ("policy_retention", "metrics_1h", "drop_after", "13 months", None),
]


def _metrics_relations() -> list:
    return _fetch(f"SELECT {', '.join(f'to_regclass({r!r})' for r in METRICS_RELATIONS)}")


def test_0008_goes_down_and_up_again():
    command.downgrade(_config(), "0007")
    try:
        assert _metrics_relations() == [(None, None, None)]
        assert _fetch(f"SELECT count(*) FROM ({METRICS_JOBS_SQL}) j") == [(0,)]
    finally:
        upgrade_to_head()
    assert _metrics_relations() == [METRICS_RELATIONS]


def test_metrics_is_a_hypertable_on_time_with_6_hour_chunks():
    assert _fetch(
        "SELECT column_name, time_interval = INTERVAL '6 hours' FROM timescaledb_information.dimensions"
        " WHERE hypertable_name = 'metrics'"
    ) == [("time", True)]


def test_both_rollups_are_real_time_with_their_chunk_intervals():
    rows = _fetch(
        "SELECT c.view_name, c.materialized_only, d.time_interval FROM timescaledb_information.continuous_aggregates c"
        " JOIN timescaledb_information.dimensions d ON d.hypertable_name = c.materialization_hypertable_name"
        " WHERE c.view_name IN ('metrics_1m', 'metrics_1h') ORDER BY c.view_name"
    )
    assert [(r[0], r[1]) for r in rows] == [("metrics_1h", False), ("metrics_1m", False)]
    assert _fetch(
        "SELECT d.time_interval = INTERVAL '30 days' FROM timescaledb_information.continuous_aggregates c"
        " JOIN timescaledb_information.dimensions d ON d.hypertable_name = c.materialization_hypertable_name"
        " WHERE c.view_name = 'metrics_1h'"
    ) == [(True,)]
    assert _fetch(
        "SELECT d.time_interval = INTERVAL '1 day' FROM timescaledb_information.continuous_aggregates c"
        " JOIN timescaledb_information.dimensions d ON d.hypertable_name = c.materialization_hypertable_name"
        " WHERE c.view_name = 'metrics_1m'"
    ) == [(True,)]


def test_the_metrics_jobs_are_scheduled():
    actual = sorted((row[1], row[2]) for row in _fetch(METRICS_JOBS_SQL))
    assert actual == sorted((job, relation) for job, relation, *_ in METRICS_JOBS)
    for job, relation, key, value, every in METRICS_JOBS:
        every_check = f", j.schedule_interval = INTERVAL '{every}'" if every else ""
        rows = _fetch(
            f"SELECT (j.config->>'{key}')::interval = INTERVAL '{value}'{every_check} FROM ({METRICS_JOBS_SQL}) j"
            f" WHERE j.proc_name = '{job}' AND j.relation = '{relation}'"
        )
        assert rows == [(True, True) if every else (True,)], (job, relation)


def _insert_metric(metric: str, value: str) -> None:
    _execute(
        "INSERT INTO metrics (time, server_id, metric, instance, value)"
        f" VALUES (now(), gen_random_uuid(), '{metric}', '', {value})"
    )


def test_the_database_refuses_a_bad_metric_name_and_a_value_that_is_not_finite():
    with pytest.raises(IntegrityError, match="metrics_metric_check"):
        _insert_metric("CPU.used", "1")
    with pytest.raises(IntegrityError, match="metrics_metric_check"):
        _insert_metric("a" * 65, "1")
    for bad in ("'NaN'::float8", "'Infinity'::float8", "'-Infinity'::float8"):
        with pytest.raises(IntegrityError, match="metrics_value_check"):
            _insert_metric("cpu.used_percent", bad)


def _collector_objects() -> list:
    return _fetch(
        "SELECT to_regclass('server_status'),"
        " EXISTS (SELECT FROM information_schema.columns"
        " WHERE table_name = 'servers' AND column_name = 'metrics_interval_seconds'),"
        " EXISTS (SELECT FROM pg_roles WHERE rolname = 'megooitadmin_collector')"
    )


def test_0009_goes_down_and_up_again():
    command.downgrade(_config(), "0008")
    try:
        assert _collector_objects() == [(None, False, False)]
    finally:
        upgrade_to_head()
    assert _collector_objects() == [("server_status", True, True)]


def test_the_database_refuses_an_interval_of_0_and_11_and_a_state_without_its_reason():
    _execute("INSERT INTO server_groups (id, name) VALUES (gen_random_uuid(), 'Migration probe group 0009')")
    try:
        _execute(
            "INSERT INTO servers (id, server_group_id, name, address, port, os)"
            " SELECT gen_random_uuid(), id, 'probe-0009', '10.0.0.9', 22, 'linux' FROM server_groups"
            " WHERE name = 'Migration probe group 0009'"
        )
        assert _fetch("SELECT metrics_interval_seconds FROM servers WHERE name = 'probe-0009'") == [(5,)]
        for bad in (0, 11):
            with pytest.raises(IntegrityError, match="servers_metrics_interval_seconds_check"):
                _execute(f"UPDATE servers SET metrics_interval_seconds = {bad} WHERE name = 'probe-0009'")
        with pytest.raises(IntegrityError, match="server_status_state_check"):
            _execute(
                "INSERT INTO server_status (server_id, state)"
                " SELECT id, 'unreachable' FROM servers WHERE name = 'probe-0009'"
            )
    finally:
        _execute("DELETE FROM servers WHERE name = 'probe-0009'")
        _execute("DELETE FROM server_groups WHERE name = 'Migration probe group 0009'")



def _checks_tables() -> list:
    return _fetch("SELECT to_regclass('server_checks'), to_regclass('containers')")


def test_0010_goes_down_and_up_again():
    command.downgrade(_config(), "0009")
    try:
        assert _checks_tables() == [(None, None)]
    finally:
        upgrade_to_head()
    assert _checks_tables() == [("server_checks", "containers")]


def test_the_database_refuses_a_bad_kind_status_runtime_and_state():
    _execute("INSERT INTO server_groups (id, name) VALUES (gen_random_uuid(), 'Migration probe group 0010')")
    try:
        _execute(
            "INSERT INTO servers (id, server_group_id, name, address, port, os)"
            " SELECT gen_random_uuid(), id, 'probe-0010', '10.0.0.10', 22, 'linux' FROM server_groups"
            " WHERE name = 'Migration probe group 0010'"
        )
        for constraint, kind, status, data in (
            ("server_checks_kind_check", "'x'", "'ok'", "NULL"),
            ("server_checks_status_check", "'services'", "'x'", "NULL"),
            ("server_checks_data_check", "'services'", "'ok'", "'{}'::jsonb"),
        ):
            with pytest.raises(IntegrityError, match=constraint):
                _execute(
                    "INSERT INTO server_checks (server_id, kind, status, checked_at, data)"
                    f" SELECT id, {kind}, {status}, now(), {data} FROM servers WHERE name = 'probe-0010'"
                )
        for constraint, runtime, state in (
            ("containers_runtime_check", "'podman'", "'running'"),
            ("containers_state_check", "'docker'", "'x'"),
        ):
            with pytest.raises(IntegrityError, match=constraint):
                _execute(
                    "INSERT INTO containers (server_id, runtime, container_id, name, image, state, status,"
                    " first_seen_at, last_seen_at)"
                    f" SELECT id, {runtime}, 'c0ffee', 'web', 'nginx', {state}, 'Up', now(), now()"
                    " FROM servers WHERE name = 'probe-0010'"
                )
    finally:
        _execute("DELETE FROM servers WHERE name = 'probe-0010'")
        _execute("DELETE FROM server_groups WHERE name = 'Migration probe group 0010'")


ALERT_TABLES = (
    "alert_rules",
    "alerts",
    "alert_events",
    "notification_channels",
    "notification_email",
    "notification_deliveries",
)


def _alert_tables() -> list:
    return _fetch(f"SELECT {', '.join(f'to_regclass({t!r})' for t in ALERT_TABLES)}")


def test_0011_goes_down_and_up_again():
    command.downgrade(_config(), "0010")
    try:
        assert _alert_tables() == [(None,) * len(ALERT_TABLES)]
        assert _fetch(
            "SELECT count(*) FROM information_schema.columns"
            " WHERE table_name = 'users' AND column_name = 'alerts_seen_at'"
        ) == [(0,)]
    finally:
        upgrade_to_head()
    assert _alert_tables() == [ALERT_TABLES]
    assert _fetch("SELECT id, enabled FROM notification_email") == [(1, False)]


def test_0011_inserts_the_four_starter_rules():
    command.downgrade(_config(), "0010")
    upgrade_to_head()
    assert _fetch(
        "SELECT name, metric, comparison, threshold, duration_seconds, severity, enabled,"
        " server_group_id IS NULL AND server_id IS NULL FROM alert_rules ORDER BY name"
    ) == [
        ("CPU busy", "cpu.used_percent", "above", 90.0, 900, "warning", True, True),
        ("Filesystem almost full", "disk.used_percent", "above", 90.0, 600, "critical", True, True),
        ("Memory almost full", "mem.used_percent", "above", 90.0, 600, "warning", True, True),
        ("Server unreachable", "unreachable", None, None, 300, "critical", True, True),
    ]


def _insert_rule(name: str, columns: str, values: str) -> None:
    _execute(
        f"INSERT INTO alert_rules (id, name, metric, duration_seconds, severity{columns})"
        f" VALUES (gen_random_uuid(), '{name}', {values})"
    )


def test_the_database_refuses_a_threshold_on_unreachable_and_two_scopes():
    _execute("INSERT INTO server_groups (id, name) VALUES (gen_random_uuid(), 'Migration probe group 0011')")
    try:
        _execute(
            "INSERT INTO servers (id, server_group_id, name, address, port, os)"
            " SELECT gen_random_uuid(), id, 'probe-0011', '10.0.0.11', 22, 'linux' FROM server_groups"
            " WHERE name = 'Migration probe group 0011'"
        )
        with pytest.raises(IntegrityError, match="alert_rules_condition_check"):
            _insert_rule(
                "probe-0011 threshold", ", comparison, threshold", "'unreachable', 300, 'critical', 'above', 1"
            )
        with pytest.raises(IntegrityError, match="alert_rules_condition_check"):
            _insert_rule("probe-0011 load", ", comparison, threshold", "'load.1m', 0, 'warning', 'above', 1001")
        with pytest.raises(IntegrityError, match="alert_rules_scope_check"):
            _execute(
                "INSERT INTO alert_rules (id, name, metric, duration_seconds, severity, server_group_id, server_id)"
                " SELECT gen_random_uuid(), 'probe-0011 scopes', 'unreachable', 300, 'critical', g.id, s.id"
                " FROM server_groups g, servers s WHERE s.name = 'probe-0011'"
                " AND g.name = 'Migration probe group 0011'"
            )
    finally:
        _execute("DELETE FROM alert_rules WHERE name LIKE 'probe-0011%'")
        _execute("DELETE FROM servers WHERE name = 'probe-0011'")
        _execute("DELETE FROM server_groups WHERE name = 'Migration probe group 0011'")


def _insert_alert(state: str) -> None:
    resolved_at = "NULL" if state == "firing" else "now()"
    _execute(
        "INSERT INTO alerts (id, server_id, rule_id, rule_name, metric, comparison, threshold, duration_seconds,"
        " severity, instance, state, fired_at, resolved_at)"
        " SELECT gen_random_uuid(), s.id, r.id, r.name, r.metric, r.comparison, r.threshold, r.duration_seconds,"
        f" r.severity, '/', '{state}', now(), {resolved_at}"
        " FROM servers s, alert_rules r WHERE s.name = 'probe-0011-alert' AND r.name = 'Filesystem almost full'"
    )


def test_one_firing_alert_per_rule_server_and_instance():
    _execute("INSERT INTO server_groups (id, name) VALUES (gen_random_uuid(), 'Migration probe group 0011 alerts')")
    try:
        _execute(
            "INSERT INTO servers (id, server_group_id, name, address, port, os)"
            " SELECT gen_random_uuid(), id, 'probe-0011-alert', '10.0.0.11', 22, 'linux' FROM server_groups"
            " WHERE name = 'Migration probe group 0011 alerts'"
        )
        _insert_alert("firing")
        with pytest.raises(IntegrityError, match="alerts_one_firing_key"):
            _insert_alert("firing")
        _insert_alert("resolved")
        assert _fetch(
            "SELECT a.state FROM alerts a JOIN servers s ON s.id = a.server_id"
            " WHERE s.name = 'probe-0011-alert' ORDER BY a.state"
        ) == [("firing",), ("resolved",)]
    finally:
        # The server's alerts cascade.
        _execute("DELETE FROM servers WHERE name = 'probe-0011-alert'")
        _execute("DELETE FROM server_groups WHERE name = 'Migration probe group 0011 alerts'")


def _logs_objects() -> list:
    return _fetch(
        "SELECT to_regclass('log_file_allowlist'), EXISTS (SELECT FROM pg_roles WHERE rolname = 'megooitadmin_logs')"
    )


def test_0012_goes_down_and_up_again():
    command.downgrade(_config(), "0011")
    try:
        assert _logs_objects() == [(None, False)]
    finally:
        upgrade_to_head()
    assert _logs_objects() == [("log_file_allowlist", True)]


def test_0012_gives_every_existing_group_the_starter_patterns():
    command.downgrade(_config(), "0011")
    try:
        _execute("INSERT INTO server_groups (id, name) VALUES (gen_random_uuid(), 'Migration probe group 0012')")
    finally:
        upgrade_to_head()
    try:
        assert _fetch(
            "SELECT a.pattern FROM log_file_allowlist a JOIN server_groups g ON g.id = a.server_group_id"
            " WHERE g.name = 'Migration probe group 0012' ORDER BY a.pattern"
        ) == [("/var/log/apache2/*.log",), ("/var/log/messages",), ("/var/log/nginx/*.log",), ("/var/log/syslog",)]
    finally:
        # Its patterns cascade.
        _execute("DELETE FROM server_groups WHERE name = 'Migration probe group 0012'")


def test_the_database_refuses_a_second_equal_pattern_in_a_group():
    _execute("INSERT INTO server_groups (id, name) VALUES (gen_random_uuid(), 'Migration probe group 0012 unique')")
    insert = (
        "INSERT INTO log_file_allowlist (id, server_group_id, pattern)"
        " SELECT gen_random_uuid(), id, '/var/log/app.log' FROM server_groups"
        " WHERE name = 'Migration probe group 0012 unique'"
    )
    try:
        _execute(insert)
        with pytest.raises(IntegrityError, match="log_file_allowlist_server_group_id_pattern_key"):
            _execute(insert)
    finally:
        _execute("DELETE FROM server_groups WHERE name = 'Migration probe group 0012 unique'")


def _log_views_objects() -> list:
    return _fetch(
        "SELECT to_regclass('log_views'),"
        " to_regclass('log_views') IS NOT NULL AND has_table_privilege('megooitadmin_api', 'log_views', 'DELETE')"
    )


def test_0013_goes_down_and_up_again():
    command.downgrade(_config(), "0012")
    try:
        assert _log_views_objects() == [(None, False)]
    finally:
        upgrade_to_head()
    assert _log_views_objects() == [("log_views", True)]


def _recordings_objects() -> list:
    return _fetch(
        "SELECT to_regclass('session_recording_chunks'),"
        " to_regclass('session_recording_chunks') IS NOT NULL"
        " AND has_table_privilege('megooitadmin_api', 'session_recording_chunks', 'DELETE'),"
        " EXISTS (SELECT FROM information_schema.columns"
        " WHERE table_name = 'server_groups' AND column_name = 'session_recording_days')"
    )


def test_0015_goes_down_and_up_again():
    command.downgrade(_config(), "0014")
    try:
        assert _recordings_objects() == [(None, False, False)]
    finally:
        upgrade_to_head()
    assert _recordings_objects() == [("session_recording_chunks", True, True)]


def test_the_database_refuses_recording_days_of_0_and_a_long_end_note():
    _execute("INSERT INTO server_groups (id, name) VALUES (gen_random_uuid(), 'Migration probe group 0015')")
    try:
        with pytest.raises(IntegrityError, match="server_groups_session_recording_days_check"):
            _execute("UPDATE server_groups SET session_recording_days = 0 WHERE name = 'Migration probe group 0015'")
        _execute(
            "INSERT INTO users (id, email, name, password_changed_at)"
            " VALUES (gen_random_uuid(), 'probe-0015@example.com', 'Probe 0015', now())"
        )
        with pytest.raises(IntegrityError, match="remote_sessions_end_note_check"):
            _execute(
                "INSERT INTO remote_sessions (id, user_id, server_name, server_group_id, account, ended_at,"
                " end_reason, end_note)"
                " SELECT gen_random_uuid(), u.id, 'probe-0015', g.id, 'ops', now(), 'terminated', repeat('x', 501)"
                " FROM users u, server_groups g"
                " WHERE u.email = 'probe-0015@example.com' AND g.name = 'Migration probe group 0015'"
            )
    finally:
        # Its sessions cascade.
        _execute("DELETE FROM users WHERE email = 'probe-0015@example.com'")
        _execute("DELETE FROM server_groups WHERE name = 'Migration probe group 0015'")


def _file_transfer_column() -> list:
    return _fetch(
        "SELECT is_nullable, column_default FROM information_schema.columns"
        " WHERE table_name = 'server_groups' AND column_name = 'session_file_transfer'"
    )


def test_0016_goes_down_and_up_again():
    command.downgrade(_config(), "0015")
    try:
        assert _file_transfer_column() == []
    finally:
        upgrade_to_head()
    assert _file_transfer_column() == [("NO", "false")]


def _desktops_objects() -> list:
    return _fetch(
        "SELECT to_regclass('server_desktop_accounts'),"
        " to_regclass('server_desktop_accounts') IS NOT NULL"
        " AND has_table_privilege('megooitadmin_api', 'server_desktop_accounts', 'DELETE'),"
        " (SELECT count(*) FROM information_schema.columns WHERE table_name = 'server_groups'"
        " AND column_name IN ('session_desktop_clipboard', 'session_desktop_drive')),"
        " (SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'remote_sessions_protocol_check')"
    )


def test_0017_goes_down_and_up_again():
    command.downgrade(_config(), "0016")
    try:
        assert _desktops_objects() == [(None, False, 0, "CHECK ((protocol = 'ssh'::text))")]
    finally:
        upgrade_to_head()
    assert _desktops_objects() == [
        ("server_desktop_accounts", True, 2, "CHECK ((protocol = ANY (ARRAY['ssh'::text, 'rdp'::text, 'vnc'::text])))")
    ]


def test_the_database_refuses_a_session_protocol_of_telnet_and_takes_rdp_and_vnc():
    _execute("INSERT INTO server_groups (id, name) VALUES (gen_random_uuid(), 'Migration probe group 0017')")
    _execute(
        "INSERT INTO users (id, email, name, password_changed_at)"
        " VALUES (gen_random_uuid(), 'probe-0017@example.com', 'Probe 0017', now())"
    )

    def insert(protocol: str) -> None:
        _execute(
            "INSERT INTO remote_sessions (id, protocol, user_id, server_name, server_group_id, account)"
            f" SELECT gen_random_uuid(), '{protocol}', u.id, 'probe-0017', g.id, 'ops'"
            " FROM users u, server_groups g"
            " WHERE u.email = 'probe-0017@example.com' AND g.name = 'Migration probe group 0017'"
        )

    try:
        with pytest.raises(IntegrityError, match="remote_sessions_protocol_check"):
            insert("telnet")
        insert("rdp")
        insert("vnc")
        assert _fetch(
            "SELECT protocol FROM remote_sessions WHERE server_name = 'probe-0017' ORDER BY protocol"
        ) == [("rdp",), ("vnc",)]
    finally:
        # Its sessions cascade.
        _execute("DELETE FROM users WHERE email = 'probe-0017@example.com'")
        _execute("DELETE FROM server_groups WHERE name = 'Migration probe group 0017'")


def _insert_desktop_account(server: str, username: str, domain: str = "NULL") -> None:
    _execute(
        "INSERT INTO server_desktop_accounts (id, server_id, username, domain, password)"
        f" SELECT gen_random_uuid(), id, '{username}', {domain}, '\\x00' FROM servers WHERE name = '{server}'"
    )


def _probe_accounts() -> list:
    return _fetch(
        "SELECT count(*) FROM server_desktop_accounts a JOIN servers s ON s.id = a.server_id"
        " WHERE s.name LIKE 'desktop-probe-%'"
    )


def test_the_database_refuses_a_second_account_of_the_same_name_on_a_server():
    _execute("INSERT INTO server_groups (id, name) VALUES (gen_random_uuid(), 'Migration probe group 0017 accounts')")
    for name in ("desktop-probe-a", "desktop-probe-b"):
        _execute(
            "INSERT INTO servers (id, server_group_id, name, address, port, os)"
            f" SELECT gen_random_uuid(), id, '{name}', '10.0.0.7', 22, 'windows' FROM server_groups"
            " WHERE name = 'Migration probe group 0017 accounts'"
        )
    try:
        _insert_desktop_account("desktop-probe-a", "Administrator", "'CORP'")
        with pytest.raises(IntegrityError, match="server_desktop_accounts_name_key"):
            _insert_desktop_account("desktop-probe-a", "administrator", "'corp'")
        # Without a domain it is another account.
        _insert_desktop_account("desktop-probe-a", "administrator")
        with pytest.raises(IntegrityError, match="server_desktop_accounts_name_key"):
            _insert_desktop_account("desktop-probe-a", "ADMINISTRATOR")
        # The same name on another server is fine.
        _insert_desktop_account("desktop-probe-b", "Administrator", "'CORP'")
        with pytest.raises(IntegrityError, match="server_desktop_accounts_username_check"):
            _insert_desktop_account("desktop-probe-b", "")
        assert _probe_accounts() == [(3,)]
    finally:
        # Their accounts cascade.
        _execute("DELETE FROM servers WHERE name LIKE 'desktop-probe-%'")
        _execute("DELETE FROM server_groups WHERE name = 'Migration probe group 0017 accounts'")
    assert _fetch("SELECT count(*) FROM server_desktop_accounts") == [(0,)]


def _manage_services_column() -> list:
    return _fetch(
        "SELECT column_name FROM information_schema.columns"
        " WHERE table_name = 'role_grants' AND column_name = 'manage_services'"
    )


def test_0019_goes_down_and_up_again_and_copies_manage_processes():
    command.downgrade(_config(), "0018")
    _insert_user("admin-0019@example.com")
    _insert_user("operator-0019@example.com")
    _execute("INSERT INTO server_groups (id, name) VALUES (gen_random_uuid(), 'Migration probe group 0019')")
    try:
        for who, role, manage_processes in (("admin", "admin", "true"), ("operator", "operator", "false")):
            _execute(
                "INSERT INTO role_grants (id, user_id, server_group_id, role, manage_processes)"
                f" SELECT gen_random_uuid(), u.id, g.id, '{role}', {manage_processes} FROM users u, server_groups g"
                f" WHERE u.email = '{who}-0019@example.com' AND g.name = 'Migration probe group 0019'"
            )
        command.upgrade(_config(), "0019")
        assert _fetch(
            "SELECT u.email, r.manage_services FROM role_grants r JOIN users u ON u.id = r.user_id"
            " WHERE u.email LIKE '%-0019@example.com' ORDER BY u.email"
        ) == [("admin-0019@example.com", True), ("operator-0019@example.com", False)]
        command.downgrade(_config(), "0018")
        assert _manage_services_column() == []
    finally:
        # Their grants cascade.
        _execute("DELETE FROM users WHERE email LIKE '%-0019@example.com'")
        _execute("DELETE FROM server_groups WHERE name = 'Migration probe group 0019'")
        upgrade_to_head()
    assert _manage_services_column() == [("manage_services",)]


VAULT_TABLES = ("vault_keys", "secrets", "secret_values", "secret_grants", "secret_usage")


def _vault_objects() -> list:
    return _fetch(
        f"SELECT {', '.join(f'to_regclass({t!r})' for t in VAULT_TABLES)},"
        " EXISTS (SELECT FROM pg_roles WHERE rolname = 'megooitadmin_executor')"
    )


def test_0020_goes_down_and_up_again():
    command.downgrade(_config(), "0019")
    try:
        assert _vault_objects() == [(None, None, None, None, None, False)]
    finally:
        upgrade_to_head()
    assert _vault_objects() == [(*VAULT_TABLES, True)]


def test_0021_goes_down_and_up_again():
    reads_servers = "SELECT has_table_privilege('megooitadmin_executor', 'servers', 'SELECT')"
    command.downgrade(_config(), "0020")
    try:
        assert _fetch(reads_servers) == [(False,)]
    finally:
        upgrade_to_head()
    assert _fetch(reads_servers) == [(True,)]



def _manage_secrets_column() -> list:
    return _fetch(
        "SELECT column_name FROM information_schema.columns"
        " WHERE table_name = 'role_grants' AND column_name = 'manage_secrets'"
    )


def _api_updates_name_and_type() -> list:
    return _fetch(
        "SELECT has_column_privilege('megooitadmin_api', 'secrets', 'name', 'UPDATE'),"
        " has_column_privilege('megooitadmin_api', 'secrets', 'type', 'UPDATE')"
    )


def test_0022_goes_down_and_up_again_and_turns_it_on_for_admins():
    command.downgrade(_config(), "0021")
    _insert_user("admin-0022@example.com")
    _insert_user("operator-0022@example.com")
    _execute("INSERT INTO server_groups (id, name) VALUES (gen_random_uuid(), 'Migration probe group 0022')")
    try:
        for who in ("admin", "operator"):
            _execute(
                "INSERT INTO role_grants (id, user_id, server_group_id, role)"
                f" SELECT gen_random_uuid(), u.id, g.id, '{who}' FROM users u, server_groups g"
                f" WHERE u.email = '{who}-0022@example.com' AND g.name = 'Migration probe group 0022'"
            )
        command.upgrade(_config(), "0022")
        assert _fetch(
            "SELECT u.email, r.manage_secrets FROM role_grants r JOIN users u ON u.id = r.user_id"
            " WHERE u.email LIKE '%-0022@example.com' ORDER BY u.email"
        ) == [("admin-0022@example.com", True), ("operator-0022@example.com", False)]
        assert _api_updates_name_and_type() == [(False, False)]
        command.downgrade(_config(), "0021")
        assert _manage_secrets_column() == []
        assert _api_updates_name_and_type() == [(True, True)]
    finally:
        # Their grants cascade.
        _execute("DELETE FROM users WHERE email LIKE '%-0022@example.com'")
        _execute("DELETE FROM server_groups WHERE name = 'Migration probe group 0022'")
        upgrade_to_head()
    assert _manage_secrets_column() == [("manage_secrets",)]
    assert _api_updates_name_and_type() == [(False, False)]

def _vault_door_objects() -> list:
    return _fetch(
        "SELECT to_regclass('platform_ssh_keys') IS NOT NULL, to_regclass('vault_openings') IS NOT NULL,"
        " has_column_privilege('megooitadmin_executor', 'users', 'totp_secret', 'SELECT')"
    )


def test_0023_goes_down_and_up_again():
    command.downgrade(_config(), "0022")
    try:
        assert _vault_door_objects() == [(False, False, False)]
    finally:
        upgrade_to_head()
    assert _vault_door_objects() == [(True, True, True)]


AGENT_TABLES = (
    "agent_profiles",
    "agent_sessions",
    "tool_calls",
    "agent_messages",
    "command_allowlist",
    "approvals",
    "executions",
)


def _agent_objects() -> list:
    return _fetch(
        f"SELECT {', '.join(f'to_regclass({t!r})' for t in AGENT_TABLES)},"
        " EXISTS (SELECT FROM pg_roles WHERE rolname = 'megooitadmin_agent'),"
        " EXISTS (SELECT FROM pg_roles WHERE rolname = 'megooitadmin_gateway')"
    )


def test_0024_goes_down_and_up_again():
    command.downgrade(_config(), "0023")
    try:
        assert _agent_objects() == [(None,) * len(AGENT_TABLES) + (False, False)]
    finally:
        upgrade_to_head()
    assert _agent_objects() == [(*AGENT_TABLES, True, True)]


GATE_FUNCTIONS = (
    "approval_request_hash",
    "approvals_check_state",
    "executions_check_approval",
    "executions_refuse_change",
    "command_allowlist_refuse_change",
)
GATE_TRIGGERS = (
    "approvals_state_check",
    "executions_approval_check",
    "executions_immutable_check",
    "command_allowlist_immutable_check",
)


def _gate_objects() -> list:
    functions = ", ".join(repr(f) for f in GATE_FUNCTIONS)
    triggers = ", ".join(repr(t) for t in GATE_TRIGGERS)
    return _fetch(
        f"SELECT (SELECT count(*) FROM pg_proc WHERE proname IN ({functions})),"
        f" (SELECT count(*) FROM pg_trigger WHERE tgname IN ({triggers}))"
    )


def test_0025_goes_down_and_up_again():
    command.downgrade(_config(), "0024")
    try:
        assert _gate_objects() == [(0, 0)]
    finally:
        upgrade_to_head()
    assert _gate_objects() == [(len(GATE_FUNCTIONS), len(GATE_TRIGGERS))]


def _gateway_reads() -> list:
    return _fetch(
        "SELECT has_table_privilege('megooitadmin_gateway', 'servers', 'SELECT'),"
        " has_column_privilege('megooitadmin_gateway', 'users', 'name', 'SELECT')"
    )


def test_0026_goes_down_and_up_again():
    command.downgrade(_config(), "0025")
    try:
        assert _gateway_reads() == [(False, False)]
    finally:
        upgrade_to_head()
    assert _gateway_reads() == [(True, True)]


def _decision_model() -> list:
    return _fetch(
        "SELECT to_regclass('decision_model') IS NOT NULL, pg_get_constraintdef(oid) LIKE '%model-key%'"
        " FROM pg_constraint WHERE conname = 'vault_openings_kind_check'"
    )


def test_0027_goes_down_and_up_again_and_takes_its_openings_with_it():
    _execute("INSERT INTO vault_openings (id, kind, caller) VALUES (gen_random_uuid(), 'model-key', 'gateway')")
    command.downgrade(_config(), "0026")
    try:
        assert _decision_model() == [(False, False)]
        assert _fetch("SELECT count(*) FROM vault_openings WHERE kind = 'model-key' OR caller = 'gateway'") == [(0,)]
    finally:
        upgrade_to_head()
    assert _decision_model() == [(True, True)]
    assert _fetch("SELECT id, enabled, model, api_base, api_key FROM decision_model") == [(1, False, None, None, None)]


def test_the_decision_model_cannot_be_on_without_a_model():
    with pytest.raises(IntegrityError, match="decision_model_ready_check"):
        _execute("UPDATE decision_model SET enabled = true, model = NULL")
    with pytest.raises(IntegrityError, match="decision_model_model_check"):
        _execute("UPDATE decision_model SET model = ''")


def test_the_gateway_opening_the_model_key_is_recorded():
    probe = "'00000000-0000-0000-0000-000000000027'"
    _execute(f"INSERT INTO vault_openings (id, kind, caller) VALUES ({probe}, 'model-key', 'gateway')")
    try:
        assert _fetch(f"SELECT kind, caller FROM vault_openings WHERE id = {probe}") == [("model-key", "gateway")]
    finally:
        _execute(f"DELETE FROM vault_openings WHERE id = {probe}")


def _engine_columns() -> list:
    return _fetch(
        "SELECT count(*) FROM information_schema.columns WHERE (table_name, column_name) IN ("
        " ('server_groups', 'destructive_approval'), ('server_groups', 'own_session_approvals'),"
        " ('approvals', 'kind'), ('approvals', 'classification'), ('approvals', 'flags'),"
        " ('executions', 'kind'), ('executions', 'tool_call_id'), ('secret_usage', 'execution_id'))"
    )


def _executor_reads() -> list:
    return _fetch(
        "SELECT has_column_privilege('megooitadmin_executor', 'tool_calls', 'session_id', 'SELECT'),"
        " has_column_privilege('megooitadmin_executor', 'agent_sessions', 'user_id', 'SELECT'),"
        " has_column_privilege('megooitadmin_executor', 'users', 'name', 'SELECT'),"
        " has_table_privilege('megooitadmin_gateway', 'log_file_allowlist', 'SELECT')"
    )


def test_0028_goes_down_and_up():
    command.downgrade(_config(), "0027")
    try:
        assert _engine_columns() == [(0,)]
        assert _executor_reads() == [(False, False, False, False)]
    finally:
        upgrade_to_head()
    assert _engine_columns() == [(8,)]
    assert _executor_reads() == [(True, True, True, True)]


def test_0028_gives_existing_groups_the_strictest_destructive_rule_and_own_session_approvals():
    command.downgrade(_config(), "0027")
    try:
        _execute("INSERT INTO server_groups (id, name) VALUES (gen_random_uuid(), 'Migration probe group 0028')")
    finally:
        upgrade_to_head()
    try:
        assert _fetch(
            "SELECT destructive_approval, own_session_approvals FROM server_groups"
            " WHERE name = 'Migration probe group 0028'"
        ) == [("two_approvers_with_codes", True)]
    finally:
        _execute("DELETE FROM server_groups WHERE name = 'Migration probe group 0028'")


def _ssh_key_purposes() -> list:
    return _fetch(
        "SELECT EXISTS (SELECT FROM information_schema.columns"
        " WHERE table_name = 'platform_ssh_keys' AND column_name = 'purpose'),"
        " to_regclass('platform_ssh_keys_purpose_key') IS NOT NULL,"
        " to_regclass('platform_ssh_keys_one_row_idx') IS NOT NULL,"
        " (SELECT count(*) FROM platform_ssh_keys)"
    )


def test_0029_goes_down_and_up_and_takes_the_commands_key_with_it():
    before = _fetch("SELECT count(*) FROM platform_ssh_keys")[0][0]
    _execute(
        "INSERT INTO platform_ssh_keys (id, public_key, sealed, origin, purpose)"
        " VALUES (gen_random_uuid(), 'ssh-ed25519 AAAA probe', '\\x00', 'created', 'commands')"
    )
    command.downgrade(_config(), "0028")
    try:
        assert _ssh_key_purposes() == [(False, False, True, before)]
    finally:
        upgrade_to_head()
    assert _ssh_key_purposes() == [(True, True, False, before)]
    assert _fetch("SELECT has_column_privilege('megooitadmin_api', 'platform_ssh_keys', 'purpose', 'SELECT')") == [
        (True,)
    ]


def _agent_worker_objects() -> list:
    return _fetch(
        "SELECT (SELECT count(*) FROM information_schema.columns WHERE (table_name, column_name) IN ("
        " ('agent_profiles', 'api_base'), ('agent_profiles', 'api_key'), ('agent_profiles', 'key_changed_at'),"
        " ('agent_messages', 'input_tokens'), ('agent_messages', 'output_tokens'),"
        " ('agent_messages', 'cost_microusd'), ('server_groups', 'agent_profile_rule'))),"
        " to_regclass('server_group_agent_profiles') IS NOT NULL,"
        " to_regclass('agent_sessions_open_idx') IS NOT NULL,"
        " (SELECT pg_get_constraintdef(oid) LIKE '%agent-key%' FROM pg_constraint"
        " WHERE conname = 'vault_openings_kind_check'),"
        " has_table_privilege('megooitadmin_agent', 'agent_profiles', 'SELECT'),"
        " has_table_privilege('megooitadmin_agent', 'audit_log', 'INSERT')"
    )


def test_0030_goes_down_and_up_again_and_takes_its_openings_with_it():
    _execute("INSERT INTO vault_openings (id, kind, caller) VALUES (gen_random_uuid(), 'agent-key', 'agent')")
    command.downgrade(_config(), "0029")
    try:
        assert _agent_worker_objects() == [(0, False, False, False, True, False)]
        assert _fetch("SELECT count(*) FROM vault_openings WHERE kind = 'agent-key' OR caller = 'agent'") == [(0,)]
    finally:
        upgrade_to_head()
    assert _agent_worker_objects() == [(7, True, True, True, False, True)]


def test_a_provider_key_cannot_be_saved_without_its_time():
    _execute(
        "INSERT INTO agent_profiles (id, name, backend, model)"
        " VALUES (gen_random_uuid(), 'Migration probe profile 0030', 'litellm', 'openai/gpt-4o-mini')"
    )
    try:
        with pytest.raises(IntegrityError, match="agent_profiles_key_check"):
            _execute("UPDATE agent_profiles SET api_key = '\\x00' WHERE name = 'Migration probe profile 0030'")
        with pytest.raises(IntegrityError, match="agent_profiles_key_check"):
            _execute("UPDATE agent_profiles SET key_changed_at = now() WHERE name = 'Migration probe profile 0030'")
    finally:
        _execute("DELETE FROM agent_profiles WHERE name = 'Migration probe profile 0030'")


@pytest.mark.parametrize(
    ("role", "column", "value"),
    [("user", "input_tokens", 3), ("assistant", "output_tokens", -1)],
    ids=["usage-of-a-person", "below-0"],
)
def test_only_the_agents_messages_carry_usage_and_never_below_0(role: str, column: str, value: int):
    _execute(
        "INSERT INTO users (id, email, name, password_changed_at)"
        " VALUES (gen_random_uuid(), 'probe-0030@example.com', 'Probe 0030', now())"
    )
    try:
        _execute(
            "INSERT INTO agent_sessions (id, user_id, profile_name, backend, model)"
            " SELECT gen_random_uuid(), id, 'Probe', 'litellm', 'openai/gpt-4o-mini' FROM users"
            " WHERE email = 'probe-0030@example.com'"
        )
        with pytest.raises(IntegrityError, match="agent_messages_usage_check"):
            _execute(
                f"INSERT INTO agent_messages (id, session_id, role, content, {column})"
                f" SELECT gen_random_uuid(), s.id, '{role}', '\"hi\"', {value} FROM agent_sessions s"
                " JOIN users u ON u.id = s.user_id WHERE u.email = 'probe-0030@example.com'"
            )
    finally:
        # Its messages cascade.
        _execute(
            "DELETE FROM agent_sessions WHERE user_id IN (SELECT id FROM users WHERE email = 'probe-0030@example.com')"
        )
        _execute("DELETE FROM users WHERE email = 'probe-0030@example.com'")


def test_a_groups_agent_profile_rule_is_all_or_listed_and_a_deleted_profile_leaves_it():
    _execute("INSERT INTO server_groups (id, name) VALUES (gen_random_uuid(), 'Migration probe group 0030')")
    _execute(
        "INSERT INTO agent_profiles (id, name, backend, model)"
        " VALUES (gen_random_uuid(), 'Migration probe profile 0030', 'litellm', 'openai/gpt-4o-mini')"
    )
    try:
        assert _fetch("SELECT agent_profile_rule FROM server_groups WHERE name = 'Migration probe group 0030'") == [
            ("all",)
        ]
        with pytest.raises(IntegrityError, match="server_groups_agent_profile_rule_check"):
            _execute("UPDATE server_groups SET agent_profile_rule = 'some' WHERE name = 'Migration probe group 0030'")
        _execute(
            "INSERT INTO server_group_agent_profiles (server_group_id, agent_profile_id)"
            " SELECT g.id, p.id FROM server_groups g, agent_profiles p"
            " WHERE g.name = 'Migration probe group 0030' AND p.name = 'Migration probe profile 0030'"
        )
        _execute("DELETE FROM agent_profiles WHERE name = 'Migration probe profile 0030'")
        assert _fetch(
            "SELECT count(*) FROM server_group_agent_profiles r JOIN server_groups g ON g.id = r.server_group_id"
            " WHERE g.name = 'Migration probe group 0030'"
        ) == [(0,)]
    finally:
        _execute("DELETE FROM agent_profiles WHERE name = 'Migration probe profile 0030'")
        _execute("DELETE FROM server_groups WHERE name = 'Migration probe group 0030'")


def test_the_worker_opening_a_provider_key_is_recorded():
    probe = "'00000000-0000-0000-0000-000000000030'"
    _execute(f"INSERT INTO vault_openings (id, kind, caller) VALUES ({probe}, 'agent-key', 'agent')")
    try:
        assert _fetch(f"SELECT kind, caller FROM vault_openings WHERE id = {probe}") == [("agent-key", "agent")]
    finally:
        _execute(f"DELETE FROM vault_openings WHERE id = {probe}")


def test_0031_goes_down_and_up_again_and_takes_its_openings_with_it():
    insert = "INSERT INTO vault_openings (id, kind, caller) VALUES (gen_random_uuid(), 'redaction', 'backend')"
    _execute(insert)
    command.downgrade(_config(), "0030")
    try:
        assert _fetch("SELECT count(*) FROM vault_openings WHERE kind = 'redaction'") == [(0,)]
        with pytest.raises(IntegrityError, match="vault_openings_kind_check"):
            _execute(insert)
    finally:
        upgrade_to_head()
    _execute(insert)
    _execute("DELETE FROM vault_openings WHERE kind = 'redaction'")


PROBE_0032 = "probe-0032@example.com"


def _inbox_tables() -> list:
    return _fetch(
        "SELECT to_regclass('proposal_views') IS NOT NULL, to_regclass('proposal_dispatches') IS NOT NULL,"
        " to_regclass('notification_settings') IS NOT NULL"
    )


def _probe_deliveries() -> list:
    return _fetch(
        "SELECT d.event_id IS NOT NULL FROM notification_deliveries d"
        " JOIN notification_channels c ON c.id = d.channel_id WHERE c.name = 'Migration probe channel 0032'"
        " ORDER BY 1"
    )


def _insert_delivery(event: str, proposal: str) -> None:
    _execute(
        "INSERT INTO notification_deliveries (id, event_id, proposal_id, channel_id, state, next_attempt_at)"
        f" SELECT gen_random_uuid(), {event}, {proposal}, c.id, 'pending', now()"
        " FROM notification_channels c, alert_events e, tool_calls t, agent_sessions s, users u"
        f" WHERE c.name = 'Migration probe channel 0032' AND e.alert_id IN (SELECT a.id FROM alerts a"
        " JOIN servers v ON v.id = a.server_id WHERE v.name = 'probe-0032')"
        f" AND t.session_id = s.id AND s.user_id = u.id AND u.email = '{PROBE_0032}'"
    )


def test_0032_goes_down_and_up_with_alert_and_proposal_deliveries():
    _execute("INSERT INTO server_groups (id, name) VALUES (gen_random_uuid(), 'Migration probe group 0032')")
    try:
        _execute(
            "INSERT INTO servers (id, server_group_id, name, address, port, os)"
            " SELECT gen_random_uuid(), id, 'probe-0032', '10.0.0.32', 22, 'linux' FROM server_groups"
            " WHERE name = 'Migration probe group 0032'"
        )
        _execute(
            "INSERT INTO alerts (id, server_id, rule_name, metric, duration_seconds, severity, instance, state,"
            " fired_at) SELECT gen_random_uuid(), id, 'Probe 0032', 'unreachable', 300, 'critical', '', 'firing',"
            " now() FROM servers WHERE name = 'probe-0032'"
        )
        _execute(
            "INSERT INTO alert_events (id, alert_id, kind, at) SELECT gen_random_uuid(), a.id, 'fired', now()"
            " FROM alerts a JOIN servers s ON s.id = a.server_id WHERE s.name = 'probe-0032'"
        )
        _execute(
            "INSERT INTO users (id, email, name, password_changed_at)"
            f" VALUES (gen_random_uuid(), '{PROBE_0032}', 'Probe 0032', now())"
        )
        _execute(
            "INSERT INTO agent_sessions (id, user_id, profile_name, backend, model)"
            f" SELECT gen_random_uuid(), id, 'Probe', 'litellm', 'probe-model' FROM users WHERE email = '{PROBE_0032}'"
        )
        _execute(
            "INSERT INTO tool_calls (id, session_id, tool, arguments, risk_class, state)"
            " SELECT gen_random_uuid(), s.id, 'run_command', '{}', 'change', 'pending' FROM agent_sessions s"
            f" JOIN users u ON u.id = s.user_id WHERE u.email = '{PROBE_0032}'"
        )
        _execute(
            "INSERT INTO notification_channels (id, name, kind, secret, hint)"
            " VALUES (gen_random_uuid(), 'Migration probe channel 0032', 'webhook_json', '\\x00', 'probe')"
        )
        _insert_delivery("e.id", "NULL")
        _insert_delivery("NULL", "t.id")
        # One subject each: both, or neither, is refused.
        for event, proposal in (("e.id", "t.id"), ("NULL", "NULL")):
            with pytest.raises(IntegrityError, match="notification_deliveries_one_subject_check"):
                _insert_delivery(event, proposal)
        assert _probe_deliveries() == [(False,), (True,)]

        command.downgrade(_config(), "0031")
        try:
            assert _inbox_tables() == [(False, False, False)]
            # The proposal's delivery goes; the alert's stays.
            assert _probe_deliveries() == [(True,)]
        finally:
            upgrade_to_head()
        assert _inbox_tables() == [(True, True, True)]
        assert _fetch(
            "SELECT proposal_notices FROM notification_channels WHERE name = 'Migration probe channel 0032'"
        ) == [("off",)]
        assert _fetch("SELECT proposal_notices FROM notification_email") == [("off",)]
        assert _fetch("SELECT id, app_url FROM notification_settings") == [(1, None)]
    finally:
        # The channel's deliveries and the server's alerts cascade.
        _execute("DELETE FROM notification_channels WHERE name = 'Migration probe channel 0032'")
        _execute(
            "DELETE FROM tool_calls WHERE session_id IN (SELECT s.id FROM agent_sessions s"
            f" JOIN users u ON u.id = s.user_id WHERE u.email = '{PROBE_0032}')"
        )
        _execute(f"DELETE FROM agent_sessions WHERE user_id IN (SELECT id FROM users WHERE email = '{PROBE_0032}')")
        _execute(f"DELETE FROM users WHERE email = '{PROBE_0032}'")
        _execute("DELETE FROM servers WHERE name = 'probe-0032'")
        _execute("DELETE FROM server_groups WHERE name = 'Migration probe group 0032'")


PROBE_0033 = "probe-0033@example.com"
AUDIT_PAGE_INDEXES = {
    "audit_log_search_idx",
    "audit_log_context_idx",
    "audit_log_actor_id_time_idx",
    "audit_log_on_behalf_of_id_time_idx",
    "audit_log_target_time_idx",
    "audit_log_action_time_idx",
}
SEARCH_TEXT_SIGNATURE = "audit_search_text(text, text, text, text, text, jsonb, jsonb)"


def _audit_page_objects() -> list:
    return _fetch(
        f"SELECT to_regclass('audit_saved_views') IS NOT NULL, to_regprocedure('{SEARCH_TEXT_SIGNATURE}') IS NOT NULL"
    )


def _audit_log_indexes() -> set[str]:
    return {row[0] for row in _fetch("SELECT indexname FROM pg_indexes WHERE tablename = 'audit_log'")}


def test_0033_goes_down_and_up_with_a_saved_view():
    _execute(
        "INSERT INTO users (id, email, name, password_changed_at)"
        f" VALUES (gen_random_uuid(), '{PROBE_0033}', 'Probe 0033', now())"
    )
    try:
        _execute(
            "INSERT INTO audit_saved_views (id, owner_id, name, view, filters)"
            f" SELECT gen_random_uuid(), id, 'Night on web-01', 'timeline', '{{}}' FROM users"
            f" WHERE email = '{PROBE_0033}'"
        )
        assert _audit_page_objects() == [(True, True)]

        command.downgrade(_config(), "0032")
        try:
            assert _audit_page_objects() == [(False, False)]
            assert not AUDIT_PAGE_INDEXES & _audit_log_indexes()
        finally:
            upgrade_to_head()
        assert _audit_page_objects() == [(True, True)]
        assert AUDIT_PAGE_INDEXES <= _audit_log_indexes()
    finally:
        # The person's saved views cascade.
        _execute(f"DELETE FROM users WHERE email = '{PROBE_0033}'")


def test_a_saved_view_is_one_of_the_four_views_under_a_name_unique_without_case():
    _execute(
        "INSERT INTO users (id, email, name, password_changed_at)"
        f" VALUES (gen_random_uuid(), '{PROBE_0033}', 'Probe 0033', now())"
    )

    def insert(name: str, view: str) -> None:
        _execute(
            "INSERT INTO audit_saved_views (id, owner_id, name, view, filters)"
            f" SELECT gen_random_uuid(), id, '{name}', '{view}', '{{}}' FROM users WHERE email = '{PROBE_0033}'"
        )

    try:
        insert("Night", "approvals")
        with pytest.raises(IntegrityError, match="audit_saved_views_owner_id_name_key"):
            insert("NIGHT", "timeline")
        with pytest.raises(IntegrityError, match="audit_saved_views_view_check"):
            insert("Sessions", "sessions")
        with pytest.raises(IntegrityError, match="audit_saved_views_name_check"):
            insert("", "timeline")
        assert _fetch(
            "SELECT v.shared FROM audit_saved_views v JOIN users u ON u.id = v.owner_id"
            f" WHERE u.email = '{PROBE_0033}'"
        ) == [(False,)]
    finally:
        _execute(f"DELETE FROM users WHERE email = '{PROBE_0033}'")


def _export_keys_table() -> list:
    return _fetch("SELECT to_regclass('audit_export_keys') IS NOT NULL")


def test_0034_goes_down_and_up_and_takes_the_export_keys_with_it():
    _execute(
        "INSERT INTO audit_export_keys (id, public_key, sealed)"
        " VALUES (gen_random_uuid(), decode(repeat('ab', 32), 'hex'), '\\x00')"
    )
    opening = (
        "INSERT INTO vault_openings (id, kind, caller) VALUES (gen_random_uuid(), 'audit-export-signature', 'backend')"
    )
    _execute(opening)
    command.downgrade(_config(), "0033")
    try:
        assert _export_keys_table() == [(False,)]
        assert _fetch("SELECT count(*) FROM vault_openings WHERE kind = 'audit-export-signature'") == [(0,)]
        with pytest.raises(IntegrityError, match="vault_openings_kind_check"):
            _execute(opening)
    finally:
        upgrade_to_head()
    assert _export_keys_table() == [(True,)]
    assert _fetch("SELECT count(*) FROM audit_export_keys") == [(0,)]


def test_an_export_key_is_32_bytes():
    with pytest.raises(IntegrityError, match="audit_export_keys_public_key_check"):
        _execute("INSERT INTO audit_export_keys (id, public_key, sealed) VALUES (gen_random_uuid(), '\\x00', '\\x00')")


def _ended_call_rule() -> list:
    return _fetch(
        "SELECT has_column_privilege('megooitadmin_executor', 'tool_calls', 'state', 'SELECT'),"
        " position('The tool call has ended.' in pg_get_functiondef('executions_check_approval'::regproc)) > 0"
    )


def test_0035_goes_down_and_up():
    command.downgrade(_config(), "0034")
    try:
        assert _ended_call_rule() == [(False, False)]
    finally:
        upgrade_to_head()
    assert _ended_call_rule() == [(True, True)]


def test_the_search_text_holds_string_values_not_keys():
    [(found,)] = _fetch(
        "SELECT audit_search_text('a.b', 'ada', NULL, 'web-01', 'why',"
        """ '{"cmd": "df -h", "n": 3}', '{"before": {"x": "old"}}')"""
    )
    assert "df -h" in found
    assert "old" in found
    assert "a.b ada web-01 why" in found
    assert "cmd" not in found
    assert "before" not in found


def _profile_agent_column() -> tuple[list, list]:
    columns = _fetch(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'agent_profiles'"
        " AND column_name IN ('agent', 'launch_command')"
    )
    grants = _fetch(
        "SELECT column_name FROM information_schema.column_privileges WHERE table_name = 'agent_profiles'"
        " AND grantee = 'megooitadmin_agent' AND privilege_type = 'SELECT'"
        " AND column_name IN ('agent', 'launch_command')"
    )
    return columns, grants


def test_0038_goes_down_and_up_and_the_workers_grant_follows():
    assert _profile_agent_column() == ([("agent",)], [("agent",)])
    command.downgrade(_config(), "0037")
    try:
        assert _profile_agent_column() == ([("launch_command",)], [("launch_command",)])
    finally:
        upgrade_to_head()
    assert _profile_agent_column() == ([("agent",)], [("agent",)])


def _kb_tables() -> list:
    return _fetch(
        "SELECT to_regclass('kb_entries') IS NOT NULL, to_regclass('kb_versions') IS NOT NULL,"
        " to_regclass('kb_entry_servers') IS NOT NULL"
    )


def test_0039_goes_down_and_up_and_takes_the_knowledge_base_with_it():
    assert _kb_tables() == [(True, True, True)]
    opening = "INSERT INTO vault_openings (id, kind, caller) VALUES (gen_random_uuid(), 'group-redaction', 'backend')"
    _execute(opening)
    command.downgrade(_config(), "0038")
    try:
        assert _kb_tables() == [(False, False, False)]
        assert _fetch("SELECT count(*) FROM vault_openings WHERE kind = 'group-redaction'") == [(0,)]
        with pytest.raises(IntegrityError, match="vault_openings_kind_check"):
            _execute(opening)
    finally:
        upgrade_to_head()
    assert _kb_tables() == [(True, True, True)]


def test_0040_goes_down_and_up_and_fills_the_search_of_existing_entries():
    def columns() -> set[tuple[str, str]]:
        return {
            tuple(row)
            for row in _fetch(
                "SELECT column_name, udt_name FROM information_schema.columns WHERE table_name = 'kb_entries'"
                " AND column_name IN ('embedding', 'search')"
            )
        }

    tables = "SELECT to_regclass('kb_passages') IS NOT NULL, to_regclass('embedding_model') IS NOT NULL"
    opening = "INSERT INTO vault_openings (id, kind, caller) VALUES (gen_random_uuid(), 'embedding-key', 'gateway')"
    entry = "00000000-0000-0000-0000-000000000040"
    _execute(opening)
    command.downgrade(_config(), "0039")
    try:
        assert columns() == {("embedding", "vector")}
        assert _fetch(tables) == [(False, False)]
        assert _fetch("SELECT count(*) FROM vault_openings WHERE kind = 'embedding-key'") == [(0,)]
        _execute(
            "INSERT INTO kb_entries (id, type, title, tags, current_version, state)"
            f" VALUES ('{entry}', 'runbook', 'Listener down', '{{oracle}}', 1, 'verified')"
        )
        _execute(
            "INSERT INTO kb_versions (entry_id, number, title, body, tags, servers, author_type, author_name)"
            f" VALUES ('{entry}', 1, 'Listener down', 'It says ORA-12541.', '{{oracle}}', '[]', 'human', 'Ada')"
        )
    finally:
        upgrade_to_head()
    try:
        assert columns() == {("search", "tsvector")}
        assert _fetch(tables) == [(True, True)]
        for phrase in ("ora 12541", "oracle", "listener down"):
            matches = f"search @@ phraseto_tsquery('simple', '{phrase}')"
            assert _fetch(f"SELECT {matches} FROM kb_entries WHERE id = '{entry}'") == [(True,)], phrase
        assert _fetch("SELECT enabled, model, generation FROM embedding_model") == [(False, None, 1)]
    finally:
        _execute(f"DELETE FROM kb_entries WHERE id = '{entry}'")


def _loop_tables() -> list:
    return _fetch(
        "SELECT to_regclass('agent_write_ups') IS NOT NULL, to_regclass('kb_entry_commands') IS NOT NULL,"
        " to_regclass('kb_worked') IS NOT NULL, to_regclass('kb_facts') IS NOT NULL"
    )


def test_0041_goes_down_and_up_and_marks_the_ended_sessions():
    person = "00000000-0000-0000-0000-000000000041"
    ended, still_open = "00000000-0000-0000-0041-000000000001", "00000000-0000-0000-0041-000000000002"
    platform_only, noted_since = "00000000-0000-0000-0041-000000000003", "00000000-0000-0000-0041-000000000004"
    entries = f"'{platform_only}', '{noted_since}'"

    def add_version(entry: str, number: int, body: str, author_type: str) -> None:
        _execute(
            "INSERT INTO kb_versions (entry_id, number, title, body, tags, servers, author_type, author_name)"
            f" VALUES ('{entry}', {number}, 'web-01', '{body}', '{{}}', '[]', '{author_type}', 'Probe 0041')"
        )

    assert _loop_tables() == [(True, True, True, True)]
    command.downgrade(_config(), "0040")
    try:
        assert _loop_tables() == [(False, False, False, False)]
        _execute(
            "INSERT INTO users (id, email, name, password_changed_at)"
            f" VALUES ('{person}', 'probe-0041@example.com', 'Probe 0041', now())"
        )
        _execute(
            "INSERT INTO agent_sessions (id, user_id, profile_name, backend, model, ended_at) VALUES"
            f" ('{ended}', '{person}', 'Probe', 'litellm', 'openai/gpt-4o-mini', now()),"
            f" ('{still_open}', '{person}', 'Probe', 'litellm', 'openai/gpt-4o-mini', NULL)"
        )
    finally:
        upgrade_to_head()
    try:
        assert _loop_tables() == [(True, True, True, True)]
        states = f"SELECT summary_state FROM agent_sessions WHERE user_id = '{person}' ORDER BY id"
        assert _fetch(states) == [("none",), ("due",)]

        _execute(
            "INSERT INTO kb_entries (id, type, title, current_version, state) VALUES"
            f" ('{platform_only}', 'server_profile', 'web-01', 1, 'platform'),"
            f" ('{noted_since}', 'server_profile', 'web-01', 2, 'verified')"
        )
        add_version(platform_only, 1, "", "platform")
        add_version(noted_since, 1, "", "platform")
        with pytest.raises(IntegrityError, match="kb_versions_body_check"):
            add_version(noted_since, 2, "", "human")
        add_version(noted_since, 2, "It runs the shop.", "human")

        command.downgrade(_config(), "0040")
        try:
            # What only the platform wrote is gone; what a person wrote since stays.
            assert [str(row[0]) for row in _fetch(f"SELECT id FROM kb_entries WHERE id IN ({entries})")] == [
                noted_since
            ]
            assert _fetch(f"SELECT number, author_type FROM kb_versions WHERE entry_id IN ({entries})") == [
                (2, "human")
            ]
        finally:
            upgrade_to_head()
    finally:
        _execute(f"DELETE FROM kb_entries WHERE id IN ({entries})")
        _execute(f"DELETE FROM agent_sessions WHERE user_id = '{person}'")
        _execute(f"DELETE FROM users WHERE id = '{person}'")


def _search_objects() -> list:
    return _fetch(
        "SELECT to_regclass('search_outbox') IS NOT NULL, to_regclass('search_indexes') IS NOT NULL,"
        " to_regclass('search_rebuilds') IS NOT NULL,"
        " EXISTS (SELECT FROM pg_roles WHERE rolname = 'megooitadmin_indexer'),"
        " (SELECT pg_get_constraintdef(oid) LIKE '%indexer%' FROM pg_constraint"
        " WHERE conname = 'vault_openings_caller_check')"
    )


def test_0042_goes_down_and_up_and_takes_the_indexers_openings_with_it():
    _execute("INSERT INTO vault_openings (id, kind, caller) VALUES (gen_random_uuid(), 'vault-redaction', 'indexer')")
    command.downgrade(_config(), "0041")
    try:
        assert _search_objects() == [(False, False, False, False, False)]
        assert _fetch("SELECT count(*) FROM vault_openings WHERE caller = 'indexer'") == [(0,)]
    finally:
        upgrade_to_head()
    assert _search_objects() == [(True, True, True, True, True)]


@pytest.mark.parametrize(
    "insert",
    [
        "INSERT INTO search_outbox (entity, entity_id) VALUES ('playbook', 'x')",
        "INSERT INTO search_rebuilds (asked_by, reason, indexes) VALUES ('probe', 'boredom', '{kb}')",
        "INSERT INTO search_rebuilds (asked_by, reason, indexes) VALUES ('probe', 'command', '{}')",
        "INSERT INTO search_rebuilds (asked_by, reason, indexes, state) VALUES ('probe', 'command', '{kb}', 'lost')",
    ],
    ids=["entity", "reason", "no-index", "state"],
)
def test_the_search_tables_refuse_an_unknown_entity_reason_or_state_and_a_rebuild_of_nothing(insert: str):
    with pytest.raises(IntegrityError):
        _execute(insert)


def test_the_models_match_the_migrations():
    command.check(_config())
