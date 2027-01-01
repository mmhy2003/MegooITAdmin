# Working in MegooITAdmin

Rules for coding agents working in this repository. The owner gives short instructions ("push", "release", "1");
this file says what each one means here. [docs/releasing.md](docs/releasing.md) is the full reference for releases.

## Branches

- `develop` is where work lands. `main` changes only on a release, and stays GitHub's default branch.
- Start every piece of work on its own branch off an up-to-date `develop`: `feat/…`, `fix/…` or `docs/…`.
- Never commit straight to `develop` or `main`, and never force-push either of them.
- In a MegooColab task, the branch MegooColab created (`megoo/<KEY>-…`) is the work branch. Don't create another.

## Finishing work

- When the work is done and its checks pass, offer exactly these choices, then wait for the answer:

  ```
  1. Merge back to develop locally
  2. Push and create a Pull Request
  3. Keep the branch as-is (I'll handle it later)
  ```

  - "1" means `git merge --no-ff <branch>` into `develop`, run the checks again on the result, then delete the
    branch. It does not push.
  - "2" means push the branch and open a pull request into `develop`.
  - "3" means leave the branch as it is.
- **Push only when the owner says "push"**, and **release only when the owner says "release"**. Neither is implied
  by a merge, or by an earlier "push" or "release" for other work.
- In a MegooColab task, MegooColab's workflow finishes the work with a pull request into `develop`. Don't offer
  the choices above.

## How to work

- A change to what people see (a page, a dialog, a layout) gets a mockup first. Build it only after the owner
  approves the mockup.
- Write the test first and watch it fail, then make it pass. A bug fix starts with a test that reproduces it.

## Commits

- Subject: `type(area): what changed`, as a plain sentence, for example
  `feat(inventory): an admin can register a server`. Types: `feat`, `fix`, `docs`, `test`, `refactor`, `chore`.
- Body: why the change was needed, in plain sentences.
- Merges keep git's message: `Merge branch '<branch>' into develop`.
- A release commit is `release: MegooITAdmin X.Y.Z`.

## Checks

Run these before any merge:

- **Backend** (`backend/`): `megoocolab-runner services run test -- uv run pytest -q -n auto`, then the container
  start-up tests: `megoocolab-runner services run image -- uv run pytest -m docker`. The `test` set starts
  PostgreSQL with TimescaleDB and pgvector, Valkey, Meilisearch, the fake server, the fake desktop and
  `guacd`, and sets `TEST_MEILI_URL` and `TEST_MEILI_MASTER_KEY` for Meilisearch (the `meili_master` fixture),
  `TEST_DATABASE_COLLECTOR_URL` for the collector's role, `TEST_DATABASE_LOGS_URL` for the logs worker's role,
  `TEST_DATABASE_EXECUTOR_URL` for the executor's role, `TEST_DATABASE_GATEWAY_URL` for the gateway's role,
  `TEST_DATABASE_AGENT_URL` for the worker's role, `TEST_DATABASE_RELAY_URL` for the model relay's role and
  `TEST_DATABASE_INDEXER_URL` for the indexer's role. The `image` set sets `IMAGE_EXECUTOR_DATABASE_URL`,
  `IMAGE_GATEWAY_DATABASE_URL`, `IMAGE_AGENT_DATABASE_URL`, `IMAGE_RELAY_DATABASE_URL` and
  `IMAGE_INDEXER_DATABASE_URL` too.
  The tests set `RECORDING_SWEEPER=false`, so the hourly sweeper that deletes recordings past their group's retention
  does not start, and `APPROVAL_SWEEPER=false`, so the sweeper that marks undecided approvals past their time expired
  does not start either; the tests of each call `sweep()` themselves. They set `KB_SUMMARIES=false` and
  `KB_FACTS=false` too, so the two knowledge base loops do not start: the one that writes a summary of each ended agent
  session and the one that keeps the servers' facts fresh. Tests call `summaries.run_pass()` and `facts.run_pass()`
  (`app/kb/`) themselves.
  Under `-n` each worker past gw0 starts its own copy of the test set (`test-1` … `test-7` in `megoocolab.toml`),
  so 8 workers at most: a larger `-n` stops before any test. Whole files go to one worker. A focused run of one or
  a few files goes without `-n`. Nobody starts a `test-K` set by hand; one left held by a killed run is removed
  with `megoocolab-runner services clean`. `make test-security` runs with `-n auto` too.
- **Frontend** (`frontend/`): `npx tsc --noEmit`, `npx eslint <changed files>` and `npm test`, then the image
  check: `megoocolab-runner services run web -- npm run test:image`.
- **Stack** (`backend/`): `megoocolab-runner services run stack -- uv run pytest -m stack`. It starts the whole
  Compose stack, built from this checkout through `docker-compose.build.yml`, and checks it through Caddy. `make test` runs the backend, frontend and stack checks in one go.
  The `stack` set passes six throwaway vault door tokens (`VAULT_TOKEN_BACKEND`, `VAULT_TOKEN_COLLECTOR`,
  `VAULT_TOKEN_LOGS`, `VAULT_TOKEN_GATEWAY`, `VAULT_TOKEN_AGENT`, `VAULT_TOKEN_INDEXER`, in `megoocolab.toml`): only
  the executor holds all six, and each caller only its own as `VAULT_TOKEN`. The checks prove that the internal `vault`
  network holds exactly the executor and its six callers (the backend, the collector, the logs worker, the gateway, the
  agent worker, service `agent`, and the indexer), that `vault-door:8101` answers
  there and not on the executor's `servers` or `exec` address, that the collector and the logs worker cannot reach
  `executor-door`, that no caller holds `AUTH_SECRET_KEY`, and that no
  container's log holds a canary after a code sign-in and a terminal. `meilisearch` is on `core` only, with its data in
  `meili_data`, in a folder named after its version. The backend and the indexer get `MEILI_MASTER_KEY`, work their own
  key out of it at their start and drop it: the checks prove that neither running process holds it, and that the
  backend does not wait for `meilisearch`. Two more checks prove that `/api/search` finds a server created through
  Caddy, and that no container's log holds a searched word, also while the backend is down and Caddy logs the request
  itself. The `model_egress` network, which has a route
  out, holds only the gateway and the agent worker: the stack set's `decision-stub` (`backend/tests/decision_stub.py`)
  stands in for the decision model there, and its `embedding-stub` (`backend/tests/embedding_stub.py`, port 8092, with
  `decision_stub.py` mounted beside it) for the embedding model: related words give near numbers. It is on `servers`
  too, where the backend reaches it for the Owner's Test. A container on `sandbox` reaches neither of them, nor the
  internet. Its `model-stub` (`backend/tests/model_stub.py`, port 8091) stands in for an agent profile's model,
  playing the staged incident when a person sends alert evidence, the knowledge base's tour when a person's text
  holds `knowledge base: <query> | <query> | <group>`, and the tour otherwise: the done-when check starts an agent
  session whose model lists the servers and proposes `uptime` on the fake server, approves it, and waits for the
  transcript's output and reply. The knowledge base's done-when
  (`test_an_agent_finds_entries_by_code_and_by_meaning_and_writes_one`) has an agent find one entry by its error code
  and one by meaning, read it and write a third, which waits for review. In the staged incident the stub also uses the
  knowledge base. It follows a resolution it was given and skips the search for the file. It calls `kb_search` first
  when its prompt holds the rules of an ACP agent. When the platform asks for a write-up, it writes a resolution, or
  keeps the one it followed, and calls `resolution_worked`. The stub finds these cases by sentences of the product's
  own texts, and `tests/test_model_stub.py` pins them: change the text in `app/agents/replay.py` or
  `app/agents/write_up_request.py` and the stub's sentence together. The worker holds `GATEWAY_SESSION_KEY`,
  `GATEWAY_URL` and its own role (`POSTGRES_AGENT_PASSWORD`), and its other settings (`AGENT_MAX_TURNS`,
  `AGENT_MODEL_TIMEOUT_SECONDS`, `AGENT_SESSION_IDLE_HOURS`, `AGENT_HEARTBEAT_FILE`) keep their defaults.
  The stack set also adds `docker-compose.sandboxes.yml` (the launcher and the model relay) and
  `tools/sandbox/docker-compose.stack.yml` (the probe agent, and the model stub on `relay_egress`), and passes
  `LAUNCHER_TOKEN`, `RELAY_SESSION_KEY`, `VAULT_TOKEN_RELAY` and `POSTGRES_RELAY_PASSWORD`. With `VAULT_TOKEN_RELAY`
  set the vault door knows seven callers, the model relay the seventh. These checks need Docker Engine 28 or newer. They
  start a probe sandbox through the launcher (`python -m app.agents.sandbox_check` in the agent worker) and prove it
  reaches only `gateway-sandbox:8200` and `model-relay:8400`: no other container of the stack, no internet, not the
  model stub and not the Docker host.
  The stack set also builds the test agent (`tools/sandbox/test-agent`), a small ACP agent whose model is the model
  stub, and the launcher lists it as `test` with `LAUNCHER_TEST_AGENT`. The ACP done-when check
  (`test_an_acp_agent_completes_a_session_using_only_gateway_tools`) writes an ACP profile with SQL, starts an agent
  session through the API, approves its `run_command` proposal and finds the transcript's rows, each tool row linked
  to the gateway's tool call, and the tokens of the usage count. It also finds an agent session refused at
  `max_commands`, one ended at its token budget, and no sandbox left.
  The stack set also builds the four agent images from `agents/<name>/` (Claude Code, Codex, omp, Hermes), and the
  done-when `test_each_acp_agent_starts_a_session_in_its_sandbox` runs each against the model stub, which speaks
  Anthropic Messages, OpenAI Chat Completions and OpenAI Responses. The sandbox suite pins a sandbox's four
  variables (`MEGOO_RELAY_URL`, `MEGOO_RELAY_TOKEN`, `MEGOO_GATEWAY_URL`, `MEGOO_MODEL`) and the agent's home
  `/home/agent`.
  To change an agent's pin, edit `ARG AGENT_VERSION` in `agents/<name>/Dockerfile` and its version in
  `backend/app/agents/acp_agents.py` together, plus Codex's `CODEX_VERSION`, omp's two `OMP_SHA256_*` and Hermes's
  image digest when they change with it. Then run, from `backend/`,
  `megoocolab-runner services run stack -- uv run pytest -m stack -k each_acp_agent`.
  `tests/test_agent_images.py` keeps `acp_agents.py`, the `agents/*` folders and their pins, the launcher's list and
  the Compose files equal; `tests/test_workflows.py` keeps the release's images equal to them.
  Phase 5's exit, `test_each_agent_fixes_a_staged_fault_through_the_same_gate`, stages MITA-53's fault on
  `fault-lab` (the fake server again, its commands run as `megoo-run`, sampled each second) five times: for the
  LiteLLM agent and for each of the four ACP agents. The served model stub plays the incident policy
  (`backend/tests/incident.py`, mounted beside it) when a person's message carries alert evidence; the
  dev and e2e stacks get the same stub. An Operator sends the alert, the group's Admin approves each proposal, an
  Auditor follows the chain, and every run must show 3 proposals, 4 approvals and 4 executions. An ACP agent must call
  `kb_search` before its first proposal. `test_a_staged_fault_that_comes_back_takes_fewer_steps` stages the fault
  twice more for the LiteLLM agent. The first session ends in between and leaves a resolution, which the second
  session is given. The second run must need fewer proposals and fewer model calls.
  `test_an_acp_agent_searches_first_and_writes_its_resolution` checks the search and the write-up of an ACP agent,
  with the test agent. The run ends with the record "Staged fault by agent, against the model stub": one row per
  agent, and one for each time the fault came to the LiteLLM agent, `litellm, first time` and `litellm, second time`
  (solved, proposals, approvals, executions, model calls, tokens in and out, seconds), printed at the end of pytest's
  output, written to `backend/staged-fault-record.md` (ignored by git) and shown in the CI `stack` job's summary. Its
  tokens are the stub's
  11 and 7 per answer: a count of model calls, not a cost. Run it alone, from `backend/`, with `megoocolab-runner
  services run stack -- uv run pytest -m stack -k staged_fault`. Each run keeps `fault-lab` busy with 75 idle processes
  started before the runaway and 75 after it, so the process list's runaway row sits in the middle of a long answer:
  Codex cut such an answer in the middle until its start script set `tool_output_token_limit` (65536, about the
  gateway's largest answer). The backend tests set `VAULT_RESEAL=false` and point the callers' vault door client at the
  vault door app in-process (the `vault_door` fixture).
- **Security suites**: `make test-security`. It runs the audit-coverage, audit-tamper, database-privilege,
  auth-coverage, auth-events, permission-coverage, access-events, host-key-pinning, server-setup, process-actions,
  socket-coverage, remote-access, vault-storage, secret-leak, secret-api, canary, approval-bypass, server-paths,
  staged-fault, audit-access, gateway, search-keys, search-access and sandbox suites. The search-keys suite
  (`tests/security/test_search_keys.py`) checks that the search key searches the live indexes and does nothing else,
  and that the indexer's key manages no keys and touches no other index. The sandbox suite
  (`tests/security/test_sandbox.py`) checks that a sandbox's shape holds no mount, device, capability, port or host
  namespace, that no message from the worker changes more than the name, the labels and the relay token, and that the
  launcher imports nothing of the database or the vault. The audit-access suite (`tests/security/test_audit_access.py`)
  calls every `/api/audit` read route as each role and finds no event outside the reader's scope, and a hidden event
  answers as a missing one.
  The search-access suite (`tests/security/test_search_access.py`) searches as each role through `/api/search` and the
  real Meilisearch, and finds exactly what the role's pages open, whatever the text and the filters say.
  The socket-coverage suite pins every WebSocket route, `WS /api/ws/agent-session` included. The approval-bypass
  suite (`tests/security/test_approval_bypass.py`) tries, as the executor's role and as the owner,
  every way the design names to insert an execution without an approved, unexpired approval for the same server,
  command and secret names, or a live allowlist entry for the same server and command with no secret. It also checks
  that an approval is used once (two connections too), that only a pending approval changes and approved is final,
  that a destructive approval needs a different second approver or a second factor, that executions and allowlist
  entries keep their content, and which role may insert, decide or delete what. It also tries an execution of
  another kind or for another tool call than its approval, and repeats every bypass as a request to the executor's
  door, which answers 409 and inserts nothing. It also refuses an execution for a tool call that has ended (`run`,
  `rejected`, `blocked`, `failed`), for both bases, at the database and at the door (`why: tool_call_ended`).
  `tests/security/test_approval_bypass_tools.py` tries the gateway's five server tools over MCP, as the agent worker
  calls them: left waiting, rejected, expired, approved only after the caller left, and edited. It also tries a
  proposal on two servers with one row approved, a destructive proposal with one approval of two, people who may not
  approve, and a forbidden command. Nothing runs and no one signs in on the fake server.
  `tests/security/test_server_paths.py` pins every caller of `open_connection()` and `guac.open_connection()` as
  gated, a person's, a platform read or a fixed check, and the modules that may import the executor door's client.
  Phase 7 declares playbook runs and jobs there, as gated, and gives them cases. The staged-fault suite
  (`tests/incident.py`, `tests/security/staged_fault.py`, `test_staged_fault.py`) proves Phase 4's exit in-process
  against the real fake server: a runaway process (`tools/fake-server/runaway-writer`) fills its disk, the
  in-process collector fires a disk alert, and an Operator sends it to the assistant. A policy model finds the file
  and the process from the tools' answers, and the group's Admin approves its three proposals: four approvals, four
  executions and four sign-ins of `megoo-run`. The alert resolves, and an Auditor follows the chain from the alert to
  the last execution.
  The canary suite (`tests/security/canary.py`, `test_canary.py`) plants a fresh canary of every vault-held kind (the
  platform's SSH key, a desktop password, a webhook URL, a Telegram bot token, the email
  password, a model key, the embedding model's key, an agent profile's provider key, a recording key,
  authenticator secrets) and an agent secret. It runs every feature that opens one once: a code sign-in and an
  enrolment, a desktop, a channel test and a delivery, a terminal and its replay, a connection test, a collector stream,
  a log source, an execution, a proposal naming the agent secret, run end to end, and an agent session started through
  the API and answered by the worker's runner (a profile Test, `list_secrets`, an approved `run_command` naming the
  agent secret, a reply), and evidence sent through the API, a secret-like message and the session socket's messages
  (the agent secret in the evidence, a `ghp_` token in a refused message, a streamed reply). It also has an agent write
  an entry that holds an agent secret and a token with `kb_write` and find it with `kb_search`, while the gateway's loop
  prepares it: neither reaches the embedding model, whose key goes only into the Authorization header. It also plants
  canaries in the knowledge loop. A secret typed in a session is in no interaction summary, not even a part of it in
  the title. One in a container's name is in no server's facts. One in the evidence that a resolution worked is stored
  redacted. One in a command, or in a written file, behind a resolution is in no answer to a colleague who reads the
  entry. The text of an entry given to an agent is in no log, event or answer of the chat's API. The words of every
  entry's search vector are one of its places to look. It also asks every opening the collector, the logs worker, the
  gateway, the agent worker and the indexer may not ask. It then works the search outbox off as the indexer does, and
  each of the seven search indexes must hold a document. An Owner then searches `/api/search`: a word beside an indexed
  secret brings back its marker, never its value. It finds no form of any canary in any table, any document of
  any search index (one being built included), audit event, log record, API answer, vault door refusal, prompt sent to
  an agent's model, transcript row, session socket message, Valkey key or message, and no file in the old SSH key
  folder; the provider key reaches the model only in the Authorization header, and through the model relay it leaves the
  relay only towards the provider. Every credential column holds only sealed blobs, only `app/vault/legacy.py` calls
  `auth_key()`, and only the re-seal imports it. The secret-API suite sends a canary value through every secrets route
  and refusal and finds it in no answer, event, log or table; no response model has a value field; and a secret created
  through the API is injected by the executor and its use shows in the usage log. The secret-leak suite runs commands
  through the executor's door and checks that an injected value stays out of
  `ps`, `/proc/<pid>/cmdline`, the shell history and every file on the server, the returned output in any common
  form, every table, the executor's logs, and a value cut across the cap. The vault-storage suite covers
  the vault's tables: only `megooitadmin_executor` selects `secret_values.wrapped_key` and `ciphertext`, the API
  seals a value but never opens it, a stored canary appears nowhere in the database, and a group secret stays on
  its group's servers. No vault door call returns the commands key, and only the executor's role selects its sealed
  blob. The remote-access suite covers the terminal (`WS /api/ws/terminal`), the Owner's watch
  socket (`WS /api/ws/terminal/watch`) and the recordings: encrypted pieces in `session_recording_chunks`,
  replayed only by Owners and Auditors. It also covers the Files panel's routes
  (`/api/remote-sessions/{id}/files…`): only the session's own person and sign-in, the File transfer switch,
  normalized paths, and no file content in events. It covers desktops the same way: `WS /api/ws/desktop` (Connect
  desktop, no `guacd` connection on a refusal, no password in clear anywhere, no file or pipe stream from the browser
  to `guacd`, no clipboard in a recording or an event), its watch socket (`WS /api/ws/desktop/watch`), desktop
  recordings, and the Shared drive routes (`/api/remote-sessions/{id}/drive…`): only the desktop's own person, while
  the group's drive switch is on. The host-key-pinning suite covers a Windows server's RDP certificate. The
  process-actions suite also covers unit and container actions: a unit or a container with a protected member, or
  whose members cannot be read, refuses them, and Manage services and containers guards both routes. The gateway
  suite (`tests/security/test_gateway.py`) finds no canary value or session token in any tool answer, tool call
  row, event or log, the five server tools' answers, approvals and events included; the gateway's role cannot read
  `secret_values`, `agent_messages` or people's credentials, and cannot insert an execution or decide an approval;
  and a hidden server answers as a missing one, and so does a server of a group whose rule closes it to the
  session's agent profile, for every tool that names a server, with no canary in its event. It also checks the purposes
  of a session token: an agent's token opens the agent's tools, the platform's only `recall`, and a write-up's only
  `kb_search`, `kb_read`, `kb_write` and `resolution_worked`. Any other tool answers `unknown_tool`, a token whose
  purpose was changed is refused, and an agent's own token stays refused on an ended session while its write-up runs.
  The database-privilege suite also checks that the agent worker's role cannot read a provider key, a tool call, an
  approval, a secret value, a vault key or the platform's SSH key, nor change or delete a transcript row. It covers
  the model relay's role
  `megooitadmin_relay` too: it reads only the columns a relayed request needs and writes only audit events and the
  usage count. For ACP turns the worker reads six columns of `tool_calls` (`id`, `session_id`, `tool`, `arguments`,
  `state`, `created_at`) and the usage count, and for write-ups two more (`risk_class`, `finished_at`); the gateway
  reads three columns of `agent_messages` (`session_id`, `role`, `created_at`) and the profile's `max_commands`; the
  relay writes the usage count and reads the profile's `token_budget`. The suite checks what stays denied: approvals,
  `tool_calls.detail`, `agent_messages.content` and
  the profile's other columns. The indexer's role `megooitadmin_indexer` reads only the columns a search document
  needs, never a secret's value, a password hash, an authenticator's secret, a provider key, a recording key or a
  command's output, and writes only the search tables and audit events.
  The canary suite also runs an ACP turn: the provider key leaves the relay only towards the provider, and the
  agent session's token and its relay token are in no row, event or log.
- **Release tools** (repository root): `uv run --project backend pytest tools/release`, then
  `python tools/release/versions.py check`. `make release-check` runs `check` and `plan` and belongs to a release
  (step 6 below), because `plan` passes only there.

A check applies once its part is in the repository. While a part is missing (a directory that holds only
`.gitkeep`, a Makefile target that doesn't exist yet or says its part is not in the repository yet), skip its
check and say which checks you skipped and why. Never report a skipped check as passed.

CI (`.github/workflows/ci.yml`) runs all of these checks on every pull request into `develop` and on every push to
it, and the Release workflow reuses it. It installs the `megoocolab-runner` version set in `MEGOO_RUNNER_VERSION` in
that file. CI does not replace the checks above: run them before you push.

## Migrations

- Alembic revisions are numbered, not hashed: `0001_initial.py`, `0002_add_users.py`.
- Generate and try migrations only on the scratch database `megooitadmin_migrate`, never on the dev database and
  never inside a running container. The `migrate` service set starts that database, empty, in this worktree's own
  container, and removes it when the command ends. Run these from `backend/`.
- Create each migration with the next number: `make migration name=add_users`. It runs, from `backend/`:
  `megoocolab-runner services run migrate -- sh -c 'uv run alembic upgrade head && uv run alembic revision --autogenerate --rev-id 0002 -m "add users"'`
- Before committing, check that the migration goes down and up again:
  `megoocolab-runner services run migrate -- sh -c 'uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head'`
- A migration that creates a table grants `megooitadmin_api`, the role the backend serves as, what the table needs
  (nothing more), and adds the table to `API_GRANTS` in `backend/tests/security/test_db_privileges.py`. A table
  without a grant stays closed to the backend. A table the collector needs is granted to `megooitadmin_collector`
  in its migration too, and declared in `COLLECTOR_GRANTS` (column grants in `COLLECTOR_COLUMN_GRANTS`).
  A table the executor needs is granted to `megooitadmin_executor` in its migration and declared in
  `EXECUTOR_GRANTS` (column grants in `EXECUTOR_COLUMN_GRANTS`). The worker's role `megooitadmin_agent` and the
  gateway's role `megooitadmin_gateway` come from migration 0024, created without login. The gateway's role now signs
  in: the entrypoint gives it the password of `DATABASE_GATEWAY_URL`, for the gateway service MITA-46 adds. The
  worker's role signs in too: the entrypoint gives it the password of `DATABASE_AGENT_URL`. A table either needs is
  granted in its migration and declared in `AGENT_GRANTS` or `GATEWAY_GRANTS` (column grants in `AGENT_COLUMN_GRANTS`
  or `GATEWAY_COLUMN_GRANTS`) in `backend/tests/security/test_db_privileges.py`. The model relay's role
  `megooitadmin_relay` comes from migration 0036; the entrypoint gives it the password of `DATABASE_RELAY_URL`. A
  table it needs is declared in `RELAY_GRANTS` (column grants in `RELAY_COLUMN_GRANTS`). Migration 0037's
  `agent_session_usage` is declared in `RELAY_GRANTS` and `AGENT_GRANTS`. Migration 0038 renames
  `agent_profiles.launch_command` to `agent` and rebuilds its check. The indexer's role `megooitadmin_indexer` comes
  from migration 0042; the entrypoint gives it the password of `DATABASE_INDEXER_URL`. A table it needs is declared
  in `INDEXER_GRANTS`, and a column a search document needs in `INDEXER_READS`.

## The search index

Meilisearch holds a copy of PostgreSQL, one document per item. Triggers note each change in `search_outbox`, and the
indexer (`backend/app/indexer`) builds the document from the current rows.

- **To index a new table**, change these together:
  1. The index: a new kind of item (an entity) joins an index of `INDEXES` in `app/search/indexes.py`, or gets a new
     one there. `INDEX_OF` in the same file names the entity's index.
  2. The builder: a function in `app/indexer/documents.py`, and the entity in `BUILDERS`, `_KEYS` and, when not every
     row has a document, `_all`.
  3. The reader rule: a function in `app/search/readers.py` that names who may find the document. It follows the rule
     of the item's page. When a page's rule changes, change it here too.
  4. The migration: the triggers (`search_outbox_add`, see 0043) for every column a document shows, with `hide` on a
     change that takes rights away; `SELECT` for `megooitadmin_indexer` on the columns the builder reads, and no other;
     and `search_outbox_entity_check` with the new entity, which also joins `ENTITIES` in `app/search/models.py`.
  5. The answer of `GET /api/search`: the entity in `SearchType` in `app/search/schemas.py`, and the fields a result
     shows in `DETAILS` in `app/search/results.py`. No other field of the document leaves the backend.
- **What fails when a part is missing** (`backend/tests/`):
  - The trigger: `test_every_table_the_indexer_reads_has_a_trigger` in `indexer/test_triggers.py`, unless
    `UNTRIGGERED` there says why the table needs none. A trigger without a case fails
    `test_every_trigger_has_a_case`.
  - The grant: `security/test_db_privileges.py` when `INDEXER_READS` and the migration differ. A builder that reads a
    column without a grant fails in every test that builds the document as the indexer's role.
  - The reader rule: `indexer/test_readers_match_pages.py` compares each index with what its page opens. An index
    without a page there, or an entity without a document in its world, fails too.
  - The entity's life: `indexer/test_outbox.py` wants each entity of `INDEX_OF` added, changed and deleted.
  - The answer: `search/test_results.py` wants `SearchType`, `DETAILS` and `INDEX_OF` to name the same types.
  - A new index: `search/test_indexes.py` lists the seven names, and the canary suite wants a document in each.
  - No test notices a table that none of these parts names. Decide in the design whether search shows it.
- **Raise an index's `version`** in `app/search/indexes.py` whenever its settings or its documents change, the reader
  rule included. The indexer then rebuilds it at its next start. Without that, old documents stay as they were.
- **Meilisearch's version** is written in two Compose files, twice in each (`image` and `MEILI_DB_PATH`):
  `docker-compose.yml` and `tools/test-services/docker-compose.meilisearch.yml`. Change all four together:
  `test_meilisearchs_data_folder_carries_its_version` (the stack checks) compares them.

## Safety

- Docker: start containers for checks only with `megoocolab-runner services run`. It gives this worktree its own
  `megoo-…` containers and removes them when the command ends. Apart from those, use only the `megooitadmin-dev`
  and `megooitadmin-e2e` Compose projects. Start them with `make up STACK=dev` and `make up STACK=e2e`, and pass
  the same `STACK=` to `down`, `logs`, `migrate` and `shell-backend`. Never run one of these targets without
  `STACK=`: it then acts on the owner's real instance. Never stop, remove or change any other container. A
  `megooitadmin` project and its `megooitadmin-*` containers are the owner's real instance.
- Never run `make upgrade`: it pulls new images and restarts the owner's real instance. It refuses `STACK=`; a dev
  or e2e stack takes `make up STACK=…` again.
- Never read files that hold credentials or secrets (`.env` files, tokens, keys).
- Never connect to a managed server. Use the fake-server fixture (containers with sshd) instead.
- The test set starts its own fake server. `make up STACK=dev` and `make up STACK=e2e` start one too and authorize
  that stack's key on it: register it as address `fake-server`, port 22. `make fake-server-swap STACK=dev` gives
  it new host keys. Never run `fake-server-swap` without `STACK=`.
- The test set also starts its own fake desktop (`tools/fake-desktop`): an X screen served over RDP with NLA by
  FreeRDP's shadow server (account `desk`, a self-signed certificate) and over VNC by x11vnc, with `guacd` in its
  network, so both reach it at `127.0.0.1` on `RDP_PORT` and `VNC_PORT`. Its passwords are throwaway values of the
  fixture, in `tools/fake-desktop/entrypoint.sh`. The stack set and `make up STACK=dev|e2e` start one too, with
  `guacd`, on `servers` and guacd's `desktop_egress` network: register it as address `fake-desktop`, either as a
  Windows server on port 3389 (RDP, desktop account `desk`) or as a Linux server with VNC port 5900. The
  remote-access suite covers the desktop sockets, the desktop recordings and the Shared drive routes against it. Never connect to a real Windows
  server or any other real desktop from the checks.
- The fake server is prepared by `backend/app/ssh/megoo-setup.sh`, like a real one. It has `megoo` plus the wrong
  accounts `megoo-docker`, `megoo-root`, `megoo-nologs`, `megoo-nosudo` and `megoo-wide`, `ops`, a plain
  terminal account without sudo, and `megoo-run`, the command account with full sudo, which the script prepares with
  the tests' commands key (`--commands-key`).
- You have no access to production. Don't try to reach it.

## Versioning and releases

MegooITAdmin is released as one product: the backend, workers, gateway, executor and frontend always carry the
same version. Tags are `vX.Y.Z`, and the first release is `v0.1.0`.

The version lives in:

| File | Field |
|---|---|
| `VERSION` | The bare version, `X.Y.Z` |
| `backend/pyproject.toml`, `workers/*/pyproject.toml`, `gateway/pyproject.toml`, `executor/pyproject.toml` | `version` |
| `uv.lock` of each Python package | The package's own entry |
| `frontend/package.json` | `"version"` |
| `frontend/package-lock.json` | Both top-level `"version"` lines |

- The version never changes on `develop` or on a work branch: only in the release commit, on `main`.
- Fixes and small improvements give a patch release (0.1.0 → 0.1.1). Any new feature gives a minor release
  (0.1.1 → 0.2.0). A major release happens only when the owner asks, or when an admin has to act during the
  upgrade (ask first).
- Documentation changes alone need no release.
- If the product changed since its last tag, it must carry a new, higher version. The release tooling refuses
  anything else: a lower version would move servers that follow `latest` backwards.

When the owner says "release":

1. **List the changes** since the last tag: `git log vX.Y.Z..develop`. If there are none, stop and say there is
   nothing to release.
2. **Pick the bump yourself** from those changes, and say which one you picked.
3. **Merge:** `git checkout main && git pull && git merge --no-ff develop -m "Merge branch 'develop'"`.
4. **Set the new version** in every file in the table above.
5. **Write the release note** `docs/releases/vX.Y.Z.md`, for the person installing it: one opening sentence, then
   `## New`, `## Improved` and `## Fixed` (leave out an empty one; each item starts with a bold sentence), and
   `## Upgrading` last.
6. **Check:** `git add` the changed files, then `make release-check`. It runs
   `python tools/release/versions.py check` (every file in the table above, the lock files included, carries the
   same version) and `python tools/release/versions.py plan` (the version went up and the release note is in
   git). Both must pass.
7. **Commit and push:** `git commit -m "release: MegooITAdmin X.Y.Z"`, then `git push origin main`.
8. **Bring develop up to date:** `git checkout develop && git merge main && git push origin develop`.
9. **Watch the Release workflow** (`gh run list --workflow Release`, then `gh run watch <id>`) until every job is
   green and the release shows as Latest (`gh release list --limit 1`). Then report the version, what it contains
   and what upgrading needs. If the workflow fails, stop and report it. Never retag, move or delete a tag.

For `v0.1.0` there is no earlier tag and the files already hold `0.1.0`: list `git log develop` in step 1, and
step 4 changes nothing.

If `tools/release/versions.py` or the Release workflow is not in the repository yet, stop and say so.
