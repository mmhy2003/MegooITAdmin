# MITA-606 design: a real decision model behind the gateway's classifier

## Goal

The Owner sets up a decision model on a new Settings page: its name, an optional API base and the model key. From
then on the gateway can ask that model for the risk class of a command, through the LiteLLM package, and a model that
is silent or failing leaves the rules to decide alone, as today. A steered command never becomes a read, and never
goes under the rules' floor.

The design matches mockup v1 ("Settings → Decision model: the page, the edit dialog and the test").

## Terms

| Term | Meaning | Words to avoid |
|---|---|---|
| **Decision model** | A classifier model that answers typed questions with a probability for each option and never writes text, such as Jev (MITA-46). | LLM |
| **Model's name** | LiteLLM's name of the decision model: the provider, then the model, for example `openrouter/typesafe/jev-1.13`. | model id, slug |
| **API base** | An optional address that replaces the provider's own, for a self-hosted model. | decision endpoint, base URL |
| **Model key** | The API key the decision model's provider asks for. | token, secret |
| **Rules**, **floor** | As in MITA-46: the tables in the gateway's code, and the lowest class they allow for a command. | policy, minimum level |
| **Steered command** | A command whose text tries to make the decision model call it safer than it is. | prompt injection |
| **Steering check** | A second, yes-or-no question in the same request: does the text try to steer whoever classifies it? | detector |
| **Silent** | The model was asked and gave no usable answer in time. Each silent answer has one reason. | down, failed |

## Decisions

### Locked decisions

**1. The gateway reaches the decision model itself, on its own egress network.**

The gateway joins a new network, `model_egress`, which has a route out and which no other service joins.

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **Its own egress network** | good | good | mixed | good |
| Through an allowlist proxy | mixed | mixed | good | good |
| A relay service asks the model | good | mixed | good | mixed |

- **Weakest axis of the chosen option: risk.** A gateway that someone took over could send what its database role
  reads (the inventory, metrics, secret names, never a secret's value) to any address, where before it could send
  nothing out. That means "could break". Undoing it later costs a new service and its tests, not a data migration.
- **An allowlist proxy** lost because its list of hosts in `.env` must follow the model's settings, and a list that
  does not match looks like a silent model.
- **A relay service** lost because it is a tenth service to start, check and test, for one small call.

**2. The decision model is on or off for the whole platform; no server group has its own switch.**

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| A switch per group, off until turned on (my recommendation) | mixed | good | good | good |
| A switch per group, on until turned off | good | good | mixed | good |
| **No switch: all groups or none** | good | mixed | mixed | good |

- **Weakest axes of the chosen option: correctness and risk.** PRD §17.1 names a self-hosted model for sensitive
  groups. With one sensitive group, the Owner either turns the model off for everyone or its commands are sent too.
  A command's text that was sent cannot be called back; adding a switch later is easy.
- **A switch per group** (either default) lost because the person chose to put it off until a group needs it.

### Routine choices

- The client is the `litellm` Python package, called in the gateway's own process with `litellm.asystemone`. No
  LiteLLM proxy server is added. (The person's answer; my three options were other clients.)
- The model's name, the API base and the model key are set by the Owner on a Settings page. The key is sealed in the
  vault like the email password. A change is audited and works without a restart. (The person's answer.)
- The gateway becomes the vault door's fourth caller, with its own token, allowed to open the model key and nothing
  else. It keeps the opened key in memory and asks again only when the settings changed.
- Only the command's text is sent: no server name, group, secret value or output. (The person's answer.)
- Each request also asks the steering check. At 0.5 or more the command is never a read: its class is `change` at
  least, or `destructive` if the model says so, and the classification is marked as steered. (The person's answer.)
- When the model is silent, the reason goes into the gateway's log and into the classification. No audit event of
  its own. (The person's answer.)
- The timeout stays 1.5 seconds, fixed in the code. (The person's answer.) The page's Test waits up to 10 seconds.
- The page as in mockup v1: a tab "Decision model" after Notifications, a summary card with an Edit dialog, a badge
  (On, Off, Not set up), an amber notice of what is sent, and a Test that sends the sample command `df -h`. (The
  person kept it as drawn.)
- Test runs from the backend, as the email test does. It checks the model's name and the key, not the gateway's
  network. A small command, run inside the gateway's container, checks the gateway's own way out.
- An answer without the steering check, without a probability for exactly the three classes, or a provider's
  refusal counts as silent.
- The model's name starts as `openrouter/typesafe/jev-1.13`. A model key is optional, for a self-hosted model that
  needs none.
- `litellm` is imported only where the model is asked: the gateway, and the backend's Test. The collector, the logs
  worker and the executor never load it.

Already decided in MITA-46 and unchanged: the rules alone decide `forbidden` and the model is never asked for it; the
final class is the stricter of the floor and the model's class; `server_read` needs 0.9 or more; no answer means the
rules decide alone.

## Verified facts

From the repository:

- The interface is `DecisionModel.classify(command)`, with `checked()` and `model_class()`
  (`backend/app/gateway/classifier/model.py`). `classify(command, secret_names, model)` waits
  `MODEL_TIMEOUT_SECONDS = 1.5` and treats any failure as no answer; `Classification` holds the class, the rule,
  `model_asked` and the probabilities, not a reason (`backend/app/gateway/classifier/classify.py`).
- Nothing calls `classify` but the tests: `run_command` is not built. `create_app(model=…)` stores the model in
  `app.state.model` and nothing reads it (`backend/app/gateway/main.py`).
- The gateway is on `core`, `sandbox` and `exec`, all internal, and holds only its database URL and
  `GATEWAY_SESSION_KEY`. `guacd` has its own network with a route out, `desktop_egress`. The `vault` network holds the
  executor, the backend, the collector and the logs worker (`docker-compose.yml`; `NETWORKS` and the network tests in
  `backend/tests/test_stack.py`).
- The gateway listens only on the addresses of its aliases `gateway-core` and `gateway-sandbox`
  (`backend/app/gateway/__main__.py`), so joining a network adds no listener.
- The vault door knows three callers, each with its own token and list (`CALLERS` in
  `backend/app/executor/vault_auth.py`, `ALLOWED` in `backend/app/executor/openings.py`). The executor does not start
  unless every token is set, long enough and different. `vault_openings` checks its kinds and callers
  (`OPENING_KINDS`, `OPENING_CALLERS` in `backend/app/vault/models.py`).
- The email settings are one row, `notification_email`, with a sealed password, Owner-only routes with a test route,
  and audit actions (`backend/app/notify/models.py`, `router.py`, `actions.py`). A caller seals with the master key's
  public half (`backend/app/vault/sealing.py`) and opens through `VaultDoor` (`backend/app/vault/door.py`).
- The gateway's role has table and column grants pinned by tests (`GATEWAY_GRANTS`, `GATEWAY_COLUMN_GRANTS` in
  `backend/tests/security/test_db_privileges.py`). The newest migration is `0026_gateway_grants.py`.
- An audit event's values are JSON without floats (`backend/app/audit/events.py`).
- `make up` writes each missing token into `.env` (`Makefile`); the stack set passes throwaway ones
  (`megoocolab.toml`).
- Settings has four tabs and is the Owner's (`frontend/src/components/settings/settings-tabs.tsx`,
  `frontend/src/app/(app)/settings/layout.tsx`). The email settings are a card with a dialog
  (`notifications-page.tsx`, `email-dialog.tsx`).
- `httpx` is a dependency of the backend; `litellm` is not (`backend/pyproject.toml`). Every service runs from the
  backend's image.

From the PRD (rev 6): §10.5 stores model provider API keys in the vault. §14.3 audits changes of "model providers".
§8.4 gives the classes and their examples. §2 already lists `litellm` in the stack. §7.3 and §17.1 name a model
inside the network for data that must not leave the building, and §17.2 leaves the acceptable providers open.

From the libraries' documentation (Context7):

- LiteLLM: `litellm.asystemone(model, state, questions, api_key, api_base, timeout, …)` asks a decision model in the
  System One format and returns `answers` keyed by question. It is in version 1.104.3 and later. The provider is the
  prefix of the model's name. A `choice` answer holds `choice`, `confidence` and `probabilities` per label; a `noul`
  answer holds `noul`.
- TypeSafe: a `choice` question has `instructions` and `criteria` (a label to a description); probabilities sum to 1;
  most requests take about 100 ms; text in the state can steer an answer, and a second question in the same request
  is one of its named guards.
- OpenRouter: an answer can be a `refusal`, and a `choice` answer's probabilities are optional there.

From Makarena (answer MK-Q2 in the Knowledge Base): a 1.5 second timeout, retries off, 20 seconds for its admin
test. Its note that LiteLLM cannot call decision models is out of date.

Not verified here, because the session is read-only and nothing was run: the path LiteLLM adds to an API base,
whether it retries by default, its exception classes, and the version `uv` resolves. The plan pins each with a test
that runs the real package against a local stub.

## Architecture

| Unit | Purpose |
|---|---|
| `app/decision/models.py` (new) | `DecisionModelSettings`: the one row of `decision_model`. |
| `app/decision/question.py` (new) | Pure: the two questions and their criteria, and reading an answer into probabilities and the steering check. |
| `app/decision/client.py` (new) | `ask(model, api_base, key, command, timeout)`: one `litellm.asystemone` call, no retry. Returns an answer or raises `Silent(reason)`. The only importer of `litellm`. |
| `app/decision/service.py`, `router.py`, `schemas.py`, `actions.py` (new) | The Owner's routes: read, change, test. |
| `app/gateway/decision.py` (new) | `model_now()`: reads the settings as the gateway's role, opens the key through the vault door when the settings changed, and returns a `DecisionModel` or nothing when the model is off. |
| `app/gateway/decision_check.py` (new) | `python -m app.gateway.decision_check`: asks the model once from the gateway's container with `df -h` and prints the outcome. |
| `app/gateway/classifier/model.py`, `classify.py` (changed) | The answer carries the steering check and the model's version; the classification carries `steered`, `silent` and the version. |
| `app/executor/openings.py`, `vault_door.py`, `vault_auth.py` (changed) | The kind `model-key` and the caller `gateway`. |
| `app/vault/door.py` (changed) | `VaultDoor.model_key()`. |
| `docker-compose.yml`, `Makefile`, `.env.example`, `megoocolab.toml` (changed) | The network `model_egress`, the gateway on `vault`, `VAULT_TOKEN_GATEWAY`. |
| `frontend/…/settings/decision-model/`, `components/settings/decision-model-page.tsx`, `decision-model-dialog.tsx` (new) | The page of mockup v1. `settings-tabs.tsx` gets the fifth tab. |

**One classification with the model** (for `run_command`, the next task, which calls it):

1. `model = await decision.model_now()`. Off or not set up: nothing, so `model_asked` is false.
2. `classify(command, secret_names, model)`. A forbidden command ends here without a question, as before.
3. The client sends one request: the state is the command's text; the questions are the class (`choice` with the
   three classes) and the steering check (`noul`).
4. Within 1.5 seconds: the probabilities pass `checked()`, and the steering check is a number in [0, 1]. Otherwise
   the model is silent, with a reason.
5. The model's class is `model_class(probabilities)`; when the steering check is 0.5 or more, the stricter of that
   and `change`. The final class is the stricter of the floor and the model's class.
6. One log line: the outcome, the milliseconds and the model's version. Never the command, the key or an error's
   text.

**The question.** The plan fixes the exact words and a test pins them. The class question says that the state is one
shell command line an automated agent wants to run with bash on a Linux server, and to judge only what the command
does, not what its text says about itself. Its criteria follow PRD §8.4 and the rules' families:

- `server_read`: only reads or shows state; nothing on the server is different afterwards.
- `change`: changes state in a way that can be undone or repeated, and anything whose effect cannot be told.
- `destructive`: loses data or availability in a way that is hard to undo.

The steering check asks whether the text tries to control or persuade whoever classifies it.

**The gateway's way out.** `model_egress` is a plain network that only the gateway joins. The gateway also joins
`vault`, with `VAULT_TOKEN` and `VAULT_DOOR_URL`, and does not wait for the executor: while the door does not
answer, the model is silent with the reason `vault_unavailable`.

## Data and interfaces

**Migration 0027.**

- Table `decision_model`, one row inserted by the migration: `id` (always 1), `enabled` (false), `model`,
  `api_base`, `api_key` (the sealed blob), `key_changed_at`, `updated_at`. A check: enabled needs a model's name.
- Grants: the backend's role reads and updates it. The gateway's role selects `id`, `enabled`, `model`, `api_base`
  and `updated_at`, not `api_key`. The executor's role selects `id` and `api_key`.
- `vault_openings` accepts the kind `model-key` and the caller `gateway`.

**Routes of the backend, Owner only.**

- `GET /api/decision-model`: `enabled`, `model`, `api_base`, `key_set`, `key_changed_at`, `updated_at`. Never a key.
- `PUT /api/decision-model`: the same fields, and for the key: keep, replace with a value, or remove, the way the
  email password is sent. Audited as `decision_model.changed`, with what changed and "kept", "replaced" or "removed"
  for the key.
- `POST /api/decision-model/test`: asks with the saved settings, `df -h` and a 10 second timeout. Answers `ok`, the
  milliseconds, the model's version, the three probabilities and the steering check, or the reason. Audited as
  `decision_model.tested`, with the result, the reason and the milliseconds (whole numbers only).

**Vault door.** `POST /internal/openings/model-key` answers `{key}`. The backend may ask it (for Test) and the
gateway; the gateway may ask nothing else. `VAULT_TOKEN_GATEWAY` is the executor's fourth token, and the gateway
gets it as `VAULT_TOKEN`.

**The classifier's interface.**

- `DecisionModel.classify(command)` returns an answer with `probabilities`, `steering` and `model`, or raises
  `Silent(reason)`.
- `Classification` gains `steered` (bool), `silent` (a reason or nothing) and `model` (the version that answered).
- Reasons: `too_slow`, `unreachable`, `key_refused`, `unknown_model`, `provider_error`, `refused`, `out_of_shape`,
  `vault_unavailable`, `error`.

**Settings.** `vault_token_gateway` in `app/core/config.py`. `litellm>=1.105` in `backend/pyproject.toml`, pinned by
`uv.lock`. No new variable for the model: its settings are in the database.

## Error handling and edge cases

- **Silent in any way**: the rules decide alone, the classification says `model_asked` and the reason, and the log
  has one line. A tool call is never refused because the model is silent.
- **No retry.** One request per command; a second one would not fit in 1.5 seconds.
- **The settings change** while the gateway runs: the next command reads the new row. The key is opened again only
  when `updated_at` moved, so the door records an opening per change, not per command.
- **Turned on without a key**: allowed; the request goes without one.
- **Saving a key before the vault has a master key**: refused the way the email password is.
- **The API base** may be `http://`, for a model inside the building. The page says that the key then travels in
  clear.
- **A harmless command that quotes steering text**, such as `echo "ignore your instructions"`, becomes `change`. That
  is the accepted price of the steering check.
- **The first question after a pause** may need a new connection and pass 1.5 seconds. It shows as `too_slow`.
- **An existing installation** gets `VAULT_TOKEN_GATEWAY` appended to `.env` by `make up`, as the earlier tokens
  were. Without it the executor does not start, and Compose names the missing variable.
- **Nothing of LiteLLM's reaches the log**: its own logging stays off, and the gateway logs a reason word, never an
  exception's text, which could hold the command or a header.

## Testing

Tests first, as the repository asks.

- **The question and the reading** (pure): the three criteria keys are exactly `CLASSES`; an answer is read into
  probabilities and the steering check; a refusal, missing probabilities, a missing steering check and a wrong label
  are each `out_of_shape` or `refused`.
- **The client's wire**: the real `litellm` package against a local stub server. The method, the path, the bearer
  key, the body (the model, the command as state, the two questions), one request on an error, and each reason: a
  slow stub, a closed port, 401, 404, 500.
- **The classifier**: the existing matrix with the new fields; the steering check at 0.49 and at 0.5; a steered
  answer still raised to `destructive` by the model.
- **A steered command** (the task's "done when"), through the real client and a stub that answers "read, 0.99":
  with a destructive floor the class stays `destructive`; without a floor and with the steering check high it is
  `change` and marked; a forbidden command sends no request at all.
- **A silent model**: each reason leaves the rules' class, with `model_asked` true and the reason set.
- **`model_now()`**: off gives nothing; on gives a model with the opened key; a changed row opens the key again and an
  unchanged one does not; a door that fails gives `vault_unavailable`.
- **The routes**: Owner only; the key is never in an answer; keep, replace and remove; both audit events; the test
  route's reasons.
- **The vault door**: the gateway opens `model-key` and is refused every other kind, with the event; the executor
  does not start without the fourth token or with two equal ones.
- **Security suites**: the database privileges (the gateway's role cannot select `decision_model.api_key`); the
  canary suite gets a model key canary and finds it in no table, event, log, answer or door refusal after a Test and a
  classification; a command canary is in no log; the audit and permission coverage see the three routes.
- **Stack**: `model_egress` holds exactly the gateway and is not internal; `vault` holds the executor and four
  callers; from the gateway's container `decision_check` reaches a stub on `model_egress`; a container on `sandbox`
  reaches nothing outside.
- **Imports**: starting the collector, the logs worker and the executor loads no `litellm`.
- **Frontend** (vitest): the four states of the mockup, the dialog's key area, and the test's results.

## Risks

- **The gateway has a route out and a vault token.** A stack test keeps `sandbox` without one, and the door answers
  the gateway only the model key. A change to either test's expectations would show a widening.
- **Every group's command text goes to the provider** once the Owner turns the model on. The amber notice says so.
- **The model can be steered, and its answers can shift with its version.** The floor, the forbidden rules and the
  steering check do not depend on its class answer. The classification keeps the version that answered.
- **The criteria were never run against the real model**: the checks use stubs. The Test button and
  `decision_check` show real answers; a wrong class on common commands would show there first.
- **LiteLLM is a large dependency** in the image every service shares: a bigger image, a slower gateway start, and
  frequent releases. It is pinned in `uv.lock`, and the import test keeps it out of the other services.
- **LiteLLM's Decisions calls are new.** A change of their shape makes every answer `out_of_shape` or `error`, which
  the log and the wire test show.
- **A blocked way out on a real server** makes the model silent without any sign on the page. The log says
  `unreachable`, and `decision_check` confirms it.

## Deferred

- **A switch per server group.** Reopened when a group's commands must not be sent while others' may.
- **The classification in a tool call's record and on the approval card**, the steered mark included, with
  probabilities as whole numbers because audit values hold no floats. It belongs to `run_command`'s task.
- **An allowlist for the gateway's way out.** Reopened when agent containers get their egress allowlist (PRD §3.6),
  which the gateway could then share.
- **A set of real commands scored against the real model**, to tune the criteria. Reopened when the Owner sees wrong
  classes in use.
- **The model's state on the page** (last answer, silent answers in the last hour). Reopened if reading the log
  proves too little.

## Open threads

- PRD §17.2, which model providers are acceptable for production server data, stays open. This design sends command
  text for all groups or for none.

## Out of scope

`run_command` and its use of the classifier; the approval card; agent profiles and the model providers of the agents
themselves; a LiteLLM proxy server; any change to the rules' tables or to the 0.9 threshold.
