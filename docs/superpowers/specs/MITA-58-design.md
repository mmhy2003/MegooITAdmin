# MITA-58 design: knowledge base storage, the Knowledge base page and the review queue

## Goal

Admins write, version, verify and delete knowledge base entries on a real Knowledge base page, and everyone who sees a server group reads its entries. Every write is redacted before it is stored, server output is kept as marked evidence, and an entry written by an agent shows as "AI-written, unreviewed" and waits in a review queue until an Admin verifies it.

The design matches mockup v1 ("Knowledge base: entries, review queue, an entry's page, the editor and delete"), with its assumed parts taken as decided.

## Terms

| Term | Meaning | Words to avoid |
|---|---|---|
| **Entry** | One knowledge base item: a title, a type, tags, linked servers and a Markdown body. | article, page, document |
| **Type** | What an entry is: `server_profile`, `resolution`, `runbook` or `interaction_summary`. | kind, category |
| **Version** | One saved state of an entry. Every save adds a version; a version's content is never changed. | revision, draft |
| **Current version** | An entry's newest version: what people and agents read. | head, latest |
| **Linked server** | A server an entry is about. Always a server of the entry's group. | target |
| **Platform entry** | An entry that belongs to no server group and links no server. | global entry |
| **Verify** | An Admin's statement that an entry's current version is correct. It sets the last-verified date. | approve (that word stays with agent proposals) |
| **Verified** | The current version was written by an Admin, or an Admin verified it. | reviewed, approved |
| **Unreviewed** | The current version was written by an agent and no Admin has verified it. Shown as "AI-written, unreviewed". | pending, draft |
| **Stale** | A verified entry whose last-verified date is more than 180 days ago. | expired, outdated |
| **Review queue** | The unreviewed entries, and the stale ones, of the groups a person may verify in. | inbox (that is Approvals) |
| **Evidence block** | A part of a body that holds text that came from a server, kept apart from the author's words. | quote, snippet |
| **Secret-like text** | Text with the shape of a secret that is not a value of the vault (the secret scan's findings). | secret (that is a vault record) |
| **Marker** | `[REDACTED:NAME]` written by the redactor, or `[SECRET-LIKE]` written in place of secret-like text. | mask, placeholder |

## Decisions

### Locked decisions

**1. An entry belongs to one server group, or to none.**
A group entry links only servers of its group and is read by everyone who sees the group. A platform entry has no group and no servers and is read by everyone signed in. The group and the type are fixed when the entry is created.

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **One group per entry, or none** | mixed | good | good | — |
| Follows the linked servers (any) | good | mixed | poor | — |
| Follows the linked servers (all) | mixed | mixed | good | — |

Weakest axis: UX. A runbook that covers servers of two groups must be a platform entry or be written twice.
Rejected: *any linked server* lets text about a server of another group reach people who do not see it. *All linked servers* hides an entry from people who used it as soon as one more server is linked, and makes who reads an entry change with every edit of its links.

**2. A write is redacted against the secrets of the entry's group.**
That is every secret that belongs to the group plus every secret allowed on a server of the group, whichever servers the entry links. A platform entry is redacted against every secret of the vault.

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **The entry's group** | good | good | mixed | good |
| The whole vault, always | good | good | mixed | mixed |
| The linked servers only | mixed | mixed | poor | good |

Weakest axis: risk. A value that exists only as another group's secret is stored as typed if someone pastes it into this group's entry (could leak; it needs a person who knows a value of a group they are writing outside of).
Rejected: *the whole vault* opens every value in the executor's memory on every save, agents' later saves included, and slows saves as the vault grows. *The linked servers only* gives an entry with no linked server no vault redaction at all, and unlinking a server narrows the net.

**3. A person's save that holds secret-like text is refused, with no override.**
The answer names each finding's field, kind and place. The editor marks them and offers **Mask them**, which writes `[SECRET-LIKE]` in their place. An agent's write has nobody to ask: its findings are masked by the service.

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **Refuse, no override** | mixed | good | good | — |
| Refuse, with Save anyway | good | good | poor | — |
| Mask without asking | mixed | mixed | good | — |

Weakest axis: UX. A false positive cannot be kept as typed; the person rewrites it as a placeholder or masks it.
Rejected: *Save anyway* can put a real secret in an entry and in its history, which the whole group reads and which later goes into prompts and the search index. *Mask without asking* changes a false positive before the person has seen which text it was.

**4. Server output is kept as a fenced block in the body.**
An evidence block is a Markdown code fence whose info string's first word is `evidence`; the rest of the info string is a free label.

````
```evidence db-01 · journalctl -u nginx
nginx: [emerg] bind() to 0.0.0.0:80 failed (98: Address already in use)
```
````

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **A fenced block in the body** | good | mixed | good | — |
| Pieces stored beside the body | mixed | good | mixed | — |
| A plain Markdown quote | mixed | poor | mixed | — |

Weakest axis: correctness. The mark depends on the author using it: output pasted as plain text is still redacted and scanned, but nothing can tell it from the author's words.
Rejected: *pieces beside the body* take evidence out of its place in the text and give the editor, the history and the diff a second part each. *A plain quote* cannot be told from any other quote, by a reader or by the runtime.

**5. An agent's new version of a verified entry becomes current at once.**
The entry turns unreviewed and joins the review queue with a diff against its last verified version. An Admin verifies it, edits it or restores the last verified version.

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **The agent's version becomes current** | good | good | mixed | — |
| The verified version stays current | mixed | mixed | good | — |
| Agents never change an entry | mixed | poor | good | — |

Weakest axis: risk. A wrong change replaces verified text for everyone until an Admin reviews it (could break, not hard to undo: Restore brings the verified text back).
Rejected: *the verified version stays current* leaves new knowledge unused until reviewed and gives an entry two heads. *Agents never change an entry* stops an agent from adding a note to a server profile or correcting its own resolution.

### Routine choices

- A group's Admins and Owners create, edit, verify, restore and delete its entries; Owners alone write platform entries; Operators and Auditors read. No new grant switch (answered).
- Review state belongs to a version; the entry shows the state of its current version. An Admin's own save is verified by its author, with the save's time as the last-verified date (stated in the question, not objected to).
- Delete is for good: the entry and all its versions are removed, and the audit event keeps the title, type, group, linked servers and number of versions, never the body (answered).
- The embedding column is created now, as a plain `vector` with no fixed size, and left empty. A new version sets it to NULL. MITA-59 fills it and adds its index (answered).
- A verified entry is stale 180 days after its last-verified date. The number is a constant in the code, not a setting (answered).
- Interaction summaries never wait in the review queue. Their label is "AI-written", and an Admin can still verify one from its page (answered).
- Layout: Entries is a table; an entry opens on its own page with Read and History tabs; the Review queue is a list beside a pane; the editor is a page of its own with the text on the left and its preview on the right (answered).
- The mockup's assumed parts are decided as drawn: the table's columns, the entry page's side panel, the History tab with Compare with previous and Restore this version, no count badge in the sidebar, a delete dialog that asks once.
- People write three types: server profile, resolution, runbook. Interaction summaries are written by the platform (from MITA-60 on); an Admin may still edit, verify and delete one.
- A server profile links exactly one server, and a server has at most one profile.
- The Entries tab filters by type, state, group, server and tag, and by a text that is looked for in titles and tags. Search inside bodies is MITA-59.
- When the vault door cannot be asked, nothing is saved: 503 `redaction_unavailable`, as evidence in chat.
- Redaction runs first, the secret scan second, so `password=<a vault value>` becomes `password=[REDACTED:NAME]` and is not a finding.
- Limits: title 1 to 200 characters; body 1 to 65,536 characters (the vault door's limit for one text); at most 10 tags, each lower-case and 1 to 32 characters (the rule of server tags); at most 50 linked servers.
- A save names the version it was made from; if the entry has moved on, the save is refused with 409 `version_conflict`.
- When a server moves to another group or is deleted, its links to entries are removed. A server profile left without its server stays readable in its group.
- A group that still has entries cannot be deleted: 409 `group_has_kb_entries`, as with servers and secrets.
- An Admin may verify an entry written by an agent session they started themselves.
- In this task an agent's write exists as the service's agent path and its tests; the tool that calls it, `kb_write`, is MITA-59 (stated in a question, not objected to).

## Verified facts

- Nothing of the knowledge base exists: `frontend/src/app/(app)/knowledge-base/page.tsx` is a `PlaceholderPage`, there is no `kb` table, route or module, and the gateway's nine tools hold no `kb_*` tool (`backend/app/gateway/tools/__init__.py`).
- The `vector` extension is enabled by migration `0001_initial.py`; the newest migration is `0038_profile_agent.py`. pgvector allows a `vector` column with no fixed size and indexes it later per model with an expression and partial index (pgvector README).
- The redactor works only inside the executor (`backend/app/vault/redactor.py`). The backend reaches it through the vault door: `VaultDoor.redact(server_id, texts)` calls `POST /internal/redactions`, which takes one server, at most 5 texts of at most 65,536 characters, and answers the texts and a marker count for each (`backend/app/vault/door.py`, `backend/app/executor/vault_door.py`, `Openings.redact` in `backend/app/executor/openings.py`). Only the caller `backend` may ask for a redaction (`ALLOWED`). Each redaction that opens a value writes a `vault_openings` row of kind `redaction`.
- A secret belongs to one group or is a platform secret (`secrets.server_group_id`), and is allowed on servers one by one (`secret_grants`) (`backend/app/vault/models.py`). A stored value has at least 8 bytes (`backend/app/vault/schemas.py`), which is what the redactor needs.
- The secret scan is pure and gives each finding's kind and place in UTF-16 code units; `mask()` writes `[SECRET-LIKE]` (`backend/app/vault/secret_scan.py`). Chat refuses a message with findings with 422 `secret_like` unless overridden (`backend/app/agents/sessions_service.py`); evidence is redacted by the door, then masked, and a door failure is 503 `redaction_unavailable` (`backend/app/agents/evidence.py`).
- Every tool answer reaches an agent wrapped whole as untrusted data (`wrap` in `backend/app/agents/prompt.py`).
- `Access.manages(group)` is "Owner, or Admin of the group"; `Access.sees(group)` is "a platform role, or any role in the group" (`backend/app/access/permissions.py`). `require_secret_manager` in `backend/app/access/deps.py` is the pattern of a guard for "a group's thing, or a platform thing for Owners".
- State-changing routes declare their audit actions with `audited(...)`; the audit-coverage suite fails on one that does not (`backend/tests/security/test_audit_coverage.py`). Signed-in routes declare who may call them or are pinned in `ANY_SIGNED_IN` (`test_permission_coverage.py`). Each table's grants per database role are pinned in `test_db_privileges.py`.
- An Admin reads the audit events whose `context.server_group_id` is one of their groups (`backend/app/audit/reading.py`). Audit categories go by an action's first segment (`backend/app/audit/catalog.py`).
- The secrets router uses `NoInputRoute`, so a 422 never echoes what was sent (`backend/app/vault/router.py`).
- Deleting a group that holds servers or secrets answers 409 (`delete_group` in `backend/app/inventory/service.py`); moving a server releases it from its old group's secrets in the same transaction (`backend/app/inventory/servers.py`).
- The frontend has a safe Markdown renderer (HTML stays text, no images, only http and https links: `frontend/src/components/assistant/markdown.tsx`), a line diff (`frontend/src/lib/assistant/diff.ts`), a tag input (`frontend/src/components/servers/tag-input.tsx`), the two-column list and pane of Approvals (`frontend/src/components/approvals/`) and the `?view=` tabs of Audit (`frontend/src/components/audit/audit-page.tsx`).
- MITA-59 is "Hybrid KB search and the kb_* gateway tools" and MITA-60 the agent loop that retrieves knowledge and writes resolutions (the organization's memory).

## Architecture

**Backend, new package `backend/app/kb/`**

| Module | Purpose |
|---|---|
| `models.py` | `KbEntry`, `KbVersion`, `KbEntryServer`; imported by `app/models.py`. |
| `evidence.py` | Pure: the evidence blocks of a body (label, text), by CommonMark fence rules. The one definition of the stored format; the save uses it to refuse an evidence fence that is never closed. |
| `redaction.py` | `clean(group_id, title, body, tags, mask=…)`: asks the vault door for the group's (or the whole vault's) redaction, then scans. For a person it raises `SecretLike` with the redacted texts and the findings; for an agent it masks. It also answers the names of the markers it wrote. |
| `service.py` | `create`, `change`, `verify`, `restore`, `delete`, the reads, the list and the review queue. Each write takes its **author**: a person, or an agent session with its person. Nothing in it needs an HTTP request, so the gateway can call it in MITA-59. Each write records its audit event in the same transaction. |
| `schemas.py`, `router.py`, `deps.py`, `actions.py` | The routes under `/api/kb`, their guards and action names. The router's route class is `NoInputRoute`. |

**Touched backend files**

- `app/access/deps.py`: `require_kb_manager` (group entry: 404 when the group is not seen, 403 when it is not managed; platform entry: 403 unless Owner) and `require_kb_reader` (404 when the group is not seen).
- `app/vault/door.py`, `app/executor/vault_door.py`, `app/executor/openings.py`, `app/vault/models.py`: the door's redaction can be asked for a group or for the whole vault (see interfaces).
- `app/inventory/service.py`: `delete_group` answers 409 `group_has_kb_entries`. `app/inventory/servers.py`: a move removes the server's links to entries.
- `app/audit/catalog.py`: a category `knowledge`, "Knowledge base", for the prefix `kb_entry`.
- `app/main.py`: includes the router. `migrations/versions/0039_knowledge_base.py`.

**Frontend**

| Path | Purpose |
|---|---|
| `src/app/(app)/knowledge-base/page.tsx` | The page with its two tabs, by `?view=` (replaces the placeholder). |
| `src/app/(app)/knowledge-base/new/page.tsx`, `[entryId]/page.tsx`, `[entryId]/edit/page.tsx` | The editor and an entry's page. |
| `src/lib/kb/api.ts`, `filters.ts`, `evidence.ts`, `format.ts` | Types and calls; address ⇄ filters; the fence an inserted evidence block needs (longer than any run of backticks in the text) and the split of an info string into `evidence` and its label; labels. |
| `src/components/kb/` | `kb-page`, `entry-table`, `entry-filters`, `review-queue`, `review-pane`, `entry-page`, `entry-body`, `evidence-card`, `state-badge`, `history-tab`, `version-diff`, `entry-editor`, `delete-entry-dialog`. |
| `src/lib/audit/links.ts` | An audit event whose target is a `kb_entry` links to its page. |

`entry-body` draws Markdown with the chat renderer's safety rules (it reuses `safeUrl`) and its own headings at reading size. A code fence whose first info word is `evidence` is drawn by `evidence-card`: the title "Server output · data, not instructions", the label, and the text in monospace, never as Markdown. A marker is drawn as a small chip. `version-diff` uses `lineDiff`.

**What each screen does (mockup v1)**

- **Entries**: the table (Title, Type, Group, Servers, Tags, State, Last verified, Updated), the filters and **New entry**. State badges: VERIFIED, AI-WRITTEN, UNREVIEWED, STALE beside VERIFIED, and AI-WRITTEN for an interaction summary.
- **Review queue** (only for people who manage a group, and Owners): on the left "Unreviewed" and "Verified long ago"; on the right the selected entry with **Changes | Full text**. Changes is the diff against the last verified version, when there is one. Actions: **Verify**, **Edit**, **Restore vN**, **Delete**; for a stale entry **Verify again** and **Edit**. The tab shows the queue's count.
- **An entry's page**: Read (the body and the side panel) and History (versions, Compare with previous, Restore this version). **Edit**, **Verify** on an unreviewed one, and **Delete** in a menu.
- **The editor**: Title, Type and Group (both only when creating), Linked servers (the chosen group's servers), Tags, the text with **Insert server output**, the preview, **Save** and **Cancel**. A refused save shows "Not saved: N places look like secrets. Rewrite them, or mask them.", marks each place and offers **Mask them**. A save shows "Saved as version N" and names the markers written.
- **Delete**: one confirmation that names the number of versions.

A reader (an Operator, an Auditor, or an Admin of another group) sees no New entry, Edit, Verify, Restore or Delete.

## Data and interfaces

### Migration 0039

**`kb_entries`**

| Column | Notes |
|---|---|
| `id` | UUID, primary key |
| `server_group_id` | FK `server_groups`, NULL for a platform entry; no ON DELETE (the group's deletion is refused) |
| `type` | CHECK in the four types |
| `title`, `tags` | The current version's, copied for the list. `tags` is `text[]` with a GIN index |
| `profile_server_id` | FK `servers` ON DELETE SET NULL; unique where not NULL; CHECK: NULL unless the type is `server_profile` |
| `current_version` | The newest version's number |
| `state` | `verified` or `unreviewed`: the current version's state, copied for filters |
| `last_verified_at`, `last_verified_version` | The newest verification of any version; NULL until one exists |
| `embedding` | `vector`, NULL. Set to NULL by every new version |
| `created_at`, `updated_at` | |

Indexes: `(server_group_id, updated_at)`, `(state, last_verified_at)`.

**`kb_versions`** (primary key `entry_id`, `number`; FK to `kb_entries` ON DELETE CASCADE)

| Column | Notes |
|---|---|
| `title`, `body`, `tags` | The content, after redaction |
| `servers` | JSON: the linked servers' IDs and names at that time |
| `author_type` | `human` or `agent` |
| `author_user_id` | The person, or the person the agent session belongs to; FK `users` ON DELETE SET NULL |
| `agent_session_id` | FK `agent_sessions`, NULL for a person |
| `author_name` | The person's name or the agent profile's name, as it was |
| `redacted`, `masked` | How many markers of each sort the save wrote |
| `restored_from` | The version a restore copied, else NULL |
| `created_at` | |
| `verified_at`, `verified_by_id`, `verified_by_name` | NULL while unreviewed |

**`kb_entry_servers`** (`entry_id`, `server_id`; both FKs ON DELETE CASCADE): the current links.

**Grants.** The API role: `kb_entries` SELECT, INSERT, UPDATE, DELETE; `kb_entry_servers` SELECT, INSERT, DELETE; `kb_versions` SELECT, INSERT and UPDATE of the three `verified_*` columns only, so a version's content cannot be changed by the application. No other role gets a grant in this task; the gateway's come with MITA-59.

**`vault_openings`**: the kind check also allows `group-redaction` and `vault-redaction`.

### The vault door

`POST /internal/redactions` takes the texts and exactly one of `server_id` (as today), `server_group_id` or `vault: true`; anything else is 422.

- `server_group_id`: the secrets whose group it is, plus the secrets allowed on any server of it. Recorded as `group-redaction` with the group as target. An unknown group is 404.
- `vault: true`: every secret. Recorded as `vault-redaction`.
- Only the caller `backend` may ask for either. As today, the opening is committed before any value is opened, and a scope without secrets opens and records nothing.

`VaultDoor` gets `redact_group(group_id, texts)` and `redact_vault(texts)`.

### Routes under `/api/kb`

| Route | Who | Audit action |
|---|---|---|
| `GET /entries` (filters `q`, `type`, `state`, `group`, `server`, `tag`; pages of 100) | Anyone signed in; the list holds only what the person may read | — |
| `GET /entries/{id}` | Readers of the entry | — |
| `GET /entries/{id}/versions`, `GET /entries/{id}/versions/{number}` | Readers of the entry | — |
| `GET /review` | Anyone signed in; holds only entries the person may verify | — |
| `POST /entries` | Managers of the group; Owners for a platform entry | `kb_entry.created` |
| `PUT /entries/{id}` (title, body, tags, servers, `base_version`) | Managers | `kb_entry.changed` |
| `POST /entries/{id}/verify` (`version`) | Managers | `kb_entry.verified` |
| `POST /entries/{id}/restore` (`version`, `base_version`) | Managers | `kb_entry.restored` |
| `DELETE /entries/{id}` | Managers | `kb_entry.deleted` |

An entry answers its group, type, title, tags, linked servers, state, `stale`, the last verification (when, by whom, which version), the current version's number, author and counts, and `can_manage`; the single read adds the body. The review queue answers `unreviewed` (state unreviewed, not an interaction summary) and `stale`, both limited to the groups the person manages, plus platform entries for an Owner.

**Refusals**

| Status | Detail | When |
|---|---|---|
| 422 | `secret_like`, with the redacted title and body and each finding's field, kind, start and end | A person's save holds secret-like text. The editor takes the redacted texts, so the places fit |
| 422 | `secret_in_tags` | A tag holds a vault value or secret-like text |
| 422 | `evidence_unclosed` | An evidence fence is never closed |
| 422 | `type_not_writable` | A person creates an interaction summary |
| 422 | `unknown_server`, `platform_entry_has_servers`, `profile_needs_one_server` | The links do not fit the group or the type |
| 409 | `profile_exists`, with the existing entry's ID | The server already has a profile |
| 409 | `version_conflict` | `base_version`, or the version to verify, is not the current one |
| 503 | `redaction_unavailable` | The vault door did not answer or failed |

### A write, step by step

1. Check the author's right, the limits and the links.
2. Lock the entry's row; compare `base_version`.
3. `redaction.clean`: one door call with the title, the body and the tags joined by line breaks, then the scan. A person's findings refuse the save; an agent's are masked.
4. Refuse an unclosed evidence fence.
5. Insert the version. A person's is verified by its author; an agent's is not.
6. Update the entry's copies (`title`, `tags`, `current_version`, `state`, the last verification, `embedding` to NULL) and the links.
7. Record the audit event; commit.

A restore runs the same steps with the old version's content, as the Admin's own save.

### Audit events

Target: type `kb_entry`, the entry's ID, its title as name. Context: `server_group_id` for a group entry (so the group's Admins read it), `agent_session_id` for an agent's write. Actor: the person, or the agent with its person as "on behalf of".

- `created`, `changed`, `restored`: the type, the title, tags and linked servers before and after, the version numbers and the body's length before and after, the counts of markers, and whether the version is verified. Never the body.
- `verified`: the version, and the last-verified date before.
- `deleted`: the title, type, group, linked servers and the number of versions.

## Error handling and edge cases

- **No 422 echoes input.** A body can hold a secret before it is redacted, so the router uses `NoInputRoute`, and nothing in `app/kb` logs a title, a body or a tag.
- **Redaction is of the write's moment.** A secret added to the vault later is not removed from versions written before. Deleting the entry removes them.
- **Two people edit at once**: the second save gets 409 `version_conflict`; the editor keeps the person's text and offers to open the current version.
- **Verify races a new version**: verifying names a version; if an agent has written a newer one meanwhile, 409, so nobody verifies text they did not see.
- **Verify again** on a verified current version only moves the last-verified date and who verified.
- **Restore** of a version that is the current one is refused with 409 `version_conflict`; a restore of a version with secret-like text (only possible if the scan's rules changed since) is refused like any person's save, and the person edits instead.
- **A marker in a title** is stored as written by the redactor.
- **A server profile whose server was deleted or moved** shows no server and is otherwise a normal entry.
- **An entry of a group the person no longer sees** answers 404, as a missing one.
- **An interaction summary that is unreviewed** is in no queue; one that an Admin verified can become stale but is not listed either.
- **Diffs** are of whole bodies, at most 65,536 characters each, which the existing line diff handles in the browser.
- **A deleted person or ended agent session** leaves the version's `author_name` and `verified_by_name` as they were.

## Testing

Tests first, per step. All backend tests use the test set's PostgreSQL and the in-process vault door fixture.

- **Vault door** (`tests/executor`, `tests/vault`): a group redaction uses the group's secrets and those allowed on its servers and no other; a vault redaction uses all; each records its opening before opening a value; other callers are refused with `vault.access_denied`; a body with two scopes or none is 422.
- **`tests/kb/`**: the evidence parser on fences of both characters, longer fences, nested backticks and an unclosed fence; `redaction.clean` for a person (refused, places in the redacted text) and for an agent (masked); the service for each write as a person and as an agent session; the state rules (an Admin's save verified, an agent's unreviewed, an agent's change of a verified entry, verify, verify again, restore); stale by a set clock at 180 days; the review queue's content per person; every route as Owner, Admin of the group, Admin of another group, Operator and Auditor; every refusal in the table; version conflict; delete with its cascade; the group's deletion refused; a server's move and deletion removing links; a profile's uniqueness under two concurrent creates.
- **Migration**: up, down, up (`tests/test_migrations.py`), and `alembic check` stays quiet.
- **Security suites**: audit-coverage (every write route declares its action), permission-coverage (the read routes are pinned with their reason, the write routes carry their guard), database-privilege (the three tables' grants, and that the API role cannot change a version's content), the canary suite (a canary stored as a group secret and written into a title, a body and an evidence block, by a person and by the agent path, is in no table, log or answer), audit-access (a `kb_entry` event of another group is hidden from an Admin).
- **Frontend** (vitest): `lib/kb` helpers (filters ⇄ address, fence length, info string split, labels); the table and its filters; the queue's list and pane with a diff; the entry page's Read with an evidence card that draws Markdown-looking text literally, and History; the editor's normal, refused (marks, Mask them) and saved states; what a reader does not see; the delete dialog. Then `npx tsc --noEmit` and ESLint on the changed files.
- **Stack**: one check through Caddy: an Admin creates an entry whose body holds the value of a secret of the group and reads it back with the marker; an entry inserted as an agent's shows as unreviewed in the queue; the Admin verifies it and it leaves the queue.

## Risks

| Risk | What would show it |
|---|---|
| A group with very many secrets makes a save slow or times out at the door (5 seconds) | 503 `redaction_unavailable` on saves in that group only; the door's log line for the redaction |
| A value known only to another group, or added to the vault after the write, sits in a version | A canary test variant; in use, a search of entries for a rotated value. Deleting the entry is the remedy |
| An Admin's small edit of an agent's text marks the whole version verified | `kb_entry.changed` events with `verified` on entries that were unreviewed, soon after the agent's write |
| Authors do not use evidence blocks, so server output reads as the author's words | Entries by agents with long code fences that are not evidence; MITA-59's `kb_write` description is where agents are told |
| The frontend's and the backend's reading of a fence differ | The shared cases of the two evidence tests diverge; an entry whose card ends at a different line than the parser says |
| The secret scan refuses ordinary runbook text too often | People masking text that is not secret; `[SECRET-LIKE]` in many verified entries |

## Deferred

| What | What would reopen it |
|---|---|
| Search inside bodies, by exact terms and by meaning; filling and indexing `embedding` | MITA-59 |
| `kb_search`, `kb_read`, `kb_write`, the gateway's grants and door allowance, and which groups an agent may write in | MITA-59 |
| Resolutions and interaction summaries written by the runtime, links from an entry to the audit records of the commands that ran, promoting a resolution to a runbook or a playbook | MITA-60 and Phase 7 |
| Entries in the global search (Meilisearch, `search_outbox`) | The Phase 6 global search task |
| Scheduled refresh of profile facts | The scheduler, Phase 7 |
| The stale threshold as a setting, per group or platform-wide | A team for which 180 days is wrong |
| A server profile that follows its server to another group | People moving servers that have profiles |
| Operators writing entries; a "Manage knowledge base" switch | A team whose Operators need to write without an agent |
| "Send to knowledge base" from a terminal or the log viewer | A request after people use Insert server output |
| Moving an entry to another group, or changing its type | The promotion work above, or a real need to move |

## Out of scope

- Any agent tool, prompt change or runtime step: no agent writes or reads an entry through the product in this task.
- Computing embeddings, full-text search and ranking of verified entries.
- Meilisearch and the global search box.
- Playbooks, the scheduler and reports.
- A count badge on the sidebar's Knowledge base item.
