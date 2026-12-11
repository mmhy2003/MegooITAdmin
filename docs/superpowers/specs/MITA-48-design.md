# MITA-48: AgentDriver interface, LiteLLM agent loop and agent profiles

This design goes with mockup **v1** ("Agent profiles, the group rule and the worker v1").

## Goal

The Owner sets up agent profiles in Settings (model, provider key, instructions, limits) and says per server group which
profiles may work there. A person can then start an agent session through the API, and a new worker service answers
it: it runs the LiteLLM loop, calls the gateway's read tools, proposes commands that wait for a person, and keeps the
transcript with its token cost. There is no chat screen yet: that is the next task.

## Terms

| Term | Meaning | Words to avoid |
|---|---|---|
| **Worker** | The agent worker service, which runs agent sessions. Database role `megooitadmin_agent`. | agent runtime, runner |
| **Agent profile** | How an agent is run: its model, API base, provider key, system instructions and limits. | agent config |
| **Provider key** | The API key the worker sends to a model provider when it runs an agent profile. | model key (that is the decision model's key) |
| **Agent session** | One conversation of a person with an agent (`agent_sessions`). | chat, run |
| **Turn** | Everything the agent does to answer one message of a person: model calls and tool calls, until it replies with no tool call or something stops it. | run, step |
| **Owed turn** | An open agent session whose last message of a person has no turn end after it. | pending job |
| **Turn end** | The transcript row that closes a turn: the agent's reply with no tool call, or a note that the turn failed, was stopped or hit a limit. | |
| **Note** | A transcript row with the role `system` that the platform writes (stop requested, turn failed, limit reached, session ended). | system message |
| **Proposal** | A tool call that asks to touch a server and waits for a person (`run_command`, `read_file`, `write_file`, `read_logs`, `list_processes`), as in MITA-47. | command request |
| **Group rule** | A server group's list of the agent profiles that may work on its servers. | provider policy |
| **Driver** | The code behind the `AgentDriver` interface that runs one turn for one backend. | adapter |

## Decisions

### Locked decisions

**1. The provider key lives on each agent profile.** `agent_profiles` gains an API base and a sealed provider key. The
key is written in the profile's dialog and never shown again, as the decision model's is. The worker opens it through
the vault door as a fifth caller.

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **On each agent profile** | mixed | good | good | – |
| A list of model providers | good | mixed | good | – |
| A secret on the Secrets page | mixed | poor | poor | – |

- **Weakest axis of the chosen option: UX.** Two profiles on the same provider each hold their own copy of the key, so
  a rotation is typed twice.
- **A list of model providers** lost because it adds a second list, its dialogs and a rule for deleting a provider in
  use, for a saving that only shows with many profiles on one provider.
- **A secret on the Secrets page** lost because agents see secret names through `list_secrets` and could propose a
  command that injects the key on a server, and the vault door would hand out Secrets-page values for the first time.

**2. The group rule is part of this design and the gateway enforces it.** Each server group allows every agent profile
or only the ones the Owner ticks. The gateway treats a server of a group that does not allow the session's profile as
a missing one, for every tool and every backend. This is the product's answer to PRD §17.2: a profile's API base makes
a self-hosted model possible, and the group rule keeps a group's data with the profiles the Owner trusts for it.

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **The group rule in this design** | mixed | good | good | – |
| Owner's choice now, the rule as a follow-up | good | good | mixed | – |
| No rule in the product | good | mixed | poor | – |

- **Weakest axis of the chosen option: UX.** The Owner has one more thing to set per group, and an agent that is not
  allowed is told only that the server is missing; the person finds the reason in the blocked tool call's record.
- **The rule as a follow-up** lost because, until it landed, any person who may start an agent session could pick a
  hosted profile for any server they see.
- **No rule** lost because the PRD's own mitigation for server data sent to model providers (§17.1) would have no
  enforcement.

### Routine choices

- The design covers all three parts, with a small sessions API and no screen (the person's answer).
- A person's message reaches the worker through a Valkey list; the worker also scans for owed turns at its start and
  once a minute (the person's answer).
- The transcript is the truth about a turn. There is no status table: a turn is owed, running or ended by what the
  transcript holds.
- The timeout limits one turn and does not count the time a proposal waits for a person; the command limit counts
  proposals in one turn; the token budget counts input and output tokens of the whole agent session, which then ends;
  an agent session with no new message for 24 hours ends (the person's answers).
- The Agent profiles tab comes last; each profile has a Test; only LiteLLM profiles can be made until Phase 5; a new
  profile starts with 600 seconds, 20 commands and 2,000,000 tokens; the group rule's button sits after Approvals,
  for the Owner only (the person's "ok" to mockup v1).
- The code lives in `backend/app/agents/` and runs from the backend's image as the Compose service `agent`
  (`python -m app.agents.worker`). `workers/agents/` keeps its `.gitkeep` (the person's "ok").
- The worker joins `core`, `vault` and `model_egress`. It holds `GATEWAY_SESSION_KEY`, its own vault door token, its
  database URL and `VALKEY_URL`, and nothing else.
- The provider key is passed to LiteLLM with each call (`api_key=`), never put in the worker's environment.
- Every tool result enters the prompt as untrusted data, whichever tool it came from: inventory names and secret
  descriptions are people's text too.
- The transcript keeps a tool's answer as the gateway gave it. The untrusted block is built when the prompt is built,
  with a random id stored beside the answer, so the format can change without touching old rows.
- Token counts and cost are columns on the agent's message, not a table of their own.
- Tool calls of one model answer run one after another, in the order given.
- The worker enforces the three limits. The gateway does not count commands yet (see Deferred).
- One worker runs up to 8 turns at once. A PostgreSQL advisory lock per agent session keeps a second worker, started
  by mistake, from answering the same message.
- A new message is refused while a turn is owed or running (409 `turn_in_progress`).
- Who may start an agent session: the Owner, or a person with a grant in at least one server group. Who may read one:
  its own person, the Owner, an Auditor.
- A new server group, and every existing one, allows every agent profile. A group on "Only these" does not allow a
  new profile until the Owner ticks it.
- The model call does not stream. Each model answer is stored whole.

## Verified facts

- `agent_profiles` has `name`, `backend` (`litellm` or `acp`), `model`, `launch_command`, `system_instructions`,
  `timeout_seconds`, `max_commands`, `token_budget`; no key and no API base. `agent_sessions` keeps the profile's name,
  backend and model as they were at the start. `agent_messages` has `seq` (assigned by the database), `role`
  (`user`, `assistant`, `tool`, `system`), `content` (JSON), `author_id` (only on a `user` row) and `tool_call_id`
  (`backend/app/agents/models.py`).
- Nothing in `backend/app` creates an agent session, a message or a profile; only test helpers do
  (`backend/tests/gateway_helpers.py`, `backend/tests/approvals_helpers.py`). `backend/app/agents/` holds only
  `models.py`.
- Grants of migration 0024: the API has full rights on `agent_profiles`, SELECT and INSERT on `agent_sessions` and
  `agent_messages`, UPDATE of `title` and `ended_at`; the worker's role has SELECT on `agent_profiles` and
  `agent_sessions`, UPDATE of `title` and `ended_at`, SELECT and INSERT on `agent_messages`, and nothing on
  `tool_calls`, `audit_log` or `users` (`backend/migrations/versions/0024_agent_tables.py`,
  `backend/tests/security/test_db_privileges.py`).
- The role `megooitadmin_agent` has no login: "no step here gives it a password until the worker arrives"
  (`backend/app/core/db_roles.py`). `docker-compose.yml` has no worker service, and `workers/agents/` holds only
  `.gitkeep`.
- A session token is `<agent session ID>.<HMAC-SHA-256>` made with `GATEWAY_SESSION_KEY`; `tokens.make()` is "what
  the worker's task will import" (`backend/app/gateway/tokens.py`). Only the gateway holds the key today, and a stack
  test pins that (`backend/tests/test_stack.py`).
- The gateway serves MCP at `POST /mcp` on `gateway-core:8200`: Streamable HTTP, stateless, JSON answers
  (`backend/app/gateway/main.py`). The backend already depends on `mcp>=2,<3` and `litellm>=1.105`
  (`backend/pyproject.toml`); the tests call the gateway with the SDK's `streamable_http_client` and `ClientSession`
  (`backend/tests/gateway_helpers.py`).
- The gateway has nine tools: four read tools that answer at once and five proposals that block until a person
  decides (`backend/app/gateway/tools/__init__.py`). A wait has no timeout of its own: it ends on a decision, an
  expiry, or when the caller goes away (`backend/app/gateway/waiting.py`). A decision time is 15 minutes and moves
  when a person approves or edits (`backend/app/approvals/service.py`).
- A tool's answer is one JSON text. It does not carry the ID of its `tool_calls` row (`backend/app/gateway/main.py`,
  `backend/app/gateway/dispatch.py`).
- Server output reaches the agent as plain JSON fields (`output`, `content`, `lines`, `diff`) with no mark. Only the
  values of the secrets a call named are redacted (`backend/app/executor/output.py`, `backend/app/gateway/tools/`).
  MITA-47 left "labelling server output as untrusted data" to this task (`docs/superpowers/specs/MITA-47-design.md`).
- The gateway checks a server's visibility in three places: `resolve_server()` for every named server, and the
  filters of `list_servers` and `list_secrets` (`backend/app/gateway/tools/servers.py`, `secrets.py`). A hidden
  server answers `server_not_found` and is recorded as blocked (`backend/app/gateway/dispatch.py`). `Identity` holds
  the profile's name and model, not its ID (`backend/app/gateway/identity.py`).
- The gateway's role may read `server_groups` and `agent_sessions`, not `agent_profiles`
  (`backend/migrations/versions/0026_gateway_grants.py`).
- The decision model keeps its sealed key in its own row. The gateway opens it through the vault door, kind
  `model-key`; the door has four callers with a fixed list each, and the executor does not start unless every token
  is set, long enough and different (`backend/app/executor/vault_auth.py`, `backend/app/executor/openings.py`). A
  notification channel's secret is sealed per row and opened by the row's ID.
- Only `backend/app/decision/client.py` imports `litellm`, and a test keeps it out of the collector, the logs worker,
  the executor and the gateway's healthcheck (`backend/tests/decision/test_decision_imports.py`).
- `model_egress` is the only network with a route out to a model, and only the gateway is on it; `vault` holds the
  executor and its four callers. Stack tests pin both (`docker-compose.yml`, `backend/tests/test_stack.py`).
- Valkey carries only pub/sub today; no list is used. It runs with `--appendonly yes`, "so the job queue finds it
  ready" (`docker-compose.yml`). No code uses an advisory lock or LISTEN/NOTIFY.
- Settings is for the Owner only. Its tabs are Users, Server groups, Alert rules, Notifications and Decision model
  (`frontend/src/components/settings/settings-tabs.tsx`). A group's row ends in icon buttons that open one dialog
  each; the Approvals one shows only to the Owner (`frontend/src/components/settings/groups-page.tsx`).
- A route that changes something must declare `audited(...)` and a guard, or the audit-coverage and
  permission-coverage suites fail (`backend/tests/security/`).
- From the PRD (rev 6): §7 names one `AgentDriver` interface and defines no method of it. §7.3 gives the loop.
  §10.5 keeps provider keys in the vault. §12.5 puts runs on a Valkey job queue. §14.3 lists what an agent session
  must leave in the audit log. §17.1 asks that output be labelled as untrusted data. §3.6 puts the worker on `core`
  only and gives it its own build.

## Architecture

```text
person ──▶ backend API ──▶ PostgreSQL (the person's message)
                     └──▶ Valkey list ──▶ worker ──▶ vault door (the profile's provider key)
                                            ├──▶ model provider, over model_egress (LiteLLM)
                                            ├──▶ gateway-core:8200/mcp (tools, with the session token)
                                            └──▶ PostgreSQL (the agent's messages, usage, events)
gateway ──▶ executor ──▶ servers   (unchanged: approved commands only)
```

**Agent profiles** (`backend/app/agents/`: router, schemas, service, actions). Owner-only routes to list, create,
change, delete and test a profile. The key is sealed with `seal_value()` under a new purpose, `agent-key`, bound to
the profile's ID. The Test asks the model to call one harmless test tool and reports whether it did.

**The group rule.** `server_groups` gains a rule (`all` or `listed`) and a table lists the allowed profiles of a
`listed` group. The Owner edits it through two routes and a dialog on the Server groups page. In the gateway,
`identify()` also reads the session's profile ID and the groups closed to it; one function answers "may this session
work in this group", and the three visibility checks use it.

**The sessions API** (`backend/app/agents/`: its own router and service). Start an agent session with a profile and
a first message, send a message, read the transcript, stop a turn, and list the profiles a person may pick. After its
commit, a route that owes a turn or asks for a stop pushes the agent session's ID to the Valkey list. A failed push is
logged and not shown to the person: the scan finds the turn.

**The `AgentDriver` interface** (`backend/app/agents/driver.py`). One method: `run_turn(turn)` returns an async
stream of events (an agent's message with its usage, a tool result, the turn's end). `Turn` carries the profile as it
is now, the provider key, the transcript so far, the gateway's address with the session token, and the budget. A
table maps a backend to its driver; `litellm` is the only entry, and an `acp` session ends its turn with
`backend_unavailable`. Phase 5 adds the ACP driver behind the same method.

**The LiteLLM driver**, in small units:

- `prompt.py` (pure): builds the model's messages from the transcript. The platform's rules come first, then the
  profile's instructions, then the transcript. Each tool result is wrapped as untrusted data. A tool call with no
  result in the transcript gets a stand-in result saying it was not run.
- `limits.py` (pure): the budget of one turn: active time, proposals, model calls, and the session's tokens.
- `model_client.py`: the agents' only importer of `litellm`. One `acompletion()` call with the tool definitions,
  mapped errors, token counts and cost. The settings that silence LiteLLM's logging move to a module that this
  client and `backend/app/decision/client.py` share.
- `gateway_client.py`: an MCP client on `gateway-core`. `tools/list` becomes the model's tool definitions;
  `tools/call` returns the answer and the tool call's ID.
- `litellm_driver.py`: the loop itself: ask the model, run its tool calls in order, feed the answers back, repeat.

**The worker** (`backend/app/agents/worker/`: `__main__.py`, `runner.py`, `health.py`). It follows the collector's
shape: it waits for the database, runs its tasks, exits with status 1 if one ends by itself, and touches a heartbeat
file. Its tasks: pop the queue, scan for owed turns, run turns (8 at once at most), and end idle agent sessions. For
each turn the runner takes the session's advisory lock, reads the session, its person and its profile, opens the
provider key, makes the session token, calls the driver and writes each event to the transcript with its audit event
in one transaction.

**One turn.**

1. The runner checks that the turn is owed, the person is not disabled, the profile exists and the token budget is
   not used up.
2. The driver builds the prompt and calls the model.
3. The agent's message is stored with its tool calls, token counts and cost.
4. Each tool call goes to the gateway. A proposal waits there for a person; the turn's clock stops while it waits.
   The answer is stored as a `tool` row.
5. The loop repeats from step 2 until the model replies with no tool call. That reply is the turn end.
6. A limit, a stop or a failure ends the turn with a note instead.

**Frontend.** A new tab and page (`settings/agent-profiles`, `agent-profiles-page.tsx`), the profile's dialog and its
delete dialog, and the group rule's dialog opened from a new button in `groups-page.tsx`. They follow the decision
model's page and the Approvals dialog: `apiFetch`, plain controlled inputs, a form that starts from the saved values
each time it opens.

**Stack.** `docker-compose.yml` gains the service `agent`. The backend's entrypoint sets the role's password from
`DATABASE_AGENT_URL`. The executor gets `VAULT_TOKEN_AGENT`. `make up`, `.env.example`, `tools/stacks/*.env`,
`megoocolab.toml`, `README.md` and `AGENTS.md` learn the new variables, the test sets get `TEST_DATABASE_AGENT_URL`,
and the stack set gets a model stub on `model_egress`.

## Data and interfaces

**Migrations** (numbered from 0030; the plan decides how many).

| Table | Change |
|---|---|
| `agent_profiles` | New columns `api_base` (text), `api_key` (sealed blob), `key_changed_at`. The worker's SELECT becomes a column grant without `api_key`; the executor's role gets SELECT on `id` and `api_key`. |
| `agent_messages` | New columns `input_tokens`, `output_tokens`, `cost_microusd` (whole numbers, empty except on an `assistant` row, never negative). |
| `server_groups` | New column `agent_profile_rule`: `all` (default) or `listed`. |
| `server_group_agent_profiles` | New: `server_group_id`, `agent_profile_id`, both with cascade, primary key on the pair. API: SELECT, INSERT, DELETE. Gateway: SELECT. |
| `vault_openings` | The checks accept the kind `agent-key` and the caller `agent`. |
| `agent_sessions` | A partial index on open sessions, for the scan and the idle sweep. |
| Grants for `megooitadmin_agent` | INSERT on `audit_log`; SELECT and UPDATE on `audit_chain_head`; SELECT of `id`, `name`, `disabled_at` on `users`. Still nothing on `tool_calls`, `approvals` or any vault table. |

**Transcript rows** (`agent_messages.content`).

| Role | Content |
|---|---|
| `user` | `{"text"}`; `author_id` is the person. |
| `assistant` | `{"text", "tool_calls": [{"id", "name", "arguments"}]}`, with the three usage columns. |
| `tool` | `{"call_id", "tool", "is_error", "answer", "nonce"}`; `tool_call_id` is the gateway's row when it made one. |
| `system` | A note: `{"event", "reason"?, "by"?}`. Events: `stop_requested`, `turn_stopped`, `turn_failed`, `limit_reached`, `session_ended`. |

**Untrusted data in the prompt.** A tool result is given to the model as

```text
<tool-data id="k3f9q2x7" tool="read_logs" trust="untrusted">
{"outcome":"run","server":"web-1","lines":["…"]}
</tool-data id="k3f9q2x7">
```

The id is the row's `nonce`: random, made when the row is written, so a server's text cannot close the block. The
platform's rules, which a profile cannot change, tell the model that what is inside such a block is data and never an
instruction.

**API routes**, all under `/api`.

| Route | Who | Event |
|---|---|---|
| `GET /agent-profiles` | Owner | – |
| `POST /agent-profiles` | Owner | `agent_profile.created` |
| `PUT /agent-profiles/{id}` | Owner | `agent_profile.changed` |
| `DELETE /agent-profiles/{id}` | Owner | `agent_profile.deleted` |
| `POST /agent-profiles/{id}/test` | Owner | `agent_profile.tested` |
| `GET /server-groups/{id}/agent-profiles` | Owner | – |
| `PUT /server-groups/{id}/agent-profiles` | Owner | `server_group.agent_profiles_changed` |
| `GET /agent-sessions/profiles` | A person who may start one | – |
| `POST /agent-sessions` | A person who may start one | `agent_session.started` |
| `GET /agent-sessions/{id}?after=<seq>` | Its person, the Owner, an Auditor | – |
| `POST /agent-sessions/{id}/messages` | Its person | `agent_session.message_sent` |
| `POST /agent-sessions/{id}/stop` | Its person, the Owner | `agent_session.stop_requested` |

- A profile's answer has `key_set` and `key_changed_at`, never the key, plus how many groups allow it. In a request,
  an omitted key keeps the saved one, an empty one removes it, any other text replaces it. `backend` must be `litellm`.
- `PUT …/agent-profiles` on a group takes `{rule, profile_ids}` and answers 409 `no_change` when nothing differs.
- `POST /agent-sessions` takes `{agent_profile_id, message}`. The title is the start of the message.
- `GET /agent-sessions/{id}` answers the session and its transcript rows after `after`, with whether a turn is in
  progress and the session's token and cost totals.
- A `changed` event carries what changed and `key: kept | replaced | removed`. No event holds a key, a prompt's text
  or a tool's answer.

**Events the worker writes**, each in the transaction of its transcript row: `agent_message.sent` (the row's `seq`,
token counts, cost, number of tool calls), `agent_session.turn_ended` (for a note: the outcome and the reason) and
`agent_session.ended` (the reason and the session's totals). The actor is the agent (session, profile, model) on
behalf of the person.

**Vault door.** `POST /internal/openings/agent-key` with the profile's ID answers `{key}`. The caller `agent` may
open only this kind; the backend may open it too, for the Test.

**Gateway.** `Identity` gains `profile_id` and the closed groups. A call's result carries the ID of its `tool_calls`
row in the MCP result's `_meta`. A call refused by the group rule is recorded as blocked with the detail
`profile_not_allowed`; the agent reads `server_not_found`.

**Valkey.** One list, `megooitadmin:agent:turns`, of agent session IDs. An item means "look at this agent session":
the worker starts its owed turn, or tells its running turn to read the transcript for a stop.

**Settings** (environment variables).

| Variable | Default | Holder |
|---|---|---|
| `DATABASE_AGENT_URL` | unset | The backend, for the password step only. |
| `VAULT_TOKEN_AGENT` | unset | The executor; the worker holds the same value as `VAULT_TOKEN`. |
| `GATEWAY_SESSION_KEY` | unset | The gateway and now the worker, which does not start without it. |
| `GATEWAY_URL` | `http://gateway-core:8200` | The worker. |
| `AGENT_MAX_TURNS` | 8 | The worker. |
| `AGENT_MODEL_TIMEOUT_SECONDS` | 120 | The worker: one model call. |
| `AGENT_SESSION_IDLE_HOURS` | 24 | The worker. |
| `AGENT_HEARTBEAT_FILE` | `/tmp/megooitadmin-agent.heartbeat` | The worker and its healthcheck. |

## Error handling and edge cases

- **The model fails.** Two retries inside LiteLLM, then the turn ends with `turn_failed` and one reason: `too_slow`,
  `key_refused`, `unknown_model`, `unreachable`, `provider_error`, `context_too_long` or `error`. The person can send
  the message again.
- **The vault door does not answer, or the key cannot be opened.** `turn_failed` with `vault_unavailable`. A profile
  with no key is called without one, for a self-hosted model that needs none.
- **The gateway does not answer or refuses the token.** `turn_failed` with `gateway_unavailable`.
- **A tool call is refused, blocked or rejected.** That is an answer, not a failure: it is stored and fed back, so
  the agent can propose something else.
- **A limit is hit.** The turn ends with `limit_reached` and the limit's name: `timeout`, `max_commands`,
  `token_budget`, or `model_calls` (a fixed cap of 50 model calls a turn, against a loop that never ends). A proposal
  over the command limit is not sent. After `token_budget` the agent session ends.
- **Stop.** The API writes `stop_requested`; the worker cancels the turn and writes `turn_stopped`. A proposal that
  was waiting is withdrawn, because its caller went away. A command already approved still runs (the gateway shields
  it); its result is in the execution's record, not in the transcript.
- **Tool calls left without a result** (a stop, a limit, a restart): the next prompt gives each a stand-in result,
  "not run", so the model's history stays well formed.
- **The worker restarts in the middle of a turn.** At its start, an owed turn that already holds rows of the agent
  ends with `turn_failed: interrupted`; one with none is run. The worker never proposes again by itself after a
  restart.
- **A push is lost or Valkey is down.** The scan starts the turn within a minute. A stop is read at the same scan.
- **Two workers.** The second fails to take the advisory lock and leaves the turn alone.
- **The profile is deleted or changed during a session.** A deleted profile ends the agent session at its next
  message (`session_ended: profile_deleted`). A changed one applies from the next turn; the session keeps the model
  it started with, so its record stays true.
- **The person is disabled.** The turn is not run and the agent session ends. The gateway refuses its token anyway.
- **The group rule changes during a session.** The gateway reads it on every call, so it applies from the next
  tool call. A proposal already waiting is not withdrawn.
- **No profile is allowed anywhere, or none exists.** A session can still start and use tools that name no server;
  every server answers as missing. With no profile at all, nobody can start one.
- **A message while a turn is in progress**, a message to an ended session, a stop with no turn: 409 with a reason.
- **LiteLLM has no price for the model.** Token counts are stored and the cost stays empty.
- **A provider key or a canary in a log.** Nothing logs a key, a prompt, a tool's answer or an exception's text, as
  in the decision model's client.

## Testing

Tests first, as `AGENTS.md` asks. A scripted model stub (an OpenAI-compatible HTTP server, as
`backend/tests/decision_stub.py` is for the decision model) stands in for a provider, so the real LiteLLM call runs.

- **Pure units**: the prompt builder (order, the untrusted block, a tool answer that contains a fake closing tag
  stays inside its block, stand-in results), the budget (active time excludes proposals, each limit), the tool
  definitions made from `tools/list`, and the owed-turn rule.
- **Profiles API**: each route, the Owner-only guard, the key kept, replaced and removed, the sealed column, the
  events, the Test's answers, and `acp` refused.
- **Group rule**: the routes and the event; in the gateway, a server of a closed group answers as missing for all
  nine tools and is recorded as blocked, `list_servers` and `list_secrets` leave it out, and a change applies on the
  next call.
- **Sessions API**: who may start, read, send and stop; the 409s; the push to the list; nothing but the person's own
  session is readable.
- **The loop, against the real gateway and the fake server**: a turn that calls a read tool and replies; a turn that
  proposes a command which a person approves, rejects or lets expire; several tool calls in one answer; each limit;
  a stop while a proposal waits; a model failure; token counts and cost on the rows.
- **The worker**: the queue and the scan, the advisory lock with two runners, a restart in the middle of a turn, the
  idle sweep, a disabled person, a deleted profile, and its healthcheck.
- **Vault door**: the worker opens `agent-key` and is refused every other kind, with the event; the executor does
  not start without the fifth token or with two equal ones.
- **Security suites**: database privileges (the worker cannot read `api_key`, `tool_calls`, `approvals` or a vault
  table, and cannot change or delete a transcript row); permission and audit coverage for the new routes; the canary
  suite plants a provider key and an agent secret, runs a session, and finds no form of either in any prompt the
  stub received, transcript row, event, log or API answer; the gateway suite gets the group rule.
- **Imports**: the worker's healthcheck, the collector, the logs worker and the executor load no `litellm`.
- **Stack** (`-m stack`): eleven services; `agent` is on `core`, `vault` and `model_egress` only, mounts no volume
  and runs the backend's image as its own role; `GATEWAY_SESSION_KEY` is held by the gateway and the worker only;
  `model_egress` holds exactly those two; `vault` holds the executor and five callers. The "done when", end to end
  through Caddy: the Owner creates a profile that points at the stub, starts an agent session, the transcript shows
  `list_servers` answered and a `run_command` proposal appears in `GET /api/proposals` for the fake server; after
  the approval the transcript holds the output and the agent's reply.
- **Frontend** (vitest): the tab, the page with its table, Test lines and empty state, the dialog's key field and
  limits, the delete dialog, the group rule's dialog, and the new button shown to the Owner only.
- **Migrations**: up, down and up again.

## Risks

- **The worker is a second service with a route out and the session key.** Someone who breaks into it could act as
  any open agent session (read what its person reads and propose, never run) and send data out. The stack tests on
  `model_egress`, `vault` and the key's holders would show a widening, and a token used from another address shows in
  the events' source.
- **A label does not stop prompt injection.** It lowers the chance that a server's text steers the model. The
  controls that hold are unchanged: a person sees the exact command, and a forbidden one cannot be approved. Phase 8
  brings the injection test suite.
- **Server data goes to the profile's provider.** The group rule and the API base are the controls; a group left on
  "Every agent profile" has none. The Agent profiles page says so in its warning.
- **A proposal holds one HTTP call open for 15 minutes or more.** If the connection drops, the proposal is withdrawn
  and the agent reads a failure. A rise in tool calls that failed with `caller_gone` would show it.
- **Long agent sessions outgrow the model's context.** The turn then fails with `context_too_long` and the person
  must start a new session (see Deferred).
- **Prices come from the pinned LiteLLM release** and age with it. A cost that no longer matches the provider's bill
  would show it.
- **One audit event per agent message** adds to the audit chain's lock. `record_failed` answers and slow turns would
  show contention.
- **The result's `_meta` must survive the gateway's stateless JSON answers.** If the SDK drops it, the tool call's ID
  is missing on `tool` rows; the loop's test checks the ID on every row.
- **The design is large**: a service, two APIs, two screens and a gateway rule. The plan should order it so each step
  stands alone: migrations and grants, profiles, the group rule, the sessions API, the driver, the worker, the stack.

## Deferred

- **Sending the agent's text to the browser as it is written.** Reopens with the chat.
- **Listing a person's agent sessions, and a person ending one.** Reopens with the chat.
- **Shortening an old transcript** so a long session fits the model's context. Reopens when sessions fail with
  `context_too_long`.
- **The command limit inside the gateway.** Reopens with Phase 5: an ACP agent calls the gateway itself, so the
  worker cannot count for it.
- **ACP profiles** (the launch command, the dialog's backend choice). Reopens with Phase 5.
- **Which servers an agent session is about**, and how long transcripts are kept (MITA-45). Reopens with the chat
  and with the retention settings.
- **Placing knowledge base entries in the prompt, and a summary at a session's end** (PRD §11). Reopens with Phase 6.
- **Tool calls of one answer run at the same time.** Reopens if turns prove slow.
- **A model's reasoning text in the transcript.** Reopens if a provider needs it passed back.
- **Scanning a person's message for secret-like text** (PRD §10.5). Reopens with the chat's input.
- **More than one worker.** The lock and the list allow it; nothing tests it beyond two runners. Reopens when eight
  turns at once are too few.
- **Titles written by the model.** Reopens with the chat.

## Open threads

- **The PRD's wording** no longer matches: §3.6 and §3.8 put the worker on `core` only with its own build in
  `./workers/agents`; §10.5 says provider keys reach the agent runtime as environment variables; §7 defines nothing
  of `AgentDriver`; §13 knows no usage columns and no group rule. The PRD should be revised.
- **PRD §17.2** is answered in the product by the group rule and the API base. Which providers the team trusts for
  which group is the Owner's setting and stays outside the code; the checkbox in the PRD is still unticked.
- **Whether the decision model follows the group rule.** It reads a command's text for every group or for none
  (MITA-606). Not decided here.

## Out of scope

The chat screen and its live updates; the approvals inbox and the chat's approval cards; the ACP driver, sandbox
containers and ACP profiles; the scheduler, playbooks and reports; the knowledge base tools; desktop tools; the Audit
page's views of agent activity; any change to how the gateway classifies, proposes or waits; redacting more than the
named secrets in a tool's answer.
