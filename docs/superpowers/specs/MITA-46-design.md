# MITA-46 design: the tool gateway, its risk classifier and the four platform-read tools

## Goal

MegooITAdmin gets the gateway: the one service an agent calls. In this task it answers four read tools over MCP
(`list_servers`, `get_server`, `query_metrics`, `list_secrets`), each limited to what the agent session's person sees,
and it records and audits every tool call. It also gets the classifier that gives a command its risk class, and the
check that every named secret is allowed on every target server; both are built and unit-tested here and first used
by `run_command` in the next task.

Nothing a person can see changes: no page, no route of the backend. The design matches mockup v1 ("Tool gateway:
where it sits, one tool call, the four read tools and the classifier").

## Terms

| Term | Meaning | Words to avoid |
|---|---|---|
| **Gateway** | The tool gateway service, which agents call over MCP. Role `megooitadmin_gateway`. | MCP server, proxy |
| **Worker** | The agent worker service, which runs agent sessions (a later Phase 4 task). Role `megooitadmin_agent`. | agent runtime, runner |
| **Agent session** | One row of `agent_sessions`: a person's conversation with an agent. | chat, conversation |
| **Session token** | What a caller sends with every tool call to prove which agent session it speaks for. | API key |
| **Tool call** | One call of a gateway tool by an agent: one row of `tool_calls`. | request, action |
| **Risk class** | The platform's class of a tool call: `platform_read`, `server_read`, `change`, `destructive`, `forbidden` (MITA-45). | severity, level |
| **Classifier** | The gateway's function that gives a command its risk class. | policy engine |
| **Rules** | Tables in the gateway's code that recognise commands by program, flags and patterns. | policy, regexes |
| **Part** | One simple command inside a command line, between `;`, `&&`, `\|\|`, `\|` and line breaks. | segment |
| **Floor** | The lowest risk class the rules allow for a command. The decision model can raise a class above it, never go under it. | minimum level |
| **Decision model** | A classifier model that answers typed questions with a probability for each option and never writes text, such as Jev. | LLM |
| **Secret grant** | One row of `secret_grants` that allows a secret on one server. "Allowed on" in sentences (MITA-40). | permission |
| **Line** | One series of `query_metrics`: one metric of one instance (a disk, a network card). | series, curve |

## Decisions

### Locked decisions

**1. A tool call proves its agent session with a signed session token.**

The worker and the gateway share one key, `GATEWAY_SESSION_KEY`. A session token is the agent session's ID plus an
HMAC-SHA-256 made with that key. The gateway checks the MAC in constant time, then reads the agent session's row:
it must be open and its person must not be disabled. Nothing is stored.

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **Signed session token** | — | good | mixed | good |
| Stored session token (a random token, its hash in a new table) | — | mixed | good | good |
| One shared token, the agent session named in a header | — | mixed | poor | good |

- **Weakest axis of the chosen option: risk.** One key sits in two services, and someone who reads it from either
  could act as any open agent session until the key is replaced. That means "could break", not "hard to undo":
  acting as a session means reading what its person may read and proposing commands, never running one. A new key
  takes a restart of both services.
- **Stored session token** lost because it needs a migration now and a writer (the worker or the API) that does not
  exist yet. It was close: one session could be cut off alone, and a database reader could forge nothing.
- **One shared token** lost because an ACP agent in a sandbox container (Phase 5) would hold a token good for every
  agent session, so Phase 5 would have to replace it.

**2. The rules block and set a floor; the decision model decides the rest.**

The rules alone decide `forbidden`, without a model call. For every other command the decision model picks
`server_read`, `change` or `destructive`, and the final class is the stricter of its answer and the rules' floor.
When the model does not answer, the rules decide alone.

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **Rules block and set a floor, the model decides the rest** | good | mixed | mixed | mixed |
| Rules decide, the model may only raise | mixed | good | good | mixed |
| The model alone, forbidden included | mixed | poor | poor | mixed |
| Rules on the parsed command only, no model (my first recommendation) | good | mixed | good | good |

- **Weakest axis of the chosen option: risk.** A command can be worded to make the model call a change a read, and
  every command's text goes to the model's provider. That means "could break", with a bounded effect: one admin
  still reads and approves the exact command, and a wrongly classed read matters only for the allowlist and later
  read-only modes. Correctness and cost are mixed too: there are two parts to keep right, the model's answers can
  shift with its version, and each classified command costs a call of about half a second.
- **The model may only raise** lost because a read-only program the rules do not know would stay `change` for ever,
  which is the gap the model is there to close.
- **The model alone** lost because a block would then rest on a remote answer, and every command would be refused
  while the model is down.
- **Rules only** lost because the person asked for a decision model: it knows programs no table lists.

### Routine choices

The person's answers:

- The read tools answer for what the agent session's person sees: the servers of the groups the person holds a role
  in, or all for an Owner or an Auditor. The roles are read again at every call.
- `list_secrets` shows the secrets allowed on at least one server the person sees, with those servers. An Operator,
  or an Admin without Manage secrets, so learns names and descriptions that the Secrets page does not show them.
- The real connection to a decision model is a follow-up task. This task builds the rules, the way the rules and
  the model's answer combine, and an interface that the unit tests fill with a fake. The gateway ships asking no
  model.
- `query_metrics` takes a window (`last`, or `start` and `end`) and returns, for each line, a summary and at most 60
  points (360 on request).
- Mockup v1 was accepted without change, with the choices below that it showed as assumed.

My choices, shown in the mockup and accepted with it:

- The code lives in `backend/app/gateway/` and runs from the backend's image with `python -m app.gateway`, like the
  collector, the logs worker and the executor. `gateway/` keeps its `.gitkeep`.
- The MCP endpoint is `POST /mcp` on port 8200: Streamable HTTP, stateless, JSON answers. It listens only on the
  gateway's `core` and `sandbox` addresses, never on `exec`. No published port.
- `make up` writes `POSTGRES_GATEWAY_PASSWORD` and `GATEWAY_SESSION_KEY` to `.env`. `EXECUTOR_TOKEN` stays
  unwritten: the gateway does not call the executor in this task.
- A session token works while its agent session is open and its person is not disabled. It has no expiry time of
  its own.
- An agent reads of a server: ID, name, group, OS, role, tags, monitoring state with its reason and since when, the
  last sample's time and the host key state. `get_server` adds the newest readings. Never the address, the port,
  account names or host keys.
- `list_secrets` also gives each secret's type and the environment variable the agent writes in a command, and
  leaves out a secret without an environment variable: it cannot be injected.
- One audit event per tool call, written in the same transaction as its `tool_calls` row, with the tool and its
  arguments and never the data that was read. A refused token writes `gateway.access_denied`.
- A model's answer counts as `server_read` only at probability 0.9 or more. The rules are tables in code; each rule
  has a name, which is kept with the tool call.
- Tool rows of secret grants (`secret_grants.tool`) are not read yet: a secret allowed on a server may be named by
  any tool that takes secrets.
- Migration 0026 holds grants only, no new table.

My choices, not in the mockup:

- The gateway uses the SDK's low-level `Server`, not its decorator layer: the handler gets the raw tool name and
  arguments, so the gateway validates them itself (pydantic) and records a call with bad arguments too.
- The gateway finds its two addresses by its aliases `gateway-core` and `gateway-sandbox`, as the executor finds its
  vault address by `vault-door`. A caller on `core` uses `http://gateway-core:8200/mcp`.
- The gateway does not start without `GATEWAY_SESSION_KEY`, or with one shorter than 32 characters.
- A server is named by its name or its ID in a tool's arguments. Names are unique without regard to case.
- The charts and `query_metrics` share one query: `read_series` is rebuilt on a new `read_window`.
- The gateway's secret check and the executor's use the same function, moved to `app/vault/` unchanged.
- A tool's answer is one JSON text. A refusal is an MCP tool error with `{"error": "<reason>"}`.

## Verified facts

From the repository:

- `gateway/` holds only `.gitkeep`. The collector, the logs worker and the executor run from the backend's image
  with their own entrypoint, role and healthcheck module (`docker-compose.yml`, `backend/app/executor/__main__.py`).
- The networks `core`, `sandbox` and `exec` are internal; `sandbox` is declared and no service joins it yet. `db` is
  on `core` and `exec` (`docker-compose.yml`). The stack test pins nine services and each one's networks
  (`NETWORKS` in `backend/tests/test_stack.py`).
- `megooitadmin_gateway` exists without login. It has SELECT on `agent_sessions`, SELECT and INSERT on `tool_calls`
  with UPDATE on `state`, `detail` and `finished_at`, SELECT and INSERT on `approvals`, and SELECT on
  `command_allowlist` (`backend/migrations/versions/0024_agent_tables.py`, `GATEWAY_GRANTS` in
  `backend/tests/security/test_db_privileges.py`). No step gives it a password yet (`backend/app/core/db_roles.py`).
- `tool_calls.session_id` is NOT NULL with a foreign key; `tool` matches `^[a-z][a-z0-9_]{0,63}$`; `state` is
  `pending`, `run`, `rejected`, `blocked` or `failed`; a `forbidden` call is only ever `blocked`
  (`backend/app/agents/models.py`).
- `RiskClass`, `Actor.agent(session_id, profile, model)`, `Person` (`on_behalf_of`) and `Event.risk_class` exist
  (`backend/app/audit/events.py`). `record()` writes an event in the caller's transaction and locks the head of the
  audit chain until the commit; an event's values are JSON without floats (`backend/app/audit/writer.py`).
- A person sees a group through `Access.sees`; `load_access` reads `role_grants`
  (`backend/app/access/permissions.py`, `backend/app/access/deps.py`). `list_servers` and the metrics routes filter
  this way, and a hidden server answers "not found" (`backend/app/inventory/servers.py`,
  `backend/app/metrics/router.py`).
- `read_series` reads seven fixed ranges that end now; raw samples are kept 48 hours, 1-minute rollups 30 days,
  1-hour rollups 13 months; 23 metric names exist and a request names at most 16 (`backend/app/metrics/store.py`,
  `backend/app/metrics/ranges.py`). `read_overview` gives a server's newest readings.
- A secret has a name, a description, a type, an optional `env_var` and an optional group; a secret grant names a
  server or a tool, never both (`backend/app/vault/models.py`). The Secrets page lists only the secrets a person
  manages (`list_secrets` in `backend/app/vault/secrets.py`), and writes no tool row (MITA-43's design).
- The executor checks, per server: every secret exists, has an environment variable, no two share one, and each is
  allowed on the server; the reasons are `unknown_secret`, `secret_not_exportable`, `duplicate_env_var` and
  `secret_not_allowed` (`Executor._secrets` in `backend/app/executor/service.py`). It runs commands in bash or sh on
  Linux servers only.
- The executor's door compares its token in constant time and records `executor.access_denied`; without
  `EXECUTOR_TOKEN` it refuses every request, and `make up` writes none (`backend/app/executor/auth.py`, `Makefile`).
- `users` holds password hashes and authenticator secrets beside `id`, `name`, `platform_role` and `disabled_at`
  (`backend/app/auth/models.py`). The executor's role already reads `users` by column grants.
- The newest migration is `0025_approval_gate.py`. The release builds exactly the `backend` and `frontend` images,
  and a test keeps that list equal to `docker-compose.yml` (`backend/tests/test_workflows.py`).
- `fastapi`, `uvicorn` and `httpx` are dependencies of the backend; the MCP SDK is not (`backend/pyproject.toml`).

From the PRD (rev 6): §3.6 puts the gateway on `core`, `sandbox` and `exec` with an internal port. §7.1 lists the
tools. §7.2 passes the gateway to an ACP agent in `mcpServers`. §8.1 and §8.4 give the flow and the classes. The PRD
says nothing on how a caller signs in to the gateway, how a class is decided, or what the read tools show an agent.

From the MCP Python SDK's documentation (Context7): a low-level `Server` served by `StreamableHTTPSessionManager`
can run stateless inside a Starlette app, and a tool handler reads the HTTP request, with its headers, from its
request context. The SDK has two API generations (handlers as decorators, and handlers as constructor arguments);
the newer one no longer validates a low-level tool's input. The plan pins one version in `uv.lock`.

About Jev (Makarena's Knowledge Base answer, the organization's memory, Context7): TypeSafe's "System One" model
takes a state and typed questions; a `choice` answer holds a probability for every option. It is hosted, reached at
TypeSafe's API or through OpenRouter's Decisions endpoint. Makarena calls `typesafe/jev-1.13` through the
`openrouter` SDK with a 1.5 second timeout.

Not verified here: nothing was run, because the session is read-only.

## Architecture

One new package, `backend/app/gateway/`, one new Compose service, one migration of grants, and small changes to the
metrics store, the vault's check, the settings and the role passwords.

| Unit | Purpose |
|---|---|
| `gateway/__main__.py` | `python -m app.gateway`: checks the key, finds the two addresses, serves the app on both. A failed start exits with status 1. |
| `gateway/main.py` | `create_app()`: the MCP endpoint and a health route. Not part of `app.main`. |
| `gateway/tokens.py` | Pure: makes and checks a session token. The worker's task imports the making half. |
| `gateway/identity.py` | From a checked token to the agent session, its person and the person's `Access`. |
| `gateway/dispatch.py` | One tool call, the eight steps below, in order. The only unit that writes `tool_calls`. |
| `gateway/tools/` | `servers.py`, `metrics.py`, `secrets.py`: each tool's argument schema, its fixed risk class and its read. |
| `gateway/audit.py` | The action names and the events. |
| `gateway/classifier/` | `parse.py` (parts, redirections, what cannot be read through), `rules.py` (the tables), `model.py` (the decision model's interface), `classify.py` (the combination). Pure but for the model call. |
| `gateway/secret_check.py` | Every named secret against every target server. |
| `gateway/health.py` | `python -m app.gateway.health`: the Compose healthcheck. |
| `metrics/store.py` (changed) | `read_window(server, metrics, start, end, source, step)`; `read_series` calls it. |
| `vault/usable.py` (new, moved code) | The executor's per-server secret check as one function that both services call. |

**One tool call, step by step** (the mockup's second panel):

1. **Session token.** `Authorization: Bearer <agent session ID>.<MAC>`. A missing, malformed or wrong token gets
   401 and the event `gateway.access_denied`; no tool call is recorded.
2. **Agent session.** Its row must exist and be open (`ended_at` is empty), and its person must not be disabled.
   Otherwise 401 and the same event.
3. **The person's roles**, read now, as an `Access` object: the same rule the API uses.
4. **Arguments**, checked against the tool's schema. A bad argument answers `invalid_arguments` and is recorded as
   `failed`.
5. **Risk class**, from the gateway's own table of tools. The four tools of this task are `platform_read`.
6. **The read**, filtered to what the person sees.
7. **Record.** One `tool_calls` row (`run`, `failed` or `blocked`, with `finished_at`) and one audit event, in one
   transaction, the event last.
8. **Answer.** Only after the commit.

**The classifier** (`classify(command, secret_names, model) -> Classification`):

1. **Parse.** The command is split into parts with Python's `shlex`. Wrappers such as `sudo`, `nice`, `timeout`,
   `nohup` and `env NAME=value` are looked through. The parser notes each redirection to a file and everything it
   cannot read through: `$(…)`, backticks, `eval`, `source`, a shell or an interpreter given code (`bash -c`,
   `python -c`), a pipe into one, a here-document, a script path, or text `shlex` cannot split.
2. **Forbidden?** Rules alone, on the parts and on the raw text, so `bash -c 'rm -rf /'` matches too. A match ends
   here: `forbidden`, and the model is never asked.
3. **The floor.** `destructive` for what the rules know as destructive. `change` for a part that writes to a file,
   for what cannot be read through, and for what the rules know as a change. Otherwise none.
4. **The decision model**, when one is connected, returns a probability for `server_read`, `change` and
   `destructive`. Its class is `server_read` only at 0.9 or more; otherwise the stricter of its two likeliest
   classes.
5. **Final class**: the stricter of the floor and the model's class. Without an answer (no model connected, a
   timeout, an error, an answer that does not fit): the floor when there is one; else `server_read` when every part
   is on the rules' read list; else `change`.

The result holds the class, the name of the rule that set the floor or the block, whether the model was asked, and
its probabilities.

**The rules' families** (the exact tables are the plan's; the test matrix below pins them):

| Class | What the rules recognise |
|---|---|
| Forbidden | A recursive `rm` of `/`, `/*` or a top-level system directory, or with `--no-preserve-root`; making or wiping a filesystem or a partition table (`mkfs*`, `wipefs`, `fdisk`, `parted`, `blkdiscard`); writing onto a block device (`dd of=/dev/…`, `> /dev/sda`, `shred /dev/…`); a fork bomb. Only when the call names a secret: printing the environment (`env` or `printenv` without a command, a bare `set` or `export`, `declare -p`, `/proc/…/environ`, `ps e`). |
| Destructive floor | A recursive `rm` elsewhere, `find … -delete`, `shred`, `truncate`; `reboot`, `shutdown`, `poweroff`, `halt` and their `systemctl` forms; a firewall change (`iptables`, `nft`, `ufw`, `firewall-cmd`); stopping, disabling or masking a database's unit; removing containers' data (`docker volume rm`, `system prune`); SQL `DROP`, `TRUNCATE` or `DELETE` given to a database client. |
| Change floor | A redirection to a file other than `/dev/null`, `tee`, `sed -i`; what cannot be read through; `systemctl` start, stop, restart, reload, enable, disable; package managers; `kill`; `chmod`, `chown`, `mv`, `cp`, `mkdir`, `touch`, `ln`; container start, stop, restart. |
| Read list | `df`, `du`, `free`, `uptime`, `uname`, `hostname`, `id`, `date`, `ls`, `cat`, `head`, `tail`, `grep`, `wc`, `stat`, `ps`, `ss`, `lsblk`, `dmesg`, `journalctl` without a changing flag, `systemctl` status and list verbs, `docker` ps, logs, inspect and images, `ip` show verbs, `find` without `-delete` or `-exec`, `env` and `printenv` when no secret is named. |

**The secret check** (`check_secrets(names, server_ids)`): for each target server it calls the shared function of
`app/vault/usable.py` and returns the first reason with the server it failed on, or nothing. It opens nothing: the
gateway's role cannot read `secret_values`. The executor keeps its own call of the same function.

**The service.** `gateway` in `docker-compose.yml`: the backend's image, `entrypoint: ["python", "-m",
"app.gateway"]`, networks `core` (alias `gateway-core`), `sandbox` (alias `gateway-sandbox`) and `exec`,
`DATABASE_URL` as `megooitadmin_gateway`, `GATEWAY_SESSION_KEY`, `depends_on` a healthy backend (which migrated and
set the role's password), the healthcheck `python -m app.gateway.health`, no volume and no published port. The
backend service gets `DATABASE_GATEWAY_URL`, so its entrypoint sets the role's password and unsets the variable; it
never gets the key. `docker-compose.build.yml` gives the gateway the backend's local image.

**Existing files touched:** `backend/pyproject.toml` and `uv.lock` (the `mcp` package), `backend/app/core/config.py`,
`backend/app/core/db_roles.py`, `backend/docker-entrypoint.sh`, `backend/app/metrics/store.py`,
`backend/app/executor/service.py` (calls the moved check), `docker-compose.yml`, `docker-compose.build.yml`,
`Makefile` (the `.env` rule), `.env.example`, `tools/stacks/dev.env` and `e2e.env`, `megoocolab.toml` (the `test`,
`image` and `stack` sets), `tools/test-services/docker-compose.image.yml`, `README.md` (the new service and its two
`.env` lines), `AGENTS.md` (the gateway's role URL of the test set, its grants, the new suite) and the tests named
under Testing.

## Data and interfaces

**Migration `0026_gateway_grants.py`.** No table. To `megooitadmin_gateway`:

| Table | Grant | For |
|---|---|---|
| `servers`, `server_groups`, `server_tags`, `server_status` | SELECT | `list_servers`, `get_server` |
| `metrics`, `metrics_1m`, `metrics_1h` | SELECT | `query_metrics`, the newest readings |
| `role_grants` | SELECT | the person's roles |
| `users` | SELECT on `id`, `name`, `platform_role`, `disabled_at` only | the person, for the event and the rule |
| `secrets`, `secret_grants` | SELECT | `list_secrets`, the secret check |
| `audit_log` | INSERT | the events |
| `audit_chain_head` | SELECT, UPDATE | the audit chain, as for the collector and the executor |

`downgrade` revokes them. `GATEWAY_GRANTS` and `GATEWAY_COLUMN_GRANTS` gain them. Nothing on `secret_values`,
`secret_usage`, `executions`, `agent_messages` or any credential table.

**The session token.** `<agent session ID as a UUID>.<64 hexadecimal characters>`. The MAC is HMAC-SHA-256 with
`GATEWAY_SESSION_KEY` over a fixed prefix and the ID. `tokens.make(key, session_id)` and
`tokens.session_of(key, token)` (the ID, or nothing).

**`POST /mcp`** speaks MCP: `initialize`, `tools/list` and `tools/call`. Every request needs a session token.
`GET /health`, without a token: 200 while the database answers.

**The tools.** All `platform_read`. A `server` argument is a name or an ID.

| Tool | Arguments | Answer |
|---|---|---|
| `list_servers` | `group`, `tags`, `os`, `state`, all optional | `servers`: up to 200 of `{id, name, group, os, role, tags, state, reason, since, last_sample_at, host_key_state}`, by name; `truncated` |
| `get_server` | `server` | The same fields, and `latest`: `{time, cpu, mem, load, disk: {mount, percent}, rx, tx}`, each empty without a sample in the last five minutes |
| `query_metrics` | `server`; `metrics` (1 to 16 of the 23 names); `last` (such as `30m`, `6h`, `7d`) or `start` and `end`; `max_points` (1 to 360, default 60); `instance`, optional | `start`, `end`, `step_seconds`, `source` (`raw`, `1m` or `1h`), `lines`: up to 50 of `{metric, instance, min, avg, max, last, time: […], avg_points: […]}`; `truncated` |
| `list_secrets` | `server`, optional | `secrets`: `{name, description, type, env_var, servers: [names]}`, by name |

`query_metrics` picks the finest store that still holds the whole window (raw within 48 hours, 1-minute within 30
days, else 1-hour) and the smallest step that gives at most `max_points` points, never finer than the store's own.
Averages over rollups are weighted by their sample counts, as the charts do.

**Refusals**, as `{"error": "<reason>"}`: `invalid_arguments`, `server_not_found`, `unknown_metric`,
`window_too_old` (it starts before the 13 months kept), `unknown_tool`, `record_failed`.

**The decision model's interface** (`classifier/model.py`): `async classify(command) -> {server_read, change,
destructive: probability} | None`, with nothing returned for "no answer". This task ships no implementation but the
tests' fake; the gateway passes none.

**Settings** (`backend/app/core/config.py`):

| Variable | Default | Notes |
|---|---|---|
| `GATEWAY_SESSION_KEY` | unset | The gateway only, and later the worker. At least 32 characters; the gateway does not start without it. Never in a repr. |
| `GATEWAY_PORT` | 8200 | |
| `DATABASE_GATEWAY_URL` | unset | The backend's entrypoint only, for the role's password. |

`.env` gains `POSTGRES_GATEWAY_PASSWORD` and `GATEWAY_SESSION_KEY`, written by `make up` like the other passwords and
tokens; an older `.env` gets the missing lines appended. The dev, e2e and stack sets carry throwaway values.

**Audit.** The actor is the agent (`Actor.agent` with the session, the profile's name and the model); `on_behalf_of`
is the person; the context holds `agent_session_id` and `tool_call_id`, and `server_group_id` when the call names
one server; the target is that server; `risk_class` is set.

| Action | When | Result | Detail |
|---|---|---|---|
| `tool_call.run` | The tool answered | success | `tool`, the checked arguments, counts (`servers`, `lines`, `secrets`), `truncated` |
| `tool_call.failed` | Bad arguments, an unknown server, metric or tool, a window too old | failure | `tool`, `reason`; for bad arguments the argument names only, never their values |
| `tool_call.blocked` | A server the person does not see | failure | `tool`, `reason: not_visible`, the server's ID |
| `gateway.access_denied` | A refused token or agent session | failure | The reason (`invalid_token`, `session_ended`, `person_disabled`) and the caller's address; never what was sent. Actor: the system component `gateway` |

## Error handling and edge cases

- **No key, or a short one:** the gateway does not start, and the message names the variable. Compose restarts it;
  every other service keeps working.
- **A token for a session that ended, or whose person was disabled:** 401 at the next call, with the event.
- **A person whose role was taken away:** the next call sees fewer servers; a call that names a lost server is
  `blocked`.
- **A server the person does not see** and **a server that does not exist** give the agent the same
  `server_not_found`. The first is recorded `blocked` with `tool_call.blocked`, the second `failed`.
- **An unknown tool name:** `unknown_tool` and a `tool_call.failed` event. No `tool_calls` row: the platform gave it
  no risk class, and the name may not fit the column.
- **Bad arguments:** the row keeps the arguments as sent (they are the agent's own text); the event keeps only their
  names, because an event may hold no float.
- **The record cannot be written** (the audit chain stayed locked, the database is down): the agent gets
  `record_failed` and no data. A tool call never answers without its record.
- **Arguments or a request body that is too large** (over 256 KiB): refused before anything is read.
- **`query_metrics`:** `start` after `end`, `end` in the future, or both `last` and `start`: `invalid_arguments`. A
  window that reaches past a store's retention reads the next coarser store. More than 50 lines: the first 50 by
  metric and instance, and `truncated`. A server without samples: no lines.
- **`list_servers` over 200 rows:** the first 200 by name, and `truncated`; the agent narrows with a filter.
- **`list_secrets` with a `server` the person does not see:** as for any tool, `server_not_found` and `blocked`.
- **A secret's description** is shown as stored. It is a person's text, and it reaches the model.
- **The classifier:** an empty command or one over 16384 characters is refused by the caller's schema (the
  executor's bound), not classed. Text `shlex` cannot split is "cannot be read through": `change` at least. A model
  answer with a missing class, or probabilities that do not sum to about 1, counts as no answer.
- **The gateway's log** holds the agent session's ID, the tool, the outcome and the duration. Never a token, an
  argument's value or an answer.

## Testing

Tests first, as `AGENTS.md` asks. The `test` set gains `TEST_DATABASE_GATEWAY_URL`; the gateway's tests run as that
role.

- **`tests/gateway/test_classifier_rules.py`** (pure): the matrix of the mockup's fourth panel and more, without a
  model. Every forbidden family, each also inside `bash -c`, after `sudo` and as a later part; printing the
  environment with and without a secret named; every destructive and change family; every read-list program; a read
  that redirects to a file; each thing that cannot be read through; unbalanced quotes; the strictest part wins.
- **`tests/gateway/test_classifier_model.py`** (pure, a fake model): a read at 0.9 passes and at 0.89 does not; the
  stricter of the two likeliest classes; the floor wins over a lower answer; the model is never asked for a
  forbidden command; no answer, a timeout, an error and an answer that does not fit all give the rules-alone class;
  the result says whether the model was asked and which rule applied.
- **`tests/gateway/test_tokens.py`** (pure): a made token is accepted; a changed ID, a changed MAC, another key, a
  malformed token and an empty one are not.
- **`tests/gateway/test_gateway_door.py`**: no token, a wrong one, an ended session and a disabled person get 401
  and `gateway.access_denied` and write no tool call; a short key stops the start; health needs no token.
- **`tests/gateway/test_gateway_tools.py`**, which holds the task's "done when": a real MCP client (the SDK's own)
  calls the app over HTTP. `tools/list` names exactly the four tools. Each tool answers for an Owner, an Admin of one
  group and an Operator: a staging-only person sees no production server, metric or secret; a hidden server and a
  missing one answer alike and are recorded differently; `list_secrets` shows a platform secret allowed on a visible
  server, hides one allowed only elsewhere, hides one without an environment variable, and no answer holds a value
  field; `get_server` holds no address, port, account or key.
- **`tests/gateway/test_gateway_metrics.py`**: `last` and `start`/`end`; the store picked at 48 hours and 30 days;
  at most `max_points` points; the summary against known samples; the line cap; the refusals.
  **`tests/metrics`**: the charts' existing tests still pass on the rebuilt `read_series`.
- **`tests/gateway/test_gateway_record.py`**: each outcome writes its row and its event in one transaction, with the
  agent as the actor and the person in `on_behalf_of`; a failed record gives no answer; an event holds no read data.
- **`tests/gateway/test_secret_check.py`**: each of the four reasons, per server; names in another case match; two
  servers where one lacks the grant. **`tests/executor`**: the executor's tests still pass on the moved function.
- **`tests/security/test_gateway.py`**, a new suite of `make test-security`: a canary secret's value appears in no
  tool answer, tool call row or event; the gateway's role cannot select `secret_values`, `agent_messages` or the
  other columns of `users`, and cannot insert an execution; every route of the gateway's app is pinned, as the
  executor's are in `test_audit_coverage.py`.
- **`tests/security/test_db_privileges.py`**: `GATEWAY_GRANTS` and `GATEWAY_COLUMN_GRANTS` with the new grants.
- **`tests/test_migrations.py`, `tests/test_settings.py`, `tests/test_db_roles.py`, `tests/test_makefile.py`**:
  `0026` down and up; the three settings; the gateway role's password step; `make up` adds the two lines and still
  no `EXECUTOR_TOKEN`.
- **`tests/test_container.py`** (`-m docker`): the image runs the gateway, which answers health; its role signs in.
- **`tests/test_stack.py`** (`-m stack`): ten services; the gateway is on `core`, `sandbox` and `exec` only, mounts
  no volume and runs the backend's image as its own role; only it holds `GATEWAY_SESSION_KEY`; the backend sets the
  gateway role's password and does not hold it; the endpoint answers 401 without a token on `gateway-core` and
  `gateway-sandbox`, and nothing answers on the gateway's `exec` address.

The focused suites run per step. The full backend suite, the image set, the stack set and `make test-security` run
once, on the plan's last step.

## Risks

- **The session key leaks.** See the first locked decision. A token used from an address that is not the worker's
  would show in the events' source.
- **An agent session that is never ended keeps its token good.** Until the worker ends sessions reliably, an old
  token still reads on behalf of its person. The worker's task must end them; a count of open sessions older than a
  day would show it.
- **Every tool call takes the audit chain's lock.** A busy agent, or several, could meet the 5-second limit beside
  the other writers. `record_failed` answers and `AuditChainBusy` in the gateway's log would show it.
- **A command written to hide what it does** (`x=/; rm -rf $x`) can pass as `change`. The admin who reads the exact
  command stays the control. This holds for every classifier.
- **A wrong rule.** A destructive command the tables miss is classed `change` until the model is connected, and one
  admin approves it instead of two. The test matrix pins the families the PRD names; a miss would show in review of
  an approval's class.
- **The model, once connected, can be steered** by a command's text, and its answers can shift with its version. The
  floor and the forbidden rules do not depend on it. The follow-up task owns its tests.
- **Inventory, metrics and secret names reach the model's provider** through the agent. Addresses, accounts and keys
  are left out; a secret's description is not.
- **Operators learn secret names and descriptions** through an agent. The person accepted it; a description that
  holds something sensitive would be the harm.
- **The gateway's container holds the whole backend's code**, though none of its credentials: only its own database
  role and the session key. Its own image stays possible, as for the executor.
- **The `sandbox` listener has no caller yet.** It is tested by a request from the gateway's own container; a real
  sandbox container meets it first in Phase 5.
- **The SDK changes between its two API generations.** The version is pinned, and the gateway uses only the
  low-level server and the HTTP transport.

## Deferred

- **The real connection to a decision model**: the provider, the client, the API key's home, the gateway's way out
  and the timeout. Reopens with the follow-up task of this design.
- **Editing the rules from Settings** (PRD §14.3 lists "risk rules"). Reopens if admins need to change a table
  without a release.
- **What tool rows of secret grants mean.** Reopens when a second tool takes secrets, or when the Secrets page gains
  a tool picker.
- **An expiry time inside the session token.** Reopens if open sessions pile up.
- **A server's address in the agent's view.** Reopens if agents keep proposing commands only to learn an address.
- **A list of servers per agent session.** Reopens with the agent loop and the chat, as MITA-45 said.
- **A limit on tool calls per agent session** (`agent_profiles.max_commands`, a rate). Reopens with the worker.
- **Redacting tool answers.** The four tools read no server output. Reopens with `read_logs` and `run_command`.
- **`EXECUTOR_TOKEN` for a real instance, and the approval check inside the executor.** Reopens with `run_command`;
  the check comes first, as MITA-42 said.
- **The gateway's own image.** Reopens if the security review (Phase 8) asks for a smaller container.

## Open threads

- **The PRD's wording** no longer matches in three places: §3.6 and §3.8 give the gateway its own build in
  `./gateway`; §10.2 lists tools among what a secret is allowed for, while §13 does not; and nothing says how a
  caller signs in to the gateway or how a risk class is decided. The PRD should be revised.
- **Where the command's text may go.** The decision model is a hosted service, and PRD §7.3 keeps a self-hosted
  model for groups whose data must not leave the building. Whether such a group's commands may be sent to the
  decision model was not decided; it belongs to the follow-up task.

## Out of scope

`run_command`, `read_logs`, `list_processes` and the file tools; creating approvals and reading the allowlist; any
call to the executor; the real decision model's client (the follow-up task); the worker, the agent loop and the code
that hands a session token to an agent; the knowledge base, playbook, report and desktop tools; editing risk rules;
the approvals API, the inbox and the chat; the Audit page; any screen.
