# MITA-56 plan: agent profiles for Claude Code, Codex, omp and Hermes

## Goal

The Owner creates an ACP profile in Settings that runs Claude Code, Codex, omp or Hermes, and an agent session with it runs that agent, pinned, in its own image, in its sandbox. The stack check proves each of the four on every pull request.

## Architecture

The launcher's door takes a fourth checked value, the profile's model, and a sandbox gains `MEGOO_MODEL` and an in-memory agent's home `/home/agent`. Each agent image (`agents/<name>/`) has a start script that turns the `MEGOO_…` variables into that agent's own settings and starts it. The worker learns per agent (from `app/agents/acp_agents.py`) whether to trust its HTTP MCP support without the `initialize` line, and maps each agent's tool names back to the gateway's (`app/agents/acp_names.py`). The API accepts `acp` profiles with an `agent` field (the renamed `launch_command` column), Settings shows them, and the release, `make up` and the stack check build or pull the four images.

## File map

| File | Change | Responsibility |
|---|---|---|
| `backend/app/core/config.py` | M | `LauncherSettings.launcher_home_mb` (256); `Settings.sandboxes_on` (False) |
| `backend/app/launcher/shape.py` | M | `MODEL`, `model_ok()`, `HOME`; `MEGOO_MODEL` in `Env`; `/home/agent` tmpfs |
| `backend/app/launcher/door.py` | M | `FIRST_KEYS` gains `model`, checked by `shape.model_ok` |
| `backend/app/launcher/agents.py` | M | The four lines of `AGENTS` |
| `backend/app/agents/sandbox_client.py` | M | `open_sandbox(settings, agent, session_id, model)` sends `model` |
| `backend/app/agents/sandbox_check.py` | M | Passes `CHECK_MODEL = "probe"` |
| `backend/app/agents/acp_driver.py` | M | `no_model`; passes the model; reads `profile.agent`; passes `http_mcp_unsaid` |
| `backend/app/agents/acp_agents.py` | C | Pure table: label, API family, example API base, pin, `http_mcp_unsaid` |
| `backend/app/agents/acp_names.py` | C | Pure tool-name rule: `GATEWAY_TOOLS`, `gateway_tool()`, `gateway_call()` |
| `backend/app/agents/acp_client.py` | M | `start(..., http_mcp_unsaid=False)`; tool reports go through `acp_names.gateway_call` |
| `backend/app/agents/acp_watch.py` | M | `match()`: arguments-only match for a name that maps to no gateway tool |
| `backend/app/agents/driver.py`, `worker/store.py`, `models.py` | M | `launch_command` → `agent` |
| `backend/migrations/versions/0038_profile_agent.py` | C | Rename the column, rebuild its check |
| `backend/app/agents/schemas.py`, `service.py`, `router.py` | M | `acp` profiles, `agent`, `key_required`, `backend_fixed`, `GET /api/agent-profiles/agents` |
| `frontend/src/lib/agent-profiles.ts` | M | `agent` on `AgentProfile`, `AcpAgents` type, `readAcpAgents()`, `API_FAMILY_TEXT` |
| `frontend/src/components/settings/agent-profile-dialog.tsx` | M | "Runs with", "Agent", hints by agent, notes |
| `frontend/src/components/settings/agent-profiles-page.tsx` | M | "Runs with" column with "ACP" badge, no Test for ACP, note |
| `frontend/src/lib/auth/messages.ts` | M | `key_required`, `backend_fixed` |
| `backend/tests/model_stub.py` | M | Anthropic Messages, OpenAI Responses, tour by tool-name endings |
| `agents/{claude-code,codex,omp,hermes}/Dockerfile`, `start.sh` | C | The four agent images |
| `docker-compose.sandboxes.yml` | M | Four agent services in profile `agents`; `SANDBOXES_ON` for the backend |
| `tools/sandbox/docker-compose.stack.yml` | M | Four `<name>-agent-build` services that build the images from the checkout |
| `Makefile` | M | `up` pulls missing agent images, `upgrade` pulls the newest, when sandboxes are on |
| `.github/workflows/release.yml`, `ci.yml` | M | Six images; stack job limit 50 minutes |
| `megoocolab.toml` | M | The stack set's description names the four agent images |
| `backend/tests/test_agent_images.py` | C | Keeps agent list, `acp_agents.py`, Compose services, release matrix and Dockerfile pins equal |
| `README.md`, `AGENTS.md`, `docs/releasing.md` | M | Docs |

Tests touched: `tests/launcher/test_launcher_door.py`, `test_launcher_shape.py`, `tests/security/test_sandbox.py`, `tests/agents/test_sandbox_client.py`, `test_acp_driver.py`, `test_acp_client.py`, `test_acp_watch.py`, `test_acp_store.py`, `test_test_agent.py`, `test_runner.py`, `test_agent_profiles_api.py`, new `test_acp_agents.py`, `test_acp_names.py`, `tests/test_model_stub.py`, `tests/acp_helpers.py`, `tests/test_migrations.py`, `tests/security/test_db_privileges.py`, `tests/test_stack.py`, `tests/test_makefile.py`, `tests/test_workflows.py`, frontend `__tests__/agent-profile-dialog.test.tsx`, `agent-profiles-page.test.tsx`, `lib/__tests__/agent-profiles.test.ts`.

Commands below run from `backend/` or `frontend/` as stated. The backend has no linter; the frontend's checks are `npx tsc --noEmit` and `npx eslint <files>`.

---

## Appendix A: the model's shape and the sandbox (`app/launcher/shape.py`)

```python
import re

# A profile's model: one letter or digit, then up to 199 of letters, digits and . _ : / @ + -. None of these needs
# escaping in a quoted JSON or YAML string, so a start script writes it as it is.
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}")
HOME = "/home/agent"


def model_ok(value: object) -> bool:
    return isinstance(value, str) and MODEL.fullmatch(value) is not None
```

`sandbox_config(..., relay_token: str, model: str)`: `Env` gains a fourth line `f"MEGOO_MODEL={model}"` (order: RELAY_URL, RELAY_TOKEN, GATEWAY_URL, MODEL). `Tmpfs` gains
`HOME: f"rw,nosuid,nodev,exec,size={settings.launcher_home_mb}m,uid=65534,gid=65534,mode=0700"` (the agent's home: files may run there, unlike `/tmp`). If Docker refuses the `uid`/`gid` options at the stack check, stop and report: the design wants the home owned by the sandbox's user.

`LauncherSettings.launcher_home_mb: int = Field(default=256, ge=1)`, beside `launcher_workspace_mb`, with the comment line extended ("…, its working directory's and its agent's home's size in MiB").

## Appendix B: `app/agents/acp_agents.py`

```python
"""The ACP agents this repository builds an agent image for: for each name on the launcher's agent list, what the API
and the Settings dialog show of it, and whether the worker trusts it to take an HTTP MCP server although its initialize
does not say so. Pure: the API and the worker read it, and a test keeps its names equal to the launcher's list and its
versions equal to each image's pin."""

from dataclasses import dataclass

from app.relay.usage import ANTHROPIC_MESSAGES, OPENAI_CHAT, OPENAI_RESPONSES


@dataclass(frozen=True)
class AcpAgent:
    name: str  # on the launcher's agent list
    label: str
    api_family: str  # the relay's family (app.relay.usage)
    api_base_example: str
    version: str  # the pin: AGENT_VERSION in agents/<name>/Dockerfile
    http_mcp_unsaid: bool = False  # takes an HTTP MCP server without saying so in initialize


AGENTS: tuple[AcpAgent, ...] = (
    AcpAgent("claude-code", "Claude Code", ANTHROPIC_MESSAGES, "https://api.anthropic.com", "0.118.1"),
    AcpAgent("codex", "Codex", OPENAI_RESPONSES, "https://api.openai.com/v1", "2.16.1"),
    AcpAgent("omp", "omp", OPENAI_CHAT, "https://openrouter.ai/api/v1", "19.7.0"),
    AcpAgent("hermes", "Hermes", OPENAI_CHAT, "https://openrouter.ai/api/v1", "1.0.6", http_mcp_unsaid=True),
)
_BY_NAME = {agent.name: agent for agent in AGENTS}


def entry(name: str | None) -> AcpAgent | None:
    return _BY_NAME.get(name or "")
```

Launcher `AGENTS` (`app/launcher/agents.py`): `{"claude-code": "megooitadmin-claude-code-agent", "codex": "megooitadmin-codex-agent", "omp": "megooitadmin-omp-agent", "hermes": "megooitadmin-hermes-agent"}`; remove the comment "Each agent's own task adds one line" and say "The four ACP agents of app/agents/acp_agents.py".

## Appendix C: `app/agents/acp_names.py`

```python
"""The tool-name rule: an ACP agent reports a call of a gateway tool under a name of its own (Claude Code
"megooitadmin: run_command", omp "mcp__megooitadmin_run_command", Hermes "…editor_megooitadmin_1a2b3c4d_run_command")
or, as Codex does, as an input that wraps the call. This gives the gateway's tool and its arguments back, so a tool row
carries the gateway's name and links to its record. Anything else stays as the agent reported it. Pure."""

from typing import Any

SERVER = "megooitadmin"  # the gateway's name in session/new (acp_client.SERVER_NAME)
# The gateway's tools (app.gateway.tools.TOOLS); a test keeps them equal.
GATEWAY_TOOLS = frozenset(
    {"list_servers", "get_server", "query_metrics", "list_secrets", "run_command", "read_file", "write_file",
     "read_logs", "list_processes"}
)


def gateway_tool(name: str | None) -> str | None:
    """The gateway tool a reported name stands for: a name that holds SERVER and ends, before any ": preview", with a
    gateway tool's name that starts the name or follows a character other than a letter or digit."""
    if not name or SERVER not in name:
        return None
    head = name.split(": preview", 1)[0].strip()
    for tool in sorted(GATEWAY_TOOLS, key=len, reverse=True):
        if head.endswith(tool):
            before = head[: -len(tool)]
            if not before or not before[-1].isalnum():
                return tool
    return None


def gateway_call(name: str | None, arguments: Any) -> tuple[str | None, Any]:
    """(tool, arguments) as the gateway knows them, or (name, arguments) unchanged."""
    if (
        isinstance(arguments, dict)
        and SERVER in str(arguments.get("server", ""))
        and arguments.get("tool") in GATEWAY_TOOLS
    ):
        return arguments["tool"], arguments.get("arguments")
    tool = gateway_tool(name)
    return (tool, arguments) if tool is not None else (name, arguments)
```

`acp_watch.match()` gains, first:

```python
    if tool not in acp_names.GATEWAY_TOOLS:
        # A name that maps to no gateway tool (an intent, a title): the one unlinked row with these arguments, if one.
        same = [row for row in rows if row.id not in linked and row.arguments == arguments]
        return same[0].id if len(same) == 1 else None
```

## Appendix D: migration `0038_profile_agent.py`

```python
"""an agent profile's agent: launch_command is renamed agent, the agent's name on the launcher's list

Revision ID: 0038
Revises: 0037
"""
# imports and revision header as 0037
CHECK = "agent_profiles_fields_check"


def upgrade() -> None:
    # The worker's column grant on launch_command follows the rename: PostgreSQL keeps privileges by column.
    op.drop_constraint(CHECK, "agent_profiles", type_="check")
    op.alter_column("agent_profiles", "launch_command", new_column_name="agent")
    op.create_check_constraint(
        CHECK, "agent_profiles",
        "(backend = 'litellm' AND model IS NOT NULL AND agent IS NULL) OR (backend = 'acp' AND agent IS NOT NULL)",
    )


def downgrade() -> None:
    op.drop_constraint(CHECK, "agent_profiles", type_="check")
    op.alter_column("agent_profiles", "agent", new_column_name="launch_command")
    op.create_check_constraint(
        CHECK, "agent_profiles",
        "(backend = 'litellm' AND model IS NOT NULL AND launch_command IS NULL)"
        " OR (backend = 'acp' AND launch_command IS NOT NULL)",
    )
```

## Appendix E: the API's ACP rules

`AgentProfileIn`: `backend: Literal["litellm", "acp"] = "litellm"`; `agent: Annotated[str | None, BeforeValidator(_blank_is_none)] = None`; `model` unchanged (required, 1–200). Then:

```python
    @model_validator(mode="after")
    def _fields_of_the_backend(self) -> "AgentProfileIn":
        if self.backend == "litellm":
            if self.agent is not None:
                raise ValueError("a litellm profile takes no agent")
            return self
        if acp_agents.entry(self.agent) is None:
            raise ValueError("agent must be one of " + ", ".join(agent.name for agent in acp_agents.AGENTS))
        if not shape.model_ok(self.model):
            raise ValueError("the model is one letter or digit, then up to 199 of letters, digits and . _ : / @ + -")
        if self.api_base is None:
            raise ValueError("an acp profile needs an api_base")
        return self
```

`AgentProfileOut.agent: str | None`. `service.FIELDS` gains `"agent"` (after `"backend"`), so answers carry it and a change is in the audit event's `change`.
`create_profile`: `if body.backend == "acp" and not body.api_key: raise HTTPException(409, "key_required")` before sealing.
`update_profile`, right after `_locked`: `if body.backend != profile.backend: raise HTTPException(409, "backend_fixed")`; then `if profile.backend == "acp" and (body.api_key == "" or (body.api_key is None and profile.api_key is None)): raise HTTPException(409, "key_required")`.

New out models and route:

```python
class AcpAgentOut(BaseModel):
    name: str
    label: str
    api_family: str
    api_base_example: str
    version: str


class AcpAgentsOut(BaseModel):
    """The ACP agents a profile may run, and whether this instance runs sandboxes."""

    sandboxes: bool
    agents: list[AcpAgentOut]
```

`@router.get("/agents", dependencies=[Depends(require_owner)])` → `AcpAgentsOut(sandboxes=get_settings().sandboxes_on, agents=[AcpAgentOut(name=a.name, label=a.label, api_family=a.api_family, api_base_example=a.api_base_example, version=a.version) for a in acp_agents.AGENTS])`. Declared before `/{profile_id}` routes. `Settings.sandboxes_on: bool = False` with the comment "The backend. Whether this instance runs sandboxes: docker-compose.sandboxes.yml sets SANDBOXES_ON."

## Appendix F: the four agent images

Every image: `ENV HOME=/home/agent`, `COPY --chmod=0755 start.sh /usr/local/bin/megoo-start`, `ENTRYPOINT ["/usr/local/bin/megoo-start"]`, the pin as the line `ARG AGENT_VERSION=<version>` (the lists test reads it). No start script turns a tool off. Each `start.sh` is POSIX `sh`, starts with `set -eu`, creates what it needs under `$HOME` (a tmpfs, empty at each start), never echoes `MEGOO_RELAY_TOKEN`, and ends with `exec`. The first line of each Dockerfile is a comment saying what the image is and that `ARG AGENT_VERSION` is its pin.

**claude-code** (`node:22-slim`): `RUN npm install -g --no-audit --no-fund @agentclientprotocol/claude-agent-acp@${AGENT_VERSION} && npm cache clean --force`.

```sh
#!/bin/sh
# The Claude Code agent's start: the model relay as Anthropic's API, the relay token as the bearer token, the profile's
# model for every call, its settings and temp files in the agent's home, and nothing it sends home.
set -eu
export CLAUDE_CONFIG_DIR="$HOME/.claude" TMPDIR="$HOME/tmp"
mkdir -p "$CLAUDE_CONFIG_DIR" "$TMPDIR"
export ANTHROPIC_BASE_URL="$MEGOO_RELAY_URL" ANTHROPIC_AUTH_TOKEN="$MEGOO_RELAY_TOKEN"
export ANTHROPIC_MODEL="$MEGOO_MODEL" ANTHROPIC_DEFAULT_HAIKU_MODEL="$MEGOO_MODEL"
export DISABLE_TELEMETRY=1 DISABLE_AUTOUPDATER=1 DISABLE_ERROR_REPORTING=1 CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1
exec claude-agent-acp
```

**codex** (`node:22-slim`): `ARG AGENT_VERSION=2.16.1`, `ARG CODEX_VERSION=0.178.0`, `RUN npm install -g --no-audit --no-fund @agentclientprotocol/codex-acp@${AGENT_VERSION} @openai/codex@${CODEX_VERSION} && npm cache clean --force`, then a `RUN` that fails the build unless the `@openai/codex` that `codex-acp` resolves from its own directory is `${CODEX_VERSION}` (`cd "$(npm root -g)/@agentclientprotocol/codex-acp" && node -p "require.resolve('@openai/codex/package.json')"`, read its version, compare). If it resolves another version, install both from a `package.json` in `/opt/codex-acp` with exact versions and `"overrides": {"@openai/codex": "0.178.0"}`, and put its `node_modules/.bin` on `PATH`.

```sh
#!/bin/sh
# The Codex agent's start: one custom provider at the model relay (OpenAI Responses, the relay token as its key), the
# profile's model, full access inside the sandbox (the sandbox is the boundary), its home in the agent's home, no
# analytics.
set -eu
export CODEX_HOME="$HOME/.codex" TMPDIR="$HOME/tmp"
mkdir -p "$CODEX_HOME" "$TMPDIR"
CODEX_CONFIG=$(printf '{"model":"%s","model_provider":"megoo","model_providers":{"megoo":{"name":"MegooITAdmin model relay","base_url":"%s","wire_api":"responses","env_key":"MEGOO_RELAY_TOKEN"}},"analytics":{"enabled":false}}' "$MEGOO_MODEL" "$MEGOO_RELAY_URL")
export CODEX_CONFIG MODEL_PROVIDER=megoo INITIAL_AGENT_MODE=agent-full-access
exec codex-acp
```

**omp** (`debian:bookworm-slim`): `ARG AGENT_VERSION=19.7.0`, `ARG TARGETARCH`, `ARG OMP_SHA256_AMD64=…`, `ARG OMP_SHA256_ARM64=…` holding the real SHA-256 of the two Linux release binaries of tag `v19.7.0` of `github.com/can1357/oh-my-pi` (list the assets with `gh release view v19.7.0 -R can1357/oh-my-pi --json assets`, download each, `sha256sum`). One `RUN`: install `ca-certificates curl`, download the asset for `$TARGETARCH`, `echo "<sha>  /usr/local/bin/omp" | sha256sum -c -`, `chmod 0755`, purge `curl`, clean apt lists.

```sh
#!/bin/sh
# The omp agent's start: models.yml with one provider at the model relay (OpenAI Chat Completions, the relay token as
# its key) that lists the profile's model with a fixed context size, then omp offline, so it fetches no model catalog.
set -eu
export PI_CODING_AGENT_DIR="$HOME/.omp" TMPDIR="$HOME/tmp"
mkdir -p "$PI_CODING_AGENT_DIR" "$TMPDIR"
cat > "$PI_CODING_AGENT_DIR/models.yml" <<EOF
providers:
  megoo:
    baseUrl: "$MEGOO_RELAY_URL"
    api: openai-completions
    auth: apiKey
    apiKey: "$MEGOO_RELAY_TOKEN"
    models:
      - id: "$MEGOO_MODEL"
        contextWindow: 128000
EOF
exec omp --offline --model "megoo/$MEGOO_MODEL" acp
```

Check the key names (`providers`, `baseUrl`, `api`, `auth`, `apiKey`, `models`, `id`, `contextWindow`, the `api` value for Chat Completions) against omp 19.7.0's documented `models.yml`, and use its names where they differ.

**hermes**: `ARG AGENT_VERSION=1.0.6` before `FROM nousresearch/hermes-agent:v1.0.6@sha256:<index digest>`; get the digest with `docker buildx imagetools inspect nousresearch/hermes-agent:v1.0.6` and confirm it lists `linux/amd64` and `linux/arm64` (if arm64 is missing, stop and report: the release builds both). `ENV HOME=/home/agent HERMES_HOME=/home/agent/.hermes`, `USER 65534:65534`, our `ENTRYPOINT` (no s6).

```sh
#!/bin/sh
# The Hermes agent's start: config.yaml with a custom provider at the model relay (OpenAI Chat Completions, the relay
# token's variable as its key), the profile's model for the agent and its side models, no update check and no model
# catalog, in a home only this user can open; then hermes acp, which starts its gateway daemon on 127.0.0.1.
set -eu
umask 077
export TMPDIR="$HOME/tmp"
mkdir -p "$HERMES_HOME" "$TMPDIR"
cat > "$HERMES_HOME/config.yaml" <<EOF
model:
  provider: custom
  base_url: "$MEGOO_RELAY_URL"
  key_env: MEGOO_RELAY_TOKEN
  default: "$MEGOO_MODEL"
  api_mode: chat_completions
  context_length: 128000
EOF
exec hermes acp
```

Add to that file the v1.0.6 keys that point its side models (auxiliary, compression, title, vision, whatever v1.0.6 names) at the same custom provider and model, and turn off its update check and model catalog fetch: read them from the default config shipped inside the image (`docker run --rm --entrypoint sh nousresearch/hermes-agent:v1.0.6 -c '…'`), and name the keys you used in the commit body. Use the image's own path of `hermes` if it is not on `PATH`.

## Appendix G: the stack done-when (`backend/tests/test_stack.py`)

```python
# The ACP agents the stack check runs, one session each. Each agent's step adds its name.
ACP_AGENTS = ["claude-code"]


def _acp_lab(owner: httpx.Client) -> None:
    """Registers the fake server as acp-lab, once: it sorts before every other server of the stack, so the stub's tour
    picks it."""
    if _owner_sql("SELECT count(*) FROM servers WHERE name = 'acp-lab'").strip() != "0":
        return
    # … the registration moved here from test_an_acp_agent_completes_a_session_using_only_gateway_tools …


@pytest.mark.parametrize("agent", ACP_AGENTS)
def test_each_acp_agent_starts_a_session_in_its_sandbox(owner, agent):
    # MITA-56's done-when: the real agent image in a sandbox, against the model stub through the relay.
    _acp_lab(owner)
    key = "stack-provider-key-not-a-secret-" + uuid4().hex
    profile = {
        "name": f"Stack {agent}", "backend": "acp", "agent": agent, "model": "megoo-stub-model",
        "api_base": "http://model-stub:8091", "api_key": key, "system_instructions": None,
        "timeout_seconds": 600, "max_commands": 20, "token_budget": 2_000_000,
    }
    created = owner.post("/api/agent-profiles", json=profile)
    assert created.status_code == 201, created.text
    before = len(_stub_requests())
    session_id = _acp_session(owner, created.json()["id"], "How long has it run?")
    _wait(lambda: bool(_proposals_of(owner, session_id) or _notes(owner, session_id)), 300, "the proposal")
    assert _notes(owner, session_id) == []
    [proposal] = _proposals_of(owner, session_id)
    assert (proposal["tool"], proposal["servers"]) == ("run_command", ["acp-lab"])
    approved = owner.post(f"/api/proposals/{proposal['id']}/approve", json={})
    assert approved.status_code == 200, approved.text

    def replied() -> bool:
        rows = _agent_session(owner, session_id)["messages"]
        said = any(r["role"] == "assistant" and "uptime ran." in (r["content"].get("text") or "") for r in rows)
        return said or bool(_notes(owner, session_id))

    _wait(replied, 300, "the agent's reply")
    assert _notes(owner, session_id) == []
    rows = _agent_session(owner, session_id)["messages"]
    tool_rows = [row for row in rows if row["role"] == "tool" and row["tool_call_id"]]
    assert [row["content"]["tool"] for row in tool_rows] == ["list_servers", "run_command"]
    assert "load average" in json.dumps(tool_rows[1]["content"]["answer"])
    recorded = _owner_sql(f"SELECT id FROM tool_calls WHERE session_id = '{session_id}' ORDER BY created_at").split()
    assert [row["tool_call_id"] for row in tool_rows] == recorded
    agent_rows = [row for row in rows if row["role"] == "assistant"]
    assert sum((row["input_tokens"] or 0) + (row["output_tokens"] or 0) for row in agent_rows) > 0
    requests = _stub_requests()[before:]
    assert requests and ({request["authorization"] for request in requests} == {f"Bearer {key}"}) is True
    token = relay_tokens.make(_env("RELAY_SESSION_KEY"), UUID(session_id))
    assert (token not in json.dumps(requests)) is True
    _wait(lambda: not _sandboxes_of(session_id), 30, "the turn's sandbox gone")
```

Read `_wait`'s signature in the file and match it. The profile is made through the API, so its key is sealed to it and the relay opens it.

## Appendix H: the model stub's contract (`backend/tests/model_stub.py`)

Still standard library only. `_answer(path, body)` dispatches by the path's ending (trailing `/` stripped):

- `…/messages/count_tokens` → 200 `{"input_tokens": 11}`.
- `…/chat/completions` → as today (OpenAI Chat Completions).
- `…/messages` → Anthropic Messages.
- `…/responses` → OpenAI Responses.
- anything else → 404.

A request whose body has no non-empty `tools` list gets the reply `{"text": "megoo stub"}` (titles, summaries, side calls), in every family. Otherwise the reply is `self.script.pop(0)` if any, else `self.policy(calls)`, where the policy now takes a neutral view of the request:

```python
@dataclass
class Seen:
    tools: list[str]            # the tool names the request offers
    results: list[tuple[str, str]]  # (tool name, result text), in order: the tool name from the call that the result answers
    user_texts: list[str]
```

Built per family: Chat (`messages`: assistant `tool_calls` give id→name; `role: tool` messages give results; a `<tool-data tool="…">` line in the content still wins, so LiteLLM turns keep working), Anthropic (`messages[*].content` blocks: `tool_use` {id, name}, `tool_result` {tool_use_id, content: str or text blocks}), Responses (`input` items: `function_call` {call_id, name}, `function_call_output` {call_id, output}; a string `input` is one user text; `message` items with `input_text`/`output_text` parts). `tools` names: Chat `tools[*].function.name`, Anthropic `tools[*].name`, Responses `tools[*].name` (type `function`; skip other types).

`tour(seen)`: the name to call is the offered tool whose name ends with `list_servers` / `run_command` (else the bare name). No results → call list_servers with `{}`. Last result's tool ends with `list_servers` → call run_command with the uptime arguments on the first server found in that result. Last is run_command, a user text says "twice", fewer than two run_command results → run uptime again. Else `{"text": "uptime ran."}`. The first server is found by walking the result: every `{`/`[` position of a string is tried with `json.JSONDecoder().raw_decode`, and decoded dicts, lists and the strings inside them are searched again, until a dict with a `servers` list (or a list of dicts) gives the first `name`.

Anthropic answer: non-streamed `{"id": "msg_stub_N", "type": "message", "role": "assistant", "model", "content": [text block and/or tool_use {"type":"tool_use","id":"toolu_N","name","input"}], "stop_reason": "tool_use"|"end_turn", "stop_sequence": None, "usage": {"input_tokens": 11, "output_tokens": 7}}`. Streamed (`"stream": true`): `event:`/`data:` pairs `message_start` (message with empty content, usage input 11 output 0), per block `content_block_start`, `content_block_delta` (`text_delta` per piece, or one `input_json_delta` with the JSON of the input), `content_block_stop`, then `message_delta` {delta: {stop_reason}, usage: {output_tokens: 7}}, `message_stop`.

Responses answer: the response object `{"id": "resp_stub_N", "object": "response", "status": "completed", "model", "output": [message item {"type":"message","id","role":"assistant","status":"completed","content":[{"type":"output_text","text","annotations":[]}]} and/or function_call items {"type":"function_call","id","call_id":"call_N","name","arguments": json string,"status":"completed"}], "usage": {"input_tokens": 11, "output_tokens": 7, "total_tokens": 18}}`. Streamed: `response.created`, `response.in_progress`, per item `response.output_item.added`, text as `response.output_text.delta` then `response.output_text.done`, function calls as `response.function_call_arguments.delta`/`.done`, `response.output_item.done`, then `response.completed` with the whole response (usage inside). Each event's `data` carries its `type` and a rising `sequence_number`.

`usage` overrides and `status` replies work as today for all three families. Update the module docstring.

---

## Steps

### 1. The profile's model reaches the sandbox as a fourth checked value, with the agent's home

**Files**: `backend/app/core/config.py`, `backend/app/launcher/shape.py`, `backend/app/launcher/door.py`, `backend/app/agents/sandbox_client.py`, `backend/app/agents/sandbox_check.py`, `backend/app/agents/acp_driver.py`, `backend/tests/acp_helpers.py`, `backend/tests/launcher/test_launcher_door.py`, `backend/tests/launcher/test_launcher_shape.py`, `backend/tests/security/test_sandbox.py`, `backend/tests/agents/test_sandbox_client.py`, `backend/tests/agents/test_acp_driver.py`, `backend/tests/test_stack.py`.

**Tests first**
- `test_launcher_door.py`: `_first()` adds `"model": "megoo-model"`. New params of `test_a_bad_first_message_is_refused`: missing model, model 201 characters, model `"a\nb"`, model `"-x"`, model `"a b"`, model `7`. `test_a_sandbox_starts_echoes_reports_stderr_and_exits` asserts the started config's `Env[3] == "MEGOO_MODEL=megoo-model"`.
- `test_launcher_shape.py`: `test_the_agents_home_is_in_memory_owned_by_the_sandbox_user_and_sized_by_the_setting` (`Tmpfs["/home/agent"]` holds `exec`, `uid=65534`, `gid=65534`, `mode=0700`, `size=<launcher_home_mb>m`; `launcher_home_mb=99` gives `size=99m`); `test_model_ok_takes_the_shape_only` over good and bad values.
- `tests/security/test_sandbox.py`: `ENV_NAMES` gains `MEGOO_MODEL`; Tmpfs set is `{WORKSPACE, "/tmp", HOME}`; the hostile test passes `model=hostile` too and allows changes only in `Labels`, `("Env", 1)` and `("Env", 3)`; rename it `test_no_message_from_the_worker_changes_anything_but_the_name_the_labels_the_token_and_the_model`; update the module docstring (four variables, the agent's home).
- `test_sandbox_client.py`: open with model `"megoo-model"`, assert the config's `MEGOO_MODEL=megoo-model`.
- `test_acp_driver.py`: `test_the_profiles_model_reaches_the_sandbox` (the `sandboxes` fake records `models == ["<profile model>"]`), `test_a_profile_without_a_model_fails_no_model_and_opens_nothing` (`TurnEnded("turn_failed", "no_model")`, `opened == []`).

Run (from `backend/`): `megoocolab-runner services run test -- uv run pytest -q tests/launcher tests/security/test_sandbox.py tests/agents/test_sandbox_client.py tests/agents/test_acp_driver.py` — expect failures (no `model` key, no `HOME`, signature).

**Implement**
- Appendix A in `shape.py` and `config.py`. `sandbox_config` takes `model: str`; update its docstring (the image, the names, the labels, the relay token and the model change).
- `door.py`: `FIRST_KEYS = {"agent", "session_id", "relay_token", "model"}`; `_request` returns `(agent, session_id, relay_token, model)`, refusing `bad_request` unless `shape.model_ok(model)`; pass `model=` to `sandbox_config`; docstring says the first message names the model too.
- `sandbox_client.open_sandbox(settings, agent, session_id, model)` puts `"model": model` in the first message; docstring.
- `sandbox_check.py`: `CHECK_MODEL = "probe"  # the probe runs no model; the door still wants one`, passed to `open_sandbox`.
- `acp_driver.py`: `Sandboxes = Callable[[Settings, str, UUID, str], …]`; at the top of `run_turn`, `if not turn.profile.model: yield _ended(turn, "turn_failed", "no_model"); return`; open with `turn.profile.model`.
- `acp_helpers.py`: `sandboxes.__call__` and `refusing`'s inner function take `model`; `sandboxes` records `self.models.append(model)`; the helper that builds a `ProfileNow` gives `model="megoo-stub"` by default.
- `test_stack.py`: `MEGOO_NAMES` gains `"MEGOO_MODEL"`; `_acp_profile`'s SQL no longer sets `model = NULL` (the test agent's profile keeps `openai/megoo-stub`).

Run the same command — expect pass. Commit: `feat(launcher): the profile's model reaches the sandbox as a fourth checked value` (body: MITA-56 locked decision 1; the agent's home for agents that need a writable home).

### 2. Migration 0038: `launch_command` becomes `agent`

**Files**: `backend/migrations/versions/0038_profile_agent.py` (Appendix D), `backend/app/agents/models.py`, `driver.py` (`ProfileNow.agent`), `worker/store.py`, `acp_driver.py` (reads `turn.profile.agent`; docstring), `backend/tests/acp_helpers.py`, `tests/agents/test_acp_store.py`, `test_test_agent.py`, `test_runner.py`, `tests/security/test_db_privileges.py`, `tests/test_migrations.py`, `tests/test_stack.py` (`_acp_profile` SQL `agent = 'test'`; docstring).

**Tests first**: `test_migrations.py::test_0038_goes_down_and_up_and_the_workers_grant_follows` — at head, `information_schema.columns` has `agent_profiles.agent` and not `launch_command`, and `information_schema.column_privileges` gives `megooitadmin_agent` SELECT on `agent`; after `command.downgrade(_config(), "0037")` the same holds for `launch_command`; then `upgrade_to_head()` in `finally`. In `test_db_privileges.py`, replace `"launch_command"` with `"agent"`. Rename `launch_command` to `agent` in the other tests and helpers.

Run: `megoocolab-runner services run test -- uv run pytest -q tests/test_migrations.py tests/security/test_db_privileges.py tests/agents/test_acp_store.py tests/agents/test_test_agent.py tests/agents/test_runner.py tests/agents/test_acp_driver.py` — expect failures.

**Implement** the migration and the renames (`models.py` check text and column; `CheckConstraint` text equal to the migration's). Then `megoocolab-runner services run migrate -- sh -c 'uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head'`, and the run above — expect pass (`test_the_models_match_the_migrations` included). Commit: `refactor(agents): an agent profile's launch_command is renamed agent`.

### 3. The ACP agent table and the four lines of the launcher's agent list

**Files**: `backend/app/agents/acp_agents.py` (Appendix B), `backend/app/launcher/agents.py`, `backend/tests/agents/test_acp_agents.py`.

**Tests first** (`test_acp_agents.py`): `test_the_names_are_the_launchers_four_agents` (`[a.name for a in AGENTS] == list(launcher.agents.AGENTS)`); `test_each_image_is_named_after_its_agent` (`AGENTS[name] == f"megooitadmin-{name}-agent"`); `test_each_api_family_is_one_the_relay_counts`; `test_only_hermes_is_trusted_with_http_mcp_unsaid`; `test_entry_finds_a_name_and_nothing_else` (`entry("test")`, `entry(None)` are None). Run `megoocolab-runner services run test -- uv run pytest -q tests/agents/test_acp_agents.py tests/launcher tests/security/test_sandbox.py` — fails on import.

**Implement** both files. The sandbox suite now runs its shape test for the four agents too. Run again — pass. Commit: `feat(agents): the four ACP agents on the agent list and in one table`.

### 4. The tool-name rule (`acp_names.py`)

**Files**: `backend/app/agents/acp_names.py` (Appendix C), `backend/tests/agents/test_acp_names.py`.

**Tests first**: `test_gateway_tools_are_the_gateways` (`GATEWAY_TOOLS == set(app.gateway.tools.TOOLS)`); parametrized `test_each_agents_name_maps_to_the_gateway_tool` over `("megooitadmin: run_command", "run_command")`, `("mcp__megooitadmin__list_servers", "list_servers")`, `("mcp__megooitadmin_run_command", "run_command")`, `("editor_megooitadmin_1a2b3c4d_get_server", "get_server")`, `("megooitadmin: write_file: preview", "write_file")`; `test_codexs_wrapped_input_is_unwrapped` (`gateway_call("Tool: megooitadmin/run_command", {"server": "megooitadmin", "tool": "run_command", "arguments": {"command": "uptime"}}) == ("run_command", {"command": "uptime"})`); `test_a_built_in_tool_is_left_alone` (`("Bash", {"command": "ls"})`, `("Read /etc/hosts", None)`, `("megooitadmin_unknown_tool", {})` unchanged; `"megooitadminrun_command"` maps to nothing). Run `megoocolab-runner services run test -- uv run pytest -q tests/agents/test_acp_names.py` — fails; implement; pass. Commit: `feat(agents): one rule maps each ACP agent's tool names to the gateway's`.

### 5. The ACP client trusts a marked agent's HTTP MCP and maps tool names; the watch matches by arguments alone

**Files**: `backend/app/agents/acp_client.py`, `acp_watch.py`, `acp_driver.py`, tests `test_acp_client.py`, `test_acp_watch.py`, `test_acp_driver.py`.

**Tests first**
- `test_acp_client.py`: `test_an_agent_marked_http_mcp_unsaid_starts_without_the_line` (`start(..., http_mcp_unsaid=True)` against a scripted agent without `mcpCapabilities` → session opened); keep the existing refusal test (unmarked → `agent_no_http_mcp`); `test_tool_reports_carry_the_gateways_names` (a `ToolCallStart` titled `megooitadmin: run_command`, and a Codex-style `raw_input` wrapper, reach `on_update` as `ToolReported(…, "run_command", {...unwrapped})`).
- `test_acp_watch.py`: `test_a_name_of_no_gateway_tool_links_by_arguments_when_one_row_has_them`; `…_links_nothing_when_two_rows_have_them`.
- `test_acp_driver.py`: `test_hermes_is_started_without_the_http_mcp_line` (profile `agent="hermes"`, scripted agent lacking the line, turn replies).
Run `megoocolab-runner services run test -- uv run pytest -q tests/agents/test_acp_client.py tests/agents/test_acp_watch.py tests/agents/test_acp_driver.py tests/agents/test_acp_events.py` — fail.

**Implement**: `AcpClient.start(mcp_url, session_token, instructions, *, http_mcp_unsaid: bool = False)`: refuse `agent_no_http_mcp` only when `not (mcp and mcp.http) and not http_mcp_unsaid`. In `_Client.session_update`, every `ToolReported` is built from `acp_names.gateway_call(update.name or update.title, update.raw_input)`. Watch: Appendix C's addition, docstring updated. Driver: `entry = acp_agents.entry(agent)`, pass `http_mcp_unsaid=bool(entry and entry.http_mcp_unsaid)`. Update module docstrings. Run again — pass (the existing "built-in tool call is never linked" test still passes because no row has its arguments). Commit: `feat(agents): the worker trusts Hermes's HTTP MCP and links each agent's tool calls`.

### 6. API: ACP profiles, `backend_fixed`, `key_required`, and the agents route

**Files**: `backend/app/core/config.py` (`sandboxes_on`), `backend/app/agents/schemas.py`, `service.py`, `router.py` (Appendix E), `docker-compose.sandboxes.yml` (`backend.environment.SANDBOXES_ON: "true"` with a comment), `backend/tests/agents/test_agent_profiles_api.py`, `backend/tests/agents_helpers.py` if `profile_body` needs `agent`.

**Tests first** (`test_agent_profiles_api.py`): existing answers gain `"agent": None`. New: `test_an_acp_profile_is_created_with_its_agent` (201, answer `backend "acp"`, `agent "codex"`, event `key: set`); parametrized `test_an_acp_profile_is_checked` → 422 for unknown agent, missing agent, model `"-x"`, model with a space, no `api_base`, and a litellm profile with `agent`; `test_an_acp_profile_without_a_key_is_409_key_required` (create without key; PUT with `api_key ""`); `test_a_put_that_changes_the_backend_is_409_backend_fixed`; `test_a_change_of_agent_is_in_the_event` (`change` holds `agent` from/to); `test_the_agents_route_lists_the_four_agents_and_whether_sandboxes_are_on` (monkeypatch settings `sandboxes_on` true and false; body equals `acp_agents.AGENTS`); `test_others_get_403` covers `GET /api/agent-profiles/agents`.

Run `megoocolab-runner services run test -- uv run pytest -q tests/agents/test_agent_profiles_api.py tests/security/test_auth_coverage.py tests/security/test_permission_coverage.py tests/security/test_audit_coverage.py tests/test_settings.py` — fail. Implement; run again — pass (declare the new route wherever a coverage suite asks). Commit: `feat(agents): the Owner saves ACP profiles through the API`.

### 7. Frontend: the profile dialog's "Runs with" and agent fields

**Files**: `frontend/src/lib/agent-profiles.ts`, `frontend/src/components/settings/agent-profile-dialog.tsx`, `frontend/src/lib/auth/messages.ts`, tests `__tests__/agent-profile-dialog.test.tsx`, `lib/__tests__/agent-profiles.test.ts`.

`agent-profiles.ts`: `AgentProfile.agent: string | null`; `type AcpAgent = {name; label; api_family; api_base_example; version}`; `type AcpAgents = {sandboxes: boolean; agents: AcpAgent[]}`; `readAcpAgents()` → `apiFetch<AcpAgents>("/agent-profiles/agents")`; `API_FAMILY_TEXT = {anthropic_messages: "Anthropic Messages", openai_chat: "OpenAI Chat Completions", openai_responses: "OpenAI Responses"}`. Messages: `key_required: "An ACP profile needs a provider key. A model server without one takes any text."`, `backend_fixed: "A profile keeps what it runs with. Create a new profile instead."`.

Dialog: loads `readAcpAgents()` on mount. "Runs with" `RadioGroup` (`@/components/ui/radio-group`): "LiteLLM agent" (hint "LiteLLM calls the model with the gateway's tools.") and "ACP agent" (hint "An agent product runs in a sandbox and reaches the gateway's tools over MCP."), disabled in Edit. For ACP: "Agent" `Select` of the labels, under it "Speaks {API family} · pinned {version}"; Model placeholder `claude-sonnet-4-5` (claude-code), `gpt-5` (codex), `openai/gpt-5` (omp, hermes), hint "The provider's own model name."; "API base" required, placeholder = the agent's `api_base_example`, hint "The relay adds the agent's own path to this address."; Provider key required when none is saved; no "Remove the saved key" checkbox; two lines: "The platform counts this profile's limits: the gateway its commands, the model relay its tokens." and "The agent's own tools stay on, its web search included: a search runs at the provider, outside the sandbox."; amber `Alert` when `sandboxes` is false: "Sandboxes are off on this instance: a session with this profile fails until .env has SANDBOXES=on. You can still save it." Body sends `backend` and `agent` (`null` for LiteLLM). LiteLLM fields stay as today.

**Tests first**: mock `apiFetch` by URL; existing bodies gain `backend: "litellm", agent: null`. New: picking ACP shows Agent/hints/notes; switching agent changes the placeholders and the "Speaks … · pinned …" line; Edit of an ACP profile has "Runs with" disabled; the sandboxes-off note shows only with `sandboxes: false`; an ACP save sends `{backend: "acp", agent: "codex", …}`. Remove the assertion that no text matches `/backend/i` only if the new texts contain it (they should not).

Run (from `frontend/`): `npx vitest run src/components/settings/__tests__/agent-profile-dialog.test.tsx src/lib/__tests__/agent-profiles.test.ts` — fail; implement; pass; `npx tsc --noEmit`; `npx eslint src/components/settings/agent-profile-dialog.tsx src/lib/agent-profiles.ts src/lib/auth/messages.ts`. Commit: `feat(settings): the Owner picks an ACP agent for a profile`.

### 8. Frontend: the table's "Runs with" column and no Test for ACP profiles

**Files**: `frontend/src/components/settings/agent-profiles-page.tsx`, `__tests__/agent-profiles-page.test.tsx`.

A "Runs with" column after Name: "LiteLLM" as text, or the agent's label (from `readAcpAgents()`, else the name) with a `Badge` "ACP"; the Model cell unchanged; the Test button only on LiteLLM rows; the test line's `colSpan` 7. Under the table: "ACP profiles have no Test: the first agent session shows a failure and its reason in the chat."

**Tests first**: an ACP row shows its label and the ACP badge and has no `Test <name>` button; a LiteLLM row keeps its Test; the note shows. Run `npx vitest run src/components/settings/__tests__/agent-profiles-page.test.tsx` — fail; implement; pass; `npx tsc --noEmit`; `npx eslint src/components/settings/agent-profiles-page.tsx`. Commit: `feat(settings): the profile table shows what each profile runs with`.

### 9. The model stub answers Anthropic Messages and OpenAI Responses

**Files**: `backend/tests/model_stub.py` (Appendix H), new `backend/tests/test_model_stub.py`.

**Tests first** (against `ModelStub()` with `httpx.AsyncClient`): `test_anthropic_messages_tour_lists_then_proposes_uptime_then_replies` (three requests, a `tool_use` named `mcp__megooitadmin__list_servers` when offered, then `run_command` with the server from a `tool_result` holding `{"servers":[{"name":"acp-lab"}]}`, then text "uptime ran."); the same for Responses (`function_call` / `function_call_output`); for Chat with results named only by `tool_call_id`; `test_a_streamed_anthropic_answer_carries_usage` (`message_start` input 11, `message_delta` output 7, `message_stop`); `test_a_streamed_responses_answer_ends_with_completed_and_usage`; `test_count_tokens_answers`; `test_a_request_without_tools_gets_plain_text`; `test_the_server_is_found_in_a_wrapped_result` (JSON inside a JSON string). Then feed a streamed answer of each family through `app.relay.usage.UsageReader` and assert 11/7 and `complete`.

Run `megoocolab-runner services run test -- uv run pytest -q tests/test_model_stub.py tests/agents/test_model_client.py tests/agents/test_litellm_driver.py tests/agents/test_test_agent.py tests/agents/test_acp_driver.py tests/agents/test_runner.py tests/relay` — new ones fail; implement; all pass. Commit: `test(stack): the model stub speaks Anthropic Messages and OpenAI Responses`.

### 10. The Claude Code agent image, proven by the stack check

**Files**: `agents/claude-code/Dockerfile`, `agents/claude-code/start.sh` (Appendix F), `docker-compose.sandboxes.yml`, `tools/sandbox/docker-compose.stack.yml`, `megoocolab.toml`, `backend/tests/test_stack.py` (Appendix G).

`docker-compose.sandboxes.yml` gains, with a comment ("Only for docker compose --profile agents pull: never started; the launcher starts each as a sandbox"):
```yaml
  claude-code-agent:
    image: ghcr.io/mmhy2003/megooitadmin-claude-code-agent:${MEGOOITADMIN_VERSION:-latest}
    profiles: [agents]
```
`tools/sandbox/docker-compose.stack.yml` gains `claude-code-agent-build` like `probe-agent`: `build: ./agents/claude-code`, `image: megooitadmin-claude-code-agent:${MEGOOITADMIN_VERSION:-dev}`, `entrypoint: ["node", "-e", "setInterval(() => {}, 1 << 30)"]`, `network_mode: none`, `read_only: true`, `restart: unless-stopped`, healthcheck `["CMD", "node", "-e", "0"]` (5s/5s/5); header comment names the four agent images. `megoocolab.toml` stack description adds "the four agent images" (≤200 characters).

**Test first**: Appendix G with `ACP_AGENTS = ["claude-code"]`, and `_acp_lab` extracted from `test_an_acp_agent_completes_a_session_using_only_gateway_tools`, which now calls it. Run `megoocolab-runner services run stack -- uv run pytest -m stack -k "each_acp_agent or acp_agent_completes"` — fails (no image). Build the image, run again — pass. If Claude Code needs another path of the stub, a variable or a capability the design did not list, fix it in the stub or `start.sh` and say what in the commit body; if it takes instructions only as a replacement system prompt, note it (the design's open thread). Commit: `feat(agents): a Claude Code agent image starts a session in its sandbox`.

### 11. The Codex agent image

**Files**: `agents/codex/Dockerfile`, `agents/codex/start.sh` (Appendix F), `docker-compose.sandboxes.yml` (`codex-agent`), `tools/sandbox/docker-compose.stack.yml` (`codex-agent-build`, idle like Claude Code's), `backend/tests/test_stack.py` (`ACP_AGENTS` adds `"codex"`).

Run `megoocolab-runner services run stack -- uv run pytest -m stack -k "each_acp_agent and codex"` — fails before the image, passes after. Codex's title request goes to the stub as one more request (answered as text: no tools). Commit: `feat(agents): a Codex agent image starts a session in its sandbox`.

### 12. The omp agent image

**Files**: `agents/omp/Dockerfile`, `agents/omp/start.sh` (Appendix F), `docker-compose.sandboxes.yml` (`omp-agent`), `tools/sandbox/docker-compose.stack.yml` (`omp-agent-build`, `entrypoint: ["sleep", "infinity"]`, healthcheck `["CMD", "true"]`), `test_stack.py` (`"omp"`).

Run `megoocolab-runner services run stack -- uv run pytest -m stack -k "each_acp_agent and omp"`. If omp's report of the MCP call has no tool name, the arguments-only link (step 5) still links it; assert as Appendix G does. Commit: `feat(agents): an omp agent image starts a session in its sandbox`.

### 13. The Hermes agent image

**Files**: `agents/hermes/Dockerfile`, `agents/hermes/start.sh` (Appendix F), `docker-compose.sandboxes.yml` (`hermes-agent`), `tools/sandbox/docker-compose.stack.yml` (`hermes-agent-build`, `entrypoint: ["sleep", "infinity"]`, `user: "65534:65534"`, healthcheck `["CMD", "true"]`), `test_stack.py` (`"hermes"`).

Run `megoocolab-runner services run stack -- uv run pytest -m stack -k "each_acp_agent and hermes"`. Hermes must run as 65534, on a read-only root, with its daemon, sockets and SQLite in `/home/agent/.hermes`, within 1 GiB and 60 seconds. If it cannot be made to work within the fixed shape and the three limit settings, stop and report what failed (the design's risk: the person decides). Commit: `feat(agents): a Hermes agent image starts a session in its sandbox`.

### 14. Release, pull and CI: six images, the agent pull, the stack job's limit and the lists test

**Files**: `.github/workflows/release.yml`, `.github/workflows/ci.yml`, `Makefile`, `backend/tests/test_workflows.py`, `backend/tests/test_makefile.py`, new `backend/tests/test_agent_images.py`.

- `release.yml` images matrix: `image: [backend, frontend, claude-code-agent, codex-agent, omp-agent, hermes-agent]` plus `include` entries `{image: <name>-agent, context: agents/<name>}`; the build step's `context: ${{ matrix.context || matrix.image }}`; publish `IMAGES: backend frontend claude-code-agent codex-agent omp-agent hermes-agent` with its comment ("the images matrix; a test keeps both lists, docker-compose.yml and the agent list equal").
- `ci.yml` stack job `timeout-minutes: 50`.
- `Makefile`: in `up`, before `$(COMPOSE) $(UP)`, for the real instance with sandboxes on: `$(COMPOSE) --profile agents pull --policy missing`; `upgrade` runs `$(COMPOSE)$(if $(SANDBOX_FILES), --profile agents) pull`; comments say the agent images are pulled only with SANDBOXES=on.

**Tests first**
- `test_workflows.py`: CI limit `<= 30` except `stack` `<= 60`; `test_the_workflow_publishes_exactly_the_images_compose_pulls` → core images from `docker-compose.yml` and `docker-compose.build.yml` are `{"backend", "frontend"}`, `matrix == published == core | {f"{a.name}-agent" for a in AGENTS}`, each agent's include `context` is `agents/<name>`.
- `test_makefile.py`: with `SANDBOXES=on`, `up` has `f"{compose} --profile agents pull --policy missing"` before `f"{compose} {UP}"`; `upgrade` has `f"{compose} --profile agents pull"`; without it neither line nor `--profile` appears; a stack never has `--profile`.
- `test_agent_images.py`, for each `acp_agents.AGENTS` entry: `agents/<name>/Dockerfile` holds `ARG AGENT_VERSION=<version>` and `ENTRYPOINT ["/usr/local/bin/megoo-start"]`; `agents/<name>/start.sh` is executable in git (`git ls-files -s` mode 100755) and starts with `#!/bin/sh`; the Hermes `FROM` is `nousresearch/hermes-agent:v<version>@sha256:`; `docker-compose.sandboxes.yml` service `<name>-agent` has `image: ghcr.io/mmhy2003/megooitadmin-<name>-agent:${MEGOOITADMIN_VERSION:-latest}` and `profiles: ["agents"]`; the stack file's `<name>-agent-build` builds `./agents/<name>` as `megooitadmin-<name>-agent:${MEGOOITADMIN_VERSION:-dev}`; the launcher's image of `<name>` ends with that name; and the set of `agents/*` folders equals the names.

Run `megoocolab-runner services run test -- uv run pytest -q tests/test_workflows.py tests/test_makefile.py tests/test_agent_images.py tests/agents/test_acp_agents.py` — fail; implement; pass. Commit: `feat(release): the release builds the four agent images and make up pulls them`.

### 15. Docs: the four agents, their pins, the pull and the way out

**Files**: `README.md`, `AGENTS.md`, `docs/releasing.md`.

- `README.md`, "Agents and approvals" and "First start": the four agents with pin, API family and example API base (the table of `acp_agents.py`); an ACP profile needs a model, an API base and a key; "Runs with" is fixed once saved; no Test for ACP; `SANDBOXES=on` makes `make up` pull the four images (~3 GB, Hermes ~1.2 GB) and `make upgrade` the newest; the agents' own tools stay on, and Claude Code's and Codex's web search run at the provider: a known way out of the sandbox (text a server gave the agent can reach a search); Codex runs in `agent-full-access` inside the sandbox; Codex's extra title request per turn; a Codex turn long enough to compact fails `uncounted_api` while the profile has a token budget; turn reason `no_model`.
- `AGENTS.md`, Checks → Stack: the done-when runs each of the four agent images built from `agents/<name>/` against the model stub (now Anthropic Messages, Chat Completions and Responses); the sandbox suite pins four variables and the agent's home; how to change a pin: edit `ARG AGENT_VERSION` (and Codex's `CODEX_VERSION`, omp's two SHA-256, Hermes's digest) and `acp_agents.py` together, then run `-m stack -k each_acp_agent`; `test_agent_images.py` keeps the lists equal. Migrations section: 0038 renames the column.
- `docs/releasing.md`: six images in `images` and `publish`; twelve native builds.

No test. Commit: `docs: the four ACP agents, their pins and how to change one`.

---

## Final verification

From `backend/`:
- `megoocolab-runner services run test -- uv run pytest -q -n auto`
- `megoocolab-runner services run image -- uv run pytest -m docker`
- `megoocolab-runner services run stack -- uv run pytest -m stack` (the four `test_each_acp_agent_starts_a_session_in_its_sandbox` cases are the done-when)

From the repository root: `make test-security`, `uv run --project backend pytest tools/release`, `python tools/release/versions.py check`.

From `frontend/`: `npx tsc --noEmit`, `npm run lint`, `npm test`, `megoocolab-runner services run web -- npm run test:image`.
