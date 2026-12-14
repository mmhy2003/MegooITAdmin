# MITA-50 plan: Approvals inbox, sidebar number and proposal notices

## Goal

People decide proposals in a shared inbox at `/approvals`. The sidebar shows a live number of the proposals they can approve now. Approvers get a summary-only notice by email or on a channel, and the first time a waiting card is on someone's screen it is audited as `approval.viewed`.

## Architecture

The gateway, the API and the sweeper publish a data-free hint on the Valkey channel `megooitadmin:approvals:live` after each commit that changes a proposal. A new socket, `WS /api/ws/approvals`, reads `inbox_state()` from the database on each hint, on a 15-second tick, at the next expiry and at the 30-second recheck. It sends `{type:"inbox",count,stamp}` only when the value differs. A provider in the shell feeds the sidebar number and the inbox page from it.

The notification sender gains a second dispatch, for waiting proposals that have no `proposal_dispatches` row yet. Its deliveries point at the proposal (`notification_deliveries.proposal_id`) and are sent with the texts of `notify/proposal_messages.py`.

The approval card posts `POST /api/proposals/{id}/viewed` once per page load when a waiting card is at least half visible in a visible tab. The route writes `proposal_views` and, for a new row only, `approval.viewed`.

## Conventions every step follows

- Backend commands run from `backend/`. A focused run is `megoocolab-runner services run test -- uv run pytest -q <files>`, without `-n`. Frontend commands run from `frontend/`: `npx vitest run <files>`, `npx tsc --noEmit` and `npx eslint <changed files>`.
- Write the test first and run it to see it fail, then implement and run it again to see it pass.
- Commit subjects follow `type(area): plain sentence`, and the body says why. End every commit message with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Docstrings and comments follow the surrounding style: plain sentences, no jargon. `record()` comes last before the commit, with the comment `# record() last: it holds the audit chain lock until the commit.`

## File map

| File | Change | Responsibility |
|---|---|---|
| `backend/migrations/versions/0032_approvals_inbox.py` | new | The columns and tables of the design's table, with their grants. |
| `backend/app/notify/models.py` | edit | `proposal_notices` on channel and email; the delivery's `proposal_id` and new constraints; `ProposalDispatch`; `NotificationSettings`. |
| `backend/app/approvals/models.py` | edit | `ProposalView`. |
| `backend/app/approvals/schemas.py` | edit | Moves `reader` and `expires_at` into `ProposalSummary` and adds `session_person`. |
| `backend/app/approvals/views.py` | edit | The summary's new fields, the `waiting` filter, `inbox_state()`. |
| `backend/app/approvals/inbox_live.py` | new | The hint channel: `CHANNEL`, `decode()`, `changed()`. |
| `backend/app/approvals/inbox_socket.py` | new | `WS /api/ws/approvals`. |
| `backend/app/approvals/router.py` | edit | Publishes after approve, edit and reject; adds `POST /proposals/{id}/viewed` and the `waiting` query parameter. |
| `backend/app/approvals/service.py` | edit | `viewed()`. |
| `backend/app/approvals/actions.py` | edit | `APPROVAL_VIEWED = "approval.viewed"`. |
| `backend/app/approvals/sweeper.py` | edit | Publishes after a sweep that expired rows. |
| `backend/app/gateway/proposals.py`, `backend/app/gateway/startup.py` | edit | Publish after the proposal's commit and after the commits that end it. |
| `docker-compose.yml` | edit | `VALKEY_URL` on `gateway`. |
| `backend/app/notify/proposal_messages.py` | new | `ProposalView` and the notice texts. |
| `backend/app/notify/sender.py` | edit | `dispatch_proposals()`, the proposal branch of `_send_one`/`_deliver`, `proposal_recipients()`, pruning of the dispatch marks. |
| `backend/app/notify/schemas.py`, `backend/app/notify/service.py`, `backend/app/notify/router.py`, `backend/app/notify/actions.py` | edit | `proposal_notices`, and the App address routes and event. |
| `backend/app/main.py` | edit | Includes the inbox socket router and the app-address router. |
| `backend/tests/security/test_db_privileges.py`, `test_socket_coverage.py`, `test_audit_coverage.py`, `test_permission_coverage.py` | edit | Pins for the new tables and routes. |
| `backend/tests/conftest.py` | edit | `clean_alerts` resets `proposal_notices` and `app_url`. |
| `backend/tests/test_migrations.py`, `backend/tests/test_stack.py` | edit | 0032 goes down and up; the gateway's `VALKEY_URL`. |
| `frontend/src/lib/inbox/socket.ts` | new | `InboxSocket`. |
| `frontend/src/components/approvals/approvals-provider.tsx` | new | `ApprovalsProvider`, `usePendingApprovals()`, `useInboxStamp()`. |
| `frontend/src/components/shell/app-shell.tsx`, `app-sidebar.tsx` | edit | Mount the provider; the amber number and the collapsed dot. |
| `frontend/src/lib/assistant/api.ts` | edit | The summary's new fields, `listProposals()`, `reportViewed()`. |
| `frontend/src/lib/inbox/rows.ts` | new | Row texts, row order, hiding lapsed rows. |
| `frontend/src/hooks/use-view-report.ts` | new | The view report the card uses. |
| `frontend/src/components/assistant/approval-card.tsx` | edit | Uses `useViewReport`. |
| `frontend/src/components/approvals/proposal-list.tsx`, `proposal-pane.tsx`, `approvals-page.tsx` | new | The inbox. |
| `frontend/src/app/(app)/approvals/page.tsx` | edit | Renders `ApprovalsPage` inside `Suspense`. |
| `frontend/src/lib/alerts.ts`, `frontend/src/components/settings/notifications-page.tsx`, `channel-dialog.tsx`, `email-dialog.tsx` | edit | The Proposals setting and the App address. |

## Contracts

**C1. Proposal summary** (`app/approvals/schemas.py`). `ProposalSummary` gains three fields:

- `reader: ReaderOut`
- `expires_at: datetime | None` (the earliest of the live rows')
- `session_person: str | None` (the name of the user whose agent session made it)

`ProposalOut` no longer declares `expires_at` and `reader`: it inherits them. In `views.py`:

- `_Loaded.of(db, access, found)` takes `found: Sequence[tuple[ToolCall, UUID]]`, the call and its session's user id. It keeps `self.access`, `self.session_users[call.id]`, and loads those users' names into `self.names`.
- `_Loaded.summary(call)` fills `reader=_reader(self.access, call, session_user, live, group)`, `expires_at=min(live expires_at, default None)` and `session_person`.
- `read_proposal` stops passing `expires_at` and `reader`, which would be duplicate keyword arguments.
- `list_proposals(..., before, *, waiting: bool | None = None)`: `waiting=True` adds `STATE == "waiting"`, `waiting=False` adds `STATE != "waiting"`. A keyword with a default, so `agents/socket.py` keeps working.
- The router's `GET /proposals` takes `waiting: bool | None = None` and passes it on.

**C2. `inbox_state`** (`app/approvals/views.py`):

```python
@dataclass(frozen=True)
class InboxState:
    count: int               # waiting, not lapsed, reader.may_approve
    stamp: str               # differs whenever the person's waiting, not lapsed proposals differ
    next_expiry: datetime | None  # the earliest expires_at among them

async def inbox_state(db: AsyncSession, access: Access) -> InboxState
```

- It reads `_proposals(access).where(ToolCall.state == "pending", STATE == "waiting")` and the database's `now()`.
- It drops a proposal that is lapsed (any live row with `expires_at <= now`).
- `stamp` is `sha256(json.dumps(sorted([[str(id), sorted([str(row.id), row.state, str(row.approver_id)] per live row), may_approve] ...]))).hexdigest()[:32]`. A first approval, an edit or a change of who may approve therefore changes it.

**C3. `app/approvals/inbox_live.py`**:

- `CHANNEL = "megooitadmin:approvals:live"`.
- `class InboxHint(BaseModel)`: `extra="forbid"`, with `v: Literal[1]` and `type: Literal["changed"]`.
- `decode(data) -> InboxHint | None`: logs a warning naming no content.
- `async def changed(settings: Settings | None = None) -> None`: never raises. It works like `app/agents/live.changed`: `valkey_client(settings)`, then a `RuntimeError` (Valkey not set) or a `ValkeyError`/`OSError` is logged by its class name only, and the client is closed in `finally`. It publishes `{"v":1,"type":"changed"}`, compact JSON.

**C4. Inbox socket** `WS /api/ws/approvals` (`app/approvals/inbox_socket.py`), behind `@signed_in_socket`:

- From the backend to the browser there is only `{"type":"inbox","count":int,"stamp":str}`, sent on connect and afterwards only when `(count, stamp)` differs from the last one sent.
- Tasks run in one `TaskGroup`, as in `app/agents/socket.py`:
  - a reader that discards anything the browser sends and ends the socket on disconnect;
  - a pump on Valkey, subscribed once to `CHANNEL`, which sets `wake` on a decoded hint;
  - a ticker that waits for `wake` with a timeout of `min(TICK=15.0, seconds until next_expiry + 0.5)`, then reads;
  - a sender;
  - a recheck every `RECHECK_EVERY=30.0` seconds, which closes with `NOT_SIGNED_IN_CLOSE` (4401) or replaces `signed` and reads.
- Database errors close with 1011. A queue of 100 that is full closes with 1013.
- Without Valkey, or when it fails, the ticks alone serve the socket.
- Logs name outcomes and error classes only. The module docstring describes the protocol, like the agent socket's.

**C5. Viewed.** `POST /api/proposals/{proposal_id}/viewed`, `status_code=204`, without `audited()`, calls `service.viewed(db, request, user, access, proposal_id)`:

1. Read `select(ToolCall, AgentSession.user_id)` through `views._proposals(access)`. When nothing comes back, raise `HTTPException(404, "not_found")`.
2. Load the live rows with `_Loaded.of`. When `proposal_state != "waiting"`, or any live row has `expires_at <= now()`, return without doing anything.
3. Run `insert(ProposalView).values(tool_call_id=..., user_id=user.id).on_conflict_do_nothing().returning(ProposalView.tool_call_id)`. When nothing is returned, return.
4. Otherwise record `Event(action=APPROVAL_VIEWED, ...)` with:
   - `actor=actor_of(user)`;
   - `target=Target(type="proposal", id=str(id))`;
   - `context={"tool_call_id", "agent_session_id", "server_group_id" (when there is a group)}`;
   - `source=source_of(request, auth_method="password", mfa=True)`;
   - `result_detail={"may_approve": reader.may_approve, "own_session": own}`;
   - `risk_class=` the strictest of the live rows (`service._strictest`).

**C6. Migration 0032** (`0032_approvals_inbox.py`, `revision="0032"`, `down_revision="0031"`). Upgrade:

- `notification_channels` and `notification_email`: add `proposal_notices text NOT NULL DEFAULT 'off'` with CHECK `<table>_proposal_notices_check`: `proposal_notices IN ('off','all','change','destructive')`.
- `notification_deliveries`:
  - `event_id` becomes nullable;
  - add `proposal_id uuid` with FK `notification_deliveries_proposal_id_fkey` to `tool_calls.id`, `ON DELETE CASCADE`;
  - CHECK `notification_deliveries_one_subject_check`: `(event_id IS NULL) <> (proposal_id IS NULL)`;
  - drop `notification_deliveries_event_channel_key` and create the UNIQUE `notification_deliveries_subject_channel_key (event_id, proposal_id, channel_id) NULLS NOT DISTINCT`;
  - add the index `notification_deliveries_proposal_id_idx`.
- `proposal_dispatches`: `tool_call_id uuid` PK `proposal_dispatches_pkey`, FK to `tool_calls` with cascade, `dispatched_at timestamptz NOT NULL`. `GRANT SELECT, INSERT, DELETE` to the API role.
- `proposal_views`: `tool_call_id uuid` with FK to `tool_calls` (cascade), `user_id uuid` with FK to `users` (cascade), `viewed_at timestamptz NOT NULL DEFAULT now()`, and PK `proposal_views_pkey (tool_call_id, user_id)`. `GRANT SELECT, INSERT` to the API role.
- `notification_settings`: `id smallint` PK with CHECK `id = 1`, `app_url text NULL`, `updated_at timestamptz NOT NULL DEFAULT now()`. Insert row 1. `GRANT SELECT, UPDATE` to the API role.

Downgrade deletes the proposal deliveries, restores the old unique key and NOT NULL, and drops the rest. The models mirror all of it exactly; `test_the_models_match_the_migrations` checks this.

**C7. Notice texts** (`app/notify/proposal_messages.py`).

```python
RISK_WORD = {"server_read": "Server read", "change": "Change", "destructive": "Destructive"}
MAX_SERVERS = 5

@dataclass(frozen=True)
class ProposalView:
    id: UUID
    risk_class: str      # the strictest live row's
    step_count: int
    servers: list[str]   # run order, unique
    group_name: str
    person: str          # the agent session's person
    expires_at: datetime
    url: str | None      # f"{app_url}/approvals?proposal={id}", None without an App address
```

- `servers_text(view)`: up to five names joined with `", "`. Past five: the first five, then `" and N more"`.
- `steps_text(n)`: `"1 step"` or `"N steps"`.
- `chat_text(view)`: `f"Proposal waiting: {RISK_WORD}, {steps_text} on {servers_text} ({group_name}), for {person}. Expires {HH:MM} UTC."`, followed by `f" {url}"` when there is one.
- `email_subject(view)`: `f"[{RISK_WORD}] Proposal waiting: {servers_text} ({group_name})"`.
- `email_body(view)`: these lines, joined by `\n`:
  - `"A proposal is waiting for a decision."`
  - `""`
  - `"Risk class: …"`
  - `"Servers: … (group)"`
  - `"Steps: N"`
  - `"For: person"`
  - `"Expires: YYYY-MM-DD HH:MM UTC"`
  - then `"Open: url"`, or, without an address, `"Open: the Approvals page of MegooITAdmin"`.
- `generic_json(view)`: `{"version":1,"event":"proposal_waiting","text":chat_text,"proposal":{"id","risk_class","step_count","servers" (the full list),"group","for","expires_at" (ISO),"url"}}`, with `"url"` left out when it is None.
- Times use `astimezone(UTC)`.
- Nothing in this module may take a command, a path, a reason, an effect or an undo: the dataclass has no such field.

**C8. Sender rules** (`app/notify/sender.py`):

- `matches_proposal(setting, risk_class)`: `all` matches any class; `change` matches change or destructive; `destructive` matches destructive only; `off` matches nothing.
- `async def proposal_view(db, tool_call_id, now) -> tuple[ProposalView, UUID, UUID, bool] | None` returns the view, the group's id, the session's user id and the group's `own_session_approvals`. It returns None when the proposal is no longer waiting, has lapsed (any live row's `expires_at <= now`), or has no group or a removed server. It reads `notification_settings.app_url` for the url.
- `async def proposal_recipients(db, group_id, session_user_id, own_session_approvals) -> list[str]`: the Owners and the group's Admins whose accounts are not disabled, lower-cased, sorted and unique, with no extra addresses. The session's person is left out when `own_session_approvals` is false.
- `dispatch_proposals()`, BATCH per transaction:
  - It selects `ToolCall.id` of pending, waiting tool calls without a `proposal_dispatches` row, oldest first.
  - Each one is claimed with `insert(ProposalDispatch).on_conflict_do_nothing().returning(...)`; one that was not claimed is skipped.
  - For a claimed one, `proposal_view` is read. When it is None, only the mark stays.
  - Otherwise the sender inserts one pending delivery (`proposal_id`, `next_attempt_at=now`) per enabled channel whose `proposal_notices` matches, and one for email when email is enabled and its setting matches.
- `_send_one`, for a delivery with `proposal_id`, calls `proposal_view` first. When it is None and `attempts > 0`, the delivery becomes `failed` and keeps its `last_error`; when it is None and `attempts == 0`, the delivery is deleted.
- An email with no recipient left deletes the delivery.
- Otherwise the delivery is sent like an alert's, with the C7 texts, and failures retry on `RETRY_DELAYS`.
- `run()` calls `dispatch()`, then `dispatch_proposals()`, then `send_due()`. `prune()` also deletes `proposal_dispatches` older than `KEEP`.

**C9. Frontend contracts:**

- `lib/inbox/socket.ts`:
  - `export type InboxMessage = { type: "inbox"; count: number; stamp: string }`
  - `export function inboxSocketUrl(location): string`, which gives `ws(s)://host/api/ws/approvals`
  - `export class InboxSocket { constructor({ onMessage, onStatus? }); close() }`. It copies `LiveSocket`: `BACKOFF_MS`, a pause while the tab is hidden, and a reconnect when it shows. On 4401 it closes and calls `goTo("/login?next=…")`.
- `components/approvals/approvals-provider.tsx`:
  - `"use client"`; `ApprovalsProvider({children})` holds `{count, stamp}` from the socket.
  - `usePendingApprovals(): number` gives 0 until a message arrives, or outside the provider.
  - `useInboxStamp(): string | null`.
- `lib/assistant/api.ts`:
  - `ProposalSummary` gains `reader: Reader; expires_at: string | null; session_person: string | null`, and `Proposal` drops its own declarations of those fields.
  - `listProposals(params: { waiting?: boolean; state?: ProposalState; server_group_id?: string; before?: string; limit?: number }): Promise<ProposalPage>`, where `ProposalPage = { items: ProposalSummary[]; next_before: string | null }`.
  - `reportViewed(id: string): Promise<void>` does a POST to `/proposals/${id}/viewed`.

**C10. Row texts** (`lib/inbox/rows.ts`):

- `rowStatus(item, now): string`:
  - a waiting row that has lapsed: `"Expired"`;
  - a waiting row with `reader.may_approve`: `"Needs you"`;
  - a waiting row with `blocked_by`:
    - `second_approver_needed`: `"You approved: a second approver is needed"`;
    - `own_session_not_allowed`: `"Your own session: another approver decides"`;
    - `not_an_approver`: `"Waiting for an approver"`;
    - `server_removed`: `"A server was removed"`;
  - any other state: `STATE_LABELS[state]`.
- `isLapsed(item, now)` is true for a waiting row whose `expires_at <= now`.
- `waitingRows(items, now)` drops the lapsed rows, then puts the rows with `may_approve` first; each half stays newest first.
- `rowTitle(item)`: `` `${item.tool} on ${item.servers.join(", ")}` ``.
- `rowMeta(item)`: `` `${group ?? "No group"} · for ${session_person ?? "a removed account"}` ``.

## Steps

### 1. Migration 0032 and its models

**Files:** `backend/migrations/versions/0032_approvals_inbox.py` (new), `backend/app/notify/models.py`, `backend/app/approvals/models.py`, `backend/tests/test_migrations.py`, `backend/tests/security/test_db_privileges.py`, `backend/tests/conftest.py`.

**Tests first:**

- `test_0032_goes_down_and_up_with_alert_and_proposal_deliveries` in `test_migrations.py`. It inserts, as the owner, an alert event delivery and a proposal delivery (a tool call made with SQL like the other migration tests), then downgrades to 0031 and checks:
  - the proposal delivery is gone and the alert delivery stays;
  - `proposal_views`, `proposal_dispatches` and `notification_settings` do not exist;
  - after `upgrade_to_head()`, `proposal_notices` is `'off'` on the existing rows.

  It also checks that a row with both or neither of `event_id` and `proposal_id` is refused by `notification_deliveries_one_subject_check`.
- In `test_db_privileges.py`, add to `API_GRANTS`:
  - `"proposal_dispatches": {"SELECT","INSERT","DELETE"}`
  - `"proposal_views": {"SELECT","INSERT"}`
  - `"notification_settings": {"SELECT","UPDATE"}`

  Each gets a one-line comment.

**Run:** `megoocolab-runner services run test -- uv run pytest -q tests/test_migrations.py tests/security/test_db_privileges.py`. It fails: no 0032.

**Implement:**

- Write the migration as in C6, and check it with `megoocolab-runner services run migrate -- sh -c 'uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head'`.
- Models:
  - `NotificationChannel.proposal_notices` and `NotificationEmail.proposal_notices`, each with its CheckConstraint;
  - `NotificationDelivery.event_id: Mapped[uuid.UUID | None]` and `proposal_id`, with the new FK, CHECK, UNIQUE (`postgresql_nulls_not_distinct=True`) and index;
  - `ProposalDispatch` (`proposal_dispatches`) and `NotificationSettings` (`notification_settings`) in `notify/models.py`;
  - `ProposalView` (`proposal_views`) in `approvals/models.py`.

  Every constraint carries the same name as in the migration.
- `conftest.clean_alerts`:
  - add `proposal_notices = 'off'` to the email `UPDATE`;
  - add `UPDATE notification_channels`, which is not needed because the table's rows are deleted;
  - add `UPDATE notification_settings SET app_url = NULL`;
  - delete `proposal_dispatches` before the other notification tables.

**Run again:** the same files, plus `tests/notify/test_notify_sender.py`. It passes.

**Commit:** `feat(approvals): the tables of the inbox, the views and the proposal notices`

### 2. Proposal summaries name the reader, the expiry and the session's person; the list filters by waiting

**Files:** `backend/app/approvals/schemas.py`, `views.py`, `router.py`, `backend/tests/approvals/test_proposals_read.py`.

**Tests first** (in `test_proposals_read.py`; reuse `make_proposal`, `end_call`, `listed`, `signed_in`, `add_grant`):

- `test_list_items_carry_reader_expires_at_and_session_person`:
  - for the Owner, an Admin of the group, the session's Operator and an Auditor, each list item's `reader.may_approve` equals what `GET /api/proposals/{id}` says;
  - `expires_at` is the earliest live row's;
  - `session_person` is the session user's name.
- `test_the_waiting_filter`: there is a waiting proposal, a rejected one and a withdrawn one (`end_call(..., "failed", "caller_gone")`). `waiting=true` lists only the waiting one, and `waiting=false` lists the other two.
- The existing tests keep passing; `ProposalOut` has the same keys as before.

**Run:** `megoocolab-runner services run test -- uv run pytest -q tests/approvals/test_proposals_read.py tests/agents/test_session_socket.py`. It fails on the missing fields.

**Implement:** C1 exactly. `read_proposal` computes nothing twice.

**Run again:** the same files, plus `tests/approvals/test_approve.py` and `tests/approvals/test_edit_and_reject.py`. They pass.

**Commit:** `feat(approvals): a list row says whether its reader may approve and whose session asked`

### 3. `inbox_state`: the number, the stamp and the next expiry of a person's waiting proposals

**Files:** `backend/app/approvals/views.py`, `backend/tests/approvals/test_inbox_state.py` (new).

**Tests first.** They call `views.inbox_state(db, access)` inside `SessionLocal()`, with the `Access` built the way `app/access` loads it for a user; reuse the loader `signed_in` uses, or `app.access.permissions` and `load_access` if present.

- `test_the_owner_and_an_admin_count_what_they_can_approve_now`: a change proposal in group A gives 1 for the Owner and for an Admin of A, and 0 for an Admin of B.
- `test_auditors_and_operators_count_nothing`: the count is 0, and the stamp is still that of the proposals they can read.
- `test_an_own_session_proposal_is_not_counted_where_the_group_forbids_it`: `own_session_approvals = false`.
- `test_a_first_of_two_approvals_drops_the_number_and_changes_the_stamp`: a destructive proposal under `two_approvers`, approved once with `approve()` from `approvals_helpers`.
- `test_a_lapsed_proposal_is_left_out`: `expires_in="-1 minute"`.
- `test_a_removed_server_is_not_counted`: the server is deleted.
- `test_next_expiry_is_the_earliest`.
- `test_the_stamp_changes_when_a_proposal_leaves_waiting_and_stays_otherwise`.

**Run:** `megoocolab-runner services run test -- uv run pytest -q tests/approvals/test_inbox_state.py`. It fails on the import.

**Implement:** C2.

**Run again:** passes.

**Commit:** `feat(approvals): the number and stamp of the proposals a person may approve now`

### 4. The hint channel; the API and the sweeper publish after their commits

**Files:** `backend/app/approvals/inbox_live.py` (new), `router.py`, `sweeper.py`, `backend/tests/approvals/test_inbox_hints.py` (new).

**Tests first:**

- `test_changed_publishes_the_hint`: subscribe with `valkey_client()` to `inbox_live.CHANNEL` and call `changed()`. The message decodes to `InboxHint(v=1, type="changed")`.
- `test_changed_without_valkey_logs_and_returns`: the settings' `valkey_url=None`; no exception.
- `test_decode_drops_a_message_that_does_not_fit`.
- `test_approve_edit_and_reject_publish_after_the_commit`:
  - monkeypatch `app.approvals.router.inbox_live.changed` with a recorder that, when called, reads the approval rows from a fresh `owner_session()` and stores their states;
  - after approve, edit and reject through the API, the recorder ran once each and saw the committed states.
- `test_a_refused_approval_publishes_nothing`: 409 `already_decided`.
- `test_the_sweeper_publishes_only_when_it_expired_rows`: monkeypatch `app.approvals.sweeper.inbox_live.changed`, and call `sweep()` twice.
- `test_a_failed_publish_fails_nothing`: the patched `changed` raises nothing but logs; the route still answers 200. Also patch `valkey_client` to raise `OSError` and call the real `changed()`.

**Run:** `megoocolab-runner services run test -- uv run pytest -q tests/approvals/test_inbox_hints.py`. It fails.

**Implement:**

- C3.
- In `router.py`, on the success path of `approve_proposal`, `edit_command` (when there is no refusal) and `reject_proposal`: `await db.commit()`, then `await inbox_live.changed()`, then `views.read_proposal`. Committing inside the handler is fine: `audited()` reads `session.info`, which survives the commit, as `remote/router.py` already relies on.
- In `sweeper.sweep()`, after `await db.commit()`, `await inbox_live.changed()`.

**Run again:** the new file, plus `tests/approvals/test_sweeper.py`, `test_approve.py` and `test_edit_and_reject.py`. They pass.

**Commit:** `feat(approvals): decisions and expiries announce themselves on Valkey`

### 5. The gateway publishes when it makes or ends a proposal, and reaches Valkey

**Files:** `backend/app/gateway/proposals.py`, `backend/app/gateway/startup.py`, `docker-compose.yml`, `backend/tests/gateway/test_gateway_inbox_hints.py` (new), `backend/tests/test_stack.py`.

**Tests first** (reuse the fixtures and doubles of `tests/gateway/test_run_command.py` and `test_gateway_startup.py`; monkeypatch `app.gateway.proposals.inbox_live.changed` and `app.gateway.startup.inbox_live.changed` with a recorder that reads `tool_calls.state` from a fresh `owner_session()`):

- `test_a_proposal_with_approvals_publishes_after_its_record`: the recorder saw the committed pending tool call.
- `test_a_fully_allowlisted_call_publishes_nothing_on_record`.
- `test_rejected_expired_gone_and_run_publish_after_finish`: the recorder saw the final state.
- `test_end_interrupted_publishes_once_when_it_ended_some`, and not when it ended none.
- `test_a_gateway_without_valkey_works`: `valkey_url=None`; the proposal still runs.
- In `test_stack.py::test_the_gateway_runs_the_backends_image_as_its_own_role`, add `assert variables.get("VALKEY_URL") == "valkey://valkey:6379/0"` inside the loop.

**Run:** `megoocolab-runner services run test -- uv run pytest -q tests/gateway/test_gateway_inbox_hints.py`. It fails.

**Implement:**

- In `propose()`:
  - after `record(...)` returns, and only when `len(covered) < len(plan.steps) * len(plan.servers)`, call `await inbox_live.changed()`;
  - after `_finish(...)` in the undecided branch, and after `_run`'s `_finish`, call it again under the same condition. Pass `asked: bool` into `_run`, or publish after `await asyncio.shield(run)`, so that it is still published when the caller goes away; publishing inside `_run` after `_finish` is the simplest choice.
- In `end_interrupted`, call `await inbox_live.changed()` once at the end when `ended > 0`.
- In `docker-compose.yml`, add `VALKEY_URL: valkey://valkey:6379/0` under `gateway.environment`, with a comment that it carries only the approvals inbox's hint. Leave `depends_on` unchanged: the backend already waits for Valkey.

**Run again:** the new file, plus `tests/gateway/test_run_command.py`, `test_gateway_startup.py` and `test_proposals_record.py`. They pass. The stack assertion runs with the stack suite at the end.

**Commit:** `feat(gateway): a proposal made or ended announces itself to the inbox`

### 6. The inbox socket `WS /api/ws/approvals`

**Files:** `backend/app/approvals/inbox_socket.py` (new), `backend/app/main.py`, `backend/tests/approvals/test_inbox_socket.py` (new), `backend/tests/security/test_socket_coverage.py`.

**Tests first** (use the patterns of `tests/agents/test_session_socket.py`: the `serving(create_app())` fixture, `connect`, `close_code`, `signed_in`, `receive`):

- `test_no_cookie_closes_4401`.
- `test_a_foreign_origin_gets_403`.
- `test_the_state_on_connect`: count 1 for an Admin with one waiting change proposal.
- `test_a_hint_sends_the_new_state_at_once`: create a second proposal, then call `inbox_live.changed()`. The new count arrives within 2 seconds.
- `test_without_valkey_the_tick_sends_it`: monkeypatch `TICK` to 0.5 and `valkey_client` to raise `RuntimeError`.
- `test_the_expiry_lowers_the_number`: a proposal with `expires_in="2 seconds"`; the count drops to 0 within 4 seconds with no hint.
- `test_another_groups_change_sends_nothing`: an Admin of B gets no message after a proposal in A plus a hint (`nothing_for` 1.5 s).
- `test_the_recheck_closes_4401_when_the_session_ends`: monkeypatch `RECHECK_EVERY` to 0.5 and end the session.
- `test_a_message_from_the_browser_is_ignored`.

In `test_socket_coverage.py`, `SOCKETS` gains `"/api/ws/approvals": "the number of proposals the person may approve now, and a stamp that changes with their waiting proposals"`.

**Run:** `megoocolab-runner services run test -- uv run pytest -q tests/approvals/test_inbox_socket.py tests/security/test_socket_coverage.py`. It fails.

**Implement:** C4, and `api.include_router(approvals_inbox_socket_router)` in `main.py` beside the agent socket router.

**Run again:** passes; add `tests/security/test_audit_coverage.py`.

**Commit:** `feat(approvals): a socket tells each person their number and when their inbox changed`

### 7. Viewed: `POST /api/proposals/{id}/viewed` records `approval.viewed` once while it waits

**Files:** `backend/app/approvals/actions.py`, `service.py`, `router.py`, `backend/tests/approvals/test_viewed.py` (new), `backend/tests/security/test_audit_coverage.py`, `test_permission_coverage.py`.

**Tests first:**

- `test_the_first_view_while_waiting_records_one_event`: 204. The `audit_log` row is `approval.viewed`, with actor the person, target `proposal`/id, `risk_class`, context `tool_call_id`, `agent_session_id` and `server_group_id`, and `result_detail {"may_approve": true, "own_session": false}` for an Admin.
- `test_an_auditors_view_says_may_approve_false`.
- `test_a_repeat_records_nothing`.
- `test_after_a_decision_or_when_lapsed_nothing_is_recorded`: 204 each time.
- `test_a_proposal_the_person_may_not_read_is_404` (also for an unknown id).
- `test_two_posts_at_once_record_one_event`: `asyncio.gather` of two clients of the same person.

**Pins:**

- In `test_audit_coverage.py`, `EXEMPT["POST /api/proposals/{proposal_id}/viewed"] = "it records approval.viewed itself, once; a repeat rightly records nothing"`.
- In `test_permission_coverage.py`, `ANY_SIGNED_IN["POST /api/proposals/{proposal_id}/viewed"] = "the service lets in only those who may read the proposal"`.

**Run:** `megoocolab-runner services run test -- uv run pytest -q tests/approvals/test_viewed.py tests/security/test_audit_coverage.py tests/security/test_permission_coverage.py`. It fails.

**Implement:** C5. `APPROVAL_VIEWED = "approval.viewed"` goes in `actions.py`. Check that the audit writer's list of known actions accepts it: if `app/audit/writer.py` or a catalog lists actions, add it there.

**Run again:** passes.

**Commit:** `feat(approvals): the first look at a waiting proposal is audited`

### 8. Settings API: `proposal_notices` on email and channels, and the App address

**Files:** `backend/app/notify/schemas.py`, `service.py`, `router.py`, `actions.py`, `backend/app/main.py`, `backend/tests/notify/test_notify_email_api.py`, `test_notify_channels_api.py`, `backend/tests/notify/test_notify_app_address_api.py` (new).

**Tests first:**

- Email:
  - `GET` shows `proposal_notices: "off"`;
  - `PUT` with `"destructive"` saves it, and the `notification_email.changed` event's change holds `proposal_notices`;
  - a bad value gives 422.
- Channels:
  - create defaults to `"off"`, and create with `"all"` works;
  - `PATCH` changes it, and `notification_channel.changed` holds it.
- App address:
  - `GET` answers `{"app_url": null}`;
  - `PUT {"app_url": "https://admin.example.com"}` saves it and records `notification.app_address_changed` with the change;
  - `"https://admin.example.com/"` is saved without the trailing slash;
  - a path, a query, a fragment, user info, another scheme or a missing host give 422 `bad_app_address`;
  - `null` clears it;
  - the same value again gives 409 `no_change`;
  - a non-Owner gets 403.

**Run:** `megoocolab-runner services run test -- uv run pytest -q tests/notify/test_notify_email_api.py tests/notify/test_notify_channels_api.py tests/notify/test_notify_app_address_api.py`. It fails.

**Implement:**

- `ProposalNotices = Literal["off","all","change","destructive"]`.
- `proposal_notices` goes on `EmailIn` (default `"off"`), `EmailOut`, `ChannelIn` (default `"off"`), `ChannelPatch` (None) and `ChannelOut`, and into `EMAIL_FIELDS` and `CHANNEL_FIELDS`.
- `AppAddressIn { app_url: str | None }`, with a validator using `urlsplit`:
  - the scheme is `http` or `https`;
  - there is a hostname;
  - there is no username or password;
  - the path is empty or `/`;
  - there is no query and no fragment;
  - at most 255 characters;
  - it returns `scheme://netloc`.

  A failure is turned into `HTTPException(422, "bad_app_address")` in the service, so the value is never echoed.
- `AppAddressOut { app_url: str | None }`.
- `actions.NOTIFICATION_APP_ADDRESS_CHANGED = "notification.app_address_changed"`.
- `service.get_app_address` and `put_app_address`: the row is locked FOR UPDATE, then `changes()`, then 409 or update, then `record(auth_event(..., target=Target(type="notification_settings", id="1", name="App address"), change=change))`.
- `app_address_router = APIRouter(prefix="/notifications/app-address")`, with GET and PUT behind `require_owner` and PUT behind `audited(...)`. Include it in `main.py`.

**Run again:** passes, plus `tests/security/test_audit_coverage.py` and `test_permission_coverage.py`.

**Commit:** `feat(notify): email and channels gain a Proposals setting, and the Owner sets the app's address`

### 9. The words of a proposal notice

**Files:** `backend/app/notify/proposal_messages.py` (new), `backend/tests/notify/test_proposal_messages.py` (new).

**Tests first** (pure; no database):

- `chat_text` for one step on one server, with a link, gives exactly `"Proposal waiting: Change, 1 step on web-1 (Production), for Sara Ali. Expires 14:32 UTC. https://a.example/approvals?proposal=<id>"`.
- Without a url, nothing comes after `UTC.`.
- With 7 servers, `"db-1, db-2, db-3, db-4, db-5 and 2 more"`.
- `email_subject` gives `"[Destructive] Proposal waiting: db-01, db-02 (Production)"`.
- `email_body` has every line of C7, in order, with and without a url.
- `generic_json` has its keys; `url` is absent without an address; `servers` is the full list.
- A `server_read` proposal reads "Server read".
- A non-UTC `expires_at` is shown in UTC.

**Run:** `megoocolab-runner services run test -- uv run pytest -q tests/notify/test_proposal_messages.py`. It fails.

**Implement:** C7.

**Run again:** passes.

**Commit:** `feat(notify): the summary text of a proposal notice`

### 10. The sender dispatches and sends proposal notices

**Files:** `backend/app/notify/sender.py`, `backend/tests/notify/test_proposal_notices.py` (new).

**Tests first.** Copy the fixtures of `test_notify_sender.py`: `Clock`, `settings`, `HttpSink`, `SmtpSink`, `make_channel`, `set_email` and `pytestmark` with `clean_alerts` and `vault_door`. Build the clock from `datetime.now(UTC)`, because approvals expire by the database's time. Proposals come from `approvals_helpers` (`make_tool_call`, `make_approval`) with a group and a server.

- `test_the_four_settings_against_the_three_risk_classes`: parametrized; deliveries exist exactly where C8's match says.
- `test_existing_channels_and_email_send_nothing_by_default`.
- `test_one_notice_per_proposal_with_two_senders`: two `Sender`s dispatch at once (`asyncio.gather`), and each channel gets one delivery.
- `test_an_edit_or_a_first_approval_sends_no_second_notice`.
- `test_email_goes_to_the_approvers_only`: Owners and the group's Admins; no extra addresses; disabled accounts left out; another group's Admin left out.
- `test_the_sessions_person_gets_no_email_where_own_session_approvals_are_off`, but gets one where they are on.
- `test_a_lapsed_proposal_or_one_with_a_removed_server_is_marked_without_deliveries`.
- `test_a_proposal_decided_before_its_delivery_drops_it`: a delivery never tried is deleted; one tried once (it failed against a sink answering 500) becomes `failed` and keeps its `last_error`.
- `test_no_recipient_left_deletes_the_email_delivery`.
- `test_the_texts_reach_slack_json_and_email_with_and_without_an_app_address`: `app_url` is set with SQL.
- `test_a_proposal_notice_never_carries_its_command_path_or_reasons`, the leak test:
  - plant the marker `LEAKMARK-7f3a` in a run_command command, in a file_write step's path (`kind="file_write"`, with the command `canonical(...)` from `app.executor.files`), and in the tool call's `arguments` reason, expected_effect and undo;
  - enable a JSON webhook, a Slack webhook and email, all with `"all"`;
  - after `dispatch_proposals()` and `send_due()`, the marker is in no sink body and no SMTP message.
- `test_prune_deletes_old_dispatch_marks`.
- `test_run_dispatches_proposals_too`: one loop iteration, with `asyncio.sleep` patched to stop it, as the existing run test does.

**Run:** `megoocolab-runner services run test -- uv run pytest -q tests/notify/test_proposal_notices.py`. It fails.

**Implement:** C8. `_deliver` keeps its alert path for `event_id`, and gets a `_deliver_proposal(db, delivery, view, group_id, session_user, own_ok)` that uses `proposal_messages`.

**Run again:** passes, plus `tests/notify/test_notify_sender.py` and `tests/notify/test_notify_secrets.py`.

**Commit:** `feat(notify): approvers get a summary notice when a proposal waits`

### 11. Frontend: the inbox socket and the approvals provider in the shell

**Files:** `frontend/src/lib/inbox/socket.ts` (new), `frontend/src/lib/inbox/__tests__/socket.test.ts` (new), `frontend/src/components/approvals/approvals-provider.tsx` (new), `frontend/src/components/approvals/__tests__/approvals-provider.test.tsx` (new), `frontend/src/components/shell/app-shell.tsx`.

**Tests first.** Use `installFakeWebSocket` and `FakeWebSocket` from `@/__tests__/helpers/fake-websocket`, `vi.mock("@/lib/auth/navigate")` and fake timers, as `lib/assistant/__tests__/socket.test.ts` does.

- `inboxSocketUrl` gives wss under https.
- The socket connects while visible; an inbox message is passed on.
- It reconnects on `BACKOFF_MS`.
- It closes while hidden and connects again when shown.
- 4401 calls `goTo("/login?next=…")` and does not reconnect.
- `close()` is final.
- Provider: `usePendingApprovals()` is 0 before a message and 2 after `{type:"inbox",count:2,stamp:"a"}`; `useInboxStamp()` is `"a"`; outside the provider they give 0 and null.

**Run:** `npx vitest run src/lib/inbox src/components/approvals`. It fails.

**Implement:** C9. In `app-shell.tsx`, wrap `SidebarProvider` in `<ApprovalsProvider>` inside `TerminalProvider`.

**Run again:** passes, plus `npx vitest run src/components/shell`, `npx tsc --noEmit` and `npx eslint` on the changed files.

**Commit:** `feat(approvals): the shell listens to the inbox socket`

### 12. Frontend: the sidebar number and the collapsed dot

**Files:** `frontend/src/components/shell/app-sidebar.tsx`, `frontend/src/components/shell/__tests__/app-sidebar.test.tsx`.

**Tests first.** Mock `usePendingApprovals` with `vi.mock("@/components/approvals/approvals-provider", ...)`, as the test already mocks `useOpenTerminalCount` (follow its pattern).

- With 0: no `status` on Approvals and no dot.
- With 3: `getByRole("status", { name: "3 proposals waiting for you" })` shows `3`; with 1 the label is singular.
- The pill has the amber classes.
- An element with `data-testid="approvals-dot"` exists, with `aria-hidden`, and its class shows it only when collapsed (`hidden group-data-[collapsible=icon]:block`).
- The Sessions number stays as it was.

**Run:** `npx vitest run src/components/shell/__tests__/app-sidebar.test.tsx`. It fails.

**Implement:**

- For `item.href === "/approvals" && pending > 0`, render `<SidebarMenuBadge role="status" aria-label=… className="bg-amber/20 text-amber-ink">{pending}</SidebarMenuBadge>`.
- Inside the Link, beside the icon, render `<span data-testid="approvals-dot" aria-hidden className="absolute left-5 top-1.5 hidden size-2 rounded-full bg-amber group-data-[collapsible=icon]:block" />`, only when `pending > 0`. Use the theme tokens `amber` and `amber-ink` that `lib/assistant/risk.ts` already uses.

**Run again:** passes, plus tsc and eslint.

**Commit:** `feat(shell): the Approvals item shows how many proposals wait for you`

### 13. Frontend: the list API, the row rules and the view report call

**Files:** `frontend/src/lib/assistant/api.ts`, `frontend/src/lib/assistant/__tests__/api.test.ts`, `frontend/src/lib/inbox/rows.ts` (new), `frontend/src/lib/inbox/__tests__/rows.test.ts` (new).

**Tests first:**

- `listProposals({ waiting: true, server_group_id: "g", before: "t" })` fetches `/api/proposals?waiting=true&server_group_id=g&before=t`, and leaves out the keys that are not given. Use the fetch stub the file already uses.
- `reportViewed("p")` POSTs to `/api/proposals/p/viewed` and resolves on 204.
- rows:
  - `rowStatus` for each case of C10;
  - `waitingRows` drops lapsed rows and puts `may_approve` first, each half newest first;
  - `rowTitle` and `rowMeta`.

**Run:** `npx vitest run src/lib/assistant/__tests__/api.test.ts src/lib/inbox/__tests__/rows.test.ts`. It fails.

**Implement:** C9's api part and C10. Update the test fixtures elsewhere that build `ProposalSummary` objects so tsc passes (`rg -l "approvers:" src`): add `reader`, `expires_at` and `session_person`.

**Run again:** passes, plus `npx tsc --noEmit` and eslint.

**Commit:** `feat(approvals): the inbox reads the proposal list and says what each row waits for`

### 14. Frontend: the approval card reports a view

**Files:** `frontend/src/hooks/use-view-report.ts` (new), `frontend/src/hooks/__tests__/use-view-report.test.tsx` (new), `frontend/src/components/assistant/approval-card.tsx`, `frontend/src/components/assistant/__tests__/approval-card.test.tsx`.

**Contract:**

```ts
export function useViewReport(id: string, waiting: boolean): (element: Element | null) => void
```

- A module-level `reported = new Set<string>()` makes it once per page load; export `resetViewReports()` for tests.
- One `IntersectionObserver` per element, with `{ threshold: 0.5 }`.
- When an entry has `isIntersecting && intersectionRatio >= 0.5`, `document.visibilityState === "visible"`, `waiting` is true and the id is not in `reported`: add the id, then call `reportViewed(id)`. When that is rejected, delete the id from `reported`.
- While hidden, remember that the card is on screen and report it on `visibilitychange` to visible.
- Without `IntersectionObserver`, report nothing.

**Tests first.** Stub `IntersectionObserver` with a small local fake that keeps its callback and fires entries with `intersectionRatio`; the existing helper has no ratio.

- It reports once at 0.6; not at 0.3; not while hidden, then once when shown.
- It does not report a card that is not waiting.
- A second mount on the same page load does not report.
- After a rejected post, the next time it is on screen it reports again.
- In `approval-card.test.tsx`: a waiting card's `article` is observed, and `reportViewed` is called through `vi.mock("@/lib/assistant/api", …partial)`. A lapsed card (`expires_at` in the past) is not reported.

**Run:** `npx vitest run src/hooks/__tests__/use-view-report.test.tsx src/components/assistant/__tests__/approval-card.test.tsx`. It fails.

**Implement:** the hook. In `ApprovalCard`, `const viewRef = useViewReport(id, waiting)` (where `waiting` already accounts for lapsed) goes on the `<article ref={viewRef}>`. The card's content does not change.

**Run again:** passes, plus `npx vitest run src/components/assistant`, tsc and eslint.

**Commit:** `feat(approvals): a waiting card on screen is reported as viewed`

### 15. Frontend: the inbox's list and pane

**Files:** `frontend/src/components/approvals/proposal-list.tsx`, `proposal-pane.tsx` (new), with tests in `frontend/src/components/approvals/__tests__/`.

**Contracts:**

- `ProposalList({ items, selectedId, now, onSelect, emptyText, onLoadMore?: () => void })` is a `<ul aria-label="Proposals">`. Each row is a button with:
  - the risk badge (`riskOf`);
  - `rowTitle`;
  - `rowMeta`;
  - the created time;
  - `rowStatus`. "Needs you" is drawn as an amber badge.

  The selected row has `aria-current="true"`. With no items it shows `emptyText`. "Load more" shows when `onLoadMore` is given.
- `ProposalPane({ id, stamp, canOpenAnyChat, onBack?, onLoaded? })`:
  - It calls `readProposal(id)` on mount, on a change of id, and on each change of `stamp`.
  - While `proposal.state === "approved"`, it calls `readProposal` every 2000 ms until the state changes.
  - It draws `ApprovalCard` with these callbacks: `onApprove = (id, code) => approveProposal(id, code).then(p => { setProposal(p); return null; }, e => e)`, and the same for `editCommand` and `rejectProposal`.
  - Above the card, a link "Open the chat" to `/assistant?session=${agent_session_id}` shows when `proposal.own_session || canOpenAnyChat`.
  - A 404 or 403 `ApiError` shows "This proposal does not exist, or you may not read it."
  - It calls `onLoaded(proposal)` after each read.
  - `onBack` renders a "Back to the list" button.

**Tests first:**

- The row texts and order.
- Clicking a row calls `onSelect`.
- The empty text.
- The pane: it reads and draws the card; a stamp change reads again; an approved proposal is read again after 2 s (fake timers) and stops once it is run; approve calls the API and shows the answered proposal; "Open the chat" for its own session, for `canOpenAnyChat`, and not otherwise; the not-found text; Back calls `onBack`.

**Run:** `npx vitest run src/components/approvals`. It fails.

**Implement:** as above.

**Run again:** passes, plus tsc and eslint.

**Commit:** `feat(approvals): the inbox's list rows and its approval pane`

### 16. Frontend: the Approvals page with tabs, filters and its address

**Files:** `frontend/src/components/approvals/approvals-page.tsx` (new), `frontend/src/components/approvals/__tests__/approvals-page.test.tsx` (new), `frontend/src/app/(app)/approvals/page.tsx`.

**Behaviour:**

- The address is `?tab=waiting|history&group=<id>&state=<state>&proposal=<id>`, read with `useSearchParams()` and changed with `router.replace`. `tab` defaults to waiting. `state` applies only under History, with the values approved, run, rejected, expired and withdrawn.
- The tabs are "Waiting" and "History".
- The group filter is a Select of `apiFetch<ServerGroup[]>("/server-groups")`, plus "All groups". The state filter, under History, has "All states" plus each state.
- The list is `listProposals({ waiting: tab === "waiting", server_group_id, state, limit: 100 })`, read again on each change of `useInboxStamp()` and of the filters. "Load more" uses `next_before`.
- The Waiting tab shows `waitingRows(items, now)`, with `now` updated every second, so lapsed rows go. History shows the items as they come.
- Nothing is selected until there is a `proposal` parameter: the page never picks one by itself.
- When a pane's `onLoaded` proposal is not waiting and the tab is not history, the page replaces `tab=history` and keeps `proposal`.
- `canOpenAnyChat` is `me.user.platform_role` being `"owner"` or `"auditor"` (`apiFetch<Me>("/auth/me")`; `Me` comes from `@/components/profile/profile-page`).
- Layout: `grid gap-4 md:grid-cols-[22rem_1fr]`, as on the Assistant page. With `useIsMobile()` and a selected proposal, only the pane shows, with `onBack` clearing `proposal`; without one, only the list shows.
- Empty texts:
  - Waiting: "Nothing waits for a decision."
  - History: "No decided proposals yet."
  - With a filter set: "No proposals match these filters."
- `page.tsx` renders `<Suspense><ApprovalsPage /></Suspense>` and keeps its `metadata`.

**Tests first.** Mock `next/navigation` as `assistant-page.test.tsx` does, and the api.

- The default tab lists waiting proposals with `waiting=true`; History asks `waiting=false`.
- The filters change the address and the request.
- A stamp change (mock `useInboxStamp`) reads the list again.
- A lapsed row disappears after its time.
- Nothing is selected on open.
- `?proposal=p` opens the pane; a decided one moves the address to `tab=history`.
- Mobile shows the list, then the pane with Back.
- Each empty text.

**Run:** `npx vitest run src/components/approvals`. It fails.

**Implement:** as above.

**Run again:** passes, plus tsc and eslint.

**Commit:** `feat(approvals): the shared approvals inbox`

### 17. Frontend: the Proposals setting and the App address in Settings → Notifications

**Files:** `frontend/src/lib/alerts.ts`, `frontend/src/components/settings/notifications-page.tsx`, `channel-dialog.tsx`, `email-dialog.tsx`, with their tests in `frontend/src/components/settings/__tests__/`.

**Contracts** (in `alerts.ts`):

- `export type ProposalNotices = "off" | "all" | "change" | "destructive"`
- `export const PROPOSAL_NOTICES_LABEL: Record<ProposalNotices, string> = { off: "Off", all: "All proposals", change: "Change and destructive", destructive: "Destructive only" }`
- `EmailSettings` and `Channel` gain `proposal_notices: ProposalNotices`.
- `export type AppAddress = { app_url: string | null }`

**Page:**

- In the email card's `dl` and in each channel row, the existing "Sends" label reads "Alerts", followed by a "Proposals" row with `PROPOSAL_NOTICES_LABEL[...]`.
- A new "App address" card sits above the email card:
  - it loads `GET /notifications/app-address`;
  - it has an `Input` (label "App address", placeholder `https://admin.example.com`), a Save button that sends `PUT` with the trimmed value or null when empty, and a hint: "Proposal notices link to the inbox at this address. Without it they go out without a link.";
  - the errors `bad_app_address` and `no_change` are shown with `messageFor`; add both codes to the messages map if `messageFor` uses one.
- Both dialogs get a `RadioGroup` labelled "Proposals", with the four values (ids `email-proposals-*` and `channel-proposals-*`), sent as `proposal_notices`. Their "Sends" label becomes "Alerts". A new channel defaults to "off".

**Tests first:**

- The page shows both rows and the App address card; saving sends the PUT; an error is shown.
- Each dialog shows the Proposals group and sends the chosen value.

**Run:** `npx vitest run src/components/settings/__tests__/notifications-page.test.tsx src/components/settings/__tests__/channel-dialog.test.tsx src/components/settings/__tests__/email-dialog.test.tsx`. It fails.

**Implement:** as above.

**Run again:** passes, plus `npx tsc --noEmit` and eslint on the changed files.

**Commit:** `feat(settings): the Owner picks which proposals each channel hears and sets the app's address`

## Final verification

Backend, from `backend/`:

- `megoocolab-runner services run test -- uv run pytest -q -n auto`
- `make -C .. test-security`
- `megoocolab-runner services run image -- uv run pytest -m docker`
- `megoocolab-runner services run stack -- uv run pytest -m stack`, which checks the gateway's `VALKEY_URL`.

Frontend, from `frontend/`:

- `npx tsc --noEmit`
- `npx eslint <changed files>`
- `npm test`
- `megoocolab-runner services run web -- npm run test:image`

Manual check of the done-when: with `make up STACK=dev`, a proposal appears in `/approvals` and the sidebar number rises without a reload. A JSON webhook on a local sink, set to "All proposals", receives the notice with the inbox link.
