# MITA-46 plan: the tool gateway, its risk classifier and the four platform-read tools

**Goal.** A `gateway` service answers `list_servers`, `get_server`, `query_metrics` and `list_secrets` over MCP for an agent session, limited to what its person sees, records and audits every tool call, and ships a unit-tested risk classifier and secret check for `run_command` (next task).

**Architecture.** One new package `backend/app/gateway/`, run from the backend's image as `python -m app.gateway` on `core` (alias `gateway-core`), `sandbox` (alias `gateway-sandbox`) and `exec`. A Starlette route `POST /mcp` checks the signed session token, then hands the request to the MCP SDK's `StreamableHTTPSessionManager` (stateless, JSON) around a low-level `Server`; one `dispatch.call` per tool call validates, reads, writes the `tool_calls` row and the audit event in one transaction, then answers. The classifier (`gateway/classifier/`) is pure Python: rules decide `forbidden` and a floor; a `DecisionModel` interface (only a test fake in this task) decides the rest.

## Conventions every step follows

- Work from `backend/`. Every pytest run needs a service set (the conftest refuses to start without its variables), so even pure tests run as `megoocolab-runner services run test -- uv run pytest <files>`.
- No Python linter or type checker is configured in this repository (`backend/pyproject.toml` has none), and `pytest-xdist` is not a dependency: there is no parallel form. Each step's check is its focused pytest files.
- Tests have no `__init__.py`; file basenames must stay unique across `backend/tests/`. New gateway tests live in `backend/tests/gateway/`; shared test helpers in `backend/tests/gateway_helpers.py` (beside the other `*_helpers.py`).
- Comments and docstrings: plain sentences, the density of `backend/app/executor/`. Commit subjects `type(area): sentence`, a body saying why, ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- MCP SDK: pin the v2 line, `uv add 'mcp>=2,<3'` (run in `backend/`; it updates `pyproject.toml` and `uv.lock`). v2 API used: `from mcp.server.lowlevel import Server`; `Server("megooitadmin-gateway", on_list_tools=..., on_call_tool=...)`; handlers `async (ctx: ServerRequestContext, params) -> ListToolsResult | CallToolResult`; `ctx.request` is the Starlette `Request`; `from mcp.server.streamable_http_manager import StreamableHTTPSessionManager`; `StreamableHTTPSessionManager(app=server, stateless=True, json_response=True, security_settings=TransportSecuritySettings(enable_dns_rebinding_protection=False))`, whose `run()` must be entered by the app's lifespan and which can be run once per instance. v2 does not validate a low-level tool's arguments, so the gateway does. Use the pinned version's field names for `Tool` (input schema) and `CallToolResult` (error flag) as its `mcp.types` declares them. Client in tests: `mcp.client.streamable_http.streamable_http_client(url, http_client=httpx2.AsyncClient(headers=...))` with `mcp.ClientSession(read, write)`; `httpx2` comes with `mcp` v2.

## File map

| File | Status | Responsibility |
|---|---|---|
| `backend/app/gateway/__init__.py` | new | Package docstring: the gateway, the only path from an agent to a server (PRD §7.1, §8). |
| `backend/app/gateway/classifier/__init__.py` | new | Re-exports `classify`, `Classification`, `DecisionModel`. |
| `backend/app/gateway/classifier/parse.py` | new | `parse(command) -> Parsed`: parts, wrappers, redirections, what cannot be read through. |
| `backend/app/gateway/classifier/rules.py` | new | The rule tables (`Rule`), `FORBIDDEN_TEXT`, `is_read(part)`. |
| `backend/app/gateway/classifier/model.py` | new | `DecisionModel` protocol, `checked(answer)`, `model_class(probabilities)`. |
| `backend/app/gateway/classifier/classify.py` | new | `classify(command, secret_names, model) -> Classification`, `stricter()`. |
| `backend/app/gateway/tokens.py` | new | `make(key, session_id)`, `session_of(key, token)`, `check_key_setting(settings)`. |
| `backend/app/gateway/identity.py` | new | `Identity`, `Refused`, `identify(db, session_id)`. |
| `backend/app/gateway/audit.py` | new | Action names, `access_denied()`, `tool_call_event()`. |
| `backend/app/gateway/main.py` | new | `create_app()`: `GET /health`, `POST /mcp` (the door), the MCP server; `core_address()`, `sandbox_address()`. |
| `backend/app/gateway/dispatch.py` | new | `ToolSpec`, `ToolRefused`, `ToolResult`, `call()`: the eight steps; the only writer of `tool_calls`. |
| `backend/app/gateway/tools/__init__.py` | new | `TOOLS: dict[str, ToolSpec]`. |
| `backend/app/gateway/tools/servers.py` | new | `resolve_server()`, `list_servers`, `get_server`. |
| `backend/app/gateway/tools/metrics.py` | new | `query_metrics`, `choose_window()`. |
| `backend/app/gateway/tools/secrets.py` | new | `list_secrets`. |
| `backend/app/gateway/secret_check.py` | new | `check_secrets(db, names, server_ids) -> SecretRefusal | None`. |
| `backend/app/gateway/__main__.py` | new | The process: key check, addresses, one app per address. |
| `backend/app/gateway/health.py` | new | `python -m app.gateway.health`. |
| `backend/app/core/serve.py` | new | `serve_all(servers, message)`, moved from `app/executor/__main__.py::_serve`. |
| `backend/app/vault/usable.py` | new | `usable_secrets(db, server_id, asked)`, moved from `Executor._secrets`. |
| `backend/migrations/versions/0026_gateway_grants.py` | new | The gateway role's grants. |
| `backend/app/access/deps.py` | changed | `access_of(db, user_id, platform_role)`; `load_access` calls it. |
| `backend/app/inventory/servers.py` | changed | `_tags_of` renamed `tags_of` (used by the gateway). |
| `backend/app/metrics/store.py` | changed | `WindowLine`, `read_window()`; `read_series` calls it. |
| `backend/app/metrics/ranges.py` | changed | `RAW_KEPT`, `MINUTE_KEPT`, `HOUR_KEPT_MONTHS`. |
| `backend/app/executor/service.py`, `backend/app/executor/__main__.py` | changed | Call `usable_secrets` and `serve_all`. |
| `backend/app/core/config.py`, `backend/app/core/db_roles.py`, `backend/docker-entrypoint.sh` | changed | Settings; the gateway role's password. |
| `backend/pyproject.toml`, `backend/uv.lock` | changed | `mcp>=2,<3`. |
| `docker-compose.yml`, `docker-compose.build.yml`, `Makefile`, `.env.example`, `tools/stacks/dev.env`, `tools/stacks/e2e.env`, `megoocolab.toml`, `tools/test-services/docker-compose.image.yml` | changed | The service and its variables. |
| `README.md`, `AGENTS.md` | changed | The service, `.env` lines, test variables, the new suite. |
| `backend/tests/conftest.py` | changed | `DATABASE_GATEWAY_URL`, `upgrade_to_head`, `gateway_sessions` fixture. |
| `backend/tests/gateway_helpers.py` | new | Test key, agent sessions, live server, MCP client. |
| `backend/tests/gateway/*.py`, `backend/tests/security/test_gateway.py` | new | Tests named in each step. |

## Reference: the classifier

### `parse.py`

```python
@dataclass(frozen=True)
class Part:
    argv: tuple[str, ...]       # the program first (wrappers and leading NAME=value removed); may be ()
    program: str                # os.path.basename(argv[0]) or ""
    raw: str                    # the part's tokens joined by spaces, for messages and tests
    redirects: tuple[str, ...]  # targets of >, >>, >|, &>, &>> (not of >&N)
    nested: bool = False        # True for parts parsed out of `sh -c '…'` or `eval …`

@dataclass(frozen=True)
class Parsed:
    parts: tuple[Part, ...]
    opaque: tuple[str, ...]     # reasons, in the order found, no repeats

OPAQUE_REASONS = ("substitution", "backticks", "eval", "source", "shell_code", "interpreter_code",
                  "pipe_to_shell", "heredoc", "script_path", "unsplittable")
WRAPPERS = {"sudo", "nice", "ionice", "timeout", "nohup", "env", "stdbuf", "command", "exec", "time"}
SHELLS = {"bash", "sh", "dash", "zsh", "ksh"}
INTERPRETERS = {"python", "python3", "perl", "ruby", "node", "php"}   # code flags -c, -e, -E, -r
```

Behaviour (the tests pin each line):
- Lex with `shlex.shlex(text, posix=True, punctuation_chars=";&|<>()")`, `whitespace_split=True`; line breaks outside quotes separate parts like `;` (replace them first with a quote-aware scan, or lex line by line). Separators: `;`, `&&`, `||`, `|`, `&`, `(`, `)`. A `ValueError` from shlex (unbalanced quotes) gives `Parsed(parts=(), opaque=("unsplittable",))`.
- Before lexing, the raw text is scanned: `$(` gives `substitution`, a backtick gives `backticks` (also inside quotes: bash expands them in double quotes; a false hit only raises the floor to `change`).
- A digit token right before a redirection operator is its file descriptor, not an argument. `>&` followed by digits or `-` is a descriptor copy, not a file. `<` input is ignored. `<<` gives `heredoc` (`<<<` too).
- Wrappers are looked through: leading `NAME=value` tokens; `sudo` options (`-u`, `-g`, `-C`, `-h`, `-p` take a value; other `-x` flags alone); `nice -n N`, `ionice -c N -n N`; `timeout` options then the duration; `stdbuf -oL` style flags; `env` options (`-i`, `-u NAME`, `NAME=value`) — `env` with nothing left stays the program `env`.
- `eval ARGS` gives `eval`, and the args joined are parsed as nested parts. `source FILE` / `. FILE` give `source`. A shell with `-c CODE` gives `shell_code` and CODE is parsed as nested parts (depth at most 3); a shell with a file argument gives `script_path`. An interpreter with a code flag gives `interpreter_code`. A part after `|` whose program is a shell or an interpreter gives `pipe_to_shell`. A program containing `/` whose basename no rule table and no read-list entry knows, or ending in `.sh`, gives `script_path`.

### `rules.py`

```python
@dataclass(frozen=True)
class Rule:
    name: str
    risk_class: RiskClass                      # FORBIDDEN, DESTRUCTIVE or CHANGE
    matches: Callable[[Part], bool]

FORBIDDEN_RULES: tuple[Rule, ...]          # always
SECRET_FORBIDDEN_RULES: tuple[Rule, ...]   # only when the call names a secret
DESTRUCTIVE_RULES: tuple[Rule, ...]
CHANGE_RULES: tuple[Rule, ...]
FORBIDDEN_TEXT: tuple[tuple[str, re.Pattern[str]], ...]  # on the raw command
def is_read(part: Part) -> bool
def recursive(argv) -> bool   # -r, -R, --recursive, or a combined short flag holding r/R (-rf, -fR)
```

| Rule name | Class | Matches |
|---|---|---|
| `rm_root` | forbidden | `rm` recursive with a target `/`, `/*`, or one of `/bin /boot /dev /etc /home /lib /lib64 /opt /proc /root /sbin /srv /sys /usr /var` (also with a trailing `/` or `/*`); or `rm` with `--no-preserve-root` |
| `make_filesystem` | forbidden | program `mkfs` or starting with `mkfs.`, `mke2fs`, `mkswap` |
| `wipe_disk` | forbidden | `wipefs`, `fdisk`, `sfdisk`, `sgdisk`, `parted`, `blkdiscard` |
| `write_block_device` | forbidden | `dd` with `of=/dev/X` (X not `null`), `shred` of a `/dev/` path, or a redirect target matching `^/dev/(sd|hd|vd|xvd|nvme|mmcblk|dm-|mapper/|disk/)` |
| `fork_bomb` (text) | forbidden | raw text matches `:\s*\(\s*\)\s*\{[^}]*:\s*\|\s*:` |
| `rm_root` (text) | forbidden | raw text matches `\brm\s+(-[a-zA-Z]*[rR][a-zA-Z]*\s+)+/(\*)?(\s|$|;|&|\|)` or contains `--no-preserve-root` |
| `print_environment` | forbidden, secret only | `env`/`printenv` with no argument but options; a bare `set`; `export` alone or `export -p`; `declare -p`/`declare -x`/`typeset -p` alone; any argument containing `/proc/` and ending in `/environ`; `ps` with an argument without `-` that holds `e` (`ps e`, `ps auxe`) |
| `rm_recursive` | destructive | `rm` recursive (any other target) |
| `find_delete` | destructive | `find` with `-delete`, or `-exec`/`-execdir` whose next token is `rm` |
| `shred_truncate` | destructive | `shred`, `truncate` |
| `power` | destructive | `reboot`, `shutdown`, `poweroff`, `halt`; `systemctl reboot|poweroff|halt|kexec|rescue|emergency`; `init 0|6`, `telinit 0|6` |
| `firewall` | destructive | `iptables`, `ip6tables`, `iptables-restore`, `nft`, `ufw`, `firewall-cmd`, except their reads: `iptables`/`ip6tables` with `-L`, `-S`, `--list`, `--list-rules` and no other command flag; `nft list …`; `ufw status`; `firewall-cmd` whose flags all start with `--list` or are `--state`/`--get-*` |
| `database_unit_stop` | destructive | `systemctl stop|disable|mask` or `service X stop` where a unit name contains `postgres`, `mysql`, `mariadb`, `mongod`, `redis`, `valkey` or `elasticsearch` |
| `container_data` | destructive | `docker`/`podman` `volume rm|prune`, `system prune`, `rm` with `-v`/`--volumes`, `compose down` with `-v`/`--volumes` |
| `sql_delete` | destructive | `psql`, `mysql`, `mariadb`, `sqlite3`, `mongo`, `mongosh`, `redis-cli` with an argument matching `(?i)\b(drop|truncate|delete|flushall|flushdb)\b` |
| `write_redirect` | change | a redirect target other than `/dev/null`, `/dev/stdout`, `/dev/stderr` |
| `tee` | change | `tee` with a file argument other than `/dev/null` |
| `sed_in_place` | change | `sed` with `-i`, `-i<suffix>` or `--in-place` |
| `opaque_<reason>` | change | one per opaque reason of `Parsed.opaque` (applied by `classify`, not a `Part` matcher) |
| `service_change` | change | `systemctl start|stop|restart|reload|try-restart|reload-or-restart|enable|disable|mask|unmask|daemon-reload|kill|edit|set-property|isolate`; `service X start|stop|restart|reload` |
| `packages` | change | `apt`, `apt-get`, `aptitude`, `dpkg`, `yum`, `dnf`, `rpm`, `zypper`, `apk`, `snap`, `pip`, `pip3`, except queries: `apt list|show|policy|search`, `apt-cache …` (not in the table), `dpkg -l|-L|-s|--list|--status`, `rpm -q…`, `yum|dnf list|info|search`, `apk info|search` |
| `kill` | change | `kill`, `pkill`, `killall` |
| `file_change` | change | `chmod`, `chown`, `chgrp`, `mv`, `cp`, `mkdir`, `rmdir`, `touch`, `ln`, `install`, `rm` (not recursive) |
| `user_change` | change | `useradd`, `usermod`, `userdel`, `groupadd`, `groupdel`, `passwd`, `chpasswd` |
| `container_change` | change | `docker`/`podman` `start|stop|restart|kill|pause|unpause|run|exec|rm|create|pull|update`, `compose up|down|restart|stop|start|pull` |

Read list (`is_read`): `df`, `du`, `free`, `uptime`, `uname`, `hostname` (no argument), `id`, `date` (no `-s`/`--set`), `ls`, `cat`, `head`, `tail`, `grep`, `egrep`, `fgrep`, `wc`, `stat`, `ps`, `ss`, `lsblk`, `dmesg` (none of `-c`, `-C`, `--clear`, `-D`, `-E`, `-n`), `journalctl` (none of `--vacuum-size`, `--vacuum-time`, `--vacuum-files`, `--rotate`, `--flush`, `--sync`, `--relinquish-var`, `--setup-keys`, `--update-catalog`, by prefix), `systemctl status|show|cat|list-units|list-unit-files|list-timers|list-sockets|is-active|is-enabled|is-failed` (and `systemctl` alone), `docker`/`podman` `ps|logs|inspect|images`, `ip` with an object in `addr|address|a|link|l|route|r|neigh|n|rule|ru` and no verb or a verb in `show|list|ls` (options starting with `-` skipped), `find` without `-delete`, `-exec`, `-execdir`, `-ok`, `-okdir`, `-fprint`, `-fprint0`, `-fprintf`, `-fls`, `env` and `printenv` with no command (only reached when no secret is named: with one, `print_environment` already blocked it). A part with a redirect to a file is never a read (its `write_redirect` floor wins).

### `model.py` and `classify.py`

```python
# model.py
CLASSES = ("server_read", "change", "destructive")
READ_THRESHOLD = 0.9
Probabilities = dict[str, float]

class DecisionModel(Protocol):
    async def classify(self, command: str) -> Probabilities | None: ...

def checked(answer: object) -> Probabilities | None:
    """The answer when its keys are exactly CLASSES, each a number in [0, 1], summing to 1 within 0.02; else None."""

def model_class(p: Probabilities) -> RiskClass:
    """server_read at READ_THRESHOLD or more; otherwise the stricter of the two likeliest classes."""

# classify.py
MODEL_TIMEOUT_SECONDS = 1.5
RANK = {RiskClass.SERVER_READ: 0, RiskClass.CHANGE: 1, RiskClass.DESTRUCTIVE: 2, RiskClass.FORBIDDEN: 3}

def stricter(a: RiskClass, b: RiskClass) -> RiskClass

@dataclass(frozen=True)
class Classification:
    risk_class: RiskClass
    rule: str                        # the rule that blocked or set the floor; "read_list" or "unknown_command" for rules alone
    model_asked: bool
    probabilities: Probabilities | None

async def classify(command: str, secret_names: Sequence[str], model: DecisionModel | None) -> Classification
```

Order in `classify`: parse; forbidden (`FORBIDDEN_TEXT` on the raw text, then `FORBIDDEN_RULES` on every part including nested ones, then `SECRET_FORBIDDEN_RULES` when `secret_names`) → return `forbidden`, `model_asked=False`; floor = the strictest of every part's first matching destructive or change rule and the `opaque_<reason>` of the first opaque reason (ties: the first found); model (when not None) under `asyncio.wait_for(model.classify(command), MODEL_TIMEOUT_SECONDS)`, any exception or timeout → None, then `checked()`; with an answer: `stricter(floor or SERVER_READ, model_class(p))`, `rule` = floor's name or `"model"`, `model_asked=True`; without: floor when set; else `server_read` with rule `read_list` when there is at least one part and every part `is_read`; else `change` with rule `unknown_command`. `model_asked` is True whenever the model was called, answer or not; `probabilities` is the checked answer or None.

## Reference: the gateway

### Tokens and settings

```python
# tokens.py
PREFIX = b"megooitadmin.gateway.session.v1:"
MIN_KEY = 32
def make(key: str, session_id: UUID) -> str          # f"{session_id}.{hmac_sha256(key, PREFIX + str(session_id)).hexdigest()}"
def session_of(key: str, token: str) -> UUID | None   # exactly one ".", canonical lower-case UUID, 64 lower-case hex, hmac.compare_digest
def check_key_setting(settings: Settings) -> str     # RuntimeError("GATEWAY_SESSION_KEY must be set, with at least 32 characters")
```

`Settings` (`backend/app/core/config.py`), next to the executor's: `gateway_session_key: str | None = Field(default=None, repr=False)`, `gateway_port: int = Field(default=8200, ge=1, le=65535)`, `database_gateway_url: str | None = None` (comment: the entrypoint's password step only; the API never gets it).

### Identity

```python
@dataclass(frozen=True)
class Identity:
    session_id: UUID
    profile: str          # agent_sessions.profile_name
    model: str            # agent_sessions.model or ""
    person: Person        # app.audit.Person(id=str(user id), name)
    access: Access

class Refused(Exception):
    reason: str           # invalid_token | session_ended | person_disabled

async def identify(db: AsyncSession, session_id: UUID) -> Identity
```
It reads the `agent_sessions` row (missing → `invalid_token`; `ended_at` set → `session_ended`), then `select(User.id, User.name, User.platform_role, User.disabled_at)` (never the whole row: the role has four columns), `disabled_at` set → `person_disabled`, then `access_of(db, user_id, platform_role)`. `actor(identity) -> Actor` returns `Actor.agent(session_id, profile, model)`.

### The door (`main.py`)

```python
CORE_ALIAS = "gateway-core"; SANDBOX_ALIAS = "gateway-sandbox"
MAX_BODY = 256 * 1024
def create_app(settings: Settings | None = None, *, sessions: async_sessionmaker | None = None,
               model: DecisionModel | None = None) -> FastAPI
def address_of(alias: str) -> str   # socket.gethostbyname
```
`FastAPI(title="MegooITAdmin gateway", docs_url=None, redoc_url=None, openapi_url=None, lifespan=...)`; the lifespan enters the app's own `StreamableHTTPSessionManager.run()`. `create_app` calls `check_key_setting` first. Routes: `GET /health` (200 `{"status": "ok"}` after `SELECT 1`, else 503 `database_unavailable`, like the executor's) and `Route("/mcp", endpoint=McpDoor(...), methods=["POST"])`, where `McpDoor` is a class with `async __call__(scope, receive, send)` (Starlette keeps a non-function endpoint as a raw ASGI app). `McpDoor`: (1) a `Content-Length` over `MAX_BODY`, or a body that grows past it while it is buffered, answers 413 `{"error": "too_large"}` with no event; (2) `Authorization: Bearer <token>` through `tokens.session_of`, then `identify` in one database session; a failure records `gateway.access_denied` (its own transaction, `record()` last) and answers 401 `{"error": "<reason>"}`; (3) it sets `scope.setdefault("state", {})["identity"] = identity` and passes the buffered body to `manager.handle_request(scope, replay_receive, send)`. The MCP handlers read `ctx.request.state.identity`.

### Dispatch

```python
@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    arguments: type[BaseModel]          # model_config = ConfigDict(extra="forbid")
    risk_class: RiskClass
    run: Callable[[AsyncSession, Identity, BaseModel, datetime], Awaitable["ToolResult"]]

@dataclass(frozen=True)
class ToolResult:
    answer: dict[str, Any]              # JSON-ready (datetimes already strings)
    counts: dict[str, int]              # e.g. {"servers": 3}
    truncated: bool = False
    server: Server | None = None        # the one server the call named, for the target and server_group_id

class ToolRefused(Exception):
    def __init__(self, reason: str, *, blocked: bool = False, server: Server | None = None): ...

@dataclass(frozen=True)
class Answer:
    ok: bool
    body: dict[str, Any]                # the answer, or {"error": reason}

async def call(sessions, identity: Identity, name: str, arguments: dict | None, source: Source,
               tools: Mapping[str, ToolSpec] = TOOLS) -> Answer
```
Steps: unknown name → event `tool_call.failed` (`{"tool": name[:64], "reason": "unknown_tool"}`, no row, no risk class) → `unknown_tool`. Validation error → row `failed`/`invalid_arguments` with the arguments as sent, event detail `{"tool", "reason": "invalid_arguments", "arguments": sorted(sent keys)}`. Otherwise one session: `spec.run(db, identity, args, now)`; `ToolRefused(blocked=True)` → row `blocked`, detail `not_visible`, event `tool_call.blocked` (`{"tool", "reason": "not_visible", "server_id"}`), agent gets `server_not_found`; `ToolRefused` → row `failed`, detail the reason, event `tool_call.failed`; success → row `run`, event `tool_call.run` (`{"tool", "arguments": args.model_dump(mode="json", exclude_none=True), **counts, "truncated"}`). Row: `ToolCall(id=uuid4(), session_id, tool, arguments=<as sent>, risk_class=spec.risk_class, state, detail, finished_at=now)`; `db.add(row)`, then `record(db, event)` last, then `commit`. `AuditChainBusy`, `SQLAlchemyError` or `OSError` anywhere in that session → rollback, log, `Answer(False, {"error": "record_failed"})`. Log one line per call: `tool call session=<id> tool=<name> outcome=<state or reason> ms=<n>`; never a token, a value or an answer.

Event (`gateway/audit.py::tool_call_event`): actor `Actor.agent(...)`, `on_behalf_of=identity.person`, `context={"agent_session_id", "tool_call_id"}` plus `server_group_id` when one server is known, `target=Target(type="server", id, name)` when known, `risk_class=spec.risk_class`, `source`, result success for run and failure otherwise. `access_denied(source, reason)`: actor `Actor.system("gateway")`, failure, `result_detail={"reason": reason}`.

### Tool arguments and answers

```python
ServerRef = Annotated[str, StringConstraints(min_length=1, max_length=255)]

class ListServersArgs(Args):   # Args = BaseModel with extra="forbid"
    group: Annotated[str, StringConstraints(min_length=1, max_length=255)] | None = None   # name or ID
    tags: Annotated[list[Annotated[str, StringConstraints(min_length=1, max_length=32)]], Field(max_length=20)] = []
    os: Literal["linux", "windows"] | None = None
    state: Literal["reachable", "unreachable", "not_monitored"] | None = None

class GetServerArgs(Args):
    server: ServerRef

class QueryMetricsArgs(Args):
    server: ServerRef
    metrics: Annotated[list[MetricName], Field(min_length=1, max_length=MAX_METRICS)]
    last: Annotated[str, StringConstraints(pattern=r"^[1-9][0-9]{0,3}[mhd]$")] | None = None
    start: AwareDatetime | None = None
    end: AwareDatetime | None = None
    max_points: Annotated[int, Field(ge=1, le=360)] = 60
    instance: Annotated[str, StringConstraints(min_length=1, max_length=200)] | None = None
    # model_validator: either `last`, or both `start` and `end` with start < end; never both forms

class ListSecretsArgs(Args):
    server: ServerRef | None = None
```

Server view (`tools/servers.py::server_view(server, group_name, tags, status)`): `{"id", "name", "group", "os", "role", "tags", "state", "reason", "since", "last_sample_at", "host_key_state"}`; times as `app.metrics.overview.iso()` or None; `state`/`reason`/`since` None without a `server_status` row; `host_key_state` from `app.inventory.servers.host_key_state`. `get_server` adds `"latest": {"time", "cpu", "mem", "load", "disk": {"mount", "percent"} | None, "rx", "tx"}` from `read_overview(db, [id], now=now)[id].overview`, all None when its `time` is None. `resolve_server(db, access, ref)`: a UUID → by ID, else by `lower(name)`; not found → `ToolRefused("server_not_found")`; not `access.sees(group)` → `ToolRefused("server_not_found", blocked=True, server=server)`.

### `query_metrics` window

`ranges.py` gains `RAW_KEPT = timedelta(hours=48)`, `MINUTE_KEPT = timedelta(days=30)`, `HOUR_KEPT_MONTHS = 13` (migration 0008's retention policies). `choose_window(start, end, now, max_points) -> (source, step, origin)`: `start < months_before(now, 13)` → `window_too_old`; source `raw` when `start >= now - RAW_KEPT`, `1m` when `start >= now - MINUTE_KEPT`, else `1h`; the store's own step is 10 s (raw, as the charts' 1h range), 1 min or 1 h; `step = own * ceil((end - start) / (own * max_points))`; `origin = start` floored to the store's own step. `last` gives `end = now`, `start = now - N unit`; `end > now` → `invalid_arguments`. Lines sorted by (metric, instance), first 50 kept, `truncated` when more. Per line: `min` (min of mins), `max`, `avg` (weighted by `samples`), `last` (the last point's average), `time` (iso strings), `avg_points`. Answer `{"server", "start", "end", "step_seconds", "source", "lines", "truncated"}`.

### `read_window` (metrics store)

```python
@dataclass(frozen=True)
class WindowLine:
    metric: str
    instance: str
    time: list[datetime]
    avg: list[float]
    min: list[float | None]
    max: list[float | None]
    samples: list[int]           # raw: count(*), or 1 per sample without a step; rollups: sum(samples)

async def read_window(session, server_id, metrics, start, end, source: Source, step: timedelta | None,
                      *, origin: datetime | None = None, instance: str | None = None) -> list[WindowLine]
```
`step=None` only for `raw` (every sample; `ValueError` otherwise). `origin=None` keeps `time_bucket(step, t)` (epoch-aligned, as the charts are now); with an origin, `time_bucket(step, t, origin)`. `read_series` becomes `read_window(..., now - range_.window, now, range_.source, range_.step)` mapped to `Series` without `samples`.

## Steps

### 1. The classifier's parser splits a command into parts and names what it cannot read through

Files: create `backend/app/gateway/__init__.py`, `backend/app/gateway/classifier/__init__.py` (empty re-exports for now), `backend/app/gateway/classifier/parse.py`; test `backend/tests/gateway/test_classifier_parse.py`.

Write the tests first (pure, no fixtures), one per behaviour of "Reference: parse.py": `;`, `&&`, `||`, `|`, `&` and a line break each split parts; quotes keep `;` inside one argument; `sudo -u postgres psql`, `nice -n 10 du`, `timeout 5 df`, `nohup x`, `env A=1 B=2 ls` and `FOO=1 ls` all give program `ls`/`psql`/`du`/`df`; `env` alone stays `env`; `echo x > /tmp/f`, `>> f`, `2> f`, `&> f` record the target, `2>&1` and `< in` record nothing; `$(id)`, a backtick, `eval`, `source x`, `. x`, `bash -c 'ls'`, `python3 -c 'x'`, `curl x | sh`, `cat <<EOF`, `./deploy.sh`, `/opt/run.sh`, `bash deploy.sh` and `echo 'unbalanced` each give their reason; `bash -c 'rm -rf /'` yields a nested part `rm -rf /`; `/usr/bin/ls` has program `ls` and no `script_path`; the reasons are not repeated.

Run: `megoocolab-runner services run test -- uv run pytest tests/gateway/test_classifier_parse.py` — fails on the missing module.

Implement `parse.py` as specified (data classes `Part`, `Parsed`, constants `OPAQUE_REASONS`, `WRAPPERS`, `SHELLS`, `INTERPRETERS`, function `parse`). `script_path` needs to know which programs are known: take a `known: Callable[[str], bool] | None = None` argument (default: nothing known beyond wrappers, shells and interpreters); step 2 passes `rules.known_program`.

Run again: passes. Commit: `feat(gateway): the classifier splits a command into parts and names what it cannot read through`.

### 2. The rules block forbidden commands and set a floor; without a model they decide alone

Files: create `backend/app/gateway/classifier/rules.py`, `backend/app/gateway/classifier/classify.py` (rules-alone path only: `model` must be None here), test `backend/tests/gateway/test_classifier_rules.py`.

Tests first (pure; `asyncio_mode=auto`, so `async def test_…` with `await classify(cmd, [], None)`): one parametrized case per row of the rule table with its expected class and rule name; every forbidden family also inside `bash -c '…'`, after `sudo`, and as a later part (`ls; rm -rf /`); `rm -rf /tmp/x` is destructive, not forbidden; `env`, `printenv`, `set`, `export`, `declare -p`, `cat /proc/1/environ`, `ps auxe` are forbidden with `secret_names=["DB_PASS"]` and not without; every read-list program alone is `server_read` with rule `read_list`; a read redirected to a file (`df > /tmp/x`) is `change`/`write_redirect`; `df > /dev/null` stays a read; each opaque reason gives `change`/`opaque_<reason>`; unbalanced quotes give `change`/`opaque_unsplittable`; `systemctl status nginx` read, `systemctl restart nginx` change, `systemctl stop postgresql` destructive; `iptables -L` read, `iptables -F` destructive; `dmesg -c` and `journalctl --vacuum-time=1d` not reads (`change`/`unknown_command`); `ls; reboot` is destructive (strictest part wins); `frobnicate --all` is `change`/`unknown_command`; `model_asked` is False everywhere.

Run: `megoocolab-runner services run test -- uv run pytest tests/gateway/test_classifier_rules.py tests/gateway/test_classifier_parse.py` — fails.

Implement the tables, `FORBIDDEN_TEXT`, `is_read`, `recursive`, `known_program(name)` (true for any program a table or the read list names) and `classify`/`Classification`/`stricter`/`RANK` per "Reference: model.py and classify.py", skipping the model branch. `classifier/__init__.py` re-exports `classify`, `Classification`.

Run again: passes. Commit: `feat(gateway): the rules block forbidden commands and give every other command a floor`.

### 3. The decision model raises a class above the floor and is never asked about a forbidden command

Files: create `backend/app/gateway/classifier/model.py`; change `classify.py`; test `backend/tests/gateway/test_classifier_model.py`.

Tests first, with a fake in the test file: `class FakeModel: def __init__(self, answer=None, *, raises=None, delay=0.0)`; `calls: list[str]`; `async def classify(self, command)` sleeps `delay`, raises `raises`, or returns `answer`. Cases: `{"server_read": 0.9, "change": 0.08, "destructive": 0.02}` on an unknown program → `server_read`, `model_asked` True, probabilities kept; 0.89/0.1/0.01 → `change`; 0.1/0.4/0.5 → `destructive`; 0.5/0.1/0.4 → `destructive` (stricter of the two likeliest); a destructive floor (`reboot`) with a read answer stays `destructive`, rule `power`; a change floor (`df > /tmp/x`) with a read answer stays `change`; `rm -rf /` → forbidden and `calls == []`; `env` with a secret named → forbidden, no call; no answer (None), an exception, `delay` past `MODEL_TIMEOUT_SECONDS` (monkeypatch it to 0.05), a missing class, an extra key, a value of 1.5, and a sum of 0.7 all give the rules-alone class with `model_asked` True and `probabilities` None; `model=None` gives `model_asked` False. Also unit tests of `checked()` and `model_class()`.

Run: `megoocolab-runner services run test -- uv run pytest tests/gateway/test_classifier_model.py tests/gateway/test_classifier_rules.py` — fails.

Implement `model.py` and the model branch of `classify` per the reference. Export `DecisionModel` from `classifier/__init__.py`.

Run again: passes. Commit: `feat(gateway): a decision model may raise a command's class above the rules' floor`.

### 4. A session token is signed with the gateway's key, and the gateway's settings exist

Files: create `backend/app/gateway/tokens.py`; change `backend/app/core/config.py`; tests `backend/tests/gateway/test_tokens.py`, `backend/tests/test_settings.py`.

Tests first. `test_tokens.py` (pure): `session_of(key, make(key, id)) == id`; a changed ID (MAC kept), a changed MAC character, another key, upper-case hex, an extra `.`, a non-canonical UUID, `""` and `"garbage"` give None; `check_key_setting` raises naming `GATEWAY_SESSION_KEY` for None and for 31 characters and returns the key at 32. `test_settings.py`: `test_the_gateway_settings_have_their_defaults` (key None, port 8200, `database_gateway_url` None); `test_the_gateway_session_key_is_never_in_a_repr`; `GATEWAY_PORT=0` is refused.

Run: `megoocolab-runner services run test -- uv run pytest tests/gateway/test_tokens.py tests/test_settings.py` — fails.

Implement per "Tokens and settings". Run again: passes. Commit: `feat(gateway): an agent session's token is signed with the gateway's key`.

### 5. Migration 0026 gives the gateway's role what its read tools need

Files: create `backend/migrations/versions/0026_gateway_grants.py` (revision `"0026"`, down `"0025"`, docstring line `the gateway's grants: the inventory, metrics, roles, secrets' names and the audit log`); change `backend/tests/security/test_db_privileges.py`, `backend/tests/test_migrations.py`.

Tests first: in `test_db_privileges.py`, `GATEWAY_GRANTS` gains `servers`, `server_groups`, `server_tags`, `server_status`, `metrics`, `metrics_1m`, `metrics_1h`, `role_grants`, `secrets`, `secret_grants`: `SELECT`; `audit_log`: `INSERT`; `audit_chain_head`: `SELECT`, `UPDATE`, with a comment per group; `GATEWAY_COLUMN_GRANTS` adds `("users", c, "SELECT")` for `id`, `name`, `platform_role`, `disabled_at`. In `test_migrations.py`: `test_0026_goes_down_and_up_again` (downgrade to `0025`: the gateway has no privilege on `servers` or column grant on `users`; `upgrade_to_head()` in `finally`; then it has them), checked with `has_table_privilege('megooitadmin_gateway', 'servers', 'SELECT')` and `has_column_privilege('megooitadmin_gateway', 'users', 'name', 'SELECT')` through the file's `_fetch`.

Run: `megoocolab-runner services run test -- uv run pytest tests/security/test_db_privileges.py tests/test_migrations.py` — fails.

Implement the migration: `GATEWAY = "megooitadmin_gateway"`; `upgrade()` issues `GRANT SELECT ON servers, server_groups, server_tags, server_status TO …`, `GRANT SELECT ON metrics, metrics_1m, metrics_1h TO …`, `GRANT SELECT ON role_grants TO …`, `GRANT SELECT (id, name, platform_role, disabled_at) ON users TO …`, `GRANT SELECT ON secrets, secret_grants TO …`, `GRANT INSERT ON audit_log TO …`, `GRANT SELECT, UPDATE ON audit_chain_head TO …`; `downgrade()` revokes each in reverse. Try it on the scratch database: `megoocolab-runner services run migrate -- sh -c 'uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head'`.

Run again: passes. Commit: `feat(gateway): the gateway's role reads the inventory, metrics, roles and secrets' names`.

### 6. The backend gives the gateway's role its password, and the test and image sets sign in as it

Files: change `backend/app/core/db_roles.py`, `backend/docker-entrypoint.sh`, `backend/tests/conftest.py`, `megoocolab.toml`, `tools/test-services/docker-compose.image.yml`, `AGENTS.md`; tests `backend/tests/test_db_roles.py`, `backend/tests/test_container.py`.

`db_roles.py`: `sync_gateway_role_password(settings=None) -> bool` from `DATABASE_GATEWAY_URL` (same shape as the executor's); `main()` calls it after the executor and prints `Set the password of megooitadmin_gateway.` or `DATABASE_GATEWAY_URL is not set: megooitadmin_gateway keeps no login, so the gateway cannot sign in.`; module docstring updated (the agent role still has no step). Entrypoint: echo line names the gateway role; `unset … DATABASE_GATEWAY_URL`. `conftest.py`: `os.environ["DATABASE_GATEWAY_URL"] = _test_url("TEST_DATABASE_GATEWAY_URL")`, `upgrade_to_head` calls `sync_gateway_role_password()`, docstrings name it, and a fixture `gateway_sessions(database_at_head)` like `executor_sessions`. `megoocolab.toml` `[services.test.env]`: `TEST_DATABASE_GATEWAY_URL = "postgresql+asyncpg://megooitadmin_gateway:megooitadmingateway@localhost:${DB_PORT}/megooitadmin_test"`; `[services.image.env]`: `IMAGE_GATEWAY_DATABASE_URL` likewise on `megooitadmin`. Image compose: backend gets `DATABASE_GATEWAY_URL: postgresql+asyncpg://megooitadmin_gateway:megooitadmingateway@db:5432/${DB_NAME}`. `AGENTS.md` Checks: the test set also sets `TEST_DATABASE_GATEWAY_URL`, the image set `IMAGE_GATEWAY_DATABASE_URL`.

Tests first: `test_db_roles.py` — `test_the_gateway_role_gets_login_and_its_password`, `test_a_gateway_url_with_another_user_is_refused`, `test_without_the_gateway_url_the_step_says_so_and_exits_0` (copy the executor's three; extend the module's `_settings`/env helpers). `test_container.py` — `test_the_gateway_role_logs_in_and_is_not_a_superuser` with `IMAGE_GATEWAY_DATABASE_URL`.

Run: `megoocolab-runner services run test -- uv run pytest tests/test_db_roles.py tests/security/test_db_privileges.py` and `megoocolab-runner services run image -- uv run pytest -m docker -k role_logs_in` — fail first, pass after.

Commit: `feat(gateway): the backend sets the gateway role's password at start`.

### 7. The executor's secret check becomes one function the gateway calls for every target server

Files: create `backend/app/vault/usable.py`, `backend/app/gateway/secret_check.py`; change `backend/app/executor/service.py`; test `backend/tests/gateway/test_secret_check.py`.

`usable.py`: `async def usable_secrets(db, server_id: UUID, asked: Sequence[str]) -> tuple[str | None, list[Secret]]`, the body of `Executor._secrets` unchanged except it takes the server's ID. `Executor.prepare` calls it; `_secrets` is deleted. `secret_check.py`: `@dataclass(frozen=True) class SecretRefusal: reason: str; server_id: UUID` and `async def check_secrets(db, names, server_ids) -> SecretRefusal | None` (empty `names` → None; servers in the given order; first failure returned). Docstring: it opens nothing; the gateway's role cannot read `secret_values`.

Tests first (sessions from the `gateway_sessions` fixture, rows from `vault_helpers.make_group`, `make_server`, `make_secret` and a grant inserted as the owner; use `clean_vault`): `unknown_secret`, `secret_not_exportable`, `duplicate_env_var`, `secret_not_allowed`, each with the server it failed on; `db_pass` matches a secret stored as `DB_PASS`; two servers where the second lacks the grant → `secret_not_allowed` on the second; all allowed → None; no names → None.

Run: `megoocolab-runner services run test -- uv run pytest tests/gateway/test_secret_check.py tests/executor/test_executor_service.py tests/executor/test_executor_door.py` — the new file fails, then all pass.

Commit: `refactor(vault): the executor's secret check is one function the gateway calls too`.

### 8. The metrics store reads any window, and the charts read through it

Files: change `backend/app/metrics/store.py`, `backend/app/metrics/ranges.py`; test `backend/tests/metrics/test_store.py` (or a new `backend/tests/metrics/test_window.py`).

Tests first (`test_window.py`, owner writes as in `test_series.py`): a raw window with a 10 s step and an `origin` gives buckets starting at the origin, with `samples` counts; `step=None` gives every sample with `samples` all 1; a `1m` window weights averages by sample counts and returns `samples`; `instance="sda"` keeps only that instance; `step=None` with `source="1m"` raises `ValueError`; `RAW_KEPT`, `MINUTE_KEPT` and `HOUR_KEPT_MONTHS` equal 48 h, 30 days and 13.

Run: `megoocolab-runner services run test -- uv run pytest tests/metrics/test_window.py tests/metrics/test_series.py tests/metrics/test_metric_routes.py` — the new file fails.

Implement `WindowLine` and `read_window` per the reference; rewrite `read_series` on it, keeping its output and docstring meaning. Run again: all pass (the charts' tests unchanged). Commit: `refactor(metrics): the charts and query_metrics read one window query`.

### 9. The gateway's door checks the session token and serves MCP

See the step detail in the `steps` array (step 9) for the full contract; summary here: add `mcp>=2,<3`; `access_of`; `identity.py`; `gateway/audit.py` (`access_denied`); `main.py` with `GET /health` and the `POST /mcp` door; `tools/__init__.py` with an empty `TOOLS`; `gateway_helpers.py`; `test_gateway_door.py`.

### 10. Every tool call is recorded with its event, and list_servers and get_server answer

See step 10 detail: `dispatch.py`, `tools/servers.py`, `inventory.servers.tags_of`, `test_gateway_record.py`, the server half of `test_gateway_tools.py`.

### 11. query_metrics answers a window with a summary and thinned points

See step 11 detail: `tools/metrics.py`, `test_gateway_metrics.py`.

### 12. list_secrets shows the secrets allowed on servers the person sees

See step 12 detail: `tools/secrets.py`, the rest of `test_gateway_tools.py`.

### 13. The gateway runs as its own process from the backend's image

See step 13 detail: `app/core/serve.py`, `gateway/__main__.py`, `gateway/health.py`, `test_container.py`.

### 14. The stack runs the gateway on core, sandbox and exec

See step 14 detail: `docker-compose.yml`, `docker-compose.build.yml`, `Makefile`, `.env.example`, `tools/stacks/*.env`, `megoocolab.toml`, `README.md`, `test_makefile.py`, `test_stack.py`.

### 15. The gateway security suite proves no value and no hidden server leaks

See step 15 detail: `tests/security/test_gateway.py`, `test_audit_coverage.py`, `AGENTS.md`.

(The `steps` array carries each step's full detail: files, tests first, commands, implementation and commit message.)

## Requirement map

| Design requirement | Step |
|---|---|
| Rules: forbidden, floor, read list; parse | 1, 2 |
| Decision model interface, 0.9 threshold, no answer → rules alone, model never asked for forbidden | 3 |
| Signed session token, key ≥ 32, never in a repr | 4, 9, 13 |
| Migration 0026 grants, `GATEWAY_GRANTS` | 5 |
| Role password, entrypoint, test/image sets | 6 |
| Secret check per server, shared with the executor | 7 |
| `read_window`, charts on it | 8 |
| `POST /mcp`, 401 + `gateway.access_denied`, health, 256 KiB | 9 |
| Eight steps of a tool call, row + event in one transaction, `record_failed`, unknown tool, bad arguments, blocked vs failed | 10 |
| `list_servers`, `get_server` (no address, port, account, key) | 10 |
| `query_metrics` window, store, step, summary, 50-line cap, refusals | 11 |
| `list_secrets`, `tools/list` names exactly four | 12 |
| `python -m app.gateway`, two listeners, health, image check | 13 |
| Compose service, networks, `.env`, docs, stack checks | 14 |
| Security suite, route pin, AGENTS.md | 15 |

## Final verification

From `backend/`, all on the last step:

- `megoocolab-runner services run test -- uv run pytest` (the full backend suite; no parallel form exists: `pytest-xdist` is not a dependency)
- `megoocolab-runner services run image -- uv run pytest -m docker`
- `megoocolab-runner services run stack -- uv run pytest -m stack`
- `make test-security` (from the repository root)
- `megoocolab-runner services run migrate -- sh -c 'uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head'`
- `uv run --project backend pytest tools/release` and `python tools/release/versions.py check` (repository root), since `uv.lock` changed.

The frontend is untouched; its checks are not needed.
