# MITA-51 plan: Audit page with timeline, views, filters, event panel, chain, saved views and Audit tabs

## Goal

Anyone signed in opens **Audit** and reads the events their scope allows. They can filter and search them, open one event with its links, and follow an incident's chain from the alert down to the executions. On top of that come an Approvals story view, an agent sessions list, saved views and Audit tabs on server pages and the profile.

## Architecture

The backend reads `audit_log` through new modules in `backend/app/audit/`. `reading.py` holds the one scope condition, the filters and the keyset page. `search.py` and a `pg_trgm` expression index give substring search. `tree.py` (pure) folds events into the chain and into proposal stories. All `/api/audit` routes apply the same scope and record `audit.searched` once per person and fingerprint, deduplicated through Valkey.

The frontend gets `lib/audit/` (API, address⇄filters, links, formatting) and `components/audit/`. Every event view and both Audit tabs share one `EventTimeline` component, and `audit-page.tsx` picks the view from `?view=`. Alert evidence ("Ask the assistant") is a third evidence kind. The server builds it from the alert row and writes `context.alert_id` on the person's session event, which is what joins an alert to its chain.

## Conventions every step follows

- Test first: write the test, run it and see it fail, implement, run it again and see it pass, then commit. One step = one commit.
- Commit: `type(area): plain sentence`, a body saying why, and the last line `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Never commit `.megoocolab/` or `docs/` plan files.
- Backend focused runs, from `backend/`: `megoocolab-runner services run test -- uv run pytest -q <files>` (no `-n` for a few files). The backend has no linter. Frontend, from `frontend/`: `npx vitest run <files>`, `npx tsc --noEmit`, `npx eslint <changed files>`. Lines stay within 120 columns. No Prettier.
- `record()` goes last in a transaction: it holds the chain lock until the commit. `DbSession` commits after the handler and before the answer, so the answer goes out only after the event is stored.
- Errors are `HTTPException(status, "snake_case_detail")`.

## File map

| File | Status | Responsibility |
|---|---|---|
| `backend/migrations/versions/0033_audit_page.py` | new | pg_trgm, `audit_search_text()`, six indexes on `audit_log`, `audit_saved_views`, grants |
| `backend/app/audit/models.py` | modify | Declares the new indexes, `SEARCH_TEXT` expression, `AuditSavedView` |
| `backend/app/audit/catalog.py` | new | Categories, prefixes, explicit actions, system components, `category_of`, `category_condition` |
| `backend/app/audit/search.py` | new | `words(q)`, `search_condition(q)` |
| `backend/app/audit/reading.py` | new | `scope`, `Filters`, `conditions`, cursor, `page`, `one`, `output_of`, chain gathering |
| `backend/app/audit/searches.py` | new | `record_search(...)` with Valkey dedupe |
| `backend/app/audit/tree.py` | new | Pure: `ids_of`, `build_chain`, `fold_story`, `outcome_of` |
| `backend/app/audit/approval_stories.py` | new | `/approvals` page and one story |
| `backend/app/audit/saved_views.py` | new | Saved views service (after `logs/views.py`) |
| `backend/app/audit/options.py` | new | Picker options cut to the scope |
| `backend/app/audit/actions.py` | new | `AUDIT_SEARCHED`, `AUDIT_VIEW_*` |
| `backend/app/audit/schemas.py` | new | Pydantic answers and inputs |
| `backend/app/audit/router.py` | new | `/api/audit/*` routes |
| `backend/app/main.py` | modify | Include `audit_router` |
| `backend/app/remote/router.py` | modify | `GET /remote-sessions` records `audit.searched` |
| `backend/app/agents/schemas.py`, `evidence.py`, `sessions_service.py` | modify | `alert` evidence kind; context `alert_id` |
| `backend/tests/audit/test_catalog.py`, `test_search.py`, `test_reading.py`, `test_filters.py`, `test_searches.py`, `test_events_api.py`, `test_tree.py`, `test_chain_api.py`, `test_approvals_api.py`, `test_agent_sessions_api.py`, `test_options_api.py`, `test_saved_views_api.py`, `test_done_when.py` | new | Tests |
| `backend/tests/audit_helpers.py` | new | `put_event(...)`: inserts an event through `record()` with chosen fields |
| `backend/tests/agents/test_evidence_api.py` | modify | Alert evidence |
| `backend/tests/security/test_audit_access.py` | new | Scope suite over every read route |
| `backend/tests/security/test_permission_coverage.py`, `test_audit_coverage.py`, `test_db_privileges.py`, `test_canary.py` | modify | Pins, grants, canaries |
| `backend/tests/test_migrations.py` | modify | 0033 down and up |
| `AGENTS.md` | modify | Names the audit-access suite |
| `frontend/src/lib/audit/api.ts`, `filters.ts`, `links.ts`, `format.ts` (+ `__tests__/`) | new | Types and calls, address⇄filters, links per reader, labels |
| `frontend/src/lib/assistant/risk.ts` | modify | `platform_read` |
| `frontend/src/components/audit/actor-badge.tsx`, `event-rows.tsx`, `filter-bar.tsx`, `event-panel.tsx`, `event-timeline.tsx`, `chain-view.tsx`, `approvals-view.tsx`, `agent-sessions-list.tsx`, `views-menu.tsx`, `save-view-dialog.tsx`, `delete-view-dialog.tsx` | new | UI |
| `frontend/src/components/audit/audit-page.tsx` | rewrite | Views by `?view=`, per role |
| `frontend/src/components/audit/session-page.tsx`, `recording-player.tsx`, `desktop-player.tsx` | modify | `?at=`, back link |
| `frontend/src/components/servers/server-page.tsx` | modify | Audit tab |
| `frontend/src/components/profile/profile-page.tsx`, `frontend/src/app/(app)/profile/page.tsx` | modify | Profile/Audit tabs, Suspense |
| `frontend/src/components/settings/users-page.tsx` | modify | "Audit" row menu item |
| `frontend/src/components/assistant/assistant-page.tsx`, `conversation.tsx` | modify | `?at=` scroll |
| `frontend/src/components/alerts/alert-rows.tsx`, `alerts-card.tsx`, `server-alerts-tab.tsx` | modify | "Ask the assistant" column |
| `frontend/src/components/assistant/send-to-assistant.tsx`, `composer.tsx`, `frontend/src/lib/assistant/chat.ts`, `api.ts` | modify | Alert evidence chip |

## Contracts

### C1. Migration 0033 (`backend/migrations/versions/0033_audit_page.py`, revision "0033", down "0032")

```sql
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE FUNCTION audit_search_text(action text, actor_name text, on_behalf_of_name text, target_name text,
                                  reason text, result_detail jsonb, change jsonb) RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
  SELECT concat_ws(' ', action, actor_name, on_behalf_of_name, target_name, reason,
    (SELECT string_agg(v #>> '{}', ' ') FROM jsonb_path_query(coalesce(result_detail, '{}'::jsonb),
        'strict $.** ? (@.type() == "string")') AS v),
    (SELECT string_agg(v #>> '{}', ' ') FROM jsonb_path_query(coalesce(change, '{}'::jsonb),
        'strict $.** ? (@.type() == "string")') AS v))
$$;
CREATE INDEX audit_log_search_idx ON audit_log USING gin
  (audit_search_text(action, actor_name, on_behalf_of_name, target_name, reason, result_detail, change) gin_trgm_ops);
CREATE INDEX audit_log_context_idx ON audit_log USING gin (context jsonb_path_ops);
CREATE INDEX audit_log_actor_id_time_idx ON audit_log (actor_id, time DESC);
CREATE INDEX audit_log_on_behalf_of_id_time_idx ON audit_log (on_behalf_of_id, time DESC);
CREATE INDEX audit_log_target_time_idx ON audit_log (target_type, target_id, time DESC);
CREATE INDEX audit_log_action_time_idx ON audit_log (action, time DESC);
```
Table `audit_saved_views`: `id uuid pk (audit_saved_views_pkey)`, `owner_id uuid not null → users.id ON DELETE CASCADE (audit_saved_views_owner_id_fkey)`, `name text` with check `char_length(name) BETWEEN 1 AND 80` (`audit_saved_views_name_check`), `shared bool default false`, `view text` with check `view IN ('timeline','approvals','human','ai')` (`audit_saved_views_view_check`), `filters jsonb not null`, `created_at`/`updated_at timestamptz default now()`, unique index `audit_saved_views_owner_id_name_key` on `(owner_id, lower(name))`. `GRANT SELECT, INSERT, UPDATE, DELETE ON audit_saved_views TO megooitadmin_api`. Downgrade drops the table, the six indexes and the function. It leaves the extension in place (harmless, and `IF NOT EXISTS` makes up idempotent).

### C2. `app/audit/catalog.py`

```python
@dataclass(frozen=True)
class Category: key: str; label: str; prefixes: tuple[str, ...]; actions: frozenset[str] = frozenset()
CATEGORIES: tuple[Category, ...] = (
  Category("blocked", "Blocked actions", (), frozenset({"access.denied", "gateway.access_denied",
           "executor.access_denied", "vault.access_denied", "tool_call.blocked", "execution.refused"})),
  Category("audit", "The audit itself", ("audit", "audit_view")),
  Category("accounts", "Sign-in and accounts", ("auth", "user")),
  Category("inventory", "Servers and groups", ("server", "server_group", "platform")),
  Category("remote", "Remote sessions and files", ("remote_session", "sftp", "drive")),
  Category("processes", "Processes and services", ("processes", "protected_processes", "units", "containers")),
  Category("logs", "Logs", ("logs", "log_view", "log_allowlist")),
  Category("monitoring", "Monitoring and alerts", ("alert", "alert_rule", "notification", "notification_channel",
           "notification_email")),
  Category("agents", "AI agents", ("agent_profile", "agent_session", "agent_message", "decision_model", "tool_call",
           "gateway")),
  Category("approvals", "Approvals", ("approval", "allowlist")),
  Category("executions", "Executions", ("execution", "executor")),
  Category("secrets", "Secrets and vault", ("secret", "vault")),
)
OTHER = Category("other", "Other", ())
SYSTEM_COMPONENTS = ("backend", "cli", "collector", "executor", "gateway", "approvals", "logs")
def category_of(action: str) -> Category   # explicit actions first, then the first segment as prefix, else OTHER
def category_condition(key: str) -> ColumnElement[bool]  # on AuditEvent.action; unknown key -> ValueError
```
A prefix matches the action's first dotted segment (`split_part(action, '.', 1) IN (...)`), minus the explicit actions of every category. `other` = no known prefix and no explicit action.

### C3. `app/audit/search.py`

```python
MIN_WORD, MAX_WORDS, MAX_CHARS = 3, 8, 200
def words(q: str) -> list[str]   # split on whitespace; >200 chars or >8 words -> 422 search_too_long;
                                 # any word <3 chars -> 422 search_too_short
def escape(word: str) -> str     # backslash-escapes \, %, _
def search_condition(q: str) -> ColumnElement[bool]  # and_(*(SEARCH_TEXT.ilike(f"%{escape(w)}%", escape="\\")))
```
`SEARCH_TEXT` lives in `app/audit/models.py` and is the same as the index expression: `func.audit_search_text(AuditEvent.action, AuditEvent.actor_name, AuditEvent.on_behalf_of_name, AuditEvent.target_name, AuditEvent.reason, AuditEvent.result_detail, AuditEvent.change)`.

### C4. `app/audit/reading.py`

```python
class Filters(BaseModel):  # frozen, extra="forbid"; the query string of /events and /approvals
    range: Literal["1h", "today", "7d", "custom"] = "7d"
    since: datetime | None = None; until: datetime | None = None     # required for today and custom
    q: str | None = None
    actor_type: ActorType | None = None
    actor: str | None = None          # "user:<uuid>" | "profile:<name>" | "model:<name>" | "system:<name>"
    for_: UUID | None = Field(None, alias="for")
    person: UUID | None = None
    category: str | None = None; action: str | None = None
    server: UUID | None = None; group: UUID | None = None; tag: str | None = None
    result: Result | None = None; risk: RiskClass | None = None
    session: UUID | None = None; ip: str | None = None
def window(f: Filters, now: datetime) -> tuple[datetime, datetime | None]  # 1h/7d from now; today/custom need both
                                                                            # else 422 bad_range; until<since bad_range
def scope(access: Access) -> ColumnElement[bool]
def conditions(f: Filters, now: datetime) -> list[ColumnElement[bool]]  # ip invalid -> 422 bad_address
def encode_cursor(time: datetime, seq: int) -> str  # urlsafe base64 of f"{time.isoformat()}|{seq}"
def decode_cursor(text: str) -> tuple[datetime, int]  # bad -> 422 bad_cursor
async def page(db, access, f, *, limit=50, before=None, extra=()) -> tuple[list[AuditEvent], str | None]
async def one(db, access, seq) -> AuditEvent  # outside scope or missing -> 404 not_found
```
Scope: a platform role gets `true()`. Anyone else gets `or_(and_(actor_type == 'human', actor_id == me), on_behalf_of_id == me, *[context.contains({'server_group_id': g}) for g in admin groups], and_(target_type == 'server_group', target_id.in_(admin groups)))`. Admin groups are those in `access.groups` with role `GroupRole.ADMIN`. `access` is loaded per request, so a demotion takes effect at once.

Filter conditions:
- `actor` matches by kind: `user:` → `actor_type='human' AND actor_id`; `profile:` → `actor_type='agent' AND actor_details->>'profile' = name`; `model:` → `actor_details->>'model'`; `system:` → `actor_type='system' AND actor_name`. Before coding `profile:` and `model:`, check the agent actor's `actor_details` keys in `app/gateway/identity.py: actor()`.
- `for` → `on_behalf_of_id`. `person` → actor (human) OR on_behalf_of.
- `server` → `(target_type='server' AND target_id=s) OR context @> {"server_id": s}`. `group` → `context @> {server_group_id}` OR `target server_group`.
- `tag` → `target_type='server' AND target_id IN (servers that carry it now)`.
- `session` → `context @> {agent_session_id}` OR `context @> {remote_session}` OR `target_type IN ('agent_session','remote_session') AND target_id`.
- `ip` → `source_ip <<= inet` (an address is a /32 or /128).
- `q` → `search_condition`.

Order: `time DESC, seq DESC`. The cursor condition is `tuple_(time, seq) < (t, s)`. Read `limit + 1` rows to know whether `next_before` exists.

### C5. `app/audit/searches.py`

```python
KEY_SECONDS = 600
SearchKind = Literal["events", "approvals", "chain", "agent_sessions", "remote_sessions"]
def fingerprint(kind: str, filters: dict, masked_q: str | None) -> str  # sha256 hex of canonical JSON
async def record_search(db, request, user, kind, filters: dict, q: str | None, rows: int) -> None
```
`filters` is the query without the cursor (`before`, `page`) and without `q`. For a relative range (`1h`, `7d`), `since` and `until` are dropped. `q` goes through `secret_scan.mask` first. The Valkey key is `audit:searched:<user_id>:<fingerprint>`. `previous = await client.set(key, "1", ex=KEY_SECONDS, get=True)`. When `previous` is not None, the read is a repeat: nothing is recorded (the SET already renewed the key). When it is None, `record()` the event. On `AuditChainBusy`, delete the key and raise 503 `audit_busy`. Any Valkey error records the event every time. Always close the client with `aclose()`. The event: `auth_event(request, AUDIT_SEARCHED, actor_of(user), mfa=True, detail={"kind", "filters", "q", "rows", "fingerprint"})`.

### C6. `app/audit/tree.py` (pure)

```python
NodeKind = Literal["alert", "agent_session", "proposal", "execution", "remote_session"]
@dataclass class ChainNode: kind: NodeKind; id: str; title: str; status: str | None; risk_class: str | None
                            items: list["ChainNode | AuditEvent"]
@dataclass(frozen=True) class Chain: root: ChainNode | None; count: int; first_time; last_time; truncated: bool
CHAIN_CAP = 2000
def ids_of(e: AuditEvent) -> dict[str, str]  # alert_id: target alert or context.alert_id; agent_session_id: context or
     # target agent_session; tool_call_id, execution_id, remote_session from context
def build_chain(events: list[AuditEvent], start: AuditEvent, cap=CHAIN_CAP) -> Chain
def outcome_of(events) -> Literal["ran", "failed", "rejected", "expired", "waiting"]
def fold_story(events: list[AuditEvent], after: list[AuditEvent]) -> dict  # summary + steps + next
```
Node rules:
- Each event goes to its deepest node: execution, then proposal, then session, then alert, then remote session.
- A tool call is a proposal node only when an `approval.requested` or an event with an `execution_id` carries its ID. Otherwise its events are lines of the session.
- Parents: an execution hangs under its tool call (or under the session when there is no proposal node). A proposal hangs under its session. A session hangs under the first alert a person sent to it (the earliest human event targeting the session with `context.alert_id`). A later alert's message stays a line of the session.
- The root is the top ancestor of `start`. Items are in `(time, seq)` order.
- Titles: alert = target_name of `alert.fired`; session = target_name of `agent_session.started`; proposal = the first step's `command` or `path` of `approval.requested.result_detail.steps[0]`; execution = the `execution.started` detail's command when present. When the titled event is missing, fall back to `f"{kind} {id[:8]}"`.
- Status: alert = its last fired/resolved/ended; proposal = `outcome_of`; execution = `finished` result / `refused`; session = `ended` when `agent_session.ended` is present, else `open`.
- More than `cap` events: keep the earliest `cap` and set `truncated`.

Outcome: `expired` if `approval.expired`; else `tool_call.run` gives `failed` when `result_detail.failed_at` is set and `ran` otherwise; `tool_call.failed` gives `failed`; `tool_call.rejected` gives `rejected`; otherwise `waiting`.

### C7. Answers (`app/audit/schemas.py`)

```python
class ActorOut(BaseModel): type: str; id: str | None; name: str; details: dict
class EventOut(BaseModel): seq: int; time: datetime; actor: ActorOut; on_behalf_of: dict | None  # {id, name}
    action: str; category: str; target: dict | None  # {type, id, name}
    context: dict[str, str]; source: dict  # {ip, user_agent, auth_method, mfa}
    reason: str | None; change: dict | None; result: str; result_detail: dict | None; risk_class: str | None
    hash: str; prev_hash: str   # hex
class EventPage(BaseModel): items: list[EventOut]; next_before: str | None
class OutputOut(BaseModel): output: str | None; truncated: bool; exit_status: int | None
class NodeOut(BaseModel): kind: str; id: str; title: str; status: str | None; risk_class: str | None
    items: list[Annotated[NodeItem, ...]]  # NodeItem = {"type": "event", "event": EventOut} | {"type": "node", "node": NodeOut}
class ChainOut(BaseModel): root: NodeOut | None; count: int; first_time: datetime | None; last_time: datetime | None
    truncated: bool
class StorySummary(BaseModel): id: str; requested_at: datetime; profile: str | None; model: str | None
    person: dict | None; servers: list[str]; first: str | None; steps: int; risk_class: str | None
    outcome: str; decided_by: list[str]; seconds_to_decision: int | None
class Story(StorySummary): reason: str | None; expected_effect: str | None; undo: str | None
    events: list[EventOut]; next: EventOut | None
class StoryPage(BaseModel): items: list[StorySummary]; next_before: str | None
class AgentSessionRow(BaseModel): id: UUID; person: dict; profile: str; model: str | None; title: str | None
    started_at: datetime; ended_at: datetime | None; input_tokens: int; output_tokens: int; cost_microusd: int | None
class AuditOptions(BaseModel): people: list[dict]; profiles: list[str]; models: list[str]; systems: list[str]
    categories: list[dict]; actions: list[str]; servers: list[dict]; groups: list[dict]; tags: list[str]
class SavedViewIn(BaseModel): name: str (strip, 1..80); shared: bool = False
    view: Literal["timeline", "approvals", "human", "ai"]; filters: dict  # validated against Filters + outcome
class SavedViewOut(BaseModel): id: UUID; name: str; shared: bool; owner_name: str; is_mine: bool; can_edit: bool
    view: str; filters: dict; updated_at: datetime
```

### C8. Routes (`app/audit/router.py`, `APIRouter(prefix="/audit")`)

| Route | Guard | Records |
|---|---|---|
| `GET /events` (`Filters` + `limit≤100`, `before`) | any signed in (pin) | `audit.searched` kind `events` |
| `GET /events/{seq}` | pin; scope → 404 | — |
| `GET /events/{seq}/output` | pin; scope → 404; event without `execution_id` → 404 | — |
| `GET /chain?event=<seq>` | pin; scope → 404 | kind `chain` |
| `GET /approvals` (+ `outcome`) | pin | kind `approvals` |
| `GET /approvals/{tool_call_id}` | pin; no visible `approval.requested` → 404 | — |
| `GET /agent-sessions` (`before`) | `require_owner_or_auditor` | kind `agent_sessions` |
| `GET /options` | pin | — |
| `GET /views`, `POST /views`, `PUT /views/{view_id}`, `DELETE /views/{view_id}` | pin; writes `audited(...)` | `audit_view.created/updated/deleted` |

Actions (`app/audit/actions.py`): `AUDIT_SEARCHED = "audit.searched"`, `AUDIT_VIEW_CREATED = "audit_view.created"`, `AUDIT_VIEW_UPDATED = "audit_view.updated"`, `AUDIT_VIEW_DELETED = "audit_view.deleted"`.

### C9. Alert evidence

`AlertEvidenceIn {kind: Literal["alert"], alert_id: UUID}` joins the `EvidenceIn` union. Resolution: the `Alert` row must exist and its server's group must be visible (`access.sees`), otherwise 404 `not_found`. More than one alert in a message is 422 `too_many_alerts`. The resulting `Piece("alert", server.id, server.name, f"Alert: {rule_name}", text)` carries `text` built from the row, in lines: `Rule:`, `Metric:`, `Instance:`, `Condition: <comparison> <threshold>`, `Value:`, `Severity:`, `State:`, `Fired:`, `Resolved:`. It goes through the same `redact()`, and the stored and event entries add `"alert_id"`. When one alert is attached, `started`/`message_sent` pass `context={"alert_id": id, "server_group_id": group}` to `auth_event`.

Frontend: `EvidenceIn` adds `{kind: "alert"; alert_id: string}`, and `EvidenceDraft.kind` adds `"alert"` with `alertId: string | null`.

### C10. Frontend `lib/audit`

```ts
// filters.ts
export type AuditView = "timeline" | "approvals" | "human" | "ai" | "sessions";
export type RangeName = "1h" | "today" | "7d" | "custom";
export type Outcome = "ran" | "failed" | "rejected" | "expired" | "waiting";
export type AuditFilters = { range: RangeName; since: string | null; until: string | null; q: string;
  actor_type: "human" | "agent" | "system" | null; actor: string | null; for: string | null; person: string | null;
  category: string | null; action: string | null; server: string | null; group: string | null; tag: string | null;
  result: "success" | "failure" | "error" | null; risk: string | null; session: string | null; ip: string | null;
  outcome: Outcome | null };
export const DEFAULT_FILTERS: AuditFilters;          // range "7d", everything else empty
export const FILTER_KEYS: (keyof AuditFilters)[];
export function filtersFrom(params: URLSearchParams): AuditFilters;   // unknown values dropped
export function addressOf(f: AuditFilters): URLSearchParams;          // defaults left out
export function apiQuery(f: AuditFilters, fixed: Partial<AuditFilters>, now?: Date): URLSearchParams;
      // fixed wins; "today" sends since = local midnight, until = now (ISO); custom sends its two instants
export function sameFilters(a: AuditFilters, b: AuditFilters): boolean;
export function savedFilters(f: AuditFilters): Record<string, string>;   // relative range saved by name
// api.ts — types mirror C7; functions:
listEvents(q: URLSearchParams, before?: string); readEvent(seq: number); readOutput(seq: number); readChain(seq: number)
listStories(q, before?); readStory(id: string); listAgentSessions(before?); readOptions()
listSavedViews(); createSavedView(body); updateSavedView(id, body); deleteSavedView(id)
// links.ts
export type Reader = { role: PlatformRole | null; userId: string };
export type EventLinks = { transcript: string | null; recording: string | null; approval: string | null;
  server: string | null; output: boolean; change: boolean; chain: boolean; session: string | null; person: string | null };
export function linksOf(e: AuditEvent, reader: Reader): EventLinks;
// format.ts: ACTOR_LABELS, actorTypeOf(e), RESULT_LABELS, RANGE_LABELS, categoryLabel(key, options), shortId(id)
```
Link rules:
- `transcript` = `/assistant?session=<agent_session_id>&at=<time>`, offered to a platform role or the session's person (`on_behalf_of.id` or the actor id = reader).
- `recording` = `/audit/sessions/<remote_session>?at=<time>`, platform role only.
- `approval` = `/approvals?proposal=<tool_call_id>`.
- `server` = `/servers/<id>` from target `server` or `context.server_id`.
- `output` is true when `context.execution_id` is set; `change` when `e.change` is set; `chain` when `ids_of` finds any ID.
- `session` holds the agent or remote session ID for "Only this session". `person` holds the human actor or `on_behalf_of` ID for "Only this person".

## Steps

### Step 1. Migration 0033: search function, audit_log indexes and audit_saved_views

**Files.** New: `backend/migrations/versions/0033_audit_page.py` (C1). Modified: `backend/app/audit/models.py`, `backend/app/audit/__init__.py`, `backend/tests/test_migrations.py`, `backend/tests/security/test_db_privileges.py`.

**Test first.**
- In `tests/test_migrations.py`, add `test_0033_goes_down_and_up_with_a_saved_view`, after the 0032 test's pattern. Insert a probe user and an `audit_saved_views` row. Downgrade to "0032" and assert the table and `audit_search_text` are gone (`to_regclass`, `to_regprocedure`). Upgrade to head and assert the six index names exist in `pg_indexes` for `audit_log`. Clean up.
- Add `test_the_search_text_holds_string_values_not_keys`: `SELECT audit_search_text('a.b', 'ada', NULL, 'web-01', 'why', '{"cmd": "df -h", "n": 3}', '{"before": {"x": "old"}}')` contains `df -h` and `old` and not `cmd`/`before`.
- In `test_db_privileges.py`, add `"audit_saved_views": frozenset({"SELECT", "INSERT", "UPDATE", "DELETE"})` to `API_GRANTS`.

Run `megoocolab-runner services run test -- uv run pytest -q tests/test_migrations.py tests/security/test_db_privileges.py`. Expected failure: the revision and the table are missing.

**Implement.** Write C1. In `models.py`:
- Add `SEARCH_TEXT` (C3) and the indexes as `Index(...)` declarations: `Index("audit_log_context_idx", AuditEvent.context, postgresql_using="gin", postgresql_ops={"context": "jsonb_path_ops"})`, plus four btree indexes with `AuditEvent.time.desc()`.
- Declare the search index as `Index("audit_log_search_idx", text("audit_search_text(action, actor_name, on_behalf_of_name, target_name, reason, result_detail, change) gin_trgm_ops"), postgresql_using="gin")`.
- Add `class AuditSavedView(Base)` with `__tablename__ = "audit_saved_views"`, the constraints of C1, and `Index("audit_saved_views_owner_id_name_key", "owner_id", text("lower(name)"), unique=True)`.
- `CHAINED_COLUMNS` must not change: add no column to `AuditEvent`.
- Export `AuditSavedView` from `app/audit/__init__.py`.

`test_the_models_match_the_migrations` (`alembic check`) must stay quiet. If autogenerate reports the expression index, make the model's declaration match what reflection gives back. If it still differs, mark that one index `info={"skip_autogenerate": True}` and filter it with an `include_object` hook in `migrations/env.py`, and record that decision.

**Pass.** Same command, plus `tests/audit/test_writer.py`.

**Commit.** `feat(audit): the audit log gets a search index, lookup indexes and a table of saved views`

### Step 2. Category catalog

**Files.** New: `backend/app/audit/catalog.py` (C2), `backend/tests/audit/test_catalog.py`.

**Test first.**
- `category_of`: `auth.signed_in` → accounts; `access.denied` → blocked; `tool_call.blocked` → blocked; `tool_call.run` → agents; `execution.refused` → blocked; `execution.finished` → executions; `audit.searched` → audit; `foo.bar` → other.
- Every action constant (`str` matching `ACTION_PATTERN`) in `app/*/actions.py`, `app/gateway/audit.py`, `app/executor/audit.py` and `app/agents/actions.py` (imported and walked with `vars()`) has a category other than `other`.
- `category_condition` on DB rows: insert events with `put_event` (Step 3 helper; in this step, write the minimal helper `tests/audit_helpers.py: put_event(**fields)`, which builds an `Event` and calls `record()` in `SessionLocal`, then commits) and select by each key.

Run `megoocolab-runner services run test -- uv run pytest -q tests/audit/test_catalog.py`. Expected failure: ImportError.

**Implement.** C2.

**Pass.** Same command. **Commit.** `feat(audit): every action belongs to a category the Audit page can filter by`

### Step 3. Scope, keyset page and one event

**Files.** New: `backend/app/audit/reading.py` (`scope`, `Filters` with range/since/until only so far, `window`, cursor functions, `page`, `one`), `backend/tests/audit/test_reading.py`. Modified: `backend/tests/audit_helpers.py` (`put_event` takes `time` and is ordered by `record()`; `as_reader(access)` builds an `Access` for tests).

**Test first** (DB tests, fixture `empty_audit_log`):
- `scope`: an Owner and an Auditor see all events. An Admin of group A sees events with `context.server_group_id=A`, target `server_group/A`, and their own human and on-behalf-of events, but not group B's nor a group-less event of someone else. An Operator of A sees only own activity. A person who is Admin of A and Operator of B sees A plus their own. A person with no role sees only their own.
- Keyset: 120 events, 30 of them sharing one `time`: pages of 50 with `before` cover every seq once, newest first.
- `one`: a hidden seq and a missing seq both raise 404 `not_found`.
- `window`: `today` without `since` is 422 `bad_range`; `until < since` is 422 `bad_range`.

Run `megoocolab-runner services run test -- uv run pytest -q tests/audit/test_reading.py`. Expected failure: ImportError.

**Implement** as in C4 (range part). **Pass.** Same command.

**Commit.** `feat(audit): readers see only the events their roles allow, a page at a time`

### Step 4. Filters and full-text search

**Files.** New: `backend/app/audit/search.py` (C3), `backend/tests/audit/test_search.py`, `backend/tests/audit/test_filters.py`. Modified: `reading.py` (every `Filters` field and `conditions`).

**Test first.**
- `test_search.py`: part of a word (`pgr` finds `postgres`), a path (`/var/log`), several words (AND), `%` and `_` matched literally, a JSON value found and a JSON key not found, 2-letter word → 422 `search_too_short`, 9 words or 201 chars → 422 `search_too_long`. Then `EXPLAIN` of a search on the seeded table with `SET enable_seqscan = off` names `audit_log_search_idx`.
- `test_filters.py`: each filter of C4 alone, and two combined (e.g. `actor_type=agent` + `risk=destructive`); `ip` with a /24 network; bad ip → 422 `bad_address`; `tag` follows the server's current tags; `server` matches `context.server_id` on alert events.

Run `megoocolab-runner services run test -- uv run pytest -q tests/audit/test_search.py tests/audit/test_filters.py`.

**Implement** C3 and the C4 conditions. **Pass**, then also run `tests/audit/test_reading.py`.

**Commit.** `feat(audit): the log is filtered by every field the page offers and searched by any part of its text`

### Step 5. Recording audit.searched once per search

**Files.** New: `backend/app/audit/actions.py` (C8 actions), `backend/app/audit/searches.py` (C5), `backend/tests/audit/test_searches.py`.

**Test first** (use a fake `Request` from `tests/audit/test_http.py`'s pattern, or call through a tiny FastAPI app in the test):
- The first read records one event with `kind`, `filters`, `q`, `rows`, `fingerprint`.
- An identical read records nothing. Another filter records again.
- A read with only a different cursor (`before` / `page`) records nothing after the first, and a cursor read with no first page records one.
- `q` holding `ghp_` + 36 alphanumerics is stored masked (`[SECRET-LIKE]`).
- A relative range has the same fingerprint at two instants.
- With Valkey unreachable (monkeypatch `searches.valkey_client` to `from_url("valkey://127.0.0.1:1/0")`), every read records.
- With the chain lock held by another session (lock `audit_chain_head` FOR UPDATE in a second session, `LOCK_TIMEOUT` monkeypatched to `"100ms"`), the call raises 503 `audit_busy` and the key is gone.

Run `megoocolab-runner services run test -- uv run pytest -q tests/audit/test_searches.py`.

**Implement** C5. **Pass.** **Commit.** `feat(audit): each new search of the audit log is itself recorded`

### Step 6. Events routes: list, one event and its output

**Files.** New: `backend/app/audit/schemas.py` (EventOut, EventPage, OutputOut, ActorOut), `backend/app/audit/router.py`, `backend/tests/audit/test_events_api.py`. Modified: `backend/app/main.py` (`from app.audit.router import router as audit_router`; `api.include_router(audit_router)`), `backend/tests/security/test_permission_coverage.py` (pin `GET /api/audit/events`, `GET /api/audit/events/{seq}`, `GET /api/audit/events/{seq}/output`, reason "the reading filters itself by the person's scope").

**Test first** (`api`, `clock`, `signed_in`):
- An Auditor reads `/api/audit/events` and gets the EventOut keys of C7, with `hash`/`prev_hash` as 64 hex chars and `category` set. `next_before` pages at `limit`.
- The answer holds the auditor's own `audit.searched` only after the call (read again).
- An Operator gets only their own.
- `/events/{seq}` for a hidden event gives 404, the same as a missing one.
- `/events/{seq}/output` for an `execution.finished` event returns the `executions.output` row's output (insert with `approvals_helpers.insert_execution`), and 404 without `execution_id`.
- `limit=101` gives 422. The chain lock busy gives 503 and no items.

Run `megoocolab-runner services run test -- uv run pytest -q tests/audit/test_events_api.py tests/security/test_permission_coverage.py tests/security/test_audit_coverage.py`.

**Implement.** `Filters` is a dependency built from `Query` params (alias `for`). `GET /events` runs `reading.page`, then `record_search(kind="events")`, then returns. Output: `select Execution where id = context.execution_id`, then `{output, truncated, exit_status}`; check the columns in `app/approvals/models.py: Execution`.

**Pass.** **Commit.** `feat(audit): the API lists, opens and searches events within the reader's scope`

### Step 7. Chain tree and proposal story (pure)

**Files.** New: `backend/app/audit/tree.py` (C6), `backend/tests/audit/test_tree.py`.

**Test first** (AuditEvent objects built in memory, no DB). Build a list helper `incident()` for the staged night on `web-01`:
- `alert.fired` (target alert/A, context server_id, server_group_id)
- `agent_session.started` by the person (target agent_session/S, context alert_id=A)
- `agent_message.sent`
- `approval.requested` (T1) and `approval.viewed`
- `approval.edited` and `approval.granted`
- `tool_call.run` with `executions` [E1]
- `execution.started` / `execution.finished` E1
- `approval.requested` T2 and `tool_call.rejected`
- `tool_call.run` T3 of a read with no approval and no execution
- `alert.resolved`

Assert:
- The tree is alert A → session S → [proposal T1 → execution E1, proposal T2], with T3's event as a line of S, items in time order, titles and statuses as in C6, `count` = number of events.
- `build_chain` from E1's `execution.finished` gives the same root.
- Partial visibility: without `agent_session.started`, the session node's title falls back to `agent_session <8 chars>` and the session is the root.
- `approval.expired` without `agent_session_id` lands in its proposal, and `outcome_of` gives `expired`.
- A second alert sent later stays a line of S.
- `cap=5` keeps the earliest 5 and sets `truncated`.
- `fold_story` for T1 gives outcome `ran`, decided_by the approver, seconds to decision, steps count, and `next` = the agent's first event after T1's `tool_call.run`.

Run `megoocolab-runner services run test -- uv run pytest -q tests/audit/test_tree.py`.

**Implement** C6. **Commit.** `feat(audit): events fold into the tree of everything that came from one, and into a proposal's story`

### Step 8. GET /api/audit/chain

**Files.** Modified: `reading.py` (`async def chain_events(db, access, start) -> list[AuditEvent]`), `schemas.py` (NodeOut, ChainOut), `router.py`, `test_permission_coverage.py` (pin `GET /api/audit/chain`). New: `backend/tests/audit/test_chain_api.py`.

**chain_events**, every query ANDed with `scope(access)` and reading `CHAIN_CAP + 1` rows at most:
1. `ids = ids_of(start)`, with none → [].
2. Session: `ids.agent_session_id`, or else the first event with `context @> {tool_call_id}` and a `context ? 'agent_session_id'`.
3. Alert: `ids.alert_id`, or else the earliest event with `target_type='agent_session' AND target_id=S AND context ? 'alert_id'`.
4. Gather the alert's events (`target alert/A` OR `context @> {alert_id: A}`). The sessions are the `target_id`s of the human events among them, plus S. Each session's events are `context @> {agent_session_id}` OR target `agent_session/S`. Then add the events of every tool call ID seen (`context @> {tool_call_id}`), and for a remote start, `context @> {remote_session}`.
5. Dedupe by seq and sort by `(time, seq)`.

**Route.** 404 for a hidden start. Otherwise `build_chain`, then `record_search(kind="chain", filters={"event": seq})`, then the answer.

**Test first.** Seed the Step 7 incident through `put_event` and read as an Auditor from E1's seq: alert → session → proposal → execution. An Admin of another group gets 404 on the start. An Admin of the group sees the tree, minus the person's own events if they are outside scope. An event without IDs gives `root: null`. An `audit.searched` kind `chain` is recorded.

Run `megoocolab-runner services run test -- uv run pytest -q tests/audit/test_chain_api.py tests/security/test_permission_coverage.py`.

**Commit.** `feat(audit): the API follows an event's chain from the alert down to the executions`

### Step 9. Approvals view API

**Files.** New: `backend/app/audit/approval_stories.py`, `backend/tests/audit/test_approvals_api.py`. Modified: `schemas.py` (StorySummary, Story, StoryPage), `router.py`, `test_permission_coverage.py` (pin `GET /api/audit/approvals` and `GET /api/audit/approvals/{tool_call_id}`).

**Implement.**
- `async def stories(db, access, f: Filters, outcome, limit, before)`: page `approval.requested` events with `reading.page(..., extra=[outcome_condition(outcome)])`. Then read every scoped event with `context @> {tool_call_id}` for the page's IDs in one query (`or_(*contains)`), and the agent's first event after each end (one query per story is acceptable at 50).
- `outcome_condition` uses EXISTS subqueries on an aliased `AuditEvent` B, `B.context.op("@>")(func.jsonb_build_object("tool_call_id", A.context["tool_call_id"].astext))`:
  - ran: run with `failed_at` null, and not expired
  - failed: run with `failed_at` not null, or `tool_call.failed`
  - rejected: `tool_call.rejected`
  - expired: `approval.expired`
  - waiting: none of those four actions
- `async def story(db, access, tool_call_id) -> Story`: 404 without a visible `approval.requested`.
- Route `/approvals` records kind `approvals` with the `outcome` in filters.

**Test first.** Five proposals seeded with `put_event`, one per outcome. `outcome=` returns each alone. The summary fields match. `/approvals/{id}` has reason, expected_effect, undo, events, next. An Operator sees only proposals made on their behalf. A hidden one gives 404.

Run `megoocolab-runner services run test -- uv run pytest -q tests/audit/test_approvals_api.py tests/audit/test_tree.py`.

**Commit.** `feat(audit): the Approvals view tells each proposal's story from its events`

### Step 10. Agent sessions list and the remote sessions search

**Files.** New: `backend/tests/audit/test_agent_sessions_api.py`. Modified: `router.py` (`GET /agent-sessions`, `Depends(require_owner_or_auditor)`), `schemas.py` (AgentSessionRow), `backend/app/remote/router.py`, `backend/tests/remote/` (the existing list test file: grep `"/api/remote-sessions"` in `tests/remote` and extend it).

**Implement.**
- `/agent-sessions`: `AgentSession` joined with `User` (name, email), newest `started_at` first. The keyset cursor is `(started_at, id)`, 50 per page. Tokens and cost are summed from `agent_messages` with `app.agents.transcript.totals` (one grouped SQL sum over `input_tokens`, `output_tokens`, `cost_microusd` per session is better). It records kind `agent_sessions`.
- `list_remote_sessions` gains `request: Request, user: CurrentUser` and calls `record_search(db, request, user, "remote_sessions", {state, type, person, server, since}, None, rows)` before returning. Keep its docstring true: "Records audit.searched once per new search."

**Test first.**
- An Auditor lists two persons' sessions with tokens and cost. An Operator gets 403.
- The second identical read records nothing.
- `GET /api/remote-sessions` twice with the same filters records one `audit.searched` with kind `remote_sessions`, and page 2 records nothing new.

Run `megoocolab-runner services run test -- uv run pytest -q tests/audit/test_agent_sessions_api.py tests/remote/<that file> tests/security/test_permission_coverage.py`.

**Commit.** `feat(audit): owners and auditors list every agent session, and reading the sessions lists is audited`

### Step 11. Picker options

**Files.** New: `backend/app/audit/options.py`, `backend/tests/audit/test_options_api.py`. Modified: `router.py`, `schemas.py` (AuditOptions), `test_permission_coverage.py` (pin `GET /api/audit/options`).

**Implement.** `async def options(db, access, user) -> AuditOptions`:
- people: a platform role gets all users; anyone else gets themself plus users holding a grant in their Admin groups (`{id, name}`).
- profiles and models: `DISTINCT actor_details->>'profile'` / `'model'` from scoped agent events in the last 90 days.
- systems: `SYSTEM_COMPONENTS`.
- categories: `[{key, label}]` incl. Other.
- actions: `DISTINCT action` of scoped events in the last 90 days, sorted.
- servers, groups and tags: everything for a platform role; for anyone else, their Admin groups' servers and groups, plus servers they see through any grant (`access.visible_group_ids()`).

**Test first.**
- An Owner gets every person; an Admin of A gets A's people and not B's; an Operator gets only themself.
- Servers are cut the same way. The actions come from visible events only.
- No `audit.searched` is recorded.

Run `megoocolab-runner services run test -- uv run pytest -q tests/audit/test_options_api.py`.

**Commit.** `feat(audit): the filter pickers offer only what the reader may see`

### Step 12. Saved views API

**Files.** New: `backend/app/audit/saved_views.py`, `backend/tests/audit/test_saved_views_api.py`. Modified: `router.py` (four routes; writes with `dependencies=[audited(actions.AUDIT_VIEW_*)]`), `schemas.py` (SavedViewIn/Out), `test_permission_coverage.py` (pin the four routes: "the list and the save filter and check by the person itself").

**Implement** after `app/logs/views.py`:
- `MAX_VIEWS = 100`.
- A shared view is listed to everyone; private views only to their owner. `can_edit` = mine or Owner.
- `_editable`: a missing view or another person's private view gives 404; another person's shared view gives 403 unless the reader is the Owner.
- 409 `view_name_taken` / `too_many_views` / `no_change`; `flush_unique(db, "audit_saved_views_owner_id_name_key", "view_name_taken")`.
- The target is `Target(type="audit_view", ...)`, with `changes()`.
- Validate `filters` by `Filters.model_validate` plus an optional `outcome`. A relative range drops `since`/`until`. A bad filter gives 422.

**Test first.** Mirror `tests/logs/test_log_views_api.py`: save and list, private hidden from others, shared listed to an Operator, the Owner edits a shared view, others get 403, name clash 409, 101st 409, no change 409, events recorded with change, delete.

Run `megoocolab-runner services run test -- uv run pytest -q tests/audit/test_saved_views_api.py tests/security/test_audit_coverage.py tests/security/test_permission_coverage.py`.

**Commit.** `feat(audit): people save audit views for themselves or share them with everyone`

### Step 13. Alert evidence

**Files.** Modified: `backend/app/agents/schemas.py` (`AlertEvidenceIn` in the union), `backend/app/agents/evidence.py` (C9: `_alert`, the `too_many_alerts` check, `Piece.kind` adds `"alert"`, an optional `alert_id: UUID | None = None` field, `alert_id` in the stored and event dicts when set), `backend/app/agents/sessions_service.py` (`_checked` also returns the context; `start` and `send` pass `context=` to `auth_event`), `backend/tests/agents/test_evidence_api.py`, `backend/tests/security/test_canary.py`.

**Test first.**
- `test_evidence_api.py`: an alert piece of a visible server is stored with label `Alert: <rule>`, its row facts and `alert_id`. The person's `agent_session.started` has `context == {"alert_id": ..., "server_group_id": ...}` and the same for `message_sent`. A missing alert, or one on a group the person does not see, gives 404. Two alerts give 422 `too_many_alerts`. A resolved alert still goes.
- Canary: in `test_no_agent_secret_leaks_through_evidence_a_secret_like_message_or_the_session_socket`, add an alert whose `rule_name` holds the agent canary value (insert with `alerts_helpers.make_alert`, then set `rule_name`). Send it as evidence on a second message and assert it is redacted like the logs piece.

Run `megoocolab-runner services run test -- uv run pytest -q tests/agents/test_evidence_api.py tests/agents/test_sessions_api.py tests/security/test_canary.py`.

**Commit.** `feat(assistant): a person sends an alert to the assistant as evidence, and the alert joins the chain`

### Step 14. Audit access security suite

**Files.** New: `backend/tests/security/test_audit_access.py`. Modified: `AGENTS.md` (Security suites list: add "audit-access" after "approval-bypass", plus one sentence on what it proves).

**Test** (it should pass at once; any failure is a scope leak to fix in the module named):
- Seed events in groups A and B, group-less events, and events of each person.
- For each role (Owner, Auditor, Admin A, Operator A, Admin A + Operator B, none), call every read route: `/events`, `/events/{seq}`, `/events/{seq}/output`, `/chain`, `/approvals`, `/approvals/{id}`, `/agent-sessions`, `/options`, `/views`.
- Assert no seq outside the role's expected set appears anywhere in the JSON. Collect `seq`s recursively, and for options collect IDs.
- A hidden event's answer equals a missing seq's answer (status and body).
- A shared view of an Auditor read by an Operator returns only the Operator's scope with its filters.

Run `megoocolab-runner services run test -- uv run pytest -q tests/security/test_audit_access.py`.

**Commit.** `test(security): no audit read answers outside the reader's scope`

### Step 15. Done-when: the staged incident chain end to end

**Files.** New: `backend/tests/audit/test_done_when.py`.

**Test** (fixtures and flow after `tests/security/test_canary.py::test_no_provider_key_or_agent_secret_leaks_through_an_agent_session`: `api, clock, worker_sessions, gateway_sessions, executor_sessions, executor, fake_server`, `ModelStub`, `gateway_with_executor`, `Runner`):
1. `make_inventory()` and `fake_server_in(fake_server, group, "web-01")`.
2. An alert row and its `alert.fired` event, written through `app.alerts.actions`' event builder (or the collector's transition path used in `tests/alerts`).
3. A person (Owner) starts a session through the API with `evidence=[{"kind": "alert", "alert_id": ...}]`.
4. The stub model proposes `uptime` on web-01. The decider views it (`POST /viewed`), edits the command (`POST /steps/1/command`) and approves. The runner finishes.
5. An Auditor reads the `execution.finished` seq from `/api/audit/events?action=execution.finished`, then `GET /api/audit/chain?event=<seq>`.

Assert:
- root.kind == alert, its child is the session, then the proposal (status `ran`), then the execution.
- `/api/audit/approvals` lists the proposal with outcome `ran`, decided_by the decider, and `next` set.

Run `megoocolab-runner services run test -- uv run pytest -q tests/audit/test_done_when.py`.

**Commit.** `test(audit): an auditor follows a staged incident from the alert to the execution`

### Step 16. Frontend audit library

**Files.** New: `frontend/src/lib/audit/api.ts`, `filters.ts`, `links.ts`, `format.ts`, `frontend/src/lib/audit/__tests__/filters.test.ts`, `links.test.ts`, `format.test.ts`. Modified: `frontend/src/lib/assistant/risk.ts` (add `platform_read: { label: "Platform read", text: "text-muted-foreground", border: "border-line", bg: "bg-muted" }`; widen the `RISK` key type), with its test.

**Test first.**
- filters: the address round trip leaves defaults out; unknown values are dropped; "today" makes since = local midnight; fixed filters win; `savedFilters` drops since/until for relative ranges.
- links: each link per reader (Owner, Auditor, the session's person, another Operator) as in C10.
- format: the labels.

Run `npx vitest run src/lib/audit src/lib/assistant/__tests__` (with `npx tsc --noEmit`).

**Implement** C10 with `apiFetch` from `@/lib/api`.

**Commit.** `feat(audit): the browser reads audit filters from the address and knows each event's links`

### Step 17. Actor badges, event rows and the filter bar

**Files.** New: `frontend/src/components/audit/actor-badge.tsx`, `event-rows.tsx`, `filter-bar.tsx`, and tests `components/audit/__tests__/actor-badge.test.tsx`, `event-rows.test.tsx`, `filter-bar.test.tsx`.

**UI.**
- `ActorBadge({type})`: Human cyan (`text-cyan-ink border-cyan`), AI agent violet, System muted, uppercase.
- `EventRows({events, selected, onOpen, onPerson})`: a table with Time, Actor (badge + name; a human name is a button calling `onPerson(id)`), Action (mono dotted name), Target, Result, Risk (a badge with the word). The risk colour is the row's left border (`riskOf(cls).border`).
- `FilterBar({filters, options, fixed, hidden, onChange, onRefresh})`:
  - Range presets (Last hour, Today, Last 7 days, Custom with two `datetime-local` inputs).
  - Search input (applied on Enter).
  - Six visible `Select`s: actor type, actor, category, server, result, risk.
  - "More filters" popover: on-behalf-of, action, group, tag, address.
  - Active filters as chips with remove buttons, and a Refresh button.
  - Fixed filters are hidden.

**Test first.** Rows render badges and the left border class; a click calls onOpen with seq; Enter in search calls onChange with q; a chip's remove clears that key; More filters shows the five; fixed `actor_type` hides its select.

Run `npx vitest run src/components/audit/__tests__/actor-badge.test.tsx src/components/audit/__tests__/event-rows.test.tsx src/components/audit/__tests__/filter-bar.test.tsx`, then `npx tsc --noEmit` and `npx eslint` on the new files.

**Commit.** `feat(audit): rows show who acted and how risky it was, and a filter bar narrows them`

### Step 18. Event timeline with infinite scroll and the event panel

**Files.** New: `frontend/src/components/audit/event-timeline.tsx`, `event-panel.tsx`, tests `event-timeline.test.tsx`, `event-panel.test.tsx`.

**UI.**
- `EventTimeline({basePath, baseQuery, fixed, reader})`:
  - Reads `useSearchParams()`, `filtersFrom`, `event`.
  - Writes with `router.replace(basePath + "?" + params, {scroll: false})`, keeping `baseQuery` keys (`view`, `tab`) and dropping `saved` when the filters change (Step 22 adds `saved`).
  - First page 50. More pages load when a sentinel is on screen (`useOnScreen` from `src/hooks/use-on-screen.ts`). Refresh reloads the first page; there is no automatic refresh.
  - Errors show `messageFor(detail)` (e.g. `audit_busy`, `search_too_short`).
- `EventPanel({seq, reader, onClose, onFilter})` on `ui/sheet.tsx`, side right, `sm:max-w-[34rem]`:
  - Reads `readEvent(seq)`, with 404 shown as "This event does not exist or you may not see it".
  - Sections: summary, actor and on-behalf-of, target, source, context IDs, reason, change as before/after blocks, result detail, Output (button → `readOutput`), links (`linksOf`), "Only this session", "Only this person", raw JSON in a `<pre>`, hash.
- Add messages for `audit_busy`, `search_too_short`, `search_too_long`, `bad_range`, `bad_address`, `too_many_alerts` in `src/lib/auth/messages.ts` (check where `messageFor` maps details).

**Test first.**
- A first page then a second when the observer fires (`src/__tests__/helpers/intersection-observer.ts`).
- Refresh refetches. A click sets `?event=`. The panel's sections and links per reader.
- Output loads on demand. 404 text.

Run `npx vitest run src/components/audit/__tests__/event-timeline.test.tsx src/components/audit/__tests__/event-panel.test.tsx`, with tsc and eslint.

**Commit.** `feat(audit): the timeline scrolls through events and opens each in a side panel with its links`

### Step 19. Audit page views per role, and the Sessions view

**Files.** Rewrite: `frontend/src/components/audit/audit-page.tsx`. New: `agent-sessions-list.tsx` and its test. Modified: `components/audit/__tests__/audit-page.test.tsx`, `session-page.tsx` (back link to `/audit?view=sessions`, text "Back to sessions") and its test, `frontend/src/app/(app)/audit/page.tsx` (wrap in `<Suspense>` because of `useSearchParams`).

**UI.**
- Reads `/auth/me` to build the `Reader`, and `?view=` to pick the view.
- View tabs for everyone: Timeline, Approvals, Human activity, AI activity. Owner and Auditor also get Sessions. The placeholder goes away.
- Human activity and AI activity render `EventTimeline` with `fixed={{actor_type: "human"}}` / `"agent"`. AI activity adds a Cost column, taken from `result_detail.cost_microusd` and tokens when present (pass `extraColumn` to EventRows).
- Approvals shows a "Coming in this page" skeleton until Step 21. Write Step 21's view behind this tab; the tab exists now.
- Sessions has a switch "Remote sessions | Agent sessions" (`?sessions=agent`): the existing `SessionsList` (its 10 s refresh kept) or `AgentSessionsList` (person, profile, model, title, started, ended, tokens, cost; rows link to `/assistant?session=<id>`).

**Test first.**
- An Operator sees four tabs and no Sessions; an Auditor sees five.
- `?view=ai` fixes the actor type in the API query.
- The Sessions switch.
- The agent list rows.

Run `npx vitest run src/components/audit/__tests__/audit-page.test.tsx src/components/audit/__tests__/agent-sessions-list.test.tsx src/components/audit/__tests__/session-page.test.tsx`, with tsc and eslint.

**Commit.** `feat(audit): everyone opens the Audit page and reads the views their role allows`

### Step 20. The chain view

**Files.** New: `frontend/src/components/audit/chain-view.tsx` and its test. Modified: `audit-page.tsx` (when `?chain=<seq>` is set, render `ChainView` full width instead of the views), `event-panel.tsx` ("Show the chain" button, disabled when `!links.chain`, sets `chain=<seq>`), the panel test.

**UI.**
- Header: "Back to the Timeline" (drops `chain`), plus a count of lines drawn, first and last time, and a truncated notice.
- Nested tree: a node shows a kind icon, title, status badge and risk badge, and is collapsible. An event line shows time, actor badge and action. Clicking a line sets `?event=` and opens the same `EventPanel`.

**Test first.** The mockup's incident payload renders alert → session → proposals → execution in order. The header counts the drawn lines. A click opens the panel. A `root: null` answer says the event has no chain. The panel button navigates.

Run `npx vitest run src/components/audit/__tests__/chain-view.test.tsx src/components/audit/__tests__/event-panel.test.tsx src/components/audit/__tests__/audit-page.test.tsx`, with tsc and eslint.

**Commit.** `feat(audit): an auditor follows everything that came from an event as one tree`

### Step 21. The Approvals view

**Files.** New: `frontend/src/components/audit/approvals-view.tsx` and its test. Modified: `audit-page.tsx` (Approvals tab renders it), `audit-page.test.tsx`.

**UI.**
- The filter bar (same `FilterBar`) plus an Outcome select: Ran, Failed, Rejected, Expired, Waiting.
- One row per proposal: requested, agent profile and model, person, servers, first command, steps, risk, outcome, decided by, time to decision. Infinite scroll as the timeline.
- A row expands (`?proposal=<id>` in the Audit address) into its story as steps: proposed (reason, expected effect, undo), seen by, edited (before and after), approved or rejected, executed (exit status per server), and what the agent did next. Every step's event opens the panel. A link points to `/approvals?proposal=<id>`.

**Test first.** Rows from a page; the outcome filter in the API query; expanding fetches `readStory` and lists the steps in order; a step opens the panel.

Run `npx vitest run src/components/audit/__tests__/approvals-view.test.tsx src/components/audit/__tests__/audit-page.test.tsx`, with tsc and eslint.

**Commit.** `feat(audit): the Approvals view opens each proposal into its story`

### Step 22. Saved views menu

**Files.** New: `frontend/src/components/audit/views-menu.tsx`, `save-view-dialog.tsx`, `delete-view-dialog.tsx` and tests (copy the structure of `components/logs/views-menu.tsx`, `save-view-dialog.tsx`, `delete-view-dialog.tsx`). Modified: `event-timeline.tsx` and `approvals-view.tsx` (the menu in the bar when `basePath === "/audit"`), and their tests.

**Behaviour.**
- Opening a view sets `view` and the view's filters plus `?saved=<id>`.
- A "Changed" badge shows when `!sameFilters(current, saved)`.
- Save, Save as, Rename/Share and Delete follow the Logs menu.
- A `saved` ID not in the list is dropped from the address.
- A view saved from the Human/AI views stores `view: "human" | "ai"`.

**Test first.** Lists mine and shared; open sets the address; Changed appears after a filter change; save sends `savedFilters`; 409 `view_name_taken` shows in the dialog; delete confirms.

Run `npx vitest run src/components/audit/__tests__/views-menu.test.tsx src/components/audit/__tests__/save-view-dialog.test.tsx src/components/audit/__tests__/delete-view-dialog.test.tsx src/components/audit/__tests__/event-timeline.test.tsx`, with tsc and eslint.

**Commit.** `feat(audit): people save and share their audit filters as views`

### Step 23. Audit tabs on the server page and the profile, and the Users menu item

**Files.** Modified:
- `frontend/src/components/servers/server-page.tsx`: tab `"audit"` last, shown on every server including Windows. Today a Windows server shows Overview only; the Audit tab joins it. It renders `EventTimeline basePath={`/servers/${id}`} baseQuery={{tab: "audit"}} fixed={{server: id}}`.
- `components/servers/__tests__/server-page.test.tsx`: update the pinned tab order and add a Windows server's Audit tab.
- `frontend/src/components/profile/profile-page.tsx`: tabs Profile | Audit by `?tab=audit`; Audit renders `EventTimeline basePath="/profile" baseQuery={{tab: "audit"}} fixed={{person: me.user.id}}`.
- `frontend/src/app/(app)/profile/page.tsx`: wrap in `<Suspense>`.
- `components/profile/__tests__`: the tabs.
- `frontend/src/components/settings/users-page.tsx`: a row menu item "Audit" → `router.push("/audit?person=<id>")`; and its test in `components/settings/__tests__`.

**Test first** for each change as listed. Run `npx vitest run src/components/servers/__tests__/server-page.test.tsx src/components/profile/__tests__ src/components/settings/__tests__/users-page.test.tsx` (check the actual test file name with `ls`), with tsc and eslint.

**Commit.** `feat(audit): a server's page and one's own profile show their Audit tab`

### Step 24. Links land at the moment: ?at= on recordings and transcripts

**Files.** Modified: `frontend/src/components/audit/session-page.tsx` (reads `?at=`; `startMs = clamp(Date.parse(at) - Date.parse(session.started_at), 0, durationMs)`; passes `startAt` to the players), `recording-player.tsx` and `desktop-player.tsx` (optional `startAt?: number`: once loaded, `player.seek(startAt)`), `frontend/src/components/assistant/assistant-page.tsx` (reads `at`, passes `scrollTo` to `Conversation`), `conversation.tsx` (optional `at?: string`: after the rows load, scroll the first row with `created_at >= at` into view, else the end; rows get `data-row-time`). Plus the tests in `components/audit/__tests__/session-page.test.tsx`, `recording-player.test.tsx`, `desktop-player.test.tsx`, `components/assistant/__tests__/conversation.test.tsx` and `assistant-page.test.tsx`.

**Test first.** The players seek to the clamped ms (spy on the fake player's `seek`); a time before the start seeks 0; the conversation calls `scrollIntoView` on the right row (stub `Element.prototype.scrollIntoView`), or the end when none.

Run `npx vitest run` on those five files, with tsc and eslint.

**Commit.** `feat(audit): a recording or transcript link opens at the event's moment`

### Step 25. "Ask the assistant" on firing alerts

**Files.** Modified:
- `frontend/src/lib/assistant/api.ts` (`EvidenceIn` alert member).
- `frontend/src/lib/assistant/chat.ts`: `EvidenceDraft` gets `kind` `"alert"` and `alertId: string | null`. `evidenceIn` maps an alert draft to `{kind: "alert", alert_id}`. `addEvidence` refuses a second alert (returns false).
- `frontend/src/components/assistant/send-to-assistant.tsx`: accepts an optional `label` and `compact` button text "Ask the assistant". Pieces of kind alert skip the size check.
- `frontend/src/components/assistant/composer.tsx`: an alert chip shows `Alert: <rule>` with a bell icon, and no line count.
- `frontend/src/components/alerts/alert-rows.tsx`: new last column, the button only on `state === "firing"` rows, built as `{kind: "alert", alertId: a.id, serverId: a.server_id, serverName: a.server_name, label: "Alert: " + a.rule_name, text: "", lines: 0, remoteSessionId: null}`.
- `alerts-card.tsx`, `server-alerts-tab.tsx`: the header column.

Tests: `lib/assistant/__tests__` (chat), `components/assistant/__tests__/send-to-assistant.test.tsx` and `composer.test.tsx`, `components/alerts/__tests__/alert-pieces.test.tsx`, `alerts-card.test.tsx`, `server-alerts.test.tsx`.

**Test first.** A firing row has the button and a resolved one does not; a click opens a chat tab with the alert chip and goes to `/sessions`; the sent body holds `{kind: "alert", alert_id}`; a second alert is refused with a notice.

Run `npx vitest run` on those files, with tsc and eslint.

**Commit.** `feat(alerts): a firing alert is sent to the assistant from its row`

## Final verification

Backend, from `backend/`:
- `megoocolab-runner services run test -- uv run pytest -q -n auto` (the full suite, parallel).
- `make test-security` (from the repository root).
- `megoocolab-runner services run test -- uv run pytest -q tests/test_migrations.py` (0033 down and up; `alembic check` quiet).
- `megoocolab-runner services run image -- uv run pytest -m docker`.
- `megoocolab-runner services run stack -- uv run pytest -m stack`.

Frontend, from `frontend/`:
- `npx tsc --noEmit`
- `npm run lint`
- `npm test`
- `npm run build`
- `megoocolab-runner services run web -- npm run test:image`

Then follow the done-when by hand in the stack: send a firing alert to the assistant, approve the proposal, open Audit as an Auditor, filter `action=execution.finished`, open the event and press "Show the chain".
