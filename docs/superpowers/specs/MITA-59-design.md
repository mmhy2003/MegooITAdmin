# MITA-59 design: hybrid knowledge base search and the kb_* gateway tools

This design goes with mockup **v1** ("Embedding model settings and knowledge base search"), accepted without change.

## Goal

An agent finds the right knowledge base entry by an exact error code or by meaning, reads it, and writes entries through the gateway without approval. People find words inside entry bodies on the Knowledge base page, and an Owner sets up the embedding model that search by meaning needs.

## Terms

| Term | Meaning | Words to avoid |
|---|---|---|
| **Keyword search** | PostgreSQL full-text search: finds entries that hold the words of the query. | FTS, lexical |
| **Meaning search** | Finds entries with a passage whose embedding is close to the query's embedding. | semantic search, vector search |
| **Hybrid search** | Keyword search and meaning search merged into one ranked list. | |
| **Embedding model** | The model that turns a text into the numbers meaning search compares. | vector model |
| **Passage** | A piece of an entry's body, up to about 1,200 characters, with its own embedding. | chunk |
| **Ready entry** | An entry whose current version has passages made by the current embedding model. | indexed |
| **Generation** | A number on the embedding model's settings that goes up when its name or API base changes. Passages of another generation are not used. | |
| **Platform entry** | An entry of no server group (from MITA-58). | global entry |

## Decisions

### Locked decisions

**1. An agent creates and changes entries in every group its session works in.** Operators' and Admins' agents alike. Every write waits in the review queue.

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **Every group the session works in** | good | good | mixed | good |
| Operators' agents only add | mixed | mixed | good | good |
| Only groups the person manages | poor | mixed | good | good |

Weakest axis: risk. An Operator's agent can replace a verified runbook's text before an Admin looks. It is easy to undo: the review queue shows the difference and Restore brings the old text back.

Rejected: *Operators' agents only add* turns each correction into a second entry. *Only groups the person manages* loses what Operators' sessions fixed, which MITA-60 needs.

**2. Each passage gets an embedding, in a new table.** An entry ranks by its best passage. The empty `kb_entries.embedding` column goes away.

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **Each passage** | good | good | good | mixed |
| The entry's start | mixed | poor | good | good |
| One average per entry | mixed | mixed | good | mixed |

Weakest axis: cost. The whole body goes to the embedding model at every new version.

Rejected: *the entry's start* misses a fix described late in a long runbook. *One average* matches each topic of a long entry weakly.

### Routine choices

**Answered:**
- The Knowledge base page's box gets keyword search in bodies, best match first. Hybrid search stays with `kb_search`.
- An Owner sets the embedding model up on a Settings page. It is off at first, and `kb_search` then uses keyword search alone and says so.
- A background loop in the gateway embeds passages, so a save never waits for the model. Embedding at save was rejected because a slow model would slow every save. A new service was rejected because the gateway needs the key for queries anyway.
- Mockup v1 is used as drawn: the Entries ready line, the model change hint, the excerpts, the "Search entries…" placeholder and the failed Test's text.

**Decided here, not asked:**
- **Servers in scope.** Without `servers`, `kb_search` looks in every group the session works in, plus platform entries. With `servers`, it keeps entries linked to one of them, entries of their groups that link no server, and platform entries.
- Agents never write platform entries, and never delete, verify or restore an entry.
- Agents do not write interaction summaries with `kb_write`. The platform makes those later.
- Keyword search has no language rules (`simple` configuration), because entries may be in any language. Rare words count more than common ones, so no stop word list is needed.
- There is no approximate vector index: every passage in scope is compared, which gives exact results.
- `kb_write`'s record keeps lengths, not text (see Error handling).

## Verified facts

- `kb_entries.embedding` is an unsized, empty `vector` column, emptied by each new version (`backend/app/kb/models.py`, `backend/app/kb/service.py`).
- `create` and `change` in `backend/app/kb/service.py` accept an agent session as author, mask secret-like text for it, store the version as unreviewed and record the event. They need no HTTP request and leave the rights check to the caller.
- The page's search looks only in titles and tags (`_filtered` in `backend/app/kb/service.py`).
- A read tool is a `ToolSpec` with `run(db, identity, args, now)`. The dispatcher stores the arguments **as sent** in `tool_calls` and, once checked, in the audit event (`backend/app/gateway/dispatch.py`).
- A server that is hidden or closed to the profile answers like a missing one, and the record says it was blocked (`backend/app/gateway/tools/servers.py`).
- The decision model is the pattern to follow: a one-row table, an Owner's routes, a key sealed in the vault, a Test, and a gateway client that opens the key again only when the row changed (`backend/app/decision/`, `backend/app/gateway/decision.py`).
- The vault door lets the gateway open only `model-key`, and only the backend may ask for a redaction (`ALLOWED` in `backend/app/executor/openings.py`).
- The gateway is on `model_egress`, so no network changes (`docker-compose.yml`).
- The gateway builds one app per listener, so a loop must start in `backend/app/gateway/__main__.py`, not in the app.
- The names of the gateway's tools are repeated in `backend/app/agents/acp_names.py`, and a test keeps the two equal.
- An ACP call is linked to its record by equal arguments, else to the oldest unlinked call of the same tool (`backend/app/agents/acp_watch.py`).
- pgvector can index an unsized column only per number of dimensions, and applies filters after an approximate index scan, so a narrow filter can return too few rows (pgvector README).

## Architecture

**`backend/app/embedding/`** (new, shaped like `app/decision/`): the settings row, the Owner's routes, the Test, and `client.py`, the one place that calls LiteLLM's `aembedding()`. The client makes one request with no retry, answers one list of numbers per text, and turns each failure into a short reason.

**`backend/app/kb/`** gains three units:

| Module | Purpose |
|---|---|
| `passages.py` | Pure. Splits a body into passages at headings and blank lines, then at line ends. Each is a start and an end in the body. |
| `terms.py` | Pure. Splits a query into terms, says which are code terms, and cuts an excerpt with its matches marked. |
| `search.py` | Keyword search, meaning search and the merge, for a set of groups and servers. It takes the query's embedding as an argument and calls no model, so MITA-60 can use it too. |

**`backend/app/gateway/`** gains:
- `embedding.py`: the embedding model as the settings say now, with its key kept while the row is unchanged.
- `passage_loop.py`: the loop, started once by `__main__.py` and stopped with the listeners.
- `tools/kb.py`: the three tools. `dispatch.py` hands the call's context to tools that need the embedding model, and lets a tool say what of its arguments is recorded.

**Vault.** A new kind `embedding-key`, sealed by the backend. The gateway and the backend (for the Test) may open it. The gateway may also ask for `group-redaction`, never `vault-redaction`.

**Frontend.** `components/settings/embedding-model-page.tsx` and its dialog, a new tab in `settings-tabs.tsx`, and the excerpts, caption and placeholder in `components/kb/`.

### How search ranks

1. The query is split at spaces into at most 32 terms. Punctuation becomes a break, in entries and queries alike. `ORA-12541` is the phrase "ora 12541", and `nginx` is found inside `/var/log/nginx/error.log`.
2. **Keyword part.** An entry needs at least one term. Each term counts by how rare it is among the entries in scope, and double in a title.
3. **Meaning part.** Every ready entry in scope is ranked by its closest passage (cosine distance).
4. **Merge.** Each part gives `1 / (60 + rank)`, and the two are added. The keyword part counts double when the entry holds a **code term**: one with a digit, or four or more capitals (`ENOSPC`).
5. **Verified entries.** The sum is multiplied by 1.1 for a verified entry that is not stale. This lifts it above near equals, not above a clearly better match.

These numbers are constants in one module.

On the Knowledge base page every term must be in the entry, or the whole text must be part of the title or a tag, as today. Results come by keyword score, then newest updated.

### The loop

Every 5 seconds, while the model is on, the loop looks for entries that are not ready, oldest update first. For each it splits the current body and embeds the passages, each sent after the entry's title. No transaction is open during the call. It then locks the entry, checks that its version and the generation are still the same, and replaces its passages in one transaction.

A changed model name or API base raises the generation, so every entry is prepared again.

## Data and interfaces

**Migration 0040**

- `embedding_model`: one row with `enabled`, `model`, `api_base`, `api_key` (sealed), `key_changed_at`, `updated_at` and `generation`. For the loop's state it has `last_failure`, `last_failure_at` and `retry_at`.
- `kb_passages`: `entry_id` (deleted with the entry), `number`, `version`, `generation`, `start_at`, `end_at` and `embedding vector`. The text is not copied: the offsets point into the version, whose content never changes.
- `kb_entries`: `embedding` is dropped. `search tsvector` is added with a GIN index, written by each save from the title, tags and body, and filled for existing entries.
- `vault_openings` accepts `embedding-key`.

**Grants**

| Role | New grants |
|---|---|
| Gateway | `kb_entries` SELECT, INSERT, UPDATE; `kb_versions` SELECT, INSERT; `kb_entry_servers` and `kb_passages` SELECT, INSERT, DELETE; `embedding_model` SELECT of every column but the key, UPDATE of the three state columns |
| API | `embedding_model` SELECT, UPDATE; `kb_passages` SELECT |
| Executor | `embedding_model` SELECT of `id` and `api_key` |

**Routes, Owner only**
- `GET /api/embedding-model`: the settings, whether a key is saved, how many entries are ready of how many, the last failure and the next try.
- `PUT /api/embedding-model`: event `embedding_model.changed`, which says only whether the key was kept, replaced or removed.
- `POST /api/embedding-model/test`: event `embedding_model.tested`. It embeds a fixed sample and answers the time and how many numbers came back.

**`GET /api/kb/entries`**: with `q`, each item carries `excerpt`, a list of `{text, match}` pieces. The page draws the marks itself, and no HTML is sent.

**Gateway tools** (all platform read, no approval)

| Tool | Arguments | Answer |
|---|---|---|
| `kb_search` | `query` (1 to 500 characters); optional `servers`, `type`, `tags`; `limit` (5 by default, at most 20) | `results`: ID, title, type, group, servers, tags, `state`, `stale`, `last_verified_at`, `updated_at`, the best `excerpt` and `matched_by` (`words`, `meaning`). `meaning_search`: `on`, `off` or `unavailable` |
| `kb_read` | `entry_id` | The same fields with the author's type, the current version's number and the whole body |
| `kb_write` | New entry: `type` (server profile, resolution, runbook), `title`, `body`, optional `tags`, and `servers` or `group`. Change: `entry_id`, `base_version`, `body`, and optional `title`, `tags`, `servers`, which are kept when left out | ID, version, `state: unreviewed`, how many values were redacted and masked, and the names of the markers |

`kb_write`'s description tells agents to put server output in `evidence` blocks and to search before writing a new entry. `kb_search` and `kb_read` say that an unreviewed entry was written by an AI and that no person has checked it.

## Error handling and edge cases

**Search**
- **Model off, silent or slow** (5 seconds): `kb_search` answers with keyword search alone and says so in `meaning_search`. It never fails because of the model.
- **Entry not ready yet**: keyword search finds it, meaning search does not.
- **Model changed behind the same name**, with another number of dimensions: passages whose dimensions differ from the query's are skipped, never compared.
- **Query with only punctuation**: refused as `invalid_arguments`.
- **Secret-like text in a query** is masked before the query is recorded or sent to the embedding model.

**Reading and writing**
- A hidden entry, or one of a group closed to the profile, answers `entry_not_found` like a missing one, and the record says it was blocked.
- Changing a platform entry answers `platform_entry_read_only`.
- `version_conflict`, `profile_exists`, `unknown_server`, `evidence_unclosed`, `secret_in_tags` and the service's other refusals reach the agent by the same names. After `version_conflict` it reads again.
- When the vault door does not answer, `kb_write` stores nothing and answers `redaction_unavailable`.
- **The record of `kb_write`** holds the entry's ID, group, type, servers and the lengths of its title, tags and body, never their text, also when the arguments are refused. The text as sent has not been redacted, so it must not reach `tool_calls` or the audit log. The `kb_entry` event holds the redacted title, in the same transaction.
- As recorded arguments then differ from those sent, an ACP agent's `kb_write` is linked by its tool name and order.

**The loop**
- Model unreachable, key refused, too many requests or vault door silent: the pass stops and the reason is saved. The next try comes after 30 seconds, doubling up to 5 minutes. A saved settings change clears the wait.
- One entry refused by the model: it is skipped until the next pass and the others go on. Three refusals in a row stop the pass.
- An answer with the wrong count, uneven lengths or only zeros is a failure and is not stored.
- A new version saved during the call: the result is thrown away and the entry is taken again.
- Switched off: passages stay, and are used again when the same model is switched on.

## Testing

Tests come first in each step.

- **Pure units**: passages (headings, long lines, no blank lines, non-Latin text), terms (error codes, paths, code terms) and excerpts.
- **Search**, against PostgreSQL with a stub that gives related words near numbers:
  - an error code finds its entry over entries that are closer by meaning;
  - a query sharing no word with the entry finds it by meaning;
  - a fix late in a long runbook is found;
  - a verified entry ranks above an equal unreviewed one, and a stale one gets no lift;
  - server, type and tag filters, and entries of two generations.
- **Tools over MCP**: every answer and refusal above, for sessions of an Owner, an Admin, an Operator and a person of another group, and with a group closed to the profile.
- **Loop**: fill, retry times, one refused entry, a race with a new version, and a model change.
- **Settings and frontend**: routes, Test and key handling; the page's three states, the dialog and the search results.
- **Security suites**: grants of the three roles, door allowances, route and audit coverage, gateway (hidden entries) and server paths. The canary suite adds the embedding key and an agent secret written with `kb_write`. It finds neither in any table, event, log or answer, nor in a request to the embedding model. The key goes only into that request's Authorization header.
- **Migration** down and up, with existing entries searchable after it.
- **Done when, in the stack**: a stub embedding endpoint joins `model_egress`. An Owner sets the model up, an Admin writes two entries, and the page shows both as ready. An agent session then finds one by its error code and the other by meaning, reads it and writes a resolution, which waits in the review queue.

## Risks

| Risk | What would show it |
|---|---|
| The checks use a stub, so they prove the path and not a real model's quality | Before release, try both done-when searches by hand with a real local model on the dev stack |
| Entry text and queries go to an outside provider | The amber notice on the Settings page; the API base names where they go |
| Some models read less than a passage and drop its end | Entries found by words but not by meaning, on models with very short inputs |
| Agents write many near-duplicate entries | The review queue grows with similar titles |
| Meaning search always returns the nearest entries, even when none fits | Results with `matched_by: meaning` alone that agents open and do not use |
| The transcript keeps `kb_write`'s text as the agent wrote it, as it does for `write_file` | The canary suite, which covers transcript rows |

## Deferred

| What | What would reopen it |
|---|---|
| An approximate vector index | `kb_search` durations in the gateway's log grow past about a second |
| Different instructions for queries and entries, which some models want | A chosen model finds poorly without them |
| A separate embedding model or an opt-out per server group | A group whose text may not leave the building while others use a provider |
| Meaning search for people on the Knowledge base page | People ask for it after the global search box exists |
| Reading an entry's older versions with `kb_read` | An agent needs to compare versions |

## Out of scope

- Fetching knowledge before a task and asking for a resolution at a session's end (MITA-60).
- Meilisearch, the global search box and its results page.
- Interaction summaries, promoting a resolution to a runbook, and playbooks.
- A bundled local embedding model.
- Agents deleting, verifying or restoring entries, or writing platform entries.
