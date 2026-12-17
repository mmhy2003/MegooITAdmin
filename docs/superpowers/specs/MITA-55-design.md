# MITA-55 design: the ACP driver behind AgentDriver

This design goes with mockup **v1** ("ACP driver: one turn, the limits and the transcript"), accepted without change. Its eleven items marked "assumed" were accepted with it and are listed here as choices.

## Goal

An agent session whose profile has the backend `acp` runs: the agent worker starts the profile's agent in a sandbox for each turn, speaks ACP with it, and stores what it says and does in the same transcript rows as a LiteLLM session. The agent's only tools are the gateway's. The command limit is counted by the gateway and the token budget by the model relay, so no agent can pass either. No screen changes, and ACP profiles are still not created through the API or the app (MITA-56).

## Terms

| Term | Meaning | Avoid |
|---|---|---|
| **Agent session** | A person's conversation with an agent in MegooITAdmin, as today. | session (alone) |
| **ACP session** | The agent's own conversation inside one sandbox, opened with `session/new`. | session (alone) |
| **Sandbox** | One throwaway container that runs one ACP agent (MITA-54). From this task on: for one turn. | agent container |
| **Replay** | Giving a new ACP session the earlier transcript as text in its first prompt. | resume, reload |
| **Usage count** | The relay's running total of input and output tokens for one agent session. | ledger, meter |
| **API family** | One provider API shape whose answers the relay can read token counts from. | provider, format |
| **Test agent** | An agent image made only for the checks: a small real ACP agent whose model is the checks' model stub. | fake agent, probe agent |
| **Platform watch** | What the ACP driver reads from the database during a turn: the agent session's `tool_calls` rows and its usage count. | poller |

## Decisions

### Locked decisions

**1. An ACP session's command limit is counted by the gateway and its token budget by the relay, in this task.**

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **In the gateway and the relay** | good | mixed | good | good |
| From the agent's reports, in the driver | good | mixed | mixed | good |
| Timeout only for now | mixed | mixed | poor | good |

Weakest axis: correctness. The gateway's role gets new read grants, and the relay must read each API family's usage and keep that reading right as providers change.
Rejected: counting from the agent's reports lets an agent that reports fewer calls, or no usage, pass its limits. "Timeout only" leaves the profile's two other limits without effect.
This closes two deferred items: MITA-48's "the command limit inside the gateway" and MITA-54's "counting tokens at the relay".

**2. While a profile has a token budget, the relay refuses a generating request to an API family it cannot count.**

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **Refuse it while the profile has a token budget** | mixed | good | good | good |
| Pass it uncounted, with a warning | good | mixed | poor | good |
| Estimate it from its size | good | poor | mixed | good |

Weakest axis: UX. An agent pointed at an API family without a reader fails with `409 uncounted_api` until the Owner removes the profile's token budget or a reader is added.
Rejected: passing it uncounted makes the budget do nothing for that provider, unseen. An estimate from the size gives wrong numbers, and an image or a tool list inflates them.

**3. The worker links an ACP agent's tool rows from the gateway's own `tool_calls` rows.**

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **From the gateway's rows** | good | mixed | good | good |
| From the agent's report | mixed | mixed | mixed | good |
| No link for now | mixed | good | good | good |

Weakest axis: correctness. The match is a rule of ours to maintain (see "The link" under Architecture).
Rejected: reading the row's ID from the agent's reported output depends on the agent passing the output on unchanged, and puts the ID into every answer's body, LiteLLM prompts included. With no link, a decided proposal's card moves to the end of the chat, and the timeout clock has to follow the agent's reports.
The worker's role gets a read grant on six columns of `tool_calls`, which the security suite denies today. The same rows stop the timeout clock and show that the command limit was hit.

### Routine choices

- **One sandbox for each turn** (the person's answer). Each turn opens a sandbox, replays the transcript and closes the sandbox at the turn's end. The worker keeps nothing between turns, and sandboxes equal running turns. It gives up cost and speed: every message pays for a container start and sends the conversation again. Keeping a sandbox for a short time between turns only adds to this later; see Deferred. This differs from the PRD's "one sandboxed subprocess per session" (§7.4).
- One design covers the driver, the gateway's command limit and the relay's counting (the person's answer).
- The relay reads three API families in this task: Anthropic Messages, OpenAI Chat Completions and OpenAI Responses.
- An answer that breaks off counts what its usage events said so far. The relay does not keep reading it, because the provider would finish and bill it (accepted with the question).
- `launch_command` of an ACP profile holds the agent's name on the launcher's list (assumed, accepted). This closes MITA-54's open thread.
- Every permission prompt is answered "allow once" by the driver, is never shown to a person and is never stored (assumed, accepted; PRD §8.2).
- The platform's rules and the profile's instructions go in as the ACP session's system prompt when the agent supports it, otherwise at the top of the first prompt (assumed, accepted).
- The gateway's count is the one command counter for every backend. The LiteLLM driver drops its own counter and ends the turn on the gateway's refusal (assumed, accepted).
- Tokens on agent rows come from the usage count. Cost stays empty for ACP rows (assumed, accepted).
- The agent's thoughts and plan are not stored. Calls of its built-in tools are stored as plain tool lines. A reported result or a call's arguments are cut at 32 KiB (assumed, accepted).
- The worker does not open the provider key for an ACP profile; only the relay does (assumed, accepted).
- The relay asks the provider for an uncompressed answer (assumed, accepted).
- Two new audit events, written by the worker: `agent_session.sandbox_started` and `agent_session.sandbox_ended` (assumed, accepted). This closes MITA-54's deferred item.
- The test agent's model is the checks' model stub through the relay. It is on the launcher's list only in the dev, e2e and stack stacks (assumed, accepted).
- An agent that cannot take an HTTP MCP server fails the turn with `agent_no_http_mcp` (assumed, accepted).
- The gateway's address as a sandbox sees it comes from `launcher/shape.py`'s `GATEWAY_URL`; no new setting.
- The driver removes the turn's session token and relay token from anything it stores or publishes.
- An agent that ends its turn without a closing message gets an empty agent row, which ends the turn and carries its tokens.

## Verified facts

**The worker**
- `AgentDriver.run_turn(turn)` yields `AgentWriting`, `AgentSaid`, `ToolAnswered` and `TurnEnded`; `driver_for()` knows only `litellm`, and an `acp` session ends its turn with `backend_unavailable` (`backend/app/agents/driver.py`, `worker/runner.py`, `backend/tests/agents/test_runner.py`).
- The runner writes each event with its audit event, opens the provider key when the profile has one, and on a stop cancels the turn's task and writes `turn_stopped` (`worker/runner.py`, `worker/store.py`).
- `driver.py` imports `ToolCallAsked` from `model_client.py` only for type checking; `model_client.py` imports LiteLLM.
- A person's message is refused with `409 turn_in_progress` while a turn is owed, so a turn starts at the agent session's last `user` row (`backend/app/agents/sessions_service.py`).
- `open_sandbox(settings, agent, session_id)` gives the agent's stdin and its stdout, stderr and exit as frames; stdout comes in chunks of any size, not lines (`backend/app/agents/sandbox_client.py`, `backend/app/launcher/runtime.py`). The launcher refuses with `unknown_agent`, `too_many_sandboxes` (8 by default), `already_running`, `image_missing`, `docker_unavailable`, `start_failed` or `bad_request` (`launcher/door.py`).
- The agent list is empty on a real instance; the probe agent joins it with `LAUNCHER_PROBE_AGENT` (`launcher/agents.py`, `tools/sandbox/docker-compose.stack.yml`).
- `agent_max_turns` is 8 and `launcher_max_sandboxes` is 8 (`backend/app/core/config.py`).

**Profiles and the transcript**
- `agent_profiles.launch_command` is required for the backend `acp`; `model` is optional there (`backend/app/agents/models.py`). The API accepts only `litellm` profiles (`schemas.py`). Starting an agent session does not look at the backend (`sessions_service.py`).
- The chat puts a proposal's card at a tool row whose `tool_call_id` names it, places a waiting card by its tool's name, appends any unplaced card at the end, and draws an unknown tool as a plain line. A note is drawn as its event and reason as stored (`frontend/src/lib/assistant/timeline.ts`, `frontend/src/components/assistant/conversation.tsx`). No frontend change is needed.
- Session totals are summed from `agent_messages` rows (`backend/app/agents/transcript.py`).

**The database roles** (`backend/tests/security/test_db_privileges.py`, migrations 0024, 0030, 0036)
- The worker's role reads `agent_profiles` without `launch_command`, and has no access to `tool_calls` or `approvals`.
- The gateway's role reads `agent_sessions` and writes `tool_calls`; it reads neither `agent_messages` nor `agent_profiles`.
- The relay's role reads four columns of `agent_sessions`, three of `agent_profiles` and two of `users`.
- The latest migration is 0036.

**The gateway**
- Every tool that proposes work passes `proposals.propose()` and its `check()`, which refuses a sixth waiting proposal with `too_many_proposals`. A refused call is recorded as a `tool_calls` row in the state `failed` with its reason, and answers `{"error": reason}` (`backend/app/gateway/proposals.py`, `dispatch.py`).
- The row's ID reaches the caller only in the MCP result's `_meta` (`gateway/main.py`). When the caller goes away, a waiting call ends `failed` with `caller_gone` (`proposals.py`).
- A session token is the agent session's ID with an HMAC and is valid while the agent session is open (`gateway/tokens.py`, `identity.py`).

**The relay**
- It forwards any method and path with the same body, streams the answer back as raw bytes, and counts nothing. It passes the sandbox's `Accept-Encoding` on today (`backend/app/relay/main.py`, `upstream.py`).

**Libraries and providers** (their documentation, through Context7)
- ACP Python SDK: `ClientSideConnection` takes a message-level `Transport` or a pair of asyncio streams; `connect_to_agent(client, transport)`; `initialize(protocol_version, client_capabilities)`; `new_session(cwd, mcp_servers, system_prompt)` with `HttpMcpServer`; `prompt()` returns a stop reason (`end_turn`, `max_tokens`, `max_turn_requests`, `refusal`, `cancelled`); a permission answer is "selected" with an option or "cancelled"; a tool call update has `tool_call_id`, `name`, `title`, `status`, `raw_input`, `raw_output` and `content`. The system prompt on `session/new` is a capability an agent advertises, and usage on a prompt's answer is marked unstable.
- Anthropic Messages: a streamed answer gives its usage in `message_start`, and `message_delta` carries running totals; total input is `input_tokens` plus the two cache counters.
- OpenAI Chat Completions: a streamed answer carries its usage in a last chunk only when the request sets `stream_options.include_usage`. OpenAI Responses: the usage is in the `response.completed` event.

## Architecture

### The worker (`backend/app/agents/`)

New units, each with one job:

- **`acp_client.py`**, the only importer of the ACP SDK. It wraps a `SandboxConnection` as the SDK's transport (stdout chunks joined into lines of at most 4 MiB, one JSON message a line), and gives the driver three things: `start()` (`initialize`, then `session/new`), `prompt()`, and the agent's session updates as a stream. Its client side answers every permission prompt with the prompt's "allow once" option (else "allow always", else "cancelled"), advertises no filesystem and no terminal capability, and implements neither. The agent's stderr is dropped.
- **`acp_events.py`** (pure). It turns the stream of session updates into the driver's events: a piece of the message becomes `AgentWriting`; the message up to a tool call, with the tool calls reported, becomes `AgentSaid`; a tool call that ends becomes `ToolAnswered`. Thoughts and plans are dropped. It cuts arguments and results at 32 KiB and removes the turn's two tokens.
- **`replay.py`** (pure). It builds the first prompt: the earlier rows as text (a person's messages with their evidence blocks, the agent's replies, each tool call with its result wrapped as untrusted data under its nonce, as `prompt.py` does), then the person's new message. It also builds the instructions: the platform's rules in the ACP wording, then the profile's.
- **`acp_watch.py`**, the platform watch. Every 2 seconds, and at each reported result, it reads the agent session's `tool_calls` rows and its usage count through two new functions of `worker/store.py`.
- **`acp_driver.py`**, the turn itself (below).

Changed units:

- `driver.py`: `driver_for(backend, settings, sessions)` returns the ACP driver for `acp`; `ProfileNow` gains `launch_command`; `ToolCallAsked` moves here from `model_client.py`, so choosing the ACP driver still loads no model library; two new events, `SandboxStarted` and `SandboxEnded`.
- `worker/runner.py`: it passes its settings and sessions to `driver_for`, does not open the key for an ACP profile, and writes the two sandbox events as audit events without a transcript row. When a stop or an error cuts the driver short after a start, the runner writes the end event itself.
- `worker/store.py`: `read_profile` reads `launch_command`; `read_tool_calls` and `read_usage` are new.
- `limits.py` and `litellm_driver.py`: the budget loses its proposal counter. The LiteLLM driver stores the gateway's `max_commands` refusal as a tool row and then ends the turn with `limit_reached · max_commands`.

### One turn of the ACP driver

1. If the usage count has reached the profile's token budget, the turn ends with `limit_reached · token_budget` and the agent session ends.
2. It opens a sandbox for the agent named by `launch_command`, and yields `SandboxStarted`. It notes which `tool_calls` rows the agent session already has.
3. `initialize`, then `session/new` with the working directory `/workspace` and one MCP server: HTTP, named `megooitadmin`, at `http://gateway-sandbox:8200/mcp`, with the header `Authorization: Bearer <session token>`. Both must finish within 60 seconds.
4. `session/prompt` with the replay and the new message.
5. While the agent works, the driver yields the events of `acp_events.py`. For each tool result it sets the link (below). The platform watch runs beside it.
6. When the prompt returns, the last agent row ends the turn. It carries the growth of the usage count since the turn's last agent row.
7. In every case the driver closes the connection, the launcher removes the sandbox, and `SandboxEnded` follows.

**The link.** A reported tool result is matched to a `tool_calls` row of the agent session that was created during this turn and is not linked yet: first one with the same tool and the same arguments, the oldest first; otherwise the oldest with the same tool; otherwise none, and the tool row has no link. A call of the agent's own built-in tools never has a row, so it is never linked.

**The limits.**

| Limit | Counted by | From what | At the limit |
|---|---|---|---|
| Timeout | The worker | Its own clock, stopped while the agent session has a `pending` row in `tool_calls` | The sandbox is closed; `limit_reached · timeout` |
| Command limit | The gateway | The agent session's proposal calls in `tool_calls` since its last `user` row | The gateway refuses with `max_commands`; the watch sees more proposal rows this turn than the limit, and the turn ends with `limit_reached · max_commands` |
| Token budget | The relay | The usage count | The relay answers `409 token_budget`; the watch sees the count at the budget, and the turn and the agent session end with `limit_reached · token_budget` |

An agent's own stop reason `max_turn_requests` ends the turn with `limit_reached · model_calls`.

### The gateway (`backend/app/gateway/`)

`proposals.check()` gets a second count beside the waiting one. It reads the profile's `max_commands` and the time of the agent session's last `user` row, and counts the agent session's rows of proposal tools created since then, whatever their state. The call after the `max_commands`-th is refused with `max_commands`, recorded like any refused call. A profile without a command limit, or an agent session without a profile, has no limit. This holds for every backend.

### The relay (`backend/app/relay/`)

- **`usage.py`** (pure): which API family a method and path belong to, whether a request generates, and one reader for each family that is fed the answer's bytes as they pass and gives the input and output tokens read so far.

| API family | Path ends with | Where the tokens are |
|---|---|---|
| Anthropic Messages | `/messages` | `message_start` and `message_delta`, or the whole answer's `usage`; input includes the two cache counters |
| OpenAI Chat Completions | `/chat/completions` | The last chunk's `usage`, or the whole answer's |
| OpenAI Responses | `/responses` | `response.completed`, or the whole answer's `usage` |

- **Before it forwards**, the relay reads the profile's token budget and the usage count with the rest of what it serves by (`identity.py`). At the budget it answers `409 token_budget`. With a budget, it forwards every GET and HEAD, a POST to an API family's path, and a POST to Anthropic's token counter (`/messages/count_tokens`); anything else is `409 uncounted_api`. Without a budget everything passes.
- **The request**: it does not pass on `Accept-Encoding`. For a streaming Chat Completions request without `stream_options.include_usage`, it adds that option; no other body is changed.
- **The answer** streams back unchanged. A copy of a 2xx answer of an API family goes through its reader. When the answer ends or breaks off, the relay adds what was read to the usage count in one statement.

### The test agent (`tools/sandbox/test-agent/`)

One image with a small ACP agent written with the same SDK. On a prompt it opens the gateway from `mcpServers`, lists its tools, and loops: it asks the model stub through `MEGOO_RELAY_URL` with `MEGOO_RELAY_TOKEN` (Chat Completions, streamed), asks permission before each tool call, calls the tool, reports the call and its result over ACP, and ends with the model's reply. It joins the launcher's list as `test` when `LAUNCHER_TEST_AGENT` is set, which only `tools/sandbox/docker-compose.stack.yml` does. The model stub sends a usage chunk when asked for one.

## Data and interfaces

- **Dependency**: `agent-client-protocol`, pinned to the tested version range in `backend/pyproject.toml` and `uv.lock`.
- **Migration 0037**:
  - New table `agent_session_usage`: `session_id` (primary key, references `agent_sessions`, deleted with it), `input_tokens`, `output_tokens` (both 0 or more), `updated_at`.
  - Worker's role: SELECT on `tool_calls` (`id`, `session_id`, `tool`, `arguments`, `state`, `created_at`), on `agent_profiles.launch_command`, and on `agent_session_usage`.
  - Gateway's role: SELECT on `agent_messages` (`session_id`, `role`, `created_at`) and on `agent_profiles` (`id`, `max_commands`).
  - Relay's role: SELECT, INSERT and UPDATE on `agent_session_usage`; SELECT on `agent_profiles.token_budget`.
- **Setting**: `LAUNCHER_TEST_AGENT` (off by default), beside `LAUNCHER_PROBE_AGENT`.
- **Audit actions**: `agent_session.sandbox_started` (the agent's name) and `agent_session.sandbox_ended` (the exit code or the reason), in `agents/actions.py` and `agents/audit.py`.
- **Turn reasons, new**: `turn_failed` with `sandboxes_off`, `launcher_unavailable`, `launcher_refused`, each of the launcher's own refusals, `agent_exited`, `agent_protocol`, `agent_too_slow`, `agent_no_http_mcp`, `agent_refused`, `agent_max_tokens`, `agent_cancelled`. `backend_unavailable` stays for a backend without a driver.
- **Gateway refusal, new**: `max_commands`.
- **Relay refusals, new**: `409 token_budget`, `409 uncounted_api`.
- **Docs**: `README.md` and `AGENTS.md` describe an ACP turn, who counts each limit, the relay's API families and `uncounted_api`, and the test agent's check.

## Error handling and edge cases

- **Sandboxes off, or the launcher refuses**: the turn ends with `turn_failed` and the reason; nothing was started.
- **The agent exits, sends a broken message or a line over 4 MiB, or does not start in 60 seconds**: `agent_exited`, `agent_protocol` or `agent_too_slow`; rows already written stay.
- **A stop**: the runner cancels the turn, the driver closes the connection, the launcher removes the sandbox, and a proposal that was waiting ends `caller_gone` at the gateway. The note is `turn_stopped`, as today.
- **A worker restart mid-turn**: the launcher removes the sandbox when the connection drops; the next start writes `turn_failed · interrupted`, as today.
- **The agent session ends while a turn runs** (its person is disabled, or the budget is reached): the gateway and the relay refuse the next request, and the turn ends by the agent's failure or the watch.
- **Tool calls the agent never reports a result for**: they stay in the agent row without a tool row; the next replay gives them the "not run" stand-in, as `prompt.py` does.
- **A report the link cannot match**: the tool row is stored without a link; the proposal's card still appears at the end of the chat.
- **Tokens counted after the turn's last agent row** (a turn that ends with a note): they go on the next turn's first agent row. If the agent session ends first, they stay only in the usage count.
- **A 2xx answer of an API family with no usage read** (a format change, a compressed answer): it counts nothing, and the relay logs the agent session and the family, never content.
- **The usage count cannot be written** after an answer: the relay logs it; the answer was already sent.
- **A request body that is not JSON**: forwarded untouched, without the added option.
- **Two proposals at the same moment at the limit**: both may pass the count; the excess is at most the calls in flight, which the five-waiting limit bounds.
- **An ACP profile without an API base or a key**: the relay refuses the agent's model requests as today (`no_upstream`, `no_key`), and the turn ends by the agent's failure.

## Testing

- **Pure units**: `replay.py` (rows of every kind, evidence, calls without a result), `acp_events.py` (where an answer is cut, the 32 KiB cut, the tokens removed, thoughts dropped), `relay/usage.py` (each family from recorded answers: streamed and whole, broken off, an error status, cache counters).
- **`acp_client.py`** against an agent run in-process over a fake sandbox connection: no filesystem or terminal capability, the gateway in `mcpServers` with the token, the system prompt both ways, every permission prompt allowed, a line split across chunks, a line too long, an exit mid-turn.
- **`acp_driver.py` and the runner** with a fake sandbox and the real gateway, executor door and database, as `test_runner.py` does: the rows of a turn and their links, the fallback match, an unlinked built-in call, the clock stopped by a `pending` row, each limit, each failure reason, a stop, the key not opened, the two audit events, tokens on the rows from the usage count.
- **Gateway**: the count starts at the last `user` row and starts again each turn; every proposal tool counts; no limit without one; the LiteLLM driver ends the turn on the refusal, with its tool row.
- **Relay** against a local stub: the count grows for each family; `token_budget` and `uncounted_api`; everything passes without a budget; GET and the token counter pass with one; the option added to a streaming request only; `Accept-Encoding` not passed on.
- **Migration**: up, down, up; the launcher's list with and without the test agent; the settings.
- **Security suites** (`make test-security`): the new grants declared, and still denied: the worker on `approvals` and `tool_calls.detail`, the gateway on `agent_messages.content`, the relay on every other column of `agent_profiles`. The canary suite runs an ACP turn and finds the provider key only at the provider, and the session token and the relay token in no row, event or log. The audit catalog gets the two actions.
- **Stack** (`-m stack`), the done-when: an ACP profile written with SQL, an agent session started through the API, the test agent in a sandbox. It lists the servers, proposes `uptime` on the fake server, a person approves, and it answers "uptime ran.". The check then reads the transcript's rows and links, the tokens on the agent rows, a second session refused at `max_commands` and one at its token budget, and that no sandbox is left.

## Risks

- **The ACP SDK and the protocol change often** (PRD §17.1). Only `acp_client.py` imports the SDK, and the version is pinned; a failing client test shows a break.
- **The session token is inside the sandbox for the turn and stays valid until the agent session ends.** It reaches only `gateway-sandbox`, and the launcher passes it through its memory without logging it. The canary suite shows a leak into a row or a log.
- **A replay is not the agent's own memory.** A long conversation costs more each turn, and the agent sees earlier tool calls as text. Slow first replies or large token counts on later turns would show it.
- **Tool results reach the agent's model straight from the gateway**, not wrapped as untrusted data by us, inside a turn. The approval gate still holds; the prompt-injection suite of Phase 8 would show a weakness.
- **A provider changes its usage shape**, and the relay counts nothing for it. The relay's warning line and agent rows with zero tokens show it.
- **A provider rejects the added `stream_options`.** The agent's requests then fail with the provider's 400; it shows in that agent's own task.
- **The link's fallback picks the wrong row** when an agent reports its arguments differently and makes two calls of one tool at once. Each card still shows its true command; only its place could swap.
- **The watch adds two small reads every 2 seconds for each running ACP turn**, at most 8 turns.
- **The test agent is not a real agent.** Tool names, permission prompts and usage differ by agent; MITA-56 proves each.
- **The LiteLLM driver's behaviour changes slightly**: a turn that hits the command limit now stores the refused call before the note.

## Deferred

- **Keeping a sandbox for a short time between turns.** Reopens when a real agent's start time or the cost of a replay is felt.
- **Readers for Gemini's own API, Bedrock, Vertex and other shapes.** Reopens when a profile with a token budget needs one.
- **The cost of ACP rows.** Reopens with the Audit summary's cost by profile, or with MITA-56.
- **A cap on an ACP turn's model calls counted by the relay.** Reopens if an agent loops within its token budget.
- **Wrapping a tool's answer as untrusted data for sandbox callers.** Reopens with the prompt-injection suite (Phase 8).
- **A lock around the command count.** Reopens if parallel proposals pass the limit in practice.
- **More variables for a sandbox, such as the model's name**, and **a WebSocket through the relay** (both from MITA-54). Reopen with MITA-56.
- **A check, before a turn, that an ACP profile has an API base and a key.** Reopens with ACP profiles in Settings.

## Open threads

- **The PRD's wording** no longer matches: §7.4 says one sandboxed subprocess per session, and §10.5 names a LiteLLM gateway with a virtual key. The PRD should be revised, with MITA-54's list.
- **How each real agent names a gateway tool in its reports** (for example with the MCP server's name in front). The link needs the gateway's own tool name; the mapping belongs to MITA-56.
- **Whether `launch_command` should be renamed** now that it holds an agent's name. It belongs to MITA-56, which opens ACP profiles to the API and the app.

## Out of scope

Creating ACP profiles through the API or the app, and the profile's Test for ACP; the images, profiles and tool-name mappings of Claude Code, Codex, omp and Hermes (MITA-56); any screen; keeping a sandbox between turns; readers for other API families; the cost of ACP rows; revising the PRD.
