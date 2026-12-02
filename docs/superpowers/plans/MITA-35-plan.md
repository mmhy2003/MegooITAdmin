# MITA-35 plan: RDP and VNC desktops through guacd, with recording

## Goal

A person with Connect desktop opens a Windows server's desktop (RDP, NLA, pinned certificate) or a Linux server's desktop (VNC) as a tab on the Sessions page, signed in with a password the backend keeps sealed. The group's policy applies, and every desktop is recorded encrypted, replayed at `/audit/sessions/{id}`, watched and ended by an Owner, with a clipboard and a shared drive switched per group.

## Architecture

A new `backend/app/desktop/` package speaks the Guacamole protocol to the `guacd` daemon (`guac.py`, the only module that talks to it). `WS /api/ws/desktop` admits the person, opens the `guacd` connection with parameters built server-side (`params.py`), and bridges instructions both ways through an allow-list (`filter.py`), recording what `guacd` sends (and the person's pointer) through MITA-33's `Recorder` into `session_recording_chunks`. The terminal's pieces are reused: `remote/sessions.py` rows and events (now with a protocol), `remote/live.py` (watchers, end requests, idle clock), the replay route (a second reader streams a Guacamole dump), retention, and the security suites. The frontend loads `guacamole-common-js` lazily, drives a `Guacamole.Client` over its own tunnel on the desktop socket, and keeps desktops and terminals as tabs of one store.

## Conventions (every step)

- Backend tests: `cd backend && megoocolab-runner services run test -- uv run pytest <paths>`. Frontend: `cd frontend && npx vitest run <paths>`, then `npx tsc --noEmit` and `npx eslint <changed files>`.
- Lines at most 120 columns. Docstrings and comments follow the surrounding style (module docstrings describe the protocol, as `remote/terminal.py` does).
- Tests first: write them, run them and see them fail, implement, run them again until green, then run the whole touched suite (`tests/remote tests/desktop tests/inventory`, or `npm test`).
- Commits: conventional commits, a body that says why, ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Never commit `.megoocolab/` or plan files.
- Every new service, port or variable a check needs goes into `megoocolab.toml`, its Compose files and `AGENTS.md` in the same step.

## File map

| File | Status | Responsibility |
|---|---|---|
| `tools/fake-desktop/Dockerfile`, `entrypoint.sh`, `swap-certificate`, `docker-compose.test.yml`, `docker-compose.stack.yml` | new | Xvfb screen served by FreeRDP's shadow server (NLA, self-signed cert) and x11vnc (password); guacd sharing its network in the test set |
| `megoocolab.toml`, `Makefile`, `AGENTS.md` | modify | Test set gains `fake-desktop` + `guacd` (ports `RDP_PORT`, `VNC_PORT`, `TEST_GUACD_PORT`); stack set and `make up STACK=` gain the fake desktop |
| `backend/tests/fake_desktop.py`, `backend/tests/conftest.py` | new/modify | `FakeDesktop` helper, `fake_desktop` fixture, `GUACD_HOST/PORT` and `DESKTOP_DRIVE_DIR` for tests |
| `docker-compose.yml`, `.env.example`, `backend/Dockerfile` | modify | `guacd` service, `desktop` network, `desktop_drive` volume, the drive directory, the settings |
| `backend/app/core/config.py` | modify | `guacd_host`, `guacd_port`, `desktop_recording_max_mb`, `desktop_drive_dir` |
| `backend/migrations/versions/0017_desktops.py` | new | Protocol check, two group switches, `server_desktop_accounts` |
| `backend/app/desktop/guac.py` | new | Codec, parser, `GuacdConnection`, `open_connection`, `join_connection` (C1) |
| `backend/app/desktop/params.py` | new | Pure: `desktop_protocol`, `cert_fingerprint_param`, `connection_params` (C3) |
| `backend/app/desktop/filter.py` | new | Pure: `BrowserFilter`, `GuacdFilter`, `ClipboardHold` (C4) |
| `backend/app/desktop/certs.py` | new | `fetch_certificate`, `certificate_info` (C5) |
| `backend/app/desktop/models.py`, `crypto.py`, `accounts.py`, `schemas.py`, `router.py` | new | Desktop accounts and their routes, `desktop-access` (C2, C6) |
| `backend/app/desktop/access.py` | new | `first_desktop_refusal` (C6) |
| `backend/app/desktop/socket.py`, `watch.py` | new | `WS /api/ws/desktop`, `WS /api/ws/desktop/watch` (C7, C9) |
| `backend/app/desktop/drive.py`, `drive_router.py` | new | `SessionDrive`, `sweep_leftovers`, drive routes (C8) |
| `backend/app/ssh/hostkeys.py` | modify | `x509 <base64 DER>` lines: fingerprint and type |
| `backend/app/inventory/connection.py`, `connection_schemas.py`, `servers.py`, `server_schemas.py`, `actions.py`, `models.py` | modify | Certificate fetch/pin/review/keep, `vnc_port`, `ServerOut` desktop fields, edits clear a certificate, account actions, group switches |
| `backend/app/remote/sessions.py`, `live.py`, `recording.py`, `policy.py`, `models.py`, `history.py`, `schemas.py`, `router.py`, `actions.py`, `file_events.py`, `files_router.py`, `watch.py` | modify | Protocol everywhere, flush size, Guacamole dump reader, switches, type filter, replay by protocol, clipboard and drive events, terminal routes refuse desktops |
| `backend/app/access/deps.py` | modify | `require_any_grant` for the second-factor route |
| `backend/app/main.py` | modify | Routers; start-up sweep of drive folders |
| `backend/tests/desktop/*`, `tests/inventory/*`, `tests/remote/*`, `tests/security/*`, `tests/test_migrations.py`, `tests/test_settings.py`, `tests/test_stack.py` | new/modify | Tests |
| `frontend/package.json`, `package-lock.json` | modify | `guacamole-common-js`, `@types/guacamole-common-js` |
| `frontend/src/lib/desktop/guacamole.ts`, `protocol.ts`, `tunnel.ts`, `session.ts`, `clipboard.ts`, `drive.ts`, `replay.ts`, `watch.ts` | new | C10 |
| `frontend/src/lib/terminal/store.ts`, `session.ts`, `policy.ts`, `lib/servers.ts`, `lib/remote-sessions.ts`, `lib/access.ts` | modify | Both kinds of tab; types; "Connect desktop" |
| `frontend/src/components/desktop/desktop-connect-dialog.tsx`, `desktop-pane.tsx`, `clipboard-box.tsx`, `drive-panel.tsx` | new | Mockup screens 3–4 |
| `frontend/src/components/servers/desktop-accounts-card.tsx`, `desktop-account-dialog.tsx` | new | Mockup screens 1–2 |
| `frontend/src/components/audit/desktop-player.tsx`, `desktop-watch-pane.tsx` | new | Mockup screens 7–8 |
| `frontend/src/components/servers/server-page.tsx`, `server-dialog.tsx`, `host-key-dialog.tsx`, `review-host-key-dialog.tsx`, `terminal/sessions-page.tsx`, `terminal/terminal-provider.tsx`, `settings/session-policy-dialog.tsx`, `settings/groups-page.tsx`, `settings/access-form.tsx`, `audit/sessions-list.tsx`, `audit/session-page.tsx`, `audit/file-actions.tsx`, `shell/app-sidebar.tsx` | modify | Mockup screens 1–8 |
| `README.md`, `docs/server-setup.md`, `AGENTS.md` | modify | Docs |

## Contracts

### C1. `app/desktop/guac.py`

```python
MAX_INSTRUCTION = 65_536          # characters of one instruction, opcode and args with their prefixes
HANDSHAKE_TIMEOUT = 10.0
MARKER = b"9.megoo-end;"           # ends a complete desktop recording dump

class GuacProtocolError(ValueError): ...   # malformed or oversize
class GuacdUnavailable(Exception): ...     # no TCP connection to guacd
class GuacdClosed(Exception): ...          # guacd closed the connection
class GuacdError(Exception):               # an "error" instruction during the handshake
    def __init__(self, message: str, status: int) -> None

@dataclass(frozen=True)
class Instruction:
    opcode: str
    args: tuple[str, ...]

def encode(opcode: str, *args: str) -> bytes
    # "<len>.<value>,…;" in UTF-8; lengths count Unicode code points, as the protocol says
class Parser:
    def __init__(self, max_length: int = MAX_INSTRUCTION) -> None
    def feed(self, data: bytes) -> list[tuple[Instruction, bytes]]
        # each complete instruction with its exact raw UTF-8 bytes; keeps a partial one (also a split multi-byte
        # character, through codecs' incremental UTF-8 decoder) for the next feed. Raises GuacProtocolError.

@dataclass(frozen=True)
class ScreenSize:
    width: int
    height: int
    dpi: int

class GuacdConnection:
    connection_id: str               # the "ready" id: "$…"
    async def read(self) -> tuple[Instruction, bytes]   # GuacdClosed at EOF
    async def write(self, raw: bytes) -> None           # GuacdClosed when the socket broke
    async def close(self) -> None                       # idempotent; sends "10.disconnect;" first when it can

async def open_connection(protocol: Literal["rdp", "vnc"], params: dict[str, str], size: ScreenSize, *,
                          host: str, port: int) -> GuacdConnection
async def join_connection(connection_id: str, size: ScreenSize, *, host: str, port: int) -> GuacdConnection
    # Handshake: select <protocol or id>; await "args" (first value VERSION_x_y_z); send size(width, height, dpi),
    # audio(), video(), image("image/png", "image/jpeg", "image/webp"); connect(<the VERSION_ value echoed>,
    # then params[name] or "" for each further name of args). join_connection passes {"read-only": "true"}.
    # Await "ready" -> connection_id. An "error" first -> GuacdError(message, int(status)). Whole handshake within
    # HANDSHAKE_TIMEOUT. OSError on connect -> GuacdUnavailable. Instructions guacd sends after "ready" stay for read().
```

guacd status codes the socket maps (confirmed in step 2): before the first frame `0x0301`/`0x0303` → `sign_in_refused`; `0x0202`/`0x0207`/`0x0208` → `unreachable`; any other → `desktop_error`. After it: `0x0209` → `session_conflict`; `0x020B`, `0x0206`, a `disconnect` instruction or EOF → `server_closed`; `0x0202`/`0x0203`/`0x0207`/`0x0208` → `connection_lost`; any other → `connection_lost`.

### C2. Desktop accounts (`app/desktop/models.py`, `crypto.py`, `accounts.py`, `schemas.py`)

```python
class DesktopAccount(Base):            # table server_desktop_accounts
    id: UUID; server_id: UUID (FK servers ON DELETE CASCADE); username: str | None; domain: str | None
    password: bytes; created_at; updated_at
    # unique index server_desktop_accounts_name_key ON (server_id, lower(coalesce(username, '')),
    #   lower(coalesce(domain, ''))); index server_desktop_accounts_server_idx (server_id)
    # checks: char_length(username) BETWEEN 1 AND 104, char_length(domain) BETWEEN 1 AND 64

MAX_ACCOUNTS = 8
def label_of(account) -> str           # "DOMAIN\\user", "user", or "VNC password" when username is None

# crypto.py — HKDF info b"megooitadmin desktop passwords"; AAD b"desktop-account:" + account_id.bytes;
# blob = 12-byte nonce + ciphertext+tag (as app/notify/crypto.py)
class PasswordUndecryptable(Exception): ...
def desktop_key() -> bytes
def seal(password: str, account_id: UUID) -> bytes
def unseal(blob: bytes, account_id: UUID) -> str

# schemas.py
Username = 1–104 chars, no control characters and no "\\"; Domain = 1–64 chars, no control characters, no "\\"
class DesktopAccountIn(BaseModel):  username: Username | None = None; domain: Domain | None = None;
                                    password: SecretStr (1–256 chars); extra="forbid"
class DesktopAccountPatch(BaseModel): the same three, optional; only model_fields_set change; password not null
class DesktopAccountOut(BaseModel): id, username, domain, label, created_at, updated_at   # never a password

# accounts.py (routes call these; each records its event with record() last)
async def list_accounts(db, server_id) -> list[DesktopAccountOut]       # by created_at
async def add_account(db, request, user, server, body) -> DesktopAccountOut
    # 409 too_many_accounts at 8; 409 account_exists (IntegrityError on the unique index via flush_refusing);
    # 422 username_required when server.os == "windows" and username is None.
    # Insert with a new id, then password = seal(body.password, id). Event server.desktop_account_added,
    # detail {"account_id", "username", "domain"}.
async def change_account(db, request, user, server, account_id, body) -> DesktopAccountOut
    # 404 not_found; 409 no_change. Event server.desktop_account_changed with change {"username"/"domain":
    # {before, after}} and, when a password was sent, {"password": {"before": "set", "after": "changed"}}.
async def remove_account(db, request, user, server, account_id) -> None     # event server.desktop_account_removed
async def account_count(db, server_ids) -> dict[UUID, int]
```

Actions go into `app/inventory/actions.py`: `SERVER_DESKTOP_ACCOUNT_ADDED = "server.desktop_account_added"`, `_CHANGED`, `_REMOVED`, `DESKTOP_ACCOUNT_ACTIONS`.

### C3. `app/desktop/params.py`

```python
DRIVE_NAME = "MegooITAdmin"
Protocol = Literal["rdp", "vnc"]
def desktop_protocol(server: Server) -> Protocol | None
    # windows -> "rdp"; linux with connection_settings["vnc_port"] -> "vnc"; else None
def desktop_port(server: Server, protocol: Protocol) -> int   # rdp: server.port; vnc: vnc_port
def cert_fingerprint_param(host_key: str) -> str
    # "x509 <b64>" -> "sha256:" + lowercase hex pairs joined by ":" (xfreerdp /cert:fingerprint form)
def connection_params(*, protocol: Protocol, server: Server, username: str | None, domain: str | None,
                      password: str, clipboard: bool, drive_path: str | None, size: ScreenSize) -> dict[str, str]
```

RDP: `hostname`, `port`, `username`, `domain` (when set), `password`, `security=nla`, `ignore-cert=false`, `cert-fingerprints=<cert_fingerprint_param(server.host_key)>`, `width`, `height`, `dpi`, `resize-method=display-update`, `disable-audio=true`, `enable-audio-input=false`, `enable-printing=false`, `enable-touch=false`. With `drive_path`: `enable-drive=true`, `drive-path`, `drive-name=MegooITAdmin`, `create-drive-path=false`, `disable-download=true`, `disable-upload=true`; without: `enable-drive=false`. VNC: `hostname`, `port`, `password`, `username` (when set). Both: `disable-copy=true` and `disable-paste=true` unless `clipboard`. No `recording-*` key, ever.

### C4. `app/desktop/filter.py`

```python
class Verdict(StrEnum): FORWARD = "forward"; DROP = "drop"; HOLD = "hold"   # HOLD: a clipboard stream's piece
CLIPBOARD_MAX = 262_144              # decoded bytes of one clipboard stream
MAX_SCREEN = 8192

class BrowserFilter:                 # what the person's browser sends
    def __init__(self, *, clipboard: bool) -> None
    def check(self, ins: Instruction) -> Verdict
    # FORWARD: mouse (3 int args), key (2 int args), size (2–3 ints, 1..MAX_SCREEN), sync (1 int), ack (3 args),
    #   nop, disconnect. HOLD (only with clipboard): clipboard <idx> text/plain opens a stream; blob/end of an
    #   open clipboard stream. DROP everything else: file, pipe, put, get, argv, audio, touch, "" (internal),
    #   any unknown opcode, bad arguments, a clipboard of another mimetype, blob/end of an unknown stream.
def recorded_from_browser(ins: Instruction) -> bool   # mouse only; key never

class GuacdFilter:                   # what guacd sends, for the person or a watcher
    def __init__(self, *, role: Literal["person", "watcher"], clipboard: bool) -> None
    def check(self, ins: Instruction) -> Verdict
    # Tracks which opcode opened each stream index (img, clipboard, file, pipe, audio, video, argv, filesystem).
    # person: DROP file, pipe, filesystem, required, argv, audio, video and blob/end of their streams; clipboard
    #   streams HOLD with clipboard, else DROP; FORWARD the rest.
    # watcher: FORWARD only drawing and flow ops (arc cfill clip close copy cstroke cursor curve dispose distort
    #   identity img lfill line lstroke move pop push rect reset set shade size start transfer transform sync nop
    #   mouse error disconnect, and blob/end of img streams); DROP the rest.
WATCHER_TO_GUACD = frozenset({"sync", "ack", "nop"})

@dataclass
class ClipboardHold:                 # one held clipboard stream
    stream: str; mimetype: str; raw: bytearray; size: int   # size = decoded bytes of its blobs
    def add(self, ins: Instruction, raw: bytes) -> bool      # False once size passes CLIPBOARD_MAX
```

### C5. `app/desktop/certs.py`

```python
class CertificateUnavailable(Exception):
    def __init__(self, reason: Literal["unreachable", "rdp_error"]) -> None
async def fetch_certificate(address: str, port: int, *, timeout: float = 10.0) -> str   # "x509 <base64 DER>"
    # TCP connect; send TPKT+X.224 Connection Request with RDP_NEG_REQ, requestedProtocols = 0x3 (TLS | CredSSP):
    #   03 00 00 13 0e e0 00 00 00 00 00 01 00 08 00 03 00 00 00
    # read the Connection Confirm (TPKT length); RDP_NEG_RSP (type 0x02) with selectedProtocol 1 or 2 -> TLS through
    # loop.start_tls with an SSLContext of CERT_NONE and no host name check; ssl_object.getpeercert(binary_form=True).
    # OSError/timeout -> "unreachable"; a NEG_FAILURE, no NEG_RSP, protocol 0, or a TLS failure -> "rdp_error".
def certificate_info(line: str) -> tuple[str, datetime]   # (subject.rfc4514_string(), not_valid_after_utc)
```

`app/ssh/hostkeys.py`: `fingerprint(line)` and `key_type(line)` accept `x509 <b64>`: fingerprint `"SHA256:" + ":".join(uppercase hex pairs)` of the DER, type `"x509"`. `is_certificate(line) -> bool`.

### C6. Access

`app/desktop/access.py`:

```python
def first_desktop_refusal(*, server: Server, protocol: Protocol | None, account_count: int, account: DesktopAccount | None,
                          open_count: int, max_open: int, policy: SessionPolicy, reason: str | None, fresh: bool,
                          now: datetime) -> str | None
# order: desktop_off (protocol None or account_count == 0); for rdp host_key_not_pinned (host_key None or not
# x509), host_key_changed; account_not_allowed (account None or account.server_id != server.id);
# too_many_sessions; outside_allowed_hours; reason_required; second_factor_required.
```

`GET /api/servers/{id}/desktop-access` (guard `require_grant(Permission.CONNECT_RDP, group=group_of_server)`) → `DesktopAccessOut{protocol: "rdp"|"vnc", accounts: [{id, label}], require_reason, require_second_factor, second_factor_fresh_until, hours, hours_allow_now, local_time, idle_minutes, clipboard, drive}`; 409 `desktop_off` when `desktop_protocol` is None. `drive` is `policy.desktop_drive and protocol == "rdp"`.

`SessionPolicy` gains `desktop_clipboard: bool = False`, `desktop_drive: bool = False` (`server_groups.session_desktop_clipboard`, `session_desktop_drive`).

### C7. `WS /api/ws/desktop` (`app/desktop/socket.py`)

```python
ROUTE = "WS /api/ws/desktop"; OPEN_TIMEOUT = 10.0; FIRST_FRAME_TIMEOUT = 30.0; FIRST_FRAME_HOLD = 4_194_304
RECHECK_EVERY = 30.0; WATCH_EVERY = 1.0; ACTIVE_EVERY = 10.0; MAX_FRAME = 65_536; MAX_TEXT = 4096
DESKTOP_FLUSH_BYTES = 1_048_576
class OpenIn(BaseModel): type: Literal["open"]; server_id: UUID; account_id: UUID; reason (as terminal);
                         width: 64..MAX_SCREEN; height: 64..MAX_SCREEN; dpi: 48..384; extra="forbid"
```

Messages, refusals, failures and end reasons are the design's ("Socket messages"). The `opened` message is `{"type":"opened","session_id","protocol","idle_seconds","clipboard","drive"}`. Shared helpers come from `app.remote.terminal` as `remote/watch.py` imports them (`_Ended`, `_Refused`, `_AuditFailed`, `_close`, `_finish`, `_receive`, `_record`, `idle_seconds`, close codes). Binary frames each hold one or more whole instructions; text frames after `open` are ignored.

Recording: `Recorder(opened.id, opened.key, max_bytes=settings.desktop_recording_max_bytes(), cols=width, rows=height, flush_bytes=DESKTOP_FLUSH_BYTES)`; guacd instructions the person receives (not clipboard streams) go through `recorder.output(raw)` before the send; the person's `mouse` instructions through `recorder.input(raw)`.

### C8. Drive (`app/desktop/drive.py`, `drive_router.py`)

```python
MAX_TRANSFERS = 3
class SessionDrive:
    root: Path; running: int; closed: bool
    @classmethod
    def create(cls, base: Path) -> "SessionDrive"   # base / secrets.token_hex(16), mkdir(mode=0o770)
    def resolve(self, raw: str) -> Path
        # files.clean_path(raw) (BadPath), then root joined with it; every component from root on is lstat'ed:
        # a link -> BadPath; the result must stay under root
    @asynccontextmanager
    async def transfer(self) -> AsyncIterator[None]   # files.TooManyTransfers at MAX_TRANSFERS
    def remove(self) -> None                         # closed = True; shutil.rmtree(root, ignore_errors) + log
def sweep_leftovers(base: Path) -> int              # removes every entry under base; at start-up
```

Routes under `/api/remote-sessions/{session_id}`: `GET /drive?path=` → `DriveFolderOut{path, parent, entries: [{name, kind: "file"|"folder"|"link"|"other", size, modified}], max_bytes}` (not audited); `PUT /drive/content?path=&replace=false` raw body → `DriveUploadOut{path, size, sha256}` (`audited(DRIVE_UPLOADED)`); `GET /drive/content?path=` streaming download, its event recorded at the end of the stream as MITA-34's C7 (the same `Sec-Fetch-Site` rule, headers and cancel handling). Guard `require_own_live_desktop` (`access_requirement = "connect_rdp"`): live, `protocol == "rdp"`, the caller's own and from the same sign-in, `CONNECT_RDP` held now, `policy.desktop_drive` now (403 `drive_off`), `live.drive` open (409 `not_live`); then `live.touch()`. Upload writes `.<name>.<token>.megoo-part` with `O_CREAT|O_EXCL`, hashes while streaming, renames into place (`replace` uses `os.replace`, otherwise `os.link`+unlink to refuse an existing name with 409 `exists`). Events: `drive.uploaded`, `drive.downloaded`, detail `{"account", "path", "size", "sha256"}`, plus `reason` on a failure (`bad_path`, `exists`, `too_large`, `too_many_transfers`, `cancelled`, `no_such_file`, `not_a_file`, `session_ended`, `cross_site`).

### C9. `WS /api/ws/desktop/watch` (`app/desktop/watch.py`)

Browser sends `{"type":"watch","session_id"}`; backend sends `refused` (`forbidden`, `not_found`, `not_live`, `not_a_desktop`, `too_many_watchers`, `invalid_message`), `{"type":"watching","protocol"}`, binary frames (filtered by `GuacdFilter(role="watcher")`), `{"type":"ended","reason"}` (the session's end reason, `too_slow`, `signed_out`, `forbidden`). The watcher is a `live.Watcher` in `live_session.watchers` (count, MAX_WATCHERS, the `("ended", reason)` item); its frames come from `join_connection(live_session.guac_id, …)`, through a queue capped at `live.WATCHER_QUEUE_BYTES` (over → `too_slow`). What the watcher sends: only `WATCHER_TO_GUACD` opcodes reach guacd.

### C10. Frontend (`src/lib/desktop/`)

```ts
// guacamole.ts
export type GuacamoleModule = typeof import("guacamole-common-js").default;
export function loadGuacamole(): Promise<GuacamoleModule>;           // dynamic import, cached
// protocol.ts
export const DESKTOP_PATH = "/api/ws/desktop"; export const DESKTOP_WATCH_PATH = "/api/ws/desktop/watch";
export type DesktopProtocol = "rdp" | "vnc";
export type DesktopOpenMessage = { type: "open"; server_id: string; account_id: string; reason: string | null;
  width: number; height: number; dpi: number };
export type DesktopServerMessage = {type:"refused";detail:string} | {type:"accepted"} | {type:"failed";detail:string}
  | {type:"opened";session_id:string;protocol:DesktopProtocol;idle_seconds:number;clipboard:boolean;drive:boolean}
  | {type:"watchers";count:number} | {type:"active"}
  | {type:"ended";reason:string;duration_seconds:number;note:string|null} | {type:"instructions";bytes:Uint8Array};
export function desktopSocketUrl(location, path?): string; export function parseDesktopMessage(data: unknown);
export function desktopRefusedText(d), desktopFailedText(d), desktopEndedText(r): string;
export const RECORDING_MARKER = "9.megoo-end;";
// tunnel.ts — a Guacamole.Tunnel over the session's socket: sendMessage(...elements) encodes one instruction and
// sends it as a binary frame; receive(bytes) parses whole instructions and calls oninstruction(opcode, args).
export class DesktopTunnel { constructor(send: (bytes: Uint8Array) => void); receive(bytes: Uint8Array): void; … }
// session.ts
export type DesktopInfo = { serverId: string; serverName: string; protocol: DesktopProtocol; accountId: string;
  accountLabel: string; reason: string | null };
export type DesktopSnapshot = { kind: "desktop"; id: string; info: DesktopInfo; state: TerminalState;
  detail: string | null; sessionId: string | null; idleSeconds: number | null; lastInputAt: number | null;
  openedAt: number | null; durationSeconds: number | null; watchers: number; endNote: string | null;
  clipboard: boolean; drive: boolean; remoteClipboard: string | null };
export type GuacClientFactory = (tunnel: DesktopTunnel) => Promise<GuacClientLike>;   // stubbed in tests
export class DesktopSession { id; info; start(size: {width; height; dpi}): Promise<StartResult>; attach(el); detach();
  fit(width: number, height: number): void; focus(); sendCtrlAltDel(); sendClipboard(text: string): void;
  disconnect(); dispose(); touch(); snapshot(): DesktopSnapshot }
```

`SessionSnapshot` (terminal) gains `kind: "terminal"`; the store holds `TerminalSession | DesktopSession`, `TabSnapshot = SessionSnapshot | DesktopSnapshot`, `openDesktop(info, size)`, `MAX_TERMINALS` counts both.

## Steps

Steps 1–3 prove the risky pieces first (design "The plan proves these first"). Steps 4–24 are the backend, 25–33 the frontend, 34 the docs and the full check. The full instruction of each step is its `detail` in the steps list; the list below names each step's files and commit.

1. **Guacamole protocol codec** — `backend/app/desktop/__init__.py`, `guac.py` (codec and Parser only), `backend/tests/desktop/test_guac_codec.py`. Commit `feat(desktop): encode and parse Guacamole instructions`.
2. **Fake desktop and guacd in the test set; the guacd handshake; proofs 1, 2 and 4** — `tools/fake-desktop/*`, `megoocolab.toml`, `backend/tests/fake_desktop.py`, `conftest.py`, `guac.py` (connections), `tests/desktop/test_guacd.py`, `AGENTS.md`. Commit `test(desktop): a fake desktop with NLA and VNC, and guacd's handshake`.
3. **guacamole-common-js and proof 3** — `frontend/package.json`, `package-lock.json`, `src/lib/desktop/guacamole.ts`, `__tests__/guacamole.test.ts`. Commit `feat(frontend): load guacamole-common-js on demand`.
4. **Settings, the guacd service, network and drive volume** — `config.py`, `docker-compose.yml`, `.env.example`, `backend/Dockerfile`, `tools/fake-desktop/docker-compose.stack.yml`, `Makefile`, `megoocolab.toml`, `tests/test_settings.py`. Commit `feat(desktop): the guacd service and the desktop settings`.
5. **Migration 0017 and the models** — `0017_desktops.py`, `desktop/models.py`, `inventory/models.py`, `remote/models.py`, `remote/policy.py`, `app/models.py`, `tests/test_migrations.py`, `tests/security/test_db_privileges.py`, `tests/remote/test_remote_policy*.py`. Commit `feat(desktop): desktop accounts table and the group's desktop switches`.
6. **Sealed desktop passwords** — `desktop/crypto.py`, `tests/desktop/test_desktop_crypto.py`. Commit `feat(desktop): seal desktop passwords under their own key`.
7. **Desktop accounts service and routes** — `desktop/schemas.py`, `accounts.py`, `router.py`, `inventory/actions.py`, `main.py`, `tests/desktop/test_desktop_accounts_api.py`, security pins. Commit `feat(desktop): an Admin keeps a server's desktop accounts`.
8. **Certificates: the reader and x509 lines** — `ssh/hostkeys.py`, `desktop/certs.py`, `tests/desktop/test_certs.py`, `tests/ssh/test_host_keys.py`. Commit `feat(desktop): read an RDP server's certificate`.
9. **Inventory: certificate pinning, VNC port, desktop fields** — `inventory/connection.py`, `connection_schemas.py`, `servers.py`, `server_schemas.py`, `desktop/params.py` (`desktop_protocol`, `desktop_port`), tests in `tests/inventory/`. Commit `feat(inventory): pin a Windows server's certificate and offer desktops`.
10. **guacd parameters** — `desktop/params.py`, `tests/desktop/test_params.py`. Commit `feat(desktop): build guacd's parameters server-side`.
11. **The instruction filter** — `desktop/filter.py`, `tests/desktop/test_filter.py`. Commit `feat(desktop): allow-list instructions in each direction`.
12. **Sessions and live sessions know their protocol** — `remote/sessions.py`, `live.py`, `history.py`, `remote/watch.py`, `files_router.py`, tests. Commit `refactor(remote): sessions carry their protocol`.
13. **Recorder flush size and the Guacamole dump reader** — `remote/recording.py`, `tests/remote/test_recorder.py`, `tests/desktop/test_guac_dump.py`. Commit `feat(remote): record desktops and read them back as a Guacamole dump`.
14. **First refusal and desktop-access** — `desktop/access.py`, `schemas.py`, `router.py`, `tests/desktop/test_desktop_access.py`. Commit `feat(desktop): who may open a desktop, and what the dialog needs`.
15. **The desktop socket: admit, open, bridge, record** — `desktop/socket.py`, `main.py`, `tests/desktop/desktop_helpers.py`, `tests/desktop/test_desktop_socket.py`, socket pins. Commit `feat(desktop): open an RDP or VNC desktop over a WebSocket`.
16. **The desktop socket: refusals and failures** — `socket.py`, `tests/desktop/test_desktop_refusals.py`. Commit `test(desktop): every refusal and failure is recorded without a row`.
17. **The desktop socket: ends** — `socket.py`, `tests/desktop/test_desktop_ends.py`. Commit `feat(desktop): idle, recheck, caps and an Owner end a desktop`.
18. **Clipboard** — `socket.py`, `remote/actions.py`, `tests/desktop/test_desktop_clipboard.py`. Commit `feat(desktop): the group's clipboard switch, each use an event`.
19. **Drive folders** — `desktop/drive.py`, `socket.py`, `live.py`, `main.py`, `tests/desktop/test_drive.py`. Commit `feat(desktop): a shared drive folder per session`.
20. **Drive routes** — `desktop/drive_router.py`, `drive_schemas.py`, `remote/actions.py`, `main.py`, `tests/desktop/test_drive_api.py`. Commit `feat(desktop): upload and download through the Shared drive panel`.
21. **Watching a desktop** — `desktop/watch.py`, `main.py`, `tests/desktop/test_desktop_watch.py`. Commit `feat(desktop): an Owner watches a live desktop`.
22. **Remote routes: replay by protocol, type filter, second factor, action list** — `remote/router.py`, `history.py`, `schemas.py`, `file_events.py`, `access/deps.py`, tests. Commit `feat(remote): list, replay and audit desktops beside terminals`.
23. **Security suites** — `tests/security/test_remote_access.py`, `test_host_key_pinning.py`, `test_permission_coverage.py`, `test_audit_coverage.py`, `test_socket_coverage.py`. Commit `test(security): desktops in the remote-access and pinning suites`.
24. **Stack test** — `tests/test_stack.py`. Commit `test(stack): a desktop is opened, recorded, replayed and ended through Caddy`.
25. **Frontend types and APIs** — `lib/servers.ts`, `lib/access.ts`, `lib/terminal/policy.ts`, `lib/remote-sessions.ts`, `lib/desktop/accounts.ts`, tests. Commit `feat(frontend): desktop types, accounts API and "Connect desktop"`.
26. **Desktop protocol and tunnel** — `lib/desktop/protocol.ts`, `tunnel.ts`, tests. Commit `feat(frontend): the desktop socket's messages and a Guacamole tunnel over it`.
27. **Desktop session and the store** — `lib/desktop/session.ts`, `lib/terminal/session.ts`, `store.ts`, `terminal-provider.tsx`, tests. Commit `feat(frontend): one store for terminals and desktops`.
28. **Connect dialog, desktop pane, Sessions page** — `components/desktop/desktop-connect-dialog.tsx`, `desktop-pane.tsx`, `terminal/sessions-page.tsx`, `shell/app-sidebar.tsx`, tests. Commit `feat(frontend): work a desktop in a Sessions tab`.
29. **Clipboard box and Shared drive panel** — `lib/desktop/clipboard.ts`, `drive.ts`, `components/desktop/clipboard-box.tsx`, `drive-panel.tsx`, `desktop-pane.tsx`, tests. Commit `feat(frontend): the clipboard box and the Shared drive panel`.
30. **Server page: certificate, accounts card, VNC port** — `server-page.tsx`, `server-dialog.tsx`, `host-key-dialog.tsx`, `review-host-key-dialog.tsx`, `desktop-accounts-card.tsx`, `desktop-account-dialog.tsx`, tests. Commit `feat(frontend): a server's certificate, desktop accounts and VNC port`.
31. **Policy switches and the access form** — `session-policy-dialog.tsx`, `groups-page.tsx`, `access-form.tsx`, tests. Commit `feat(frontend): the group's clipboard and shared drive switches`.
32. **Audit: Type column, action rows, desktop replay** — `sessions-list.tsx`, `file-actions.tsx`, `lib/desktop/replay.ts`, `audit/desktop-player.tsx`, `session-page.tsx`, tests. Commit `feat(frontend): list and replay desktops in Audit`.
33. **Audit: watch a live desktop** — `lib/desktop/watch.ts`, `audit/desktop-watch-pane.tsx`, `session-page.tsx`, tests. Commit `feat(frontend): an Owner watches a live desktop`.
34. **Docs and the full check** — `README.md`, `docs/server-setup.md`, `AGENTS.md`. Commit `docs: desktops, guacd, recordings and Windows servers`.

## Final verification

- `make test` (backend pytest with the fake desktop and guacd, frontend tsc and vitest, image checks, stack tests) and `make test-security` pass; `cd frontend && npm run lint && npm run build` pass.
- Migration: `cd backend && megoocolab-runner services run migrate -- sh -c 'uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head'`.
- By hand on `make up STACK=dev`: register the fake desktop (Windows, address `fake-desktop`, port 3389), fetch and pin its certificate, add the account `desk`, open Connect desktop, work in it, use the clipboard box, watch it and end it as the Owner from Audit → Sessions, then replay it at `/audit/sessions/{id}`. Repeat over VNC with a Linux server at `fake-desktop`, VNC port 5900.
- Known gap (design): NLA against real Windows, the drive inside Windows and the clipboard over RDP are proven only on the fake desktop; check them on a real Windows server before relying on them.
