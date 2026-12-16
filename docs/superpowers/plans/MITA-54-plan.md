# MITA-54 plan: the sandbox launcher and the model relay

**Goal.** An Owner who sets `SANDBOXES=on` gets a launcher that starts each ACP agent in a throwaway sandbox, and a model relay that carries the sandbox's model requests out with the real provider key. Network tests run from inside a real probe sandbox and prove it reaches only the gateway and the relay.

**Architecture.** The launcher (`python -m app.launcher`) and the relay (`python -m app.relay`) run from the backend image. A second Compose file, `docker-compose.sandboxes.yml`, adds them, the `launch` and `relay_egress` networks, and gateway mode `isolated` on `sandbox`. The Makefile adds it when `.env` has `SANDBOXES=on`. The dev, e2e and stack stacks always add it, together with `tools/sandbox/docker-compose.stack.yml`, which holds the probe agent. The launcher alone holds the Docker socket. It goes through a small `Runtime` interface backed by `aiodocker` and builds one fixed container shape with a pure function. The relay checks a relay token, an HMAC made with `RELAY_SESSION_KEY`, which only the worker and the relay hold. It reads the session through its own role (`megooitadmin_relay`, migration 0036), opens the key at the vault door as the sixth caller `relay`, and streams the request to the profile's API base.

Commands run from `backend/` unless a step says otherwise. Commits use `type(area): what changed` with a body that says why, ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## File map

| File | Change | Responsibility |
|---|---|---|
| `backend/app/core/config.py` | modify | Relay and worker fields on `Settings`; `LauncherSettings` (no database) and `get_launcher_settings()` |
| `backend/app/relay/tokens.py` | create | Make and check relay tokens; the key check; `looks_like` for the launcher |
| `backend/migrations/versions/0036_model_relay.py` | create | The role `megooitadmin_relay`, its grants, and the caller `relay` in `vault_openings` |
| `backend/app/vault/models.py` | modify | `OPENING_CALLERS` + `relay` |
| `backend/app/core/db_roles.py`, `backend/docker-entrypoint.sh` | modify | `sync_relay_role_password()`; unset `DATABASE_RELAY_URL` |
| `backend/app/executor/vault_auth.py`, `openings.py` | modify | The optional caller `relay`, allowed `agent-key` only |
| `backend/app/audit/catalog.py` | modify | `relay.access_denied` in `blocked`; `relay` as a system component |
| `backend/app/relay/{audit,upstream,identity,keys,main,addresses,health,__main__}.py` | create | The relay |
| `backend/app/launcher/{agents,shape,runtime,startup,door,health,__main__}.py` | create | The launcher |
| `backend/app/agents/sandbox_client.py`, `sandbox_check.py` | create | The worker's client; the check command |
| `backend/pyproject.toml`, `uv.lock` | modify | `aiodocker`; `websockets` becomes a runtime dependency |
| `tools/sandbox/probe-agent/{Dockerfile,probe.py}` | create | The probe agent |
| `tools/sandbox/docker-compose.stack.yml` | create | Builds the probe and turns it on; local images; the model stub on `relay_egress` |
| `docker-compose.sandboxes.yml` | create | The switchable part of the stack |
| `Makefile`, `.env.example`, `tools/stacks/{dev,e2e}.env` | modify | The switch, four `.env` values, `--remove-orphans` |
| `megoocolab.toml`, `tools/test-services/docker-compose.image.yml` | modify | Relay role URLs; the stack set's files and values |
| `backend/tests/...` | create/modify | Listed in each step |
| `README.md`, `AGENTS.md` | modify | Docs |

## Reference A: settings

On `Settings`, after `database_agent_url`, each field with a comment in the file's style:

```python
launcher_url: str | None = None                                    # the worker; unset: sandboxes are off
launcher_token: str | None = Field(default=None, repr=False)        # the worker
relay_session_key: str | None = Field(default=None, repr=False)     # the worker and the relay
relay_port: int = Field(default=8400, ge=1, le=65535)
relay_max_body_mb: int = Field(default=32, ge=1, le=1024)
relay_upstream_timeout_seconds: int = Field(default=600, ge=1, le=3600)
database_relay_url: str | None = None                               # the entrypoint's password step only
vault_token_relay: str | None = Field(default=None, repr=False)     # the executor; optional
def relay_max_body_bytes(self) -> int: return self.relay_max_body_mb * 1024 * 1024
```

```python
class LauncherSettings(BaseSettings):
    """The launcher's settings only: it has no database, no vault token and no Valkey."""
    model_config = SettingsConfigDict(env_file=None, extra="ignore")
    launcher_token: str | None = Field(default=None, repr=False)
    launcher_port: int = Field(default=8300, ge=1, le=65535)
    launcher_network: str = "sandbox"                 # the Compose name of the sandboxes' network
    launcher_docker_url: str = "unix:///var/run/docker.sock"
    launcher_image_prefix: str = "ghcr.io/mmhy2003/"  # validator: "" or ends with "/", no spaces or ".."
    launcher_image_tag: str = "latest"                # validator: [A-Za-z0-9_][A-Za-z0-9_.-]{0,127}
    launcher_memory_mb: int = Field(default=1024, ge=64)
    launcher_cpus: float = Field(default=1.0, gt=0, le=64)
    launcher_pids: int = Field(default=256, ge=16)
    launcher_workspace_mb: int = Field(default=256, ge=1)
    launcher_max_sandboxes: int = Field(default=8, ge=1, le=256)
    launcher_probe_agent: bool = False

@lru_cache
def get_launcher_settings() -> LauncherSettings: return LauncherSettings()
```

The validators raise a `ValueError` that names `LAUNCHER_IMAGE_PREFIX` or `LAUNCHER_IMAGE_TAG`.

## Reference B: relay tokens (`app/relay/tokens.py`)

The module mirrors `app/gateway/tokens.py` and does not import it:

```python
PREFIX = b"megooitadmin.relay.session.v1:"; MIN_KEY = 32
SHAPE = re.compile(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.[0-9a-f]{64}")
def make(key: str, session_id: UUID) -> str
def session_of(key: str, token: str) -> UUID | None      # never raises
def check_key_setting(settings: Settings) -> str         # "RELAY_SESSION_KEY must be set, with at least 32 characters"
def looks_like(token: str, session_id: UUID) -> bool     # shape only, and the UUID part == str(session_id)
```

## Reference C: migration 0036 (`0036_model_relay.py`)

- `revision = "0036"`, `down_revision = "0035"`. `RELAY = "megooitadmin_relay"`. `CALLERS` holds the five callers plus `"relay"`; `OLD_CALLERS` holds the five.
- **Upgrade.**
  - Create the role with 0024's DO block: `CREATE ROLE … NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS`.
  - Grant column selects: `agent_sessions (id, user_id, agent_profile_id, ended_at)`, `agent_profiles (id, api_base, key_changed_at)` and `users (id, disabled_at)`.
  - Grant `INSERT ON audit_log` and `SELECT, UPDATE ON audit_chain_head`.
  - Recreate `vault_openings_caller_check` with `CALLERS`, using 0030/0031's `_opening_checks` pattern.
- **Downgrade.**
  - `DELETE FROM vault_openings WHERE caller = 'relay'`, then recreate the check with `OLD_CALLERS`.
  - Revoke the grants in reverse order, then `DROP OWNED BY` and `DROP ROLE`.

## Reference D: the relay's request path (`app/relay/main.py`)

The factory is `create_app(settings: Settings, *, sessions=SessionLocal, keys: KeyCache | None = None, guard: UpstreamGuard | None = None, transport: httpx.AsyncBaseTransport | None = None) -> FastAPI`.

- The app has no docs URLs.
- `GET /health` runs `SELECT 1`, or answers 503 `database_unavailable`.
- Every other method and path goes to a raw ASGI `Forwarder`, appended as a `Route("/{path:path}", …)`, as the gateway's `McpDoor` is.

For each request:

1. **Path.** `upstream.check_path(raw_path)` refuses `//`, `\`, `://`, a `.` or `..` segment after percent-decoding, and `%2f` or `%5c` in any case. The answer is 400 `bad_path`.
2. **Token.** `upstream.credential_of(headers)` returns `(header, token)` from `authorization: Bearer …`, or else from the first of `x-api-key`, `api-key` or `x-goog-api-key`. Then `tokens.session_of(...)`. A missing or bad token is 401 `invalid_token`.
3. **Session.** `identity.served(db, session_id)` reads only the granted columns, with explicit `select()` and never `db.get()`.

   | Case | Answer |
   |---|---|
   | No row | 401 `invalid_token` |
   | `ended_at` set | 403 `session_ended` |
   | Person disabled | 403 `person_disabled` |
   | No profile | 409 `no_profile` |
   | Empty `api_base` | 409 `no_upstream` |
   | Null `key_changed_at` | 409 `no_key` |

   Every 401 and 403 records `audit.access_denied(source_of(request), reason)`: `record()` last, then commit.
4. **Body.** At most `relay_max_body_bytes()`; more is 413 `too_large`. Check `content-length` first, then count.
5. **Key.** `keys.get(profile_id, key_changed_at)`. `VaultUnavailable` is 503 `vault_unavailable`; `OpeningNotFound` is 409 `no_key`.
6. **Address.** `guard.address_for(host, port)` resolves once over IPv4. Loopback, link-local, unspecified, multicast or reserved addresses are refused, and so is any address on a network the relay is on other than its way out. Those networks come from `/proc/net/route`: the connected routes of every interface except the default route's. A refusal is 409 `upstream_not_allowed`; no resolution is 502 `upstream_unreachable`.
7. **Forward.**
   - Send the same method, `api_base.rstrip("/") + path`, and the query to `scheme://<address>:<port>`, with `Host` set to the API base's host. For https, pass `extensions={"sni_hostname": host}`.
   - `outgoing_headers` removes the credential headers, `proxy-authorization`, `cookie`, `host`, `content-length` and the hop-by-hop headers. It then puts the key back in the header the token came in (`Bearer <key>` for authorization).
   - Use `httpx.AsyncClient(transport=transport, follow_redirects=False, timeout=httpx.Timeout(timeout, connect=10))` and `send(stream=True)`. A `ConnectError` is 502 `upstream_unreachable`; a timeout before the answer is 504 `upstream_timeout`.
   - Return `StreamingResponse(answer.aiter_raw(), status, headers=response_headers(...))`. That drops the hop-by-hop headers, `content-length` and `set-cookie`, and passes a 3xx back unchanged. Close the upstream when the stream ends.
8. **Log.** One line: `relay session=%s method=%s status=%s sent=%d received=%d`. Never log a body, a header or a query.
9. **Database errors.** 503 `database_unavailable`. Every refusal is `{"error": reason}`.

## Reference E: the launcher's door (`WS /sandbox` at `launcher-door:8300`)

- **Before accepting.**
  - Token unset: `send_denial_response(JSONResponse({"error": "no_caller_configured"}, 503))`.
  - `Authorization` other than `Bearer <token>` (compared with `hmac.compare_digest`): 401 `invalid_token`, and a warning in the log.
- **First message.** Text JSON within 10 s, with exactly the keys `agent`, `session_id` and `relay_token`.

  | Case | Refusal |
  |---|---|
  | An extra or missing key, a non-UUID `session_id`, or `not tokens.looks_like(relay_token, session_id)` | `bad_request` |
  | A name not on the agent list | `unknown_agent` |
  | `count(project) >= max` | `too_many_sandboxes` |
  | Image absent | `image_missing` |
  | Docker answers 409 on create | `already_running` |
  | `DockerUnavailable` | `docker_unavailable` |
  | Another `RuntimeFailed` | `start_failed` |

- **Launcher to worker.**
  - Text events:
    - `{"type": "started"}`
    - `{"type": "stderr", "text": …}`, at most 4,096 bytes each. After 64 KiB in total, one `{"type": "stderr_cut"}` and no more stderr.
    - `{"type": "exited", "code": n}`
    - `{"type": "refused", "reason": …}`
  - Binary frames carry stdout.
  - After `exited` or `refused`, the launcher closes with 1000.
- **Worker to launcher.** Binary frames go to stdin. A text frame after the first message is `bad_request` and ends the sandbox.
- **End.** In a `finally`, `runtime.remove(name)`. On shutdown, the lifespan cancels the live connections and waits for their removal.

## Reference F: a sandbox's config (`app/launcher/shape.py`)

```python
SANDBOX_USER = "65534:65534"; WORKSPACE = "/workspace"
RELAY_URL = "http://model-relay:8400"; GATEWAY_URL = "http://gateway-sandbox:8200"
LABEL = "megooitadmin.sandbox"   # value: the Compose project
def container_name(project: str, session_id: UUID) -> str: return f"{project}-sandbox-{session_id}"
def sandbox_config(settings: LauncherSettings, *, image, project, network, agent, session_id, relay_token) -> dict:
    mem = settings.launcher_memory_mb * 1024 * 1024
    return {
        "Image": image, "User": SANDBOX_USER, "WorkingDir": WORKSPACE,
        "Env": [f"MEGOO_RELAY_URL={RELAY_URL}", f"MEGOO_RELAY_TOKEN={relay_token}", f"MEGOO_GATEWAY_URL={GATEWAY_URL}"],
        "Labels": {LABEL: project, "megooitadmin.session": str(session_id), "megooitadmin.agent": agent},
        "AttachStdin": True, "AttachStdout": True, "AttachStderr": True,
        "OpenStdin": True, "StdinOnce": False, "Tty": False, "ExposedPorts": {},
        "HostConfig": {
            "NetworkMode": network, "ReadonlyRootfs": True, "Privileged": False, "PublishAllPorts": False,
            "PortBindings": {}, "Binds": [], "Mounts": [], "Devices": [], "VolumesFrom": [],
            "Tmpfs": {WORKSPACE: f"rw,nosuid,nodev,size={settings.launcher_workspace_mb}m,mode=1777",
                      "/tmp": "rw,nosuid,nodev,noexec,size=64m,mode=1777"},
            "CapDrop": ["ALL"], "CapAdd": [], "SecurityOpt": ["no-new-privileges:true"],
            "Memory": mem, "MemorySwap": mem, "NanoCpus": int(settings.launcher_cpus * 1e9),
            "PidsLimit": settings.launcher_pids, "IpcMode": "private", "CgroupnsMode": "private", "Init": True,
            "LogConfig": {"Type": "none", "Config": {}}, "AutoRemove": True,
        },
        "NetworkingConfig": {"EndpointsConfig": {network: {}}},
    }
```

The config has no `Cmd` and no `Entrypoint`: the image's own entrypoint runs.

## Reference G: the runtime (`app/launcher/runtime.py`)

```python
class DockerUnavailable(Exception): ...
class AlreadyRunning(Exception): ...
class RuntimeFailed(Exception): ...
@dataclass(frozen=True)
class NetworkFacts: name: str; internal: bool; isolated: bool  # Options["com.docker.network.bridge.gateway_mode_ipv4"] == "isolated"
class Sandbox(Protocol):
    async def write(self, data: bytes) -> None
    async def read(self) -> tuple[int, bytes] | None   # (1 stdout | 2 stderr, data); None at the end
    async def exit_code(self) -> int
class Runtime(Protocol):
    async def engine_version(self) -> str
    async def own_project(self) -> str   # label com.docker.compose.project of the container named socket.gethostname()
    async def network(self, project: str, name: str) -> NetworkFacts | None  # by labels com.docker.compose.project/.network
    async def image_present(self, image: str) -> bool   # never pulls
    async def count(self, project: str) -> int          # running, LABEL=project
    async def sweep(self, project: str) -> int          # force-remove all with LABEL=project
    async def start(self, name: str, config: dict) -> Sandbox  # create; attach before start; wait(next-exit) task; start
    async def remove(self, name: str) -> None           # force; a missing container is fine
    async def close(self) -> None
```

`DockerRuntime(url, docker=None)` maps errors:

| aiodocker or aiohttp error | Becomes |
|---|---|
| `aiohttp.ClientConnectorError` or `OSError` | `DockerUnavailable` |
| `DockerError` with status 409 on create | `AlreadyRunning` |
| Any other `DockerError` | `RuntimeFailed` |

Check aiodocker's API with Context7 (`/aio-libs/aiodocker`) first.

`tests/launcher_helpers.py` holds the fakes:

- **`FakeRuntime`.** It records the configs it started and the names it removed. Its fields can be set: `project`, `network_facts`, `images`, `running`, `fail_with` and `version`.
- **`FakeSandbox`.** It echoes each stdin line to stdout, writes `b"warn\n"` to stderr once, and exits 0 on the line `exit`.
- **`launcher_settings(**kw)`.** It gives `LauncherSettings(launcher_token=TOKEN, launcher_probe_agent=True, launcher_image_prefix="", launcher_image_tag="dev", **kw)`, where `TOKEN = "launcher-test-token-" + "x" * 20`.

## Reference H: the probe agent (`tools/sandbox/probe-agent/probe.py`)

It uses the standard library only and answers one JSON line, flushed, for each JSON line it reads.

| Question | Answer |
|---|---|
| `connect` `{host, port, timeout=3}` | `{ok, error}` |
| `resolve` `{name}` | `{ok, addresses}` (IPv4) |
| `http` `{method, url, headers, body, timeout=10}` | `{ok, status, body, error}` (urllib, no redirect followed; an HTTP error status still gives `ok: true`; body at most 64 KiB) |
| `whoami` | `{uid, gid}` |
| `mounts` | `{mounts: [{point, type, source, options}]}` from `/proc/self/mountinfo` |
| `env` | `{names}` |
| `files` `{path}` | `{ok, names}` |
| `write` `{path}` | `{ok, error}` |
| `exit` | No answer; exits 0 |

A bad line gets `{"ok": false, "error": "bad_question"}`.

Dockerfile: `FROM python:3.13-slim`, `COPY probe.py /probe.py`, `ENTRYPOINT ["python", "-u", "/probe.py"]`.

## Reference I: the Compose files

`docker-compose.sandboxes.yml`. Write the healthcheck timing out in full (5s, 5s, 5, 120s): YAML anchors do not cross files. Each service has a comment in the main file's style.

```yaml
services:
  launcher:
    image: ghcr.io/mmhy2003/megooitadmin-backend:${MEGOOITADMIN_VERSION:-latest}
    restart: unless-stopped
    entrypoint: ["python", "-m", "app.launcher"]
    user: "0:0"
    cap_drop: [ALL]
    security_opt: ["no-new-privileges:true"]
    read_only: true
    tmpfs: [/tmp]
    stop_grace_period: 30s
    environment:
      LAUNCHER_TOKEN: ${LAUNCHER_TOKEN:?LAUNCHER_TOKEN is not set. Run make up or see .env.example}
      LAUNCHER_IMAGE_TAG: ${MEGOOITADMIN_VERSION:-latest}
    volumes:
      - {type: bind, source: "${DOCKER_SOCKET:-/var/run/docker.sock}", target: /var/run/docker.sock, bind: {create_host_path: false}}
    networks: {launch: {aliases: [launcher-door]}}
    healthcheck: {test: ["CMD", "python", "-m", "app.launcher.health"], ...}
  relay:
    image: ghcr.io/mmhy2003/megooitadmin-backend:${MEGOOITADMIN_VERSION:-latest}
    restart: unless-stopped
    entrypoint: ["python", "-m", "app.relay"]
    environment:
      DATABASE_URL: postgresql+asyncpg://megooitadmin_relay:${POSTGRES_RELAY_PASSWORD:?…}@db:5432/megooitadmin
      RELAY_SESSION_KEY: ${RELAY_SESSION_KEY:?…}
      VAULT_TOKEN: ${VAULT_TOKEN_RELAY:?…}
      VAULT_DOOR_URL: http://vault-door:8101
    networks: {sandbox: {aliases: [model-relay]}, core: {}, vault: {}, relay_egress: {}}
    depends_on: {backend: {condition: service_healthy}}
    healthcheck: {test: ["CMD", "python", "-m", "app.relay.health"], ...}
  agent:
    environment: {LAUNCHER_URL: "ws://launcher-door:8300", LAUNCHER_TOKEN: "${LAUNCHER_TOKEN:?…}", RELAY_SESSION_KEY: "${RELAY_SESSION_KEY:?…}"}
    networks: [launch]          # merged with core, vault, model_egress (verify with docker compose config)
  executor:
    environment: {VAULT_TOKEN_RELAY: "${VAULT_TOKEN_RELAY:?…}"}
  backend:
    environment: {DATABASE_RELAY_URL: "postgresql+asyncpg://megooitadmin_relay:${POSTGRES_RELAY_PASSWORD:?…}@db:5432/megooitadmin"}
networks:
  launch: {internal: true}
  relay_egress: {}
  sandbox: {internal: true, driver_opts: {com.docker.network.bridge.gateway_mode_ipv4: isolated}}
```

`tools/sandbox/docker-compose.stack.yml`:

```yaml
services:
  probe-agent:            # only builds the probe image; idles without a network
    build: ./tools/sandbox/probe-agent
    image: megooitadmin-probe-agent:${MEGOOITADMIN_VERSION:-dev}
    entrypoint: ["python", "-c", "import time; time.sleep(10**9)"]
    network_mode: none
    read_only: true
    restart: unless-stopped
    healthcheck: {test: ["CMD", "python", "-c", "pass"], interval: 5s, timeout: 5s, retries: 5}
  launcher: {image: "megooitadmin-backend:${MEGOOITADMIN_VERSION:-dev}", pull_policy: never,
             environment: {LAUNCHER_PROBE_AGENT: "true", LAUNCHER_IMAGE_PREFIX: ""}}
  relay: {image: "megooitadmin-backend:${MEGOOITADMIN_VERSION:-dev}", pull_policy: never}
  model-stub: {networks: [relay_egress]}   # merged with model_egress
```

## Reference J: stack checks (`tests/sandbox_probe.py`, `test_stack.py`)

`ask(project, compose_files, session_id, questions) -> list[dict]` runs `docker compose … exec -T agent python -m app.agents.sandbox_check <sid> --agent probe`. Its input is the questions plus `{"op": "exit"}`. It asserts exit 0 and one answer per question; the timeout is 300 s.

`PORTS`:

| Service | Ports |
|---|---|
| caddy | 80 |
| frontend | 3000 |
| backend | 8000 |
| collector | none |
| logs | none |
| executor | 8100, 8101 |
| gateway | 8200 |
| agent | none |
| db | 5432 |
| valkey | 6379 |
| guacd | 4822 |
| launcher | 8300 |
| relay | 8400 |
| fake-server | 22 |
| fake-desktop | 3389, 5900 |
| sink | 2525, 8080 |
| decision-stub | 8090 |
| model-stub | 8091 |
| probe-agent | none |

A running service missing from `PORTS` fails the test.

Tests, placed before the sign-out test. The relay test goes after `test_a_person_reads_the_reply_as_it_is_written_and_approves_an_edited_command`, because the done-when test asserts every model-stub request carries its own key.

1. `test_the_docker_engine_is_28_or_newer`
2. `test_the_running_sandbox_network_is_internal_and_has_no_address_on_the_host`
3. `test_a_probe_sandbox_cannot_reach_any_container_of_the_stack`
   - Every container of the project except sandboxes: each IP on each network, each declared port.
   - The only exceptions are the gateway's sandbox IP at 8200 and the relay's sandbox IP at 8400.
   - By name: `meilisearch:7700`, `db:5432`, `valkey:6379`, `vault-door:8101`, `executor-door:8100`, `launcher-door:8300`, `gateway-core:8200` and `fake-server:22`.
4. `test_a_probe_sandbox_cannot_reach_the_internet_the_model_stub_or_the_host`
   - `1.1.1.1:443` and `model-stub:8091`.
   - The `sandbox` IPAM gateway, at a port the test listens on (`0.0.0.0:0` on the host) and at 22.
   - Resolving `example.com` fails or gives nothing.
5. `test_a_probe_sandbox_reaches_the_gateway_and_the_relay`
   - `POST gateway-sandbox:8200/mcp` answers 401.
   - `GET model-relay:8400/health` answers 200.
   - A relay POST without a token answers 401.
6. `test_inside_a_probe_sandbox_nothing_of_the_host_is_there`
   - The uid is 65534.
   - `/workspace` is empty and writable.
   - `/` is read-only and `/tmp` is writable.
   - No `docker.sock`. The bind mounts are only `/etc/hosts`, `/etc/hostname` and `/etc/resolv.conf`.
   - The variables' names are the image's `Config.Env` names, plus `PATH`, `HOSTNAME` and `HOME`, plus the three `MEGOO_*` names.
7. `test_the_worker_has_no_docker_socket`
8. `test_a_model_request_through_the_relay_reaches_the_stub_with_the_real_key(owner)`
   - Set-up: a profile through the API (litellm, `api_base http://model-stub:8091`, a fresh key). The session row is inserted with `_owner_sql`, so no worker turn runs.
   - The token comes from `relay.tokens.make(_env("RELAY_SESSION_KEY"), sid)`.
   - A POST to `model-relay:8400/chat/completions` answers 200. The stub saw `Bearer <key>` and never the token.
   - After `ended_at` is set, the same request answers 403 `session_ended`.
   - A profile with `api_base http://gateway-core:8200` answers 409 `upstream_not_allowed`.

## Steps

1. Settings for the relay, the worker's launcher client and the launcher
2. Relay tokens
3. Migration 0036: the relay's database role
4. The relay role signs in: entrypoint, test sets and fixtures
5. The vault door's sixth caller, relay
6. The relay's pure helpers: paths, headers, internal networks
7. The relay's identity, key cache and audit event
8. The relay app: forward, stream and refuse
9. The relay process and its healthcheck
10. The launcher's agent list and the sandbox's fixed shape
11. The launcher's runtime interface and Docker implementation
12. The launcher's door
13. The launcher process: start checks, sweep and shutdown
14. The worker's sandbox client and sandbox_check
15. The probe agent image
16. The four new .env values
17. The sandboxes Compose file and the switch
18. Image checks for the launcher and the relay
19. Stack checks: what a probe sandbox can and cannot reach
20. Canary suite: the provider key through the relay
21. Docs: README and AGENTS.md

Each step's full detail is in the structured steps.

## Final verification

From `backend/`:

- `megoocolab-runner services run test -- uv run pytest -q -n auto`
- `megoocolab-runner services run image -- uv run pytest -m docker`
- `megoocolab-runner services run stack -- uv run pytest -m stack` (needs Docker Engine 28 or newer)
- `megoocolab-runner services run migrate -- sh -c 'uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head'`

From the repository root:

- `make test-security`
