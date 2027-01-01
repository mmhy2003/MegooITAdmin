# MITA-61: Meilisearch, `search_outbox` and the indexer worker

## Goal

Every server, knowledge base entry, session, approval, secret name, user and recent audit event has a searchable copy in Meilisearch that follows PostgreSQL within seconds. `make reindex` rebuilds it while search keeps working. Nothing changes on screen yet: `/api/search` and the search box are the next two tasks and build on this.

## Terms

| Term | Meaning | Avoid |
|---|---|---|
| **Outbox row** | A line in `search_outbox` that says "this item changed, index it again". | event, job |
| **Indexer** | The worker that reads outbox rows and updates Meilisearch. | search worker |
| **Document** | One searchable item in Meilisearch, such as one server or one proposal. | record |
| **Reader list** | The field `readers` on a document, naming who may find it. | visibility fields, ACL |
| **Master key** | `MEILI_MASTER_KEY`, which can do everything in Meilisearch. | admin key |
| **Indexer key** | May change documents, indexes and settings, and read task results and counts. | write key |
| **Search key** | May only search. The backend holds it. | backend key, API key |
| **Rebuild** | Building an index beside the live one and swapping it in. | reindex (except the command) |

## Decisions

### Locked decisions

**1. Database triggers write the outbox rows.** Chosen by the owner.

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **Database triggers** | good | good | good | good |
| Explicit calls in the code | mixed | mixed | poor | good |
| SQLAlchemy session hook | mixed | poor | poor | good |

- Weakest axis: correctness, though still good. The logic sits in migrations, so a new indexed table needs its trigger. A test fails when one is missing.
- *Explicit calls* lost because every service and every future write must remember them, and changes made by database cascades are missed.
- *Session hook* lost because it misses the bulk updates and deletes already in use, and cascades.

**2. Each service works out its own Meilisearch key at start, then drops the master key.** Chosen by the owner.

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **Work it out at start, then drop it** | good | good | mixed | good |
| One-time key service | mixed | mixed | good | good |
| Indexer makes them, database passes one on | good | mixed | mixed | good |

- Weakest axis: risk. The master key is also in the container settings of `backend` and `indexer`, so anyone who can run Docker commands on the host can read it. That person can already read `.env`. It is easy to undo.
- *Key service* lost because it adds a service, two volumes and a start order that the backend waits on.
- *Database* lost because the search key would need sealing by the vault and would end up in backups.
- This departs from PRD §3.11, which sets the master key only on the `meilisearch` service.

**3. Each document carries a reader list.** Chosen by the owner.

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **A reader list** | good | good | good | good |
| The PRD's fields, with a rule per type | good | mixed | mixed | good |
| Check each result in PostgreSQL | poor | mixed | good | mixed |

- Best or tied on every axis.
- *The PRD's fields* lost because they don't say which role belongs to which group, so every type needs its rule in two places.
- *Check each result* lost because pages come back short, totals are wrong and each search is slower.
- This replaces the PRD's `visible_roles` and `owner_id`. `group_ids` stays, only for the results page's group filter.

### Routine choices

- **The rules follow today's pages**, as the PRD's principle asks ("never more than the person could open"). This differs from the PRD's table in three places: group Admins don't find other people's agent sessions, remote sessions are for Owners and Auditors only, and users are for Owners only.
- **The indexer lives in `backend/app/indexer`** and runs the backend image with another command, like the collector and the logs worker. `workers/indexer` keeps its `.gitkeep`.
- **A small `httpx` client**, not the official `meilisearch` package the PRD names. The code is async, that package is synchronous, and we need about ten calls.
- **The indexer checks for work every second.** No Valkey message is needed to meet "within seconds".
- **An outbox row holds no add/update/delete flag.** The indexer looks the item up: found means write it, missing means delete it. Order and repeats then don't matter.
- **One `approvals` document per proposal** (a tool call with its approvals), because that is what the page opens.
- **Tags are a searched field of servers**, not documents of their own.
- **Redaction uses every secret of the vault**, then the secret scan masks secret-like text. This is the existing `mask_texts(None, …)`.
- **A nightly rebuild also runs when a secret's value was set since the last build**, so older text that holds a newly stored value is cleaned.

## Verified facts

- `backend/tests/security/test_db_privileges.py`: seven roles add audit events. The backend, gateway and agent worker also write other indexed tables.
- `backend/app/approvals/sweeper.py`, `remote/sessions.py`, `inventory/servers.py`: bulk updates and deletes bypass the ORM.
- Migrations 0002, 0020 and 0025 already enforce rules with triggers.
- `backend/docker-entrypoint.sh` unsets the owner's database URL before the server starts.
- `backend/app/approvals/views.py`, `agents/sessions_service.py`, `remote/router.py`, `kb/service.py`, `vault/secrets.py`, `users/router.py`, `audit/reading.py` hold today's rules of who may read what.
- `backend/app/executor/openings.py`: only the backend may ask for vault-wide redaction today. A redaction writes to `vault_openings`, not to the audit log, so indexing audit events cannot feed itself.
- `backend/app/executor/vault_door.py`: a call takes at most 5 texts of 65,536 characters. `kb/redaction.py` already packs texts to fit.
- `backend/tests/test_stack.py` pins the list of services, their networks and the vault door's callers. It already checks that a sandbox cannot reach `meilisearch:7700`.
- `AGENTS.md`: the canary suite must add the search index to its places to look in Phase 6.

**From Meilisearch's documentation, not yet tried** (Context7 refused my calls, so these come from web search). The first build step proves each against the pinned image:

- A key's value is the HMAC-SHA256 of its fixed ID under the master key.
- One swap request exchanges several index pairs, all or none.
- Which tool in the image can run the `/health` check.

## Architecture

```
any service ── write ──▶ indexed table ── trigger, same transaction ──▶ search_outbox
                                                                            │
          vault door ◀── redact ── indexer ◀── reads rows every second ─────┘
                                      │
                                      └── documents, settings, swaps ──▶ meilisearch
```

**New units**

| Unit | Purpose |
|---|---|
| `app/search/readers.py` | Pure. The reader list of each type, and `tokens_of(access)`: what a person counts as. The next task's search filter uses it. |
| `app/search/indexes.py` | Pure. The seven indexes with their settings and a version number each. |
| `app/search/keys.py` | Pure. The two keys' fixed IDs and rights, and working out a key's value. |
| `app/search/client.py` | The `httpx` client for Meilisearch. |
| `app/search/models.py` | The three new tables. |
| `app/search/cli.py` | `reindex`: asks for a rebuild and shows its progress. |
| `app/indexer/documents.py` | Builds documents from PostgreSQL, one function per type. |
| `app/indexer/outbox.py` | Takes due rows, writes, waits for the task, marks rows done or plans the retry. |
| `app/indexer/rebuild.py` | Builds beside, swaps, checks, removes the old index. |
| `app/indexer/nightly.py` | Count check and clean-up. |
| `app/indexer/start.py`, `__main__.py`, `health.py` | Key set-up, the loops and the healthcheck. |

**Changed**

- `docker-compose.yml` and `docker-compose.build.yml`: services `meilisearch` and `indexer`, volume `meili_data`.
- `Makefile` and `.env.example`: `MEILI_MASTER_KEY`, `POSTGRES_INDEXER_PASSWORD`, `VAULT_TOKEN_INDEXER`, the `reindex` target.
- `backend/docker-entrypoint.sh` and `core/db_roles.py`: the search key and the indexer role's password.
- `executor/vault_auth.py` and `openings.py`: a sixth required caller, `indexer`, allowed only vault-wide redaction.
- `megoocolab.toml`: Meilisearch in the `test` sets and the new values in the `stack` set.
- `README.md` and `AGENTS.md`.

**Services**

- `meilisearch`: image pinned to an exact version, `core` only, no published port. `MEILI_ENV=production`, `MEILI_NO_ANALYTICS=true`, healthcheck on `/health`. Its data folder inside `meili_data` carries the version. A later version therefore starts empty and the indexer fills it, instead of refusing an older folder.
- `indexer`: networks `core` and `vault`, no port and no volume. It waits for a healthy backend, executor and `meilisearch`.
- `backend` does not wait for `meilisearch`. The app starts and works while search is down.

## Data and interfaces

### Tables (next migration)

- **`search_outbox`**: `id`, `entity`, `entity_id`, `hide_first`, `created_at`, `attempts`, `next_try_at`, `task_uid`, `last_error` (a code, never text), `done_at`. A partial index covers the rows not done.
- **`search_indexes`**: one row per index with its settings version, when it was built, its document count and the live index's creation time.
- **`search_rebuilds`**: who asked, why (`command`, `first_start`, `settings_changed`, `drift`, `secret_changed`), which indexes, state and times.

The trigger function runs with its owner's rights, so no service needs rights on the outbox. The new role `megooitadmin_indexer` may read only the columns documents need, change the outbox and its two tables, and add audit events. It never reads a secret's value, a password hash or an authenticator secret. The API role may add and read rebuild requests.

### What triggers what

| Change | Re-indexed |
|---|---|
| `servers`, `server_tags`, `server_groups` | The server or group |
| Server renamed or moved to another group | Also its linked entries and its proposals |
| Group renamed | Its servers |
| `kb_entries` (not its search vector), `kb_entry_servers` | The entry |
| `agent_sessions`, `remote_sessions` | The session |
| `approvals`, the state of a `tool_calls` row | The proposal; a new approval also its session |
| `secrets` | The secret |
| `users` (name, email, role, disabled), `role_grants` | The user |
| `audit_log` | The event |

A trigger writes one row even when many documents follow, so the person's request stays fast. The indexer expands that row into more outbox rows, in pages.

### Documents

Every document has `id`, `type`, `title`, `group_ids`, `readers` and `updated_at`, plus the searched fields:

| Index | Searched fields | Reader list |
|---|---|---|
| `servers` | Name, address, OS, role, tags, group. Groups: name, description | `platform`, `group:<id>` |
| `kb` | Title, body, type, tags, linked servers | Group entry: `platform`, `group:<id>`. Platform entry: `everyone`. Session summary: `platform`, `user:<reader>` |
| `sessions` | Title, first message, servers, person. Remote: server, account, reason, person | Agent: `platform`, `user:<person>`. Remote: `platform` |
| `approvals` | Commands or file writes, servers, secret names, reason, state | `platform`, `group_admin:<id>`, `user:<session's person>` |
| `secrets` | Name, description, type, environment variable | `owner`, `secret_manager:<id>` |
| `users` | Name, email, role | `owner` |
| `audit` (90 days) | Action, actor, target, reason, command | `platform`, `user:<actor and on whose behalf>`, `group_admin:<id>` |

A person counts as `everyone` and `user:<id>`. An Owner adds `platform` and `owner`, and an Auditor adds `platform`. For each group, others add `group:<id>`, plus `group_admin:<id>` and `secret_manager:<id>` when they hold those rights.

The tokens are computed at search time, so a changed role applies to the next search with nothing to re-index.

### Indexing

1. Take up to 500 due rows and group them by item.
2. Build the documents from the current state of PostgreSQL, then redact every text field. IDs and reader lists are not redacted.
3. Send one write and one delete per index, and wait for the Meilisearch tasks.
4. Mark the rows done only when the task has succeeded. Otherwise retry after 2 seconds, doubling to 5 minutes, for as long as it takes.

### Rebuild

The indexer creates `<name>_next` with the settings from code and fills it in pages. Meanwhile changes go to both the live and the new index. It then swaps every rebuilt index in one request, checks that the new ones are live, and removes the old ones.

- `make reindex` asks for all indexes, shows progress and exits with an error if the rebuild fails.
- On start, an index that is missing or whose settings version differs is rebuilt the same way. A fresh install, an upgrade and a wiped volume need no command.
- Each rebuild records an audit event, `search.reindexed`, with its cause, counts and result.

### Nightly, at 03:00 UTC

Or at the next start, if a night was missed:

- Remove audit documents older than 90 days, and outbox rows done more than 7 days ago.
- Compare each index's count with PostgreSQL once no rows are waiting. Rebuild an index that differs twice in a row.

## Error handling and edge cases

- **Meilisearch down**: rows wait and are retried. The indexer stays healthy, because its healthcheck looks at its own loop.
- **Vault door down**: no text is sent unredacted. Deletions still go through. When a change takes rights away, such as a server moving to another group, its rows carry `hide_first`: the affected documents are removed at once and return when the door answers.
- **One bad document**: when a batch fails, its items are sent one by one, so only the bad one keeps waiting. The log names its type and ID, never its text.
- **Crash between sending and marking**: the rows are sent again, and writing the same document twice changes nothing.
- **Crash during a rebuild**: the live index is untouched. The rebuild starts again from the beginning.
- **A swap applied twice**: an open Meilisearch report (#6743) says a crash can swap indexes back. The indexer compares the live index's creation time after a swap and at each start, and rebuilds on a mismatch.
- **Two indexers**: a database lock lets only one work.
- **Master key changed**: restarting `meilisearch`, `backend` and `indexer` gives all of them the new keys.

## Testing

Tests are written first, as `AGENTS.md` asks.

- **Pure units**: reader lists, `tokens_of`, key values and index settings.
- **Triggers**: every table and column in the table above, bulk SQL and cascades included. A rolled-back change leaves no row. A test fails when an indexed table has no trigger.
- **Reader lists against the pages**: for each role and type, the documents a person's tokens match are exactly the items the existing pages let them open.
- **Indexer against a real Meilisearch**: add, change, delete, failed task, one bad document, vault door down, a server moved while it is down, a crash before marking.
- **Rebuild**: searches run in a loop during a rebuild with changes going on. None fails, none returns an empty index, and no change is lost.
- **Nightly**: drift is found and repaired, old audit documents go, and a new secret value causes a rebuild.
- **Security suites**: the canary suite looks in every index. The privilege suite covers the new role. The search key can only search, and the indexer key cannot manage keys. The indexer may ask the vault door for nothing but vault-wide redaction.
- **Stack**: thirteen services, `meilisearch` on `core` only, neither running process holds the master key, and a server renamed through Caddy is found in the index within 5 seconds. `make reindex` succeeds.
- The migration goes down and up again.

## Risks

- **An unproven library fact is wrong**, most likely the key's value. The first build step would show it. If so, decision 2 is asked again.
- **A stored secret value in older text** stays findable until the next nightly rebuild, by people who can already open that text. The canary suite covers the indexed path.
- **A few seconds of lag** can show the title of something a person just lost access to. Opening it still goes through the page's own check.
- **Audit volume**: each audit event adds an outbox row inside the audit chain's lock. The row is small. Slower requests or `AuditChainBusy` in the log would show a problem.
- **More memory and disk on the host** for Meilisearch. `docker stats` and the size of `meili_data` would show it.

## Deferred

- **Playbooks, jobs and reports**: Phase 7 adds each with an index, a builder, a reader rule and a trigger.
- **Tags as results of their own**: reopens if people want to open a tag from the search box.
- **Server facts in the `kb` index**: they refresh often without a new version. Reopens if people search for them.
- **A search status page**: reopens if owners need to see waiting rows or start a rebuild from the app.
- **Removing the data folder of an old Meilisearch version**: reopens with the first version change.

## Open threads

- The PRD's table says group Admins find their groups' sessions. The session page refuses them today. If that page opens to them, `readers.py` changes in one place and a rebuild applies it.

## Out of scope

- `GET /api/search`, its filters, highlighting and result links.
- The header search box, the `Ctrl+K` palette and the results page.
- Agents' `kb_search`, which stays on PostgreSQL.
- Searching log lines or process lists.
