# MegooITAdmin

## Run it

You need Docker with Compose v2 and GNU Make. On Windows, run `make` from Git Bash. Sandboxes for ACP agents need
Docker Engine 28 or newer.

    make up

This creates `.env`, pulls the images of the latest release (`ghcr.io/mmhy2003/megooitadmin-backend` and
`-frontend`, for amd64 and arm64) and starts Caddy, the frontend, the backend, the collector, the database and
Valkey, the logs worker, the executor, the gateway, the agent worker, Meilisearch, the indexer and `guacd`, and
returns once the app answers. It pulls only images that are missing. The app is then at `http://<this host>/`, and
`curl http://localhost/api/health` gives `{"status":"ok"}`.
`make down` stops it and keeps the data; `make` lists every target.

### First start

- After the first `make up` nobody can use the app yet. Run `make setup-code`, or look in `make logs` for
  `Setup code:`, then open the app: it shows the setup page.
- Enter the code, the Owner's name, email and a password of 12 to 128 characters. Then scan the QR code with an
  authenticator app and enter its code.
- Save the ten recovery codes: each signs in once if the phone is lost.
- Every sign-in then asks for the password and a code. A session ends after 1 hour without use and 12 hours after
  sign-in (`SESSION_IDLE_MINUTES`, `SESSION_ABSOLUTE_MINUTES`).

- **`.env`.** The first `make up` creates `.env` with eight random database passwords. `POSTGRES_PASSWORD` is the
  owner's, used only at start-up to migrate. `POSTGRES_API_PASSWORD` belongs to `megooitadmin_api`, the
  restricted role the backend serves as, `POSTGRES_COLLECTOR_PASSWORD` to `megooitadmin_collector`, the
  restricted role the collector writes samples as, `POSTGRES_LOGS_PASSWORD` to `megooitadmin_logs`, the logs
  worker's role, `POSTGRES_EXECUTOR_PASSWORD` to `megooitadmin_executor`, the role the executor opens secrets
  as, `POSTGRES_GATEWAY_PASSWORD` to `megooitadmin_gateway`, the gateway's role, `POSTGRES_AGENT_PASSWORD` to
  `megooitadmin_agent`, the agent worker's role, and `POSTGRES_INDEXER_PASSWORD` to `megooitadmin_indexer`, the
  indexer's role. Keep this file: the database keeps the owner's password it was first started with, so a new one
  would lock the backend out. `make up` and `make upgrade` add the seven role passwords to an older `.env` when they
  are missing and change nothing else.
  `.env.example` explains every variable.
  `make up` also writes the six vault door tokens, `VAULT_TOKEN_BACKEND`, `VAULT_TOKEN_COLLECTOR`, `VAULT_TOKEN_LOGS`,
  `VAULT_TOKEN_GATEWAY`, `VAULT_TOKEN_AGENT` and `VAULT_TOKEN_INDEXER`: the backend, the collector, the logs worker,
  the gateway, the agent worker and the indexer each ask the executor's vault door with their own one. `make up` and
  `make upgrade` add a missing one to an older `.env`.
  `make up` also writes `MEILI_MASTER_KEY`, Meilisearch's master key. The backend and the indexer each work their own
  key out of it at their start, then drop it. After you change it, `meilisearch`, `backend` and `indexer` must all
  restart: `make up` does that. `make up` and `make upgrade` add it to an older `.env` when it is missing.
  `make up` also writes `GATEWAY_SESSION_KEY`, which only the gateway and the agent worker hold: the worker signs
  agent sessions' tokens with it and the gateway checks them. A new key ends every agent session's token when they
  restart. `make upgrade` adds it when missing.
  `make up` also writes `EXECUTOR_TOKEN`, which only the executor and the gateway hold: the gateway asks the
  executor's door to run approved commands with it. Compose starts nothing without it. `make up` and `make upgrade`
  add it to an older `.env` when it is missing.
  `make up` also writes the four values the sandboxes use: `POSTGRES_RELAY_PASSWORD` (the model relay's role
  `megooitadmin_relay`), `VAULT_TOKEN_RELAY` (the relay's vault door token), `RELAY_SESSION_KEY` (the agent worker
  signs relay tokens with it and the relay checks them) and `LAUNCHER_TOKEN` (the worker opens sandboxes at the
  launcher's door with it). `make up` and `make upgrade` add a missing one to an older `.env`.
- **Sandboxes (off by default).** Each ACP agent runs in a throwaway container, a sandbox.
  - `SANDBOXES=on` in `.env`, then `make up`, adds `docker-compose.sandboxes.yml`: the launcher and the model relay.
  - The launcher alone holds the Docker socket. It starts only images on its list, on the `sandbox` network, with no
    mount, no key and an empty `/workspace`, and removes the sandbox when its session ends.
  - The model relay carries a sandbox's model requests to its session's profile's provider, with the real key. A
    sandbox holds only a relay token, never a provider key.
  - A sandbox reaches only the gateway and the relay: no server, no executor, no database, no Meilisearch, no
    internet and no service of the Docker host.
  - `DOCKER_SOCKET` in `.env` sets the socket's path when it is not `/var/run/docker.sock` (rootless Docker, for
    example).
  - Turning sandboxes on restarts the gateway once. Turning them off, then `make up`, removes the two services.
  - An Engine older than 28 fails to create the `sandbox` network. The launcher refuses to start while the network
    has an address on the Docker host (a network made before the switch): run `make down`, then `make up`.
  - The launcher's list holds the four ACP agents, each in its own image at a pinned version (see
    [Agents and approvals](#agents-and-approvals)). With `SANDBOXES=on`, `make up` pulls the four agent images when
    they are missing (about 3 GB, Hermes about 1.2 GB of it), and `make upgrade` pulls their newest. They run in no
    service, only as sandboxes. Without `SANDBOXES=on` neither pulls them.
- **The gateway.** The `gateway` service is the one service agents call. It answers MCP on `POST /mcp`, port 8200,
  on its addresses on the internal `core` and `sandbox` networks only, publishes no port and never listens on
  `exec`, `vault` or `model_egress`. Without `GATEWAY_SESSION_KEY`, or with one shorter than 32 characters, only the
  gateway fails to start. On `vault` it asks the vault door for the decision model's and the embedding model's keys,
  and to redact the text of a knowledge base entry an agent writes: the door gives it nothing else. `model_egress` is
  its way out, which only the agent worker joins too: there it reaches both models.
  `docker compose exec gateway python -m app.gateway.decision_check` asks the model once from the gateway and prints
  the answer, or why the model was silent.
- **The agent worker.** The `agent` service (`python -m app.agents.worker`, the backend's image, role
  `megooitadmin_agent`) answers agent sessions: it takes each owed turn from Valkey, or finds it with a scan, asks the
  agent profile's model on `model_egress` and calls the gateway's tools at `GATEWAY_URL` (`http://gateway-core:8200`)
  on `core`. On `vault` it asks the vault door for the profile's provider key, the only thing the door gives it. It
  publishes no port, mounts no volume and never holds `EXECUTOR_TOKEN`. Without `GATEWAY_SESSION_KEY`, or with one
  shorter than 32 characters, only the worker and the gateway fail to start. Optional settings: `AGENT_MAX_TURNS`
  (turns it runs at once, 8), `AGENT_MODEL_TIMEOUT_SECONDS` (one model call, 120), `AGENT_SESSION_IDLE_HOURS` (a
  session with no new row ends, 24) and `AGENT_HEARTBEAT_FILE` (its healthcheck's file). The backend gives the
  worker's role its password from `DATABASE_AGENT_URL` at start-up, then unsets it.
- **The search index.** Search gets its own copy of the servers and their groups, the knowledge base, the sessions,
  the approvals, the secrets' names, the people and the last 90 days of the audit log. `GET /api/search` answers
  each person with what they may open, and the search box comes later.
  - The `meilisearch` service holds the copy in the `meili_data` volume. It sits on the internal `core` network only
    and publishes no port. The backend's key may only search.
  - The `indexer` service (`python -m app.indexer.start`, the backend's image, role `megooitadmin_indexer`) copies
    each change from PostgreSQL within seconds. Every text goes through the vault door first, which replaces known
    secrets, and secret-like text is masked. It publishes no port and mounts no volume. Run one `indexer` service.
  - The app works while either of them is down. The changes wait in the database and are indexed afterwards. While
    the executor is down, new and changed texts wait too.
  - The indexer fills an empty index at its start, and checks the counts every night at 03:00 UTC. `make reindex`
    rebuilds every index by hand: it builds new ones beside the live ones and swaps them in, so search keeps working.
    It shows its progress, exits with an error when the rebuild fails, and takes `STACK=` for the copies.
  - Searches are not stored, and the logs of the backend and Caddy show `[hidden]` in place of the search text. A
    proxy in front of Caddy may log full addresses, the search text included, so turn that off there.
- **The vault's master key.** The executor makes the vault's master key at its first start and keeps it in the
  `vault_key` Docker volume, which only the executor mounts. Every credential the platform keeps is sealed to it:
  the stored secrets, the platform's SSH key, the desktop passwords, the notification secrets, the recordings' keys
  and the authenticator secrets. Only the executor opens them. Losing the volume loses all of them: see
  [Backup](#backup).
- **The port.** Caddy is the only service with a published port, 80 by default. Set `MEGOOITADMIN_HTTP_PORT` in
  `.env` to use another one, or an address and port such as `127.0.0.1:8080` (for example when port 80 is taken
  or Docker is rootless).
- **TLS.** Caddy serves plain HTTP. Put a TLS proxy in front of it on a private address: Caddy trusts the
  `X-Forwarded-*` headers only from private addresses.
- **WebSockets.** A proxy in front of Caddy must pass the `Host` header unchanged and allow WebSocket upgrades on
  `/api/ws/`. The backend refuses a socket whose `Origin` names another host.
- **A second copy.** `make up STACK=dev` starts the project `megooitadmin-dev` on `127.0.0.1:8080`, beside the
  real one, with throwaway values. It builds the images from this checkout (`docker-compose.build.yml`) under the
  local names `megooitadmin-backend:dev` and `megooitadmin-frontend:dev`. Pass the same `STACK=dev` to `down`,
  `logs`, `migrate` and `shell-backend`. `make upgrade` refuses a `STACK=`: run `make up STACK=dev` again instead.
- **API docs.** `/api/docs` is served only with `API_DOCS=true` in `.env`, and the dev stack sets it.

### Upgrade

    git pull
    make upgrade

- Run `git pull` first, so the Compose file and the images belong to the same release.
- `make upgrade` pulls every image of the stack, Caddy and the database included, and restarts what changed.
  It always starts a new Caddy container last, so Caddy reads the `caddy/Caddyfile` of the release. Open pages lose
  their connection for a moment.
  It also pulls the Valkey image and creates its `valkey_data` volume the first time, and starts the collector,
  so nobody has to act.
- It also adds `POSTGRES_LOGS_PASSWORD` to `.env` when it is missing and starts the `logs` service, so nobody has
  to act. Run one `logs` service.
- It also adds `POSTGRES_EXECUTOR_PASSWORD` to `.env` when it is missing and starts the `executor` service.
- It also adds `EXECUTOR_TOKEN` to `.env` when it is missing: the gateway calls the executor's door with it to run
  approved commands. Compose starts nothing without it.
- It also adds `POSTGRES_GATEWAY_PASSWORD` and `GATEWAY_SESSION_KEY` to `.env` when they are missing and starts
  the `gateway` service, so nobody has to act.
- It also adds `VAULT_TOKEN_GATEWAY` to `.env` when it is missing: the gateway asks the executor's vault door with
  it, for the decision model's and the embedding model's keys and for redactions. Without it the executor does not
  start.
- It also adds `POSTGRES_AGENT_PASSWORD` and `VAULT_TOKEN_AGENT` to `.env` when they are missing and starts the
  `agent` service, so nobody has to act. Without them Compose starts nothing.
- It also adds `POSTGRES_RELAY_PASSWORD`, `VAULT_TOKEN_RELAY`, `RELAY_SESSION_KEY` and `LAUNCHER_TOKEN` to `.env`
  when they are missing. Only the sandboxes use them, and they stay off until `.env` has `SANDBOXES=on`.
- It also adds `POSTGRES_INDEXER_PASSWORD`, `VAULT_TOKEN_INDEXER` and `MEILI_MASTER_KEY` to `.env` when they are
  missing and starts the `meilisearch` and `indexer` services. Without them Compose starts nothing. The indexer fills
  the search index by itself, so nobody has to act.
- A release with a newer Meilisearch starts it in a new, empty folder of `meili_data`, named after the version, and
  the indexer fills it by itself. The old version's folder stays in the volume, and nothing removes it.
- After the upgrade that brings `GET /api/search`, the indexer rebuilds two indexes by itself, the servers and the
  knowledge base. Until then only a search with a tag answers that search is unavailable.
- It also adds the three older `VAULT_TOKEN_*` lines to `.env` when they are missing. At the first start after the
  upgrade the executor takes over the platform's SSH key: it seals the key file in the `ssh_key` volume to the
  vault, opens the sealed copy again to prove it, then deletes the file. The backend then re-seals, once, every
  desktop password, notification secret, recording key and authenticator secret that `AUTH_SECRET_KEY` still
  encrypts. Nobody has to act, and the servers keep the same key.
- The re-seal reads `AUTH_SECRET_KEY` from `.env`, so keep the line until the audit log holds `vault.resealed`,
  which counts what was re-sealed and what could not be read, per kind. Then delete the line: nothing reads it any
  more, and a new `.env` never gets one. (With nothing to re-seal the event is not written, and the line can go at
  once.) A value that the key in `.env` cannot open is left as it is: put the right key back and restart the
  backend to re-seal it.
- Agent sessions that ended before the upgrade that brings interaction summaries get no summary and no write-up.
- To stay on a release, set `MEGOOITADMIN_VERSION=0.1.0` in `.env`. `make upgrade` then pulls that version until
  the line changes.
- Each release note's "Upgrading" says what else the release needs.

### Backup

- Back up the database and the `vault_key` Docker volume, together. The database holds every credential, sealed;
  the volume holds the master key that opens them. One without the other opens nothing, and a database restored
  from before the takeover holds no SSH key, so the executor makes a new one that every server then needs.
- The `meili_data` volume needs no backup. Meilisearch holds only a copy of what the database holds, and the indexer
  fills an empty one by itself. After you restore a database, run `make reindex`.
- The `ssh_key` volume is empty after the takeover. It needs no backup any more.
- After the upgrade, destroy the older backups of the `ssh_key` volume, which hold the platform's private key in
  clear, and of the database from before the upgrade, whose values the old `AUTH_SECRET_KEY` opens.

### When the executor is down

- Only the executor opens what the vault holds, so while it is down:
  - signing in with an authenticator code, and the code that Remote access asks for, fail with "Your code cannot
    be checked right now: the vault is not answering." Such a try is not counted as a failed attempt, and a
    recovery code still signs in;
  - desktops do not open and recordings do not replay. A notification is tried again on its schedule;
  - a collector, a logs worker or a backend that restarts makes no new SSH connection until the executor answers.
- What keeps working: open terminals, desktops, metric streams and live logs; recovery codes; saving a desktop
  account or a channel; everything that needs no credential.
- `make logs` shows why the executor stopped. Until it is back, people sign in with recovery codes, and
  `make reset-mfa email=<email>` clears a lost authenticator; setting up the new one needs the executor again.

### Lost access

- `make reset-mfa email=<email>` makes that account set up a new authenticator at the next sign-in.
- `make reset-password email=<email>` asks twice for a new password, sets it and unlocks the account.
- Both end the account's sessions and are recorded in the audit log, and both take `STACK=` for the copies.
- After five failed attempts an account is locked for 15 minutes.

### People and access

- The Owner invites a person on Settings → Users and gets a one-time link. The app emails only alerts (see
  [Alerts](#alerts)), not invitations: pass the link on by hand. It is valid 7 days. The person opens it, chooses a password and sets up an authenticator.
- Roles are given per server group (Settings → Server groups). A person is Admin or Operator on each group, or
  has no access to it, and each group's role carries eight switches. Connect SSH, Connect desktop, View processes,
  View logs, Manage processes and Manage services and containers are checked so far; the other two are kept for the
  features that use them.
- Manage services and containers lets a person start, stop or restart a unit or a container, and reload, enable or
  disable a unit. Admin has it ticked, Operator does not. The upgrade gives it to every role that holds Manage
  processes.
- Auditor and Owner are platform-wide and cover every group. Everyone sees their own access on Profile and
  security.
- An account is disabled, never deleted: its sessions end and it can be enabled again. Every change to a person,
  a role or a switch is recorded in the audit log with before and after.
- `make reset-password` and `make reset-mfa` still work for every account.

### Servers

- The Owner, and an Admin in their own groups, register, edit, move and remove servers on the Servers page.
  Moving a server to another group needs Admin on both groups.
- A server lives in exactly one server group, and the group decides who sees it: everyone with a role in the
  group sees it, and so do the Owner and Auditors. Nobody else does.
- Tags are free labels typed on the server. They filter the list and never decide access.
- A group that still holds servers cannot be deleted: move or remove its servers first.
- Prepare each Linux server with the setup script (Platform access card → Download, or
  `backend/app/ssh/megoo-setup.sh`): it creates `megoo` in `systemd-journal` and `adm`, never in `docker`, allows
  it only `megoo-ctl` with sudo, and accepts the platform's key only from the platform's address. See
  [docs/server-setup.md](docs/server-setup.md). MegooITAdmin never signs in as root, and refuses root as the login
  account.
- The platform's public key is on each server's Platform access card, in the command to run, and
  `make ssh-public-key` prints it.
- The Owner, or an Admin of the server's group, pins the server's host key after comparing its fingerprint with
  the one on the server: `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`.
- People with Connect SSH in the group test the connection from the server page. The test checks seven things:
  the host key, the platform's key, not root, not in `docker`, the log groups, `megoo-ctl` through sudo, and that
  sudo allows nothing else. An eighth check, Command account, signs in to the server's command account with the
  commands key and runs `sudo -n true`; it is not run while commands run as the login account.
- Approved commands run as the login account, which may run only `megoo-ctl` with sudo, unless the server has a
  command account (Edit → Commands run as): a second account, `megoo-run` by default, with full sudo, that accepts
  only the commands key. The commands key is a second SSH key that only the executor holds; it is on the Platform
  access card, and `make ssh-commands-key` prints it. A command account is root on its server: see
  [A command account](docs/server-setup.md#a-command-account).
- A changed host key blocks the server until an Admin accepts the new key, with a reason, or keeps the pinned one.
  Every step is in the audit log.
- Once a Linux server's host key is pinned, the collector signs in as its login account from the platform's
  address and keeps one channel open, sampling every 5 seconds by default (1 to 10, `metrics_interval_seconds` in
  the API). A server without a sample for 30 seconds is unreachable. Run one collector: a second one would publish
  every sample twice. See [What the collector runs](docs/server-setup.md#what-the-collector-runs).
- The Servers list (Status column) and each server's page (a badge beside the name and the Monitoring card) show
  whether the collector reaches the server: Reachable, Unreachable with the reason and what to do, Not monitored
  (Windows, or a host key not pinned or changed) or Not checked yet. The Owner and Admins of the group set a Linux
  server's sample interval in the Register and Edit dialog.
- A Linux server's Overview shows Services, Updates, Failed sign-ins, Certificates, Top processes (needs the View
  processes right) and a Containers summary, each with when it was last checked. The Containers tab lists the
  Docker containers grouped by Compose project. A result older than three intervals shows in amber. The intervals
  are fixed: containers and processes 30 seconds, services 1 minute, failed sign-ins 5 minutes, updates 1 hour and
  certificates 6 hours. See [Slow checks](docs/server-setup.md#slow-checks).
- A Linux server's Overview starts with a live strip, hidden while the server is not monitored. The Performance
  tab shows CPU (user, system, I/O wait, steal, per core), memory and swap, load, network, disk I/O and
  filesystems. Live covers the last 15 minutes sample by sample. 1 hour, 6 hours, 24 hours, 7 days, 30 days and
  1 year read the samples or the 1-minute or 1-hour rollups, and a light band shows the lowest and highest value of
  each step. Times show in the browser's time zone, and 1-day steps are cut at midnight UTC.
- Both pages re-read the servers every 15 seconds while the tab is visible. These re-reads carry
  `X-Megoo-Background: 1` and do not count as activity, so a page left open still signs out after
  `session_idle_minutes`. The live socket and the 60-second re-read of the charts never count as activity either: a
  Dashboard or Performance tab left open signs out after `SESSION_IDLE_MINUTES`, so a wall screen needs a higher
  value.
- The executor makes the platform's SSH key at its first start and keeps it sealed in the vault, in the
  database. It is backed up with the database and the `vault_key` volume (see [Backup](#backup)): a lost key means
  a new one has to go on every server.
- Windows servers are not monitored. Their desktop opens in the browser: see [Desktops](#desktops).

### Browser terminal

- People with Connect SSH in a server's group press Connect on the server page and pick one of its terminal
  accounts. The platform signs in with its own key: no credential reaches the browser. Terminals are off until the
  Owner or an Admin adds accounts (Edit → Terminal accounts). See
  [Terminal accounts](docs/server-setup.md#terminal-accounts).
- Open terminals show as tabs on the Sessions page and stay open while moving between pages. A reload or a lost
  connection ends the shell; Reconnect opens a new one.
- The Owner sets each group's Remote access (Settings → Server groups): a required reason, an authenticator code
  (fresh 10 minutes per browser), allowed hours for new sessions and the idle timeout (15 minutes by default). It
  binds everyone, the Owner too. Each session's open and close is in the audit log with the reason, the address
  and the duration.

### Session recordings

- Every terminal is recorded, with what was typed and what was printed. The terminal shows Recorded while it is
  open.
- Recordings live in PostgreSQL (`session_recording_chunks`), compressed and encrypted with AES-256-GCM under a key
  of their own, which is sealed to the vault. Only the executor opens it, for a replay. They are part of the
  database backup, and a replay also needs the `vault_key` volume.
- Each group keeps its recordings as long as its Remote access says (Keep recordings for, 90 days by default). The
  backend deletes older ones at start-up and every hour, each with a `remote_session.recording_deleted` event.
- `RECORDING_MAX_MB` (256) caps the terminal data of one session: the session ends when it passes it, and also when
  a piece of the recording cannot be written.
- Owners and Auditors replay a session at Audit → Sessions or at `/audit/sessions/{id}`, the link in every
  `remote_session.*` event. Every replay is in the audit log, and a recording cannot be downloaded.
- An Owner can watch a live session, read only (the person sees "An Owner is watching this session."), and end it
  with a note that the person sees.
- Passwords typed by hand are in the recording. The player keeps the typed input hidden until Typed input is
  switched on.

### File transfer

- The Owner switches Allow file transfer on per group in its Remote access (Settings → Server groups). It is off by
  default, and with it off the terminal has no Files panel.
- The Files panel works only in an open terminal, as that terminal's account, over its own SSH connection. There is
  no folder jail: the account's own rights on the server are the limit.
- The actions are upload (it never replaces a file without asking), download, rename (it never replaces a file),
  delete (files and empty folders only) and edit (UTF-8 text up to 1 MiB).
- A session runs at most 3 transfers at a time, and `FILE_TRANSFER_MAX_MB` (1024) is the largest file.
- Each action is an audit event with the path, the size and the SHA-256: `sftp.uploaded`, `sftp.downloaded`,
  `sftp.edited`, `sftp.renamed` and `sftp.deleted`, failures too. Owners and Auditors see them under File actions
  on the session's Audit page.
- File actions are not in the terminal's recording. They count as activity for the idle timeout.
- An upload cut by a backend restart can leave its part file, `.<name>.<random>.megoo-part`, beside the target.

### Desktops

- People with Connect desktop in a server's group open the desktop of a Windows server (RDP, with NLA) or of a
  Linux server (VNC) on the server page, and pick one of its desktop accounts. It opens as a tab on the Sessions
  page beside the terminals, and the limit of 10 open sessions counts both. See
  [Windows servers](docs/server-setup.md#windows-servers) and [VNC on Linux](docs/server-setup.md#vnc-on-linux).
- The `guacd` service is the Guacamole daemon only, not the Guacamole web app. It publishes no port and sits on
  `desktop`, an internal network it shares only with the backend, because it takes passwords without
  authentication. It reaches the servers' desktops on `desktop_egress`, a network of its own. The backend talks to
  it without TLS. While it is down a desktop fails with "guacd unavailable",
  and the rest of the app works.
- `DESKTOP_RECORDING_MAX_MB` (1024) in `.env` caps the recording of one desktop: the session ends when it passes
  it. `docker-compose.yml` fixes the other three settings in the backend's environment, and `.env` does not change
  them: `GUACD_HOST` (`guacd`) and `GUACD_PORT` (4822) name the daemon, and `DESKTOP_DRIVE_DIR`
  (`/var/lib/megooitadmin/drive`) is where the `desktop_drive` volume is mounted.
- The Owner or the group's Admin adds up to 8 desktop accounts on the server page (Desktop accounts). Desktops are
  off while the list is empty. A password is written once and never shown again. It is sealed to the vault, and
  only the executor opens it, when a desktop opens.
- A Windows server's RDP certificate is pinned like a host key. A changed certificate blocks its desktops until the
  Owner or the group's Admin reviews the new fingerprint.
- Every desktop is recorded like a terminal: the screen and the pointer, never the keys, so a password typed into a
  Windows dialog is not stored. Owners and Auditors replay it at `/audit/sessions/{id}`, and an Owner watches or
  ends a live desktop. Active work takes about 1 MB a minute: a group with 4 hours of desktops a day and 90 days of
  retention holds about 20 GB. Recordings are in the database backup.
- Each group's Remote access has two switches, both off by default:
  - **Clipboard**: copy and paste between the browser and the desktop, through the clipboard box or the browser's
    own clipboard. Each use is a `remote_session.clipboard` event with its direction and size, never its content,
    and the content is kept out of the recording.
  - **Shared drive** (RDP only): a folder named MegooITAdmin inside Windows, empty when the desktop opens. Files
    enter and leave it only through the Shared drive panel, each a `drive.uploaded` or `drive.downloaded` event
    with the path, the size and the SHA-256. `FILE_TRANSFER_MAX_MB` caps a file.
- The drive's files lie unencrypted on the `desktop_drive` volume while their desktop is open. Its folder is deleted
  when the desktop ends, and every leftover folder at start-up.

### Dashboard

- The Dashboard lists every server the person sees, as cards or a table (Cards/Table switch; `?view=table` keeps
  the table in the address), narrowed by the group and tag filters of the Servers page.
- A summary counts the servers by state. Servers with a problem come first: unreachable, then reachable, then not
  monitored or not checked yet, by name.
- Each Linux server shows CPU, memory, its fullest filesystem, load (1 minute) and network, updated live over one
  WebSocket for the servers on screen. CPU and memory carry a 5-minute sparkline.
- A percentage turns amber with ▲ from 80% and pink from 90%. This is a visual hint only: alerts come from the
  alert rules below.
- An unreachable server keeps its last values for 5 minutes, greyed, with the reason.

### Alerts

- An alert rule is a threshold plus a duration, such as "space used above 90% for 10 min". Only the Owner sets the
  rules, on Settings → Alert rules: create, edit, switch off or delete. Every change is in the audit log.
- A rule watches CPU used, memory used, filesystem space or inodes used, load (1, 5 or 15 minutes) or
  "unreachable for N minutes". Load is per CPU core: 1.0 means every core is busy. Each filesystem is its own
  alert, so two full filesystems give two alerts. A duration of 0 fires at the first sample.
- A rule applies to all servers, one server group or one server, and has the severity Warning or Critical. Every
  rule that applies to a server counts on its own: a stricter rule for one server is a second rule.
- The upgrade adds four starter rules for all servers, which the Owner can edit, switch off or delete:

  | Rule | Condition | Severity |
  |---|---|---|
  | Filesystem almost full | Space used above 90% for 10 min | Critical |
  | Memory almost full | Memory used above 90% for 10 min | Warning |
  | CPU busy | CPU used above 90% for 15 min | Warning |
  | Server unreachable | Unreachable for 5 min | Critical |

- The collector checks every sample. An alert fires once its condition has held for the rule's whole duration, and
  is resolved by the first sample that no longer meets it. "Unreachable" counts from when the server was marked
  unreachable, and resolves at the next sample. An alert ends instead (shown as Ended) when its rule is changed,
  switched off or deleted, or when the server is no longer monitored (a changed or unpinned host key). Renaming a
  rule ends nothing. While the collector is stopped nothing is checked, and firing alerts stay firing.
- Everyone who sees a server sees its alerts: on the Dashboard (the Firing alerts tile, the Alerts card with
  Firing and History, and a mark on the server's card or row), on the server's Alerts tab with a banner above the
  tabs (Linux only), and under the bell in the header, which counts what is new and lists the 10 latest events.
- Settings → Notifications (Owner only) sends one message when an alert fires and one when it is resolved or ends,
  with no reminders in between:
  - **Email**, through the SMTP server set there, to the Owner and the Admins of the server's group at their
    account address, plus up to 20 extra addresses that get every alert. Everyone is in Bcc. Disabled accounts get
    nothing. "Send a test" mails the Owner.
  - **Channels**, up to 20: Generic JSON (a versioned JSON body), Slack-compatible (`{"text": …}`) and Telegram
    (a bot token and a chat ID).
  - Email and each channel are "Warning and Critical" or "Critical only".
- A message that fails is tried six times over about an hour (at once, then after 30 seconds, 2, 5, 15 and 40
  minutes), then marked failed, and the channel's row shows the error.
- The SMTP password, webhook URLs and bot tokens are sealed to the vault, and never shown again: the page shows
  only the host or the chat. Only the executor opens them, for each message and each test.
- A webhook URL must be `https://`. `WEBHOOK_ALLOW_HTTP=true` in `.env` also allows `http://`: set it on test
  stacks only (the dev, e2e and stack-test stacks do).

### Live logs

- People with View logs in a server's group follow its logs live, and so does the Owner. Auditors never do. They
  follow them on the Logs page, across servers, and on a server's Logs tab, which shows to people with View logs
  on that server. The WebSocket `/api/ws/logs` serves both.
- A Linux server has three kinds of source: its journal (optionally one unit, a priority and worse, and this boot
  only), one file that the group's allowlist allows, and one Docker container.
- Each server group has its own file allowlist. The upgrade gives every group, and a new group, four starter
  patterns: `/var/log/syslog`, `/var/log/messages`, `/var/log/nginx/*.log` and `/var/log/apache2/*.log`. The Owner
  and the group's Admins change them through `/api/server-groups/{id}/log-allowlist`. A wildcard stays inside one
  path segment, so `/var/log/*.log` does not reach `/var/log/nginx/access.log`. A group has at most 50 patterns.
  One dialog edits them, and it has two doors: Settings → Server groups → Log files (the Owner), and Manage
  patterns in the file picker (the Owner and the group's Admins).
- The Add source dialog lists the server's systemd services and the files that match the group's patterns and that
  the login account can read, searchable. The logs worker reads both when the dialog asks. A name that is not listed
  can still be typed.
- The viewer follows the newest lines. Scrolling up pauses it, and "Jump to latest" follows again. Each source
  keeps its last 10,000 lines.
- Text and regex filters ignore case and highlight what they match. Five switches show or hide the levels, read
  from the journal priority or from the text of the line. Sources show side by side or merged by time, with ANSI
  colours, Wrap, and times in Local or UTC. Each pane downloads the lines it holds after its filters.
- The address holds the view: its sources and its settings. Copy it to share what is on screen.
- Saved views keep a name, the sources and the settings, private or shared. A shared view shows to people who
  hold View logs on every server of it. Its owner and the Owner change or delete it; others save it as a new
  view. A person has at most 100 views. The audit log records `log_view.created`, `log_view.updated` and
  `log_view.deleted`.
- A stream that ends for a passing reason (the worker unavailable or restarted, the server unreachable, an SSH
  error) is retried 5 times, then waits for the person.
- A viewer first gets the last 200 lines, then the new ones. The `logs` worker opens one SSH channel per source,
  shared by everyone who watches it, and closes it a few seconds after the last viewer leaves.
- A source sends at most `LOG_STREAM_MAX_LINES_PER_SECOND` lines a second (2000 by default). The lines above it are
  dropped, and the viewer is told how many were skipped.
- Sources end after `LOG_STREAM_IDLE_MINUTES` (30 by default) without activity in the log view. Reading lines does
  not count as activity. A Processes tab's process feed stops the same way after `PROCESS_VIEW_IDLE_MINUTES` (30 by
  default).
- Log lines are never stored. The audit log records each opened stream (`logs.stream_opened`: the person, the
  server and the sources) and its end (`logs.stream_closed`), and every allowlist change
  (`log_allowlist.pattern_added`, `log_allowlist.pattern_removed`).
- Process tables are never stored. The audit log records each opened Processes tab (`processes.view_opened`: the
  person and the server) and its end (`processes.view_closed`), each signal sent (`processes.signal_sent`) and
  priority changed (`processes.priority_changed`) with the PID, the name and the user, and every change to a group's
  protected names (`protected_processes.name_added`, `protected_processes.name_removed`). Command lines are never
  written to the audit log.
- Protected processes refuse every action: PID 1, kernel threads, `sshd`, the platform account's own processes and
  what its sessions run as root, such as a live container log, and the names a group adds.
- A Linux server's Services tab shows to people with View processes. It lists the systemd units with their state,
  enabled flag and memory, running and failed units first; "Show stopped units" shows the rest. A unit's details
  panel shows its last 20 log lines to people with View logs. With Manage services and containers each row offers
  Start, Stop, Restart, Reload, Enable and Disable behind a confirmation. Stop and Disable need a reason when the
  group asks for one.
- With View processes the Containers tab also shows each container's fresh state, CPU (100 % is one core) and
  memory, counted as `docker stats` counts it. CPU and memory show a dash for a container whose cgroup is not in
  one of Docker's four places, for a stopped container, and on the first listing, which has nothing to compare with.
  With Manage services and containers each row offers Start, Stop and Restart behind the same confirmation.
- A unit or a container refuses every action while a protected process runs in it, or when its processes cannot be
  read.
- Both tabs re-read the server every 5 seconds while they are open and visible, and right after an action. These
  listings carry `X-Megoo-Background: 1`: they stop with the tab and do not count as activity, so a tab left open
  still signs out after `SESSION_IDLE_MINUTES`.
- Listings record nothing. The audit log records each unit action (`units.action_sent`) and each container action
  (`containers.action_sent`), a refused one included, and each read of a unit's log lines
  (`logs.unit_lines_read`).
- Run one `logs` service: a second one would open every source twice. See
  [What the logs worker runs](docs/server-setup.md#what-the-logs-worker-runs).

### Agents and approvals

- An agent works on servers through five gateway tools: `run_command` (one command, or up to 10 ordered steps, on
  up to 20 servers of one server group, with the names of the secrets it needs), `read_file`, `write_file` (exact
  edits of a file's text, or the whole content of a new file), `read_logs` (a journal, a container, or a file that
  the group's log file allowlist allows) and `list_processes`. Each call is a proposal: it names the agent's reason
  and, for a change, the expected effect and how to undo it. Every command goes through the executor, and the
  output the agent gets back is redacted for the secrets the command named.
- The platform, not the agent, classes each step: a server read and a change need one approval, a destructive step
  needs what its group's rule says, and a forbidden command (such as `rm -rf /`) is blocked and never becomes an
  approval. A proposal with one destructive step follows the destructive rule as a whole.
- The Owner sets each group's rule in Settings → Server groups → Approvals: one approver with an authenticator code,
  two approvers, or two approvers each with a code (the default). The same dialog says whether a person may approve
  a proposal of their own agent session (allowed by default; each such approval is marked in its event).
- The Owner and the group's Admins decide through the API: `GET /api/proposals` and `/api/proposals/{id}`,
  `POST /api/proposals/{id}/approve`, `/reject` (with a reason, which goes back to the agent) and
  `/steps/{step}/command`, which edits a `run_command` step's command before approving: the edit is a new approval,
  logged under the person's name. The approvals inbox and the chat cards come later.
- An approval holds the exact command or edits, the server and the secret names. Anything else is refused by the
  database, so a changed command needs a new approval. A proposal has 15 minutes to be decided; the backend marks
  the ones past their time expired (`APPROVAL_SWEEPER`, on by default). Steps run in order, one server after the
  other, and stop at the first failure.
- The Owner and a group's Admins keep a per-server allowlist of exact read-only commands
  (`/api/servers/{id}/allowlist`). Such a command, without secrets, runs with no approval.
- The agent is told the outcome: `run` with each server's output, `rejected` with the reason, or `blocked` with
  why. Every step, from the proposal to each execution, is in the audit log.
- **The knowledge base.** Agents search it with `kb_search`, read an entry with `kb_read` and write one with
  `kb_write`. None of them needs an approval. A session finds the entries of the server groups it works in, and the
  platform's own. Every entry an agent writes or changes waits as unreviewed in the Knowledge base page's
  Review queue. An agent never changes a platform entry, and never verifies, restores or deletes one.
- **The embedding model.** `kb_search` finds exact words, such as an error code, on its own. To find entries by
  meaning too, the Owner sets up an embedding model in Settings → Embedding model, which can be a local one. It is off
  at first. While it is on, the text of every entry and every search an agent makes go to that model's provider, for
  every server group. So does the start of each message a person sends to a LiteLLM agent, with its evidence, to find
  the entries to give it. Secret-like text in it is masked first. A new model name or API base prepares every entry
  again; until an entry is ready, only its words find it.
- **A tool call waits for the decision.** Give every MCP client an agent uses a tool timeout of 20 minutes or more,
  or it gives up before a person decides. A proposal whose call ends, or that waits while the gateway restarts, is
  withdrawn and never runs.
- **What an agent knows before it starts.** A LiteLLM agent is given what the knowledge base knows about each message
  of a person: the profiles of the servers the message is about (at most 5) and the closest resolutions (at most 3). A
  resolution says what was wrong, what fixed it and how that was checked. One that nobody has reviewed is given too,
  and says so. The chat shows what was given. An ACP agent is given nothing: its rules tell it to call `kb_search`
  before it proposes anything. An entry is only a hint: every server action still waits for a person, whatever an entry
  says. Only the exact commands on a server's allowlist run without one, as before.
- **The write-up.** After a session that changed something on a server, the platform asks its agent to write down the
  fix. This starts after 10 quiet minutes, or when the session ends. The agent updates the resolution it followed or
  wrote, or writes a new one, which waits for review. It has only the knowledge base tools then, and at most 8 model
  calls and 5 minutes. Its tokens count towards the session's total and its token budget. A new message from the person
  stops the write-up, and it comes again later. The platform, not the agent, links the commands that ran. The entry's
  page shows them with known secrets and secret-like text replaced, and only the path of a written file.
- **A resolution that worked.** During a write-up the agent can report with `resolution_worked` that the problem is
  gone. The platform checks the report against its own records. The session must have written the resolution or
  received its text, and a change it made must have succeeded, after it received that text. Each session counts once,
  the one that wrote the resolution included. After two sessions, the Owner or an Admin of the group can promote it to
  a runbook: "Promote to runbook" on the entry's page opens the editor, filled in. The resolution stays, and the two
  link to each other.
- **Interaction summaries.** Every agent session that ends leaves a summary: what was asked, what was done and how it
  ended. The platform writes it from its records, without a model, and waits up to 30 minutes for a write-up. The
  people who can read the session's chat can read it: the session's person, Owners and Auditors. An agent finds only
  the summaries its own person may read. With an embedding model on, summaries go to that model's provider, as other
  entries do.
- **Server facts.** Every monitored Linux server has a server profile. The platform makes a missing one, and fills in
  its facts: the OS, kernel, CPUs, memory, disks, listening ports, containers, services, updates and certificates. It
  refreshes them every 6 hours and never changes the notes that people and agents write. Facts older than 3 days are
  marked as out of date, for example when the server cannot be reached. The collector's `system` check reads the OS,
  the kernel, the CPUs, the memory, the disks and the ports each hour. It needs no extra rights on the server (see
  [Slow checks](docs/server-setup.md#slow-checks)).
- **Switching the two loops off.** The backend writes the summaries and refreshes the facts. `KB_SUMMARIES` and
  `KB_FACTS` switch these off, and both are on by default. Like `APPROVAL_SWEEPER`, they are variables of the backend's
  container that `docker-compose.yml` does not pass on, so a line in `.env` alone changes nothing.
- **Before a release,** a person runs the staged fault twice by hand on the dev stack, with a real model. The automatic
  check uses a stand-in for the model. It proves that the second run takes fewer steps, not that a real model gets
  faster.
- **ACP agents run in sandboxes.** With `SANDBOXES=on` (see [First start](#first-start)), the agent worker asks the
  launcher for one sandbox for each turn of an agent session, and removes it when the turn ends. Its only way to a
  server is the gateway's tools, so every command still waits for an approval, and its only way to its model is the
  model relay.
- **The four ACP agents.** The Owner picks one in Settings → Agent profiles: "Runs with" ACP, then the agent. Each
  runs in its own image at the pinned version below, and speaks to its model in one API family:

  | Agent | Pin | API family | Example API base |
  |---|---|---|---|
  | Claude Code | `claude-agent-acp` 0.118.1 | Anthropic Messages | `https://api.anthropic.com` |
  | Codex | `codex-acp` 2.16.1, with `@openai/codex` 0.178.0 | OpenAI Responses | `https://api.openai.com/v1` |
  | omp | `omp` 19.7.0 | OpenAI Chat Completions | `https://openrouter.ai/api/v1` |
  | Hermes | `nousresearch/hermes-agent` v1.0.6 | OpenAI Chat Completions | `https://openrouter.ai/api/v1` |

  The two adapters are the npm packages `@agentclientprotocol/claude-agent-acp` and `@agentclientprotocol/codex-acp`.

  - An ACP profile needs a model, an API base and a provider key. The key stays with the platform: the agent gets
    only a relay token, and the model relay calls the API base with the key.
  - "Runs with" (LiteLLM or ACP) and the agent are fixed once the profile is saved: make a new profile instead.
  - An ACP profile has no Test: the agent's model is first called in a sandbox, in an agent session's turn.
  - A turn of a profile without a model ends with the reason `no_model`, before any sandbox starts.
  - Hermes starts a gateway daemon of its own in each sandbox, so its turns take longer to begin.
- **The agents' own tools stay on, web search included.** The platform does not switch any agent tool off. Claude
  Code's `WebSearch` and Codex's `web_search` run at the provider, not in the sandbox, so they work although the
  sandbox has no internet. That is a known way out of the sandbox: text a server gave the agent can reach a search,
  and a web page can bring instructions back. Use an agent without web search, or a provider that has none, when
  that matters.
- **Codex in the sandbox.** Codex runs in its `agent-full-access` mode inside the sandbox: the sandbox, not Codex,
  is the boundary. It sends one extra request per turn to title the conversation, counted like any other. Its
  compaction request is an API the relay cannot count, so while the profile has a token budget, a Codex turn long
  enough to compact fails with `uncounted_api`.
- **An ACP turn.** Each sandbox opens a new ACP session. The worker replays the agent session's transcript as text
  in its first prompt, under the profile's instructions. The agent's only tools are the gateway's: the worker gives
  it one HTTP MCP server, `megooitadmin`, and advertises no file or terminal access. The worker answers every
  permission prompt with "allow once" ("allow always" when the agent offers no other way to allow): the gateway's
  approval is the control, not the agent's prompt. What the agent says and the tool calls it makes are stored in
  the same transcript rows as a LiteLLM agent session, each tool row linked to the gateway's record of the call. The
  agent's thoughts and plans are not stored.
- **Who counts each limit.** An ACP agent cannot pass its profile's limits, because the platform counts them:
  - The timeout: the worker. Its clock stops while a proposal waits for a person.
  - The command limit: the gateway, for every backend. It counts the proposals since the person's last message and
    refuses the next one with `max_commands`, which ends the turn.
  - The token budget: the model relay. It adds each answer's input and output tokens to the agent session's usage
    count, and refuses a request past the budget with `409 token_budget`, which ends the agent session.
- **The relay's API families.** The relay reads token counts from three API families: Anthropic Messages, OpenAI
  Chat Completions and OpenAI Responses. While a profile has a token budget, it refuses any other generating request
  with `409 uncounted_api`, until the Owner removes the budget or a reader for that API family is added. To read the
  counts, it asks the provider for an uncompressed answer, and adds `stream_options.include_usage` to a streaming
  Chat Completions request.
- **Sandbox events.** The audit log records each sandbox of an agent session: `agent_session.sandbox_started` (the
  agent) and `agent_session.sandbox_ended` (the agent, its exit code and why it ended).
