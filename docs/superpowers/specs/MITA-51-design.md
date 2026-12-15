# MITA-51: Audit page — timeline, views, filters, event panel, chain, saved views and Audit tabs

This design goes with mockup **v2** ("Audit page: timeline, views, filters, event panel and chain v2"). v2 is v1, which was accepted as drawn, with three corrections: the Approvals view's Outcome filter lists *Ran, Failed, Rejected, Expired, Waiting* (a blocked command never becomes a proposal), the "Ask the assistant" screen says the chat opens in the chat tab on the Sessions page, and the chain header counts the lines drawn.

## Goal

Anyone signed in opens **Audit** and reads the events they may see: an Owner or Auditor everything, an Admin their groups, everyone their own activity. They filter and search them, open an event to see every field and its links, and follow "everything that came from this" as one tree, from an alert a person sent to the assistant down to the executions. Approvals get a view that tells each proposal's story, sessions list agent sessions too, filters can be saved, and a server's page and one's own profile get an Audit tab.

## Terms

| Term | Meaning | Avoid |
|---|---|---|
| **Event** | One row of the audit log. | record, entry, log line |
| **View** | One of the Audit page's top tabs: Timeline, Approvals, Human activity, AI activity, Sessions. | tab (for these) |
| **Saved view** | A named set of filters a person keeps, private or shared. | bookmark, preset |
| **Audit tab** | The tab on a server's page or on one's profile that shows the Timeline for that one item. | — |
| **Scope** | The events one reader may see. | permissions (those are the nine group switches) |
| **Own activity** | The events where the person is the actor, or the person an agent acted for (`on_behalf_of`). | my events |
| **Person filter** | The filter "this person did it, or it was done for them". | user filter |
| **Search** | One read of events, proposals or sessions on the Audit page or an Audit tab with one set of filters and search text, whatever the view. | query |
| **Search text** | The text of one event the search looks in: its action, actor, on-behalf-of and target names, its reason, and the values inside its result detail and change. | — |
| **Chain** | Every event tied to one event through recorded IDs, shown as a tree. | hash chain (that is MITA-7's integrity chain in `app/audit/chain.py`), trail |
| **Proposal** | As in MITA-47: an agent's tool call that asked for approval. Its ID is the tool call's ID. | request |

## Decisions

### Locked decisions

**1. A person sends an alert to the assistant as evidence, and that writes the alert into the chain.**

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **Alert as evidence ("Ask the assistant")** | good | good | mixed | — |
| Near in time, marked "not linked" | mixed | mixed | good | — |
| Filter only, chain starts at the session | poor | good | good | — |

Weakest axis: risk. It adds a feature to a large design and changes the session's message route, which the canary and secret-scan suites guard: it could break there, and is easy to undo. Rejected: *near in time* can show an unrelated alert or miss the right one; *filter only* meets the done-when by filtering, not by the tree. The audit log is append-only, so a link not written now can never be added to past incidents.

**2. An Admin sees the events that carry one of their groups, plus their own activity. Group-less events stay with the Owner and Auditors.**

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **Their groups and their own activity** | good | good | good | — |
| Also their members' activity | good | mixed | poor | — |
| Also platform events | mixed | mixed | mixed | — |

Best or tied on every axis. Rejected: *members' activity* shows an Admin sign-ins, addresses and what a person did in groups the Admin does not manage; *platform events* needs a hand-kept list of which actions count. Everyone signed in sees their own activity, so the Audit page opens for everyone and its placeholder goes away.

**3. Every new search, by anyone, writes an `audit.searched` event.**

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **Every new search, by anyone** | mixed | good | good | good |
| Only searches with a filter or text | good | mixed | mixed | good |
| Only an Auditor's searches | good | poor | mixed | good |
| Every request | poor | good | mixed | poor |

Weakest axis: UX. A reader sees their own "searched the audit log" rows at the top of the Timeline; they are one filter away from hidden. Rejected: *filtered only* leaves reading the whole log without a trace; *auditors only* contradicts PRD §14.4's "every search"; *every request* floods the log and takes the chain lock on every scroll.

### Routine choices

- One design for the whole task (the person's answer), no follow-up tasks.
- Search matches any part of the search text through a `pg_trgm` index (the person's answer). The index is on an expression: `audit_log` gets no new column, because an event's hash covers every column but four.
- A person's trail: `/profile` gets tabs Profile and Audit; anyone else's trail is the Audit page with the person filter, reached from a name in a row and from a new "Audit" item in the Owner's Users row menu (the person's answer). No new user page.
- Mockup items accepted as drawn: the event panel slides over the page (`?event=`); the chain is its own mode of the page (`?chain=`); default range Last 7 days with presets Last hour, Today, Last 7 days, Custom; a Refresh button and no automatic refresh; six filters visible and five behind "More filters", active filters as chips; the Sessions view stays with the Owner and Auditors and gains "Remote sessions | Agent sessions"; saved views work like the Logs views; AI activity has a Cost column; the Approvals view opens each row into a story of steps; "Ask the assistant" is a button in a new last column of firing alerts' rows; actor badges Human cyan, AI agent violet, System muted, with the risk colour as the row's left border plus a badge with the word.
- Human activity and AI activity are the Timeline with the actor type fixed to `human` or `agent`.
- The Approvals view and the chain are built from events, not from the `tool_calls` and `approvals` tables: they share the Timeline's filters and scope, and they survive the deletion of what they describe.
- Rows show the stable dotted action name. Categories are a fixed list mapped from action prefixes in one backend module.
- An event's identity in addresses and routes is its `seq`.
- The server's Audit tab shows on every server, Windows included, to anyone who can open the server's page; the scope decides what it lists.
- The first page of a search is 50 events; older ones load as the list's end scrolls into view.

## Verified facts

- No read API exists over `audit_log`; its only reader is one remote session's file actions (`backend/app/remote/file_events.py`). The table has its primary key `(seq, time)` and `audit_log_time_idx` only (`backend/app/audit/models.py`), 30-day chunks, and append-only triggers (`migrations/versions/0002_audit_log.py`).
- `CHAINED_COLUMNS` is every column except `seq`, `time`, `prev_hash`, `hash` (`backend/app/audit/models.py`): a new column would enter the hash.
- The API role has SELECT and INSERT on `audit_log`, and SELECT on `executions` including `output` (`backend/tests/security/test_db_privileges.py`).
- Context keys in use: `server_group_id`, `agent_session_id`, `tool_call_id`, `execution_id`, `remote_session`, and `server_id` on alert events only. `approval.expired` carries `tool_call_id` but no `agent_session_id` (`approvals/sweeper.py`). `agent_session.started` and `.message_sent` by the person carry no context (`agents/sessions_service.py`); `auth_event` already accepts `context=` (`auth/service.py`).
- Alert events have target `alert/<id>` (`alerts/actions.py`). Evidence has two kinds, `terminal` and `logs`, each tied to a server because redaction is per server (`agents/evidence.py`, `agents/schemas.py`). "Send to assistant" puts pieces into a chat tab of the `TerminalStore` and goes to `/sessions` (`frontend/src/components/assistant/send-to-assistant.tsx`).
- Roles: platform `owner`, `auditor`; per group `admin`, `operator` (`access/permissions.py`). `Access.visible_group_ids()`, `manages()`. Proposals are readable by platform roles, the group's Admins and the session's person (`approvals/views.py: readable`).
- `GET /api/remote-sessions` and recordings answer the Owner and Auditors only (`remote/router.py`); `GET /api/agent-sessions` lists one's own sessions only; `GET /api/users` answers the Owner only.
- Saved views precedent: `log_views` (`migrations/versions/0013_log_views.py`, `logs/views.py`, `logs/views_router.py`; frontend `components/logs/views-menu.tsx`).
- The audit-coverage suite checks POST, PUT, PATCH and DELETE routes only; GET routes that record an event call `record()` themselves (`processes/listing_router.py`). Every signed-in route needs an access guard or a pin in `ANY_SIGNED_IN` (`tests/security/test_permission_coverage.py`).
- The database image is `timescale/timescaledb-ha:pg18` in the stack and the tests; migration 0001 creates extensions. No text search exists yet.
- Frontend: URL filter pattern `readAddress` / `go` (`components/approvals/approvals-page.tsx`), `stateFrom` / `queryOf` (`lib/logs/sources.ts`); `ui/sheet.tsx` exists and no page uses it; no Tabs, combobox or date picker component; server tabs by `?tab=` and a Windows server shows Overview only (`components/servers/server-page.tsx`); risk styles in `lib/assistant/risk.ts` lack `platform_read`; both recording players have `seek(ms)` but take no start position; the transcript loads whole, rows carry `created_at`, and nothing scrolls to an item (`components/assistant/conversation.tsx`).
- Recording time zero is about `remote_sessions.started_at`; no recording start time is stored (`remote/recording.py`).
- Agent costs: `agent_message.sent` and `agent_session.ended` hold `input_tokens`, `output_tokens`, `cost_microusd` (`agents/audit.py`).
- System actors in use: `backend`, `cli`, `collector`, `executor`, `gateway`, `approvals`, `logs`.

## Architecture

**Backend, `backend/app/audit/`** (new modules beside the writer):

| Module | Responsibility |
|---|---|
| `catalog.py` | Categories and the action prefixes of each; the explicit actions of "Blocked actions" and "The audit itself"; the system components. Unknown prefix: "Other". |
| `reading.py` | `scope(access)`: the SQL condition of what a reader may see. `Filters` and their conditions. The keyset page. One event by `seq`. |
| `search.py` | Words of the search text into `ILIKE` conditions on `audit_search_text(...)`, wildcards escaped. |
| `searches.py` | Records `audit.searched`, once per person and fingerprint while a Valkey key lives. |
| `tree.py` | Pure: a list of events into the chain's tree and into a proposal's story. |
| `approval_stories.py` | The Approvals view: a page of `approval.requested` events and their folded summaries; one story. |
| `saved_views.py` | Saved views: rules and events, after `logs/views.py`. |
| `options.py` | What the filter pickers offer, cut to the reader's scope. |
| `schemas.py`, `router.py`, `actions.py` | The `/api/audit` routes and the new action names. |

`agents/evidence.py`, `agents/schemas.py` and `agents/sessions_service.py` gain the `alert` evidence kind. `remote/router.py` records the search of the remote sessions list. `models.py` declares the new indexes and `AuditSavedView`.

**Scope.** Owner or Auditor: everything. Anyone else: `actor_type = 'human' AND actor_id = me`, or `on_behalf_of_id = me`, or `context.server_group_id` in the groups where the person is Admin, or target `server_group` in those groups. The groups are read on every request, and an event keeps the group written on it. Every route below applies this one condition, the chain and the Approvals view included.

**Chain.** A node is an alert, an agent session, a proposal, an execution or a remote session. An execution's parent is its tool call; a proposal's is its agent session; an agent session's is the first alert a person sent to it, if any. The chain of an event is the tree of its top ancestor. The reader's scope cuts it. A tool call that asked for no approval and ran nothing on a server is a line of its session, not a node. Events are read through the context index: by `alert_id`, then `agent_session_id`, then `tool_call_id` (which also finds `approval.expired`), or by `remote_session`.

**Frontend.** `lib/audit/` holds `api.ts`, `filters.ts` (address to filters and back, defaults left out), `links.ts` (an event's links for this reader) and `format.ts`. `components/audit/` gains `event-timeline.tsx` (filter bar, chips, rows, infinite scroll, panel; takes fixed filters, so the three event views and both Audit tabs are this one component), `filter-bar.tsx`, `event-rows.tsx`, `event-panel.tsx` (on `ui/sheet.tsx`), `chain-view.tsx`, `approvals-view.tsx`, `agent-sessions-list.tsx`, `views-menu.tsx` with its save and delete dialogs, and `actor-badge.tsx`. `audit-page.tsx` selects the view by `?view=`. Touched: `server-page.tsx` (Audit tab), `profile-page.tsx` and its route (tabs, Suspense), `settings/users-page.tsx` (menu item), `audit/session-page.tsx` and both players (`?at=`), `assistant-page.tsx` and `conversation.tsx` (`?at=`), `alerts/alert-rows.tsx`, `alerts-card.tsx`, `server-alerts-tab.tsx`, `assistant/send-to-assistant.tsx`, `composer.tsx`, `lib/assistant/chat.ts`, `api.ts` (alert evidence), `lib/assistant/risk.ts` (`platform_read`).

## Data and interfaces

**Migration `0033_audit_page`**

- `CREATE EXTENSION IF NOT EXISTS pg_trgm`.
- Function `audit_search_text(action, actor_name, on_behalf_of_name, target_name, reason, result_detail, change) RETURNS text`, immutable: the texts joined, with the string values of the two JSON columns (not their keys).
- Indexes on `audit_log`, each declared in the model: GIN trigram on `audit_search_text(...)`; GIN `jsonb_path_ops` on `context` (one index serves every context ID, PRD §17.1); btree `(actor_id, time DESC)`, `(on_behalf_of_id, time DESC)`, `(target_type, target_id, time DESC)`, `(action, time DESC)`.
- Table `audit_saved_views`: `id` uuid, `owner_id` → users (cascade), `name` (1–80), `shared` bool, `view` (`timeline`, `approvals`, `human`, `ai`), `filters` jsonb, `created_at`, `updated_at`; unique `(owner_id, lower(name))`. Granted SELECT, INSERT, UPDATE, DELETE to `megooitadmin_api` and declared in `API_GRANTS`.

**Routes, prefix `/api/audit`**

| Route | Who | Answer | Records |
|---|---|---|---|
| `GET /events` | signed in, by scope | `{items: EventOut[], next_before}` | `audit.searched` |
| `GET /events/{seq}` | by scope, else 404 | `EventOut` | — |
| `GET /events/{seq}/output` | by scope, else 404 | `{output, truncated, exit_status}` of the event's execution | — |
| `GET /chain?event=<seq>` | by scope, else 404 | `{root: Node or null, count, first_time, last_time, truncated}` | `audit.searched` |
| `GET /approvals` | by scope | `{items: StorySummary[], next_before}` | `audit.searched` |
| `GET /approvals/{tool_call_id}` | by scope, else 404 | `Story` | — |
| `GET /agent-sessions` | Owner, Auditor | `{items, next_before}`: person, profile, model, title, started, ended, tokens, cost | `audit.searched` |
| `GET /options` | signed in | people, agent profiles, models, system components, categories, actions, servers, groups, tags, cut to the scope | — |
| `GET, POST /views`, `PUT, DELETE /views/{id}` | signed in | saved views | `audit_view.created`, `.updated`, `.deleted` |

`GET /api/remote-sessions` also records `audit.searched`.

- **Filters of `/events` and `/approvals`**: `range` (`1h`, `today`, `7d`, `custom`) with `since` and `until` for `today` and `custom`; `q`; `actor_type`; `actor` (`user:<id>`, `profile:<name>`, `model:<name>`, `system:<name>`); `for` (on behalf of); `person`; `category`; `action`; `server` (target server, or `context.server_id`); `group` (context or target); `tag` (servers that carry it now); `result`; `risk`; `session` (agent or remote session, context or target); `ip` (an address or a network); `/approvals` also `outcome`. `limit` up to 100 and `before`, an opaque cursor of `(time, seq)`.
- **`EventOut`**: `seq`, `time`, `actor {type, id, name, details}`, `on_behalf_of`, `action`, `category`, `target`, `context`, `source {ip, user_agent, auth_method, mfa}`, `reason`, `change`, `result`, `result_detail`, `risk_class`, `hash`, `prev_hash` (hex). The panel's raw event is this object.
- **`Node`**: `{kind, id, title, status, risk_class, items}`, where an item is an event or a child node, in time order.
- **`StorySummary`**: proposal ID, requested time, agent profile and model, person, servers, first step's command or path, step count, risk class, `outcome` (`ran`, `failed`, `rejected`, `expired`, `waiting`), who decided, seconds to the decision. **`Story`** adds the reason, expected effect, undo, the proposal's events and `next`: the agent's first event in the session after the proposal ended.
- **`audit.searched`**: actor the reader; `result_detail {kind (events, approvals, chain, agent_sessions, remote_sessions), filters, q, rows, fingerprint}`. `q` passes through the secret scan's mask first. The fingerprint is a hash of kind, filters and masked text, without the cursor, and with a relative range kept as its name. A Valkey key per person and fingerprint lives 10 minutes and is renewed by each identical read; the event is written when the key is absent. The answer goes out only after its event is recorded.
- **Saved view**: `{id, name, shared, owner_name, is_mine, can_edit, view, filters, updated_at}`. A shared view is listed to everyone; its owner or the Owner edits it; 100 per person. `?saved=<id>` ties the address to a view and a "Changed" badge shows when they differ. A relative range is saved as its name, a custom one as its two instants.
- **Alert evidence**: `{kind: "alert", alert_id}`, no text from the browser. The server builds the piece from the alert's row (rule, metric, instance, comparison and threshold, value, severity, state, fired and resolved times), labels it `Alert: <rule>`, ties it to the alert's server and sends it through the same redaction and mask. At most one alert per message. The person's `agent_session.started` or `.message_sent` event then carries `context {alert_id, server_group_id}` and the evidence entry carries `alert_id`.
- **Links** (computed in the browser from the event and the reader): transcript `/assistant?session=<id>&at=<event time>` for a platform role or the session's person, where the conversation scrolls to the first item at or after that time; recording `/audit/sessions/<id>?at=<event time>` for a platform role, where the page turns the time into milliseconds from `started_at`, clamps it and the player seeks there; approval `/approvals?proposal=<id>`; server `/servers/<id>`; the output inline through the output route; the change as a before and after block; "Show the chain", "Only this session", "Only this person".
- **Addresses**: `/audit?view=&range=&…&event=<seq>&chain=<seq>&saved=<id>`; `/servers/<id>?tab=audit&…`; `/profile?tab=audit&…`.

## Error handling and edge cases

- An event outside the reader's scope answers 404 `not_found`, like a missing one, on every route; the panel says it does not exist or may not be seen.
- Search: a word under 3 letters is 422 `search_too_short`; more than 8 words or 200 characters 422 `search_too_long`; `%` and `_` are escaped. A bad address is 422 `bad_address`; a range that ends before it starts 422 `bad_range`.
- The chain lock busy while recording a search: 503 `audit_busy`, and no rows are returned. Valkey unreachable: the search is recorded every time, never skipped.
- A demoted Admin loses the group's events on the next request. A server that moved keeps its old group on old events. A deleted server or person stays filterable by a link's ID; the pickers offer current ones only.
- A proposal on several servers has no server target: the server filter finds its executions, and the chain shows the whole proposal.
- A session that was sent two alerts hangs under the first; the second message shows as a line.
- A reader who sees part of a chain gets a tree of the visible events; a node whose titled event is hidden falls back to its kind and short ID. An event with none of the IDs has no chain and the button is off.
- A chain over 2,000 events returns the earliest 2,000 and `truncated`.
- A saved view removed while in the address drops `saved`. A shared view never widens anyone's scope.
- Recording link: a time outside the recording is clamped; a deleted recording says so as today; a desktop recording's zero is approximate. Transcript link: with no item after the time, it scrolls to the end.
- Alert evidence: an alert that is gone, or on a server whose group the person does not see, is 404 `not_found`; two alerts in one message 422 `too_many_alerts`. The button shows on firing alerts; an alert that resolves before the message is sent still goes.
- Outcome of a proposal: `expired` when `approval.expired` exists, else by its `tool_call.*` event, else `waiting`.

## Testing

- **Backend, database tests**: `scope` for an Owner, an Auditor, an Admin of one group, an Operator, a person with both roles and one with none; every filter alone and combined; the search (part of a word, a path, several words, escaped wildcards, JSON values and not keys); the keyset page under equal times; `audit.searched` (first read, repeat, another filter, cursor without first page, masked text, Valkey down, lock busy); the options per role; the output route; saved views after the log views' tests; the agent sessions list.
- **`tree.py`, pure tests**: the staged incident's events into the mockup's tree; partial visibility; `approval.expired`; two alerts; the cap.
- **The done-when**: one test stages the chain through the real services (an alert row and its `alert.fired`, a session started through the API with the alert as evidence, a proposal, a view, an edit, an approval, an execution on the fake server), then reads `GET /api/audit/chain` as an Auditor from the `execution.finished` event and finds alert → session → proposal → execution, and the same story in the Approvals view.
- **Security suites**: a new `tests/security/test_audit_access.py` in `make test-security` (every read route, every role, never an event outside the scope, a hidden event answers as a missing one); the permission-coverage pins and the audit-coverage of the saved view routes; `audit_saved_views` in the privilege suite; the canary suite gains alert evidence and a secret-like search text; the migration goes down and up and `alembic check` stays quiet. `AGENTS.md` names the new suite.
- **Frontend, vitest**: filters to address and back; the views per role; rows, badges and the risk border; the panel's sections and each link per reader; the chain tree; a story; the saved views menu and dialogs; infinite scroll with the observer fake; the server page's tab order (its pinned tests change) and a Windows server's Audit tab; the profile tabs; the Users menu item; `?at=` on the session page and the assistant; the alert rows' button and the composer's alert chip.

## Risks

- **Expression and GIN indexes on a hypertable with Alembic**: autogenerate may report them as changed. `alembic check` in `tests/test_migrations.py` would show it.
- **The search function must be immutable and the planner must use its index**: otherwise search is a scan. A slow search on a seeded log would show it; the fallback is the JSON's whole text, keys included.
- **Six more indexes on a table every writer locks**: slower event writes would show as `AuditChainBusy` under load.
- **A scope leak through a folded answer** (a node title, a story's `next`, the options): the access suite exists for this.
- **Stories read other modules' detail fields** (`approval.requested` steps, `tool_call.run` executions): a rename there would empty a story without an error. The done-when test runs the real services to catch it.
- **Size**: this is the largest design so far. The plan should order it so the page works after each step: migration and events route, Timeline and panel, chain, then the other views, saved views, tabs and links.

## Deferred

- The Sessions view for Admins and Operators: reopens if the owner wants an Admin to list their groups' sessions (MITA-33 kept the list and recordings with the Owner and Auditors).
- "Ask the assistant" on a resolved alert: reopens when someone asks to investigate a past alert.
- Automatic refresh of the Timeline: reopens if the Refresh button proves too little.
- Readable sentences for actions in place of the dotted names: reopens with feedback from auditors.
- Search inside transcripts: no event holds a message's text; reopens with the Phase 6 search.
- Retention and compression of `audit_log` (PRD: 2 years): no task tracks it yet.

## Open threads

- MITA-44 left "showing `vault_openings` on the Audit page" to reopen with this page. It was not raised here and is not built.
- The "own session" flag of an approval shows in the panel and the chain as recorded; the highlight rule for it belongs to MITA-71.

## Out of scope

- Export with a signed manifest (MITA-52) and scheduled exports (Phase 8).
- The Summary view and highlights (MITA-71), the Verify button and the nightly check (MITA-74).
- The Meilisearch `audit` index (MITA-61).
- The playbook and job filters and the playbook pages' Audit tab (Phase 7).
- A page for another user; any change to who may play a recording or read a transcript.
- Starting an agent from an alert automatically, and running a playbook from an alert (Phase 7).
