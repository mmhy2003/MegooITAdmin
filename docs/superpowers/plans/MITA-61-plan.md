# MITA-61 plan: Meilisearch, `search_outbox` and the indexer worker

**Goal:** every server, knowledge base entry, session, approval, secret name, user and recent audit event gets a searchable copy in Meilisearch that follows PostgreSQL within seconds, and `make reindex` rebuilds it while search keeps working.

**Architecture:** database triggers add rows to `search_outbox` in the transaction of each change. One worker, `backend/app/indexer`, reads due rows every second, builds each document from PostgreSQL's current state, redacts it through the vault door and writes it to Meilisearch. The same loop builds a new index beside the live one a page at a time and swaps it in, so a rebuild page can never overwrite a newer document.

## Notes for the reviewer

These points are not spelled out in the design. None changes a decision.

- **Meilisearch version:** `v1.60.2`, released 17 December 2026, the newest stable one; its notes advise the upgrade for a security fix.
- **Key value:** Meilisearch's source confirms it: HMAC-SHA256 of the lowercase hyphenated ID under the master key, in lowercase hex. Step 1 still proves it against the image.
- **Healthcheck tool:** the image installs neither curl nor wget. It is Alpine, whose BusyBox should bring `wget`. Step 1 proves it.
- **Two migrations:** 0042 holds the tables and the role, 0043 the triggers, so each can be reviewed alone.
- **One extra column:** `search_indexes.checked_at` tells the indexer whether it missed a night.
- **"Differs twice in a row"** means two comparisons at least 60 seconds apart in the same nightly run.
- **A swapped-back or wiped index** is rebuilt with the reason `drift`, as the design has no reason of its own for it.
- **A text longer than 65,536 characters**, the vault door's limit, is left out of its document. Cutting it before redaction could leave half a secret. Current input limits keep the main texts at or below that size.
- **A rebuild gives up after 10 minutes** without Meilisearch or the vault door, so `make reindex` cannot hang. The live index stays, and the indexer asks again by itself for an index that needs it.
- **Session summaries get an empty `group_ids`**, because the Knowledge page's group filter does not return them today.

## File map

**New in `backend/app/search/`:** `__init__.py`, `client.py`, `readers.py`, `indexes.py`, `keys.py`, `models.py`, `actions.py`, `cli.py`

**New in `backend/app/indexer/`:** `__init__.py`, `documents.py`, `outbox.py`, `rebuild.py`, `nightly.py`, `start.py`, `__main__.py`, `health.py`

**New migrations:** `backend/migrations/versions/0042_search_tables.py`, `0043_search_triggers.py`

**New tests:** `backend/tests/search/{__init__,test_client,test_readers,test_indexes,test_keys,test_cli}.py`, `backend/tests/indexer/{__init__,conftest,test_triggers,test_documents,test_readers_match_pages,test_outbox,test_outbox_failures,test_rebuild,test_rebuild_live,test_nightly,test_process}.py`, `backend/tests/indexer_helpers.py`, `backend/tests/security/test_search_keys.py`. Follow the neighbouring test folders on whether they hold an `__init__.py`.

**New service file:** `tools/test-services/docker-compose.meilisearch.yml`

**Changed:** `megoocolab.toml`, `docker-compose.yml`, `docker-compose.build.yml`, `docker-compose.sandboxes.yml` (comments on the vault's callers), `Makefile`, `.env.example`, `tools/stacks/{dev,e2e}.env`, `tools/test-services/docker-compose.image.yml`, `backend/docker-entrypoint.sh`, `backend/app/core/{config,db_roles}.py`, `backend/app/vault/models.py`, `backend/app/executor/{vault_auth,openings}.py`, `backend/app/audit/catalog.py`, the file that imports every model for Alembic, `README.md`, `AGENTS.md`, and the existing tests each step names.

## Rules for every step

- Work from `backend/`. A focused run is `megoocolab-runner services run test -- uv run pytest -q <files>`.
- Write the test first, run it, see the stated failure, then write the code and run it again.
- Lines are at most 120 columns. Commit subjects are `type(area): what changed`, the body says why, and each message ends with `Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>`.
- Never start containers any other way than `megoocolab-runner services run`. Never touch a `megooitadmin` Compose project, `.env` or `.megoocolab/`.
- No log line, exception text or `last_error` holds a document's text, a key or a Meilisearch message. Codes, types and IDs only.

---

## Code

### C1. `app/search/client.py`

```python
"""A small client for Meilisearch: the calls the platform needs, over httpx. Its errors hold a code, never what was
sent and never Meilisearch's message, which can quote a document."""

import asyncio
import time
from typing import Any

import httpx


class MeiliError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class MeiliUnavailable(MeiliError):
    """No answer, a server error, or a task that did not end in time."""


class MeiliForbidden(MeiliError):
    """401 or 403: the key is unknown or lacks the right."""


class MeiliMissing(MeiliError):
    """404."""


class MeiliRefused(MeiliError):
    """Another 4xx."""


class TaskFailed(MeiliError):
    """The task ended as failed or canceled."""


def _code(answer: httpx.Response) -> str:
    try:
        return str(answer.json()["code"])
    except (ValueError, KeyError, TypeError):
        return f"http_{answer.status_code}"


class Meili:
    def __init__(self, url: str, key: str, *, transport: httpx.AsyncBaseTransport | None = None,
                 timeout: float = 10.0) -> None:
        self._http = httpx.AsyncClient(
            base_url=url, headers={"Authorization": f"Bearer {key}"}, transport=transport, timeout=timeout)

    async def close(self) -> None:
        await self._http.aclose()

    async def _ask(self, method: str, path: str, *, json: Any = None, params: dict | None = None) -> Any:
        try:
            answer = await self._http.request(method, path, json=json, params=params)
        except httpx.HTTPError:
            raise MeiliUnavailable("unreachable") from None
        if answer.status_code in (401, 403):
            raise MeiliForbidden(_code(answer))
        if answer.status_code == 404:
            raise MeiliMissing(_code(answer))
        if answer.status_code >= 500:
            raise MeiliUnavailable(f"http_{answer.status_code}")
        if answer.status_code >= 400:
            raise MeiliRefused(_code(answer))
        return answer.json() if answer.content else None

    # Keys (the master key only)
    async def key(self, uid: str) -> dict | None:
        try:
            return await self._ask("GET", f"/keys/{uid}")
        except MeiliMissing:
            return None

    async def create_key(self, body: dict) -> dict:
        return await self._ask("POST", "/keys", json=body)

    async def delete_key(self, uid: str) -> None:
        await self._ask("DELETE", f"/keys/{uid}")

    # Indexes. A call that returns an int returns its task's uid.
    async def index(self, name: str) -> dict | None:
        try:
            return await self._ask("GET", f"/indexes/{name}")
        except MeiliMissing:
            return None

    async def create_index(self, name: str) -> int:
        return (await self._ask("POST", "/indexes", json={"uid": name, "primaryKey": "id"}))["taskUid"]

    async def delete_index(self, name: str) -> int:
        return (await self._ask("DELETE", f"/indexes/{name}"))["taskUid"]

    async def set_settings(self, name: str, settings: dict) -> int:
        return (await self._ask("PATCH", f"/indexes/{name}/settings", json=settings))["taskUid"]

    async def swap(self, pairs: list[tuple[str, str]]) -> int:
        return (await self._ask("POST", "/swap-indexes", json=[{"indexes": list(p)} for p in pairs]))["taskUid"]

    async def count(self, name: str) -> int:
        return (await self._ask("GET", f"/indexes/{name}/stats"))["numberOfDocuments"]

    # Documents
    async def write(self, name: str, documents: list[dict]) -> int:
        path = f"/indexes/{name}/documents"
        return (await self._ask("POST", path, json=documents, params={"primaryKey": "id"}))["taskUid"]

    async def delete(self, name: str, ids: list[str]) -> int:
        return (await self._ask("POST", f"/indexes/{name}/documents/delete-batch", json=ids))["taskUid"]

    async def delete_where(self, name: str, condition: str) -> int:
        return (await self._ask("POST", f"/indexes/{name}/documents/delete", json={"filter": condition}))["taskUid"]

    async def search(self, name: str, q: str, **options: Any) -> dict:
        return await self._ask("POST", f"/indexes/{name}/search", json={"q": q, **options})

    async def wait(self, task_uid: int, timeout: float = 60.0) -> dict:
        """The task once it has succeeded."""
        deadline = time.monotonic() + timeout
        while True:
            task = await self._ask("GET", f"/tasks/{task_uid}")
            if task["status"] == "succeeded":
                return task
            if task["status"] in ("failed", "canceled"):
                raise TaskFailed(str((task.get("error") or {}).get("code") or task["status"]))
            if time.monotonic() > deadline:
                raise MeiliUnavailable("task_timeout")
            await asyncio.sleep(0.05)
```

### C2. `app/search/readers.py`

```python
"""Who may find a document. Each document carries a reader list; a person counts as a set of tokens (tokens_of), and
finds the documents whose list holds one of them. The lists follow the pages' own rules: a rule changes there and here
together (tests/indexer/test_readers_match_pages.py). Pure."""

from uuid import UUID

from app.access.permissions import Access, GroupRole, Permission, PlatformRole

EVERYONE, PLATFORM, OWNER = "everyone", "platform", "owner"


def user(user_id: UUID | str) -> str:
    return f"user:{user_id}"


def group(group_id: UUID | str) -> str:
    return f"group:{group_id}"


def group_admin(group_id: UUID | str) -> str:
    return f"group_admin:{group_id}"


def secret_manager(group_id: UUID | str) -> str:
    return f"secret_manager:{group_id}"


def tokens_of(access: Access) -> list[str]:
    tokens = [EVERYONE, user(access.user_id)]
    if access.platform_role == PlatformRole.OWNER:
        return [*tokens, PLATFORM, OWNER]
    if access.platform_role is not None:
        return [*tokens, PLATFORM]
    for group_id, grant in access.groups.items():
        tokens.append(group(group_id))
        if grant.role == GroupRole.ADMIN:
            tokens.append(group_admin(group_id))
        if Permission.MANAGE_SECRETS in grant.permissions:
            tokens.append(secret_manager(group_id))
    return tokens


def of_group(group_id: UUID) -> list[str]:
    """A server, or a server group itself."""
    return [PLATFORM, group(group_id)]


def of_kb_entry(is_summary: bool, group_id: UUID | None, reader_id: UUID | None) -> list[str]:
    if is_summary:
        return [PLATFORM] if reader_id is None else [PLATFORM, user(reader_id)]
    return [EVERYONE] if group_id is None else of_group(group_id)


def of_agent_session(person_id: UUID) -> list[str]:
    return [PLATFORM, user(person_id)]


def of_remote_session() -> list[str]:
    return [PLATFORM]


def of_proposal(group_ids: set[UUID], person_id: UUID) -> list[str]:
    return [PLATFORM, user(person_id), *sorted(group_admin(g) for g in group_ids)]


def of_secret(group_id: UUID | None) -> list[str]:
    return [OWNER] if group_id is None else [OWNER, secret_manager(group_id)]


def of_user() -> list[str]:
    return [OWNER]


def of_audit_event(
    actor_type: str, actor_id: str | None, on_behalf_of_id: str | None,
    context: dict, target_type: str | None, target_id: str | None,
) -> list[str]:
    people = {actor_id if actor_type == "human" else None, on_behalf_of_id} - {None}
    groups = {context.get("server_group_id"), target_id if target_type == "server_group" else None} - {None}
    return [PLATFORM, *sorted(user(p) for p in people), *sorted(group_admin(g) for g in groups)]
```

### C3. `app/search/indexes.py`

```python
"""The seven indexes of Meilisearch, with their settings. Raise an index's version with any change of its settings or
its documents: the indexer then rebuilds it at its next start. Pure."""

from dataclasses import dataclass

NEXT = "_next"


@dataclass(frozen=True)
class Index:
    name: str
    version: int
    searchable: tuple[str, ...]  # the most important first

    def settings(self) -> dict:
        return {
            "searchableAttributes": list(self.searchable),
            "filterableAttributes": ["type", "readers", "group_ids", "updated_at"],
            "sortableAttributes": ["updated_at"],
        }


INDEXES: dict[str, Index] = {
    index.name: index
    for index in (
        Index("servers", 1, ("title", "address", "tags", "role", "os", "group", "description")),
        Index("kb", 1, ("title", "tags", "servers", "kind", "body")),
        Index("sessions", 1, ("title", "servers", "person", "account", "reason", "first_message")),
        Index("approvals", 1, ("title", "servers", "secret_names", "state", "reason", "commands")),
        Index("secrets", 1, ("title", "env_var", "kind", "description")),
        Index("users", 1, ("title", "email", "role")),
        Index("audit", 1, ("title", "actor", "on_behalf_of", "target", "reason", "command")),
    )
}


def next_name(name: str) -> str:
    return name + NEXT
```

### C4. `app/search/keys.py`

```python
"""The two keys of Meilisearch besides the master key. Meilisearch derives a key's value from the master key and the
key's ID, so whoever holds the master key works the value out without asking. Each service does so at its start and
then drops the master key. `python -m app.search.keys search` prints the search key's value for the entrypoint."""

import hashlib
import hmac
import os
import sys
from dataclasses import dataclass

from app.search.indexes import INDEXES, next_name


@dataclass(frozen=True)
class Key:
    uid: str  # fixed: another ID is another key
    name: str
    actions: tuple[str, ...]
    indexes: tuple[str, ...]

    def body(self) -> dict:
        return {"uid": self.uid, "name": self.name, "actions": list(self.actions), "indexes": list(self.indexes),
                "expiresAt": None}


SEARCH = Key("b1e49a76-3c58-4d2f-8e07-94d0f35a6c22", "megooitadmin search", ("search",), tuple(INDEXES))
INDEXER = Key(
    "5d3f7c1e-8a42-4b6d-9f10-2c7e61b4a901",
    "megooitadmin indexer",
    ("documents.add", "documents.delete", "indexes.create", "indexes.get", "indexes.delete", "indexes.swap",
     "settings.get", "settings.update", "tasks.get", "stats.get"),
    (*INDEXES, *(next_name(name) for name in INDEXES)),
)
KEYS = {"search": SEARCH, "indexer": INDEXER}


def value(master_key: str, key: Key) -> str:
    return hmac.new(master_key.encode(), key.uid.encode(), hashlib.sha256).hexdigest()


def main(arguments: list[str]) -> int:
    master_key = os.environ.get("MEILI_MASTER_KEY")
    if len(arguments) != 1 or arguments[0] not in KEYS:
        print("usage: python -m app.search.keys search|indexer", file=sys.stderr)
        return 2
    if not master_key:
        print("MEILI_MASTER_KEY is not set", file=sys.stderr)
        return 1
    print(value(master_key, KEYS[arguments[0]]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
```

### C5. Migration 0042: tables, role, vault caller

`app/search/models.py` declares the same tables as `SearchOutbox`, `SearchIndex` and `SearchRebuild`, with constants `ENTITIES`, `EXPANDING`, `REASONS`, `REBUILD_STATES`.

```python
ENTITIES = ("server", "server_group", "kb_entry", "agent_session", "remote_session", "proposal", "secret", "user",
            "audit_event")
EXPANDING = ("server_and_linked", "group_and_servers", "proposal_and_session")
REASONS = ("command", "first_start", "settings_changed", "drift", "secret_changed")
REBUILD_STATES = ("waiting", "running", "done", "failed")
```

| Table | Columns |
|---|---|
| `search_outbox` | `id` bigint identity always, PK; `entity` text, check in `ENTITIES + EXPANDING`; `entity_id` text; `hide_first` boolean default false; `created_at` timestamptz default now(); `attempts` integer default 0; `next_try_at` timestamptz default now(); `task_uid` bigint null; `last_error` text null; `done_at` timestamptz null. Index `search_outbox_due_idx (next_try_at, id) WHERE done_at IS NULL` |
| `search_indexes` | `name` text PK; `settings_version` integer; `built_at` timestamptz (when the build began to read); `documents` bigint; `index_created_at` text (Meilisearch's own string, compared exactly); `checked_at` timestamptz default now() |
| `search_rebuilds` | `id` uuid PK default gen_random_uuid(); `asked_by` text; `reason` text, check in `REASONS`; `indexes` text[], check `cardinality >= 1`; `state` text default 'waiting', check in `REBUILD_STATES`; `asked_at` timestamptz default now(); `started_at`, `finished_at` timestamptz null; `progress` jsonb default '{}'; `error` text null (a code) |

Role `megooitadmin_indexer`: created as 0036 creates `megooitadmin_relay`. Column grants (`SELECT`):

```python
COLUMN_GRANTS = (
    ("server_groups", "id, name, description, created_at"),
    ("servers", "id, server_group_id, name, address, os, role, updated_at"),
    ("server_tags", "server_id, tag"),
    ("kb_entries", "id, server_group_id, type, title, tags, current_version, reader_user_id, updated_at"),
    ("kb_versions", "entry_id, number, body"),
    ("kb_entry_servers", "entry_id, server_id"),
    ("agent_sessions", "id, user_id, title, started_at, ended_at"),
    ("agent_messages", "session_id, seq, role, content"),
    ("tool_calls", "id, session_id, arguments, state, detail, created_at"),
    ("approvals", "id, tool_call_id, step, server_id, server_name, command, secret_names, kind, state, reason,"
                  " created_at, decided_at"),
    ("remote_sessions", "id, user_id, server_name, server_group_id, account, reason, started_at, ended_at"),
    ("secrets", "id, server_group_id, name, description, type, env_var, value_set_at, updated_at"),
    ("users", "id, name, email, platform_role, disabled_at, created_at"),
    ("role_grants", "user_id, role"),
    ("audit_log", "seq, time, actor_type, actor_id, actor_name, on_behalf_of_id, on_behalf_of_name, action,"
                  " target_type, target_id, target_name, context, reason, change, result, result_detail"),
)
```

Table grants: `SELECT, INSERT, UPDATE, DELETE` on `search_outbox`; `SELECT, INSERT, UPDATE` on `search_indexes` and `search_rebuilds`; `INSERT` on `audit_log`; `SELECT, UPDATE` on `audit_chain_head`. The API role gets `SELECT, INSERT` on `search_rebuilds` and nothing on the other two. `vault_openings_caller_check` gains `indexer`. The downgrade deletes openings of the caller `indexer`, restores the check, revokes, drops the role with `DROP OWNED BY` and `DROP ROLE`, and drops the tables.

### C6. Migration 0043: triggers

```python
ADD = """
CREATE FUNCTION search_outbox_add() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
-- Arguments: the outbox entity, the column that holds the item's ID, and 'hide' when the change takes rights away.
DECLARE
    item_id text;
BEGIN
    IF TG_OP = 'DELETE' THEN
        EXECUTE format('SELECT ($1).%I::text', TG_ARGV[1]) INTO item_id USING OLD;
    ELSE
        EXECUTE format('SELECT ($1).%I::text', TG_ARGV[1]) INTO item_id USING NEW;
    END IF;
    INSERT INTO public.search_outbox (entity, entity_id, hide_first)
    VALUES (TG_ARGV[0], item_id, TG_ARGV[2] = 'hide');
    RETURN NULL;
END
$$
"""
ADD_CALL = """
CREATE FUNCTION search_outbox_add_call() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
-- Only a tool call with an approval is a proposal.
BEGIN
    IF EXISTS (SELECT FROM public.approvals WHERE tool_call_id = NEW.id) THEN
        INSERT INTO public.search_outbox (entity, entity_id) VALUES ('proposal', NEW.id::text);
    END IF;
    RETURN NULL;
END
$$
"""


def _differ(*columns: str) -> str:
    old, new = (", ".join(f"{side}.{c}" for c in columns) for side in ("OLD", "NEW"))
    return f"ROW({old}) IS DISTINCT FROM ROW({new})"


SAME_GROUP = "OLD.server_group_id IS NOT DISTINCT FROM NEW.server_group_id"
# (table, what happened, event, condition, entity, ID column, hide)
TRIGGERS = (
    ("servers", "added", "INSERT OR DELETE", None, "server", "id", ""),
    ("servers", "changed", "UPDATE",
     f"{_differ('address', 'os', 'role')} AND OLD.name = NEW.name AND {SAME_GROUP}", "server", "id", ""),
    ("servers", "renamed", "UPDATE", f"OLD.name <> NEW.name AND {SAME_GROUP}", "server_and_linked", "id", ""),
    ("servers", "moved", "UPDATE", _differ("server_group_id"), "server_and_linked", "id", "hide"),
    ("server_tags", "any", "INSERT OR UPDATE OR DELETE", None, "server", "server_id", ""),
    ("server_groups", "added", "INSERT OR DELETE", None, "server_group", "id", ""),
    ("server_groups", "renamed", "UPDATE", "OLD.name <> NEW.name", "group_and_servers", "id", ""),
    ("server_groups", "described", "UPDATE", f"{_differ('description')} AND OLD.name = NEW.name",
     "server_group", "id", ""),
    ("kb_entries", "added", "INSERT OR DELETE", None, "kb_entry", "id", ""),
    ("kb_entries", "changed", "UPDATE",
     f"{_differ('type', 'title', 'tags', 'current_version', 'updated_at')}"
     f" AND NOT ({_differ('server_group_id', 'reader_user_id')})", "kb_entry", "id", ""),
    ("kb_entries", "moved", "UPDATE", _differ("server_group_id", "reader_user_id"), "kb_entry", "id", "hide"),
    ("kb_entry_servers", "any", "INSERT OR DELETE", None, "kb_entry", "entry_id", ""),
    ("agent_sessions", "added", "INSERT OR DELETE", None, "agent_session", "id", ""),
    ("agent_sessions", "changed", "UPDATE", _differ("title", "user_id", "ended_at"), "agent_session", "id", ""),
    ("remote_sessions", "added", "INSERT OR DELETE", None, "remote_session", "id", ""),
    ("remote_sessions", "changed", "UPDATE", _differ("user_id", "server_name", "account", "reason", "ended_at"),
     "remote_session", "id", ""),
    ("approvals", "added", "INSERT", None, "proposal_and_session", "tool_call_id", ""),
    ("approvals", "removed", "DELETE", None, "proposal", "tool_call_id", ""),
    ("approvals", "changed", "UPDATE",
     f"{_differ('state', 'reason', 'server_name')} AND NOT ({_differ('server_id')})",
     "proposal", "tool_call_id", ""),
    ("approvals", "moved", "UPDATE", _differ("server_id"), "proposal", "tool_call_id", "hide"),
    ("secrets", "added", "INSERT OR DELETE", None, "secret", "id", ""),
    ("secrets", "changed", "UPDATE", f"{_differ('name', 'description', 'type', 'env_var')} AND {SAME_GROUP}",
     "secret", "id", ""),
    ("secrets", "moved", "UPDATE", _differ("server_group_id"), "secret", "id", "hide"),
    ("users", "added", "INSERT OR DELETE", None, "user", "id", ""),
    ("users", "changed", "UPDATE", _differ("name", "email", "platform_role", "disabled_at"), "user", "id", ""),
    ("role_grants", "added", "INSERT OR DELETE", None, "user", "user_id", ""),
    ("role_grants", "changed", "UPDATE", _differ("role"), "user", "user_id", ""),
    ("audit_log", "added", "INSERT", None, "audit_event", "seq", ""),
)


def upgrade() -> None:
    for function in (ADD, ADD_CALL):
        op.execute(function)
    op.execute("REVOKE ALL ON FUNCTION search_outbox_add(), search_outbox_add_call() FROM PUBLIC")
    for table, what, event, when, entity, column, hide in TRIGGERS:
        condition = f" WHEN ({when})" if when else ""
        op.execute(
            f"CREATE TRIGGER {table}_search_{what} AFTER {event} ON {table} FOR EACH ROW{condition}"
            f" EXECUTE FUNCTION search_outbox_add('{entity}', '{column}', '{hide}')"
        )
    op.execute(
        "CREATE TRIGGER tool_calls_search_changed AFTER UPDATE ON tool_calls FOR EACH ROW"
        f" WHEN ({_differ('state', 'detail')}) EXECUTE FUNCTION search_outbox_add_call()"
    )
```

`_differ("server_group_id")` builds a one-column `ROW(...)`, which PostgreSQL accepts. The downgrade drops every trigger, then both functions.

### C7. `app/indexer/documents.py`

```python
"""Builds documents from PostgreSQL's current state, a page of one entity at a time. A Draft keeps its texts apart from
what is not redacted: IDs, the reader list and fixed words. finished() redacts and only then cuts the title."""

import json
import logging
from collections import defaultdict
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.models import RoleGrant
from app.agents.models import AgentMessage, AgentSession, ToolCall
from app.approvals.models import Approval
from app.approvals.views import proposal_state
from app.audit.models import AuditEvent
from app.auth.models import User
from app.inventory.models import Server, ServerGroup, ServerTag
from app.kb.models import SUMMARY, KbEntry, KbEntryServer, KbVersion
from app.kb.redaction import mask_texts
from app.kb.schemas import MAX_BODY
from app.remote.models import RemoteSession
from app.search import readers
from app.vault.models import Secret

logger = logging.getLogger("app.indexer")
TITLE = 200
AUDIT_DAYS = 90
INDEX_OF = {
    "server": "servers", "server_group": "servers", "kb_entry": "kb", "agent_session": "sessions",
    "remote_session": "sessions", "proposal": "approvals", "secret": "secrets", "user": "users",
    "audit_event": "audit",
}


@dataclass(frozen=True)
class Draft:
    id: str
    type: str
    readers: list[str]
    updated_at: datetime
    texts: dict[str, str | list[str]]  # "title" is always there
    group_ids: list[str] = field(default_factory=list)
    fixed: dict[str, Any] = field(default_factory=dict)


def audit_since(now: datetime) -> datetime:
    """Midnight UTC, 90 days back: the builder, the count and the clean-up share it."""
    return now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=AUDIT_DAYS)


async def finished(drafts: Sequence[Draft]) -> list[dict]:
    """The documents, each text redacted. VaultError when the vault door does not answer."""
    flat: list[str] = []
    for draft in drafts:
        for name, value in draft.texts.items():
            for text in [value] if isinstance(value, str) else value:
                if len(text) > MAX_BODY:
                    logger.warning("Left out a text too long to redact: %s %s, %s", draft.type, draft.id, name)
                    text = ""
                flat.append(text)
    clean = iter(await mask_texts(None, flat) if flat else [])
    out = []
    for draft in drafts:
        texts = {
            name: next(clean) if isinstance(value, str) else [next(clean) for _ in value]
            for name, value in draft.texts.items()
        }
        texts["title"] = " ".join(texts["title"].split())[:TITLE]
        out.append({
            "id": draft.id, "type": draft.type, "readers": draft.readers, "group_ids": draft.group_ids,
            "updated_at": int(draft.updated_at.timestamp()), **draft.fixed, **texts,
        })
    return out


async def _servers(db: AsyncSession, ids: list[UUID], now: datetime) -> list[Draft]:
    tags = defaultdict(list)
    for server_id, tag in await db.execute(
        select(ServerTag.server_id, ServerTag.tag).where(ServerTag.server_id.in_(ids)).order_by(ServerTag.tag)
    ):
        tags[server_id].append(tag)
    rows = await db.execute(
        select(Server.id, Server.name, Server.address, Server.os, Server.role, Server.updated_at,
               Server.server_group_id, ServerGroup.name.label("group"))
        .join(ServerGroup, ServerGroup.id == Server.server_group_id).where(Server.id.in_(ids))
    )
    return [
        Draft(str(r.id), "server", readers.of_group(r.server_group_id), r.updated_at,
              {"title": r.name, "address": r.address, "role": r.role or "", "group": r.group, "tags": tags[r.id]},
              [str(r.server_group_id)], {"os": r.os})
        for r in rows
    ]


async def _groups(db, ids, now) -> list[Draft]:
    rows = await db.execute(
        select(ServerGroup.id, ServerGroup.name, ServerGroup.description, ServerGroup.created_at)
        .where(ServerGroup.id.in_(ids))
    )
    return [
        Draft(str(r.id), "server_group", readers.of_group(r.id), r.created_at,
              {"title": r.name, "description": r.description or ""}, [str(r.id)])
        for r in rows
    ]


async def _users(db, ids, now) -> list[Draft]:
    roles = defaultdict(set)
    for user_id, role in await db.execute(
        select(RoleGrant.user_id, RoleGrant.role).where(RoleGrant.user_id.in_(ids))
    ):
        roles[user_id].add(role)
    rows = await db.execute(
        select(User.id, User.name, User.email, User.platform_role, User.disabled_at, User.created_at)
        .where(User.id.in_(ids))
    )
    return [
        Draft(str(r.id), "user", readers.of_user(), r.created_at, {"title": r.name, "email": r.email},
              fixed={"role": [r.platform_role] if r.platform_role else sorted(roles[r.id]),
                     "disabled": r.disabled_at is not None})
        for r in rows
    ]


async def _secrets(db, ids, now) -> list[Draft]:
    rows = await db.execute(
        select(Secret.id, Secret.server_group_id, Secret.name, Secret.description, Secret.type, Secret.env_var,
               Secret.updated_at).where(Secret.id.in_(ids))
    )
    return [
        Draft(str(r.id), "secret", readers.of_secret(r.server_group_id), r.updated_at,
              {"title": r.name, "description": r.description or "", "env_var": r.env_var or ""},
              [str(r.server_group_id)] if r.server_group_id else [], {"kind": r.type})
        for r in rows
    ]


async def _kb_entries(db, ids, now) -> list[Draft]:
    linked = defaultdict(list)
    for entry_id, name in await db.execute(
        select(KbEntryServer.entry_id, Server.name).join(Server, Server.id == KbEntryServer.server_id)
        .where(KbEntryServer.entry_id.in_(ids)).order_by(Server.name)
    ):
        linked[entry_id].append(name)
    rows = await db.execute(
        select(KbEntry.id, KbEntry.server_group_id, KbEntry.type, KbEntry.title, KbEntry.tags,
               KbEntry.reader_user_id, KbEntry.updated_at, KbVersion.body)
        .join(KbVersion, (KbVersion.entry_id == KbEntry.id) & (KbVersion.number == KbEntry.current_version))
        .where(KbEntry.id.in_(ids))
    )
    return [
        Draft(str(r.id), "kb_entry", readers.of_kb_entry(r.type == SUMMARY, r.server_group_id, r.reader_user_id),
              r.updated_at, {"title": r.title, "body": r.body, "tags": list(r.tags), "servers": linked[r.id]},
              [str(r.server_group_id)] if r.server_group_id else [], {"kind": r.type})
        for r in rows
    ]


async def _agent_sessions(db, ids, now) -> list[Draft]:
    first = {}
    for session_id, content in await db.execute(
        select(AgentMessage.session_id, AgentMessage.content)
        .where(AgentMessage.session_id.in_(ids), AgentMessage.role == "user")
        .distinct(AgentMessage.session_id).order_by(AgentMessage.session_id, AgentMessage.seq)
    ):
        text = content.get("text") if isinstance(content, dict) else None
        first[session_id] = text if isinstance(text, str) else ""
    servers = defaultdict(set)
    for session_id, name in await db.execute(
        select(ToolCall.session_id, Approval.server_name).join(Approval, Approval.tool_call_id == ToolCall.id)
        .where(ToolCall.session_id.in_(ids))
    ):
        servers[session_id].add(name)
    rows = await db.execute(
        select(AgentSession.id, AgentSession.user_id, AgentSession.title, AgentSession.started_at,
               AgentSession.ended_at, User.name)
        .join(User, User.id == AgentSession.user_id).where(AgentSession.id.in_(ids))
    )
    return [
        Draft(str(r.id), "agent_session", readers.of_agent_session(r.user_id), r.ended_at or r.started_at,
              {"title": r.title or first.get(r.id, ""), "first_message": first.get(r.id, ""),
               "servers": sorted(servers[r.id]), "person": r.name})
        for r in rows
    ]


async def _remote_sessions(db, ids, now) -> list[Draft]:
    rows = await db.execute(
        select(RemoteSession.id, RemoteSession.server_name, RemoteSession.server_group_id, RemoteSession.account,
               RemoteSession.reason, RemoteSession.started_at, RemoteSession.ended_at, User.name)
        .join(User, User.id == RemoteSession.user_id).where(RemoteSession.id.in_(ids))
    )
    return [
        Draft(str(r.id), "remote_session", readers.of_remote_session(), r.ended_at or r.started_at,
              {"title": f"{r.account} on {r.server_name}", "servers": [r.server_name], "account": r.account,
               "reason": r.reason or "", "person": r.name}, [str(r.server_group_id)])
        for r in rows
    ]


def _command_text(kind: str, command: str) -> str:
    """A command as it is; of a file write its path, then its content or the text of its edits."""
    if kind != "file_write":
        return command
    written = json.loads(command)
    parts = [written["path"], written.get("content") or ""]
    for edit in written.get("edits") or []:
        parts += [value for value in edit.values() if isinstance(value, str)]
    return "\n".join(part for part in parts if part)


async def _proposals(db, ids, now) -> list[Draft]:
    rows = defaultdict(list)
    for r in await db.execute(
        select(Approval.tool_call_id, Approval.step, Approval.server_name, Approval.command, Approval.secret_names,
               Approval.kind, Approval.state, Approval.reason, Approval.created_at, Approval.decided_at,
               Server.server_group_id)
        .outerjoin(Server, Server.id == Approval.server_id).where(Approval.tool_call_id.in_(ids))
        .order_by(Approval.step, func.lower(Approval.server_name), Approval.id)
    ):
        rows[r.tool_call_id].append(r)
    calls = await db.execute(
        select(ToolCall.id, ToolCall.arguments, ToolCall.state, ToolCall.detail, ToolCall.created_at,
               AgentSession.user_id)
        .join(AgentSession, AgentSession.id == ToolCall.session_id).where(ToolCall.id.in_(ids))
    )
    drafts = []
    for call in calls:
        every = rows[call.id]
        if not every:  # not a proposal
            continue
        live = [r for r in every if r.state != "replaced"]
        # A replaced row still counts for who may read, as in app.approvals.views.readable.
        groups = {r.server_group_id for r in every if r.server_group_id is not None}
        asked = call.arguments.get("reason") if isinstance(call.arguments, dict) else None
        commands = list(dict.fromkeys(_command_text(r.kind, r.command) for r in live))
        reasons = [asked] if isinstance(asked, str) else []
        reasons += dict.fromkeys(r.reason for r in live if r.reason)
        when = max(t for r in every for t in (r.created_at, r.decided_at) if t is not None)
        drafts.append(Draft(
            str(call.id), "proposal", readers.of_proposal(groups, call.user_id), when,
            {"title": commands[0] if commands else "", "commands": commands,
             "servers": list(dict.fromkeys(r.server_name for r in live)),
             "secret_names": sorted({name for r in live for name in r.secret_names}), "reason": reasons},
            sorted(str(g) for g in groups), {"state": proposal_state(call, live)},
        ))
    return drafts


def _audit_command(detail: dict | None, change: dict | None) -> str:
    found = (detail or {}).get("command")
    if not isinstance(found, str):
        changed = (change or {}).get("command")
        found = changed.get("after") if isinstance(changed, dict) else None
    return found if isinstance(found, str) else ""


async def _audit_events(db, ids, now) -> list[Draft]:
    e = AuditEvent
    rows = await db.execute(
        select(e.seq, e.time, e.actor_type, e.actor_id, e.actor_name, e.on_behalf_of_id, e.on_behalf_of_name,
               e.action, e.target_type, e.target_id, e.target_name, e.context, e.reason, e.change, e.result,
               e.result_detail).where(e.seq.in_(ids), e.time >= audit_since(now))
    )
    drafts = []
    for r in rows:
        context = r.context or {}
        groups = {context.get("server_group_id"), r.target_id if r.target_type == "server_group" else None} - {None}
        drafts.append(Draft(
            str(r.seq), "audit_event",
            readers.of_audit_event(r.actor_type, r.actor_id, r.on_behalf_of_id, context, r.target_type, r.target_id),
            r.time,
            {"title": f"{r.action} {r.target_name or ''}", "actor": r.actor_name,
             "on_behalf_of": r.on_behalf_of_name or "", "target": r.target_name or "", "reason": r.reason or "",
             "command": _audit_command(r.result_detail, r.change)},
            sorted(groups), {"action": r.action, "result": r.result},
        ))
    return drafts


Builder = Callable[[AsyncSession, list, datetime], Awaitable[list[Draft]]]
BUILDERS: dict[str, Builder] = {
    "server": _servers, "server_group": _groups, "kb_entry": _kb_entries, "agent_session": _agent_sessions,
    "remote_session": _remote_sessions, "proposal": _proposals, "secret": _secrets, "user": _users,
    "audit_event": _audit_events,
}
_KEYS = {
    "server": Server.id, "server_group": ServerGroup.id, "kb_entry": KbEntry.id, "agent_session": AgentSession.id,
    "remote_session": RemoteSession.id, "proposal": ToolCall.id, "secret": Secret.id, "user": User.id,
    "audit_event": AuditEvent.seq,
}


def _all(entity: str, now: datetime) -> list:
    """The conditions that select every item of the entity that has a document."""
    if entity == "proposal":
        return [exists(select(Approval.id).where(Approval.tool_call_id == ToolCall.id))]
    if entity == "audit_event":
        return [AuditEvent.time >= audit_since(now)]
    return []


async def build(db: AsyncSession, entity: str, ids: Sequence[str], now: datetime) -> dict[str, Draft]:
    """The drafts by ID. An ID that is not in the result has no document any more."""
    keys = [int(i) if entity == "audit_event" else UUID(i) for i in ids]
    return {draft.id: draft for draft in await BUILDERS[entity](db, keys, now)}


async def page(db: AsyncSession, entity: str, after: str | None, limit: int, now: datetime) -> list[str]:
    """The next IDs of the entity, in the order of its key."""
    key, where = _KEYS[entity], _all(entity, now)
    if after is not None:
        where.append(key > (int(after) if entity == "audit_event" else UUID(after)))
    return [str(i) for i in await db.scalars(select(key).where(*where).order_by(key).limit(limit))]


async def count(db: AsyncSession, index: str, now: datetime) -> int:
    """How many documents the index should hold."""
    total = 0
    for entity, name in INDEX_OF.items():
        if name == index:
            total += await db.scalar(select(func.count(_KEYS[entity])).where(*_all(entity, now)))
    return total
```

### C8. `app/indexer/outbox.py`

```python
"""Takes due outbox rows, writes the items they name as they are now, and marks a row done only once Meilisearch has
done it. A failure plans the next try: 2 seconds, doubling to 5 minutes, for as long as it takes."""

import logging
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.indexer import documents
from app.search.client import Meili, MeiliRefused, MeiliUnavailable, TaskFailed
from app.search.indexes import next_name
from app.search.models import EXPANDING
from app.vault.crypto import VaultError

logger = logging.getLogger("app.indexer")
BATCH = 500
VAULT_UNAVAILABLE = "vault_unavailable"

_DUE = text(
    "SELECT id, entity, entity_id, hide_first FROM search_outbox"
    " WHERE done_at IS NULL AND next_try_at <= now() ORDER BY id LIMIT :limit"
)
_DONE = text("UPDATE search_outbox SET done_at = now(), task_uid = :task, last_error = NULL WHERE id = ANY(:ids)")
_RETRY = text(
    "UPDATE search_outbox SET attempts = attempts + 1, last_error = :error,"
    " next_try_at = now() + make_interval(secs => LEAST(2 * power(2, LEAST(attempts, 8)), 300))"
    " WHERE id = ANY(:ids)"
)
# What an expanding row stands for. INSERT ... SELECT: one statement, however many documents follow.
_EXPAND = {
    "server_and_linked": (
        "SELECT 'server', :id, :hide",
        "SELECT 'kb_entry', entry_id::text, false FROM kb_entry_servers WHERE server_id = CAST(:id AS uuid)",
        "SELECT DISTINCT 'proposal', tool_call_id::text, :hide FROM approvals WHERE server_id = CAST(:id AS uuid)",
    ),
    "group_and_servers": (
        "SELECT 'server_group', :id, false",
        "SELECT 'server', id::text, false FROM servers WHERE server_group_id = CAST(:id AS uuid)",
    ),
    "proposal_and_session": (
        "SELECT 'proposal', :id, false",
        "SELECT 'agent_session', session_id::text, false FROM tool_calls WHERE id = CAST(:id AS uuid)",
    ),
}
Item = tuple[str, str]  # entity, ID
```

`Outbox(sessions, meili)` has one public method, `async def drain(self, beside: frozenset[str] = frozenset()) -> int`, which returns how many rows it took. `beside` names the indexes that have a `_next` now. It works in this order:

1. Read due rows (`_DUE`) in a transaction of its own. No rows: return 0.
2. For each row whose entity is in `EXPANDING`, run its `_EXPAND` selects as `INSERT INTO search_outbox (entity, entity_id, hide_first) <select>` and mark the row done, all in one transaction. `:id` and `:hide` are bound with `CAST(:id AS text)` and `CAST(:hide AS boolean)` where PostgreSQL cannot infer a type. The new rows are taken by the next `drain`.
3. Group the other rows by item. An item is hidden first when any of its rows says so.
4. In a new transaction, begun after step 1's read, call `documents.build` once per entity. An item without a draft is gone.
5. Call `documents.finished` on all drafts. On `VaultError`, send only the deletes: gone items, whose rows are then done, and `hide_first` items, whose rows are then retried with `vault_unavailable`. Retry all other rows with the same code.
6. For each index, call `_send(index, docs, gone, beside)`: to the live index, and to `next_name(index)` when the index is in `beside`, enqueue the delete, then the write, and wait for both. It returns the last task's uid.
7. On `TaskFailed` or `MeiliRefused`, send that index's items one by one. An item that fails alone is retried with the error's code, and one line is logged with its entity and ID. If the item was `hide_first`, its document is deleted.
8. On `MeiliUnavailable`, retry the index's rows with the code and go on to the next index. `MeiliForbidden` is raised: the process ends and starts again.
9. Mark rows with `_DONE` or `_RETRY`, by the row IDs read in step 1 only. A change made meanwhile has a row of its own.

### C9. `app/indexer/rebuild.py`

```python
@dataclass
class Build:
    id: UUID
    reason: str
    indexes: tuple[str, ...]
    began: datetime                      # built_at of the finished indexes
    created: dict[str, str]              # index -> createdAt of its _next
    queue: list[tuple[str, str | None]]  # (entity, the last ID written)
    progress: dict[str, list[int]]       # index -> [written, total]
    answered: float                      # time.monotonic() of the last step that got through
```

`Rebuilder(sessions, meili)`:

| Method | What it does |
|---|---|
| `beside` (property) | The current build's indexes, or an empty frozenset |
| `ensure_live()` | Creates each live index that is missing, with `INDEXES[name].settings()`, and waits. Runs before any outbox write, because Meilisearch creates an unknown index by itself, without settings |
| `check()` | `ensure_live()`, then asks for what is needed: no `search_indexes` row → `first_start`; another settings version → `settings_changed`; another `createdAt` than `index_created_at` → `drift` |
| `ask(reason, indexes)` | Adds one `search_rebuilds` row, `asked_by = 'indexer'`, without the indexes a waiting or running request already covers. Nothing left: no row |
| `resume()` | At the start: puts a `running` request back to `waiting` with no progress |
| `step() -> bool` | Does one piece of work, below. False when there is nothing to do or nothing answers |

`step()` does exactly one of these:

1. **Take:** the oldest waiting request becomes `running`. For each index, delete `<name>_next` if it exists, create it, set its settings, wait, and keep its `createdAt`. Totals come from `documents.count`.
2. **Page:** `documents.page` with 500 IDs of the current entity, `build`, `finished`, write to `_next` only, wait, move on, save `progress`. On `TaskFailed` or `MeiliRefused` the page is sent one by one. A document that fails alone is skipped, logged by type and ID, and gets an outbox row.
3. **Finish:** swap all pairs in one request, wait, and compare each live index's `createdAt` with `created`. All equal: in one transaction upsert `search_indexes` (`settings_version`, `built_at = began`, `documents`, `index_created_at`; `checked_at` only on insert), set the request `done`, and call `record()` last. Then delete the `_next` indexes, which now hold the old data. A swap whose answer was lost is never sent again: the comparison decides, and a mismatch fails the build with `swap_not_applied`.

A failed build sets `state = 'failed'` and `error`, records the event with `Result.FAILURE`, and deletes the `_next` indexes when it can. `MeiliUnavailable` and `VaultError` in steps 1 and 2 leave the build as it is and return False. After `GIVE_UP = 600` seconds without getting through, the build fails with that error's code.

The event, in `app/search/actions.py`:

```python
SEARCH_REINDEXED = "search.reindexed"
INDEXER = Actor.system("indexer")


def reindexed(reason: str, asked_by: str, counts: dict[str, int], error: str | None = None) -> Event:
    detail = {"cause": reason, "asked_by": asked_by, "documents": counts}
    if error is not None:
        detail["error"] = error
    result = Result.SUCCESS if error is None else Result.FAILURE
    return Event(action=SEARCH_REINDEXED, actor=INDEXER, result=result, result_detail=detail)
```

### C10. `app/indexer/nightly.py`

`last_due(now)` gives the newest 03:00 UTC that is not after `now`. `Nightly(sessions, meili, rebuilder)` has `async def step(self, now: datetime) -> None`, called only when the outbox and the rebuilder had nothing to do:

1. Return unless `search_indexes` has a row for each of the seven indexes and the oldest `checked_at` is before `last_due(now)`.
2. Once per run: `delete_where("audit", f"updated_at < {int(audit_since(now).timestamp())}")` and wait; delete outbox rows with `done_at < now() - interval '7 days'`; when a `secrets.value_set_at` is after the oldest `built_at`, `ask("secret_changed", all indexes)`, set every `checked_at` and end the run.
3. Compare: for each index with no waiting outbox row of its own entities or of an expanding entity, compare `meili.count` with `documents.count`. Keep those that differ, and the time.
4. At a call at least `AGAIN_AFTER = 60` seconds later, compare the kept ones again. Those that still differ go to `ask("drift", ...)`.
5. Set every `checked_at`. A run cut short by a restart starts again, because `checked_at` was not set.

### C11. `app/indexer/start.py` and `__main__.py`

`start.py` is the container's entrypoint:

```python
async def ensure_keys(meili: Meili) -> None:
    """Both keys as app.search.keys describes them. A key's rights cannot be changed, so another one is replaced."""
    for key in KEYS.values():
        found = await meili.key(key.uid)
        if found is not None:
            same = (sorted(found["actions"]) == sorted(key.actions)
                    and sorted(found["indexes"]) == sorted(key.indexes))
            if same:
                continue
            await meili.delete_key(key.uid)
        await meili.create_key(key.body())


def main() -> None:
    # MEILI_URL and MEILI_MASTER_KEY from the environment; a missing one ends with status 1 and names the variable.
    # Runs ensure_keys, trying again every 2 seconds on MeiliUnavailable and touching the heartbeat file each time.
    # MeiliForbidden ends with status 1: "Meilisearch refused MEILI_MASTER_KEY: restart meilisearch, backend and indexer".
    environment = {name: v for name, v in os.environ.items() if name != "MEILI_MASTER_KEY"}
    environment["MEILI_KEY"] = value(master_key, INDEXER)
    # A new process image: popping the variable would leave it in /proc/1/environ.
    os.execvpe(sys.executable, [sys.executable, "-m", "app.indexer"], environment)
```

`__main__.py`:

```python
CHECK_EVERY = 300.0
STUCK_AFTER = 300.0


@dataclass
class Pulse:
    turned: float = field(default_factory=time.monotonic)


async def work(stop: asyncio.Event, sessions, meili: Meili, pulse: Pulse, *, pause: float = 1.0) -> None:
    outbox, rebuilder = Outbox(sessions, meili), Rebuilder(sessions, meili)
    nightly = Nightly(sessions, meili, rebuilder)
    resumed, checked = False, float("-inf")
    while not stop.is_set():
        busy = False
        try:
            if not resumed:
                await rebuilder.resume()
                resumed = True
            if time.monotonic() - checked >= CHECK_EVERY:
                await rebuilder.check()
                checked = time.monotonic()
            busy = await outbox.drain(rebuilder.beside) > 0
            busy = await rebuilder.step() or busy
            if not busy:
                await nightly.step(datetime.now(UTC))
        except MeiliForbidden:
            raise
        except (MeiliError, VaultError, SQLAlchemyError, OSError) as error:
            logger.warning("The indexer's turn failed (%s), trying again", type(error).__name__)
        pulse.turned = time.monotonic()
        if not busy:
            with suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), pause)
```

`serve(stop, settings, sessions)` waits for the database as the agent worker does and starts `heartbeat(path, pulse)`, which touches the file every 10 seconds while the last turn is under `STUCK_AFTER` old. It then takes advisory lock 4805 (`INDEXER = 4805` in `app/kb/loops.py`) with `one_at_a_time`, trying every 5 seconds while another indexer holds it, and runs `work`. `main()` follows `app/agents/worker/__main__.py`: SIGTERM stops it, any other end is status 1. It sets the `httpx` logger to WARNING. `health.py` follows `app/agents/worker/health.py` with `indexer_heartbeat_file`.

### C12. Compose

```yaml
  meilisearch:
    # The search index: a copy of what PostgreSQL holds, which the indexer writes and only the backend searches. It is
    # on core only and publishes no port. Its data folder carries the version: a later version starts empty and the
    # indexer fills it, instead of refusing an older folder. Change the version in both lines.
    image: getmeili/meilisearch:v1.60.2
    restart: unless-stopped
    environment:
      MEILI_ENV: production
      MEILI_NO_ANALYTICS: "true"
      MEILI_DB_PATH: /meili_data/v1.60.2
      MEILI_MASTER_KEY: ${MEILI_MASTER_KEY:?MEILI_MASTER_KEY is not set. Run make up or see .env.example}
    volumes:
      - meili_data:/meili_data
    networks: [core]
    healthcheck:
      test: ["CMD", "wget", "-q", "-O", "/dev/null", "http://127.0.0.1:7700/health"]
      <<: *healthcheck-timing

  indexer:
    # The backend's image with another command: it reads the changes the database's triggers noted, redacts each text
    # through the vault door and writes it to Meilisearch. It works its own key out of the master key at the start and
    # drops the master key before it works. Run one indexer: a second one waits for the first.
    image: ghcr.io/mmhy2003/megooitadmin-backend:${MEGOOITADMIN_VERSION:-latest}
    restart: unless-stopped
    entrypoint: ["python", "-m", "app.indexer.start"]
    environment:
      DATABASE_URL: postgresql+asyncpg://megooitadmin_indexer:${POSTGRES_INDEXER_PASSWORD:?POSTGRES_INDEXER_PASSWORD is not set. Run make up or see .env.example}@db:5432/megooitadmin
      MEILI_URL: http://meilisearch:7700
      MEILI_MASTER_KEY: ${MEILI_MASTER_KEY:?MEILI_MASTER_KEY is not set. Run make up or see .env.example}
      VAULT_TOKEN: ${VAULT_TOKEN_INDEXER:?VAULT_TOKEN_INDEXER is not set. Run make up or see .env.example}
      VAULT_DOOR_URL: http://vault-door:8101
    networks: [core, vault]
    depends_on:
      backend: { condition: service_healthy }
      executor: { condition: service_healthy }
      meilisearch: { condition: service_healthy }
    healthcheck:
      test: ["CMD", "python", "-m", "app.indexer.health"]
      <<: *healthcheck-timing
```

`backend` gains `DATABASE_INDEXER_URL`, `MEILI_URL` and `MEILI_MASTER_KEY`, and does not depend on `meilisearch`. In `docker-entrypoint.sh`, before the `unset`:

```sh
# The server may only search: it gets the search key, worked out of the master key, and never the master key.
if [ -n "${MEILI_MASTER_KEY:-}" ]; then
    MEILI_KEY="$(python -m app.search.keys search)"
    export MEILI_KEY
fi
```

`DATABASE_INDEXER_URL` and `MEILI_MASTER_KEY` join the `unset`.

---

## Steps

### 1. Meilisearch in the test sets, its client, and the design's open facts proven

**Files:** new `tools/test-services/docker-compose.meilisearch.yml`, `backend/app/search/{__init__,client}.py`, `backend/tests/search/test_client.py`; changed `megoocolab.toml`, `backend/tests/conftest.py`, `backend/tests/test_worker_sets.py`, `AGENTS.md`.

1. Service file: `getmeili/meilisearch:v1.60.2` with the environment and healthcheck of C12, `MEILI_MASTER_KEY: ${TEST_MEILI_MASTER_KEY}`, port `127.0.0.1:${MEILI_PORT}:7700`, interval 2s, timeout 5s, retries 60, no volume.
2. `megoocolab.toml`: in `test` and `test-1` … `test-7`, add the Compose file, the port `MEILI_PORT`, `TEST_MEILI_URL = "http://localhost:${MEILI_PORT}"` and a throwaway `TEST_MEILI_MASTER_KEY` of 40 letters. Name Meilisearch in the description of `test`.
3. `conftest.py`: `pytest_configure` requires both variables. Add a fixture `meili_master`, a `Meili` with the master key that deletes every index before the test. Extend `test_every_test_set_names_each_roles_url` with both variables, and the line in `AGENTS.md` that lists the set's variables.
4. Write `test_client.py`, then C1:
   - `test_a_keys_value_is_the_hmac_of_its_id_under_the_master_key`
   - `test_one_request_swaps_two_pairs`
   - `test_a_swap_with_a_missing_index_changes_no_pair`
   - `test_the_creation_time_follows_a_swap`
   - `test_a_key_of_named_indexes_may_swap_them_and_no_other`
   - `test_a_missing_index_is_created_by_a_write` (why `ensure_live` exists)
   - `test_a_failed_task_raises_its_code_and_nothing_of_the_document` (a document with `"_geo": "bad"`)
   - `test_no_answer_a_403_a_404_and_a_400_raise_their_own_errors` (with `httpx.MockTransport`)

**Run:** `megoocolab-runner services run test -- uv run pytest -q tests/search/test_client.py tests/test_worker_sets.py`. First: `ModuleNotFoundError: app.search`. After: all pass.

The set becoming healthy proves `wget`, `MEILI_NO_ANALYTICS: "true"` and the versioned `MEILI_DB_PATH`. **If the key fact, the swap or the creation time is not as stated, stop and ask the owner:** decision 2 or the swap check then changes.

**Commit:** `feat(search): a client for Meilisearch, proven against the pinned image`

### 2. Reader lists and a person's tokens

**Files:** new `backend/app/search/readers.py`, `backend/tests/search/test_readers.py`.

Tests, with `Access` objects built in memory: tokens of an Owner, an Auditor, an Admin, an Operator, an Admin without Manage secrets, and a person without a group; the list of each document type; a summary without a reader is `["platform"]`; a system actor's ID is no reader; an event on a server group names that group's Admins. Then write C2.

**Run:** `megoocolab-runner services run test -- uv run pytest -q tests/search/test_readers.py`. First: `ImportError: readers`. After: pass.

**Commit:** `feat(search): who may find a document`

### 3. The seven indexes and the two keys

**Files:** new `backend/app/search/{indexes,keys}.py`, `backend/tests/search/{test_indexes,test_keys}.py`.

- `test_indexes.py`: exactly the seven names; every index searches `title` first; `readers` is filterable and never searchable; Meilisearch accepts each index's settings and returns them unchanged.
- `test_keys.py`: a fixed vector (master key `"m" * 32`, value computed in the test with `hmac`); the two IDs are version 4 UUIDs and differ; the search key's only action is `search` and it names no `_next`; the indexer key has no action that starts with `keys.` or is `*`; `python -m app.search.keys search` prints the value alone, status 1 without the variable, status 2 for another name; Meilisearch accepts both bodies and returns the values worked out.

Then write C3 and C4.

**Run:** `megoocolab-runner services run test -- uv run pytest -q tests/search/test_indexes.py tests/search/test_keys.py`. First: `ImportError`. After: pass.

**Commit:** `feat(search): the indexes, and keys worked out of the master key`

### 4. Tables, the indexer's role and its password (migration 0042)

**Files:** new `backend/migrations/versions/0042_search_tables.py`, `backend/app/search/models.py`; changed the module that imports every model for Alembic, `backend/app/vault/models.py` (`OPENING_CALLERS`), `backend/app/core/{config,db_roles}.py`, `backend/docker-entrypoint.sh`, `megoocolab.toml`, `tools/test-services/docker-compose.image.yml`, `backend/tests/{conftest,test_db_roles,test_settings,test_container,test_worker_sets}.py`, `backend/tests/security/test_db_privileges.py`, `AGENTS.md`.

1. Privilege suite first: `INDEXER_ROLE`, `INDEXER_GRANTS`, `INDEXER_COLUMN_GRANTS` from C5; the three tables in `API_GRANTS`; the role in the three tests that cover agent, gateway and relay. New `test_the_indexer_role_cannot_read_a_value_a_password_hash_or_an_authenticator_secret`, over `secret_values.ciphertext`, `users.password_hash`, `users.totp_secret`, `agent_profiles.api_key`, `remote_sessions.recording_key`, `executions.output`. Extend the vault opening caller test with `indexer`.
2. Migration and models from C5.
3. `db_roles.py`: `INDEXER_ROLE`, `sync_indexer_role_password` for `DATABASE_INDEXER_URL`, `main()` and docstring, in the relay's pattern, with the message "so the indexer cannot sign in." Add the relay's five tests for the indexer.
4. `config.py`: `database_indexer_url`, `vault_token_indexer`, `meili_url`, `meili_key` (all default None, `repr=False` on the URL, token and key) and `indexer_heartbeat_file = "/tmp/megooitadmin-indexer.heartbeat"`, with default and repr tests.
5. Test sets: `TEST_DATABASE_INDEXER_URL` with user `megooitadmin_indexer` and password `megooitadminindexer`; in the image set `DATABASE_INDEXER_URL` for the backend and `IMAGE_INDEXER_DATABASE_URL`. `conftest.py`: the variable, `upgrade_to_head`, and `indexer_sessions` as `relay_sessions`.
6. Entrypoint: `DATABASE_INDEXER_URL` joins the `unset`, the comment and the `echo`. `test_container.py`: the role signs in, and the server does not hold the URL.

**Run:**
- `megoocolab-runner services run test -- uv run pytest -q tests/security/test_db_privileges.py tests/test_db_roles.py tests/test_settings.py tests/test_worker_sets.py`. First: `ImportError: INDEXER_ROLE`. After: pass.
- `megoocolab-runner services run migrate -- sh -c 'uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head'`: no error.
- `megoocolab-runner services run image -- uv run pytest -m docker -k "role or urls"`: pass.

**Commit:** `feat(search): the outbox tables and the indexer's restricted role`

### 5. Triggers that note every change (migration 0043)

**Files:** new `backend/migrations/versions/0043_search_triggers.py`, `backend/tests/indexer/{conftest,test_triggers}.py`, `backend/tests/indexer_helpers.py`.

`indexer_helpers.outbox()` returns `(entity, entity_id, hide_first)` of the rows not done, in order; `forget_outbox()` deletes all rows. `tests/indexer/conftest.py` has `clean_search`: `clean_auth`, then the three tables emptied as the owner.

Tests:
- One parametrized test over every line of C6's table: make the item with the existing helpers, `forget_outbox()`, run the statement, compare the exact rows.
- `test_a_change_that_no_document_shows_adds_no_row`: a host key, `kb_entries.search`, `users.failed_attempts`, `remote_sessions.recording_bytes`.
- `test_a_tool_call_without_an_approval_adds_no_row`
- `test_a_deleted_server_notes_its_entries_and_hides_its_proposals` (cascades)
- `test_a_bulk_update_notes_each_row`
- `test_a_rolled_back_change_leaves_no_row`
- `test_each_service_role_writes_through_the_trigger_without_a_right_on_the_outbox`: the API, gateway and agent roles each change an indexed table with `SET LOCAL ROLE`.
- `test_every_table_the_indexer_reads_has_a_trigger`: the tables on which `megooitadmin_indexer` holds a column `SELECT` grant, less `UNTRIGGERED`, all have a trigger of `search_outbox_add` or `search_outbox_add_call` in `pg_trigger`. `UNTRIGGERED = {"agent_messages": "a session's first message is written with the session", "kb_versions": "a new version changes its entry"}`.

**Run:** `megoocolab-runner services run test -- uv run pytest -q tests/indexer/test_triggers.py tests/audit`. First: every case finds no row. After: pass. Then the migration's down and up, as in step 4.

**Commit:** `feat(search): triggers note each change of an indexed table`

### 6. The vault door's sixth required caller, and the three new values

`indexer` becomes required, so the values the executor needs come in the same commit.

**Files:** `backend/app/executor/{vault_auth,openings}.py`, `docker-compose.yml` (executor only), `Makefile`, `.env.example`, `tools/stacks/{dev,e2e}.env`, `megoocolab.toml` (`stack` set), `backend/tests/{vault_door_helpers,test_makefile,test_container,test_stack}.py`, `backend/tests/executor/{test_vault_auth,test_executor_process}.py`, `backend/tests/security/test_canary.py`.

1. Tests first. `vault_door_helpers.py`: `INDEXER_TOKEN = "i" * 40` and `vault_settings()`. `test_vault_auth.py`: six good tokens pass, a missing indexer token stops the executor. `test_canary.py`: `("indexer", INDEXER_TOKEN, set())` in `callers_allowed`. New in the vault door's redaction tests: the indexer gets a vault-wide redaction and 403 `not_allowed` for `redaction`, `group-redaction` and the export signature.
2. `CALLERS` gains `"indexer"`, `ALLOWED["indexer"] = frozenset({VAULT_REDACTION})`; docstrings say six required callers.
3. `Makefile`: three values after `LAUNCHER_TOKEN`, in the `printf`s, the check (`{896}` becomes `{1056}`, three more `%s`), three append blocks and the comment above the rule:
   - `POSTGRES_INDEXER_PASSWORD`, 32 hex: "Added POSTGRES_INDEXER_PASSWORD to .env: the indexer reads what search shows as the restricted role megooitadmin_indexer."
   - `VAULT_TOKEN_INDEXER`, 64 hex: "Added VAULT_TOKEN_INDEXER to .env: the indexer asks the executor's vault door with it."
   - `MEILI_MASTER_KEY`, 64 hex: "Added MEILI_MASTER_KEY to .env: Meilisearch, the backend and the indexer work out the search keys with it."
4. `test_makefile.py`: `INDEXER_LINES`, `INDEXER_ADDED`, `COMPLETE_INDEXER` after `RELAY_*` in every test that lists them; the first test becomes `test_the_env_rule_writes_nine_passwords_eleven_tokens_and_keys_only_its_owner_can_read` with counts 9 and 12, named to match; a parametrized test of each missing line; the stack files hold the three values.
5. `.env.example` (header and three commented entries), the two stack files and the `stack` set with throwaway values, `VAULT_TOKEN_INDEXER` in the executor's environment.
6. `test_stack.py`: `VAULT_TOKENS` and `test_only_the_executor_holds_the_five_vault_tokens`, renamed to six. `test_container.py`: `VAULT_TOKENS`.

**Run:** `megoocolab-runner services run test -- uv run pytest -q -n auto tests/executor tests/test_makefile.py tests/security/test_canary.py`. First: `VAULT_TOKEN_INDEXER` is missing from the results. After: pass. Then `megoocolab-runner services run image -- uv run pytest -m docker -k executor` and `megoocolab-runner services run stack -- uv run pytest -m stack -k vault`.

**Commit:** `feat(vault): the indexer may ask for vault-wide redaction and nothing else`

### 7. Documents of servers, groups, users and secrets

**Files:** new `backend/app/indexer/{__init__,documents}.py`, `backend/tests/indexer/test_documents.py`.

Write C7's `Draft`, `audit_since`, `finished`, the four builders, `BUILDERS` and `_KEYS` with those four entities, `build`, `page` and `count`. All tests read through `indexer_sessions`, so a missing grant fails.

Tests: each type's whole document, compared as a dict; a deleted item is not in `build`; `page` returns every ID once over pages of 2; `count("servers")` adds groups; a stored secret's value in a server's role comes out as `[REDACTED:NAME]`; secret-like text comes out as `[SECRET-LIKE]`; a title is cut after redaction, so a value across the cut leaves no part of itself; a text above `MAX_BODY` is left out, and the log names the type and ID only; `finished` raises `VaultError` with `refusing_door()`; readers and IDs are unchanged by redaction.

**Run:** `megoocolab-runner services run test -- uv run pytest -q tests/indexer/test_documents.py`. First: `ModuleNotFoundError: app.indexer`. After: pass.

**Commit:** `feat(indexer): documents of servers, groups, users and secrets`

### 8. Documents of knowledge base entries and sessions

**Files:** `backend/app/indexer/documents.py`, `backend/tests/indexer/test_documents.py`.

Add `_kb_entries`, `_agent_sessions` and `_remote_sessions` from C7 to `BUILDERS` and `_KEYS`. Tests: a group entry, a platform entry and a summary (`make_summary`) with their readers; the body is the current version's after a second save; linked servers by their names of now; an agent session's title, first message, the servers of its approvals and its person; a session without a title takes its first message's; a remote session's fields, before and after it ends.

**Run:** `megoocolab-runner services run test -- uv run pytest -q tests/indexer/test_documents.py`. First: `KeyError: 'kb_entry'`. After: pass.

**Commit:** `feat(indexer): documents of entries and sessions`

### 9. Documents of proposals and audit events

**Files:** `backend/app/indexer/documents.py`, `backend/tests/indexer/test_documents.py`.

Add `_command_text`, `_proposals`, `_audit_command`, `_audit_events` and `_all` from C7. Tests: one document for a proposal of two servers and two steps, each command once; a file write shows its path and text; an edited command shows the new command only, while the replaced row still counts for the readers; the state equals `proposal_state` for each of its six values; a rejected proposal's reason; a tool call without an approval has no document; an audit event's command from `result_detail` and from `change`; an event older than `audit_since` has none and is not counted; `page` over audit events follows numbers, not text (9 before 10).

**Run:** `megoocolab-runner services run test -- uv run pytest -q tests/indexer/test_documents.py`. First: `KeyError: 'proposal'`. After: pass.

**Commit:** `feat(indexer): documents of proposals and audit events`

### 10. Reader lists equal what the pages show

**Files:** new `backend/tests/indexer/test_readers_match_pages.py`; `backend/app/search/readers.py` only if a case fails.

One world: two groups with a server and a secret each, a platform secret; a group entry each, a platform entry, a summary; agent sessions and proposals of two people; a remote session; audit events of each kind of reader. People: Owner, Auditor, Admin of group one, Admin of group one without Manage secrets, Operator of group one, a person with both groups, a person with none.

Parametrized over person and index: the IDs of the documents whose `readers` meet `tokens_of(access)` equal the IDs from the page's own code:

| Index | The page's code |
|---|---|
| `servers` | `inventory.servers.list_servers`; for groups, `access.sees` |
| `kb` | `kb.service.can_read` for each entry |
| `sessions` | `GET /api/agent-sessions/{id}` and `GET /api/remote-sessions/{id}`, 200 or not |
| `approvals` | `approvals.views.read_proposal` for each proposal |
| `secrets` | `vault.secrets.list_secrets` |
| `users` | `GET /api/users`, 200 or 403 |
| `audit` | `audit.reading.scope` |

Take the exact paths and signatures from the routers. Build `Access` as `kb_helpers.person_author` does. A guard test asserts that every index has at least one document that some person finds and another does not.

**Run:** `megoocolab-runner services run test -- uv run pytest -q tests/indexer/test_readers_match_pages.py`. This step tests code from steps 2 and 7 to 9, so it may pass at once. To see it fail, first run it with `of_proposal` returning `group` instead of `group_admin` tokens, then put it back.

**Commit:** `test(indexer): a person finds exactly what the pages open for them`

### 11. The outbox: changes reach Meilisearch

**Files:** new `backend/app/indexer/outbox.py`, `backend/tests/indexer/test_outbox.py`; `backend/tests/indexer/conftest.py`.

Fixture `search`: `clean_search`, `vault_door`, `meili_master`, both keys created from `KEYS`, the seven live indexes with their settings; it gives a `Meili` with the indexer key. `indexer_helpers.found(index, q)` returns the IDs a search with the search key finds. `indexer_helpers.drained(outbox)` calls `drain` until it returns 0.

Write C8 without point 7 and without the `VaultError` branch of point 5. Tests:
- added, changed and deleted items of each entity are found or gone after `drained`
- `test_two_rows_of_one_item_write_it_once`
- a renamed server brings its entries and proposals, a renamed group its servers, a new approval its session
- `test_more_rows_than_a_batch_are_all_done`, with `BATCH` set to 3
- rows are marked done with their task's uid
- `test_a_change_made_while_a_batch_runs_keeps_its_own_row`
- `test_with_a_next_index_beside_both_get_the_change`

**Run:** `megoocolab-runner services run test -- uv run pytest -q tests/indexer/test_outbox.py`. First: `ModuleNotFoundError: app.indexer.outbox`. After: pass.

**Commit:** `feat(indexer): changes reach the index through the outbox`

### 12. The outbox when something fails

**Files:** `backend/app/indexer/outbox.py`, new `backend/tests/indexer/test_outbox_failures.py`.

Add points 5 (door), 7 and 8 of C8. Tests:
- `test_while_meilisearch_is_down_rows_wait_and_then_go_through`: a `Meili` whose transport refuses, then the real one
- `test_the_next_try_doubles_from_2_seconds_to_5_minutes`: `next_try_at - now()` over ten failures
- `test_one_bad_document_does_not_hold_the_others`: `finished` patched to add `"_geo": "bad"` to one document; the others are done, the bad row waits with its code, and the log holds its ID and none of its text
- `test_while_the_door_is_down_no_text_is_written_and_deletions_go_through`
- `test_a_server_moved_while_the_door_is_down_is_hidden_at_once_and_returns`: also its proposals; found again with the new group's readers once the door answers
- `test_a_crash_before_marking_writes_the_same_document_again`: `_DONE` raises once; the next `drain` ends with one document
- `test_a_refused_key_is_raised_and_leaves_the_rows_as_they_were`

**Run:** `megoocolab-runner services run test -- uv run pytest -q tests/indexer/test_outbox.py tests/indexer/test_outbox_failures.py`. First: `VaultUnavailable` and `TaskFailed` come out of `drain`. After: pass.

**Commit:** `feat(indexer): retries, hiding first and one bad document alone`

### 13. Rebuilding beside the live index

**Files:** new `backend/app/indexer/rebuild.py`, `backend/app/search/actions.py`, `backend/tests/indexer/test_rebuild.py`; changed `backend/app/audit/catalog.py`, `backend/tests/audit/test_catalog.py`, `backend/tests/security/test_audit_coverage.py`.

Write C9 without `ensure_live`, `check` and `resume`. `catalog.py`: `Category("search", "Search", ("search",))` and `"indexer"` in `SYSTEM_COMPONENTS`. `WITHOUT_A_ROUTE` names `test_a_rebuild_is_audited_with_its_cause_counts_and_result`.

Tests, with `PAGE = 2`: a rebuild of all seven fills them from PostgreSQL and removes what is gone; one of a single index leaves the others' creation times; the `_next` indexes are gone afterwards; `search_indexes` holds version, start time, count and creation time; the event with cause, counts and result, for a success and a failure; progress grows page by page; a bad document is skipped and waits in the outbox; a leftover `_next` is removed first; a swap that did nothing (`swap` patched to return a finished task's uid) fails with `swap_not_applied` and leaves the live index; a door that is down pauses the build, which then goes on; after `GIVE_UP` it fails with the code.

**Run:** `megoocolab-runner services run test -- uv run pytest -q tests/indexer/test_rebuild.py tests/audit/test_catalog.py tests/security/test_audit_coverage.py`. First: `ModuleNotFoundError: app.indexer.rebuild`. After: pass.

**Commit:** `feat(indexer): rebuild an index beside the live one and swap it in`

### 14. Starting right, and searching during a rebuild

**Files:** `backend/app/indexer/rebuild.py`, new `backend/tests/indexer/test_rebuild_live.py`.

Add `ensure_live`, `check` and `resume`. Tests:
- on an empty Meilisearch, `check` creates seven indexes with settings and asks once, `first_start`
- a raised version asks `settings_changed` for that index alone; another creation time asks `drift`; a second `check` adds nothing
- `resume` puts a running request back, and the rebuild then ends well from the beginning
- `test_searches_during_a_rebuild_never_fail_or_come_back_empty_and_no_change_is_lost`: 60 servers, `PAGE = 5`; one task searches in a loop with the search key and records errors and empty answers; between steps the test adds, renames, moves and deletes servers and drains with `rebuilder.beside`; at the end no error, no empty answer, and the index's documents equal PostgreSQL's

**Run:** `megoocolab-runner services run test -- uv run pytest -q tests/indexer/test_rebuild.py tests/indexer/test_rebuild_live.py`. First: `AttributeError: 'Rebuilder' object has no attribute 'check'`. After: pass.

**Commit:** `feat(indexer): find at the start what must be rebuilt`

### 15. The nightly check

**Files:** new `backend/app/indexer/nightly.py`, `backend/tests/indexer/test_nightly.py`.

Write C10. `step` takes the time, and tests set `AGAIN_AFTER` to 0. Tests: `last_due` just before, at and after 03:00; nothing runs before it is due or while an index was never built; a missed night runs at once; old audit documents and outbox rows done 8 days ago go, newer ones stay; a document deleted behind the indexer's back asks `drift` for that index only, after the second comparison and not after the first; an index with a waiting row is not compared; a value set after the last build asks `secret_changed` for all seven, and the rebuilt text no longer holds the value; a finished run does not run again before the next 03:00.

**Run:** `megoocolab-runner services run test -- uv run pytest -q tests/indexer/test_nightly.py`. First: `ModuleNotFoundError`. After: pass.

**Commit:** `feat(indexer): a nightly check repairs drift and cleans up`

### 16. The indexer's process

**Files:** new `backend/app/indexer/{start,__main__,health}.py`, `backend/tests/indexer/test_process.py`; changed `backend/app/kb/loops.py` (`INDEXER = 4805`).

Write C11. Tests:
- `ensure_keys` creates both keys, changes nothing the second time, and replaces a key with other rights
- `test_the_started_process_holds_its_key_and_not_the_master_key`: run `python -m app.indexer.start` as a child process with `DATABASE_URL` of the indexer role; once a server is found in the index, read `/proc/<pid>/environ`; names and booleans only in asserts
- without `MEILI_MASTER_KEY`, and with a wrong one, it ends with status 1 and prints no key
- while Meilisearch does not answer, the start waits and the heartbeat stays fresh
- `work` keeps turning after an error and raises on `MeiliForbidden`
- a second indexer waits: with the lock held, `serve` drains nothing and is healthy
- the heartbeat stops when no turn ended for `STUCK_AFTER`
- SIGTERM ends it with status 0

**Run:** `megoocolab-runner services run test -- uv run pytest -q tests/indexer/test_process.py`. First: `ModuleNotFoundError: app.indexer.start`. After: pass.

**Commit:** `feat(indexer): the process, which drops the master key before it works`

### 17. `make reindex`

**Files:** new `backend/app/search/cli.py`, `backend/tests/search/test_cli.py`; changed `Makefile`, `backend/tests/test_makefile.py`.

`python -m app.search.cli reindex`, in the pattern of `app/auth/cli.py`: adds a request as the API role (`asked_by = "cli"`, `reason = "command"`, all indexes) and reads it every second. It prints `Waiting for the indexer...` once, then one line per index as its count changes, `servers: 40 of 120`, then `Rebuilt 7 indexes.` with status 0. A failed request prints `The rebuild failed: <code>` with status 1. A request nobody takes within 60 seconds prints `The indexer did not take the request. Is it running? See make logs.` with status 1; the request stays and says so.

Makefile: `reindex:` runs `$(COMPOSE) exec -T backend python -m app.search.cli reindex`; add it to `.PHONY`, `help` ("Rebuild the search index while search keeps working") and the "Without STACK" line. Tests: the target in `TARGETS`, its exact command with and without `STACK=dev`, and the CLI's three endings with a stand-in that changes the row.

**Run:** `megoocolab-runner services run test -- uv run pytest -q tests/search/test_cli.py tests/test_makefile.py`. First: `No module named app.search.cli` and "No rule to make target 'reindex'". After: pass.

**Commit:** `feat(search): make reindex`

### 18. The two services in the stack

**Files:** `docker-compose.yml`, `docker-compose.build.yml`, `docker-compose.sandboxes.yml` (comments), `backend/docker-entrypoint.sh`, `backend/tests/{test_stack,test_container}.py`, `AGENTS.md` (stack paragraph).

1. `test_stack.py` first: `NETWORKS` and `PORTS` (`"meilisearch": [7700]`, `"indexer": []`); the services test becomes `..._exactly_its_thirteen_services`, and `len == 13` without the sandboxes file; the vault network's callers become six, and seven with sandboxes; the lists of release images, built images, waits for a healthy executor, restarts and services without `AUTH_SECRET_KEY`; the name-resolution cases.
2. New tests:
   - `test_the_indexer_runs_the_backends_image_as_its_own_role`
   - `test_neither_the_backend_nor_the_indexer_holds_the_master_key`: `_environ_of` has `MEILI_KEY` and not `MEILI_MASTER_KEY`; the two keys differ
   - `test_the_backend_sets_the_indexer_password_and_does_not_hold_it`
   - `test_the_backend_does_not_wait_for_meilisearch`
   - `test_meilisearchs_data_folder_carries_its_version`: image tag, `MEILI_DB_PATH` and the test set's file agree
3. C12: both services, `meili_data`, the backend's three variables, the build overlay with `pull_policy: never`, the network comments that name the vault's callers, the entrypoint.
4. `test_container.py`: the image starts without `MEILI_MASTER_KEY`, as the image set gives none.

**Run:** `megoocolab-runner services run stack -- uv run pytest -m stack -k "services or network or vault or indexer or meilisearch or master or image or restarts"`. First: `KeyError: 'indexer'`. After: pass. Then `megoocolab-runner services run image -- uv run pytest -m docker`.

**Commit:** `feat(stack): Meilisearch and the indexer`

### 19. Search follows the running stack

**Files:** `backend/tests/test_stack.py`.

Helper `_found(index, q)`: `_compose("exec", "-T", "backend", "python", "-c", SCRIPT, index, q)`. The script works out the search key with `app.search.keys.value` from the container's `MEILI_MASTER_KEY`, searches `http://meilisearch:7700` and prints the IDs.

- `test_a_server_renamed_through_caddy_is_found_within_5_seconds`: create a group and a server with the `owner` client, wait until it is found, rename it, `_wait(..., timeout=5, every=0.25)` until the new name finds it and the old one does not.
- `test_make_reindex_succeeds`: run the CLI in the backend container; status 0, `Rebuilt 7 indexes.`, the server is still found, and `audit_log` holds one more `search.reindexed` with result `success`.
- `test_the_indexer_stays_healthy_while_meilisearch_is_down`: stop `meilisearch`, rename the server, `GET /api/health` answers 200, `app.indexer.health` passes after 35 seconds; start it again and the new name is found. A `finally` starts the service.

**Run:** `megoocolab-runner services run stack -- uv run pytest -m stack -k "renamed_through_caddy or reindex or meilisearch_is_down"`. These tests join finished parts: run each once with a wrong expected name to see it fail, then correct it.

**Commit:** `test(stack): the index follows a change within 5 seconds`

### 20. Security suites look in the index

**Files:** `backend/tests/security/{canary,test_canary}.py`, new `backend/tests/security/test_search_keys.py`.

- `canary.py`: a place `search_indexes` reads every document of every index, `_next` ones too, with the master key, in pages. Add it to `PLACES` and the docstring.
- `test_canary.py`: `_in_a_search_index` in `LEAKS`. In `test_no_canary_leaks_through_any_feature`, before point 11, create the live indexes and drain the outbox as the indexer (`asking_as(app, INDEXER_TOKEN)`), and assert that each of the seven indexes holds a document, so the search looks at something. New `test_no_canary_leaks_through_the_index`: a stored value in a server's role, a proposal's command, a session's first message and an audit reason.
- `test_search_keys.py`: with the search key, a search of each live index passes, while a search of a `_next` index, a write, a delete, settings, keys, stats and tasks are each `MeiliForbidden`; with the indexer key, `/keys`, `/dumps`, `/snapshots` and an index of another name are `MeiliForbidden`.
- Fixture order: `seen` tests need Meilisearch emptied before each test, as `meili_master` does.

**Run:** `megoocolab-runner services run test -- uv run pytest -q tests/security/test_canary.py tests/security/test_search_keys.py`. First: `KeyError: 'search_indexes'` in the new leak's case. After: pass. Then `make test-security`.

**Commit:** `test(security): no secret in a search index, and keys that do only their part`

### 21. Documentation

**Files:** `README.md`, `AGENTS.md`, `backend/tests/conftest.py` (docstring).

- `README.md`: the two services and `meili_data`; the three values where the vault tokens are listed ("six vault door tokens"); `make reindex`; Meilisearch holds a copy, so a backup does not need `meili_data`; after changing `MEILI_MASTER_KEY`, restart `meilisearch`, `backend` and `indexer`; an upgrade fills a new data folder by itself and leaves the old one.
- `AGENTS.md`: Meilisearch in the test sets; the vault door's callers (six required, the relay the seventh); the canary suite now looks in the index, in place of "Phase 6 adds"; how to index a new table: builder, reader rule, trigger in a migration, grant, and which tests fail when one is missing; raise an index's `version` when its settings or documents change; the version of Meilisearch is written in two Compose files, twice in each.
- Search both files for `eleven`, `five` and `six` with services, tokens or callers, and correct what is now wrong.

**Check:** `rg -n -e 'five vault door tokens' -e 'Phase 6 adds' README.md AGENTS.md` prints nothing, and `megoocolab-runner services run test -- uv run pytest -q tests/test_makefile.py tests/test_worker_sets.py` passes.

**Commit:** `docs: search, the indexer and make reindex`

---

## Design coverage

| Design | Steps |
|---|---|
| Triggers; a missing one fails a test | 5 |
| Keys worked out at start, master key dropped | 3, 16, 18 |
| Reader lists, equal to the pages | 2, 10 |
| Tables, role, grants, rebuild requests by the API role | 4 |
| Vault-wide redaction only | 6, 7, 20 |
| Documents of the seven indexes | 7, 8, 9 |
| Indexing, retries, `hide_first`, one bad document, crash | 11, 12 |
| Rebuild, swap check, start, audit event | 13, 14 |
| Nightly | 15 |
| Two indexers, health, master key changed | 16, 21 |
| `make reindex` | 17, 19 |
| Services, network, version in the folder | 18 |
| Within 5 seconds; app works while search is down | 19 |
| Library facts | 1 |

## Final verification

From the repository root, the full suite in its parallel form as `AGENTS.md` documents it:

1. `make test`, which runs `cd backend && megoocolab-runner services run test -- uv run pytest -n auto`, the frontend's `npx tsc --noEmit` and `npm test`, the image set, the web set and the stack set
2. `make test-security`
3. From `backend/`: `megoocolab-runner services run migrate -- sh -c 'uv run alembic upgrade head && uv run alembic downgrade -2 && uv run alembic upgrade head'`
4. `uv run --project backend pytest tools/release` and `python tools/release/versions.py check`
5. `git status` is clean and `git diff develop --stat` lists only files of the file map
