# MITA-54 design: the sandbox launcher and the model relay

This design goes with mockup **v1** ("Sandboxes: the launcher, the model relay and what a sandbox can reach v1"), accepted
without change. Its items marked "assumed" were accepted with it and are listed here as choices.

## Goal

An Owner who sets `SANDBOXES=on` gets two new services: a launcher that starts each ACP agent in a throwaway container,
and a model relay that carries that container's model requests out. A sandbox reaches the tool gateway and the relay and
nothing else: no server, no executor, no database, no Meilisearch, no internet, no service of the Docker host. Network
tests run from inside a real sandbox prove it. No person sees a change yet: the ACP driver and the agents come in their
own tasks.

## Terms

| Term | Meaning | Avoid |
|---|---|---|
| **Sandbox** | One throwaway container that runs one ACP agent for one agent session, on the `sandbox` network. | agent container, ACP container |
| **Launcher** | The service that creates, attaches to and removes sandboxes; the only one with the Docker socket. | spawner, runner |
| **Agent image** | An image this repository builds with one ACP agent installed at a fixed version, named on the launcher's list. | sandbox image |
| **Agent list** | The launcher's table, in its code, of agent names and their images. | allowlist, registry |
| **Probe agent** | An agent image made only for the checks: it runs no model and answers what it can reach, what is mounted and which variables it holds. | test agent |
| **Model relay** | The service on `sandbox` that sends a sandbox's model request to its session's profile's provider, with the real provider key. | LLM gateway, proxy |
| **Relay token** | The session's ID signed with `RELAY_SESSION_KEY`; what a sandbox sends to the relay where an API key would go. | virtual key |
| **Agent worker** | The existing `agent` service (`python -m app.agents.worker`). | agent runtime |

## Decisions

### Locked decisions

**1. Sandboxes are started by a narrow launcher service, alone with the Docker socket** (PRD §17.2).

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **Narrow launcher service** | good | good | mixed | good |
| Launcher service, sandboxes under gVisor | mixed | mixed | good | mixed |
| Rootless Docker or Podman for sandboxes | poor | poor | mixed | good |
| Generic Docker socket proxy | good | poor | poor | good |

Weakest axis: risk. The launcher holds the socket, so a bug in its own code could break the host boundary. Its code is
kept small, takes three checked values from its one caller, and its container shape is pinned by a test.
Rejected: gVisor needs a host install and may break agents (it stays possible later behind the same door). A rootless
daemon enforces neither the images nor the network, and the gateway's `sandbox` network lives in the other daemon. A
socket proxy filters endpoints, not bodies: it cannot refuse a mount of `/`.

**2. A sandbox reaches its model through a model relay of our own, and has no route out.**

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **Model relay of our own** | good | mixed | good | good |
| LiteLLM proxy with virtual keys | good | mixed | mixed | mixed |
| Egress proxy with a host allowlist | good | good | poor | good |
| No way out in this task | mixed | mixed | good | good |

Weakest axis: correctness. Every agent must accept a base URL, and the relay must pass each provider's streaming through
untouched; each agent's own task proves that.
Rejected: the LiteLLM proxy (PRD §10.5's wording) brings a key store, a master key and a large service to patch. An egress
proxy leaves the real key in the sandbox and lets data leave to another account on an allowed host. "No way out" only
postponed the choice.

**3. The model relay is its own service, with its own database role, vault door token and token key.**

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **Its own service** | good | good | good | mixed |
| A second door of the gateway | good | mixed | poor | good |
| A door of the agent worker | good | poor | poor | good |

Weakest axis: cost. One more always-running container where sandboxes are on, and four more values in `.env`.
Rejected: in the gateway, the process that holds `EXECUTOR_TOKEN` would parse model traffic. In the worker, the worker
would join `sandbox` with the transcripts' role and the session key.
Because whoever checks an HMAC token can make one, the relay does not get `GATEWAY_SESSION_KEY`: relay tokens are signed
with `RELAY_SESSION_KEY`, which only the worker and the relay hold. A broken relay cannot call a tool as a session.

**4. The launcher and the relay run only when the Owner sets `SANDBOXES=on`.**

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **Only when the Owner turns sandboxes on** | mixed | mixed | good | good |
| On every install | good | good | mixed | mixed |
| Relay always, launcher on request | mixed | mixed | mixed | mixed |

Weakest axis: UX. An Owner who wants ACP agents sets one line and runs `make up` again.
Rejected: on every install, the Docker socket is mounted whether used or not from the next upgrade on. The mixed option
leaves an idle vault door caller everywhere.

**5. Only installs with sandboxes on need Docker Engine 28 or newer; there, `sandbox` has no address on the host.**

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **Only installs that turn sandboxes on** | good | good | good | good |
| Every install | poor | good | mixed | good |
| No Engine requirement, a firewall rule in the README | mixed | poor | poor | good |

Best or tied on every axis. Rejected: for every install, an older Docker fails at its next `make upgrade`. A firewall
rule can be neither checked nor tested.
This is why the switch is a second Compose file and not a Compose profile: the main file's `sandbox` network stays as it
is.

### Routine choices

- One design covers both services (the person's answer).
- This task ships the probe agent only. A real instance's agent list is empty until each agent's own task (the person's
  answer).
- Pinning: the agent list is a table in the launcher's code. The image's name comes from the list, its registry prefix
  and tag from the launcher's own environment, set by the Compose files (the product's version). The launcher never
  pulls, and takes no image, command, mount or option from the worker.
- A sandbox lives as long as the worker's connection to the launcher. The launcher keeps no state.
- The launcher has no database, no vault token and no Valkey. A wrong token is written to its log.
- The relay records a refused token as the audit event `relay.access_denied`, as the gateway does.
- The relay serves any open session of an enabled person whose profile has an API base and a key. It does not look at the
  session's backend.
- The relay token goes where an API key would go; the real key goes back in the same header.
- Limits, all settings: 1 GiB memory, 1 CPU, 256 processes and a 256 MiB working directory for each sandbox; 8 sandboxes
  at once.
- Names: services `launcher` and `relay`; networks `launch` and `relay_egress`; `launcher-door:8300`; `model-relay:8400`.
- The worker talks to the launcher over one WebSocket for each sandbox.
- The launcher uses the `aiodocker` package (new dependency; `aiohttp` is already installed for LiteLLM) behind a small
  interface of its own, so tests use a fake and another runtime can replace it.

## Verified facts

- `sandbox` is `internal: true` and only the gateway joins it, as `gateway-sandbox` (`docker-compose.yml`). A stack test
  proves a container on it reaches neither the decision stub nor `1.1.1.1` (`backend/tests/test_stack.py`); it does not
  try the host's address.
- Docker's documentation: on an internal network the bridge normally has an address, and containers "can access host
  services listening on that bridge address". Engine 28.0 added gateway mode `isolated`, for internal networks only:
  "No address is assigned to the bridge".
- The agent worker is on `core`, `vault` and `model_egress`, mounts nothing, and holds `VAULT_TOKEN_AGENT` and
  `GATEWAY_SESSION_KEY` (`docker-compose.yml`).
- Every Python service is the backend image with another command. The executor serves two doors, each on the address of
  its alias, with a bearer token compared by `hmac.compare_digest` (`backend/app/executor/__main__.py`, `auth.py`,
  `backend/app/core/serve.py`). The gateway finds its addresses the same way (`backend/app/gateway/addresses.py`).
- A session token is `<session id>.<HMAC-SHA-256>` with a fixed prefix, and nothing is stored
  (`backend/app/gateway/tokens.py`).
- The vault door knows five callers by their tokens and refuses to start unless all five are set and different
  (`backend/app/executor/vault_auth.py`). `agent-key` opens `agent_profiles.api_key`, for the callers `backend` and
  `agent` (`backend/app/executor/openings.py`). `vault_openings.caller` has a check constraint
  (`backend/app/vault/models.py`).
- Roles are created without login by migrations; the backend's entrypoint gives each its password from a
  `DATABASE_<ROLE>_URL`, and leaves a role alone when its variable is unset (`backend/app/core/db_roles.py`). Each
  role's grants are declared in `backend/tests/security/test_db_privileges.py`.
- `agent_profiles` has `api_base`, `api_key` (sealed) and `key_changed_at`; `agent_sessions` has `agent_profile_id` and
  `ended_at` (`backend/app/agents/models.py`). `driver_for()` knows only `litellm` (`backend/app/agents/driver.py`).
- `make up` writes missing values into `.env` and never changes a line; `make upgrade` restarts the real instance on the
  new Compose file (`Makefile`). No service mounts the Docker socket and no Compose profile is used.
- The release builds two images, `backend` and `frontend` (`.github/workflows/release.yml`).
- `aiodocker`: `containers.create(config)` forwards `HostConfig`; `container.attach(stdin, stdout, stderr)` returns a
  stream with `write_in()` and `read_out()` (its documentation).
- Claude Code takes `ANTHROPIC_BASE_URL` with a bearer token or an API key; Codex takes a custom provider with a base URL
  (their documentation). omp and Hermes were not checked.
- Meilisearch is not in the stack yet; PRD §3.6 puts it on `core` only.

## Architecture

**The switch.** A new file `docker-compose.sandboxes.yml` holds everything below. The Makefile adds it when `.env` has
the line `SANDBOXES=on`; the dev, e2e and stack stacks always add it. Without it the running stack is today's.

The file adds:

- `launcher`: the backend image, `python -m app.launcher`, on `launch` only (alias `launcher-door`). It mounts the Docker
  socket (`DOCKER_SOCKET`, default `/var/run/docker.sock`; a missing path fails instead of being created). It runs as
  root without capabilities, on a read-only file system.
- `relay`: the backend image, `python -m app.relay`, on `sandbox` (alias `model-relay`), `core` (the database), `vault`
  (the vault door) and `relay_egress` (its way out). It listens only on its `sandbox` address.
- Networks `launch` (internal: the worker and the launcher) and `relay_egress` (the relay only), and on `sandbox` the
  gateway mode `isolated`.
- For the worker: the `launch` network, `LAUNCHER_URL`, `LAUNCHER_TOKEN`, `RELAY_SESSION_KEY`. For the executor:
  `VAULT_TOKEN_RELAY`. For the backend: `DATABASE_RELAY_URL`.

**The launcher** (`backend/app/launcher/`). At its start it checks its token, asks Docker whether `sandbox` is internal
and has no address on the host, and removes every leftover sandbox. If a check fails it exits with a message that names
what is wrong (for the network: Docker Engine 28 or newer). Then it serves one door:

1. The worker connects to `WS /sandbox` with `Authorization: Bearer <LAUNCHER_TOKEN>` and sends one message: the agent's
   name, the session's ID and the session's relay token. Any other field is refused.
2. The launcher finds the name on the agent list, checks the two other values by their shape, and counts the running
   sandboxes.
3. It creates the sandbox with the fixed shape, starts it and attaches. The container's name holds the session's ID, so
   Docker itself refuses a second one for the same session.
4. Binary frames carry stdin and stdout. Text frames carry events: `started`, `stderr` (cut after a fixed size),
   `exited` with the exit code, or `refused` with a reason.
5. When the connection ends, or the launcher stops, the sandbox is removed.

**A sandbox's fixed shape**, built by one pure function:

| Property | Value |
|---|---|
| Image | From the agent list; its own entrypoint; no command |
| Network | `sandbox` only; no published port; no host namespace |
| Working directory | `/workspace`, in memory, empty, size-capped |
| Mounts | None: no bind, no volume, no device, no socket |
| Root file system | Read-only, with an in-memory `/tmp` |
| User | A fixed non-root ID; all capabilities dropped; no new privileges |
| Limits | Memory (no swap), CPU, processes |
| Variables | `MEGOO_RELAY_URL`, `MEGOO_RELAY_TOKEN`, `MEGOO_GATEWAY_URL`, nothing else |
| Docker's log of it | Off: nothing of a session is written on the host |
| End | Removed by Docker when it stops |

Sandboxes carry the launcher's own label and no Compose label, so Compose never treats one as its own.

**The model relay** (`backend/app/relay/`). For every request except `GET /health`:

1. It reads the relay token from `Authorization: Bearer` or from a known API key header (`x-api-key`, `api-key`,
   `x-goog-api-key`), and checks its HMAC.
2. It reads the session, its person and its profile: the session is open, the person is not disabled, the profile exists
   and has an API base and a key.
3. It opens the profile's key through the vault door as the caller `relay`, and keeps it in memory for at most five
   minutes, or until `key_changed_at` changes.
4. It resolves the API base's host once, refuses an address on one of its own internal networks (`core`, `vault`,
   `sandbox`), and connects to that address.
5. It sends the same method, path, query and body to the API base, with the real key in the header the token came in. It
   removes every credential header the sandbox sent. It streams the answer back as it comes and follows no redirect.

**The worker's side.** `backend/app/relay/tokens.py` makes and checks relay tokens. `backend/app/agents/sandbox_client.py`
opens a sandbox and gives the caller its stdin, stdout and events. `python -m app.agents.sandbox_check` opens one sandbox
for a session and joins it to its own stdin and stdout, for the checks, as `app.gateway.decision_check` does for the
decision model. Nothing in the worker's loops changes: the ACP driver will call the client.

**The probe agent** (`tools/sandbox/probe-agent/`). One small image: it reads one JSON line for each question (connect to
a host and port, resolve a name, send an HTTP request, report its user, mounts, variables' names and files) and answers
one line. A stack file in `tools/sandbox/` builds it, puts `probe` on the launcher's list with `LAUNCHER_PROBE_AGENT`, and
puts the model stub on `relay_egress`. The real instance never gets that file.

## Data and interfaces

- **Migration 0036**: the role `megooitadmin_relay`, without login. It may select `agent_sessions` (`id`, `user_id`,
  `agent_profile_id`, `ended_at`), `agent_profiles` (`id`, `api_base`, `key_changed_at`) and `users` (`id`,
  `disabled_at`), and write audit events like the other roles. It reads no sealed key, no transcript, no tool call.
  `vault_openings.caller` also allows `relay`.
- **Vault door**: a sixth caller, `relay`, allowed `agent-key` only. Its token `VAULT_TOKEN_RELAY` is optional: unset,
  the door knows no such caller; set, it must be long enough and different from the other five.
- **`.env`**: `make up` adds `LAUNCHER_TOKEN`, `RELAY_SESSION_KEY`, `VAULT_TOKEN_RELAY` and `POSTGRES_RELAY_PASSWORD`
  like the others. The Owner adds `SANDBOXES=on`, and `DOCKER_SOCKET` if the socket is elsewhere. `.env.example`,
  `tools/stacks/*.env` and `megoocolab.toml` get them, and the stack set gets the two new Compose files.
- **Settings** (`backend/app/core/config.py`): the launcher's token, port, network name, image prefix and tag, the five
  limits and the probe switch; the worker's `LAUNCHER_URL`; the relay's key, port, largest request body (32 MiB) and
  upstream timeout (600 seconds); `DATABASE_RELAY_URL` for the entrypoint's password step.
- **Launcher refusals**: `unknown_agent`, `bad_request`, `too_many_sandboxes`, `already_running`, `image_missing`,
  `docker_unavailable`, `start_failed`.
- **Relay refusals**: 401 `invalid_token`; 403 `session_ended`, `person_disabled`; 409 `no_profile`, `no_upstream`,
  `no_key`, `upstream_not_allowed`; 400 `bad_path`; 413 `too_large`; 502 `upstream_unreachable`; 504
  `upstream_timeout`; 503 while the vault door or the database does not answer.
- **Audit**: one new action, `relay.access_denied`, by the system actor `relay`, with the reason and the caller's
  address, never what was sent.
- **Docs**: `README.md` and `AGENTS.md` describe the switch, the Engine requirement, the two services and the checks.

## Error handling and edge cases

- **Sandboxes off**: the worker has no `LAUNCHER_URL`; the client fails with `sandboxes_off` without connecting.
- **A wrong or missing launcher token**: 401 before the WebSocket opens. No token set: the door stays shut (503).
- **The worker dies or its connection drops**: the launcher removes the sandbox. **The launcher dies**: Docker keeps the
  sandboxes; the next start removes them. On a stop signal it removes them first, and gets time for it.
- **The agent exits by itself**: the worker gets `exited` with the code, and Docker removes the container.
- **An older Docker Engine**: Compose fails to create `sandbox` in `isolated` mode. A network left in the old mode: the
  launcher refuses to start and says why.
- **Turning sandboxes on** recreates `sandbox`, so the gateway restarts once. **Turning them off**: `make up` removes
  the two services; `sandbox` keeps its mode until `make down`.
- **A path with `..`, `//` or a scheme** is refused `bad_path`, so a request never leaves the API base's host.
- **A changed or removed provider key** is seen at the next request through `key_changed_at`.
- **A session that ends** is refused at its next model request. Its sandbox ends when the worker closes its connection.
- **The relay never logs** a body, a header or a query string: only the session, the method, the status and the sizes.

## Testing

- **Unit** (backend pytest): the fixed shape for every agent on the list; the launcher's door against a fake runtime
  (each refusal, bytes both ways, removal on disconnect, the sweep at start); relay tokens; the relay against a local
  stub (both header styles, streaming passed through as it comes, each refusal, no redirect followed, an API base inside
  an internal network refused); the vault door's sixth caller; the role's password step; the settings; the Makefile's
  switch and `.env` rule.
- **Security suites** (`make test-security`): a new sandbox suite pins that no message from the worker changes anything
  but the name, the labels and the token, and that the shape holds no mount, device, capability, port or host namespace.
  The database-privilege suite gets the relay's grants and checks it cannot read a sealed key, a transcript, a tool
  call, a secret value or a person's credentials. The canary suite sends a model request through the relay and finds the
  provider key only in the request to the provider, never in an answer to the sandbox, an event, a log or a table, and
  the relay token never at the provider. Audit coverage gets `relay.access_denied`.
- **Image** (`-m docker`): the image runs the launcher and the relay; each refuses to start on a short token or key, and
  the launcher on a network with a host address.
- **Stack** (`-m stack`), the done-when, from inside a probe sandbox started through the launcher:
  - It **cannot connect** to any address, on any network, of any container of the stack at its ports: the fake server and
    the fake desktop (the servers), both doors of the executor, the database, Valkey, the backend, the launcher, and the
    gateway's and the relay's addresses outside `sandbox`. The list is read from the running stack and a service
    without declared ports fails the test, so Meilisearch is covered the day it joins. `meilisearch:7700` is tried by
    name too.
  - It cannot connect to `1.1.1.1:443`, to the model stub directly, or to the host's address on `sandbox`, and cannot
    resolve an outside name.
  - It **can** reach `gateway-sandbox:8200` (401 without a token) and the relay. A model request with its relay token
    reaches the model stub with the profile's real key, and the stub never sees the relay token.
  - Inside: `/workspace` is empty, nothing of the host is mounted, the root is read-only, the user is not root, and its
    variables are the three named ones.
  - The worker's container has no Docker socket. Without `docker-compose.sandboxes.yml`, the model has its eleven
    services, no socket mount, and `sandbox` as today.
  - The existing sandbox test, and the tests that count services, networks and vault callers, follow the new shape.

## Risks

- **A bug in the launcher reaches the host.** The sandbox suite, the review of a small module, and the launcher's single
  network limit it; a container on the host with an unexpected mount or network would show it.
- **Sandboxes on the same network can reach each other.** An agent that listens on a port could be reached by another
  session's agent. Nothing listens today; see Deferred.
- **Docker's resolver may answer outside names on an internal network** on some Engine versions, which would leave a DNS
  channel. The stack test shows it.
- **The checks' host and CI need Docker Engine 28.** On an older one the stack set fails when it creates `sandbox`.
- **The relay may break one provider's streaming, or an agent may need a WebSocket to its provider.** It shows in that
  agent's own task; an egress proxy can be added beside the relay.
- **A relay token spends the provider account's money without a limit** while its session is open. It works only from
  `sandbox`; see Deferred.
- **Two shapes of the stack.** The checks always run with sandboxes on; one stack test reads the main file alone.
- **`make down` while the launcher cannot stop cleanly** leaves sandboxes on `sandbox`, and Docker then refuses to remove
  the network. The launcher's next start removes them.

## Deferred

- **Counting tokens and enforcing a profile's budget at the relay.** Reopens with the ACP driver.
- **Audit events for a sandbox's start and end.** Reopens with the ACP driver, which writes the session's events.
- **The four agents' images, their release builds, and `make up` pulling them.** Reopens with each agent's task.
- **gVisor or another runtime for sandboxes.** Reopens with the security review (Phase 8).
- **A network for each sandbox.** Reopens if an agent listens on a port, or if the security review asks.
- **A WebSocket through the relay.** Reopens if an agent needs one to reach its provider.
- **More variables for a sandbox, such as the model's name.** Reopens if an agent can take a setting only from its
  environment.
- **Showing in the app that sandboxes are off.** Reopens with ACP profiles in Settings.

## Open threads

- **The PRD's wording** no longer matches: §3.6 lists neither the launcher nor the relay nor their networks, and says
  `sandbox` reaches the providers "through an egress allowlist"; §10.5 names a LiteLLM gateway with a virtual key; §17.2
  still lists the launcher as open. The PRD should be revised.
- **`agent_profiles.launch_command`.** The launcher takes an agent's name, not a command. Whether the column holds that
  name was not decided; it belongs to the ACP profiles task.
- **How the gateway's session token reaches the agent.** The design assumes the ACP driver passes it in the session's
  MCP server list (PRD §7.2). The launcher passes only the relay token.
- **omp and Hermes** were not checked for a base URL setting.

## Out of scope

The ACP driver and any change to the worker's loops; the images and profiles of Claude Code, Codex, omp and Hermes;
creating ACP profiles through the API or the app; any screen; token budgets for ACP sessions; Meilisearch itself;
revising the PRD.