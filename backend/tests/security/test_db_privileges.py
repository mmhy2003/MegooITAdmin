"""The API role megooitadmin_api, the collector role megooitadmin_collector, the logs role megooitadmin_logs, the
executor role megooitadmin_executor, the agent worker's role megooitadmin_agent, the gateway's role
megooitadmin_gateway, the model relay's role megooitadmin_relay and the indexer's role megooitadmin_indexer have only
the grants declared here.
A migration that creates a table grants the API role what the table needs, and adds the table to API_GRANTS (an empty
set keeps a table closed on purpose)."""

import pytest
from conftest import owner_session
from gateway_helpers import make_agent_session, make_person
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

import app.models  # noqa: F401  (registers every table on Base.metadata)
from app.core.db import Base
from app.core.db_roles import AGENT_ROLE, API_ROLE, EXECUTOR_ROLE, GATEWAY_ROLE, INDEXER_ROLE, LOGS_ROLE

pytestmark = pytest.mark.usefixtures("database_at_head")

INSUFFICIENT_PRIVILEGE = "42501"
API_GRANTS: dict[str, frozenset[str]] = {
    "audit_log": frozenset({"SELECT", "INSERT"}),
    "audit_chain_head": frozenset({"SELECT", "UPDATE"}),
    "users": frozenset({"SELECT", "INSERT", "UPDATE"}),
    "auth_sessions": frozenset({"SELECT", "INSERT", "UPDATE", "DELETE"}),
    "recovery_codes": frozenset({"SELECT", "INSERT", "UPDATE", "DELETE"}),
    "auth_setup": frozenset({"SELECT", "INSERT", "UPDATE", "DELETE"}),
    "roles": frozenset({"SELECT"}),
    "server_groups": frozenset({"SELECT", "INSERT", "UPDATE", "DELETE"}),
    "role_grants": frozenset({"SELECT", "INSERT", "UPDATE", "DELETE"}),
    "user_invites": frozenset({"SELECT", "INSERT", "UPDATE", "DELETE"}),
    "servers": frozenset({"SELECT", "INSERT", "UPDATE", "DELETE"}),
    "server_tags": frozenset({"SELECT", "INSERT", "UPDATE", "DELETE"}),
    # The backend only reads metrics. The collector's role writes them (MITA-26).
    "metrics": frozenset({"SELECT"}),
    "metrics_1m": frozenset({"SELECT"}),
    "metrics_1h": frozenset({"SELECT"}),
    # Written by the collector, read by the server API.
    "server_status": frozenset({"SELECT"}),
    "server_checks": frozenset({"SELECT"}),
    "containers": frozenset({"SELECT"}),
    # The Owner manages the rules. The collector writes alerts and their events; the sender marks an event dispatched.
    "alert_rules": frozenset({"SELECT", "INSERT", "UPDATE", "DELETE"}),
    "alerts": frozenset({"SELECT"}),
    "alert_events": frozenset({"SELECT"}),
    "notification_channels": frozenset({"SELECT", "INSERT", "UPDATE", "DELETE"}),
    "notification_email": frozenset({"SELECT", "UPDATE"}),
    # The Owner sets up the decision model, and changes it in place; the migration inserts its one row.
    "decision_model": frozenset({"SELECT", "UPDATE"}),
    # And the embedding model likewise.
    "embedding_model": frozenset({"SELECT", "UPDATE"}),
    "notification_deliveries": frozenset({"SELECT", "INSERT", "UPDATE", "DELETE"}),
    # The Owner and a group's Admins add and remove patterns; a pattern is never changed in place.
    "log_file_allowlist": frozenset({"SELECT", "INSERT", "DELETE"}),
    # A person saves, replaces and deletes their own views; the Owner any shared one.
    "log_views": frozenset({"SELECT", "INSERT", "UPDATE", "DELETE"}),
    "audit_saved_views": frozenset({"SELECT", "INSERT", "UPDATE", "DELETE"}),
    # A terminal session is opened and later closed in place; the rows are kept as the record.
    "remote_sessions": frozenset({"SELECT", "INSERT", "UPDATE"}),
    # A verified code is stored per sign-in and group, and refreshed in place; it goes with its sign-in.
    "session_verifications": frozenset({"SELECT", "INSERT", "UPDATE"}),
    # The pieces of a recording are written while its session runs and deleted by retention.
    "session_recording_chunks": frozenset({"SELECT", "INSERT", "DELETE"}),
    # The Owner and a group's Admins add, change and remove a server's desktop accounts.
    "server_desktop_accounts": frozenset({"SELECT", "INSERT", "UPDATE", "DELETE"}),
    # The Owner and a group's Admins add and remove protected process names; a name is never changed in place.
    "protected_process_names": frozenset({"SELECT", "INSERT", "DELETE"}),
    # The Owner and a group's Admins add, change and delete secrets; a value is sealed, never read back.
    "secrets": frozenset({"SELECT", "INSERT", "DELETE"}),
    "secret_values": frozenset({"INSERT"}),
    "secret_grants": frozenset({"SELECT", "INSERT", "DELETE"}),
    # The usage log is written by the executor; the API only shows it.
    "secret_usage": frozenset({"SELECT"}),
    # The API seals with the active public half; only the executor registers a key.
    "vault_keys": frozenset({"SELECT"}),
    # The API shows the platform's public key and never selects its sealed half; the executor records each opening.
    "platform_ssh_keys": frozenset(),
    "vault_openings": frozenset({"SELECT"}),
    # The API shows the export signing key's public half and never selects its sealed half.
    "audit_export_keys": frozenset(),
    # The Owner and the Admins add, change and delete agent profiles.
    "agent_profiles": frozenset({"SELECT", "INSERT", "UPDATE", "DELETE"}),
    # The Owner ticks and unticks the profiles a group on "Only these" allows; a tick is never changed in place.
    "server_group_agent_profiles": frozenset({"SELECT", "INSERT", "DELETE"}),
    # A person starts a conversation, renames and ends it; it is kept as the record.
    "agent_sessions": frozenset({"SELECT", "INSERT"}),
    # A person's messages are added to the transcript, which is never changed in place.
    "agent_messages": frozenset({"SELECT", "INSERT"}),
    # The gateway writes tool calls; the API only shows them.
    "tool_calls": frozenset({"SELECT"}),
    # A person decides an approval in place, or edits its command into a new one that replaces it. The API shows the
    # executions and never makes one.
    "approvals": frozenset({"SELECT", "INSERT"}),
    "executions": frozenset({"SELECT"}),
    # An allowlist entry is added and removed by a person, and kept as the record.
    "command_allowlist": frozenset({"SELECT", "INSERT"}),
    # The sender marks a proposal once its notices are queued, and prunes old marks.
    "proposal_dispatches": frozenset({"SELECT", "INSERT", "DELETE"}),
    # The first look of a person at a waiting proposal, kept as the record.
    "proposal_views": frozenset({"SELECT", "INSERT"}),
    # The Owner sets the App address in place; the migration inserts its one row.
    "notification_settings": frozenset({"SELECT", "UPDATE"}),
    # The relay writes an agent session's usage count; the API reads the totals from the transcript.
    "agent_session_usage": frozenset(),
    # The Owner and a group's Admins create, change and delete knowledge base entries; versions and links go with them.
    "kb_entries": frozenset({"SELECT", "INSERT", "UPDATE", "DELETE"}),
    # An entry's linked servers are replaced by deleting and inserting rows, never changed in place.
    "kb_entry_servers": frozenset({"SELECT", "INSERT", "DELETE"}),
    # A version's content is never changed: only its verification is set in place.
    "kb_versions": frozenset({"SELECT", "INSERT"}),
    # The gateway writes an entry's passages; the API counts the entries that are ready.
    "kb_passages": frozenset({"SELECT"}),
    # The worker writes the write-ups; the gateway links commands and records what worked. The API only shows them.
    "agent_write_ups": frozenset({"SELECT"}),
    "kb_entry_commands": frozenset({"SELECT"}),
    "kb_worked": frozenset({"SELECT"}),
    # The backend's loop fills in and refreshes a server's facts, and removes those of a server that moved.
    "kb_facts": frozenset({"SELECT", "INSERT", "UPDATE", "DELETE"}),
    # Triggers note each change for the indexer, which alone reads the notes and keeps the state of its indexes.
    "search_outbox": frozenset(),
    "search_indexes": frozenset(),
    # make reindex asks for a rebuild and shows how it goes; only the indexer changes one.
    "search_rebuilds": frozenset({"SELECT", "INSERT"}),
}
# An approval's decision is set in place, never what it asks to run.
DECISION_COLUMNS = (
    "state",
    "approver_id",
    "approved_at",
    "second_approver_id",
    "second_approved_at",
    "second_factor_at",
    "rejected_by_id",
    "reason",
    "decided_at",
    "expires_at",
)
# An execution's result is recorded in place, never what it ran.
RESULT_COLUMNS = (
    "finished_at",
    "exit_status",
    "timed_out",
    "error",
    "output",
    "output_bytes",
    "truncated",
    "duration_ms",
    "shell",
)
# The sender claims an event FOR UPDATE and sets its dispatched_at, and changes nothing else of it.
# A secret's fields are changed in place, never its id or group. A value is replaced in place (an upsert on its
# secret_id), and the API never selects the encrypted columns.
API_COLUMN_GRANTS = (
    {("alert_events", "dispatched_at", "UPDATE")}
    | {
        # A secret's name and type are fixed after creation (0022).
        ("secrets", column, "UPDATE")
        for column in ("description", "env_var", "rotate_by", "value_set_at", "updated_at")
    }
    | {("secret_values", "secret_id", "SELECT")}
    | {("secret_values", column, "UPDATE") for column in ("vault_key_id", "wrapped_key", "ciphertext")}
    | {("platform_ssh_keys", column, "SELECT") for column in ("id", "public_key", "origin", "created_at", "purpose")}
    | {("audit_export_keys", column, "SELECT") for column in ("id", "public_key", "created_at")}
    # A conversation is renamed and ended in place, and its summary's state set, nothing else of it.
    | {("agent_sessions", column, "UPDATE") for column in ("title", "ended_at", "summary_state")}
    | {("approvals", column, "UPDATE") for column in DECISION_COLUMNS}
    # An allowlist entry is removed in place, nothing else of it.
    | {("command_allowlist", column, "UPDATE") for column in ("removed_at", "removed_by_id")}
    # An Admin verifies a version in place, and changes nothing else of it.
    | {("kb_versions", column, "UPDATE") for column in ("verified_at", "verified_by_id", "verified_by_name")}
)
COLLECTOR_ROLE = "megooitadmin_collector"
# The collector writes samples, its state table, the check results and the containers it finds, and flags a changed host key with its audit event.
COLLECTOR_GRANTS: dict[str, frozenset[str]] = {
    "metrics": frozenset({"INSERT"}),
    "servers": frozenset({"SELECT"}),
    "server_status": frozenset({"SELECT", "INSERT", "UPDATE"}),
    "audit_log": frozenset({"INSERT"}),
    "audit_chain_head": frozenset({"SELECT", "UPDATE"}),
    "server_checks": frozenset({"SELECT", "INSERT", "UPDATE"}),
    # Docker no longer lists a removed container: its row goes at the next check.
    "containers": frozenset({"SELECT", "INSERT", "UPDATE", "DELETE"}),
    # It evaluates the rules, and writes alerts with their events. It never sees the channel tables.
    "alert_rules": frozenset({"SELECT"}),
    "alerts": frozenset({"SELECT", "INSERT", "UPDATE"}),
    "alert_events": frozenset({"INSERT"}),
}
COLLECTOR_COLUMN_GRANTS = {
    ("servers", column, "UPDATE") for column in ("host_key_changed_at", "host_key_offered", "host_key_offered_at")
}
# The logs worker checks each request against servers, containers and the allowlist, and flags a changed host key with
# its audit event. It writes nothing else: log lines are never stored.
LOGS_GRANTS: dict[str, frozenset[str]] = {
    "servers": frozenset({"SELECT"}),
    "containers": frozenset({"SELECT"}),
    "log_file_allowlist": frozenset({"SELECT"}),
    # The process feed marks the rows of a group's protected names.
    "protected_process_names": frozenset({"SELECT"}),
    "audit_log": frozenset({"INSERT"}),
    "audit_chain_head": frozenset({"SELECT", "UPDATE"}),
}
LOGS_COLUMN_GRANTS = {
    ("servers", column, "UPDATE") for column in ("host_key_changed_at", "host_key_offered", "host_key_offered_at")
}
# The executor is the only role that selects the encrypted columns. It logs each use, registers the master key's
# public half with its audit event, reads the server it runs a command on and flags a changed host key, reads the
# approval or allowlist entry its execution names and records the execution, and reads nothing else.
EXECUTOR_GRANTS: dict[str, frozenset[str]] = {
    "servers": frozenset({"SELECT"}),
    "secrets": frozenset({"SELECT"}),
    "secret_values": frozenset({"SELECT"}),
    "secret_grants": frozenset({"SELECT"}),
    "secret_usage": frozenset({"INSERT"}),
    "vault_keys": frozenset({"SELECT", "INSERT"}),
    "audit_log": frozenset({"INSERT"}),
    "audit_chain_head": frozenset({"SELECT", "UPDATE"}),
    # It makes or takes over the platform's SSH key, and deletes it again when a takeover's proof fails (MITA-44).
    "platform_ssh_keys": frozenset({"SELECT", "INSERT", "DELETE"}),
    "vault_openings": frozenset({"INSERT"}),
    # It makes the audit export signing key at its start, and signs export manifests with it (MITA-52).
    "audit_export_keys": frozenset({"SELECT", "INSERT"}),
    "approvals": frozenset({"SELECT"}),
    "executions": frozenset({"SELECT", "INSERT"}),
    "command_allowlist": frozenset({"SELECT"}),
}
# Behind the vault door it reads each sealed blob by its row's ID, and nothing else of those rows.
EXECUTOR_COLUMN_GRANTS = (
    {("servers", column, "UPDATE") for column in ("host_key_changed_at", "host_key_offered", "host_key_offered_at")}
    | {("server_desktop_accounts", column, "SELECT") for column in ("id", "password")}
    | {("notification_channels", column, "SELECT") for column in ("id", "secret")}
    | {("notification_email", column, "SELECT") for column in ("id", "password")}
    | {("decision_model", column, "SELECT") for column in ("id", "api_key")}
    | {("embedding_model", column, "SELECT") for column in ("id", "api_key")}
    | {("remote_sessions", column, "SELECT") for column in ("id", "recording_key")}
    | {("users", column, "SELECT") for column in ("id", "totp_secret", "totp_pending_secret")}
    | {("executions", column, "UPDATE") for column in RESULT_COLUMNS}
    # Its execution events name who asked: the tool call's session and that session's person, read by itself. The
    # executions trigger reads the tool call's state as the inserting role.
    | {("tool_calls", column, "SELECT") for column in ("id", "session_id", "state")}
    | {("agent_sessions", column, "SELECT") for column in ("id", "user_id", "profile_name", "model")}
    | {("users", "name", "SELECT")}
    # It opens an agent profile's provider key for the worker.
    | {("agent_profiles", column, "SELECT") for column in ("id", "api_key")}
    # A group redaction answers 404 for a group that does not exist.
    | {("server_groups", "id", "SELECT")}
)
# The agent worker reads its profile, renames and ends its conversation, and writes the transcript with its audit
# events. It reads an ACP session's usage count for the budget, records its write-ups, and writes no tool call, no
# approval and no knowledge base entry.
AGENT_GRANTS: dict[str, frozenset[str]] = {
    "agent_sessions": frozenset({"SELECT"}),
    "agent_messages": frozenset({"SELECT", "INSERT"}),
    "audit_log": frozenset({"INSERT"}),
    "audit_chain_head": frozenset({"SELECT", "UPDATE"}),
    "agent_session_usage": frozenset({"SELECT"}),
    "agent_write_ups": frozenset({"SELECT", "INSERT", "UPDATE"}),
}
# Of a profile, the worker reads everything but the sealed provider key, which it opens through the vault door. Of a
# person, it reads their name and whether they are disabled. Of a tool call, it reads what it links an ACP session's
# transcript rows by, and its risk class and end to know which sessions changed something, never the gateway's detail.
AGENT_COLUMN_GRANTS = (
    {("agent_sessions", column, "UPDATE") for column in ("title", "ended_at")}
    | {
        ("agent_profiles", column, "SELECT")
        for column in (
            "id",
            "name",
            "backend",
            "model",
            "api_base",
            "key_changed_at",
            "system_instructions",
            "timeout_seconds",
            "max_commands",
            "token_budget",
            "updated_at",
            "agent",
        )
    }
    | {("users", column, "SELECT") for column in ("id", "name", "disabled_at")}
    | {
        ("tool_calls", column, "SELECT")
        for column in ("id", "session_id", "tool", "arguments", "state", "created_at", "risk_class", "finished_at")
    }
)
# The gateway records each tool call with its risk class, and never reads a transcript.
GATEWAY_GRANTS: dict[str, frozenset[str]] = {
    "agent_sessions": frozenset({"SELECT"}),
    "tool_calls": frozenset({"SELECT", "INSERT"}),
    # It asks for an approval of each command a tool call would run, and checks the allowlist; it decides none.
    "approvals": frozenset({"SELECT", "INSERT"}),
    "command_allowlist": frozenset({"SELECT"}),
    # The gateway reads the inventory and the metrics for its read tools, and the person's roles to limit them.
    "servers": frozenset({"SELECT"}),
    "server_groups": frozenset({"SELECT"}),
    "server_tags": frozenset({"SELECT"}),
    "server_status": frozenset({"SELECT"}),
    "metrics": frozenset({"SELECT"}),
    "metrics_1m": frozenset({"SELECT"}),
    "metrics_1h": frozenset({"SELECT"}),
    "role_grants": frozenset({"SELECT"}),
    # It checks a group's rule for the session's agent profile.
    "server_group_agent_profiles": frozenset({"SELECT"}),
    # The gateway reads secrets' names for list_secrets and where each is allowed for the secret check; never a value.
    "secrets": frozenset({"SELECT"}),
    "secret_grants": frozenset({"SELECT"}),
    # read_logs checks the group's log file allowlist.
    "log_file_allowlist": frozenset({"SELECT"}),
    # An agent reads, adds and changes knowledge base entries, and never deletes or verifies one.
    "kb_entries": frozenset({"SELECT", "INSERT", "UPDATE"}),
    "kb_versions": frozenset({"SELECT", "INSERT"}),
    "kb_entry_servers": frozenset({"SELECT", "INSERT", "DELETE"}),
    # It replaces an entry's passages when they are not of its current version and embedding model.
    "kb_passages": frozenset({"SELECT", "INSERT", "DELETE"}),
    # It links the commands that ran to a resolution and records that one worked, and never takes either back.
    "kb_entry_commands": frozenset({"SELECT", "INSERT"}),
    "kb_worked": frozenset({"SELECT", "INSERT"}),
    "kb_facts": frozenset({"SELECT"}),
    # It audits each tool call, as the collector and the executor do.
    "audit_log": frozenset({"INSERT"}),
    "audit_chain_head": frozenset({"SELECT", "UPDATE"}),
}
# A tool call's outcome is set in place, never its tool, arguments or risk class. Of a person, the gateway reads their
# name, role and whether they are disabled, never a hash or an authenticator's secret. Of the decision and embedding
# models, it reads the settings and never the sealed key, which it opens through the vault door; of the embedding
# model it also records the last failure and the next try. For an ACP session's command limit it reads when each
# message of a transcript came and whose it was, never its content, and the profile's limit. Of an execution it reads
# where and when it ran and how it ended, never the command or its output; of a write-up, whether one is running.
GATEWAY_COLUMN_GRANTS = (
    {("tool_calls", column, "UPDATE") for column in ("state", "detail", "finished_at")}
    | {("users", column, "SELECT") for column in ("id", "name", "platform_role", "disabled_at")}
    | {("decision_model", column, "SELECT") for column in ("id", "enabled", "model", "api_base", "updated_at")}
    | {
        ("embedding_model", column, "SELECT")
        for column in (
            "id",
            "enabled",
            "model",
            "api_base",
            "key_changed_at",
            "updated_at",
            "generation",
            "last_failure",
            "last_failure_at",
            "retry_at",
        )
    }
    | {("embedding_model", column, "UPDATE") for column in ("last_failure", "last_failure_at", "retry_at")}
    | {("agent_messages", column, "SELECT") for column in ("session_id", "role", "created_at")}
    | {("agent_profiles", column, "SELECT") for column in ("id", "max_commands")}
    | {
        ("executions", column, "SELECT")
        for column in ("id", "tool_call_id", "server_id", "exit_status", "error", "started_at", "finished_at")
    }
    | {("agent_write_ups", column, "SELECT") for column in ("session_id", "state")}
)
RELAY_ROLE = "megooitadmin_relay"
# The model relay audits each refusal, as the gateway does, and reads only what it serves a session by: whether the
# session is open, whether its person is disabled, and its profile's API base and whether a key is saved. It opens the
# key through the vault door, and never reads a transcript. It adds each answer's tokens to the session's usage count
# and reads the profile's token budget. It reads whether a write-up runs, which it still serves on an ended session.
RELAY_GRANTS: dict[str, frozenset[str]] = {
    "audit_log": frozenset({"INSERT"}),
    "audit_chain_head": frozenset({"SELECT", "UPDATE"}),
    "agent_session_usage": frozenset({"SELECT", "INSERT", "UPDATE"}),
}
RELAY_COLUMN_GRANTS = (
    {("agent_sessions", column, "SELECT") for column in ("id", "user_id", "agent_profile_id", "ended_at")}
    | {("agent_profiles", column, "SELECT") for column in ("id", "api_base", "key_changed_at", "token_budget")}
    | {("users", column, "SELECT") for column in ("id", "disabled_at")}
    | {("agent_write_ups", column, "SELECT") for column in ("session_id", "state")}
)
# The indexer works through the outbox, keeps the state of its indexes and rebuilds, and audits each rebuild.
INDEXER_GRANTS: dict[str, frozenset[str]] = {
    "search_outbox": frozenset({"SELECT", "INSERT", "UPDATE", "DELETE"}),
    "search_indexes": frozenset({"SELECT", "INSERT", "UPDATE"}),
    "search_rebuilds": frozenset({"SELECT", "INSERT", "UPDATE"}),
    "audit_log": frozenset({"INSERT"}),
    "audit_chain_head": frozenset({"SELECT", "UPDATE"}),
}
# Of what it indexes it reads only the columns a document needs: never a secret's value, a password hash, an
# authenticator's secret or the output of a command.
INDEXER_READS: dict[str, tuple[str, ...]] = {
    "server_groups": ("id", "name", "description", "created_at"),
    "servers": ("id", "server_group_id", "name", "address", "os", "role", "updated_at"),
    "server_tags": ("server_id", "tag"),
    "kb_entries": (
        "id",
        "server_group_id",
        "type",
        "title",
        "tags",
        "current_version",
        "reader_user_id",
        "updated_at",
    ),
    "kb_versions": ("entry_id", "number", "body"),
    "kb_entry_servers": ("entry_id", "server_id"),
    "agent_sessions": ("id", "user_id", "title", "started_at", "ended_at"),
    "agent_messages": ("session_id", "seq", "role", "content"),
    "tool_calls": ("id", "session_id", "arguments", "state", "detail", "created_at"),
    "approvals": (
        "id",
        "tool_call_id",
        "step",
        "server_id",
        "server_name",
        "command",
        "secret_names",
        "kind",
        "state",
        "reason",
        "created_at",
        "decided_at",
    ),
    "remote_sessions": (
        "id",
        "user_id",
        "server_name",
        "server_group_id",
        "account",
        "reason",
        "started_at",
        "ended_at",
    ),
    "secrets": ("id", "server_group_id", "name", "description", "type", "env_var", "value_set_at", "updated_at"),
    "users": ("id", "name", "email", "platform_role", "disabled_at", "created_at"),
    "role_grants": ("user_id", "role"),
    "audit_log": (
        "seq",
        "time",
        "actor_type",
        "actor_id",
        "actor_name",
        "on_behalf_of_id",
        "on_behalf_of_name",
        "action",
        "target_type",
        "target_id",
        "target_name",
        "context",
        "reason",
        "change",
        "result",
        "result_detail",
    ),
}
INDEXER_COLUMN_GRANTS = {(table, column, "SELECT") for table, columns in INDEXER_READS.items() for column in columns}
ROLE_OID = "(SELECT oid FROM pg_roles WHERE rolname = :role)"
TABLE_GRANTS_SQL = (
    "SELECT c.relname, a.privilege_type FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
    f" CROSS JOIN LATERAL aclexplode(c.relacl) a WHERE n.nspname = 'public' AND a.grantee = {ROLE_OID}"
)
COLUMN_GRANTS_SQL = (
    "SELECT c.relname, a.attname, x.privilege_type FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid"
    " JOIN pg_namespace n ON n.oid = c.relnamespace CROSS JOIN LATERAL aclexplode(a.attacl) x"
    f" WHERE n.nspname = 'public' AND x.grantee = {ROLE_OID}"
)


async def _rows(sql: str, role: str = API_ROLE) -> list:
    async with owner_session() as session:
        return (await session.execute(text(sql), {"role": role})).all()


def _by_table(rows: list) -> dict[str, set[str]]:
    actual: dict[str, set[str]] = {}
    for table, privilege in rows:
        actual.setdefault(table, set()).add(privilege)
    return actual


async def test_the_api_role_is_not_a_superuser_and_cannot_create_roles_or_databases():
    rows = await _rows(
        "SELECT rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls FROM pg_roles WHERE rolname = :role"
    )
    assert rows == [(False, False, False, False, False)]


async def test_the_api_role_owns_no_relation():
    assert await _rows(f"SELECT relname FROM pg_class WHERE relowner = {ROLE_OID}") == []


async def test_the_api_role_cannot_create_a_table_in_public():
    async with owner_session() as session:
        await session.execute(text(f"SET LOCAL ROLE {API_ROLE}"))
        with pytest.raises(DBAPIError) as exc:
            await session.execute(text("CREATE TABLE api_role_probe (id int)"))
        await session.rollback()
    assert exc.value.orig.sqlstate == INSUFFICIENT_PRIVILEGE


async def test_the_api_role_cannot_insert_a_metric():
    async with owner_session() as session:
        await session.execute(text(f"SET LOCAL ROLE {API_ROLE}"))
        with pytest.raises(DBAPIError) as exc:
            await session.execute(
                text(
                    "INSERT INTO metrics (time, server_id, metric, value)"
                    " VALUES (now(), gen_random_uuid(), 'cpu.used_percent', 1)"
                )
            )
        await session.rollback()
    assert exc.value.orig.sqlstate == INSUFFICIENT_PRIVILEGE


async def test_the_api_roles_table_grants_are_the_declared_ones():
    actual = _by_table(await _rows(TABLE_GRANTS_SQL))
    assert actual == {t: set(p) for t, p in API_GRANTS.items() if p}, (
        f"{API_ROLE}'s grants differ from API_GRANTS: grant what a table needs in the migration that creates it, "
        "and declare it in API_GRANTS"
    )


def test_every_table_of_the_models_is_declared():
    missing = sorted(set(Base.metadata.tables) - set(API_GRANTS))
    assert missing == [], (
        f"{', '.join(missing)}: add the grant for {API_ROLE} to the table's migration, "
        "and the table to API_GRANTS in tests/security/test_db_privileges.py"
    )


async def test_the_collector_role_is_not_a_superuser_and_owns_nothing():
    rows = await _rows(
        "SELECT rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls FROM pg_roles WHERE rolname = :role",
        COLLECTOR_ROLE,
    )
    assert rows == [(False, False, False, False, False)]
    assert await _rows(f"SELECT relname FROM pg_class WHERE relowner = {ROLE_OID}", COLLECTOR_ROLE) == []


async def test_the_collector_roles_table_grants_are_the_declared_ones():
    actual = _by_table(await _rows(TABLE_GRANTS_SQL, COLLECTOR_ROLE))
    assert actual == {t: set(p) for t, p in COLLECTOR_GRANTS.items()}, (
        f"{COLLECTOR_ROLE}'s grants differ from COLLECTOR_GRANTS: grant only what the collector needs"
    )


async def test_the_column_grants_are_the_declared_ones():
    assert set(await _rows(COLUMN_GRANTS_SQL, COLLECTOR_ROLE)) == COLLECTOR_COLUMN_GRANTS
    assert set(await _rows(COLUMN_GRANTS_SQL, LOGS_ROLE)) == LOGS_COLUMN_GRANTS
    assert set(await _rows(COLUMN_GRANTS_SQL)) == API_COLUMN_GRANTS
    assert set(await _rows(COLUMN_GRANTS_SQL, EXECUTOR_ROLE)) == EXECUTOR_COLUMN_GRANTS
    assert set(await _rows(COLUMN_GRANTS_SQL, AGENT_ROLE)) == AGENT_COLUMN_GRANTS
    assert set(await _rows(COLUMN_GRANTS_SQL, GATEWAY_ROLE)) == GATEWAY_COLUMN_GRANTS
    assert set(await _rows(COLUMN_GRANTS_SQL, RELAY_ROLE)) == RELAY_COLUMN_GRANTS
    assert set(await _rows(COLUMN_GRANTS_SQL, INDEXER_ROLE)) == INDEXER_COLUMN_GRANTS


async def test_the_logs_role_is_not_a_superuser_and_owns_nothing():
    rows = await _rows(
        "SELECT rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls FROM pg_roles WHERE rolname = :role",
        LOGS_ROLE,
    )
    assert rows == [(False, False, False, False, False)]
    assert await _rows(f"SELECT relname FROM pg_class WHERE relowner = {ROLE_OID}", LOGS_ROLE) == []


async def test_the_logs_roles_table_grants_are_the_declared_ones():
    actual = _by_table(await _rows(TABLE_GRANTS_SQL, LOGS_ROLE))
    assert actual == {t: set(p) for t, p in LOGS_GRANTS.items()}, (
        f"{LOGS_ROLE}'s grants differ from LOGS_GRANTS: grant only what the logs worker needs"
    )


async def test_the_executor_role_is_not_a_superuser_and_owns_nothing():
    rows = await _rows(
        "SELECT rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls FROM pg_roles WHERE rolname = :role",
        EXECUTOR_ROLE,
    )
    assert rows == [(False, False, False, False, False)]
    assert await _rows(f"SELECT relname FROM pg_class WHERE relowner = {ROLE_OID}", EXECUTOR_ROLE) == []


async def test_the_executor_roles_table_grants_are_the_declared_ones():
    actual = _by_table(await _rows(TABLE_GRANTS_SQL, EXECUTOR_ROLE))
    assert actual == {t: set(p) for t, p in EXECUTOR_GRANTS.items()}, (
        f"{EXECUTOR_ROLE}'s grants differ from EXECUTOR_GRANTS: grant only what the executor needs"
    )


@pytest.mark.parametrize("kind", ["redaction", "audit-export-signature", "group-redaction", "vault-redaction"])
async def test_the_executor_records_a_redaction_or_an_export_signature_and_the_api_cannot(kind: str):
    insert = text(f"INSERT INTO vault_openings (id, kind, caller) VALUES (gen_random_uuid(), '{kind}', 'backend')")
    async with owner_session() as session:
        await session.execute(text(f"SET LOCAL ROLE {EXECUTOR_ROLE}"))
        await session.execute(insert)
        await session.rollback()

    async with owner_session() as session:
        await session.execute(text(f"SET LOCAL ROLE {API_ROLE}"))
        with pytest.raises(DBAPIError) as exc:
            await session.execute(insert)
        await session.rollback()
    assert exc.value.orig.sqlstate == INSUFFICIENT_PRIVILEGE


async def test_the_api_role_cannot_change_a_versions_content():
    async with owner_session() as session:
        await session.execute(text(f"SET LOCAL ROLE {API_ROLE}"))
        with pytest.raises(DBAPIError) as exc:
            await session.execute(text("UPDATE kb_versions SET body = 'x'"))
        await session.rollback()
    assert exc.value.orig.sqlstate == INSUFFICIENT_PRIVILEGE


async def test_the_api_role_cannot_read_a_sealed_export_key():
    async with owner_session() as session:
        await session.execute(text(f"SET LOCAL ROLE {API_ROLE}"))
        with pytest.raises(DBAPIError) as exc:
            await session.execute(text("SELECT sealed FROM audit_export_keys"))
        await session.rollback()
    assert exc.value.orig.sqlstate == INSUFFICIENT_PRIVILEGE


@pytest.mark.parametrize(
    "role", [AGENT_ROLE, GATEWAY_ROLE, RELAY_ROLE, INDEXER_ROLE], ids=["agent", "gateway", "relay", "indexer"]
)
async def test_the_agent_gateway_relay_and_indexer_roles_are_not_superusers_and_own_nothing(role: str):
    rows = await _rows(
        "SELECT rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls FROM pg_roles WHERE rolname = :role",
        role,
    )
    assert rows == [(False, False, False, False, False)]
    assert await _rows(f"SELECT relname FROM pg_class WHERE relowner = {ROLE_OID}", role) == []


@pytest.mark.parametrize(
    ("role", "grants"),
    [
        (AGENT_ROLE, AGENT_GRANTS),
        (GATEWAY_ROLE, GATEWAY_GRANTS),
        (RELAY_ROLE, RELAY_GRANTS),
        (INDEXER_ROLE, INDEXER_GRANTS),
    ],
    ids=["agent", "gateway", "relay", "indexer"],
)
async def test_the_agent_gateway_relay_and_indexer_roles_table_grants_are_the_declared_ones(role: str, grants: dict):
    actual = _by_table(await _rows(TABLE_GRANTS_SQL, role))
    assert actual == {t: set(p) for t, p in grants.items()}, (
        f"{role}'s grants differ from its declared grants: grant only what its service needs"
    )


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO metrics (time, server_id, metric, value) VALUES (now(), gen_random_uuid(), 'cpu.used_percent', 1)",
        "SELECT 1 FROM users",
    ],
    ids=["metrics", "users"],
)
async def test_the_logs_role_cannot_write_metrics_or_read_users(sql: str):
    async with owner_session() as session:
        await session.execute(text(f"SET LOCAL ROLE {LOGS_ROLE}"))
        with pytest.raises(DBAPIError) as exc:
            await session.execute(text(sql))
        await session.rollback()
    assert exc.value.orig.sqlstate == INSUFFICIENT_PRIVILEGE


async def test_the_collector_role_can_insert_a_metric_and_cannot_read_users():
    async with owner_session() as session:
        await session.execute(text(f"SET LOCAL ROLE {COLLECTOR_ROLE}"))
        await session.execute(
            text(
                "INSERT INTO metrics (time, server_id, metric, value)"
                " VALUES (now(), gen_random_uuid(), 'cpu.used_percent', 1)"
            )
        )
        with pytest.raises(DBAPIError) as exc:
            await session.execute(text("SELECT 1 FROM users"))
        await session.rollback()
    assert exc.value.orig.sqlstate == INSUFFICIENT_PRIVILEGE


async def test_the_collector_role_may_flag_a_host_key_and_change_nothing_else_on_servers():
    async with owner_session() as session:
        group = (
            await session.execute(
                text(
                    "INSERT INTO server_groups (id, name)"
                    " VALUES (gen_random_uuid(), 'Collector probe group') RETURNING id"
                )
            )
        ).scalar_one()
        server = (
            await session.execute(
                text(
                    "INSERT INTO servers (id, server_group_id, name, address, port, os)"
                    " VALUES (gen_random_uuid(), :group, 'collector-probe', '10.0.0.26', 22, 'linux') RETURNING id"
                ),
                {"group": group},
            )
        ).scalar_one()
        await session.commit()
    try:
        async with owner_session() as session:
            await session.execute(text(f"SET LOCAL ROLE {COLLECTOR_ROLE}"))
            await session.execute(text("SELECT id FROM servers WHERE id = :id FOR UPDATE"), {"id": server})
            await session.execute(text("UPDATE servers SET host_key_offered = NULL WHERE id = :id"), {"id": server})
            with pytest.raises(DBAPIError) as exc:
                await session.execute(text("UPDATE servers SET name = 'x' WHERE id = :id"), {"id": server})
            await session.rollback()
        assert exc.value.orig.sqlstate == INSUFFICIENT_PRIVILEGE
    finally:
        async with owner_session() as session:
            await session.execute(text("DELETE FROM servers WHERE id = :id"), {"id": server})
            await session.execute(text("DELETE FROM server_groups WHERE id = :id"), {"id": group})
            await session.commit()


async def test_the_executor_role_may_flag_a_host_key_and_change_nothing_else_on_servers():
    async with owner_session() as session:
        group = (
            await session.execute(
                text(
                    "INSERT INTO server_groups (id, name)"
                    " VALUES (gen_random_uuid(), 'Executor probe group') RETURNING id"
                )
            )
        ).scalar_one()
        server = (
            await session.execute(
                text(
                    "INSERT INTO servers (id, server_group_id, name, address, port, os)"
                    " VALUES (gen_random_uuid(), :group, 'executor-probe', '10.0.0.27', 22, 'linux') RETURNING id"
                ),
                {"group": group},
            )
        ).scalar_one()
        await session.commit()
    try:
        async with owner_session() as session:
            await session.execute(text(f"SET LOCAL ROLE {EXECUTOR_ROLE}"))
            await session.execute(text("SELECT id FROM servers WHERE id = :id FOR UPDATE"), {"id": server})
            await session.execute(text("UPDATE servers SET host_key_offered = NULL WHERE id = :id"), {"id": server})
            with pytest.raises(DBAPIError) as exc:
                await session.execute(text("UPDATE servers SET name = 'x' WHERE id = :id"), {"id": server})
            await session.rollback()
        assert exc.value.orig.sqlstate == INSUFFICIENT_PRIVILEGE
    finally:
        async with owner_session() as session:
            await session.execute(text("DELETE FROM servers WHERE id = :id"), {"id": server})
            await session.execute(text("DELETE FROM server_groups WHERE id = :id"), {"id": group})
            await session.commit()


async def test_the_api_role_can_read_server_status():
    async with owner_session() as session:
        await session.execute(text(f"SET LOCAL ROLE {API_ROLE}"))
        assert (await session.execute(text("SELECT count(*) FROM server_status"))).scalar_one() >= 0
        await session.rollback()


@pytest.mark.parametrize(
    "insert",
    [
        "INSERT INTO server_checks (server_id, kind, status, checked_at)"
        " VALUES (gen_random_uuid(), 'services', 'ok', now())",
        "INSERT INTO containers (server_id, runtime, container_id, name, image, state, status,"
        " first_seen_at, last_seen_at)"
        " VALUES (gen_random_uuid(), 'docker', 'c0ffee', 'web', 'nginx', 'running', 'Up', now(), now())",
    ],
    ids=["server_checks", "containers"],
)
async def test_the_api_role_cannot_write_checks_or_containers(insert: str):
    async with owner_session() as session:
        await session.execute(text(f"SET LOCAL ROLE {API_ROLE}"))
        with pytest.raises(DBAPIError) as exc:
            await session.execute(text(insert))
        await session.rollback()
    assert exc.value.orig.sqlstate == INSUFFICIENT_PRIVILEGE


@pytest.mark.parametrize("table", ["notification_channels", "notification_email", "notification_deliveries"])
async def test_the_collector_cannot_read_the_channel_tables(table: str):
    async with owner_session() as session:
        await session.execute(text(f"SET LOCAL ROLE {COLLECTOR_ROLE}"))
        with pytest.raises(DBAPIError) as exc:
            await session.execute(text(f"SELECT 1 FROM {table}"))
        await session.rollback()
    assert exc.value.orig.sqlstate == INSUFFICIENT_PRIVILEGE


@pytest.mark.usefixtures("clean_decision_model")
async def test_the_gateway_reads_the_decision_models_settings_and_not_its_key():
    async with owner_session() as session:
        await session.execute(text(f"SET LOCAL ROLE {GATEWAY_ROLE}"))
        with pytest.raises(DBAPIError) as exc:
            await session.execute(text("SELECT api_key FROM decision_model"))
        await session.rollback()
    assert exc.value.orig.sqlstate == INSUFFICIENT_PRIVILEGE

    async with owner_session() as session:
        await session.execute(text(f"SET LOCAL ROLE {GATEWAY_ROLE}"))
        assert (await session.execute(text("SELECT enabled, model FROM decision_model"))).all() == [(False, None)]
        await session.rollback()


@pytest.mark.usefixtures("clean_embedding_model")
async def test_the_gateway_reads_the_embedding_models_settings_and_not_its_key():
    async with owner_session() as session:
        await session.execute(text(f"SET LOCAL ROLE {GATEWAY_ROLE}"))
        with pytest.raises(DBAPIError) as exc:
            await session.execute(text("SELECT api_key FROM embedding_model"))
        await session.rollback()
    assert exc.value.orig.sqlstate == INSUFFICIENT_PRIVILEGE

    async with owner_session() as session:
        await session.execute(text(f"SET LOCAL ROLE {GATEWAY_ROLE}"))
        assert (await session.execute(text("SELECT enabled, model FROM embedding_model"))).all() == [(False, None)]
        await session.rollback()


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT api_key FROM agent_profiles",
        "SELECT detail FROM tool_calls",
        "SELECT * FROM approvals",
        "SELECT * FROM secret_values",
        "SELECT * FROM vault_keys",
        "SELECT * FROM platform_ssh_keys",
        "SELECT password_hash FROM users",
        "UPDATE agent_messages SET content = '{}'",
        "DELETE FROM agent_messages",
    ],
    ids=[
        "provider-key",
        "tool-call-detail",
        "approvals",
        "secret-values",
        "vault-keys",
        "platform-ssh-keys",
        "password-hash",
        "change-message",
        "delete-message",
    ],
)
async def test_the_agent_role_cannot_read_a_key_a_tool_call_or_an_approval_nor_change_the_transcript(sql: str):
    async with owner_session() as session:
        await session.execute(text(f"SET LOCAL ROLE {AGENT_ROLE}"))
        with pytest.raises(DBAPIError) as exc:
            await session.execute(text(sql))
        await session.rollback()
    assert exc.value.orig.sqlstate == INSUFFICIENT_PRIVILEGE


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT api_key FROM agent_profiles",
        "SELECT system_instructions FROM agent_profiles",
        "SELECT * FROM agent_messages",
        "SELECT * FROM tool_calls",
        "SELECT * FROM approvals",
        "SELECT * FROM secret_values",
        "SELECT * FROM vault_keys",
        "SELECT * FROM platform_ssh_keys",
        "SELECT * FROM executions",
        "SELECT password_hash FROM users",
        "UPDATE agent_sessions SET ended_at = now()",
        "DELETE FROM audit_log",
        "SELECT max_commands FROM agent_profiles",
        "SELECT entry_id FROM agent_write_ups",
    ],
    ids=[
        "provider-key",
        "system-instructions",
        "transcript",
        "tool-calls",
        "approvals",
        "secret-values",
        "vault-keys",
        "platform-ssh-keys",
        "executions",
        "password-hash",
        "end-session",
        "delete-audit",
        "max-commands",
        "write-up-entry",
    ],
)
async def test_the_relay_role_cannot_read_a_key_a_transcript_a_tool_call_a_secret_or_credentials(sql: str):
    async with owner_session() as session:
        await session.execute(text(f"SET LOCAL ROLE {RELAY_ROLE}"))
        with pytest.raises(DBAPIError) as exc:
            await session.execute(text(sql))
        await session.rollback()
    assert exc.value.orig.sqlstate == INSUFFICIENT_PRIVILEGE


@pytest.mark.parametrize(
    "sql",
    ["SELECT command FROM executions", "SELECT output FROM executions", "SELECT entry_id FROM agent_write_ups"],
    ids=["command", "output", "write-up-entry"],
)
async def test_the_gateway_role_cannot_read_a_command_its_output_or_a_write_ups_entry(sql: str):
    async with owner_session() as session:
        await session.execute(text(f"SET LOCAL ROLE {GATEWAY_ROLE}"))
        with pytest.raises(DBAPIError) as exc:
            await session.execute(text(sql))
        await session.rollback()
    assert exc.value.orig.sqlstate == INSUFFICIENT_PRIVILEGE


async def test_the_gateway_role_reads_how_an_execution_ended():
    async with owner_session() as session:
        await session.execute(text(f"SET LOCAL ROLE {GATEWAY_ROLE}"))
        await session.execute(text("SELECT id, exit_status FROM executions"))
        await session.rollback()


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT ciphertext FROM secret_values",
        "SELECT password_hash FROM users",
        "SELECT totp_secret FROM users",
        "SELECT api_key FROM agent_profiles",
        "SELECT recording_key FROM remote_sessions",
        "SELECT output FROM executions",
    ],
    ids=["secret-value", "password-hash", "totp-secret", "provider-key", "recording-key", "command-output"],
)
async def test_the_indexer_role_cannot_read_a_value_a_password_hash_or_an_authenticator_secret(sql: str):
    async with owner_session() as session:
        await session.execute(text(f"SET LOCAL ROLE {INDEXER_ROLE}"))
        with pytest.raises(DBAPIError) as exc:
            await session.execute(text(sql))
        await session.rollback()
    assert exc.value.orig.sqlstate == INSUFFICIENT_PRIVILEGE


# Each statement touches no row: only the privilege can refuse it.
@pytest.mark.parametrize(
    ("role", "sql"),
    [
        (GATEWAY_ROLE, "UPDATE kb_worked SET evidence = 'x' WHERE false"),
        (GATEWAY_ROLE, "DELETE FROM kb_worked WHERE false"),
        (GATEWAY_ROLE, "UPDATE kb_entry_commands SET linked_version = 1 WHERE false"),
        (GATEWAY_ROLE, "DELETE FROM kb_entry_commands WHERE false"),
        (AGENT_ROLE, "SELECT id FROM kb_entries"),
        (AGENT_ROLE, "SELECT entry_id FROM kb_worked"),
        (AGENT_ROLE, "SELECT id FROM executions"),
        (
            API_ROLE,
            "INSERT INTO kb_worked (entry_id, session_id, version, evidence, server_name, group_name)"
            " SELECT gen_random_uuid(), gen_random_uuid(), 1, 'x', 'x', 'x' WHERE false",
        ),
    ],
    ids=[
        "gateway-change-worked",
        "gateway-delete-worked",
        "gateway-change-link",
        "gateway-delete-link",
        "agent-entries",
        "agent-worked",
        "agent-executions",
        "api-insert-worked",
    ],
)
async def test_no_role_takes_back_a_resolutions_proof_or_reads_or_writes_more_of_it(role: str, sql: str):
    async with owner_session() as session:
        await session.execute(text(f"SET LOCAL ROLE {role}"))
        with pytest.raises(DBAPIError) as exc:
            await session.execute(text(sql))
        await session.rollback()
    assert exc.value.orig.sqlstate == INSUFFICIENT_PRIVILEGE


async def test_the_agent_role_reads_eight_columns_of_a_tool_call():
    async with owner_session() as session:
        await session.execute(text(f"SET LOCAL ROLE {AGENT_ROLE}"))
        await session.execute(
            text(
                "SELECT id, session_id, tool, arguments, state, created_at, risk_class, finished_at FROM tool_calls"
            )
        )
        await session.rollback()


@pytest.mark.usefixtures("clean_auth")
async def test_the_relay_role_adds_to_the_usage_count():
    session_id = await make_agent_session(await make_person("usage@example.com"))
    async with owner_session() as session:
        await session.execute(text(f"SET LOCAL ROLE {RELAY_ROLE}"))
        for _ in range(2):
            await session.execute(
                text(
                    "INSERT INTO agent_session_usage (session_id, input_tokens, output_tokens, updated_at)"
                    " VALUES (:id, 3, 4, now()) ON CONFLICT (session_id) DO UPDATE SET"
                    " input_tokens = agent_session_usage.input_tokens + EXCLUDED.input_tokens,"
                    " output_tokens = agent_session_usage.output_tokens + EXCLUDED.output_tokens, updated_at = now()"
                ),
                {"id": session_id},
            )
        assert (
            await session.execute(
                text("SELECT input_tokens, output_tokens FROM agent_session_usage WHERE session_id = :id"),
                {"id": session_id},
            )
        ).all() == [(6, 8)]
        await session.rollback()


async def test_a_vault_opening_may_name_the_relay_and_the_indexer_and_no_unknown_caller():
    async with owner_session() as session:
        for kind, caller in (("agent-key", "relay"), ("vault-redaction", "indexer")):
            await session.execute(
                text("INSERT INTO vault_openings (id, kind, caller) VALUES (gen_random_uuid(), :kind, :caller)"),
                {"kind": kind, "caller": caller},
            )
        with pytest.raises(DBAPIError) as exc:
            await session.execute(
                text("INSERT INTO vault_openings (id, kind, caller) VALUES (gen_random_uuid(), 'agent-key', 'nobody')")
            )
        await session.rollback()
    assert exc.value.orig.sqlstate == "23514"
