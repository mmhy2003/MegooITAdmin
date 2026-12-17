# MITA-56 design: agent profiles for Claude Code, Codex, omp and Hermes

This design goes with mockup **v1** ("ACP agent profiles: Settings, the four agent images and a turn's start"), accepted without change. Its items marked "assumed" were accepted with it and are listed here as choices.

## Goal

The Owner creates an agent profile in Settings that runs Claude Code, Codex, omp or Hermes, and a person's agent session with it runs that agent in its sandbox. Each agent comes in its own image at a pinned version, built by the release and pulled by `make up`, and the stack check proves each one on every pull request.

## Terms

| Term | Meaning | Avoid |
|---|---|---|
| **ACP agent** | One of the agent products that speaks ACP and runs in a sandbox: Claude Code, Codex, omp, Hermes. | agent runtime |
| **Agent image** | An image this repository builds with one ACP agent at a pinned version, named on the agent list (MITA-54). | sandbox image |
| **Agent list** | The launcher's table of agent names and their images (MITA-54). | allowlist, registry |
| **Start script** | An agent image's entrypoint: it turns the `MEGOO_…` variables into that agent's own settings, then starts the agent. | wrapper, launcher |
| **ACP profile** | An agent profile whose backend is `acp`. | ACP config |
| **Pin** | The exact version of an ACP agent that its agent image installs. | |
| **API family** | One provider API shape whose answers the relay can count tokens from (MITA-55). | provider, format |
| **Agent's home** | `/home/agent`, an in-memory folder of a sandbox where the agent keeps its settings and temp files. | |
| **Model relay**, **relay token**, **sandbox**, **agent session**, **ACP session** | As in MITA-54 and MITA-55. | session (alone) |

## Decisions

### Locked decisions

**1. The profile's model reaches the sandbox as a fourth checked value at the launcher's door.**

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **A fourth checked value at the launcher's door** | good | good | mixed | good |
| The start script asks the model relay | good | mixed | good | good |
| The driver sets it over ACP | mixed | poor | mixed | good |

Weakest axis: risk, of the "could break" kind. The door takes one more value from the worker, so a mistake in its check would let a broken worker put text into a sandbox's environment. The value is checked by shape, and the sandbox still has no mount, no key and no route out.
Rejected: asking the relay keeps the door at three values but gives every image an HTTP step that can fail at start, and the relay a path it must never forward. Setting the model over ACP works for Claude Code only: Codex and omp refuse a model they do not already know.
This changes MITA-54's "three checked values" and closes its deferred item "more variables for a sandbox".

**2. Every tool of the agents stays on, their web tools included.**

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| Web tools off, shell and file tools stay | mixed | good | good | good |
| Web, shell and file tools off where there is a switch | mixed | mixed | good | good |
| **Leave every tool on** | mixed | good | poor | mixed |

Weakest axis: risk, of the "cannot be taken back" kind. Claude Code's `WebSearch` and Codex's `web_search` are carried out by the provider, and the relay forwards an agent's request body unchanged, so both work from a sandbox. An agent that has read a server's file can put text from it into a search, and a web page can bring instructions back. This is a known way out of a sandbox that otherwise has none; the README and the profile's dialog say so.
Rejected: turning the web tools off (the recommendation) and turning off every built-in tool were both declined: nothing is configured, and the agents run as their makers ship them.

### Routine choices

- One design and one plan cover the shared parts and all four agents (the person's answer). The task is done only when Hermes works too.
- Codex pins the successor `@agentclientprotocol/codex-acp` 2.16.1 with `@openai/codex` 0.178.0, not the task's `@zed-industries/codex-acp`, which is deprecated (the person's answer). It sends one extra title request for each turn, with a model name of its own; accepted.
- Hermes pins v1.0.6 on the official image `nousresearch/hermes-agent:v1.0.6`, by digest, with our start script and the sandbox's user (the person's answer). It is about 1.2 GB and starts a gateway daemon of its own for each turn.
- Claude Code pins `@agentclientprotocol/claude-agent-acp` 0.118.1. omp pins 19.7.0, the release binary checked by SHA-256.
- omp and Hermes speak OpenAI Chat Completions, fixed in their start scripts (the person's answer). Claude Code speaks Anthropic Messages and Codex OpenAI Responses; neither has a choice.
- Each agent image is proven by the stack check against the model stub, on every pull request. There is no trial by hand with a real provider (the person's answer).
- An instance with `SANDBOXES=on` pulls all four agent images, always (the person's answer).
- The Test button is not shown for an ACP profile in this task (the person's answer).
- The profile's field is `agent`, in the API and as the column's name (the person's answer). This closes MITA-55's open thread.
- The task's line about a LiteLLM gateway and virtual keys is already met by the model relay and relay tokens (MITA-54's locked decision 2). No LiteLLM proxy is added.
- "Runs with" is fixed once a profile is saved (assumed, accepted).
- An ACP profile needs a model, an API base and a provider key (assumed, accepted). A model server without a key gets any text as its key.
- With sandboxes off, the dialog says so in an amber note and still saves (assumed, accepted).
- A sandbox's fixed shape gains the agent's home, `/home/agent`; `/workspace` stays empty (assumed, accepted).
- The agent list marks Hermes as taking an HTTP MCP server although it does not say so (assumed, accepted).
- One rule maps each agent's tool names back to the gateway's (assumed, accepted).
- Names: the images `megooitadmin-claude-code-agent`, `megooitadmin-codex-agent`, `megooitadmin-omp-agent`, `megooitadmin-hermes-agent`; the list names `claude-code`, `codex`, `omp`, `hermes` (assumed, accepted).
- The dialog shows each agent's API family and pin, and says that the agent's own tools stay on (assumed, accepted).
- The table gets a "Runs with" column with an "ACP" badge (assumed, accepted).
- The agent images live in `agents/<name>/`, each a `Dockerfile` and a `start.sh`.
- A model's shape is one letter or digit, then up to 199 of letters, digits and `. _ : / @ + -`. None of these needs escaping inside a quoted JSON or YAML string, so a start script can write it as it is.

## Verified facts

**In the code**
- The agent list is empty; an image's name comes from the list, its prefix and tag from the launcher's settings (`backend/app/launcher/agents.py`). The launcher never pulls and answers `image_missing` (`launcher/door.py`).
- The door's first message holds exactly `agent`, `session_id` and `relay_token` (`launcher/door.py`, `FIRST_KEYS`). A sandbox gets three variables, a read-only root, `/workspace` (256 MiB) and `/tmp` (64 MiB, `noexec`) in memory, the user `65534`, 1 GiB, 1 CPU and 256 processes (`launcher/shape.py`, `core/config.py`).
- `open_sandbox(settings, agent, session_id)` sends that message (`agents/sandbox_client.py`). The ACP driver takes the agent's name from the profile's `launch_command` and never names a model (`agents/acp_driver.py`).
- The ACP client refuses an agent whose `initialize` does not say `mcpCapabilities.http`, with `agent_no_http_mcp`, and sends the instructions as a system prompt only when the agent says it takes one (`agents/acp_client.py`). It gives a tool call's name as the agent's `name` or `title`.
- The API accepts only `litellm` profiles, with a required model (`agents/schemas.py`). The table requires `launch_command` for `acp` and leaves its model optional (`agents/models.py`). The latest migration is 0037.
- The runner picks the driver from the profile as it is now, while an agent session shows the backend it started with (`worker/runner.py`, `sessions_service.py`). So a profile that changed its backend would make an open agent session's record wrong. (The mockup question gave this reason less exactly; the choice is the same.)
- The relay appends the request's path to the profile's API base, puts the real key in the header the token came in, and counts three API families by the path's ending (`relay/upstream.py`, `relay/usage.py`). With a token budget it refuses a POST to any other path with `409 uncounted_api`; a GET passes.
- The model stub speaks Chat Completions only (`backend/tests/model_stub.py`). The stack check already runs the test agent through a whole session (`backend/tests/test_stack.py`).
- The release builds `backend` and `frontend` for two platforms, and a test keeps its image lists equal (`.github/workflows/release.yml`). The stack job has a 30-minute limit (`ci.yml`). The dev, e2e and stack stacks build the probe and test agents from `tools/sandbox/docker-compose.stack.yml`.
- The Makefile adds `docker-compose.sandboxes.yml` when `.env` has `SANDBOXES=on`; `upgrade` runs `compose pull` (`Makefile`). No backend setting says whether sandboxes are on.
- The dialog has no backend field, and a test asserts that (`frontend/src/components/settings/agent-profile-dialog.tsx`, its test). The chat prints a note's event and reason as stored (`components/assistant/conversation.tsx`).
- `docker compose pull` takes `--policy missing`, and a service in a profile that is not active is not started (Compose's documentation).

**In the agents' documentation and source (read, not run)**
- **Claude Code**: Node 22 or newer; bin `claude-agent-acp`; reads `ANTHROPIC_BASE_URL`, `ANTHROPIC_AUTH_TOKEN` (sent as `Authorization: Bearer`), `ANTHROPIC_MODEL`, `ANTHROPIC_DEFAULT_HAIKU_MODEL`, `CLAUDE_CONFIG_DIR`; needs no `authenticate`; says `mcpCapabilities.http`; reports an MCP call with the title `megooitadmin: run_command`.
- **Codex**: bin `codex-acp`, which starts `codex app-server`; reads `CODEX_CONFIG` (JSON), `MODEL_PROVIDER`, `INITIAL_AGENT_MODE`; a custom provider speaks only `wire_api = "responses"` over plain HTTP and needs no login; `CODEX_HOME` must exist; it says `mcpCapabilities.http` and takes a system prompt; an MCP call's `rawInput` is `{server, tool, arguments}`.
- **omp**: `omp acp`; a custom provider in `models.yml` (`baseUrl`, `api`, `auth: apiKey`, `apiKey`, the model listed); `--model provider/id`; `--offline`; `PI_CODING_AGENT_DIR`; says `mcpCapabilities.http`; names an MCP tool `mcp__megooitadmin_run_command`.
- **Hermes** v1.0.6: `hermes acp` dials a gateway daemon it starts on `127.0.0.1`; `HERMES_HOME` holds `config.yaml` (`model.provider: custom`, `base_url`, `key_env`, `default`, `api_mode`), must not be writable by others, and gets socket, lock and SQLite files; `initialize` has no `mcpCapabilities`, yet HTTP servers from `session/new` are registered; it names our server `editor_megooitadmin_<8 hex>`.

## Architecture

### The agent images (`agents/<name>/`)

| List name | Built from | Start script |
|---|---|---|
| `claude-code` | `node:22-slim`, the pinned npm package | Sets `ANTHROPIC_BASE_URL` and `ANTHROPIC_AUTH_TOKEN` from the relay's address and the relay token, `ANTHROPIC_MODEL` and the background model from `MEGOO_MODEL`, config and temp folders in the agent's home, telemetry and auto-update off. |
| `codex` | `node:22-slim`, the two pinned npm packages | Sets `CODEX_CONFIG` with one custom provider at the relay (`wire_api` responses, key from `MEGOO_RELAY_TOKEN`) and the model, the mode `agent-full-access` (the sandbox is the boundary), `CODEX_HOME` in the agent's home, analytics off. |
| `omp` | `debian:bookworm-slim`, the release binary by SHA-256 | Writes `models.yml` with one provider at the relay and the model, then `omp --offline --model … acp`. |
| `hermes` | The official image by digest | Writes `config.yaml` with a custom provider at the relay, the model and Chat Completions; side models use the same provider; update check and model catalog off; then `hermes acp`, without s6, as the sandbox's user. |

No start script turns a tool off. Each image sets `HOME=/home/agent`.

### The launcher (`backend/app/launcher/`)

- `agents.py`: the four lines of the agent list.
- `door.py`: the first message has a fourth key, `model`, checked by its shape; a missing or wrong one is `bad_request`.
- `shape.py`: `MEGOO_MODEL` joins the variables, and `/home/agent` joins the in-memory folders: owned by the sandbox's user, mode `0700`, files may run, size from a new setting.

### The worker (`backend/app/agents/`)

- **`acp_agents.py`** (new, pure): for each list name its label, API family, example API base, pin as text, and whether it takes an HTTP MCP server without saying so. The API and the worker read it; a test keeps its names equal to the launcher's list.
- **`acp_names.py`** (new, pure): from a reported call's name and input it gives the gateway's tool and its arguments. A name that holds `megooitadmin` and ends with a gateway tool's name (before any `: preview`) is that tool; an input of the form `{server: "megooitadmin", tool, arguments}` is unwrapped. Anything else stays as reported. The watch then matches a call whose name maps to no gateway tool by its arguments alone, when exactly one unlinked row of the turn has them.
- `acp_client.py`: `start()` takes the agent's entry and does not refuse `agent_no_http_mcp` when the entry says so. Tool names go through `acp_names`.
- `acp_driver.py` and `sandbox_client.py`: the driver passes the profile's model to `open_sandbox`, which sends it. A profile without a model ends the turn with `turn_failed · no_model`, and nothing is started.
- `driver.py`, `worker/store.py`: `launch_command` becomes `agent`.

### The API and Settings

- `schemas.py`, `service.py`, `router.py`: a profile's `backend` may be `acp`, with `agent`. The list route for the dialog is new (below).
- `agent-profile-dialog.tsx`: "Runs with" (a radio list with a hint under each option, disabled in Edit), then for an ACP agent the "Agent" select with its API family and pin, the model's and the API base's hints and placeholders by agent, the two lines about limits and tools, and the amber note when sandboxes are off.
- `agent-profiles-page.tsx`: the "Runs with" column with the "ACP" badge, no Test button on an ACP profile's row, and the note under the table.
- `lib/agent-profiles.ts`: the types and the list's fetch.

### Build, release and pull

- `docker-compose.sandboxes.yml` names the four agent images as services in a profile that is never started, so Compose can pull them. It also sets `SANDBOXES_ON` for the backend.
- `Makefile`, on a real instance with `SANDBOXES=on`: `up` pulls the agent images that are missing, `upgrade` pulls the newest.
- `tools/sandbox/docker-compose.stack.yml`: the dev, e2e and stack stacks build the four images from the checkout, as they build the probe and test agents.
- `.github/workflows/release.yml`: the images matrix and the publish list grow to six images. The test that keeps the lists equal also covers the agent list, `acp_agents.py` and each Dockerfile's pin.

## Data and interfaces

- **Migration 0038**: `agent_profiles.launch_command` is renamed `agent`. Its check and the worker's column grant follow the rename.
- **`POST` and `PUT /api/agent-profiles`**: `backend` is `litellm` or `acp`. For `acp`: `agent` is one of the four list names, `model` matches the shape, `api_base` is required, and a key must be saved (`409 key_required` when it is missing or removed). For `litellm`, `agent` must be empty. A `PUT` that changes `backend` is `409 backend_fixed`. Answers carry `agent`, and a change of it is in the profile's audit event.
- **`GET /api/agent-profiles/agents`** (Owner): `{sandboxes: bool, agents: [{name, label, api_family, api_base_example, version}]}`.
- **Launcher door**: the first message is `{agent, session_id, relay_token, model}`.
- **Sandbox**: variables `MEGOO_RELAY_URL`, `MEGOO_RELAY_TOKEN`, `MEGOO_GATEWAY_URL`, `MEGOO_MODEL`; in-memory folders `/workspace`, `/tmp`, `/home/agent`.
- **Settings**: `LAUNCHER_HOME_MB` (256); `SANDBOXES_ON` for the backend (off by default).
- **Turn reason, new**: `turn_failed · no_model`.
- **Model stub**: it also answers Anthropic Messages (`/v1/messages`) and OpenAI Responses (`/responses`), streamed, with usage. It finds the tool to call in the request's own tool list by the ending of its name, and answers a request without tools with plain text.
- **Docs**: `README.md` (the four agents, their pins, API families and example API bases, the pull, and the web tools as a known way out), `AGENTS.md` (the check, and how to change a pin), `docs/releasing.md` (six images).

## Error handling and edge cases

- **Sandboxes off, an image not pulled, an agent no longer on the list**: the turn ends with `turn_failed` and `sandboxes_off`, `image_missing` or `unknown_agent`, as today.
- **A start script that fails** exits before ACP is spoken: `agent_exited`, with the exit code in `agent_session.sandbox_ended`.
- **A wrong key, model or API base**: the provider's refusal reaches the agent through the relay. Each agent shows it its own way: as its reply, or as a stop the driver stores as `agent_refused` or `agent_protocol`.
- **An agent slower than 60 seconds to start**: `agent_too_slow`, as today.
- **Codex's title request** is one more counted request for each turn; a provider without that model refuses it and Codex goes on.
- **Codex's compaction request** (`/responses/compact`) is refused `uncounted_api` while the profile has a token budget. A turn long enough to compact fails there.
- **A request of Claude Code or omp to another path** (a model list, a token count) passes when it is a GET or the token counter, as the relay already rules.
- **An ACP profile saved before this task** by SQL, without a model: `no_model` at its next turn.
- **Hermes's server name with its random suffix** still holds `megooitadmin` and ends with the tool's name, so the rule maps it.

## Testing

- **Pure units**: `acp_names.py` from each agent's recorded tool reports (the four name forms, Codex's wrapped input, a built-in tool left alone); `acp_agents.py`; the model's shape.
- **Launcher**: the door refuses a missing, long or ill-shaped model; the shape holds the fourth variable and the agent's home for every agent on the list.
- **Worker**: the driver sends the model; `no_model`; the client accepts an agent marked as taking HTTP MCP without the line and still refuses an unmarked one; the arguments-only match.
- **API**: each rule of an ACP profile, `backend_fixed`, `key_required`, the agents route with sandboxes on and off, the audit change of `agent`.
- **Migration**: up, down, up.
- **Frontend** (vitest): the dialog's two states, the fields that change with the agent, Edit with "Runs with" disabled, the sandboxes-off note, the table's column and the missing Test button.
- **Lists**: one test keeps the agent list, `acp_agents.py`, the Compose services, the release matrix and the Dockerfiles' pins equal.
- **Security suites**: the sandbox suite pins that a message changes only the name, the labels, the token and the model, and that the shape still has no mount, device, capability, port or host namespace. The database-privilege suite follows the rename.
- **Stack** (`-m stack`), the done-when, once for each of the four agents: an ACP profile created through the API, an agent session started, the real agent image in a sandbox against the model stub. It lists the servers, proposes `uptime` on the fake server, a person approves, and it replies. The check reads the reply, the linked tool rows, tokens above zero on the agent rows, and that no sandbox is left.

## Risks

- **The agents' facts were read, not run.** A start script, a variable or a capability may differ in the pinned version. The stack check of that agent shows it; a difference is recorded as a decision.
- **Hermes may not run in the fixed shape**: a daemon, sockets and SQLite on a read-only root, as another user than the image expects, within 1 GiB and 60 seconds. Its stack check shows it. If it cannot be made to work, the task stops there and the person decides.
- **The web tools are a way out** (locked decision 2). Text from a server could appear in a provider-side search; nothing in the platform records it.
- **The stub is our imitation of three providers.** A real provider may refuse what an agent sends through the relay, or the relay may break its streaming. It shows at an Owner's first agent session with that profile.
- **1 GiB, 256 processes and the agent's home in memory** may be too little for an agent: a sandbox killed for memory or `agent_exited` at start shows it. All three are settings.
- **Four more image builds in every CI run**, one from a 1.2 GB image. The stack job's limit is raised to what the runs need; a slow or failing pull shows there.
- **A release re-pulls about 3 GB** on every instance with sandboxes on.
- **An agent's title without a tool name** (omp may show an intent instead): the link falls back to the arguments, and otherwise the card moves to the end of the chat.
- **Codex's mode `agent-full-access`** turns off Codex's own command sandbox. Its shell then runs unconfined inside our sandbox, which is the boundary.
- **A pin goes stale.** The adapters release often; a new model may need a newer agent. An agent that refuses a model shows it.

## Deferred

- **A Test for an ACP profile.** Reopens when Owners ask for it.
- **A trial by hand with a real provider key.** Reopens when a real provider refuses an agent's request.
- **A line in `.env` that names fewer agents to pull.** Reopens if the download or the disk use hurts.
- **The Owner picking the API family for omp or Hermes.** Reopens when a profile needs Anthropic Messages with prompt caching.
- **Turning off the agents' web tools.** Reopens with the security review (Phase 8).
- **Counting Codex's compaction request.** Reopens when a Codex turn fails with `uncounted_api`.
- **A context size for each profile** (omp and Hermes get a fixed one). Reopens when a model with a small window fails.
- **Texts for a note's reason in the chat.** Reopens with the first Owner who reads `image_missing` and does not know what to do.
- **Updating pins automatically.** Reopens when a pin has gone stale twice.
- **The cost of ACP rows** and **keeping a sandbox between turns** (both from MITA-55). The second is felt more now: Hermes starts a daemon for each turn.

## Open threads

- **The PRD's wording** no longer matches: §7.2 names `@zed-industries/codex-acp`, §10.5 a LiteLLM gateway with virtual keys, §7.4 one sandbox per session, and §7.2 says a sandbox reaches only the provider and the gateway, which the web tools widen. The PRD should be revised, with MITA-54's and MITA-55's lists.
- **Whether Claude Code takes our instructions as an appended system prompt** or only as a replacement. The client appends only where the agent says it takes that; otherwise the instructions go at the top of the first prompt. The build settles it.

## Out of scope

A Test for ACP profiles; a trial by hand; choosing which agents an instance pulls; an API family field; turning any agent tool off; texts for note reasons; a context size field; the cost of ACP rows; keeping a sandbox between turns; other ACP agents; revising the PRD.