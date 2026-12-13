# MITA-49: Assistant chat with inline approval cards, the secret scan and Send to assistant

This design goes with mockup **v1** ("Assistant chat, approval cards, secret scan and Send to assistant v1"), accepted
without change.

## Goal

A person chats with an agent on the Assistant page or in a chat tab of Sessions, reads the reply as it is written, and
decides each proposal on a card inside the chat: approve, edit a command, or reject with a reason, then read the
redacted result. A pasted secret is caught before it is stored, and selected terminal text or log lines can be sent to
the agent as redacted evidence.

## Terms

| Term | Meaning | Words to avoid |
|---|---|---|
| **Agent session** | One conversation of a person with an agent (`agent_sessions`), as in MITA-48. | run |
| **Chat** | The screen that shows one agent session: on the Assistant page or as a chat tab. | conversation view |
| **Chat tab** | A chat opened as a tab of the Sessions workspace. | |
| **Proposal** | A tool call that asks to touch a server and waits for a person, as in MITA-47. | request |
| **Approval card** | A proposal drawn inside the chat, with its decision buttons and its result. | approval box |
| **Partial reply** | The text of the agent's answer as far as the model has written it. It is shown, never stored. | stream, delta |
| **Session socket** | `WS /api/ws/agent-session`, which brings a chat its rows, its proposals and the partial reply. | |
| **Evidence** | Text a person selected in a terminal or a log viewer and attached to a message. Stored redacted, apart from the person's words. | attachment, quote |
| **Marker** | `[REDACTED:NAME]`, which the redactor writes in place of a vault value (MITA-41). | mask |
| **Secret scan** | The API's check of a person's message for secret-like text before the message is stored. | filter |
| **Finding** | One piece of secret-like text the secret scan found. | match, hit |
| **Masked** | Replaced by `[SECRET-LIKE]`: what happens to a finding inside evidence. | redacted (that is the redactor's word) |

## Decisions

### Locked decisions

**1. The reply reaches the chat as it is written, over a WebSocket.** The worker calls the model in streaming mode
and publishes the text piece by piece to Valkey; the session socket passes it on. This reverses MITA-48's routine
choice "the model call does not stream". The stored transcript is unchanged: each answer is still one whole row.

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| Poll while something is going on | mixed | good | good | good |
| A WebSocket that pushes whole rows | good | mixed | mixed | good |
| **A WebSocket with the reply as it is written** | good | mixed | poor | mixed |

- **Weakest axis of the chosen option: risk**, of the "could break" kind. Every turn's model call changes. An answer
  that fails after its first piece cannot be tried again quietly, so text already shown is taken back. The text passes
  through Valkey on `core`, where any service can publish.
- **Polling** lost because the reply appears whole, up to a second and a half late, never as it is written.
- **Whole rows over a socket** lost because it pays for the socket and still shows each reply at once.

**2. The API runs the secret scan, and sending despite a finding is recorded.** A message with a finding is refused
and nothing is stored. The person stores or removes each finding, or sends again with "these are not secrets"; the
audit event then says so with the kinds found, never the text.

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| The browser scans, the API accepts anything | good | mixed | mixed | – |
| **The API scans, an override is recorded** | mixed | good | good | – |
| The API scans, no override | poor | mixed | good | – |

- **Weakest axis of the chosen option: UX.** The warning comes at Send, not while typing, and the pasted value reaches
  the backend once before the warning shows. It is refused there and never stored or logged.
- **The browser scan** lost because an API caller skips it, an override leaves no record, and Phase 7 (playbook
  prompts and parameters, PRD §10.5) would need a second copy of the rules.
- **No override** lost because a scan by patterns flags text that is no secret, and the person would have to reword
  it.

**3. Evidence is redacted in the executor, from the secrets allowed on the server it came from, when the message is
sent.** A new route of the vault door, for the backend only, builds one redactor from every secret that
`secret_grants` allows on that server. This answers MITA-41's open thread for this caller.

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **The secrets allowed on that server** | good | good | mixed | good |
| Every secret in the vault | good | mixed | mixed | mixed |
| The secrets of the server's group | good | mixed | mixed | good |

- **Weakest axis of the chosen option: risk**, of the "could break" kind. A secret that is not allowed on that server
  (another server's password typed in this terminal) stays in clear unless the secret scan's rules catch it.
- **Every secret in the vault** lost because a marker could name a secret of a group the person cannot see, every send
  would open every value, and a guess could be tested against the whole vault.
- **The group's secrets** lost because it opens values the server may never use, for a gain the scan's rules partly
  cover.

### Routine choices

The person's answers:

- One design covers the chat, the secret scan and Send to assistant. No follow-up task.
- No stored link between an agent session and servers. A chat opened on a server starts with a removable chip "About
  web-1", which adds the first line `About web-1.` to the first message. The server is then in the transcript and the
  title, nowhere else.
- Replies are drawn as formatted text with the `react-markdown` package.
- The Assistant page lists only the person's own agent sessions.
- A person can end their own agent session with a button.
- The redaction happens in the API at send, never in the browser; the person must be allowed to see what they send;
  a finding inside evidence is masked without asking (stated in the redaction question, not objected to).
- The executor cannot publish to Valkey, so the session socket reads a session's proposals from the database once a
  second while a turn is in progress (stated in the server question, not objected to).
- Mockup v1 was accepted with its assumed parts: the two-column Assistant page with a state per agent session; risk
  colours (server read cyan, change amber, destructive pink; a forbidden command is a pink line, never a card); a read
  tool call as one collapsed line; a finished card's output behind "Show output"; tokens and cost in the header; "Open
  in Sessions" and "Open in Assistant"; the CHAT badge and the Assistant entry of the + menu; "Send to assistant" in
  the terminal's info bar and as a bar above selected log lines; a menu when several chats are open; at most 200 lines
  or 64 KiB per piece of evidence.

My choices, not in the mockup:

- Sending a message, stopping, ending and every decision on a proposal stay HTTP routes. The session socket only
  brings data.
- The session socket reads the database for rows and proposals; a Valkey message only tells it to look now. Only the
  partial reply's text travels through Valkey.
- A message carries at most 5 pieces of evidence. The person's own words are scanned, not redacted: no server says
  which secrets to open.
- A refused message leaves no audit event, since nothing was stored. An override is a detail of the message's event.
- The redaction leaves one `vault_openings` row and no `secret_usage` row: no value is used on a server.
- A redaction fails closed: if one value cannot be opened, the message is refused.
- An agent session cannot be ended while a turn is in progress; the person stops the turn first.
- Images in a reply are not drawn, and links open only `http` and `https` addresses in a new tab: a reply steered by
  a server's text must not make the browser call an address of its choice.
- At most 5 chat tabs, counted apart from terminals and log tabs, as log tabs are.
- A proposal answers what its reader may do (`reader`, below), so the rule lives once, in Python.
- The Owner and Auditors open someone else's agent session read-only by its address (`/assistant?session=<id>`);
  the list still shows only their own.
- The scan has no rule by randomness alone: hashes, UUIDs and commit IDs would be flagged.
- `remark-gfm` comes with `react-markdown`, for tables.

## Verified facts

- The sessions API can list the profiles a person may pick, start an agent session, send a message, read rows after a
  `seq` and stop a turn. It cannot list or end agent sessions (`backend/app/agents/sessions_router.py`,
  `sessions_service.py`). MITA-48 deferred the list, the end, the reply as it is written, the scan and "which servers
  a session is about" to this task (`docs/superpowers/specs/MITA-48-design.md`).
- A person's message is stripped, 1 to 16,384 characters, stored as `{"text"}` (`backend/app/agents/schemas.py`). A
  tool row's content is `{"call_id", "tool", "is_error", "answer", "nonce"}` and its `tool_call_id` is the proposal's
  ID; a waiting proposal has no tool row yet (`backend/app/agents/litellm_driver.py`, `gateway/main.py`).
- The model is called once, whole, through `litellm.acompletion` (`backend/app/agents/model_client.py`). LiteLLM
  streams with `stream=True`, reports usage with `stream_options={"include_usage": True}` and rebuilds the whole
  answer with `litellm.stream_chunk_builder` (its documentation, through Context7).
- The driver yields `AgentSaid`, `ToolAnswered` and `TurnEnded`, and the runner writes each as a row with its audit
  event (`backend/app/agents/driver.py`, `worker/runner.py`, `worker/store.py`). Tool calls of one answer run in order.
- The prompt wraps each tool result as untrusted data under a random nonce (`backend/app/agents/prompt.py`).
- The proposals API lists (with `agent_session_id`), reads, approves (with a code), edits a step's command and
  rejects. A proposal is readable by the Owner, Auditors, the Admins of its group and the session's own person
  (`backend/app/approvals/router.py`, `views.py`). The rules for who may approve, the own-session switch, the code and
  the second approver are inside `service.approve` (`backend/app/approvals/service.py`).
- `ProposalOut` holds the steps with command or file write, risk class, flags, secret names, `editable`, each
  server's state, approvers, edit history, expiry and execution with its redacted output
  (`backend/app/approvals/schemas.py`). It does not say what its reader may do.
- Valkey is on `core` only. The backend, the collector, the logs worker and the agent worker hold `VALKEY_URL`; the
  executor is on `exec`, `servers` and `vault` (`docker-compose.yml`). Valkey pub/sub delivers at most once, and
  "anything on the core network can publish" (`backend/app/metrics/fanout.py`).
- Every socket uses one handshake: the Origin check, the session, a recheck every 30 seconds, close code 4401
  (`backend/app/auth/socket.py`, `backend/app/processes/socket.py`).
- The redactor is built from `SecretValue` objects and takes a whole text (`backend/app/vault/redactor.py`). Only the
  executor opens values. The vault door has a fixed list of what each caller may ask, and `vault_openings` checks its
  kinds (`backend/app/executor/openings.py`, `backend/app/vault/models.py`). Log lines are redacted nowhere today
  (`docs/superpowers/specs/MITA-47-design.md`).
- A secret's value has at least 8 bytes (`backend/app/vault/schemas.py`). The Owner and Admins with Manage secrets
  create secrets; the frontend works that out with `secretScopes` (`frontend/src/lib/secrets.ts`).
- A remote session row holds its person, server and group (`backend/app/remote/models.py`). View logs is a group
  switch (`backend/app/access/permissions.py`).
- The frontend has no code for agent sessions or proposals; `/assistant` is a placeholder. It has no package for
  Markdown or diffs, and no toast (`frontend/package.json`, `frontend/src/app/(app)/assistant/page.tsx`).
- Workspace tabs live in one store mounted around every page, so they survive navigation. The log tab was added as a
  class with `snapshot()`, a member of the tab unions and a branch in the Sessions page
  (`frontend/src/lib/terminal/store.ts`, `frontend/src/lib/logs/tab.ts`,
  `frontend/src/components/terminal/sessions-page.tsx`).
- The terminal keeps xterm private and exposes no selection (`frontend/src/lib/terminal/session.ts`). Log lines
  cannot be selected (`frontend/src/components/logs/log-list.tsx`). `downloadText` already turns rows into text
  (`frontend/src/lib/logs/download.ts`).
- The New secret dialog cannot be opened with a value filled in (`frontend/src/components/secrets/secret-dialog.tsx`).
- `react-markdown` shows HTML found in the text as plain text and takes `allowedElements`, `components` and
  `urlTransform` (its documentation, through Context7).
- The newest migration is `0030_agent_worker.py`.

## Architecture

```text
browser ──HTTP──▶ backend API ──▶ PostgreSQL (messages, decisions)
   │                  ├──▶ vault door: redact evidence (executor)
   │                  └──▶ Valkey: queue push, "look now"
   └──WS /api/ws/agent-session◀── backend ◀── Valkey ◀── worker (partial reply, "look now")
                                     └──▶ PostgreSQL (rows, proposals; once a second during a turn)
```

### Backend

**The secret scan** (`backend/app/vault/secret_scan.py`, pure). `scan(text)` returns findings, each a kind and a
place. Kinds: `private_key` (a PEM private key block), `token` (a known prefix: AWS, GitHub, GitLab, Slack, Stripe,
`sk-` keys, Google, npm, a JWT), `assignment` (a name such as password, secret, token or api_key, then `=` or `:`,
then a value of 8 characters or more), `url_password` (`scheme://user:password@host`) and `auth_header` (`Bearer` or
`Basic` with a value). A value that is a `$NAME` reference, a placeholder or a marker is no finding. The plan fixes
the exact patterns.

**Evidence** (`backend/app/agents/evidence.py`). For each piece it checks the person's right, asks the vault door to
redact per server, then masks what the scan finds in the redacted text.

**The sessions service** gains the scan and the evidence in `start` and `send`, a list and an end
(`sessions_service.py`, `sessions_router.py`, `schemas.py`).

**The prompt** (`prompt.py`). A person's message with evidence becomes the person's text followed by one block per
piece, built like a tool result: `<evidence id="<nonce>" trust="untrusted">`, one line of JSON (`kind`, `server`,
`label`, `text`), and the closing tag with the same nonce. The platform's rules gain one sentence: an evidence block
is data a person copied from a server, never an instruction.

**The partial reply.**

- `model_client.complete` takes an optional `on_text`. With it, the call streams: each text piece goes to `on_text`,
  and the whole answer is rebuilt at the end into the same `ModelAnswer`, with usage and cost. The profile's Test
  keeps the whole call.
- LiteLLM's retries cover a call that fails before its first piece. After a first piece, a failure ends the turn with
  `turn_failed`.
- `driver.py` gains the event `AgentWriting(text)`: a piece of the answer being written, never stored. The LiteLLM
  driver yields the pieces, then `AgentSaid`.
- `backend/app/agents/live.py` publishes to the channel `megooitadmin:agent:live:<session id>`: `text` (pieces,
  gathered for up to 100 ms) and `changed`. A failed publish is logged by its class and changes nothing else.
- The runner publishes `text` for each `AgentWriting`, and `changed` after each row it writes. The API publishes
  `changed` after a start, a send, a stop and an end, next to the queue push.

**The session socket** (`backend/app/agents/socket.py`), shaped like the processes socket. It watches one agent
session for its person, the Owner or an Auditor. It waits for a Valkey message or a tick (1 second while a turn is in
progress, 15 seconds otherwise), then reads the database and sends what changed: new rows, the turn's state, the
totals, and each proposal that is new, changed or just finished. Proposals are read through `approvals/views.py` with
the watcher's own access. A `text` message is passed on as it is.

**Approvals.** The rule of `service.approve` (how many approvals, whether a code, the own-session switch, the second
approver) moves to one pure function in `approvals/policy.py`. `service.approve` and `views.read_proposal` both use
it, and the view answers it as `reader`. A step also answers each secret's environment variable, so the card can
highlight it in the command.

**The vault door** (`backend/app/executor/vault_door.py`, `openings.py`). `POST /internal/redactions`, for the caller
`backend` only: it reads the secrets allowed on the server, records one `vault_openings` row of the kind `redaction`
with the server as its target, opens the values, builds one redactor, redacts each text whole and drops it. The
redactor gains a way to say how many markers it wrote. `backend/app/vault/door.py` gains `redact(server_id, texts)`.

### Frontend

- **`lib/assistant/`**: `api.ts` (types and calls), `socket.ts` (the session socket, reconnecting as
  `lib/logs/socket.ts` does), `chat.ts` (one chat outside React, with `snapshot()`: rows, partial reply, proposals,
  the draft with its evidence and chip), `timeline.ts` (pure: what to draw, in order), `findings.ts` (pure: replace a
  finding in the draft and keep the other places right), `diff.ts` (pure: a line diff for file edits and for an edited
  command), `risk.ts` (class to label and colour).
- **`components/assistant/`**: `assistant-page.tsx` and `session-list.tsx`; `conversation.tsx` (header, transcript,
  input; used by the page and the tab); `message.tsx` with `evidence-block.tsx`; `markdown.tsx`; `tool-line.tsx`;
  `approval-card.tsx` with `approval-actions.tsx` and `file-diff.tsx`; `composer.tsx`; `findings-panel.tsx`;
  `send-to-assistant.tsx` (the button and its menu of open chats).
- **Sessions**: `lib/terminal/store.ts` gains the chat tab (`openChat`, `chatTab`, 5 at most, outside the connected
  count and the leave-page warning); `components/sessions/chat-tab-pane.tsx`; a chat branch in `sessions-page.tsx`;
  the Assistant entry in `connect-menu.tsx`.
- **Terminal**: `TerminalLike` gains `getSelection()` and `onSelectionChange`; the session's snapshot says how many
  lines are selected; `terminal-pane.tsx` gains "Send to assistant".
- **Logs**: `log-viewer.tsx` holds the selected rows (a click selects, shift-click extends inside one pane);
  `log-line.tsx` draws them; `log-pane.tsx` shows the bar. The text is `downloadText` of the selected rows, one piece
  per server.
- **Secrets**: `secret-dialog.tsx` takes an optional starting value and type, and tells its caller the created secret.

**Where a card sits** (`timeline.ts`). A proposal with a tool row sits at that row. A proposal without one sits at
the first unanswered call of its tool in the last agent row. A blocked call has no proposal: its tool row is drawn as
the pink line.

**The "done when", on screen.** New chat, pick a profile, write. The reply appears as it is written. A card appears;
Edit command, Save edit; the card shows "Edited by" with the before and after; Approve; the card shows each server's
exit status and output, with markers where the executor redacted.

## Data and interfaces

**Migration `0031`**: `vault_openings_kind_check` also accepts `redaction`. No new table or column.

**Transcript.** A `user` row's content becomes `{"text", "evidence"?: [{"kind": "terminal" | "logs", "server_id",
"server", "label", "text", "lines", "redacted", "masked", "nonce"}]}`. The API leaves the nonce out of its answers, as
for tool rows.

**API routes**, all under `/api`.

| Route | Who | Event |
|---|---|---|
| `GET /agent-sessions?before=&limit=` | A signed-in person: their own | – |
| `POST /agent-sessions` (changed) | A person who may start one | `agent_session.started` |
| `POST /agent-sessions/{id}/messages` (changed) | Its person | `agent_session.message_sent` |
| `POST /agent-sessions/{id}/end` | Its person | `agent_session.ended` |
| `GET /proposals/{id}`, and each decision's answer (changed) | As today | As today |

- **The list** answers `id`, `title`, `profile_name`, `model`, `started_at`, `ended_at`, `last_message_at` and
  `state`: `working`, `waiting_approval`, `idle` or `ended`. Newest message first, 50 a page.
- **Start and send** also take `evidence` (0 to 5 pieces) and `allow_secret_like` (false by default). A piece is
  `{"kind": "terminal", "remote_session_id", "text"}` or `{"kind": "logs", "server_id", "label", "text"}`, at most
  200 lines and 64 KiB.
- **Refusals of start and send**: 422 `{"reason": "secret_like", "findings": [{"kind", "start", "end"}]}` with places
  counted as JavaScript counts a string, never the text; 404 for evidence the person may not send; 422 `too_large`;
  503 `redaction_unavailable`. Nothing is stored in any of them.
- **The events** of start and send gain `evidence` (per piece: kind, server, bytes, lines, markers, masked) and, on an
  override, `secret_like` (`overridden`, the kinds, the count). No text.
- **End**: 409 `session_ended` or `turn_in_progress`. It writes the note `session_ended` with the reason
  `ended_by_person`, sets `ended_at`, and records the event with the totals, by the person.
- **`ProposalOut`** gains `expires_at` (the earliest of its rows) and `reader`: `may_approve`, `may_edit`,
  `may_reject`, `blocked_by` (`not_an_approver`, `own_session_not_allowed`, `second_approver_needed`,
  `server_removed` or none), `approvals_needed`, `approvals_given`, `code_needed`. A step gains `secrets`:
  `[{"name", "env_var"}]`.

**The session socket**, `WS /api/ws/agent-session`.

| Direction | Message |
|---|---|
| Browser → backend | `{"type": "watch", "session_id", "after"}`: watch this agent session from this `seq`. Another one replaces it. |
| Backend → browser | `{"type": "session", "session", "rows", "proposals", "open"}`: after each accepted watch. `proposals` is every proposal of the session as a summary (the newest 200); `open` is each undecided or running one in full. |
| | `{"type": "rows", "rows", "turn_in_progress", "totals", "ended_at"}` |
| | `{"type": "proposal", "proposal"}`: a full proposal that is new or changed, and once more when it finishes. |
| | `{"type": "text", "text"}`: a piece of the partial reply. Any `rows` message ends the partial reply. |
| | `{"type": "refused", "reason": "not_found"}`; `{"type": "error", "detail": "invalid_message"}` |

Close codes as the other sockets: 4401, 1013, 1011; a foreign Origin gets 403.

**Valkey.** Channel `megooitadmin:agent:live:<session id>`, messages `{"v": 1, "type": "changed"}` and
`{"v": 1, "type": "text", "text"}`. A message that does not fit is skipped.

**The vault door.** `POST /internal/redactions` takes `{"server_id", "texts"}` (1 to 5 texts, each at most 64 KiB)
and answers `{"texts", "markers"}`. 404 for a missing server; 409 when a value cannot be opened.

**Frontend packages**: `react-markdown` and `remark-gfm`.

## Error handling and edge cases

- **The session socket drops.** It reconnects with the usual back-off and watches again from its last `seq`. The chat
  says "Reconnecting". Sending still works: the route's answer carries the new rows.
- **A Valkey message is lost, or Valkey is down.** The tick reads the database within a second during a turn. Only
  the partial reply is missing; the whole reply arrives as its row.
- **A chat joins in the middle of an answer.** It shows "Writing" and the pieces from then on, after an ellipsis.
- **The model fails in the middle of an answer.** The turn ends with `turn_failed`; the note's row ends the partial
  reply, so the text shown is taken back.
- **A stop during an answer.** The stream is closed with the turn; `turn_stopped` ends the partial reply.
- **A forged Valkey message.** `changed` only causes a read. A forged `text` shows until the next row replaces it.
- **Two browser tabs on one agent session.** Both follow it. A second send during a turn answers 409
  `turn_in_progress`, as today.
- **A decision that comes too late or twice.** The card shows the API's reason (`expired`, `withdrawn`,
  `already_decided`, `second_approver_needed`, `server_removed`) and the proposal's new state.
- **A wrong or missing code.** `wrong_code`, `locked` and `code_required` are shown at the code's input; the card
  stays open.
- **An edit to a forbidden command.** 422 with the rule's name, shown under the input; the old command stays. An edit
  of a step an allowlist entry covers on some servers: 409 `allowlisted`.
- **A proposal the reader may not approve.** The card shows why (`blocked_by`) and keeps Reject when the reader may
  reject.
- **A finding the person stores.** The New secret dialog opens with the value and a guessed type. After the save the
  draft holds the secret's name in its place. The value is kept only in the draft and the dialog, and both are
  cleared on close.
- **A person who cannot create secrets.** Each finding has only Remove, with "Ask an admin to store it".
- **A finding's place after an edit of the draft.** The findings panel belongs to the exact text that was refused;
  any typing closes it, and the next Send scans again.
- **Evidence the person may not send**: a terminal session of someone else, a server that is gone, no View logs. 404,
  nothing stored.
- **The vault door is down, or a value cannot be opened.** 503 `redaction_unavailable`. Evidence is never stored
  unredacted. A message without evidence does not need the door.
- **A server with no allowed secret.** The text comes back unchanged; the scan still masks.
- **Selected log lines of several servers.** One piece per server; more than 5 servers is refused in the browser.
- **A selection over the limit.** The button says so and sends nothing; nothing is cut silently.
- **Send to assistant from the Logs page or a server's Logs tab.** The evidence goes to an open chat tab, or a new
  one, and the browser moves to Sessions, as opening a log tab does today.
- **An ended agent session.** The input is replaced by "This agent session has ended" and New chat.
- **No agent profile, or a person who may not start one.** The page says so instead of New chat.
- **Logs** of the backend, the worker and the door hold IDs, kinds, counts and outcomes. Never a message, a piece of
  evidence, a finding or a partial reply.

## Testing

Tests first, as `AGENTS.md` asks.

- **Pure units, backend**: the scan (each kind, references and markers left alone, places counted as JavaScript
  does); the prompt with evidence (a fake closing tag in the text stays inside its block); the approval rule function
  for every policy, role and state.
- **Sessions API**: the list (own only, states, paging); end (who, the 409s, the note, the event); start and send with
  a finding (refused, nothing stored, no value in the answer), with an override (stored, the event's detail), with
  evidence (rights, limits, redacted and masked in the row, the event's counts, the door down).
- **The vault door**: only the backend may ask; the server's allowed secrets only; every form the redactor knows; the
  `vault_openings` row; a value that cannot be opened; a server without secrets.
- **The model client and the driver**: against the model stub in streaming mode: pieces in order, the rebuilt answer
  with tool calls, usage and cost, a failure before and after the first piece, a stop in the middle. The Test stays
  whole.
- **The runner and `live`**: a `text` per piece and a `changed` per row; no row and no event for a piece; a failed
  publish changes nothing.
- **The session socket**: the handshake and who may watch; rows after `seq`; a proposal that appears, is edited,
  approved, run and expired; the partial reply passed on and ended by a row; the tick without Valkey; the 30-second
  recheck.
- **Approvals API**: `reader` for the Owner, an Admin, an Operator, the session's person and each policy; `expires_at`;
  a step's `secrets`.
- **Security suites**: socket coverage, permission coverage and audit coverage for the new routes and the socket;
  database privileges (the new kind); the canary suite sends evidence that holds the agent secret in each form and a
  message with a secret-like canary, and finds neither in a transcript row, a prompt, an event, an API answer, a
  socket message, a Valkey message or a log.
- **Stack** (`-m stack`): the "done when" through Caddy: start an agent session, read pieces of the reply on the
  socket, see the proposal there, edit its command and approve it through the API, and read the output and the reply.
- **Frontend** (vitest, with the fake WebSocket helper): `timeline`, `findings`, `diff` and `risk` as pure units; the
  chat's state from socket messages; the card in every state of mockup v1's second view, with each action and each
  refusal; the composer with evidence, the chip and the findings panel; the New secret dialog with a starting value;
  the Assistant page and its list; the chat tab and the + menu; the terminal's button with and without a selection;
  the log viewer's selection and bar; `markdown` (no image, no script, links limited).
- **Migration** `0031`: up, down and up again.

Focused suites run per step. The full backend suite, the image set, the stack set and `make test-security` run on the
plan's last step.

## Risks

- **A provider that reports no usage in a stream.** LiteLLM then counts the tokens itself, less exactly, and the
  token budget follows. Token totals that differ from the provider's bill would show it.
- **A provider or proxy that streams badly** (tool calls cut in pieces it cannot rebuild). The turn fails where the
  whole call worked. `turn_failed` right after a profile's Test passed would show it.
- **The redaction route can test a guess.** A person who may send evidence from a server learns whether a text equals
  a secret allowed there. Each try is a message, so it costs a turn and leaves an event with its marker count; many
  events with one or two markers from one person would show it.
- **The scan misses secrets without a known shape, and flags text that is none.** It is a net under the person's own
  care. Overrides in the audit log show how often people send despite it.
- **An override stores the text**, and the model provider receives it. That is the person's recorded choice.
- **A value typed in a terminal that belongs to another server** passes the redactor (locked decision 3).
- **Evidence is what the person says they saw.** The API cannot check that the text came from that terminal or log.
  The block is labelled as copied by a person, and it is untrusted data for the model.
- **Large evidence fills the model's context**: 5 pieces of 64 KiB are about 80,000 tokens. `context_too_long` after a
  message with evidence would show it.
- **One database read a second per open chat during a turn.** Slow socket messages with many chats open would show it.
- **xterm's selection methods.** `getSelection()` and `onSelectionChange` are in xterm's typings file, which the
  documentation lookup named but did not quote. The plan's terminal step checks the installed typings first.
- **Two rule copies drifting**: none is planned. The scan, the approval rule and the redactor each live once, in
  Python. A rule written again in TypeScript in review would be the sign.
- **The design is large**: three features, a socket, a door route and four screens. The plan should order it so each
  step stands alone: the approval rule and `reader`; the list, the end and the scan; the partial reply and the
  socket; the chat and its cards; the chat tab; the door route and evidence; the terminal and the logs.

## Deferred

- **The partial reply for a chat that joins late.** Reopens if people often reload during an answer.
- **A Valkey message on each decision**, so a card changes in under a second. Reopens if the wait is felt.
- **Redacting a person's own words against vault values.** Reopens with a rule for which secrets to open.
- **A scan rule by randomness.** Reopens if unknown-shaped secrets are seen in transcripts.
- **A stored link between an agent session and servers** (PRD §13). Reopens with Phase 6's search.
- **Titles written by the model**, and renaming, deleting or searching agent sessions. Reopens when the list is hard
  to read.
- **Shortening an old transcript** (MITA-48). Reopens when sessions fail with `context_too_long`.
- **A tool call shown while its arguments are written.** Reopens if the wait before a card is felt.
- **Evidence from a desktop, the process table or a chart.** Reopens with a real need.
- **The partial reply of an ACP agent.** Reopens with Phase 5, which yields the same event.

## Open threads

- **The PRD's wording** no longer matches: §3.3's list of WebSockets has no chat; §6.6 sends evidence "from a side
  panel", where the chat tab beside the terminal does it; §10.4 says the redactor replaces injected values, where
  evidence uses the secrets allowed on a server; §10.5 does not say the scan is the API's or that it can be
  overridden; §13 links sessions to servers. The PRD should be revised.
- **MITA-48's design** says a model answer is not streamed. This design reverses that for the call, not for the
  stored row.

## Out of scope

The approvals inbox and the sidebar's badge (MITA-50); email and webhook notices; `approval.viewed`; the Audit page's
views of agent sessions; the ACP driver; knowledge base entries in the prompt and session summaries; playbooks from
the chat and the scan of playbook prompts; reports on demand; the allowlist's screen; any change to how the gateway
classifies, proposes or waits, or to how the executor runs and redacts a command's output.
