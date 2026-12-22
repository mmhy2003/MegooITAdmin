# MITA-58 plan: knowledge base storage, the Knowledge base page and the review queue

**Goal.** Admins create, edit, verify, restore and delete versioned knowledge base entries on a real Knowledge base page. Every write is redacted through the vault door and scanned before it is stored. Entries written by an agent show as "AI-written, unreviewed" and wait in a review queue.

**Architecture.** A new backend package `app/kb/` holds three tables (`kb_entries`, `kb_versions`, `kb_entry_servers`, migration 0039). It also holds a pure evidence-fence parser, a redaction step that asks the vault door for a group-wide or vault-wide redaction (two new door scopes), and a service whose writes take an author (a person or an agent session) and record their audit event in the same transaction. Routes under `/api/kb` (on `NoInputRoute`) are guarded by two new access dependencies. The frontend replaces the placeholder page with Entries and Review queue tabs, an entry page (Read and History), an editor page and a delete dialog, built on the existing Markdown renderer, line diff and chip input.

## Conventions every step follows

- Backend commands run from `backend/`. A focused run has no `-n`: `megoocolab-runner services run test -- uv run pytest -q <files>`. No backend linter is configured, so the import check is the test run.
- Frontend commands run from `frontend/`: `npx vitest run <paths>`, `npx tsc --noEmit`, `npx eslint <changed files>`.
- Commit subjects use `type(area): sentence`. The body says why. It ends with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Use the design's words: entry, version, verify, unreviewed, linked server, evidence block. Do not use "article", "revision", "approve" or "draft".
- Nothing in `app/kb` logs or puts into an audit event a title-before-redaction, a body or a tag value from a refused save.
- Time comes from `app.auth.clock.now()` (the `clock` fixture fakes it).

## File map

### Backend (create)

| File | Responsibility |
|---|---|
| `backend/migrations/versions/0039_knowledge_base.py` | The three tables, indexes, checks and grants. Adds the `vault_openings` kinds `group-redaction` and `vault-redaction`. Grants the executor `SELECT (id) ON server_groups`. |
| `backend/app/kb/__init__.py` | Empty. |
| `backend/app/kb/models.py` | `KbEntry`, `KbVersion`, `KbEntryServer`. |
| `backend/app/kb/evidence.py` | `EvidenceBlock(label, text, start_line, end_line)`, `blocks(body)`, `unclosed(body) -> bool`. |
| `backend/app/kb/redaction.py` | `Cleaned`, `SecretLike`, `clean(group_id, title, body, tags, *, mask)`. |
| `backend/app/kb/actions.py` | `KB_ENTRY_CREATED/CHANGED/VERIFIED/RESTORED/DELETED`. |
| `backend/app/kb/schemas.py` | Request and answer models (below). |
| `backend/app/kb/service.py` | Authors, writes, reads, list, review queue, stale rule. |
| `backend/app/kb/deps.py` | `entry_in` (body read once), `scope_of_entry`, `scope_of_new_entry`. |
| `backend/app/kb/router.py` | `/api/kb` routes. |
| `backend/tests/kb_helpers.py` | `make_entry(...)` (SQL as owner), `as_agent(...)`, `person` re-export. |
| `backend/tests/kb/test_evidence.py`, `test_redaction.py`, `test_service_writes.py`, `test_service_review.py`, `test_service_reads.py`, `test_routes.py`, `test_inventory_links.py` | Tests. |

### Backend (modify)

`app/models.py`, `app/vault/models.py` (`OPENING_KINDS`), `app/executor/openings.py`, `app/executor/vault_door.py`, `app/vault/door.py`, `app/access/deps.py`, `app/inventory/service.py`, `app/inventory/servers.py`, `app/audit/catalog.py`, `app/main.py`, `pyproject.toml` / `uv.lock` (add `pgvector`), `tests/conftest.py` (`clean_auth`), `tests/test_migrations.py`, `tests/security/test_db_privileges.py`, `tests/security/test_permission_coverage.py`, `tests/security/test_audit_access.py`, `tests/security/test_canary.py`, `tests/executor/test_vault_door.py`, `tests/vault/test_vault_door_client.py`, `tests/inventory/test_group_delete.py`, `tests/audit/test_catalog.py`, `tests/test_stack.py`.

### Frontend (create)

| File | Responsibility |
|---|---|
| `src/lib/kb/api.ts` | Types and calls for `/api/kb`. |
| `src/lib/kb/filters.ts` | `KbFilters` ⇄ URL search params; `KbView = "entries" \| "review"`. |
| `src/lib/kb/evidence.ts` | `fenceFor(text)`, `wrapEvidence(text, label)`, `splitInfo(info)`, `MARKER_PATTERN`. |
| `src/lib/kb/format.ts` | Type labels, state badge of an entry, relative date strings. |
| `src/components/kb/*.tsx` | `kb-page`, `entry-table`, `entry-filters`, `review-queue`, `review-pane`, `entry-page`, `entry-body`, `evidence-card`, `state-badge`, `history-tab`, `version-diff`, `entry-editor`, `delete-entry-dialog`. |
| `src/app/(app)/knowledge-base/new/page.tsx`, `[entryId]/page.tsx`, `[entryId]/edit/page.tsx` | Routes. |

### Frontend (modify)

`src/app/(app)/knowledge-base/page.tsx` (replaces the placeholder), `src/lib/audit/links.ts` (+ test).

## Shared contracts

### Models (migration 0039 and `app/kb/models.py` match exactly)

`kb_entries`:
- `id` uuid PK `kb_entries_pkey`
- `server_group_id` uuid NULL, FK `server_groups.id` (no ON DELETE), `kb_entries_server_group_id_fkey`
- `type` text, CHECK `kb_entries_type_check` IN the four types
- `title` text
- `tags` text[] NOT NULL default `'{}'`, GIN index `kb_entries_tags_idx`
- `profile_server_id` uuid NULL, FK `servers.id` ON DELETE SET NULL. Unique partial index `kb_entries_profile_server_id_key` WHERE NOT NULL. CHECK `kb_entries_profile_check`: `profile_server_id IS NULL OR type = 'server_profile'`
- `current_version` int
- `state` text, CHECK `kb_entries_state_check` IN (`verified`, `unreviewed`)
- `last_verified_at` timestamptz NULL, `last_verified_version` int NULL
- `embedding` `VECTOR()` NULL (`from pgvector.sqlalchemy import VECTOR`)
- `created_at`, `updated_at` timestamptz default now()
- Indexes: `kb_entries_group_updated_idx (server_group_id, updated_at)`, `kb_entries_state_verified_idx (state, last_verified_at)`

`kb_versions`:
- PK `kb_versions_pkey (entry_id, number)`; `entry_id` FK `kb_entries.id` ON DELETE CASCADE
- `title`, `body` text; `tags` text[]; `servers` jsonb (`[{"id": "...", "name": "..."}]`)
- `author_type` CHECK IN (`human`, `agent`)
- `author_user_id` FK `users.id` ON DELETE SET NULL
- `agent_session_id` FK `agent_sessions.id` NULL. CHECK `kb_versions_author_check`: `(author_type = 'human') = (agent_session_id IS NULL)`
- `author_name` text; `redacted`, `masked` int default 0; `restored_from` int NULL; `created_at` default now()
- `verified_at` timestamptz NULL, `verified_by_id` FK `users.id` ON DELETE SET NULL, `verified_by_name` text NULL

`kb_entry_servers`:
- PK `(entry_id, server_id)`; both FKs ON DELETE CASCADE
- index `kb_entry_servers_server_id_idx (server_id)`

Grants to `megooitadmin_api`:
- `kb_entries`: SELECT, INSERT, UPDATE, DELETE
- `kb_entry_servers`: SELECT, INSERT, DELETE
- `kb_versions`: SELECT, INSERT, plus `UPDATE (verified_at, verified_by_id, verified_by_name)`

Grant to `megooitadmin_executor`: `SELECT (id) ON server_groups`, so the door can answer 404 for an unknown group.

### Vault door

- Request body: `RedactionAsked { server_id: UUID | None, server_group_id: UUID | None, vault: bool = False, texts }`. A `model_validator` requires exactly one of the three scopes; otherwise 422.
- Group scope SQL: `select(Secret.id, Secret.name).where(or_(Secret.server_group_id == g, Secret.id.in_(select(SecretGrant.secret_id).join(Server, Server.id == SecretGrant.server_id).where(Server.server_group_id == g))))`.
- Vault scope: every secret.
- Opening rows: kind `group-redaction` with `target_id = group`, kind `vault-redaction` with `target_id = None`. `ALLOWED["backend"]` gains both kinds.
- Client: `VaultDoor.redact_group(group_id, texts)` and `VaultDoor.redact_vault(texts)`. Both return `(texts, markers)` like `redact`.

### `app/kb/redaction.py`

```python
MARKER = re.compile(r"\[REDACTED:([A-Za-z0-9_.-]+)\]")

@dataclass(frozen=True)
class Place: field: str; kind: str; start: int; end: int   # field "title" | "body"

class SecretLike(Exception):
    def __init__(self, title: str, body: str, places: list[Place]): ...

@dataclass(frozen=True)
class Cleaned:
    title: str; body: str; tags: list[str]
    redacted: int          # markers the door wrote (title + body)
    masked: int            # [SECRET-LIKE] written (agent only)
    markers: list[str]     # sorted names of [REDACTED:NAME] the save wrote

async def clean(group_id: UUID | None, title: str, body: str, tags: list[str], *, mask: bool) -> Cleaned
```

1. One door call with `[title, body, "\n".join(tags)]`: `redact_group` for a group, `redact_vault` for a platform entry. Any `VaultError` raises `HTTPException(503, "redaction_unavailable")`.
2. If the tags text came back changed, or `secret_scan.scan` finds anything in it, raise `HTTPException(422, "secret_in_tags")`.
3. Scan title and body. If there are findings: with `mask=False`, raise `SecretLike`; with `mask=True`, use `secret_scan.mask` on each.
4. `markers` = the names whose count in the redacted title+body is higher than in the sent title+body.

### `app/kb/service.py`

```python
STALE_AFTER = timedelta(days=180)
WRITABLE_TYPES = ("server_profile", "resolution", "runbook")
MAX_SERVERS = 50

@dataclass(frozen=True)
class PersonAuthor:
    user: User
    access: Access
    source: Source | None      # source_of(request, auth_method="password", mfa=True)

@dataclass(frozen=True)
class AgentAuthor:
    session: AgentSession
    person_name: str

Author = PersonAuthor | AgentAuthor

@dataclass(frozen=True)
class Draft:
    title: str; body: str; tags: list[str]; server_ids: list[UUID]

@dataclass(frozen=True)
class Saved:
    entry: KbEntry; markers: list[str]

async def create(db, author: Author, group_id: UUID | None, type: str, draft: Draft) -> Saved
async def change(db, author: Author, entry_id: UUID, draft: Draft, base_version: int) -> Saved
async def verify(db, person: PersonAuthor, entry_id: UUID, version: int) -> KbEntry
async def restore(db, person: PersonAuthor, entry_id: UUID, version: int, base_version: int) -> Saved
async def delete(db, person: PersonAuthor, entry_id: UUID) -> None
def is_stale(entry: KbEntry, now: datetime) -> bool   # state verified and last_verified_at < now - STALE_AFTER
async def read_entry(db, access, entry_id) -> EntryDetailOut          # 404 not_found when not readable
async def list_versions(db, access, entry_id) -> list[VersionOut]
async def read_version(db, access, entry_id, number) -> VersionDetailOut
async def list_entries(db, access, filters: EntryFilters, page: int) -> EntryPageOut
async def review_queue(db, access) -> ReviewOut
def can_read(access, group_id) -> bool    # None -> True; else access.sees(group_id)
def can_manage(access, group_id) -> bool  # None -> access.is_owner; else access.manages(group_id)
```

Writes raise `HTTPException`, as `app/vault/secrets.py` does. A person's `SecretLike` becomes:

```
422 {"reason": "secret_like", "title": <redacted title>, "body": <redacted body>,
     "findings": [{"field", "kind", "start", "end"}]}
```

Every other refusal's detail is a plain string, except:

```
409 {"reason": "profile_exists", "entry_id": "<id>"}
```

Authors are not rights-checked in the service; route guards do that for persons, and MITA-59's tool for agents.

**Write order** (create, change and restore):
1. Limits, type and links.
2. `SELECT … FOR UPDATE` on the entry; compare `base_version` with `current_version` (409 `version_conflict`).
3. `redaction.clean`.
4. `evidence.unclosed(body)` gives 422 `evidence_unclosed`.
5. Insert the version: a person's has `verified_at = now`, `verified_by_* = person`; an agent's has none.
6. Update the entry's copies and set `embedding = None`; replace the `kb_entry_servers` rows; set `profile_server_id` for a profile.
7. `record(...)` last. Its event:
   - actor: `Actor.human(user.id, user.name)` for a person; for an agent, `Actor.agent(session.id, session.profile_name, session.model or "")` with `on_behalf_of = Person(id=str(session.user_id), name=person_name)`
   - target: `Target(type="kb_entry", id=str(entry.id), name=entry.title)`
   - context: `{"server_group_id": ...}` when the entry has a group, plus `{"agent_session_id": ...}` for an agent
   - source: the person's

**Link rules.**
- A platform entry with servers is 422 `platform_entry_has_servers`.
- A server that does not exist or is not in the entry's group is 422 `unknown_server`.
- A `server_profile` needs exactly one server, else 422 `profile_needs_one_server`.
- A person creating `interaction_summary` is 422 `type_not_writable`.
- An agent may create any type.

**State rules.**
- An entry's `state` is `verified` when its current version has `verified_at`, else `unreviewed`.
- `last_verified_at` / `last_verified_version` are set by every person's save and every verify.
- An agent's change keeps the previous `last_verified_*`. The queue diffs against `last_verified_version`.
- Verify:
  - `version != current_version` is 409 `version_conflict`.
  - Otherwise it sets the version's `verified_*` (Verify again overwrites them), and the entry's `state = verified` and `last_verified_*`.
- Restore:
  - `version == current_version`, or `base_version != current_version`, is 409 `version_conflict`.
  - Otherwise it saves that version's title, body and tags with the entry's current links as a person's save, with `restored_from = version`. The servers stored in the old version are not used.
- Delete: deletes the entry (versions and links cascade). The event's `change` is `changes({title, type, group, servers, versions}, {})`.

### Schemas (`app/kb/schemas.py`)

```python
EntryType = Literal["server_profile", "resolution", "runbook", "interaction_summary"]
KbTags = Annotated[list[str], AfterValidator(clean_kb_tags)]   # TAG_PATTERN from inventory.server_schemas, max 10
class EntryIn(BaseModel):  # extra="forbid"
    group_id: UUID | None; type: EntryType
    title: str (strip, 1..200); body: str (1..65536); tags: KbTags = []; server_ids: list[UUID] (max 50) = []
class EntryChange(BaseModel): title; body; tags; server_ids; base_version: int (ge 1)
class VerifyIn(BaseModel): version: int (ge 1)
class RestoreIn(BaseModel): version: int (ge 1); base_version: int (ge 1)
class ServerRef(BaseModel): id: UUID | None; name: str
class VerificationOut(BaseModel): at: datetime; by_name: str | None; version: int
class EntryOut(BaseModel):
    id; group_id: UUID | None; group_name: str | None; type: EntryType; title; tags: list[str]
    servers: list[ServerRef]; state: Literal["verified","unreviewed"]; stale: bool
    last_verified: VerificationOut | None; current_version: int; author_type; author_name
    redacted: int; masked: int; created_at; updated_at; can_manage: bool
class EntryDetailOut(EntryOut): body: str
class SavedOut(EntryDetailOut): markers: list[str]
class VersionOut(BaseModel): number; title; tags; servers: list[ServerRef]; author_type; author_name; created_at
    redacted; masked; restored_from: int | None; verified_at: datetime | None; verified_by_name: str | None
class VersionDetailOut(VersionOut): body: str
class EntryPageOut(BaseModel): items: list[EntryOut]; has_more: bool
class ReviewOut(BaseModel): unreviewed: list[EntryOut]; stale: list[EntryOut]
```

### Routes (`app/kb/router.py`, prefix `/kb`, `route_class=NoInputRoute`)

| Route | Dependencies | Answer |
|---|---|---|
| `GET /kb/entries?q&type&state&group&server&tag&page` | none (pinned) | `EntryPageOut`, 100 per page. `state` takes `verified`, `unreviewed` or `stale`. `q` matches the title (ILIKE) or a tag. |
| `GET /kb/entries/{entry_id}` | `require_kb_reader(scope=scope_of_entry)` | `EntryDetailOut` |
| `GET /kb/entries/{entry_id}/versions` | reader | `list[VersionOut]`, newest first |
| `GET /kb/entries/{entry_id}/versions/{number}` | reader | `VersionDetailOut` |
| `GET /kb/review` | none (pinned) | `ReviewOut` |
| `POST /kb/entries` (201) | `require_kb_manager(scope=scope_of_new_entry)`, `audited(KB_ENTRY_CREATED)` | `SavedOut` |
| `PUT /kb/entries/{entry_id}` | `require_kb_manager(scope=scope_of_entry)`, `audited(KB_ENTRY_CHANGED)` | `SavedOut` |
| `POST /kb/entries/{entry_id}/verify` | manager, `audited(KB_ENTRY_VERIFIED)` | `EntryOut` |
| `POST /kb/entries/{entry_id}/restore` | manager, `audited(KB_ENTRY_RESTORED)` | `SavedOut` |
| `DELETE /kb/entries/{entry_id}` (204) | manager, `audited(KB_ENTRY_DELETED)` | — |

Guards in `app/access/deps.py`:

```python
@dataclass(frozen=True)
class KbScope:
    group_id: UUID | None
    existing: bool

def require_kb_manager(*, scope) -> guard   # access_requirement = "kb_manager"
    # platform: Owner, else 404 if existing / 403 if new.
    # group: not seen -> 404; not manages -> 403.
def require_kb_reader(*, scope) -> guard    # access_requirement = "kb_reader"
    # group not seen -> 404; platform -> anyone.
```

`scope_of_entry` answers 404 `not_found` for a missing entry.

### Frontend contracts

`src/lib/kb/api.ts` mirrors the schemas: `KbEntry`, `KbEntryDetail`, `KbSaved`, `KbVersion`, `KbVersionDetail`, `KbPage`, `KbReview`, `SecretLikeRefusal = { reason: "secret_like"; title: string; body: string; findings: { field: "title" | "body"; kind: FindingKind; start: number; end: number }[] }`. Its calls:
- `listEntries(f: KbFilters, page)`
- `getEntry(id)`
- `listVersions(id)`
- `getVersion(id, n)`
- `getReview()`
- `createEntry(body)`
- `changeEntry(id, body)`
- `verifyEntry(id, version)`
- `restoreEntry(id, version, baseVersion)`
- `deleteEntry(id)`

All go through `apiFetch` with the `/kb/...` path.

`src/lib/kb/evidence.ts`:
- `fenceFor(text) = "`".repeat(Math.max(3, longestBacktickRun(text) + 1))`
- `wrapEvidence(text, label)` gives `` `${fence}evidence ${label}\n${text}\n${fence}` `` (no trailing space when the label is empty)
- `splitInfo(info)` gives `{ evidence: boolean; label: string }`; the first whitespace-separated word must be exactly `evidence`
- `MARKER_PATTERN = /\[REDACTED:[A-Za-z0-9_.-]+\]|\[SECRET-LIKE\]/g`

`src/lib/kb/filters.ts`:
- `KbFilters = { q?, type?, state?, group?, server?, tag? }`
- `filtersOf(params: URLSearchParams)`
- `queryOf(view: KbView, f: KbFilters): string` (always writes `view` when not `entries`)
- `viewOf(value, canReview): KbView`

`src/lib/kb/format.ts`:
- `TYPE_LABELS`
- `badgesOf(entry)` gives `("VERIFIED" | "AI-WRITTEN" | "UNREVIEWED" | "STALE")[]`:
  - unreviewed and not a summary: `["AI-WRITTEN", "UNREVIEWED"]`
  - interaction summary unreviewed: `["AI-WRITTEN"]`
  - verified and stale: `["VERIFIED", "STALE"]`
  - otherwise `["VERIFIED"]`
- `dateLabel(iso)`

## Steps

### 1. Migration 0039 and the knowledge base models

**Files:** `backend/pyproject.toml` + `uv.lock` (`uv add pgvector`), `backend/app/kb/__init__.py`, `backend/app/kb/models.py`, `backend/app/models.py`, `backend/app/vault/models.py`, `backend/migrations/versions/0039_knowledge_base.py`, `backend/tests/conftest.py`, `backend/tests/test_migrations.py`, `backend/tests/security/test_db_privileges.py`.

**Tests first:**
- In `tests/test_migrations.py`, `test_0039_goes_down_and_up`:
  - At head the three tables exist and `kb_entries.embedding` has type `vector`.
  - Insert a `vault_openings` row of kind `group-redaction`, then downgrade to `0038`: the tables are gone, the row is deleted and the kind insert fails on `vault_openings_kind_check`. Upgrade again.
  - The existing `test_the_models_match_the_migrations` keeps `alembic check` quiet.
- In `tests/security/test_db_privileges.py`:
  - Add to `API_GRANTS` (with comments): `kb_entries` S/I/U/D, `kb_entry_servers` S/I/D, `kb_versions` S/I.
  - Add to `API_COLUMN_GRANTS`: `("kb_versions", c, "UPDATE")` for `verified_at`, `verified_by_id`, `verified_by_name`.
  - Add `("server_groups", "id", "SELECT")` to `EXECUTOR_COLUMN_GRANTS`.
  - New `test_the_api_role_cannot_change_a_versions_content`: as `megooitadmin_api`, `UPDATE kb_versions SET body = 'x'` fails with 42501.
  - Extend the opening test so the executor may record `group-redaction` and `vault-redaction`.

**Run:** `megoocolab-runner services run test -- uv run pytest -q tests/test_migrations.py tests/security/test_db_privileges.py`. Expect failures: no revision 0039, grants differ.

**Implement:**
- The models and the migration exactly as "Shared contracts › Models", with `op.execute("GRANT …")` and matching REVOKEs in the downgrade.
- `OPENING_KINDS` gains the two kinds (and the 0039 kind check).
- `clean_auth` in `tests/conftest.py` deletes `kb_entries` first (versions and links cascade), so groups, users and sessions can be deleted.

**Re-run:** passes.

**Commit:** `feat(kb): the knowledge base tables, their versions and their grants`

### 2. The vault door redacts for a group or for the whole vault

**Files:** `app/executor/openings.py`, `app/executor/vault_door.py`, `app/vault/door.py`, `tests/executor/test_vault_door.py`, `tests/vault/test_vault_door_client.py`.

**Tests first** (`tests/executor/test_vault_door.py`, reuse `redaction_server`, `make_secret`, `opening_rows`):
- `test_a_group_redaction_uses_the_groups_secrets_and_those_allowed_on_its_servers`: a group secret, a platform secret allowed on a group server, and another group's secret. Only the first two are replaced. The opening row is `("group-redaction", group_id, "backend")`.
- `test_a_vault_redaction_uses_every_secret`: the row is `("vault-redaction", None, "backend")`.
- `test_a_group_redaction_for_an_unknown_group_gives_404`.
- `test_a_scope_without_secrets_records_nothing` (group, vault).
- `test_only_the_backend_may_ask_a_group_or_vault_redaction`: parametrized over callers, 403 plus a `vault.access_denied` event.
- `test_a_redaction_with_two_scopes_or_none_gives_422`.
- Update the `ALLOWED` pin test at line ~288.
- Client tests in `tests/vault/test_vault_door_client.py`: `redact_group` sends `{"server_group_id": ..., "texts": ...}`; `redact_vault` sends `{"vault": true, "texts": ...}`; failures map like `redact`.

**Run:** `megoocolab-runner services run test -- uv run pytest -q tests/executor/test_vault_door.py tests/vault/test_vault_door_client.py`

**Implement:**
- Factor `Openings.redact` into `_redact(caller, kind, target_id, query, texts)`.
- Add `redact_group(caller, group_id, texts)`, which checks `select(ServerGroup.id)` first and answers 404, and `redact_vault(caller, texts)`, with queries as in the contracts.
- The route picks the scope and requires the matching kind.
- Client: a shared `_redaction(body)` parser.

**Re-run:** passes.

**Commit:** `feat(vault): the backend may redact against a group's secrets or the whole vault`

### 3–17

Steps 3–17 are written out in full in the `steps` array; their titles are:

3. The evidence block parser
4. The redaction of an entry's write
5. The service creates and changes entries, as a person or as an agent session
6. Verify, restore and delete
7. Reads, the list, the stale rule and the review queue
8. The `/api/kb` routes and their guards
9. Groups with entries, moved and deleted servers
10. Security suites: canary and audit access
11. Frontend helpers for the knowledge base
12. Reading an entry: the body, evidence cards and state badges
13. The Knowledge base page and its Entries tab
14. An entry's page: Read, History, Restore and Delete
15. The review queue
16. The editor
17. The stack check through Caddy

The step details below are the same text as the `steps` array.

## Final verification

From `backend/`:
- `megoocolab-runner services run test -- uv run pytest -q -n auto`
- `make test-security`
- `megoocolab-runner services run image -- uv run pytest -m docker`
- `megoocolab-runner services run stack -- uv run pytest -m stack -k knowledge_base`, then the whole `megoocolab-runner services run stack -- uv run pytest -m stack`

From `frontend/`:
- `npx tsc --noEmit`
- `npx eslint src/lib/kb src/components/kb "src/app/(app)/knowledge-base" src/lib/audit`
- `npm test`
- `megoocolab-runner services run web -- npm run test:image`
