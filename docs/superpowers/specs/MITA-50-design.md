# MITA-50: Approvals inbox, sidebar number and proposal notices

This design goes with mockup **v2** ("Approvals inbox, sidebar number and proposal notices v1" is its title; v1 of the
task was the layout question), accepted without change.

## Goal

A person opens **Approvals** and finds every proposal they may read, with the ones waiting for them first, and decides
them on the same approval card as in the chat. The sidebar shows how many proposals they can approve now, and the
number changes by itself. An approver who is not looking at the app gets an email or a chat message, and the first time
a person sees a waiting proposal is an audit event.

## Terms

| Term | Meaning | Words to avoid |
|---|---|---|
| **Proposal** | What an agent asks to do on a server and a person must decide, as in MITA-47 and MITA-49. | request, ticket |
| **Approver** | A person who may approve a given proposal: the Owner, or an Admin of the proposal's group. | admin (alone: it is also a role) |
| **Inbox** | The page `/approvals`: the proposals a person may read, in two tabs. | queue |
| **Waiting** | The state of a proposal no one has decided yet. The first of two approvals leaves it waiting. | pending (that is an approval row's state), open |
| **Lapsed** | A waiting proposal whose time has passed and that the sweeper has not marked expired yet (at most 30 seconds). | timed out |
| **Sidebar number** | The number on the sidebar's Approvals item: the proposals the person can approve now. | badge (a Badge is the pill that shows a risk class or a state), pending count |
| **Proposal notice** | One message sent outside the app, by email or to a channel, saying that a proposal is waiting. | alert (an alert rule's message), notification |
| **Channel** | A Generic JSON webhook, a Slack-compatible webhook or a Telegram chat the Owner set up in Settings → Notifications (MITA-29). | integration |
| **App address** | The address people open the app at, such as `https://admin.example.com`, kept so a proposal notice can link to the inbox. | base URL, public URL |
| **Inbox socket** | `WS /api/ws/approvals`: tells one signed-in person their sidebar number and when their inbox changed. | |
| **Hint** | A Valkey message that says only "look now". It carries no data about any proposal. | event |
| **Stamp** | A short opaque text the inbox socket sends; it differs whenever the person's waiting proposals differ. | version, etag |
| **Viewed** | The first time a waiting proposal's approval card is on a person's screen, recorded once as `approval.viewed`. | seen, read, opened |

## Decisions

### Locked decisions

**1. A new app-wide socket feeds the sidebar number and the inbox.** The backend pushes; the shell does not poll.

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| Poll every 5 seconds | good | good | good | mixed |
| Poll every 15 seconds | mixed | good | good | good |
| **A new app-wide socket** | good | mixed | mixed | good |

Weakest axes: correctness and risk. Three parts must publish a hint (the gateway, the API and the sweeper), the gateway
gets a Valkey address it did not have, and a missed hint would leave a stale number (could break, not hard to undo).
The design answers this the way the session socket does: a hint only causes a read of the database, and the socket
also reads on a 15-second tick and at the next expiry, so a lost hint costs at most 15 seconds.
Rejected: polling every 5 seconds was my recommendation (same pattern as the alert bell, nothing new to run); the
person chose the socket for the instant change. Polling every 15 seconds felt slow for someone waiting on a proposal.

**2. A proposal notice is a summary only.** It says the risk class, the group, the servers, the step count, whose agent
session asked, when it expires, and a link. It never carries a command, a file path, or the agent's reason, effect or
undo, on any channel.

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **Summary only** | mixed | good | good | good |
| Full in email, summary in chat | good | mixed | mixed | good |
| Full everywhere | good | mixed | poor | good |
| The Owner chooses per channel | good | mixed | mixed | good |

Weakest axis: UX. The approver cannot judge the command from the message and must open the inbox. That is where the
decision is taken anyway (there is no approve link, and a destructive proposal asks for a code), and opening the card
is what `approval.viewed` records. Rejected: every fuller option sends commands or paths to mail servers or chat rooms,
where they cannot be recalled; the per-channel setting adds a switch whose wrong position does the same.

**3. "Viewed" is the first time a waiting proposal's approval card is on a person's screen.** Once per person per
proposal, in the inbox or in a chat, reported by the browser. A look after the decision, or a second look, records
nothing.

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **First time on screen, while it waits** | good | mixed | good | good |
| First time on screen, in any state | good | mixed | good | mixed |
| Every open in the inbox | mixed | poor | mixed | poor |

Weakest axis: correctness. The browser reports the view, so the event is the app's word that the card was shown, not
proof that it was read, and a person who decides through the API alone leaves no view. That gap is visible in the audit:
an approval with no view before it. Rejected: counting any state adds events that say nothing about the decision;
recording each read on the server misses the chat, where the card arrives over the session socket and most decisions
happen, and it repeats on every refresh while each event holds the audit chain lock.

### Routine choices

- **Channels:** email, Generic JSON, Slack-compatible and Telegram, the four that alerts use. No Microsoft Teams (the
  person's answer; this settles PRD §17.2 for now).
- **The sidebar number counts the proposals the person can approve now** (the person's answer). It is zero for
  Auditors and Operators, and it drops once the person gave the first of two approvals.
- **Layout A: list on the left, approval card on the right** (the person's answer), as on the Assistant page. Under
  768 px the list comes first and a row opens the card with "Back to the list".
- **Each of email and every channel gets a Proposals setting:** Off, All proposals, Change and destructive,
  Destructive only (the person's answer). Everything that exists starts at Off (the person's answer).
- **Proposal emails go to the proposal's approvers only**, not to the extra addresses (the person's answer).
- Accepted with the mockup: the number is an amber pill, with an amber dot on the icon when the sidebar is collapsed;
  Waiting and History tabs, a group filter, and a state filter in History; each row names the agent session's person,
  and a waiting row the person can approve says "Needs you"; nothing is selected when the page opens; "Open the chat"
  above the card for the session's person, the Owner and Auditors; the App address field; the existing "Sends" row is
  labelled "Alerts" where it sits beside "Proposals"; one notice per proposal, none for a decision or an expiry.
- The inbox socket sends one kind of message, and only when that person's own waiting proposals changed, so nobody
  learns from it that something happened in a group they cannot read.
- The inbox is open to everyone who can read a proposal, as `GET /api/proposals` already decides. The sidebar item
  stays visible to all, as today.
- A lapsed proposal is left out of the number and of the Waiting list. The API still calls it waiting until the sweeper
  runs; the browser hides it by its `expires_at`, as the card already does.
- While the selected proposal is approved and not yet run, the page reads it again every 2 seconds, so the result
  appears without a reload.
- The person whose agent session made the proposal gets no email when the group forbids own-session approvals: they
  could not act on it.
- The strictest risk class of the proposal's live approvals decides which channels get the notice.
- A notice for a proposal that no longer waits is not sent. Retries keep the alert schedule (30 s, 2 min, 5 min, …),
  which this rule cuts short.
- A notice names at most five servers, then "and N more".
- `POST /api/proposals/{id}/viewed` is added to the audit suite's exemptions: it records its event itself, and a
  repeat rightly records nothing, which `audited()` would refuse.
- The socket disconnects while the tab is hidden and connects again when it shows, as the metrics socket does.

## Verified facts

- The list and the detail of proposals exist as an API: `GET /api/proposals` (filters `state`, `server_group_id`,
  `agent_session_id`, a `before` cursor) and `GET /api/proposals/{id}`, with approve, edit and reject routes
  (`backend/app/approvals/router.py`). The frontend calls the detail and the three decisions but never the list
  (`frontend/src/lib/assistant/api.ts`).
- Who reads a proposal: the Owner and Auditors read all; anyone else reads those of the groups they are an Admin of
  and those their own agent sessions made (`backend/app/approvals/views.py`, `readable`). `_reader` there works out
  `may_approve` and `blocked_by` for the reader, without looking at expiry.
- A proposal is waiting until its rows are decided; a pending row past `expires_at` is marked expired by the sweeper
  every 30 seconds (`backend/app/approvals/sweeper.py`), and the gateway already treats it as expired before that
  (`backend/app/gateway/waiting.py`). Rows expire 15 minutes after creation (`backend/app/approvals/models.py`).
- Nothing publishes when a proposal is created, decided or expired. The gateway creates it in one transaction with
  `approval.requested` (`backend/app/gateway/proposals.py`, `record`), and it has no `VALKEY_URL`, though it is on the
  `core` network where Valkey runs (`docker-compose.yml`).
- The live pattern to copy: a Valkey channel whose message is a hint, a socket that reads the database on a hint or a
  tick, and `changed()` published after the commit (`backend/app/agents/live.py`, `socket.py`,
  `sessions_service.py`). Every socket opens through `signed_in_socket` and is pinned in
  `backend/tests/security/test_socket_coverage.py`.
- `/approvals` is a placeholder page (`frontend/src/app/(app)/approvals/page.tsx`). The sidebar already shows one
  number, on Sessions, from a provider that wraps the shell (`frontend/src/components/shell/app-sidebar.tsx`,
  `app-shell.tsx`); `SidebarMenuBadge` is hidden when the sidebar is collapsed
  (`frontend/src/components/ui/sidebar.tsx`).
- `ApprovalCard` needs only a proposal and three callbacks, and it shows "Expired" by its own timer
  (`frontend/src/components/assistant/approval-card.tsx`). A chat is addressed as `/assistant?session=<id>` and opens
  for its person, the Owner or an Auditor (`frontend/src/components/assistant/assistant-page.tsx`).
- The sender dispatches each alert event into one delivery per matching channel and one for email, retries on a
  schedule, and is safe with two senders (`backend/app/notify/sender.py`). `notification_deliveries.event_id` is a
  required foreign key to `alert_events`, and its unique key treats nulls as equal
  (`backend/app/notify/models.py`). Alert emails go to the Owners, the group's Admins and the extra addresses
  (`email_recipients`).
- Channels and email are Owner-only and platform-wide, with one filter each, the alert severity
  (`backend/app/notify/router.py`, `schemas.py`; `frontend/src/components/settings/notifications-page.tsx`).
- The backend has no setting for the app's address (`backend/app/core/config.py`); invite links are built in the
  browser (`frontend/src/components/settings/invite-link-dialog.tsx`). Alert messages carry no link
  (`backend/app/notify/messages.py`).
- `audited()` fails a request that records none of its actions (`backend/app/audit/http.py`); every POST must declare
  it or be listed in `EXEMPT` (`backend/tests/security/test_audit_coverage.py`). Reads that record an event call
  `record()` themselves (`backend/app/processes/listing_router.py`). There is no `approval.viewed` today
  (`backend/app/approvals/actions.py`); MITA-47 deferred it and the notices to this task
  (`docs/superpowers/specs/MITA-47-design.md`).
- The API role reads `tool_calls` and `approvals` and has full rights on the notification tables
  (`backend/migrations/versions/0024_agent_tables.py`, `0011_alerts.py`). The newest migration is `0031`.
- The PRD asks for the inbox, the number and the notices in §8.6 and §15.1, lists "viewed" in §14.3, and leaves the
  channels open in §17.2 (Knowledge Base, PRD rev 6).

## Architecture

```text
gateway ──(proposal made, tool call ended)──┐
API     ──(approved, edited, rejected)──────┼──▶ Valkey hint ──▶ inbox socket ──▶ browser shell
sweeper ──(expired)─────────────────────────┘                    (reads the database)   ├─ sidebar number
                                                                                        └─ inbox re-reads its list
sender ──(a waiting proposal not yet marked)──▶ deliveries ──▶ email, webhooks, Telegram
approval card on screen ──▶ POST …/viewed ──▶ proposal_views + approval.viewed
```

### Backend

- **`app/approvals/views.py`.** The summary of a proposal gains `reader`, `expires_at` and `session_person`, so a
  list row can say "Needs you" or why not; the detail keeps them by inheritance. The list takes `waiting=true|false`
  (false is every state but waiting, for History). A new `inbox_state(db, access)` returns the person's number, stamp
  and next expiry from their waiting, not lapsed proposals.
- **`app/approvals/inbox_live.py` (new).** The channel `megooitadmin:approvals:live` and `changed()`, modelled on
  `agents/live.py`. A failed publish is logged and changes nothing.
- **`app/approvals/inbox_socket.py` (new).** `WS /api/ws/approvals` behind `signed_in_socket`. It sends the state on
  connect, then again whenever it differs, after a hint, a 15-second tick, the next expiry, or the 30-second access
  recheck. It reads nothing from the client.
- **Publishers.** The API publishes after the commit of approve, edit and reject (`approvals/router.py`); the sweeper
  after a sweep that expired rows; the gateway after the commit that records a proposal with approvals and after the
  commits that end such a tool call (`gateway/proposals.py`, `gateway/startup.py`). The `gateway` service gets
  `VALKEY_URL` in `docker-compose.yml`.
- **Viewed.** `POST /api/proposals/{id}/viewed` in `approvals/router.py`, with the rule in `approvals/service.py`:
  insert the person's row into `proposal_views`; only a new row records `approval.viewed`, in the same transaction.
- **Notices.** `notify/proposal_messages.py` (new) holds the words. The sender gains a second dispatch,
  `dispatch_proposals`, and `_deliver` branches on the delivery's `proposal_id`. `notify/service.py`, `schemas.py` and
  `router.py` carry the new `proposal_notices` field and the App address.
- **Migration `0032`.** The tables and columns below, with their grants.

### Frontend

- **`lib/inbox/socket.ts`** (the socket, with the backoff of the other sockets) and
  **`components/approvals/approvals-provider.tsx`**, mounted in `AppShell` beside `TerminalProvider`, with
  `usePendingApprovals()` and `useInboxStamp()`.
- **`components/shell/app-sidebar.tsx`** draws the amber number and the collapsed dot on the Approvals item.
- **`components/approvals/`**: `approvals-page.tsx` (tabs, filters, the address `?tab=&group=&state=&proposal=`),
  `proposal-list.tsx`, `proposal-pane.tsx` (reads one proposal, draws `ApprovalCard`, "Open the chat"). Pure rules
  (row texts, hiding lapsed rows) live in `lib/inbox/rows.ts`. `listProposals` joins `lib/assistant/api.ts`.
- **`components/assistant/approval-card.tsx`** reports a view: when a waiting card is at least half visible in a
  visible tab, it posts once per page load. This covers the chat and the inbox with one piece of code.
- **Settings → Notifications**: the App address card, the "Proposals" row and radio group in
  `notifications-page.tsx`, `channel-dialog.tsx` and `email-dialog.tsx`; types and labels in `lib/alerts.ts`.

## Data and interfaces

**Tables (migration `0032`).**

| Table | Change |
|---|---|
| `notification_channels`, `notification_email` | `proposal_notices` text, `'off'` by default, one of `off`, `all`, `change`, `destructive`. |
| `notification_deliveries` | `event_id` becomes optional; new `proposal_id` (the tool call, deleted with it); exactly one of the two is set; the unique key becomes (`event_id`, `proposal_id`, `channel_id`), nulls equal. |
| `proposal_dispatches` (new) | `tool_call_id` (key), `dispatched_at`: the sender's mark that a proposal's deliveries were queued. API role: read, insert, delete. |
| `proposal_views` (new) | `tool_call_id`, `user_id` (key together), `viewed_at`. API role: read, insert. |
| `notification_settings` (new) | One row: `app_url` (optional), `updated_at`. API role: read, update. |

**HTTP.**

| Route | Who | Does |
|---|---|---|
| `GET /api/proposals` | as today | Items gain `reader`, `expires_at`, `session_person`; new filter `waiting`. |
| `POST /api/proposals/{id}/viewed` | a reader of the proposal | 204. Records `approval.viewed` the first time, while the proposal waits. 404 when the person may not read it. |
| `GET`, `PUT /api/notifications/app-address` | Owner | Reads and sets the App address: `http` or `https`, host and optional port, no path. `PUT` records `notification.app_address_changed`. |
| `GET`/`PUT /api/notifications/email`, `/api/notification-channels…` | Owner | Bodies and answers gain `proposal_notices`; the change shows in the existing audit events. |

**Inbox socket.** `WS /api/ws/approvals`. Server to browser only: `{"type": "inbox", "count": 2, "stamp": "9f2c…"}`.
It closes with 4401 when the session ends.

**Valkey.** Channel `megooitadmin:approvals:live`, message `{"v": 1, "type": "changed"}`.

**Audit.** `approval.viewed`: actor the person, target `proposal/<id>`, the proposal's risk class, context
`agent_session_id`, `tool_call_id`, `server_group_id`, and `result_detail` `{"may_approve": bool, "own_session": bool}`.

**Proposal notice** (texts as in the mockup's "Notice texts" view).

- Chat: `Proposal waiting: Destructive, 2 steps on db-01, db-02 (Production), for Sara Ali. Expires 14:32 UTC. <link>`
- Email: subject `[Destructive] Proposal waiting: db-01, db-02 (Production)`; a plain body with Risk class, Servers,
  Steps, For, Expires and Open.
- Generic JSON: `{"version": 1, "event": "proposal_waiting", "text", "proposal": {"id", "risk_class", "step_count",
  "servers", "group", "for", "expires_at", "url"}}`.
- The link is `<app address>/approvals?proposal=<id>`; without an App address the link and `url` are left out.

**Compose.** `VALKEY_URL` on the `gateway` service.

## Error handling and edge cases

- **A hint is lost, or Valkey is down.** The socket reads on its 15-second tick. A gateway without `VALKEY_URL`
  publishes nothing and works as before.
- **A proposal lapses.** The socket wakes at the expiry and sends the lower number; the list hides the row; an open
  card shows "Expired" by its own timer. The row returns under History once the sweeper ran.
- **Grants change, or the session ends.** The 30-second recheck recomputes the number, or closes with 4401.
- **Someone else decides the selected proposal.** The stamp changes, the pane reads the proposal again and the card
  shows the new state; it stays selected though it left the Waiting list.
- **A link to a proposal the person may not read, or that does not exist.** The pane says "This proposal does not
  exist, or you may not read it." A link to a decided proposal opens it under History.
- **Viewed.** A proposal that no longer waits, or has lapsed, records nothing and answers 204. A repeat answers 204.
  A failed post is not remembered by the browser, so the next time the card shows it is sent again. A card in a hidden
  tab is not reported until the tab shows.
- **Notices.** No matching channel: the proposal is marked and nothing is queued. The proposal's servers were removed:
  no notice. The proposal no longer waits when a delivery is due: a delivery that already failed a try becomes failed
  with its last error; one never tried is deleted. No recipient is left for an email: the delivery is deleted. The vault
  door does not answer: a failed try, retried, as for alerts. An edited command or a first of two approvals sends no
  second notice.
- **After the upgrade** every Proposals setting is Off: nothing is sent until the Owner chooses.
- **The link in a notice** only opens a page behind the sign-in. Opening it decides nothing; a mail scanner that
  follows it changes nothing and records no view.

## Testing

Test-first, as the repository does.

- **Proposals read** (`backend/tests/approvals/`): the new summary fields for each kind of reader; the `waiting`
  filter; `inbox_state` for the Owner, an Admin, an Operator and an Auditor, with an own-session proposal, a first of
  two approvals, a lapsed proposal and a removed server.
- **Inbox socket**: the state on connect; a new state after a hint, after a tick without Valkey, and at an expiry;
  nothing sent when another group's proposal changes; the recheck and 4401. Pinned in `test_socket_coverage.py`.
- **Publishers**: approve, edit, reject, the sweeper and the gateway each publish after their commit, and a failed
  publish fails nothing (`tests/approvals/`, `tests/gateway/`).
- **Viewed**: one event for the first view while waiting, none for a repeat, after a decision, when lapsed or when not
  readable; the event's fields; two posts at once record one event. The route's entry in `EXEMPT`.
- **Notices** (`backend/tests/notify/`, with the local HTTP and SMTP sinks and the injected clock): the four settings
  against the three risk classes; recipients (approvers only, no extra addresses, the own-session rule, disabled
  accounts); one notice per proposal with two senders; no notice after an edit or a first approval; the drop rule; the
  texts with and without an App address. **A leak test** plants a marked command, file path and reason in a proposal
  and fails if any of them is in an email, a chat text or a JSON body.
- **Settings API**: `proposal_notices` on email and channels with its audit change; the App address route, its
  checks and its event.
- **Migration**: up, down, up, with alert deliveries present.
- **Frontend** (Vitest, React Testing Library, the fake WebSocket): the socket and provider; the sidebar number, its
  label and the collapsed dot; the page's tabs, filters, address and empty texts; the list's row texts; the pane's
  decisions, re-reads and "Open the chat"; the card's view report with a stubbed IntersectionObserver; the settings
  page and both dialogs.
- **Suites**: `make test-security`, the full backend and frontend suites on the plan's last step.

## Risks

- **A stale number.** A lost hint leaves the number wrong for up to 15 seconds. A report of a number that does not
  match the list would show it.
- **The gateway on Valkey.** With `VALKEY_URL` the gateway could publish on any channel, including a chat's partial
  reply. It is part of the security core and sandboxes cannot reach Valkey, but it is one more thing the gateway can
  touch. A forged hint only causes a read.
- **Load from hints.** Each hint makes every open tab's socket run one small read. A busy day with many tabs would
  show as database load from `inbox_state`.
- **A view is the browser's word.** A changed client can skip or fake it. The audit shows an approval without a view.
- **A wrong App address** gives links that do not open. The Owner sees it on the first notice.
- **Notices name servers, a group and a person** in rooms that people outside the group may read, as alerts already do.
- **Clocks.** The list hides lapsed rows by the browser's clock; a clock that is off hides a row early or late for a
  moment, as the card's own "Expired" already may.

## Deferred

- **Microsoft Teams** as a kind of channel. Reopens when a team that works in Teams asks.
- **A notice for a decision, an expiry or "a second approver is needed".** Reopens if approvers miss them.
- **A channel per group.** Channels are platform-wide. Reopens when a team wants a room per group.
- **A hint for the chat's session socket on each decision** (deferred in MITA-49). The publishers now exist; reopens
  if the wait in the chat is felt.
- **The API calling a lapsed proposal expired** before the sweeper ran. Reopens if the 30-second gap confuses.
- **The Audit page's "who saw it"** and the highlight for an approval given within seconds read `approval.viewed`;
  they come with the Audit page.
- **Approvals in the global search** (PRD §3.11) and **the playbook's name on a proposal** (PRD §8.3) come with
  their phases.

## Open threads

- The PRD still shows §17.2's channel question unticked, and §8.6 does not say what a notice contains or that existing
  channels start Off. The PRD should be revised.
- The mockup was drawn without a test run and accepted as shown; the build follows this text where the two differ.

## Out of scope

Microsoft Teams; notices for decisions and expiries; per-group channels; per-person notice preferences; the Audit
page and its views; the global search; playbooks and scheduled runs; any change to who may read, approve or reject a
proposal; any change to the approval card's content.
